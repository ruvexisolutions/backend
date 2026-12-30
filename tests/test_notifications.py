"""Tests for push notifications: device registration, role/branch scoping, dedupe, and mocked FCM dispatch."""

from __future__ import annotations

import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.database import Base, SessionLocal, engine
from app.core.models import BranchModel, InventoryModel, SalonModel, UserModel
from app.core.models_notifications import NotificationModel, UserDeviceTokenModel
from app.core.security import create_access_token, hash_password
from app.main import app
from app.services.push_service import (
    create_and_dispatch_notification,
    queue_low_stock_alert_if_crossed,
)


def _seed_tenant():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    tag = uuid.uuid4().hex[:8]
    salon = SalonModel(
        id=f"sln_{tag}",
        name=f"Push Studio {tag}",
        slug=f"push-studio-{tag}",
        city="Bengaluru",
        subscription_status="active",
        subscription_plan="enterprise_studio",
    )
    br_a = BranchModel(id=f"brn_a_{tag}", salon_id=salon.id, name="Indiranagar", city="Bengaluru")
    br_b = BranchModel(id=f"brn_b_{tag}", salon_id=salon.id, name="Koramangala", city="Bengaluru")
    owner = UserModel(
        id=f"usr_own_{tag}",
        salon_id=salon.id,
        name="Owner",
        email=f"owner-{tag}@example.com",
        password_hash=hash_password("Pass123!"),
        role="SALON_MANAGER",
        is_active=True,
    )
    recep_a = UserModel(
        id=f"usr_rec_{tag}",
        salon_id=salon.id,
        branch_id=br_a.id,
        name="Recep A",
        email=f"recep-{tag}@example.com",
        password_hash=hash_password("Pass123!"),
        role="SALON_RECEPTIONIST",
        is_active=True,
    )
    staff_a = UserModel(
        id=f"usr_stf_a_{tag}",
        salon_id=salon.id,
        branch_id=br_a.id,
        name="Stylist A",
        email=f"stylista-{tag}@example.com",
        password_hash=hash_password("Pass123!"),
        role="SALON_STAFF",
        is_active=True,
    )
    staff_b = UserModel(
        id=f"usr_stf_b_{tag}",
        salon_id=salon.id,
        branch_id=br_b.id,
        name="Stylist B",
        email=f"stylistb-{tag}@example.com",
        password_hash=hash_password("Pass123!"),
        role="SALON_STAFF",
        is_active=True,
    )
    db.add_all([salon, br_a, br_b, owner, recep_a, staff_a, staff_b])
    db.commit()
    salon_id, br_a_id, br_b_id = salon.id, br_a.id, br_b.id
    own_data = (owner.id, owner.salon_id, owner.role)
    rec_data = (recep_a.id, recep_a.salon_id, recep_a.role)
    sta_data = (staff_a.id, staff_a.salon_id, staff_a.role)
    stb_data = (staff_b.id, staff_b.salon_id, staff_b.role)
    db.close()
    return salon_id, br_a_id, br_b_id, own_data, rec_data, sta_data, stb_data


def _auth(user_tuple: tuple[str, str, str]) -> dict[str, str]:
    uid, sid, role = user_tuple
    tok = create_access_token({"sub": uid, "salon_id": sid, "role": role, "tv": 1})
    return {"Authorization": f"Bearer {tok}"}


def test_device_token_register_refresh_and_logout_deactivate():
    client = TestClient(app)
    salon_id, _, _, owner, _, staff_a, _ = _seed_tenant()
    fcm_tok = f"fcm_test_token_{uuid.uuid4().hex}_{uuid.uuid4().hex}"

    # Register for owner
    r1 = client.post(
        "/api/v1/notifications/devices",
        headers=_auth(owner),
        json={"token": fcm_tok, "platform": "android", "deviceLabel": "Pixel 8"},
    )
    assert r1.status_code == 200, r1.text

    # Re-registering same token under another user reassigns it (shared phone safety)
    r2 = client.post(
        "/api/v1/notifications/devices",
        headers=_auth(staff_a),
        json={"token": fcm_tok, "platform": "android"},
    )
    assert r2.status_code == 200, r2.text

    db = SessionLocal()
    row = db.query(UserDeviceTokenModel).filter(UserDeviceTokenModel.fcm_token == fcm_tok).first()
    assert row is not None
    assert row.user_id == staff_a[0]
    assert row.salon_id == salon_id
    assert row.is_active is True
    db.close()

    # Logout unregisters token
    r3 = client.delete(f"/api/v1/notifications/devices/{fcm_tok}", headers=_auth(staff_a))
    assert r3.status_code == 200
    db = SessionLocal()
    row = db.query(UserDeviceTokenModel).filter(UserDeviceTokenModel.fcm_token == fcm_tok).first()
    assert row is not None and row.is_active is False
    db.close()


