"""End-to-end tests for owner-gated Gift Wheel coupons linked to Customer CRM."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.v1.coupons_router import (
    MEN_WHEEL_SLOTS,
    WOMEN_WHEEL_SLOTS,
    pick_weighted_slot,
)
from app.core.database import Base, SessionLocal, engine
from app.core.models import BranchModel, CustomerModel, SalonModel, ServiceModel, UserModel
from app.core.models_coupons import COUPON_EXPIRY_DAYS, CustomerCouponModel
from app.core.security import create_access_token
from app.main import app


@pytest.fixture()
def coupons_env(monkeypatch):
    Base.metadata.create_all(bind=engine)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.delenv("GIFT_WHEEL_ENABLED_EMAILS", raising=False)

    db = SessionLocal()
    salon_a = SalonModel(
        id="sln_cpn_a",
        name="OLG Test Salon",
        slug="cpn-test-a",
        email="studio@olg.test",  # User email below grants Gift Wheel access
        subscription_status="active",
    )
    salon_b = SalonModel(
        id="sln_cpn_b",
        name="Other Salon",
        slug="cpn-test-b",
        email="other@test.local",
        subscription_status="active",
    )
    branch_a = BranchModel(
        id="br_cpn_a",
        salon_id=salon_a.id,
        name="Main Branch",
    )
    branch_b = BranchModel(
        id="br_cpn_b",
        salon_id=salon_b.id,
        name="Other Branch",
    )
    svc_a = ServiceModel(
        id="svc_cpn_a",
        salon_id=salon_a.id,
        name="Precision Haircut",
        category="Hair",
        price=1200.0,
        duration_minutes=45,
        is_active=True,
        is_online_bookable=True,
    )
    svc_b = ServiceModel(
        id="svc_cpn_b",
        salon_id=salon_b.id,
        name="Standard Cut",
        category="Hair",
        price=500.0,
        duration_minutes=30,
        is_active=True,
        is_online_bookable=True,
    )
    user_a = UserModel(
        id="usr_cpn_a",
        salon_id=salon_a.id,
        name="OLG Owner",
        email="outlookgood9@gmail.com",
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
    for obj in (salon_a, salon_b, branch_a, branch_b, svc_a, svc_b, user_a, user_b, other_cust_a):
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


def test_weighted_probabilities_lowest_for_head_massage_and_gel_polish():
    assert sum(s["weight_bps"] for s in MEN_WHEEL_SLOTS) == 10000
    assert sum(s["weight_bps"] for s in WOMEN_WHEEL_SLOTS) == 10000

    men_counts = {s["slot_id"]: 0 for s in MEN_WHEEL_SLOTS}
    women_counts = {s["slot_id"]: 0 for s in WOMEN_WHEEL_SLOTS}
    for roll in range(10000):
        _, ms = pick_weighted_slot("men", roll_override=roll)
        men_counts[ms["slot_id"]] += 1
        _, ws = pick_weighted_slot("women", roll_override=roll)
        women_counts[ws["slot_id"]] += 1

    assert men_counts["men-head-massage"] == 500
    assert men_counts["men-head-massage"] < min(
        v for k, v in men_counts.items() if k != "men-head-massage"
    )
    assert women_counts["women-gel-polish"] == 500
    assert women_counts["women-gel-polish"] < min(
        v for k, v in women_counts.items() if k != "women-gel-polish"
    )


def test_gift_wheel_exclusive_to_target_salon(coupons_env):
    client, hdr_a, hdr_b = coupons_env

    # Public salon flag: enabled for outlookgood9@gmail.com salon only
    prof_a = client.get("/api/v1/public/salons/cpn-test-a")
    assert prof_a.status_code == 200, prof_a.text
    assert prof_a.json()["salon"]["giftWheelEnabled"] is True

    prof_b = client.get("/api/v1/public/salons/cpn-test-b")
    assert prof_b.status_code == 200, prof_b.text
    assert prof_b.json()["salon"]["giftWheelEnabled"] is False

    # Authenticated /salon flag matches too
    assert client.get("/api/v1/salon", headers=hdr_a).json()["giftWheelEnabled"] is True
    assert client.get("/api/v1/salon", headers=hdr_b).json()["giftWheelEnabled"] is False

    # Salon B is blocked on spin, claim, and lookup
    assert (
        client.post("/api/v1/public/salons/cpn-test-b/coupons/spin", json={"audience": "men"}).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/public/salons/cpn-test-b/coupons/claim",
            json={
                "customerPhone": "9876500000",
                "offer": {"slotId": "men-pct-10", "code": "M10OFF-NOPE"},
            },
        ).status_code
        == 403
    )
    assert (
        client.get("/api/v1/public/salons/cpn-test-b/coupons?phone=9876500000").status_code == 403
    )

    # Booking on Salon B with forged giftOffer does NOT persist coupon
    future_date = (datetime.utcnow() + timedelta(days=3)).strftime("%Y-%m-%d")
    book_b = client.post(
        "/api/v1/public/salons/cpn-test-b/book",
        json={
            "branchId": "br_cpn_b",
            "customerName": "Guest B",
            "customerPhone": "9876500009",
            "serviceIds": ["svc_cpn_b"],
            "date": future_date,
            "startTime": "12:00 PM",
            "giftOffer": {"slotId": "women-pct-25", "code": "W25OFF-NOPE"},
        },
    )
    assert book_b.status_code == 200, book_b.text
    db = SessionLocal()
    assert db.query(CustomerCouponModel).filter(CustomerCouponModel.salon_id == "sln_cpn_b").count() == 0
    db.close()

    # Salon A can spin both Men's and Women's wheels
    spin_men = client.post("/api/v1/public/salons/cpn-test-a/coupons/spin", json={"audience": "men"})
    assert spin_men.status_code == 200, spin_men.text
    assert 0 <= spin_men.json()["index"] < 5
    assert spin_men.json()["offer"]["audience"] == "men"

    spin_women = client.post("/api/v1/public/salons/cpn-test-a/coupons/spin", json={"audience": "women"})
    assert spin_women.status_code == 200, spin_women.text
    assert 0 <= spin_women.json()["index"] < 5
    assert spin_women.json()["offer"]["audience"] == "women"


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
                "slotId": "women-pct-25",
                "audience": "women",
                "code": "w25off-ab12",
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
    assert cpn["code"] == "W25OFF-AB12"
    assert cpn["title"] == "25% Off Above ₹1,000"
    assert cpn["discountPercent"] == 25.0
    assert cpn["flatDiscount"] == 0.0
    assert cpn["minSpend"] == 1000.0
    assert cpn["status"] == "active"
    assert cpn["isExpired"] is False
    assert cpn["daysLeft"] == COUPON_EXPIRY_DAYS

    parsed_exp = datetime.fromisoformat(cpn["expiresAt"])
    assert (parsed_exp - claimed_at).total_seconds() <= (COUPON_EXPIRY_DAYS * 86400) + 2

    # Unrecognized slotId rejected
    bad_slot = client.post(
        "/api/v1/public/salons/cpn-test-a/coupons/claim",
        json={
            "customerName": "Test",
            "customerPhone": "9811112223",
            "offer": {"slotId": "forged-slot", "code": "FORGED-1234"},
        },
    )
    assert bad_slot.status_code == 400

    # Cross-phone collision rejected
    clash = client.post(
        "/api/v1/public/salons/cpn-test-a/coupons/claim",
        json={
            "customerName": "Someone Else",
            "customerPhone": "9811112222",
            "offer": {"slotId": "women-pct-25", "code": "W25OFF-AB12"},
        },
    )
    assert clash.status_code == 409

    # Phone normalization works on public lookup
    lookup = client.get("/api/v1/public/salons/cpn-test-a/coupons?phone=9876543210")
    assert lookup.status_code == 200, lookup.text
    assert len(lookup.json()["activeCoupons"]) == 1
    assert lookup.json()["activeCoupons"][0]["code"] == "W25OFF-AB12"

    cust_id = cpn["customerId"]
    crm_res = client.get(f"/api/v1/customers/{cust_id}/coupons", headers=hdr_a)
    assert crm_res.status_code == 200, crm_res.text
    assert len(crm_res.json()["activeCoupons"]) == 1

    db = SessionLocal()
    cust = db.query(CustomerModel).filter(CustomerModel.id == cust_id).first()
    assert cust is not None
    assert "Gift Wheel" in (cust.tags_json or "")
    db.close()


def test_booking_hook_expiry_redeem_delete_and_isolation(coupons_env):
    client, hdr_a, hdr_b = coupons_env
    future_date = (datetime.utcnow() + timedelta(days=2)).strftime("%Y-%m-%d")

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
                "slotId": "men-pct-10",
                "audience": "men",
                "code": "M10OFF-ZK9P",
                "claimedAt": datetime.utcnow().isoformat(),
            },
        },
    )
    assert book_res.status_code == 200, book_res.text
    cust_id = book_res.json()["customer"]["id"]

    db = SessionLocal()
    expired_row = CustomerCouponModel(
        id="cpn_expired_test",
        salon_id="sln_cpn_a",
        customer_id=cust_id,
        customer_phone="9123456789",
        customer_name="Rohan Verma",
        code="MHEAD-OLD1",
        audience="men",
        slot_id="men-head-massage",
        title="Free 10 Min Head Massage",
        condition_text="Complimentary 10-minute head massage at the studio. Valid 15 days.",
        discount_percent=0.0,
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
    assert body["activeCoupons"][0]["discountPercent"] == 10.0
    assert body["expiredCoupons"][0]["isExpired"] is True
    assert body["expiredCoupons"][0]["daysLeft"] == 0

    assert (
        client.post(
            f"/api/v1/customers/{cust_id}/coupons/cpn_expired_test/redeem",
            headers=hdr_a,
        ).status_code
        == 400
    )

    assert client.get(f"/api/v1/customers/{cust_id}/coupons", headers=hdr_b).status_code == 404
    assert (
        client.post(
            f"/api/v1/customers/{cust_id}/coupons/{active_id}/redeem",
            headers=hdr_b,
        ).status_code
        == 404
    )
    assert (
        client.delete(
            f"/api/v1/customers/{cust_id}/coupons/{active_id}",
            headers=hdr_b,
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/customers/cst_cpn_other/coupons/{active_id}/redeem",
            headers=hdr_a,
        ).status_code
        == 404
    )

    redeem_ok = client.post(
        f"/api/v1/customers/{cust_id}/coupons/{active_id}/redeem",
        headers=hdr_a,
    )
    assert redeem_ok.status_code == 200, redeem_ok.text
    assert redeem_ok.json()["coupon"]["status"] == "redeemed"
    assert (
        client.post(
            f"/api/v1/customers/{cust_id}/coupons/{active_id}/redeem",
            headers=hdr_a,
        ).status_code
        == 400
    )

    del_res = client.delete(
        f"/api/v1/customers/{cust_id}/coupons/cpn_expired_test",
        headers=hdr_a,
    )
    assert del_res.status_code == 200
    assert del_res.json()["deletedId"] == "cpn_expired_test"

    after = client.get(f"/api/v1/customers/{cust_id}/coupons", headers=hdr_a).json()
    assert len(after["redeemedCoupons"]) == 1
    assert len(after["expiredCoupons"]) == 0
