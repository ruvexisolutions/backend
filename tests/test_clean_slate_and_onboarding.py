"""Clean-slate reset safety, empty-state, and brand-new salon onboarding E2E tests."""

from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.database import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from scripts.reset_isolated_uat_db import (  # noqa: E402
    reset_isolated_database,
    verify_isolated_target,
)


def test_reset_script_blocks_production_targets():
    with pytest.raises(RuntimeError, match="forbidden production"):
        verify_isolated_target(
            "postgresql+psycopg2://postgres:pw@aws-0-ap-south-1.pooler.supabase.com:6543/postgres",
            "development",
        )
    with pytest.raises(RuntimeError, match="forbidden production"):
        verify_isolated_target(
            "https://jpkxwdwjrgerdqxjxesw.supabase.co",
            "test",
        )
    with pytest.raises(RuntimeError, match="not an allowed disposable environment"):
        verify_isolated_target("sqlite:///./local.db", "production")


def test_clean_slate_reset_and_brand_new_salon_onboarding_e2e(tmp_path):
    db_file = tmp_path / "isolated_uat.db"
    db_url = f"sqlite:///{db_file}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    # Seed unwanted demo records + alembic_version
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(64) NOT NULL PRIMARY KEY)"))
        conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('0007_reconcile_legacy_schema')"))
        conn.execute(text("INSERT INTO salons (id, name, slug, subscription_status) VALUES ('sln_demo', 'Demo Salon', 'demo-salon', 'active')"))
        conn.execute(text("INSERT INTO users (id, salon_id, name, email, role, is_active, token_version) VALUES ('usr_demo', 'sln_demo', 'Demo Owner', 'demo@salon.local', 'owner', 1, 1)"))
        conn.execute(text("INSERT INTO customers (id, salon_id, name, phone) VALUES ('cst_demo', 'sln_demo', 'Demo Client', '9999999999')"))

    backup_file = tmp_path / "pre_reset_backup.json"
    summary = reset_isolated_database(
        db_url=db_url,
        env_name="test",
        confirm_token="RESET ISOLATED UAT",
        backup_path=backup_file,
    )
    assert backup_file.exists()
    assert summary["pre_counts"]["salons"] == 1
    assert summary["pre_counts"]["customers"] == 1
    assert summary["post_counts"]["salons"] == 0
    assert summary["post_counts"]["customers"] == 0
    assert summary["alembic_version_after"] == ["0007_reconcile_legacy_schema"]

    # Brand-new salon onboarding against empty isolated database
    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            # 1. Register new salon owner
            r_signup = client.post(
                "/api/v1/auth/signup",
                json={
                    "salon": {"name": "Lumiere Atelier"},
                    "user": {
                        "name": "Asha Rao",
                        "email": "asha@lumiereatelier.in",
                        "password": "StrongPassword123!",
                    },
                },
            )
            assert r_signup.status_code in (200, 201), r_signup.text
            token = r_signup.json()["token"]
            headers = {"Authorization": f"Bearer {token}"}

            # 2. Verify empty state on newly registered salon
            assert client.get("/api/v1/customers", headers=headers).json() == []
            assert client.get("/api/v1/services", headers=headers).json() == []
            assert client.get("/api/v1/staff", headers=headers).json() == []
            assert client.get("/api/v1/appointments", headers=headers).json() == []
            assert client.get("/api/v1/invoices", headers=headers).json() == []

            # 3. Configure salon profile & UPI settings (GSTIN is Pro-only during 7-day trial)
            r_salon = client.put(
                "/api/v1/salon",
                headers=headers,
                json={
                    "name": "Lumiere Atelier",
                    "city": "Mysuru",
                    "upiId": "lumiere@okaxis",
                    "upiEnabled": True,
                },
            )
            assert r_salon.status_code == 200, r_salon.text
            assert r_salon.json()["upiId"] == "lumiere@okaxis"

            # 4. Add service & staff
            r_srv = client.post(
                "/api/v1/services",
                headers=headers,
                json={"name": "Precision Haircut", "category": "Hair", "price": 850, "durationMinutes": 45},
            )
            assert r_srv.status_code in (200, 201), r_srv.text
            srv_id = r_srv.json()["id"]

            r_stf = client.post(
                "/api/v1/staff",
                headers=headers,
                json={
                    "name": "Meera Nair",
                    "role": "Senior Stylist",
                    "phone": "+91 9845011223",
                    "email": "meera@test.com",
                    "commissionRate": 0,
                },
            )
            assert r_stf.status_code in (200, 201), r_stf.text
            stf_data = r_stf.json()
            stf_id = stf_data["id"]
            assert stf_data["email"] == "meera@test.com"
            assert stf_data["commissionRate"] == 0.0
            assert stf_data["rating"] is None

            r_stf_edit = client.put(
                f"/api/v1/staff/{stf_id}",
                headers=headers,
                json={
                    "name": "Meera Nair Updated",
                    "phone": "+91 9845000001",
                    "email": "meera.updated@test.com",
                    "role": "Master Colorist",
                    "commissionRate": 22.5,
                    "branchId": "",
                },
            )
            assert r_stf_edit.status_code == 200, r_stf_edit.text
            edited = r_stf_edit.json()
            assert edited["name"] == "Meera Nair Updated"
            assert edited["phone"] == "+91 9845000001"
            assert edited["email"] == "meera.updated@test.com"
            assert edited["role"] == "Master Colorist"
            assert edited["commissionRate"] == 22.5
            assert edited["branchId"] == stf_data["branchId"]

            # Revert name so appointment linkage assertion below matches cleanly
            client.put(f"/api/v1/staff/{stf_id}", headers=headers, json={"name": "Meera Nair"})

            # 5. Create customer (verify no "Priya Sharma" or "@example.com" fallback!)
            r_cust = client.post(
                "/api/v1/customers",
                headers=headers,
                json={"name": "Kavya Menon", "phone": "9845099887"},
            )
            assert r_cust.status_code in (200, 201), r_cust.text
            cust_data = r_cust.json()
            assert cust_data["preferredStaff"] == ""
            assert cust_data["email"] == ""

            # 6. Create appointment
            r_apt = client.post(
                "/api/v1/appointments",
                headers=headers,
                json={
                    "customerId": cust_data["id"],
                    "customerName": "Kavya Menon",
                    "customerPhone": "9845099887",
                    "serviceId": srv_id,
                    "serviceName": "Precision Haircut",
                    "staffId": stf_id,
                    "staffName": "Meera Nair",
                    "date": "2026-12-02",
                    "startTime": "11:00",
                    "durationMinutes": 45,
                    "price": 850,
                },
            )
            assert r_apt.status_code in (200, 201), r_apt.text

            # 7. Reload and verify persistence
            assert len(client.get("/api/v1/customers", headers=headers).json()) == 1
            assert len(client.get("/api/v1/services", headers=headers).json()) == 1
            assert len(client.get("/api/v1/staff", headers=headers).json()) == 1
            assert len(client.get("/api/v1/appointments", headers=headers).json()) == 1

            # 8. Second salon tenant isolation check
            r_signup2 = client.post(
                "/api/v1/auth/signup",
                json={
                    "salon": {"name": "Second Salon"},
                    "user": {
                        "name": "Ravi Kumar",
                        "email": "ravi@secondsalon.in",
                        "password": "StrongPassword123!",
                    },
                },
            )
            assert r_signup2.status_code in (200, 201), r_signup2.text
            headers2 = {"Authorization": f"Bearer {r_signup2.json()['token']}"}
            assert client.get("/api/v1/customers", headers=headers2).json() == []
            assert client.get("/api/v1/appointments", headers=headers2).json() == []
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
