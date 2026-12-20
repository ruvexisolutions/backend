"""Tests for Combined SaaS Packages (Web + Mobile App), entitlements, limits, and full-access override."""

import os
import sys
import uuid
from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from app.core.database import Base, get_db  # noqa: E402
from app.core.entitlements import (  # noqa: E402
    PLANS,
    get_public_plans_catalog,
    has_full_access_override,
    normalize_plan_id,
    resolve_salon_entitlements,
)
from app.core.models import BranchModel, SalonModel, StaffModel, UserModel  # noqa: E402
from app.core.security import create_access_token, hash_password  # noqa: E402
from app.main import app, ensure_schema_compatibility  # noqa: E402


def _make_client_and_db(tmp_path):
    db_file = tmp_path / f"packages_{uuid.uuid4().hex[:8]}.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    # Ensure compat columns exist if running against older SQLite schema
    import app.main as main_mod
    orig_engine = main_mod.engine
    main_mod.engine = engine
    try:
        ensure_schema_compatibility()
    finally:
        main_mod.engine = orig_engine

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)
    return client, TestingSession, engine


def _seed_owner(db, *, email: str, plan: str, status: str = "active", trial_days_ago: int = 0):
    salon = SalonModel(
        id=f"sln_{uuid.uuid4().hex[:10]}",
        name=f"Salon {uuid.uuid4().hex[:6]}",
        slug=f"salon-{uuid.uuid4().hex[:6]}",
        email=email,
        subscription_status=status,
        subscription_plan=plan,
        billing_mode="staff_self_billing" if plan == "starter" else "receptionist",
        trial_started_at=datetime.utcnow() - timedelta(days=trial_days_ago),
        trial_ends_at=(
            datetime.utcnow() + timedelta(days=7 - trial_days_ago)
            if status == "trial"
            else None
        ),
    )
    db.add(salon)
    db.flush()
    user = UserModel(
        id=f"usr_{uuid.uuid4().hex[:10]}",
        salon_id=salon.id,
        name="Owner User",
        email=email,
        password_hash=hash_password("Secret123!"),
        role="SALON_MANAGER",
        is_active=True,
        token_version=1,
    )
    db.add(user)
    branch = BranchModel(
        id=f"brn_{uuid.uuid4().hex[:10]}",
        salon_id=salon.id,
        name="Main Branch",
        city="Bengaluru",
        chairs=3,
        is_active=True,
    )
    db.add(branch)
    db.commit()
    db.refresh(salon)
    db.refresh(user)
    token = create_access_token(
        {
            "sub": user.id,
            "email": user.email,
            "name": user.name,
            "role": "SALON_MANAGER",
            "salon_id": salon.id,
            "tv": 1,
        }
    )
    return salon, user, {"Authorization": f"Bearer {token}"}


def test_public_plans_catalog_matches_website_pricing():
    catalog = get_public_plans_catalog()
    assert catalog["model"] == "combined_web_and_app"
    by_id = {p["id"]: p for p in catalog["plans"]}
    assert set(by_id.keys()) == {"starter", "growth", "enterprise"}
    assert by_id["starter"]["monthlyPriceInr"] == 1799.0
    assert by_id["starter"]["annualMonthlyPriceInr"] == 1499.0
    assert by_id["starter"]["annualDiscountPercent"] == 17
    assert by_id["starter"]["platforms"] == {"web": True, "mobileApp": True}
    assert by_id["starter"]["limits"] == {"maxBranches": 1, "maxChairs": 3, "maxStaff": 6}
    assert by_id["starter"]["features"]["staff_self_billing"] is True
    assert by_id["starter"]["features"]["dual_billing_modes"] is False
    assert by_id["starter"]["features"]["ai_suite"] is False
    assert by_id["starter"]["features"]["staff_geofence"] is False

    assert by_id["growth"]["monthlyPriceInr"] == 5999.0
    assert by_id["growth"]["annualMonthlyPriceInr"] == 4799.0
    assert by_id["growth"]["features"]["ai_suite"] is True
    assert by_id["growth"]["features"]["dual_billing_modes"] is True
    assert by_id["growth"]["features"]["receptionist_billing"] is True
    assert by_id["growth"]["features"]["staff_geofence"] is True
    assert by_id["growth"]["features"]["style_studio"] is False

    assert by_id["enterprise"]["monthlyPriceInr"] == 12999.0
    assert by_id["enterprise"]["annualMonthlyPriceInr"] == 10399.0
    assert by_id["enterprise"]["limits"] == {"maxBranches": None, "maxChairs": None, "maxStaff": None}
    assert by_id["enterprise"]["features"]["style_studio"] is True
    assert normalize_plan_id("pro") == "growth"


