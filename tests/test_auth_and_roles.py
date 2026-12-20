import pytest
from app.core.security import reset_rate_limits


@pytest.fixture(autouse=True)
def _clear_rate_limits():
    reset_rate_limits()
    yield
    reset_rate_limits()


def test_manager_otp_full_flow(client, seed_test_data, monkeypatch):
    import app.api.v1.router as router_mod
    captured = {}

    def fake_send_otp(to_email, user_name, otp_code):
        captured["otp"] = otp_code
        return {"sent": True, "id": "mock_otp_id", "error": None}

    monkeypatch.setattr(router_mod, "send_otp_email", fake_send_otp)
    manager_phone = seed_test_data["mgr_a"].phone # "+919800011111"

    # 1. Request OTP
    req_resp = client.post("/api/v1/auth/otp/request", json={"phone": manager_phone})
    assert req_resp.status_code == 200
    req_data = req_resp.json()
    assert req_data["success"] is True
    dev_otp = captured.get("otp")
    assert dev_otp is not None
    assert len(dev_otp) == 6

    # 2. Verify with incorrect OTP -> Should fail
    fail_resp = client.post("/api/v1/auth/otp/verify", json={"phone": manager_phone, "otp": "000000"})
    assert fail_resp.status_code == 400

    # 3. Verify with correct OTP -> Should succeed and return session JWT
    ok_resp = client.post("/api/v1/auth/otp/verify", json={"phone": manager_phone, "otp": dev_otp})
    assert ok_resp.status_code == 200
    auth_data = ok_resp.json()
    assert auth_data["success"] is True
    assert "token" in auth_data
    assert auth_data["user"]["role"] == "SALON_MANAGER"

    # 4. Replay the same OTP -> Must be rejected (single-use protection)
    replay_resp = client.post("/api/v1/auth/otp/verify", json={"phone": manager_phone, "otp": dev_otp})
    assert replay_resp.status_code == 400


def test_receptionist_invitation_flow(client, seed_test_data, monkeypatch):
    import app.api.v1.router as router_mod
    captured = {}

    monkeypatch.setattr(
        router_mod,
        "send_staff_invitation_email",
        lambda **kwargs: {"sent": True, "id": "mock_inv_id", "error": None},
    )

    def fake_send_otp(to_email, user_name, otp_code):
        captured["otp"] = otp_code
        return {"sent": True, "id": "mock_otp_id", "error": None}

    monkeypatch.setattr(router_mod, "send_otp_email", fake_send_otp)

    headers_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    invite_email = "new_receptionist@lumiere.com"

    # 1. Manager generates receptionist invite
    invite_resp = client.post(
        "/api/v1/invitations",
        headers=headers_mgr,
        json={"email": invite_email},
    )
    assert invite_resp.status_code == 200
    invite_data = invite_resp.json()
    assert invite_data["success"] is True
    token = invite_data["invitation"]["token"]
    assert token is not None

    # 2. Public lookup of invite details
    lookup_resp = client.get(f"/api/v1/invitations/{token}")
    assert lookup_resp.status_code == 200
    lookup_data = lookup_resp.json()
    assert lookup_data["valid"] is True
    assert lookup_data["email"] == invite_email
    assert lookup_data["role"] == "SALON_RECEPTIONIST"

    # 2b. Request mandatory OTP
    otp_req = client.post(
        "/api/v1/invitations/request-otp",
        json={"token": token, "name": "Sunita Das", "email": invite_email},
    )
    assert otp_req.status_code == 200
    otp_code = captured["otp"]

    # 3. Receptionist accepts invitation with verified OTP
    accept_resp = client.post(
        "/api/v1/invitations/accept",
        json={
            "token": token,
            "name": "Sunita Das",
            "phone": "+919877711223",
            "password": "receptionpass123",
            "otp": otp_code,
        },
    )
    assert accept_resp.status_code == 200
    accept_data = accept_resp.json()
    assert accept_data["success"] is True
    assert accept_data["user"]["role"] == "SALON_RECEPTIONIST"
    assert accept_data["user"]["salonId"] == seed_test_data["salon_a"].id

    # 4. Replay acceptance -> Should fail (already used)
    replay_accept = client.post(
        "/api/v1/invitations/accept",
        json={
            "token": token,
            "name": "Sunita Das",
            "phone": "+919877711223",
            "password": "receptionpass123",
            "otp": otp_code,
        },
    )
    assert replay_accept.status_code == 400


def test_receptionist_restricted_from_manager_endpoints(client, seed_test_data):
    headers_rec = {"Authorization": f"Bearer {seed_test_data['token_rec_a']}"}

    # 1. Receptionist cannot create branch
    res_branch = client.post(
        "/api/v1/branches",
        headers=headers_rec,
        json={"name": "Rogue Branch"},
    )
    assert res_branch.status_code == 403

    # 2. Receptionist cannot modify salon settings
    res_salon = client.put(
        "/api/v1/salon",
        headers=headers_rec,
        json={"name": "Hacked Name"},
    )
    assert res_salon.status_code == 403

    # 3. Receptionist cannot configure WhatsApp credentials
    res_wa = client.post(
        "/api/v1/whatsapp/embedded-signup",
        headers=headers_rec,
        json={"code": "auth_code_xyz"},
    )
    assert res_wa.status_code == 403


