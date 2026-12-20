"""S1-01 Regression & Security Tests for JWT Verification, Identity, and Provisioning."""

import base64
import json
from datetime import datetime, timedelta
from jose import jwt

from app.core.models import UserModel, SalonModel
from app.core.security import (
    SECRET_KEY,
    ALGORITHM,
    DEFAULT_LEGACY_NO_ISS_SUNSET_UTC,
    create_access_token,
    decode_access_token,
    hash_password,
    is_legacy_no_iss_allowed,
)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def test_1_valid_signed_access_token(client, seed_test_data):
    headers = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    resp = client.get("/api/v1/auth/me", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["user"]["id"] == seed_test_data["mgr_a"].id
    assert resp.json()["user"]["role"] == "SALON_MANAGER"


def test_2_invalid_signature_rejected(client, seed_test_data):
    valid = seed_test_data["token_mgr_a"]
    parts = valid.split(".")
    tampered_sig = parts[2][:-4] + ("AAAA" if parts[2][-4:] != "AAAA" else "BBBB")
    bad_token = f"{parts[0]}.{parts[1]}.{tampered_sig}"

    assert decode_access_token(bad_token) is None
    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {bad_token}"})
    assert resp.status_code == 401


def test_3_expired_token_rejected(client, seed_test_data):
    expired = create_access_token(
        {"sub": seed_test_data["mgr_a"].id, "role": "SALON_MANAGER"},
        expires_delta=timedelta(seconds=-10),
    )
    assert decode_access_token(expired) is None
    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {expired}"})
    assert resp.status_code == 401


def test_4_tampered_payload_rejected(client, seed_test_data):
    valid = seed_test_data["token_rec_a"]
    header_b64, _, sig_b64 = valid.split(".")
    forged_payload = {
        "sub": seed_test_data["mgr_a"].id,
        "role": "MASTER_ADMIN",
        "exp": int((datetime.utcnow() + timedelta(hours=1)).timestamp()),
    }
    tampered = f"{header_b64}.{_b64url(json.dumps(forged_payload).encode())}.{sig_b64}"

    assert decode_access_token(tampered) is None
    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tampered}"})
    assert resp.status_code == 401


def test_5_missing_required_identity_claim_rejected(client, seed_test_data):
    no_sub = create_access_token({"email": seed_test_data["mgr_a"].email, "role": "SALON_MANAGER"})
    assert decode_access_token(no_sub) is None
    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {no_sub}"})
    assert resp.status_code == 401


def test_6_unsupported_algorithm_rejected(client, seed_test_data):
    # Unsigned alg=none token with supabase/authenticated claims (SEC-01 exploit vector)
    header = _b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    payload = _b64url(json.dumps({
        "sub": seed_test_data["mgr_a"].id,
        "email": seed_test_data["mgr_a"].email,
        "aud": "authenticated",
        "iss": "supabase",
        "exp": int((datetime.utcnow() + timedelta(days=1)).timestamp()),
    }).encode())
    alg_none_token = f"{header}.{payload}."

    assert decode_access_token(alg_none_token) is None
    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {alg_none_token}"})
    assert resp.status_code == 401

    # HS512 signed token also rejected
    hs512_token = jwt.encode(
        {
            "sub": seed_test_data["mgr_a"].id,
            "exp": datetime.utcnow() + timedelta(hours=1),
        },
        SECRET_KEY,
        algorithm="HS512",
    )
    assert decode_access_token(hs512_token) is None
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {hs512_token}"}).status_code == 401


def test_7_token_signed_with_wrong_key_rejected(client, seed_test_data):
    wrong_key_token = jwt.encode(
        {
            "sub": seed_test_data["mgr_a"].id,
            "email": seed_test_data["mgr_a"].email,
            "aud": "authenticated",
            "iss": "https://fake.supabase.co/auth/v1",
            "exp": datetime.utcnow() + timedelta(days=1),
        },
        "attacker_arbitrary_signing_secret",
        algorithm=ALGORITHM,
    )
    assert decode_access_token(wrong_key_token) is None
    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {wrong_key_token}"})
    assert resp.status_code == 401


