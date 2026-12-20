"""Tests for salon/branch geofence radius, staff check-in/heartbeat/check-out, owner online/offline presence, and billing gate."""

from datetime import datetime, timedelta
import math

import pytest
from fastapi.testclient import TestClient

from app.core.database import Base, SessionLocal, engine
from app.core.models import (
    BranchModel,
    CustomerModel,
    InvoiceModel,
    SalonModel,
    ServiceModel,
    StaffAttendanceLogModel,
    StaffLocationLogModel,
    StaffModel,
    UserModel,
)
from app.core.security import create_access_token, hash_password
from app.main import app, ensure_schema_compatibility
from app.services.geofence_service import (
    STALE_PRESENCE_SECONDS,
    evaluate_staff_presence,
    haversine_meters,
    resolve_geofence_config,
)


SALON_LAT = 12.9716
SALON_LNG = 77.5946


def _offset_lat(lat: float, meters_north: float) -> float:
    return lat + (meters_north / 111320.0)


@pytest.fixture()
def geofence_env():
    Base.metadata.create_all(bind=engine)
    ensure_schema_compatibility()
    db = SessionLocal()
    for tbl_model in (InvoiceModel, StaffLocationLogModel, StaffAttendanceLogModel, CustomerModel, ServiceModel, StaffModel, UserModel, BranchModel):
        db.query(tbl_model).filter(tbl_model.salon_id == "sln_geo_test").delete()
    db.query(SalonModel).filter(SalonModel.id == "sln_geo_test").delete()
    db.commit()
    salon = SalonModel(
        id="sln_geo_test",
        name="Geofence Test Atelier",
        slug="geofence-test-atelier",
        city="Bengaluru",
        billing_mode="staff_self_billing",
        subscription_status="active",
        cash_enabled=True,
        geofence_enabled=True,
        geofence_radius_meters=100,
    )
    branch = BranchModel(
        id="brn_geo_main",
        salon_id=salon.id,
        name="Indiranagar Flagship",
        city="Bengaluru",
        chairs=6,
    )
    owner = UserModel(
        id="usr_geo_owner",
        salon_id=salon.id,
        name="Atelier Owner",
        email="owner@geotest.local",
        password_hash=hash_password("Pass123!"),
        role="SALON_MANAGER",
        is_active=True,
        token_version=1,
    )
    staff_user = UserModel(
        id="usr_geo_staff",
        salon_id=salon.id,
        branch_id=branch.id,
        name="Aarav Stylist",
        email="aarav@geotest.local",
        phone="9876501234",
        password_hash=hash_password("Pass123!"),
        role="SALON_STAFF",
        is_active=True,
        token_version=1,
    )
    rec_user = UserModel(
        id="usr_geo_rec",
        salon_id=salon.id,
        branch_id=branch.id,
        name="Priya Desk",
        email="priya@geotest.local",
        phone="9876509999",
        password_hash=hash_password("Pass123!"),
        role="SALON_RECEPTIONIST",
        is_active=True,
        token_version=1,
    )
    staff_member = StaffModel(
        id="stf_geo_aarav",
        salon_id=salon.id,
        branch_id=branch.id,
        name="Aarav Stylist",
        email="aarav@geotest.local",
        phone="9876501234",
        role="Senior Stylist",
        commission_rate=20.0,
        is_clocked_in=False,
        status="clocked_out",
    )
    svc = ServiceModel(
        id="svc_geo_cut",
        salon_id=salon.id,
        name="Signature Haircut",
        category="Hair",
        price=500.0,
        duration_minutes=45,
        is_active=True,
    )
    db.add_all([salon, branch, owner, staff_user, rec_user, staff_member, svc])
    db.commit()

    def _tok(u: UserModel):
        return {
            "Authorization": f"Bearer {create_access_token({'sub': u.id, 'email': u.email, 'role': u.role, 'salon_id': u.salon_id, 'tv': u.token_version})}"
        }

    env = {
        "client": TestClient(app),
        "db": db,
        "salon": salon,
        "branch": branch,
        "owner_h": _tok(owner),
        "staff_h": _tok(staff_user),
        "rec_h": _tok(rec_user),
        "staff": staff_member,
        "svc": svc,
    }
    try:
        yield env
    finally:
        db.query(InvoiceModel).filter(InvoiceModel.salon_id == salon.id).delete()
        db.query(CustomerModel).filter(CustomerModel.salon_id == salon.id).delete()
        db.query(StaffLocationLogModel).filter(StaffLocationLogModel.salon_id == salon.id).delete()
        db.query(StaffAttendanceLogModel).filter(StaffAttendanceLogModel.salon_id == salon.id).delete()
        db.query(ServiceModel).filter(ServiceModel.salon_id == salon.id).delete()
        db.query(StaffModel).filter(StaffModel.salon_id == salon.id).delete()
        db.query(UserModel).filter(UserModel.salon_id == salon.id).delete()
        db.query(BranchModel).filter(BranchModel.salon_id == salon.id).delete()
        db.query(SalonModel).filter(SalonModel.id == salon.id).delete()
        db.commit()
        db.close()


