"""P4.2 Backend UAT Hardening, Database Isolation, Health, Integration Safety & Tenant Auth Tests.

Classification:
- Unit/Config tests: pure config/DB identity validation (no external cloud calls)
- Local DB/API tests: FastAPI TestClient backed by local SQLite test DB (not live Supabase UAT)
"""

import asyncio
from datetime import timedelta
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import (
    PROD_SUPABASE_REF,
    get_app_env,
    is_background_worker_delivery_allowed,
    is_email_delivery_disabled,
    is_razorpay_live_rejected,
    is_whatsapp_delivery_disabled,
    validate_startup_config,
    verify_database_identity,
)
from app.core.database import Base, get_db
from app.core.models import CustomerModel, SalonModel, UserModel
from app.core.security import create_access_token, hash_password
from app.main import app
from app.services.email_service import send_email_via_resend
from app.services.razorpay_service import RazorpayService
from app.services.whatsapp.scheduler import WhatsAppScheduler
from app.services.whatsapp_service import WhatsAppCloudService


# ---------------------------------------------------------------------------
# 1. Environment & Database Identity Tests (Unit)
# ---------------------------------------------------------------------------

def test_valid_environment_parsing(monkeypatch):
    for env_val in ("development", "test", "uat", "production"):
        monkeypatch.setenv("RUVEXI_ENV", env_val)
        assert get_app_env() == env_val


def test_invalid_environment_rejected(monkeypatch):
    monkeypatch.setenv("RUVEXI_ENV", "invalid_env_xyz")
    with pytest.raises(RuntimeError, match="Invalid RUVEXI_ENV"):
        get_app_env()


def test_uat_rejects_missing_or_sqlite_db(monkeypatch):
    res_empty = verify_database_identity(
        database_url="",
        supabase_url="https://uatprojref1234.supabase.co",
        expected_uat_ref="uatprojref1234",
        app_env="uat",
    )
    assert res_empty.verified is False

    res_sqlite = verify_database_identity(
        database_url="sqlite:///./Ruvexi.db",
        supabase_url="https://uatprojref1234.supabase.co",
        expected_uat_ref="uatprojref1234",
        app_env="uat",
    )
    assert res_sqlite.verified is False


def test_uat_rejects_production_supabase_ref():
    res = verify_database_identity(
        database_url=f"postgresql+psycopg2://postgres.{PROD_SUPABASE_REF}:secret@aws-0-ap-south-1.pooler.supabase.com:6543/postgres",
        supabase_url=f"https://{PROD_SUPABASE_REF}.supabase.co",
        expected_uat_ref=PROD_SUPABASE_REF,
        app_env="uat",
    )
    assert res.verified is False
    assert res.database_env == "production"


def test_uat_rejects_substring_trick_without_matching_ref():
    res = verify_database_identity(
        database_url="postgresql+psycopg2://postgres:secret@uat-fake-host.example.com:5432/postgres",
        supabase_url="https://uatprojref1234.supabase.co",
        expected_uat_ref="uatprojref1234",
        app_env="uat",
    )
    assert res.verified is False


def test_uat_verifies_matching_non_prod_refs():
    uat_ref = "uatrefabcdefgh12"
    res = verify_database_identity(
        database_url=f"postgresql+psycopg2://postgres.{uat_ref}:secret@aws-0-ap-south-1.pooler.supabase.com:6543/postgres",
        supabase_url=f"https://{uat_ref}.supabase.co",
        expected_uat_ref=uat_ref,
        app_env="uat",
    )
    assert res.verified is True
    assert res.database_env == "uat"
    assert res.project_ref_matched is True


def test_uat_startup_fail_closed_without_identity(monkeypatch):
    monkeypatch.setenv("RUVEXI_ENV", "uat")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///./Ruvexi.db")
    monkeypatch.delenv("UAT_EXPECTED_SUPABASE_REF", raising=False)
    with pytest.raises(RuntimeError, match="UAT_STARTUP_BLOCKED"):
        validate_startup_config()


# ---------------------------------------------------------------------------
# 2. Health & Readiness Endpoint Tests (Local API / Mocked Identity)
# ---------------------------------------------------------------------------

def test_health_and_ready_in_test_env(monkeypatch):
    monkeypatch.setenv("RUVEXI_ENV", "test")
    client = TestClient(app)
    res = client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "healthy"
    assert body["environment"] == "test"
    assert body["database_connected"] is True
    assert "password" not in str(body).lower()

    ready = client.get("/ready")
    assert ready.status_code == 200


def test_health_returns_503_when_uat_db_unverified(monkeypatch):
    monkeypatch.setenv("RUVEXI_ENV", "uat")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///./Ruvexi.db")
    client = TestClient(app)
    res = client.get("/health")
    assert res.status_code == 503
    body = res.json()
    assert body["status"] == "unhealthy"
    assert body["database_identity_verified"] is False


def test_health_returns_200_when_uat_identity_verified(monkeypatch):
    uat_ref = "uatrefabcdefgh12"
    monkeypatch.setenv("RUVEXI_ENV", "uat")
    monkeypatch.setenv("UAT_EXPECTED_SUPABASE_REF", uat_ref)
    monkeypatch.setenv("SUPABASE_URL", f"https://{uat_ref}.supabase.co")
    monkeypatch.setenv(
        "DATABASE_URL",
        f"postgresql+psycopg2://postgres.{uat_ref}:secret@aws-0-ap-south-1.pooler.supabase.com:6543/postgres",
    )
    client = TestClient(app)
    res = client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "healthy"
    assert body["environment"] == "uat"
    assert body["database_env"] == "uat"
    assert body["database_identity_verified"] is True


