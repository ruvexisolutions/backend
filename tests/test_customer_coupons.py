"""End-to-end tests for Gift Wheel coupons linked to Customer CRM."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.database import Base, SessionLocal, engine
from app.core.models import BranchModel, CustomerModel, SalonModel, ServiceModel, UserModel
from app.core.models_coupons import COUPON_EXPIRY_DAYS, CustomerCouponModel
from app.core.security import create_access_token
from app.main import app


@pytest.fixture()
def coupons_env(monkeypatch):
    Base.metadata.create_all(bind=engine)
    monkeypatch.setenv("APP_ENV", "test")

    db = SessionLocal()
    salon_a = SalonModel(
        id="sln_cpn_a",
        name="Coupon Test Salon A",
        slug="cpn-test-a",
        subscription_status="active",
    )
    salon_b = SalonModel(
        id="sln_cpn_b",
        name="Coupon Test Salon B",
        slug="cpn-test-b",
        subscription_status="active",
    )
    branch_a = BranchModel(
        id="br_cpn_a",
        salon_id=salon_a.id,
        name="Main Branch",
    )
    svc_a = ServiceModel(
        id="svc_cpn_a",
        salon_id=salon_a.id,
        name="Precision Haircut",
        category="Hair",
        price=600.0,
        duration_minutes=45,
        is_active=True,
        is_online_bookable=True,
    )
    user_a = UserModel(
        id="usr_cpn_a",
        salon_id=salon_a.id,
        name="Owner A",
        email="owner-cpn-a@test.local",
        role="SALON_MANAGER",
        is_active=True,
        token_version=1,
    )
    user_b = UserModel(
        id="usr_cpn_b",
        salon_id=salon_b.id,
        name="Owner B",
        email="owner-cpn-b@test.local",
        role="SALON_MANAGER",
        is_active=True,
        token_version=1,
    )
    other_cust_a = CustomerModel(
        id="cst_cpn_other",
        salon_id=salon_a.id,
        branch_id=branch_a.id,
        name="Other Client",
        phone="9999900001",
    )
    for obj in (salon_a, salon_b, branch_a, svc_a, user_a, user_b, other_cust_a):
        db.merge(obj)
    db.commit()
    db.close()

    tok_a = create_access_token(
        {"sub": "usr_cpn_a", "salon_id": "sln_cpn_a", "role": "SALON_MANAGER", "tv": 1}
    )
    tok_b = create_access_token(
        {"sub": "usr_cpn_b", "salon_id": "sln_cpn_b", "role": "SALON_MANAGER", "tv": 1}
    )
    yield (
        TestClient(app),
        {"Authorization": f"Bearer {tok_a}"},
        {"Authorization": f"Bearer {tok_b}"},
    )


def test_claim_caps_expiry_and_uses_server_terms(coupons_env):
    client, hdr_a, _ = coupons_env
    claimed_at = datetime.utcnow()
    forged_expiry = (claimed_at + timedelta(days=365)).isoformat()

    res = client.post(
        "/api/v1/public/salons/cpn-test-a/coupons/claim",
        json={
            "customerName": "Priya Nair",
            "customerPhone": "+91 98765 43210",
            "offer": {
                "slotId": "women-flat-300",
                "audience": "women",
                "code": "wflat300-ab12",
                "title": "Forged 99% Off",
                "discountPercent": 99,
                "flatDiscount": 9999,
                "claimedAt": claimed_at.isoformat(),
                "expiresAt": forged_expiry,
            },
        },
    )
    assert res.status_code == 200, res.text
    cpn = res.json()["coupon"]
    assert cpn["code"] == "WFLAT300-AB12"
    assert cpn["title"] == "Flat ₹300 Off"
    assert cpn["flatDiscount"] == 300.0
    assert cpn["discountPercent"] == 0.0
    assert cpn["minSpend"] == 1500.0
    assert cpn["status"] == "active"
    assert cpn["isExpired"] is False
    assert cpn["daysLeft"] == COUPON_EXPIRY_DAYS

    # Verify expiry was clamped strictly to <= 15 days from claimed_at
    parsed_exp = datetime.fromisoformat(cpn["expiresAt"])
    assert (parsed_exp - claimed_at).total_seconds() <= (COUPON_EXPIRY_DAYS * 86400) + 2

    # Same coupon code cannot be claimed by a different mobile number
    clash = client.post(
        "/api/v1/public/salons/cpn-test-a/coupons/claim",
        json={
            "customerName": "Someone Else",
            "customerPhone": "9811112222",
            "offer": {"slotId": "women-flat-300", "code": "WFLAT300-AB12"},
        },
    )
    assert clash.status_code == 409

    # Phone normalization works on public lookup
    lookup = client.get("/api/v1/public/salons/cpn-test-a/coupons?phone=9876543210")
    assert lookup.status_code == 200, lookup.text
    assert len(lookup.json()["activeCoupons"]) == 1
    assert lookup.json()["activeCoupons"][0]["code"] == "WFLAT300-AB12"

    # Customer CRM Coupons tab shows the saved coupon
    cust_id = cpn["customerId"]
    assert cust_id
    crm_res = client.get(f"/api/v1/customers/{cust_id}/coupons", headers=hdr_a)
    assert crm_res.status_code == 200, crm_res.text
    assert len(crm_res.json()["activeCoupons"]) == 1
    assert len(crm_res.json()["expiredCoupons"]) == 0
    assert len(crm_res.json()["redeemedCoupons"]) == 0

    # Verify customer received "Gift Wheel" tag in CRM
    db = SessionLocal()
    cust = db.query(CustomerModel).filter(CustomerModel.id == cust_id).first()
    assert cust is not None
    assert "Gift Wheel" in (cust.tags_json or "")
    db.close()


def test_booking_hook_expiry_redeem_delete_and_isolation(coupons_env):
    client, hdr_a, hdr_b = coupons_env
    future_date = (datetime.utcnow() + timedelta(days=2)).strftime("%Y-%m-%d")

    # Public booking with giftOffer links coupon directly onto CRM customer
    book_res = client.post(
        "/api/v1/public/salons/cpn-test-a/book",
        json={
            "branchId": "br_cpn_a",
            "customerName": "Rohan Verma",
            "customerPhone": "9123456789",
            "serviceIds": ["svc_cpn_a"],
            "date": future_date,
            "startTime": "11:00 AM",
            "giftOffer": {
                "slotId": "men-flat-200",
                "audience": "men",
                "code": "MFLAT200-ZK9P",
                "claimedAt": datetime.utcnow().isoformat(),
            },
        },
    )
    assert book_res.status_code == 200, book_res.text
    cust_id = book_res.json()["customer"]["id"]

    # Add an expired coupon directly in DB to verify split + redeem guard
    db = SessionLocal()
    expired_row = CustomerCouponModel(
        id="cpn_expired_test",
        salon_id="sln_cpn_a",
        customer_id=cust_id,
        customer_phone="9123456789",
        customer_name="Rohan Verma",
        code="MGIFT15-OLD1",
        audience="men",
        slot_id="men-pct-15",
        title="15% Off Your Booking",
        condition_text="Applies on today's grooming bill at the studio.",
        discount_percent=15.0,
        status="active",
        claimed_at=datetime.utcnow() - timedelta(days=20),
        expires_at=datetime.utcnow() - timedelta(days=5),
    )
    db.merge(expired_row)
    db.commit()
    db.close()

    crm_res = client.get(f"/api/v1/customers/{cust_id}/coupons", headers=hdr_a)
    assert crm_res.status_code == 200, crm_res.text
    body = crm_res.json()
    assert len(body["activeCoupons"]) == 1
    assert len(body["expiredCoupons"]) == 1
    active_id = body["activeCoupons"][0]["id"]
    assert body["activeCoupons"][0]["flatDiscount"] == 200.0
    assert body["expiredCoupons"][0]["isExpired"] is True
    assert body["expiredCoupons"][0]["daysLeft"] == 0

    # Cannot redeem expired coupon
    exp_redeem = client.post(
        f"/api/v1/customers/{cust_id}/coupons/cpn_expired_test/redeem",
        headers=hdr_a,
    )
    assert exp_redeem.status_code == 400

    # Cross-salon isolation (Salon B cannot view, redeem, or delete)
    assert client.get(f"/api/v1/customers/{cust_id}/coupons", headers=hdr_b).status_code == 404
    assert (
        client.post(f"/api/v1/customers/{cust_id}/coupons/{active_id}/redeem", headers=hdr_b).status_code
        == 404
    )
    assert (
        client.delete(f"/api/v1/customers/{cust_id}/coupons/{active_id}", headers=hdr_b).status_code
        == 404
    )

    # Cross-customer isolation within same salon
    assert (
        client.post(
            f"/api/v1/customers/cst_cpn_other/coupons/{active_id}/redeem",
            headers=hdr_a,
        ).status_code
        == 404
    )

    # Redeem valid coupon succeeds; double redeem rejected
    redeem_ok = client.post(
        f"/api/v1/customers/{cust_id}/coupons/{active_id}/redeem",
        headers=hdr_a,
    )
    assert redeem_ok.status_code == 200, redeem_ok.text
    assert redeem_ok.json()["coupon"]["status"] == "redeemed"
    redeem_again = client.post(
        f"/api/v1/customers/{cust_id}/coupons/{active_id}/redeem",
        headers=hdr_a,
    )
    assert redeem_again.status_code == 400

    # Delete expired coupon succeeds
    del_res = client.delete(
        f"/api/v1/customers/{cust_id}/coupons/cpn_expired_test",
        headers=hdr_a,
    )
    assert del_res.status_code == 200
    assert del_res.json()["deletedId"] == "cpn_expired_test"

    after = client.get(f"/api/v1/customers/{cust_id}/coupons", headers=hdr_a).json()
    assert len(after["redeemedCoupons"]) == 1
    assert len(after["expiredCoupons"]) == 0