def test_8_forged_master_admin_role_claim_cannot_escalate(client, seed_test_data):
    # Even with a legitimately signed token for a receptionist, claiming role=MASTER_ADMIN in JWT must not grant admin access
    forged_role_token = create_access_token({
        "sub": seed_test_data["rec_a"].id,
        "role": "MASTER_ADMIN",
        "salon_id": seed_test_data["salon_a"].id,
        "tv": int(getattr(seed_test_data["rec_a"], "token_version", 1) or 1),
    })
    headers = {"Authorization": f"Bearer {forged_role_token}"}
    me_resp = client.get("/api/v1/auth/me", headers=headers)
    assert me_resp.status_code == 200
    assert me_resp.json()["user"]["role"] == "SALON_RECEPTIONIST"

    admin_resp = client.get("/api/v1/admin/salons", headers=headers)
    assert admin_resp.status_code == 403


def test_9_deleted_user_rejected(client, db_session, seed_test_data):
    token = seed_test_data["token_rec_a"]
    user_id = seed_test_data["rec_a"].id
    db_session.query(UserModel).filter(UserModel.id == user_id).delete()
    db_session.commit()

    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_10_unauthorized_salon_provisioning_blocked(client, db_session, seed_test_data):
    # Token with unknown sub + user_metadata trying to auto-provision into Salon B as MASTER_ADMIN
    forged_prov = jwt.encode(
        {
            "sub": "usr_attacker_new",
            "email": "attacker@evil.com",
            "aud": "authenticated",
            "iss": "supabase",
            "user_metadata": {
                "salon_id": seed_test_data["salon_b"].id,
                "role": "MASTER_ADMIN",
                "name": "Attacker",
            },
            "exp": datetime.utcnow() + timedelta(days=1),
        },
        "attacker_secret",
        algorithm=ALGORITHM,
    )
    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {forged_prov}"})
    assert resp.status_code == 401
    assert db_session.query(UserModel).filter(UserModel.email == "attacker@evil.com").first() is None

    # Even if signed with SECRET_KEY, unknown sub must not auto-provision
    signed_unknown = create_access_token({
        "sub": "usr_nonexistent",
        "email": "ghost@evil.com",
        "user_metadata": {"salon_id": seed_test_data["salon_b"].id, "role": "MASTER_ADMIN"},
    })
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {signed_unknown}"}).status_code == 401
    assert db_session.query(UserModel).filter(UserModel.email == "ghost@evil.com").first() is None


def test_11_access_token_cannot_be_used_for_password_reset(client, seed_test_data):
    resp = client.post(
        "/api/v1/auth/reset-password",
        json={"token": seed_test_data["token_mgr_a"], "new_password": "hackedpassword123"},
    )
    assert resp.status_code == 400


def test_12_password_reset_rejects_invalid_and_expired_tokens_and_single_use(client, db_session, seed_test_data):
    mgr = seed_test_data["mgr_a"]

    # Expired reset token
    expired_reset = create_access_token(
        {"sub": mgr.id, "purpose": "password_reset"},
        expires_delta=timedelta(minutes=-5),
    )
    assert client.post(
        "/api/v1/auth/reset-password",
        json={"token": expired_reset, "new_password": "newpassword123"},
    ).status_code == 400

    # Forged unverified reset token
    forged_reset = jwt.encode(
        {
            "sub": mgr.id,
            "purpose": "password_reset",
            "aud": "authenticated",
            "exp": datetime.utcnow() + timedelta(hours=1),
        },
        "wrong_key",
        algorithm=ALGORITHM,
    )
    assert client.post(
        "/api/v1/auth/reset-password",
        json={"token": forged_reset, "new_password": "newpassword123"},
    ).status_code == 400

    # Valid reset token works once and cannot be used as bearer access token or replayed
    import hashlib
    pwd_fp = hashlib.sha256((mgr.password_hash or "").encode("utf-8")).hexdigest()[:12]
    valid_reset = create_access_token(
        {"sub": mgr.id, "purpose": "password_reset", "pwd_fp": pwd_fp},
        expires_delta=timedelta(hours=1),
    )
    # Reset token cannot be used as Bearer access token
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {valid_reset}"}).status_code == 401

    ok_reset = client.post(
        "/api/v1/auth/reset-password",
        json={"token": valid_reset, "new_password": "updatedPassword123"},
    )
    assert ok_reset.status_code == 200

    # Replay of same reset token fails
    assert client.post(
        "/api/v1/auth/reset-password",
        json={"token": valid_reset, "new_password": "anotherPassword123"},
    ).status_code == 400