def test_haversine_distance_accuracy():
    d0 = haversine_meters(SALON_LAT, SALON_LNG, SALON_LAT, SALON_LNG)
    assert math.isclose(d0, 0.0, abs_tol=0.1)
    d50 = haversine_meters(SALON_LAT, SALON_LNG, _offset_lat(SALON_LAT, 50), SALON_LNG)
    assert 48.0 <= d50 <= 52.0
    d250 = haversine_meters(SALON_LAT, SALON_LNG, _offset_lat(SALON_LAT, 250), SALON_LNG)
    assert 245.0 <= d250 <= 255.0


def test_full_geofence_checkin_out_of_bounds_billing_gate_and_checkout(geofence_env):
    c = geofence_env["client"]
    owner_h = geofence_env["owner_h"]
    staff_h = geofence_env["staff_h"]
    rec_h = geofence_env["rec_h"]
    svc_id = geofence_env["svc"].id
    branch_id = geofence_env["branch"].id
    db = geofence_env["db"]

    # 1. Owner sets salon pin + 100m radius
    r = c.put(
        "/api/v1/salon",
        headers=owner_h,
        json={
            "latitude": SALON_LAT,
            "longitude": SALON_LNG,
            "geofenceRadiusMeters": 100,
            "geofenceEnabled": True,
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["geofenceRadiusMeters"] == 100
    assert r.json()["geofenceEnabled"] is True

    # Invalid radius rejected
    r_bad = c.put("/api/v1/salon", headers=owner_h, json={"geofenceRadiusMeters": 5})
    assert r_bad.status_code == 400

    # 2. Staff check-in without GPS rejected (400)
    r = c.post("/api/v1/staff/me/check-in", headers=staff_h, json={})
    assert r.status_code == 400

    # 3. Staff check-in 250m away rejected (403)
    r = c.post(
        "/api/v1/staff/me/check-in",
        headers=staff_h,
        json={"latitude": _offset_lat(SALON_LAT, 250), "longitude": SALON_LNG},
    )
    assert r.status_code == 403
    assert "250" in r.json()["detail"] or "away" in r.json()["detail"].lower()

    # Billing while not checked in blocked (403)
    inv_payload = {
        "branchId": branch_id,
        "staffId": "stf_geo_aarav",
        "staffName": "Aarav Stylist",
        "customerName": "Walk-in Test",
        "customerPhone": "9000011111",
        "paymentMethod": "CASH",
        "status": "paid",
        "items": [{"id": svc_id, "serviceId": svc_id, "name": "Signature Haircut", "type": "service", "price": 500, "quantity": 1, "staffId": "stf_geo_aarav", "staffName": "Aarav Stylist"}],
    }
    r = c.post("/api/v1/invoices", headers=staff_h, json=inv_payload)
    assert r.status_code == 403
    assert "check in" in r.json()["detail"].lower()

    # Receptionist is NOT blocked by staff geofence lock (uses its own client phone)
    r_rec = c.post("/api/v1/invoices", headers=rec_h, json={**inv_payload, "customerPhone": "9000099999"})
    assert r_rec.status_code == 200, r_rec.text

    # 4. Staff checks in 35m from salon -> accepted & online
    r = c.post(
        "/api/v1/staff/me/check-in",
        headers=staff_h,
        json={"latitude": _offset_lat(SALON_LAT, 35), "longitude": SALON_LNG, "accuracyMeters": 8},
    )
    assert r.status_code == 200, r.text
    assert r.json()["isOnline"] is True
    assert r.json()["presenceStatus"] == "online"
    assert r.json()["canBillNow"] is True

    # Billing inside radius succeeds
    r_bill_ok = c.post(
        "/api/v1/invoices",
        headers=staff_h,
        json={**inv_payload, "latitude": _offset_lat(SALON_LAT, 40), "longitude": SALON_LNG},
    )
    assert r_bill_ok.status_code == 200, r_bill_ok.text

    # 5. Staff moves 220m outside salon -> ping flags offline + leftGeofenceAt
    r_out1 = c.post(
        "/api/v1/staff/me/location-ping",
        headers=staff_h,
        json={"latitude": _offset_lat(SALON_LAT, 220), "longitude": SALON_LNG},
    )
    assert r_out1.status_code == 200, r_out1.text
    assert r_out1.json()["isInside"] is False
    assert r_out1.json()["isOnline"] is False
    assert r_out1.json()["presenceStatus"] == "offline"
    assert r_out1.json()["outOfBounds"] is True
    first_left_at = r_out1.json()["leftGeofenceAt"]
    assert first_left_at

    # Second ping still out of bounds preserves FIRST exit timestamp
    r_out2 = c.post(
        "/api/v1/staff/me/location-ping",
        headers=staff_h,
        json={"latitude": _offset_lat(SALON_LAT, 310), "longitude": SALON_LNG},
    )
    assert r_out2.status_code == 200
    assert r_out2.json()["leftGeofenceAt"] == first_left_at

    # Owner dashboard /staff/presence sees staff OFFLINE + outOfBounds + leftGeofenceLabel + audit log
    r_pres = c.get("/api/v1/staff/presence", headers=owner_h)
    assert r_pres.status_code == 200, r_pres.text
    pres = r_pres.json()
    assert pres["offlineCount"] == 1
    assert pres["outOfBoundsCount"] == 1
    st_row = pres["staff"][0]
    assert st_row["presenceStatus"] == "offline"
    assert st_row["outOfBounds"] is True
    assert st_row["leftGeofenceLabel"]
    assert any(ev["eventType"] == "out_of_bounds" for ev in pres["events"])

    # Billing while out of bounds is blocked (403)
    r_block = c.post("/api/v1/invoices", headers=staff_h, json=inv_payload)
    assert r_block.status_code == 403
    assert "left at" in r_block.json()["detail"].lower()

    # 6. Staff returns inside radius -> back online, leftGeofenceAt cleared, billing unlocked
    r_back = c.post(
        "/api/v1/staff/me/location-ping",
        headers=staff_h,
        json={"latitude": _offset_lat(SALON_LAT, 20), "longitude": SALON_LNG},
    )
    assert r_back.status_code == 200
    assert r_back.json()["isInside"] is True
    assert r_back.json()["isOnline"] is True
    assert r_back.json()["leftGeofenceAt"] is None

    # Passing out-of-bounds coords directly during billing ALSO blocks & immediately marks offline
    r_direct_out = c.post(
        "/api/v1/invoices",
        headers=staff_h,
        json={**inv_payload, "latitude": _offset_lat(SALON_LAT, 500), "longitude": SALON_LNG},
    )
    assert r_direct_out.status_code == 403

    # 7. Stale heartbeat detection marks online staff offline with signalLost=True
    db.expire_all()
    st_db = db.query(StaffModel).filter(StaffModel.id == "stf_geo_aarav").first()
    st_db.is_within_geofence = True
    st_db.last_seen_at = datetime.utcnow() - timedelta(seconds=STALE_PRESENCE_SECONDS + 30)
    db.commit()
    gf_cfg = resolve_geofence_config(geofence_env["salon"], geofence_env["branch"])
    stale_pres = evaluate_staff_presence(st_db, gf_cfg)
    assert stale_pres["isOnline"] is False
    assert stale_pres["signalLost"] is True

    # 8. Check-out records clockedOutAt & audit event, and blocks billing
    r_co = c.post(
        "/api/v1/staff/me/check-out",
        headers=staff_h,
        json={"latitude": _offset_lat(SALON_LAT, 15), "longitude": SALON_LNG},
    )
    assert r_co.status_code == 200, r_co.text
    assert r_co.json()["presenceStatus"] == "offline"
    assert r_co.json()["clockedOutAt"]
    ev_types = {
        ev.event_type
        for ev in db.query(StaffLocationLogModel).filter(StaffLocationLogModel.salon_id == "sln_geo_test").all()
    }
    assert {"check_in", "out_of_bounds", "re_entered", "billing_blocked", "check_out"}.issubset(ev_types)
