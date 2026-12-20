"""PRR-02A: Server-Side Subscription Entitlement Enforcement & 7-Day Trial Integrity Tests."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from app.core.models import SalonModel, UserModel
from app.core.security import create_access_token, hash_password


@pytest.fixture(autouse=True)
def _enable_subscription_gating(monkeypatch):
    monkeypatch.setenv("ENFORCE_SUBSCRIPTION_GATING", "true")


def _create_separate_master_admin(db_session):
    """Creates a dedicated platform MASTER_ADMIN in a separate platform salon (never sharing tenant salon_a)."""
    platform_salon = SalonModel(
        id="sln_platform_admin",
        name="Ruvexi Platform Ops",
        slug="ruvexi-platform-ops",
        branch="HQ",
        city="Bengaluru",
        phone="+919900000001",
        email="platform@ruvexi.com",
        subscription_status="active",
        subscription_plan="enterprise",
    )
    db_session.add(platform_salon)
    admin = UserModel(
        id="usr_platform_master",
        salon_id=platform_salon.id,
        name="Platform Master Admin",
        email="platform@ruvexi.com",
        phone="+919900000001",
        role="MASTER_ADMIN",
        password_hash=hash_password("AdminPass123!"),
    )
    db_session.add(admin)
    db_session.commit()
    token = create_access_token({"sub": admin.id, "tv": admin.token_version})
    return admin, token


def test_seven_day_trial_restrictions_and_master_admin_upgrade(client, db_session, seed_test_data):
    """Active 7-day trial allows daily intake, blocks paid-only features with 403, and requires authorized upgrade."""
    _, token_master = _create_separate_master_admin(db_session)
    headers_master = {"Authorization": f"Bearer {token_master}"}
    headers_mgr_a = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    headers_rec_a = {"Authorization": f"Bearer {seed_test_data['token_rec_a']}"}
    salon_a = seed_test_data["salon_a"]

    # 1. Verify Salon A status reports active trial and accurate feature flags
    sub_res = client.get("/api/v1/subscription/status", headers=headers_mgr_a)
    assert sub_res.status_code == 200
    sub_data = sub_res.json()
    assert sub_data["status"] == "trial"
    assert sub_data["plan"] == "free_trial"
    assert sub_data["isTrialActive"] is True
    assert sub_data["trialDaysLeft"] >= 0
    assert sub_data["trialStartedAt"] is not None
    assert sub_data["trialEndsAt"] is not None
    assert sub_data["upgradeEligible"] is True
    assert sub_data["features"]["receptionist_pos"] is True
    assert sub_data["features"]["customer_crm"] is True
    assert sub_data["features"]["branch_management"] is False
    assert sub_data["features"]["gst_tax_configuration"] is False
    assert sub_data["features"]["whatsapp_custom_integration"] is False

    # 2. Receptionist daily intake works during active trial
    cust_res = client.post(
        "/api/v1/customers",
        headers=headers_rec_a,
        json={"name": "Trial Guest", "phone": "+919876500000"},
    )
    assert cust_res.status_code == 200

    # 3. Trial-restricted operations return HTTP 403 during active trial:
    # 3a. Multi-branch creation
    branch_res = client.post(
        "/api/v1/branches",
        headers=headers_mgr_a,
        json={"name": "Second Branch"},
    )
    assert branch_res.status_code == 403
    assert "locked during the 7-day free trial" in branch_res.json()["detail"].lower()

    # 3b. GSTIN tax customization
    gst_res = client.put(
        "/api/v1/salon",
        headers=headers_mgr_a,
        json={"gstin": "27XXXXX0000X1Z1"},
    )
    assert gst_res.status_code == 403
    assert "locked during the 7-day trial" in gst_res.json()["detail"].lower()

    # 3c. WhatsApp API credential connection
    wa_res = client.post(
        "/api/v1/whatsapp/embedded-signup",
        headers=headers_mgr_a,
        json={"code": "auth_code_xyz"},
    )
    assert wa_res.status_code == 403
    assert "requires an active subscription" in wa_res.json()["detail"].lower()

    # 4. Manager cannot self-activate via /subscription/upgrade or invalid payment signature
    self_up = client.post(
        "/api/v1/subscription/upgrade",
        headers=headers_mgr_a,
        json={"salonId": salon_a.id, "plan": "pro"},
    )
    assert self_up.status_code == 403

    bad_pay = client.post(
        "/api/v1/subscription/verify-payment",
        headers=headers_mgr_a,
        json={
            "razorpay_order_id": "order_fake",
            "razorpay_payment_id": "pay_fake",
            "razorpay_signature": "invalid_sig",
            "plan": "pro",
        },
    )
    assert bad_pay.status_code == 400

    # 5. Master Admin /auth/me or /subscription/status does NOT implicitly mutate salon_a
    assert client.get("/api/v1/auth/me", headers=headers_master).status_code == 200
    db_session.refresh(salon_a)
    assert salon_a.subscription_status == "trial"

    # 6. Authorized Master Admin upgrades Salon A to Pro Plan (idempotent)
    upgrade_res = client.post(
        "/api/v1/subscription/upgrade",
        headers=headers_master,
        json={"salonId": salon_a.id, "plan": "pro"},
    )
    assert upgrade_res.status_code == 200
    assert upgrade_res.json()["success"] is True

    # Repeated upgrade is idempotent
    repeat_res = client.post(
        "/api/v1/subscription/upgrade",
        headers=headers_master,
        json={"salonId": salon_a.id, "plan": "pro"},
    )
    assert repeat_res.status_code == 200
    db_session.refresh(salon_a)
    assert salon_a.subscription_status == "active"
    assert salon_a.subscription_plan == "growth"
    assert salon_a.trial_ends_at is None

    # 7. After upgrade to Growth (legacy 'pro'), branch creation, GSTIN, WhatsApp, and AI succeed; Enterprise extras remain gated
    post_status = client.get("/api/v1/subscription/status", headers=headers_mgr_a).json()
    assert post_status["status"] == "active"
    assert post_status["effectivePlan"] == "growth"
    assert post_status["upgradeEligible"] is True
    assert post_status["features"]["ai_suite"] is True
    assert post_status["features"]["branch_management"] is True
    assert post_status["features"]["gst_tax_configuration"] is True
    assert post_status["features"]["whatsapp_custom_integration"] is True
    assert post_status["features"]["style_studio"] is False

    post_upgrade_branch = client.post(
        "/api/v1/branches",
        headers=headers_mgr_a,
        json={"name": "Second Branch Studio", "city": "Mumbai", "chairs": 6},
    )
    assert post_upgrade_branch.status_code == 200
    assert post_upgrade_branch.json()["name"] == "Second Branch Studio"

    post_upgrade_gst = client.put(
        "/api/v1/salon",
        headers=headers_mgr_a,
        json={"gstin": "27XXXXX0000X1Z1"},
    )
    assert post_upgrade_gst.status_code == 200


def test_expired_trial_locking_and_payment_recovery(client, seed_test_data, db_session):
    """When 7-day trial expires, operational APIs return HTTP 402 while auth/status/payment stay open."""
    salon_a = seed_test_data["salon_a"]
    mgr_a = seed_test_data["mgr_a"]
    headers_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    headers_rec = {"Authorization": f"Bearer {seed_test_data['token_rec_a']}"}

    # 1. Expire the trial on Salon A
    salon_db = db_session.query(SalonModel).filter(SalonModel.id == salon_a.id).first()
    salon_db.trial_ends_at = datetime.utcnow() - timedelta(days=1)
    salon_db.subscription_status = "trial"
    db_session.commit()

    # 2. Login, /auth/me, and /subscription/status remain accessible
    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": mgr_a.email, "password": "password123"},
    )
    assert login_res.status_code == 200
    assert client.get("/api/v1/auth/me", headers=headers_mgr).status_code == 200

    status_res = client.get("/api/v1/subscription/status", headers=headers_mgr)
    assert status_res.status_code == 200
    status_data = status_res.json()
    assert status_data["status"] == "expired"
    assert status_data["isTrialActive"] is False
    assert status_data["trialDaysLeft"] == 0
    assert status_data["upgradeEligible"] is True
    assert all(v is False for v in status_data["features"].values())

    # 3. Operational endpoints locked with HTTP 402 Payment Required
    res_cust = client.post(
        "/api/v1/customers",
        headers=headers_rec,
        json={"name": "Blocked Guest", "phone": "+919800099999"},
    )
    assert res_cust.status_code == 402
    assert "trial has expired" in res_cust.json()["detail"].lower()

    res_inv = client.post(
        "/api/v1/invoices",
        headers=headers_rec,
        json={"customerName": "Guest", "items": []},
    )
    assert res_inv.status_code == 402

    res_appt = client.post(
        "/api/v1/appointments",
        headers=headers_rec,
        json={"customerName": "Guest", "startTime": "11:00"},
    )
    assert res_appt.status_code == 402

    res_rpt = client.get("/api/v1/reports/summary", headers=headers_mgr)
    assert res_rpt.status_code == 402

    # 4. Manager completes verified Razorpay payment recovery (controlled test double)
    with patch("app.api.v1.router.razorpay_service.verify_payment_signature", return_value=True):
        pay_res = client.post(
            "/api/v1/subscription/verify-payment",
            headers=headers_mgr,
            json={
                "razorpay_order_id": "order_test_123",
                "razorpay_payment_id": "pay_test_123",
                "razorpay_signature": "valid_test_sig",
                "plan": "pro",
            },
        )
    assert pay_res.status_code == 200
    assert pay_res.json()["success"] is True

    db_session.refresh(salon_db)
    assert salon_db.subscription_status == "active"
    assert salon_db.trial_ends_at is None

    # 5. Operational endpoints are immediately unlocked
    unlocked_cust = client.post(
        "/api/v1/customers",
        headers=headers_rec,
        json={"name": "Unlocked Guest", "phone": "+919800099999"},
    )
    assert unlocked_cust.status_code == 200
    assert unlocked_cust.json()["name"] == "Unlocked Guest"


def test_trial_expiry_utc_boundaries_controlled_clock(client, seed_test_data, db_session, monkeypatch):
    """Verify deterministic UTC expiry boundaries: -1s (active), exact (expired), +1s (expired)."""
    salon_a = seed_test_data["salon_a"]
    headers_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    headers_rec = {"Authorization": f"Bearer {seed_test_data['token_rec_a']}"}

    fixed_expiry = datetime(2026, 6, 15, 12, 0, 0)
    salon_db = db_session.query(SalonModel).filter(SalonModel.id == salon_a.id).first()
    salon_db.subscription_status = "trial"
    salon_db.trial_ends_at = fixed_expiry
    db_session.commit()

    # 1 second before expiry -> active
    monkeypatch.setattr("app.api.v1.router._utc_now", lambda: fixed_expiry - timedelta(seconds=1))
    assert client.get("/api/v1/subscription/status", headers=headers_mgr).json()["isTrialActive"] is True
    assert client.post(
        "/api/v1/customers",
        headers=headers_rec,
        json={"name": "Boundary Before", "phone": "+919811100001"},
    ).status_code == 200

    # Exactly at expiry -> expired (402)
    monkeypatch.setattr("app.api.v1.router._utc_now", lambda: fixed_expiry)
    assert client.get("/api/v1/subscription/status", headers=headers_mgr).json()["isTrialActive"] is False
    assert client.post(
        "/api/v1/customers",
        headers=headers_rec,
        json={"name": "Boundary Exact", "phone": "+919811100002"},
    ).status_code == 402

    # 1 second after expiry -> expired (402)
    monkeypatch.setattr("app.api.v1.router._utc_now", lambda: fixed_expiry + timedelta(seconds=1))
    assert client.get("/api/v1/subscription/status", headers=headers_mgr).json()["isTrialActive"] is False
    assert client.post(
        "/api/v1/customers",
        headers=headers_rec,
        json={"name": "Boundary After", "phone": "+919811100003"},
    ).status_code == 402


def test_default_subscription_gating_bypass_allows_expired_trial_and_paid_features(
    client, seed_test_data, db_session, monkeypatch
):
    """When ENFORCE_SUBSCRIPTION_GATING is unset/false, expired trial & paid-plan locks are bypassed."""
    monkeypatch.delenv("ENFORCE_SUBSCRIPTION_GATING", raising=False)
    salon_a = seed_test_data["salon_a"]
    salon_b = seed_test_data["salon_b"]
    headers_mgr_a = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    headers_rec_a = {"Authorization": f"Bearer {seed_test_data['token_rec_a']}"}

    salon_a_db = db_session.query(SalonModel).filter(SalonModel.id == salon_a.id).first()
    salon_a_db.subscription_status = "trial"
    salon_a_db.trial_ends_at = datetime.utcnow() - timedelta(days=30)

    salon_b_db = db_session.query(SalonModel).filter(SalonModel.id == salon_b.id).first()
    salon_b_db.subscription_status = "suspended"
    db_session.commit()

    # 1. Status & operational endpoints work without 402 even on expired trial
    sub_res = client.get("/api/v1/subscription/status", headers=headers_mgr_a)
    assert sub_res.status_code == 200
    assert sub_res.json()["status"] == "active"
    assert sub_res.json()["isTrialActive"] is True
    assert sub_res.json()["subscriptionGatingEnabled"] is False
    assert sub_res.json()["features"]["branch_management"] is True

    assert client.get("/api/v1/expenses", headers=headers_mgr_a).status_code == 200
    assert client.get("/api/v1/branches", headers=headers_mgr_a).status_code == 200
    assert client.get("/api/v1/reports/summary?range=month", headers=headers_mgr_a).status_code == 200
    assert client.post(
        "/api/v1/customers",
        headers=headers_rec_a,
        json={"name": "Bypass Guest", "phone": "+919822211111"},
    ).status_code == 200

    # 2. Multi-branch, GSTIN, WhatsApp status, and public booking work without 403/402
    assert client.post(
        "/api/v1/branches",
        headers=headers_mgr_a,
        json={"name": "Bypass Second Studio"},
    ).status_code == 200
    assert client.put(
        "/api/v1/salon",
        headers=headers_mgr_a,
        json={"gstin": "29ABCDE1234F1Z5"},
    ).status_code == 200
    wa_res = client.get("/api/v1/whatsapp/status", headers=headers_mgr_a)
    assert wa_res.status_code == 200
    assert wa_res.json()["canConfigure"] is True
    assert wa_res.json()["isTrial"] is False
    assert client.get(f"/api/v1/public/salons/{salon_a.slug}").status_code == 200

    # 3. Suspended salons remain blocked
    assert client.get(f"/api/v1/public/salons/{salon_b.slug}").status_code == 403