def test_13_legitimate_owner_receptionist_and_master_admin_logins_work(client, db_session, seed_test_data):
    # Owner login
    owner_login = client.post(
        "/api/v1/auth/login",
        json={"email": "manager@lumiere.com", "password": "password123"},
    )
    assert owner_login.status_code == 200
    assert owner_login.json()["user"]["role"] == "SALON_MANAGER"

    # Receptionist login
    rec_login = client.post(
        "/api/v1/auth/login",
        json={"email": "reception@lumiere.com", "password": "password123"},
    )
    assert rec_login.status_code == 200
    assert rec_login.json()["user"]["role"] == "SALON_RECEPTIONIST"

    # Master Admin login
    salon = seed_test_data["salon_a"]
    admin_user = UserModel(
        id="usr_master_admin_1",
        salon_id=salon.id,
        name="Platform Admin",
        email="platform.admin@ruvexi.test",
        password_hash=hash_password("AdminPass123!"),
        role="MASTER_ADMIN",
    )
    db_session.add(admin_user)
    db_session.commit()

    admin_login = client.post(
        "/api/v1/auth/login",
        json={"email": "platform.admin@ruvexi.test", "password": "AdminPass123!"},
    )
    assert admin_login.status_code == 200
    admin_token = admin_login.json()["token"]
    assert admin_login.json()["user"]["role"] == "MASTER_ADMIN"
    assert client.get("/api/v1/admin/salons", headers={"Authorization": f"Bearer {admin_token}"}).status_code == 200


def test_14_supabase_trust_boundary_separation(client, seed_test_data, monkeypatch):
    from app.core.security import decode_supabase_token, TOKEN_ISSUER

    supa_secret = "super-secret-supabase-jwt-signing-key-test"
    supa_url = "https://exampleproj.supabase.co"
    expected_iss = f"{supa_url}/auth/v1"
    monkeypatch.setenv("SUPABASE_JWT_SECRET", supa_secret)
    monkeypatch.setenv("SUPABASE_URL", supa_url)

    valid_supa_token = jwt.encode(
        {
            "sub": seed_test_data["mgr_a"].id,
            "aud": "authenticated",
            "iss": expected_iss,
            "exp": datetime.utcnow() + timedelta(hours=1),
        },
        supa_secret,
        algorithm=ALGORITHM,
    )
    # Accepted by Supabase path only, never by RUVEXI primary path
    assert decode_access_token(valid_supa_token) is None
    assert decode_supabase_token(valid_supa_token)["sub"] == seed_test_data["mgr_a"].id
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {valid_supa_token}"}).status_code == 200

    # RUVEXI token is rejected by Supabase path
    assert decode_supabase_token(seed_test_data["token_mgr_a"]) is None

    # Wrong issuer / wrong audience rejected by Supabase path
    wrong_iss = jwt.encode(
        {
            "sub": seed_test_data["mgr_a"].id,
            "aud": "authenticated",
            "iss": "https://other.supabase.co/auth/v1",
            "exp": datetime.utcnow() + timedelta(hours=1),
        },
        supa_secret,
        algorithm=ALGORITHM,
    )
    assert decode_supabase_token(wrong_iss) is None
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {wrong_iss}"}).status_code == 401

    wrong_aud = jwt.encode(
        {
            "sub": seed_test_data["mgr_a"].id,
            "aud": "anon",
            "iss": expected_iss,
            "exp": datetime.utcnow() + timedelta(hours=1),
        },
        supa_secret,
        algorithm=ALGORITHM,
    )
    assert decode_supabase_token(wrong_aud) is None

    # Supabase-signed password_reset token MUST be rejected by both paths and /reset-password
    import hashlib
    pwd_fp = hashlib.sha256((seed_test_data["mgr_a"].password_hash or "").encode("utf-8")).hexdigest()[:12]
    supa_reset = jwt.encode(
        {
            "sub": seed_test_data["mgr_a"].id,
            "aud": "authenticated",
            "iss": expected_iss,
            "purpose": "password_reset",
            "pwd_fp": pwd_fp,
            "exp": datetime.utcnow() + timedelta(hours=1),
        },
        supa_secret,
        algorithm=ALGORITHM,
    )
    assert decode_supabase_token(supa_reset) is None
    assert decode_access_token(supa_reset, expected_purpose="password_reset") is None
    assert client.post(
        "/api/v1/auth/reset-password",
        json={"token": supa_reset, "new_password": "hackedPassword123"},
    ).status_code == 400


