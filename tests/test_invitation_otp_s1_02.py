"""S1-02 Regression & Security Tests for Receptionist Invitations and OTP Verification."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import pytest

from app.core.models import (
    BranchModel,
    InvitationModel,
    OTPModel,
    SalonModel,
    StaffModel,
    UserModel,
)
from app.core.security import (
    create_access_token,
    hash_invitation_token,
    hash_password,
    reset_rate_limits,
)


@pytest.fixture(autouse=True)
def _reset_limits():
    reset_rate_limits()
    yield
    reset_rate_limits()


@pytest.fixture
def mock_email(monkeypatch):
    import app.api.v1.router as router_mod
    captured = {"otps": [], "invites": []}

    def fake_invite(**kwargs):
        captured["invites"].append(kwargs)
        return {"sent": True, "id": "mock_inv", "error": None}

    def fake_otp(to_email, user_name, otp_code):
        captured["otps"].append({"email": to_email, "otp": otp_code})
        return {"sent": True, "id": "mock_otp", "error": None}

    monkeypatch.setattr(router_mod, "send_staff_invitation_email", fake_invite)
    monkeypatch.setattr(router_mod, "send_otp_email", fake_otp)
    return captured


def _create_invite(client, token_mgr, email, branch_id=None, role=None):
    body = {"email": email}
    if branch_id is not None:
        body["branchId"] = branch_id
    if role is not None:
        body["role"] = role
    return client.post(
        "/api/v1/invitations",
        headers={"Authorization": f"Bearer {token_mgr}"},
        json=body,
    )


def test_1_to_3_invitation_creation_rbac_and_token_hashing(client, db_session, seed_test_data, mock_email):
    # 1. Owner/SALON_MANAGER can create a valid receptionist invitation
    resp = _create_invite(client, seed_test_data["token_mgr_a"], "rec.new@lumiere.com")
    assert resp.status_code == 200
    data = resp.json()
    raw_token = data["invitation"]["token"]
    assert raw_token

    # Token is stored ONLY as SHA-256 hash in DB, never plaintext
    inv_row = db_session.query(InvitationModel).filter(InvitationModel.id == data["invitation"]["id"]).first()
    assert inv_row is not None
    assert inv_row.token != raw_token
    assert inv_row.token == hash_invitation_token(raw_token)
    assert inv_row.role == "SALON_RECEPTIONIST"

    # 2. Receptionist cannot create unauthorized invitations
    rec_resp = _create_invite(client, seed_test_data["token_rec_a"], "rogue@lumiere.com")
    assert rec_resp.status_code == 403

    # 3. Unauthenticated invitation creation is rejected
    unauth_resp = client.post("/api/v1/invitations", json={"email": "anon@lumiere.com"})
    assert unauth_resp.status_code == 401


def test_4_to_7_otp_hardcoded_missing_invalid_expired_rejected(client, db_session, seed_test_data, mock_email):
    inv_resp = _create_invite(client, seed_test_data["token_mgr_a"], "otp.test@lumiere.com")
    token = inv_resp.json()["invitation"]["token"]

    otp_req = client.post("/api/v1/invitations/request-otp", json={"token": token, "name": "Otp User"})
    assert otp_req.status_code == 200
    real_otp = mock_email["otps"][-1]["otp"]

    # 4. Hardcoded OTP values (123456, 000000) rejected
    for hardcoded in ("123456", "000000"):
        if hardcoded == real_otp:
            continue
        r = client.post(
            "/api/v1/invitations/accept",
            json={"token": token, "name": "Otp User", "password": "password123", "otp": hardcoded},
        )
        assert r.status_code == 400

    # 5. Missing OTP rejected
    r_missing = client.post(
        "/api/v1/invitations/accept",
        json={"token": token, "name": "Otp User", "password": "password123"},
    )
    assert r_missing.status_code == 400

    # 6. Invalid OTP rejected
    bad_otp = "999999" if real_otp != "999999" else "888888"
    r_invalid = client.post(
        "/api/v1/invitations/accept",
        json={"token": token, "name": "Otp User", "password": "password123", "otp": bad_otp},
    )
    assert r_invalid.status_code == 400

    # 7. Expired OTP rejected
    db_session.query(OTPModel).filter(OTPModel.email == "otp.test@lumiere.com").update(
        {"expires_at": datetime.utcnow() - timedelta(minutes=1)}
    )
    db_session.commit()
    r_expired = client.post(
        "/api/v1/invitations/accept",
        json={"token": token, "name": "Otp User", "password": "password123", "otp": real_otp},
    )
    assert r_expired.status_code == 400


def test_8_to_10_otp_reuse_attempt_limit_and_resend_cooldown(client, db_session, seed_test_data, mock_email):
    inv_resp = _create_invite(client, seed_test_data["token_mgr_a"], "otp.limits@lumiere.com")
    token = inv_resp.json()["invitation"]["token"]

    assert client.post("/api/v1/invitations/request-otp", json={"token": token}).status_code == 200
    first_otp = mock_email["otps"][-1]["otp"]

    # 10. Resend cooldown (30s) enforced
    cooldown_resp = client.post("/api/v1/invitations/request-otp", json={"token": token})
    assert cooldown_resp.status_code == 429

    # Bypass cooldown by backdating created_at, then issue a second OTP and verify first OTP is invalidated
    db_session.query(OTPModel).filter(OTPModel.email == "otp.limits@lumiere.com").update(
        {"created_at": datetime.utcnow() - timedelta(seconds=35)}
    )
    db_session.commit()
    assert client.post("/api/v1/invitations/request-otp", json={"token": token}).status_code == 200
    second_otp = mock_email["otps"][-1]["otp"]

    if first_otp != second_otp:
        # 8. Previous/reused OTP cannot be used once superseded
        r_old = client.post(
            "/api/v1/invitations/accept",
            json={"token": token, "name": "Limit User", "password": "password123", "otp": first_otp},
        )
        assert r_old.status_code == 400

    # 9. OTP attempt limit (5) enforced
    wrong_otp = "111111" if second_otp != "111111" else "222222"
    for _ in range(5):
        r_try = client.post(
            "/api/v1/invitations/accept",
            json={"token": token, "name": "Limit User", "password": "password123", "otp": wrong_otp},
        )
        assert r_try.status_code == 400

    # Even the real OTP is now locked out after 5 failed attempts
    r_locked = client.post(
        "/api/v1/invitations/accept",
        json={"token": token, "name": "Limit User", "password": "password123", "otp": second_otp},
    )
    assert r_locked.status_code == 400


def test_11_to_13_invalid_expired_mismatched_email_and_universal_link_blocked(client, db_session, seed_test_data, mock_email):
    # 11. Invalid invitation token rejected (including Universal Salon ID/slug)
    assert client.get("/api/v1/invitations/nonexistent-token-123").status_code == 404
    assert client.get(f"/api/v1/invitations/{seed_test_data['salon_a'].id}").status_code == 404
    assert client.get(f"/api/v1/invitations/{seed_test_data['salon_a'].slug}").status_code == 404

    inv_resp = _create_invite(client, seed_test_data["token_mgr_a"], "bound@lumiere.com")
    token = inv_resp.json()["invitation"]["token"]
    assert client.post("/api/v1/invitations/request-otp", json={"token": token}).status_code == 200
    otp_code = mock_email["otps"][-1]["otp"]

    # 13. Email mismatch rejected on OTP request and accept
    assert client.post(
        "/api/v1/invitations/request-otp",
        json={"token": token, "email": "attacker@evil.com"},
    ).status_code == 400
    assert client.post(
        "/api/v1/invitations/accept",
        json={"token": token, "email": "attacker@evil.com", "name": "Evil", "password": "password123", "otp": otp_code},
    ).status_code == 400

    # 12. Expired invitation rejected (and NOT auto-renewed by lookup!)
    db_session.query(InvitationModel).filter(
        InvitationModel.token == hash_invitation_token(token)
    ).update({"expires_at": datetime.utcnow() - timedelta(minutes=5)})
    db_session.commit()

    assert client.get(f"/api/v1/invitations/{token}").status_code == 404
    assert client.post("/api/v1/invitations/request-otp", json={"token": token}).status_code == 400
    assert client.post(
        "/api/v1/invitations/accept",
        json={"token": token, "name": "Bound User", "password": "password123", "otp": otp_code},
    ).status_code == 400


def test_14_to_16_existing_user_must_authenticate_and_match_email(client, db_session, seed_test_data, mock_email):
    rec = seed_test_data["rec_a"]
    inv_resp = _create_invite(client, seed_test_data["token_mgr_a"], rec.email)
    assert inv_resp.status_code == 200
    token = inv_resp.json()["invitation"]["token"]

    assert client.post("/api/v1/invitations/request-otp", json={"token": token}).status_code == 200
    otp_code = mock_email["otps"][-1]["otp"]

    # 14 & 16. Existing user without Bearer auth cannot accept or receive a JWT
    unauth_accept = client.post(
        "/api/v1/invitations/accept",
        json={"token": token, "otp": otp_code},
    )
    assert unauth_accept.status_code == 401
    assert "token" not in unauth_accept.json()

    # 15. Existing user authenticated as a DIFFERENT user cannot accept
    wrong_user_accept = client.post(
        "/api/v1/invitations/accept",
        headers={"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"},
        json={"token": token, "otp": otp_code},
    )
    assert wrong_user_accept.status_code == 403


def test_17_and_18_replay_replacement_and_concurrent_acceptance(client, db_session, seed_test_data, mock_email, tmp_path):
    # Replacement invalidates previous invitation for same email
    inv1 = _create_invite(client, seed_test_data["token_mgr_a"], "replace@lumiere.com")
    tok1 = inv1.json()["invitation"]["token"]
    inv2 = _create_invite(client, seed_test_data["token_mgr_a"], "replace@lumiere.com")
    tok2 = inv2.json()["invitation"]["token"]

    assert client.get(f"/api/v1/invitations/{tok1}").status_code == 404
    assert client.get(f"/api/v1/invitations/{tok2}").status_code == 200

    # 18. Concurrent acceptance allows only ONE consumption
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from fastapi.testclient import TestClient
    from app.main import app
    from app.core.database import Base, get_db

    db_file = tmp_path / "concurrent_invite.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    raw_tok = "concurrent_invite_raw_token_xyz"
    with SessionLocal() as s:
        salon = SalonModel(id="sln_inv_conc", name="Concurrent Inv Salon", slug="conc-inv")
        s.add(salon)
        s.flush()
        inv = InvitationModel(
            id="inv_conc_1",
            salon_id=salon.id,
            email="conc.rec@lumiere.com",
            role="SALON_RECEPTIONIST",
            token=hash_invitation_token(raw_tok),
            expires_at=datetime.utcnow() + timedelta(hours=48),
            is_accepted=False,
            is_revoked=False,
        )
        otp = OTPModel(
            email="conc.rec@lumiere.com",
            otp_hash=hash_password("739201"),
            expires_at=datetime.utcnow() + timedelta(minutes=10),
            attempts=0,
            is_used=False,
        )
        s.add_all([inv, otp])
        s.commit()

    def override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    prev_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        barrier = threading.Barrier(2)

        def worker(worker_name: str) -> int:
            c = TestClient(app)
            barrier.wait(timeout=5)
            resp = c.post(
                "/api/v1/invitations/accept",
                json={
                    "token": raw_tok,
                    "name": worker_name,
                    "password": "password123",
                    "otp": "739201",
                },
            )
            return resp.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(worker, ["Worker One", "Worker Two"]))

        assert sorted(statuses) == [200, 400]
    finally:
        if prev_override is not None:
            app.dependency_overrides[get_db] = prev_override
        else:
            app.dependency_overrides.pop(get_db, None)
        engine.dispose()


def test_19_to_21_role_branch_cross_tenant_and_no_partial_records(client, db_session, seed_test_data, mock_email):
    salon_a = seed_test_data["salon_a"]
    salon_b = seed_test_data["salon_b"]
    branch_b = BranchModel(id="brn_b_1", salon_id=salon_b.id, name="Salon B Branch")
    branch_a1 = BranchModel(id="brn_a_1", salon_id=salon_a.id, name="Salon A Branch 1")
    branch_a2 = BranchModel(id="brn_a_2", salon_id=salon_a.id, name="Salon A Branch 2")
    db_session.add_all([branch_b, branch_a1, branch_a2])
    db_session.commit()

    # 20a. Cannot invite with a branch from another salon
    cross_branch = _create_invite(client, seed_test_data["token_mgr_a"], "cross@lumiere.com", branch_id=branch_b.id)
    assert cross_branch.status_code == 400

    # 20b. Branch-scoped manager cannot invite to another branch
    scoped_mgr = UserModel(
        id="usr_scoped_mgr",
        salon_id=salon_a.id,
        branch_id=branch_a1.id,
        name="Scoped Manager",
        email="scoped.mgr@lumiere.com",
        password_hash=hash_password("password123"),
        role="SALON_MANAGER",
    )
    db_session.add(scoped_mgr)
    db_session.commit()
    scoped_tok = create_access_token({"sub": scoped_mgr.id, "role": "SALON_MANAGER", "tv": 1})
    assert _create_invite(client, scoped_tok, "other.br@lumiere.com", branch_id=branch_a2.id).status_code == 403

    # 19. Supplied role=MASTER_ADMIN / SALON_MANAGER is ignored; backend forces SALON_RECEPTIONIST
    inv_resp = _create_invite(
        client,
        seed_test_data["token_mgr_a"],
        "forced.role@lumiere.com",
        branch_id=branch_a1.id,
        role="MASTER_ADMIN",
    )
    assert inv_resp.status_code == 200
    token = inv_resp.json()["invitation"]["token"]
    assert inv_resp.json()["invitation"]["role"] == "SALON_RECEPTIONIST"

    # 21. Failed acceptance (wrong OTP / missing OTP) creates ZERO UserModel or StaffModel records
    assert client.post(
        "/api/v1/invitations/accept",
        json={"token": token, "name": "Partial Check", "password": "password123", "otp": "000000"},
    ).status_code == 400
    assert db_session.query(UserModel).filter(UserModel.email == "forced.role@lumiere.com").first() is None
    assert db_session.query(StaffModel).filter(StaffModel.email == "forced.role@lumiere.com").first() is None

    # Public lookup minimizes sensitive fields (no salonId, branchId, or user records)
    lookup = client.get(f"/api/v1/invitations/{token}").json()
    assert "salonId" not in lookup
    assert "branchId" not in lookup
    assert lookup["branchName"] == "Salon A Branch 1"


def test_22_and_23_legitimate_new_and_existing_user_flows(client, db_session, seed_test_data, mock_email):
    salon_a = seed_test_data["salon_a"]
    branch_a = BranchModel(id="brn_a_main", salon_id=salon_a.id, name="Indiranagar Flagship")
    db_session.add(branch_a)
    db_session.commit()

    # 22. Legitimate new receptionist onboarding succeeds
    inv_new = _create_invite(client, seed_test_data["token_mgr_a"], "new.rec@lumiere.com", branch_id=branch_a.id)
    tok_new = inv_new.json()["invitation"]["token"]
    assert client.post("/api/v1/invitations/request-otp", json={"token": tok_new}).status_code == 200
    otp_new = mock_email["otps"][-1]["otp"]

    acc_new = client.post(
        "/api/v1/invitations/accept",
        json={
            "token": tok_new,
            "name": "Meera Nair",
            "phone": "+919800099999",
            "password": "strongPassword123",
            "otp": otp_new,
        },
    )
    assert acc_new.status_code == 200
    assert acc_new.json()["user"]["role"] == "SALON_RECEPTIONIST"
    assert acc_new.json()["user"]["branchId"] == branch_a.id
    assert acc_new.json()["token"]

    # 23. Legitimate existing-user invitation acceptance succeeds after authentication + OTP
    rec_a = seed_test_data["rec_a"]
    inv_ex = _create_invite(client, seed_test_data["token_mgr_a"], rec_a.email, branch_id=branch_a.id)
    assert inv_ex.status_code == 200
    tok_ex = inv_ex.json()["invitation"]["token"]

    assert client.post("/api/v1/invitations/request-otp", json={"token": tok_ex}).status_code == 200
    otp_ex = mock_email["otps"][-1]["otp"]

    acc_ex = client.post(
        "/api/v1/invitations/accept",
        headers={"Authorization": f"Bearer {seed_test_data['token_rec_a']}"},
        json={"token": tok_ex, "otp": otp_ex},
    )
    assert acc_ex.status_code == 200
    assert acc_ex.json()["user"]["role"] == "SALON_RECEPTIONIST"
    assert acc_ex.json()["user"]["branchId"] == branch_a.id


def test_24_otp_delivery_failure_fails_closed_and_no_otp_in_logs(client, seed_test_data, monkeypatch, capsys):
    # Without RESEND_API_KEY, OTP request must fail closed (502) and never log OTP code
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    inv_resp = _create_invite(client, seed_test_data["token_mgr_a"], "failclosed@lumiere.com")
    token = inv_resp.json()["invitation"]["token"]

    otp_req = client.post("/api/v1/invitations/request-otp", json={"token": token})
    assert otp_req.status_code == 502
    assert "dev_otp" not in otp_req.json()

    captured_out = capsys.readouterr().out
    assert "verification code" not in captured_out.lower()