# ---------------------------------------------------------------------------
# 3. External Integration & Background Worker Kill Switches (Unit)
# ---------------------------------------------------------------------------

def test_external_integrations_blocked_in_uat(monkeypatch):
    monkeypatch.setenv("RUVEXI_ENV", "uat")
    monkeypatch.delenv("UAT_ALLOW_WHATSAPP_LIVE", raising=False)
    monkeypatch.delenv("UAT_ALLOW_EMAIL_LIVE", raising=False)
    monkeypatch.delenv("UAT_ALLOW_WORKER_DELIVERY", raising=False)
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_live_123456")

    assert is_whatsapp_delivery_disabled() is True
    assert is_email_delivery_disabled() is True
    assert is_razorpay_live_rejected() is True
    assert is_background_worker_delivery_allowed() is False

    wa = WhatsAppCloudService()
    wa_res = asyncio.run(wa.send_text_message("+919820011111", "Hello", "pnid", "tok"))
    assert wa_res["success"] is False
    assert wa_res["blocked_by_uat_guard"] is True
    assert wa_res["is_live"] is False

    email_res = send_email_via_resend("client@example.test", "Test", "<p>Hi</p>")
    assert email_res["sent"] is False
    assert email_res["blocked_by_uat_guard"] is True

    rp = RazorpayService()
    rp_res = rp.create_order(3499.0, "rcpt_1")
    assert rp_res["success"] is False
    assert rp_res["blocked_by_uat_guard"] is True

    sched_res = asyncio.run(WhatsAppScheduler().run_once())
    assert sched_res["uat_disabled"] == 1
    assert sched_res["marketingCampaigns"] == 0


# ---------------------------------------------------------------------------
# 4. Authentication & Multi-Tenant Authorization Tests (Local SQLite DB)
# ---------------------------------------------------------------------------

def test_auth_and_tenant_isolation_local_db(tmp_path, monkeypatch):
    monkeypatch.setenv("RUVEXI_ENV", "test")
    db_file = tmp_path / "p4_2_tenant_test.db"
    test_engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        db = TestingSessionLocal()
        db.add(SalonModel(id="salon_a", name="Alpha", slug="alpha", city="Mumbai", currency="₹"))
        db.add(SalonModel(id="salon_b", name="Beta", slug="beta", city="Delhi", currency="₹"))
        db.add(
            UserModel(
                id="usr_a",
                salon_id="salon_a",
                name="Owner A",
                email="ownera@example.test",
                role="owner",
                password_hash=hash_password("Pass1234!"),
                is_active=True,
                token_version=1,
            )
        )
        db.add(
            UserModel(
                id="usr_rec_a",
                salon_id="salon_a",
                name="Reception A",
                email="reca@example.test",
                role="SALON_RECEPTIONIST",
                password_hash=hash_password("Pass1234!"),
                is_active=True,
                token_version=1,
            )
        )
        db.add(
            CustomerModel(
                id="cust_b_1",
                salon_id="salon_b",
                name="Beta Secret Client",
                phone="+919900000002",
                email="betaclient@example.test",
            )
        )
        db.commit()
        db.close()

        client = TestClient(app)
        token_a = create_access_token({"sub": "usr_a", "salon_id": "salon_a", "role": "owner", "tv": 1})
        token_rec_a = create_access_token({"sub": "usr_rec_a", "salon_id": "salon_a", "role": "SALON_RECEPTIONIST", "tv": 1})
        expired_token = create_access_token({"sub": "usr_a", "salon_id": "salon_a", "role": "owner", "tv": 1}, expires_delta=timedelta(minutes=-5))
        revoked_token = create_access_token({"sub": "usr_a", "salon_id": "salon_a", "role": "owner", "tv": 999})

        # Unauthenticated / invalid / expired / revoked rejected
        assert client.get("/api/v1/customers").status_code == 401
        assert client.get("/api/v1/customers", headers={"Authorization": "Bearer bad.jwt"}).status_code == 401
        assert client.get("/api/v1/customers", headers={"Authorization": f"Bearer {expired_token}"}).status_code == 401
        assert client.get("/api/v1/customers", headers={"Authorization": f"Bearer {revoked_token}"}).status_code == 401

        # Salon A cannot read or update Salon B customer even if passing salon_id=salon_b
        res_list = client.get("/api/v1/customers?salon_id=salon_b", headers={"Authorization": f"Bearer {token_a}"})
        assert res_list.status_code == 200
        assert "Beta Secret Client" not in str(res_list.json())

        res_upd = client.put(
            "/api/v1/customers/cust_b_1",
            json={"name": "Tampered"},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert res_upd.status_code in (403, 404)

        res_del = client.delete(
            "/api/v1/customers/cust_b_1",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert res_del.status_code in (403, 404)

        # Receptionist blocked from owner-only salon settings update
        res_rec_salon = client.put(
            "/api/v1/salon",
            json={"name": "Hack Name"},
            headers={"Authorization": f"Bearer {token_rec_a}"},
        )
        assert res_rec_salon.status_code == 403
    finally:
        app.dependency_overrides.clear()