def test_15_legacy_no_iss_compatibility_policy(seed_test_data, monkeypatch):
    legacy_token = jwt.encode(
        {
            "sub": seed_test_data["mgr_a"].id,
            "exp": datetime.utcnow() + timedelta(hours=1),
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    # Allowed when compatibility policy is enabled and before sunset
    monkeypatch.setenv("ALLOW_LEGACY_NO_ISS_TOKENS", "true")
    monkeypatch.setenv("LEGACY_NO_ISS_SUNSET_UTC", "2099-01-01T00:00:00Z")
    assert decode_access_token(legacy_token) is not None

    # Rejected if disabled
    monkeypatch.setenv("ALLOW_LEGACY_NO_ISS_TOKENS", "false")
    assert decode_access_token(legacy_token) is None

    # Rejected if past sunset or malformed sunset
    monkeypatch.setenv("ALLOW_LEGACY_NO_ISS_TOKENS", "true")
    monkeypatch.setenv("LEGACY_NO_ISS_SUNSET_UTC", "2020-01-01T00:00:00Z")
    assert decode_access_token(legacy_token) is None

    monkeypatch.setenv("LEGACY_NO_ISS_SUNSET_UTC", "not-a-date")
    assert decode_access_token(legacy_token) is None

    # Legacy no-iss token NEVER allowed for password_reset even when compat is enabled
    monkeypatch.setenv("LEGACY_NO_ISS_SUNSET_UTC", "2099-01-01T00:00:00Z")
    legacy_reset = jwt.encode(
        {
            "sub": seed_test_data["mgr_a"].id,
            "purpose": "password_reset",
            "pwd_fp": "1234567890ab",
            "exp": datetime.utcnow() + timedelta(hours=1),
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    assert decode_access_token(legacy_reset, expected_purpose="password_reset") is None


def test_16_password_reset_requires_pwd_fp_and_revokes_existing_sessions(client, seed_test_data):
    mgr = seed_test_data["mgr_a"]
    # Login to obtain a real token with tv=1
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": mgr.email, "password": "password123"},
    )
    assert login_resp.status_code == 200
    old_session_token = login_resp.json()["token"]
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_session_token}"}).status_code == 200

    # Reset token missing pwd_fp must be rejected
    no_fp_reset = create_access_token(
        {"sub": mgr.id, "purpose": "password_reset"},
        expires_delta=timedelta(hours=1),
    )
    assert client.post(
        "/api/v1/auth/reset-password",
        json={"token": no_fp_reset, "new_password": "newValidPassword123"},
    ).status_code == 400

    # Valid reset succeeds and invalidates old_session_token
    import hashlib
    pwd_fp = hashlib.sha256((mgr.password_hash or "").encode("utf-8")).hexdigest()[:12]
    valid_reset = create_access_token(
        {"sub": mgr.id, "purpose": "password_reset", "pwd_fp": pwd_fp},
        expires_delta=timedelta(hours=1),
    )
    assert client.post(
        "/api/v1/auth/reset-password",
        json={"token": valid_reset, "new_password": "newValidPassword123"},
    ).status_code == 200

    # Existing session token issued before password change is now rejected
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_session_token}"}).status_code == 401


def test_17_password_reset_concurrent_requests_only_one_succeeds(tmp_path):
    import hashlib
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from fastapi.testclient import TestClient
    from app.main import app
    from app.core.database import Base, get_db

    db_file = tmp_path / "concurrent_reset.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    with SessionLocal() as setup_db:
        salon = SalonModel(id="sln_conc", name="Concurrent Salon", slug="conc-salon")
        setup_db.add(salon)
        setup_db.flush()
        user = UserModel(
            id="usr_conc",
            salon_id=salon.id,
            name="Concurrent User",
            email="conc@lumiere.com",
            password_hash=hash_password("initialPass123"),
            role="SALON_MANAGER",
            is_active=True,
            token_version=1,
        )
        setup_db.add(user)
        setup_db.commit()
        pwd_fp = hashlib.sha256(user.password_hash.encode("utf-8")).hexdigest()[:12]

    reset_token = create_access_token(
        {"sub": "usr_conc", "purpose": "password_reset", "pwd_fp": pwd_fp},
        expires_delta=timedelta(hours=1),
    )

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

        def worker(new_pw: str) -> int:
            c = TestClient(app)
            barrier.wait(timeout=5)
            resp = c.post(
                "/api/v1/auth/reset-password",
                json={"token": reset_token, "new_password": new_pw},
            )
            return resp.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(worker, ["concurrentPw1!", "concurrentPw2!"]))

        assert sorted(statuses) == [200, 400]
    finally:
        if prev_override is not None:
            app.dependency_overrides[get_db] = prev_override
        else:
            app.dependency_overrides.pop(get_db, None)
        engine.dispose()