def test_notification_role_branch_scoping_and_dedupe():
    client = TestClient(app)
    salon_id, br_a, br_b, owner, recep_a, staff_a, staff_b = _seed_tenant()

    # Low stock alert targets Manager & Receptionist in branch A only
    with patch("app.services.push_service.get_firebase_app", return_value=None):
        sent1 = queue_low_stock_alert_if_crossed(
            salon_id=salon_id,
            item_id="itm_1",
            item_name="Keratin Serum",
            prev_pct=40,
            new_pct=25,
            new_stock=5,
            unit="btl",
            branch_id=br_a,
        )
        assert sent1 is True

        # Dedupe blocks repeat alert inside 24h
        row_dup = create_and_dispatch_notification(
            salon_id=salon_id,
            branch_id=br_a,
            notification_type="low_stock",
            title="Keratin Serum is running out of stock",
            body="20% left",
            target_roles=["SALON_MANAGER", "SALON_RECEPTIONIST"],
            dedupe_key="low_stock:itm_1",
            dedupe_window_minutes=24 * 60,
        )
        assert row_dup is None

        # Already below 30% does not re-trigger
        sent_still_low = queue_low_stock_alert_if_crossed(
            salon_id=salon_id,
            item_id="itm_2",
            item_name="Shampoo",
            prev_pct=20,
            new_pct=15,
            new_stock=3,
            unit="btl",
            branch_id=br_a,
        )
        assert sent_still_low is False

        # Targeted booking alert for stylist A in branch A
        create_and_dispatch_notification(
            salon_id=salon_id,
            branch_id=br_a,
            notification_type="new_booking",
            title="New online booking: Priya",
            body="Haircut at 4:00 PM",
            target_roles=["SALON_MANAGER", "SALON_RECEPTIONIST"],
            target_user_id=staff_a[0],
            dedupe_key=f"booking:{uuid.uuid4().hex}",
            dedupe_window_minutes=60,
        )

    own_feed = client.get("/api/v1/notifications", headers=_auth(owner)).json()
    rec_feed = client.get("/api/v1/notifications", headers=_auth(recep_a)).json()
    sta_feed = client.get("/api/v1/notifications", headers=_auth(staff_a)).json()
    stb_feed = client.get("/api/v1/notifications", headers=_auth(staff_b)).json()

    assert own_feed["unreadCount"] == 2
    assert rec_feed["unreadCount"] == 2
    assert sta_feed["unreadCount"] == 1
    assert sta_feed["notifications"][0]["type"] == "new_booking"
    assert stb_feed["unreadCount"] == 0

    # Mark single notification read for owner
    nid = own_feed["notifications"][0]["id"]
    mr = client.post(f"/api/v1/notifications/{nid}/read", headers=_auth(owner))
    assert mr.status_code == 200
    assert client.get("/api/v1/notifications", headers=_auth(owner)).json()["unreadCount"] == 1

    # Mark all read
    ra = client.post("/api/v1/notifications/read-all", headers=_auth(owner))
    assert ra.status_code == 200
    assert client.get("/api/v1/notifications", headers=_auth(owner)).json()["unreadCount"] == 0


def test_notification_preferences_invoice_opt_in():
    client = TestClient(app)
    _, _, _, owner, _, _, _ = _seed_tenant()

    defaults = client.get("/api/v1/notifications/preferences", headers=_auth(owner)).json()
    assert defaults["newBooking"] is True
    assert defaults["lowStock"] is True
    assert defaults["geofenceExit"] is True
    assert defaults["aiHandoff"] is True
    assert defaults["invoiceCreated"] is False

    upd = client.put(
        "/api/v1/notifications/preferences",
        headers=_auth(owner),
        json={"invoiceCreated": True, "lowStock": False},
    ).json()
    assert upd["invoiceCreated"] is True
    assert upd["lowStock"] is False