def test_unauthenticated_requests_strictly_rejected_401(client, seed_test_data):
    """Anonymous requests without valid JWT Bearer tokens must receive HTTP 401."""
    # 1. No Authorization header
    res_cust = client.get("/api/v1/customers")
    assert res_cust.status_code == 401

    res_inv = client.post("/api/v1/invoices", json={})
    assert res_inv.status_code == 401

    res_boot = client.get("/api/v1/bootstrap")
    assert res_boot.status_code == 401

    res_appts = client.get("/api/v1/appointments")
    assert res_appts.status_code == 401

    # 2. Spoofed x-salon-id header without valid token must also be rejected with 401
    res_spoof = client.get(
        "/api/v1/customers",
        headers={"x-salon-id": seed_test_data["salon_a"].id}
    )
    assert res_spoof.status_code == 401


def test_outlookgood9_bootstrap_starts_clean_without_auto_seed(client, monkeypatch):
    """Fresh signup and bootstrap for outlookgood9@gmail.com must return zero seeded services."""
    import app.api.v1.router as router_mod

    monkeypatch.setattr(router_mod, "send_welcome_email", lambda *args, **kwargs: {"sent": True})

    signup_resp = client.post(
        "/api/v1/auth/signup",
        json={
            "salon": {"name": "Clean Outlook Studio", "city": "Bengaluru"},
            "user": {
                "name": "Outlook Owner",
                "email": "outlookgood9@gmail.com",
                "password": "StrongPassword123!",
            },
        },
    )
    assert signup_resp.status_code == 200
    token = signup_resp.json()["token"]

    boot_resp = client.get(
        "/api/v1/bootstrap",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert boot_resp.status_code == 200
    boot_data = boot_resp.json()
    assert boot_data["services"] == []
    assert boot_data["customers"] == []
    assert boot_data["appointments"] == []
    assert boot_data["invoices"] == []


def test_auth_refresh_issues_sliding_token_and_respects_revocation(client, seed_test_data):
    # Unauthenticated refresh must fail with 401
    unauth = client.post("/api/v1/auth/refresh")
    assert unauth.status_code == 401

    old_token = seed_test_data["token_mgr_a"]
    old_headers = {"Authorization": f"Bearer {old_token}"}

    # Valid session refreshes to a working new token
    refreshed = client.post("/api/v1/auth/refresh", headers=old_headers)
    assert refreshed.status_code == 200
    body = refreshed.json()
    assert body["success"] is True
    new_token = body["token"]
    assert isinstance(new_token, str) and len(new_token) > 20
    assert body["user"]["role"] == "SALON_MANAGER"

    new_headers = {"Authorization": f"Bearer {new_token}"}
    me = client.get("/api/v1/auth/me", headers=new_headers)
    assert me.status_code == 200

    # After logout-all (token_version bump), refresh must fail with 401
    revoke = client.post("/api/v1/auth/logout-all", headers=new_headers)
    assert revoke.status_code == 200
    after_revoke = client.post("/api/v1/auth/refresh", headers=new_headers)
    assert after_revoke.status_code == 401


def test_owner_edit_customer_details_and_duplicate_phone(client, seed_test_data):
    headers_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    c1 = client.post(
        "/api/v1/customers",
        headers=headers_mgr,
        json={"name": "Priya", "phone": "+91 9811111111", "email": "priya@test.com"},
    )
    assert c1.status_code == 200
    cid1 = c1.json()["id"]

    c2 = client.post(
        "/api/v1/customers",
        headers=headers_mgr,
        json={"name": "Meera", "phone": "+91 9822222222"},
    )
    assert c2.status_code == 200

    # Duplicate phone must return 409
    dup = client.put(
        f"/api/v1/customers/{cid1}",
        headers=headers_mgr,
        json={"phone": "+91 9822222222"},
    )
    assert dup.status_code == 409

    # Owner edits details including dateOfBirth alias, tier, loyaltyPoints, email, notes
    upd = client.put(
        f"/api/v1/customers/{cid1}",
        headers=headers_mgr,
        json={
            "name": "Priya Nair",
            "phone": "+91 9833333333",
            "email": "priya.nair@test.com",
            "gender": "Female",
            "dateOfBirth": "1996-05-14",
            "vipTier": "Gold Member",
            "loyaltyPoints": 250,
            "formulaNotes": "Ammonia-free gloss",
        },
    )
    assert upd.status_code == 200
    data = upd.json()
    assert data["name"] == "Priya Nair"
    assert data["phone"] == "+91 9833333333"
    assert data["email"] == "priya.nair@test.com"
    assert data["birthday"] == "1996-05-14"
    assert data["vipTier"] == "Gold Member"
    assert data["loyaltyPoints"] == 250
    assert data["formulaNotes"] == "Ammonia-free gloss"