def test_18_deactivated_account_and_logout_all_revocation(client, db_session, seed_test_data):
    mgr = seed_test_data["mgr_a"]
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": mgr.email, "password": "password123"},
    )
    assert login_resp.status_code == 200
    token = login_resp.json()["token"]

    # logout-all revokes existing session immediately
    logout_resp = client.post("/api/v1/auth/logout-all", headers={"Authorization": f"Bearer {token}"})
    assert logout_resp.status_code == 200
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401

    # Re-login gets fresh session with new token_version
    relogin = client.post(
        "/api/v1/auth/login",
        json={"email": mgr.email, "password": "password123"},
    )
    assert relogin.status_code == 200
    fresh_token = relogin.json()["token"]
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {fresh_token}"}).status_code == 200

    # Deactivating account immediately blocks API access and login
    mgr.is_active = False
    db_session.commit()
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {fresh_token}"}).status_code == 401
    assert client.post(
        "/api/v1/auth/login",
        json={"email": mgr.email, "password": "password123"},
    ).status_code == 403


def test_19_supabase_tokens_respect_session_revocation(client, seed_test_data, monkeypatch):
    supa_secret = "super-secret-supabase-jwt-signing-key-test"
    supa_url = "https://exampleproj.supabase.co"
    expected_iss = f"{supa_url}/auth/v1"
    monkeypatch.setenv("SUPABASE_JWT_SECRET", supa_secret)
    monkeypatch.setenv("SUPABASE_URL", supa_url)

    from datetime import timezone
    mgr = seed_test_data["mgr_a"]
    now = datetime.now(timezone.utc)
    old_supa_token = jwt.encode(
        {
            "sub": mgr.id,
            "aud": "authenticated",
            "iss": expected_iss,
            "iat": int((now - timedelta(seconds=30)).timestamp()),
            "exp": now + timedelta(hours=1),
        },
        supa_secret,
        algorithm=ALGORITHM,
    )
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_supa_token}"}).status_code == 200

    # Revoke all sessions via /auth/logout-all (can be called with the Supabase token itself)
    assert client.post("/api/v1/auth/logout-all", headers={"Authorization": f"Bearer {old_supa_token}"}).status_code == 200

    # Old Supabase token issued before revocation is now rejected
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_supa_token}"}).status_code == 401

    # Fresh Supabase token issued after revocation is accepted
    future_now = datetime.now(timezone.utc) + timedelta(seconds=5)
    new_supa_token = jwt.encode(
        {
            "sub": mgr.id,
            "aud": "authenticated",
            "iss": expected_iss,
            "iat": int(future_now.timestamp()),
            "exp": future_now + timedelta(hours=1),
        },
        supa_secret,
        algorithm=ALGORITHM,
    )
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_supa_token}"}).status_code == 200


