import pytest

from datetime import datetime, timedelta
from app.core.models import SalonModel, UserModel
from app.core.security import create_access_token, hash_password


def test_seven_day_trial_restrictions_and_upgrade(client, seed_test_data, db_session):
    headers_mgr_a = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    headers_rec_a = {"Authorization": f"Bearer {seed_test_data['token_rec_a']}"}
    salon_a = seed_test_data["salon_a"]

    # 1. Verify Salon A status reports active 7-day trial
    sub_res = client.get("/api/v1/subscription/status", headers=headers_mgr_a)
    assert sub_res.status_code == 200
    sub_data = sub_res.json()
    assert sub_data["status"] == "trial"
    assert sub_data["isTrialActive"] is True
    assert 0 <= sub_data["trialDaysLeft"] <= 7

    # 2. Receptionist daily intake works during trial
    cust_res = client.post(
        "/api/v1/customers",
        headers=headers_rec_a,
        json={"name": "Trial Guest", "phone": "+919876500000"},
    )
    assert cust_res.status_code == 200

    # 3. Non-master-admin roles cannot self-upgrade subscription without verification (403)
    for hdrs in (headers_mgr_a, headers_rec_a):
        self_up = client.post(
            "/api/v1/subscription/upgrade",
            headers=hdrs,
            json={"plan": "pro", "salonId": salon_a.id},
        )
        assert self_up.status_code == 403

    # 4. Authorized MASTER_ADMIN upgrades Salon A to Pro Plan
    admin = UserModel(
        id="usr_sub_master", salon_id=salon_a.id, name="Master Admin",
        email="master@ruvexi.test", role="MASTER_ADMIN",
        password_hash=hash_password("Pass123!"), is_active=True, token_version=1,
    )
    db_session.add(admin)
    db_session.commit()
    admin_tok = create_access_token({"sub": admin.id, "salon_id": salon_a.id, "role": "MASTER_ADMIN", "token_version": 1})

    upgrade_res = client.post(
        "/api/v1/subscription/upgrade",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"plan": "pro", "salonId": salon_a.id},
    )
    assert upgrade_res.status_code == 200
    assert upgrade_res.json()["success"] is True

    after_res = client.get("/api/v1/subscription/status", headers=headers_mgr_a)
    assert after_res.status_code == 200
    assert after_res.json()["status"] == "active"
    assert after_res.json()["plan"] == "pro"


def test_expired_trial_locking_and_upgrade_recovery(client, seed_test_data, db_session):
    """When 7-day trial expires, server-side status reports expired and only MASTER_ADMIN upgrade activates."""
    salon_a = seed_test_data["salon_a"]
    headers_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}

    # 1. Expire the trial on Salon A
    salon_db = db_session.query(SalonModel).filter(SalonModel.id == salon_a.id).first()
    salon_db.trial_ends_at = datetime.utcnow() - timedelta(days=1)
    salon_db.subscription_status = "trial"
    db_session.commit()

    # 2. Server-authoritative status reports expired trial (cannot be spoofed by client)
    status_res = client.get("/api/v1/subscription/status", headers=headers_mgr)
    assert status_res.status_code == 200
    assert status_res.json()["isTrialActive"] is False
    assert status_res.json()["trialDaysLeft"] == 0

    # 3. Manager cannot self-upgrade expired trial without admin/payment verification (403)
    self_up = client.post(
        "/api/v1/subscription/upgrade",
        headers=headers_mgr,
        json={"plan": "pro", "salonId": salon_a.id},
    )
    assert self_up.status_code == 403

    # 4. MASTER_ADMIN activates subscription & repeated upgrade stays idempotent
    admin = UserModel(
        id="usr_sub_master_2", salon_id=salon_a.id, name="Master Admin",
        email="master2@ruvexi.test", role="MASTER_ADMIN",
        password_hash=hash_password("Pass123!"), is_active=True, token_version=1,
    )
    db_session.add(admin)
    db_session.commit()
    admin_tok = create_access_token({"sub": admin.id, "salon_id": salon_a.id, "role": "MASTER_ADMIN", "token_version": 1})

    for _ in range(2):
        up = client.post(
            "/api/v1/subscription/upgrade",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={"plan": "pro", "salonId": salon_a.id},
        )
        assert up.status_code == 200

    unlocked_status = client.get("/api/v1/subscription/status", headers=headers_mgr)
    assert unlocked_status.status_code == 200
    assert unlocked_status.json()["status"] == "active"
    assert unlocked_status.json()["trialEndsAt"] is None