def test_starter_growth_enterprise_gating_and_full_access_override(tmp_path, monkeypatch):
    monkeypatch.setenv("ENFORCE_SUBSCRIPTION_GATING", "true")
    client, SessionLocal, engine = _make_client_and_db(tmp_path)
    try:
        # 1. Public plans endpoint
        pub = client.get("/api/v1/subscription/plans")
        assert pub.status_code == 200
        assert len(pub.json()["plans"]) == 3

        db = SessionLocal()
        try:
            starter_salon, _, starter_headers = _seed_owner(
                db, email="starter@example.com", plan="starter", status="active"
            )
            growth_salon, _, growth_headers = _seed_owner(
                db, email="growth@example.com", plan="pro", status="active"
            )
            full_salon, full_user, full_headers = _seed_owner(
                db,
                email="outlookgood9@gmail.com",
                plan="starter",
                status="trial",
                trial_days_ago=30,  # Expired trial!
            )
            # Confirm helper detects override even when DB plan is starter & expired
            assert has_full_access_override(salon=full_salon, user=full_user) is True
            ent_full = resolve_salon_entitlements(full_salon, user=full_user)
            assert ent_full["fullAccessOverride"] is True
            assert ent_full["plan"] == "enterprise"
            assert ent_full["effectiveStatus"] == "active"
            assert all(ent_full["features"].values())

            # Starter: AI, geofence presence, dual billing mode switch, and 2nd branch blocked
            r_ai = client.post(
                "/api/v1/ai/generate",
                json={"prompt": "Write a promo message", "feature": "assistant"},
                headers=starter_headers,
            )
            assert r_ai.status_code == 403
            assert r_ai.json()["detail"]["code"] == "FEATURE_LOCKED"
            assert r_ai.json()["detail"]["requiredPlan"] == "growth"

            r_gf = client.get("/api/v1/staff/presence", headers=starter_headers)
            assert r_gf.status_code == 403
            assert r_gf.json()["detail"]["feature"] == "staff_geofence"

            r_bm = client.put(
                "/api/v1/salon",
                json={"billingMode": "receptionist"},
                headers=starter_headers,
            )
            assert r_bm.status_code == 403
            assert r_bm.json()["detail"]["feature"] == "dual_billing_modes"

            r_br = client.post(
                "/api/v1/branches",
                json={"name": "Second Branch", "city": "Mysuru", "chairs": 4},
                headers=starter_headers,
            )
            assert r_br.status_code == 403
            assert r_br.json()["detail"]["code"] == "LIMIT_REACHED"
            assert r_br.json()["detail"]["limit"] == 1

            # Legacy 'pro' maps to 'growth': geofence presence & 2nd branch allowed; 3rd branch blocked
            r_gf_g = client.get("/api/v1/staff/presence", headers=growth_headers)
            assert r_gf_g.status_code == 200

            r_sub_g = client.get("/api/v1/subscription/status", headers=growth_headers)
            assert r_sub_g.status_code == 200
            assert r_sub_g.json()["effectivePlan"] == "growth"
            assert r_sub_g.json()["features"]["ai_suite"] is True
            assert r_sub_g.json()["features"]["style_studio"] is False

            r_br2 = client.post(
                "/api/v1/branches",
                json={"name": "Branch 2", "city": "Mysuru", "chairs": 4},
                headers=growth_headers,
            )
            assert r_br2.status_code == 200

            r_br3 = client.post(
                "/api/v1/branches",
                json={"name": "Branch 3", "city": "Hubballi", "chairs": 4},
                headers=growth_headers,
            )
            assert r_br3.status_code == 403
            assert r_br3.json()["detail"]["code"] == "LIMIT_REACHED"
            assert r_br3.json()["detail"]["limit"] == 2

            # outlookgood9@gmail.com: full enterprise access even with expired trial & starter DB plan
            r_full_sub = client.get("/api/v1/subscription/status", headers=full_headers)
            assert r_full_sub.status_code == 200
            body = r_full_sub.json()
            assert body["fullAccessOverride"] is True
            assert body["effectivePlan"] == "enterprise"
            assert body["status"] == "active"
            assert body["features"]["ai_suite"] is True
            assert body["features"]["style_studio"] is True
            assert body["features"]["dual_billing_modes"] is True

            r_full_gf = client.get("/api/v1/staff/presence", headers=full_headers)
            assert r_full_gf.status_code == 200

            r_full_br = client.post(
                "/api/v1/branches",
                json={"name": "VIP Branch 2", "city": "Bengaluru", "chairs": 8},
                headers=full_headers,
            )
            assert r_full_br.status_code == 200

            # Starter staff limit = 6
            for idx in range(6):
                db.add(
                    StaffModel(
                        id=f"stf_{idx}_{uuid.uuid4().hex[:6]}",
                        salon_id=starter_salon.id,
                        name=f"Stylist {idx}",
                    )
                )
            db.commit()
            r_stf = client.post(
                "/api/v1/staff",
                json={"name": "Seventh Stylist", "role": "Stylist"},
                headers=starter_headers,
            )
            assert r_stf.status_code == 403
            assert r_stf.json()["detail"]["resource"] == "maxStaff"
            assert r_stf.json()["detail"]["limit"] == 6

            # Admin set-entitlements can unlock AI add-on on Starter
            assert PLANS["starter"]["features"]["ai_suite"] is False
            starter_salon.addons_json = '["ai_suite"]'
            db.commit()
            ent_with_addon = resolve_salon_entitlements(starter_salon)
            assert ent_with_addon["features"]["ai_suite"] is True
        finally:
            db.close()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