def test_20_legacy_no_iss_december_7_2026_sunset_boundary(seed_test_data, monkeypatch):
    """PRR-02: Deterministic verification of the 2026-12-07T00:00:00Z legacy JWT sunset."""
    assert DEFAULT_LEGACY_NO_ISS_SUNSET_UTC == "2026-12-07T00:00:00Z"
    monkeypatch.delenv("ALLOW_LEGACY_NO_ISS_TOKENS", raising=False)
    monkeypatch.delenv("LEGACY_NO_ISS_SUNSET_UTC", raising=False)

    before_sunset = datetime(2026, 12, 6, 23, 59, 59)
    at_sunset = datetime(2026, 12, 7, 0, 0, 0)
    after_sunset = datetime(2026, 12, 7, 0, 0, 1)

    assert is_legacy_no_iss_allowed(now=before_sunset) is True
    assert is_legacy_no_iss_allowed(now=at_sunset) is False
    assert is_legacy_no_iss_allowed(now=after_sunset) is False

    # Disabling ALLOW_LEGACY_NO_ISS_TOKENS immediately blocks legacy iss-less tokens
    # while canonical tokens with iss="ruvexi-api" continue to work.
    monkeypatch.setenv("ALLOW_LEGACY_NO_ISS_TOKENS", "false")
    assert is_legacy_no_iss_allowed(now=before_sunset) is False

    legacy_token = jwt.encode(
        {
            "sub": seed_test_data["mgr_a"].id,
            "exp": datetime.utcnow() + timedelta(hours=1),
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    assert decode_access_token(legacy_token) is None

    canonical_token = create_access_token(
        {
            "sub": seed_test_data["mgr_a"].id,
            "tv": seed_test_data["mgr_a"].token_version,
        }
    )
    assert decode_access_token(canonical_token) is not None


def test_21_legacy_no_iss_request_level_auth_and_login_canonical_iss(client, seed_test_data, monkeypatch):
    """PRR-02A: Request-level verification of legacy JWT cutoff and canonical iss issuance on login."""
    mgr = seed_test_data["mgr_a"]

    # Login always issues canonical JWT with iss="ruvexi-api"
    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": mgr.email, "password": "password123"},
    )
    assert login_res.status_code == 200
    issued_token = login_res.json()["token"]
    unverified_claims = jwt.get_unverified_claims(issued_token)
    assert unverified_claims["iss"] == "ruvexi-api"

    # Legacy iss-less token
    legacy_token = jwt.encode(
        {
            "sub": mgr.id,
            "tv": mgr.token_version,
            "exp": datetime.utcnow() + timedelta(hours=1),
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )

    # Accepted on /auth/me when enabled and before sunset
    monkeypatch.setenv("ALLOW_LEGACY_NO_ISS_TOKENS", "true")
    monkeypatch.setenv("LEGACY_NO_ISS_SUNSET_UTC", "2099-01-01T00:00:00Z")
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {legacy_token}"}).status_code == 200

    # Rejected on /auth/me when past sunset, while canonical login token still succeeds
    monkeypatch.setenv("LEGACY_NO_ISS_SUNSET_UTC", "2020-01-01T00:00:00Z")
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {legacy_token}"}).status_code == 401
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {issued_token}"}).status_code == 200
