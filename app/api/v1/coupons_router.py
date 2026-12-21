"""Public Gift Wheel coupon APIs and authenticated Customer CRM coupon management."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.api.v1.router import (
    _enforce_ip_rate_limit,
    _upsert_salon_customer,
    get_current_user_and_salon,
    is_salon_operationally_entitled,
)
from app.core.database import get_db
from app.core.models import CustomerModel, SalonModel, UserModel
from app.core.models_coupons import COUPON_EXPIRY_DAYS, CustomerCouponModel

coupons_router = APIRouter(tags=["CustomerCoupons"])

SLOT_DEFINITIONS: Dict[str, Dict[str, Any]] = {
    "men-pct-15": {
        "audience": "men",
        "title": "15% Off Your Booking",
        "condition_text": "Applies on today's grooming bill at the studio.",
        "discount_percent": 15.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 0,
    },
    "men-free-beard": {
        "audience": "men",
        "title": "Free Beard Trim & Styling",
        "condition_text": "Complimentary with any Haircut booking.",
        "discount_percent": 0.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 1,
    },
    "men-flat-200": {
        "audience": "men",
        "title": "Flat ₹200 Off",
        "condition_text": "Unlocked on bookings of ₹999 or more.",
        "discount_percent": 0.0,
        "flat_discount": 200.0,
        "min_spend": 999.0,
        "min_services": 0,
    },
    "men-free-wash": {
        "audience": "men",
        "title": "Free Scalp Massage & Wash",
        "condition_text": "Complimentary with any Haircut or grooming service.",
        "discount_percent": 0.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 1,
    },
    "men-combo-20": {
        "audience": "men",
        "title": "20% Off Combo (2+ Services)",
        "condition_text": "Add 2 or more services together to unlock 20% off.",
        "discount_percent": 20.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 2,
    },
    "women-pct-15": {
        "audience": "women",
        "title": "15% Off Your Booking",
        "condition_text": "Applies on today's salon bill at the studio.",
        "discount_percent": 15.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 0,
    },
    "women-free-spa": {
        "audience": "women",
        "title": "Free Express Hair Spa",
        "condition_text": "Unlocked on bookings of ₹1,199 or more.",
        "discount_percent": 0.0,
        "flat_discount": 0.0,
        "min_spend": 1199.0,
        "min_services": 0,
    },
    "women-flat-300": {
        "audience": "women",
        "title": "Flat ₹300 Off",
        "condition_text": "Unlocked on bookings of ₹1,500 or more.",
        "discount_percent": 0.0,
        "flat_discount": 300.0,
        "min_spend": 1500.0,
        "min_services": 0,
    },
    "women-free-blow": {
        "audience": "women",
        "title": "Free Blowdry & Styling",
        "condition_text": "Complimentary with any Haircut or Hair Colour.",
        "discount_percent": 0.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 1,
    },
    "women-combo-20": {
        "audience": "women",
        "title": "20% Off Combo (2+ Services)",
        "condition_text": "Add 2 or more services together to unlock 20% off.",
        "discount_percent": 20.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 2,
    },
}


def _phone_key(raw: Any) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return digits[-10:] if len(digits) >= 10 else digits


def _parse_iso_dt(raw: Any, fallback: datetime) -> datetime:
    if not raw:
        return fallback
    try:
        txt = str(raw).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(txt)
        return dt.replace(tzinfo=None)
    except Exception:
        return fallback


def _resolve_public_salon(db: Session, salon_slug: str) -> SalonModel:
    slug_clean = (salon_slug or "").strip().lower()
    salon = db.query(SalonModel).filter(
        (SalonModel.slug.ilike(slug_clean)) | (SalonModel.id == salon_slug)
    ).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon not found.")
    if (salon.subscription_status or "").strip().lower() == "suspended":
        raise HTTPException(status_code=403, detail="This salon is not currently accepting online offers.")
    if not is_salon_operationally_entitled(salon, now=datetime.utcnow()):
        raise HTTPException(status_code=402, detail="Salon subscription or trial is inactive.")
    return salon


def upsert_customer_coupon(
    db: Session,
    *,
    salon_id: str,
    customer_id: Optional[str],
    customer_phone: str,
    customer_name: str,
    offer: Dict[str, Any],
) -> Optional[CustomerCouponModel]:
    """Idempotently stores a gift wheel coupon on the customer CRM record with 15-day expiry."""
    code = str(offer.get("code") or "").strip().upper()[:48]
    slot_id = str(offer.get("slotId") or "").strip()
    if not code:
        return None
    phone_norm = _phone_key(customer_phone)
    now = datetime.utcnow()

    existing = (
        db.query(CustomerCouponModel)
        .filter(CustomerCouponModel.salon_id == salon_id, CustomerCouponModel.code == code)
        .first()
    )
    if existing is not None:
        if phone_norm and existing.customer_phone and existing.customer_phone != phone_norm:
            raise HTTPException(status_code=409, detail="This coupon code is already linked to another number.")
        if customer_id and not existing.customer_id:
            existing.customer_id = customer_id
        if phone_norm and not existing.customer_phone:
            existing.customer_phone = phone_norm
        if customer_name and not existing.customer_name:
            existing.customer_name = customer_name[:128]
        existing.updated_at = now
        db.commit()
        db.refresh(existing)
        return existing

    # Always resolve trusted reward terms from server catalogue when slotId matches.
    spec = SLOT_DEFINITIONS.get(slot_id)
    audience = (spec["audience"] if spec else str(offer.get("audience") or "women")).strip().lower()
    if audience not in ("men", "women"):
        audience = "women"
    claimed_at = _parse_iso_dt(offer.get("claimedAt"), now)
    # Cap expiry strictly to 15 days from claimed_at so client cannot forge longer validity.
    max_expiry = claimed_at + timedelta(days=COUPON_EXPIRY_DAYS)
    requested_expiry = _parse_iso_dt(offer.get("expiresAt"), max_expiry)
    expires_at = min(requested_expiry, max_expiry)

    row = CustomerCouponModel(
        salon_id=salon_id,
        customer_id=customer_id,
        customer_phone=phone_norm,
        customer_name=(customer_name or "").strip()[:128],
        code=code,
        audience=audience,
        slot_id=slot_id,
        title=(spec["title"] if spec else str(offer.get("title") or "Salon Gift Coupon"))[:160],
        condition_text=(spec["condition_text"] if spec else str(offer.get("conditionText") or "")),
        discount_percent=float(spec["discount_percent"] if spec else 0.0),
        flat_discount=float(spec["flat_discount"] if spec else 0.0),
        min_spend=float(spec["min_spend"] if spec else 0.0),
        min_services=int(spec["min_services"] if spec else 0),
        status="expired" if now >= expires_at else "active",
        source="gift_wheel",
        claimed_at=claimed_at,
        expires_at=expires_at,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@coupons_router.post("/api/v1/public/salons/{salon_slug}/coupons/claim")
def claim_public_coupon(
    salon_slug: str,
    request: Request,
    data: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
):
    """Saves a customer's spun Gift Wheel coupon directly into the salon's Customer CRM."""
    _enforce_ip_rate_limit(request, "public_coupon_claim_ip", max_requests=25, window_seconds=600, detail="Too many coupon requests. Please wait a few minutes.")
    salon = _resolve_public_salon(db, salon_slug)

    phone_norm = _phone_key(data.get("customerPhone") or data.get("phone"))
    name_clean = str(data.get("customerName") or data.get("name") or "").strip()
    if len(phone_norm) < 10:
        raise HTTPException(status_code=400, detail="Please enter a valid 10-digit mobile number to save this coupon.")

    offer_payload = data.get("offer") if isinstance(data.get("offer"), dict) else data
    if not str(offer_payload.get("code") or "").strip():
        raise HTTPException(status_code=400, detail="Coupon code is required.")

    customer = _upsert_salon_customer(
        db,
        salon_id=salon.id,
        branch_id="",
        name=name_clean or f"Guest {phone_norm[-4:]}",
        phone=phone_norm,
        tags=["Gift Wheel"],
        allow_create_without_phone=False,
    )

    coupon = upsert_customer_coupon(
        db,
        salon_id=salon.id,
        customer_id=customer.id if customer else None,
        customer_phone=phone_norm,
        customer_name=customer.name if customer else (name_clean or f"Guest {phone_norm[-4:]}"),
        offer=offer_payload,
    )
    if not coupon:
        raise HTTPException(status_code=400, detail="Could not save coupon.")
    return {"success": True, "coupon": coupon.to_dict()}


@coupons_router.get("/api/v1/public/salons/{salon_slug}/coupons")
def lookup_public_coupons(
    salon_slug: str,
    request: Request,
    phone: str = Query(..., min_length=10),
    db: Session = Depends(get_db),
):
    """Returns a customer's saved active & expired coupons for this salon by mobile number."""
    _enforce_ip_rate_limit(request, "public_coupon_lookup_ip", max_requests=30, window_seconds=600, detail="Too many coupon lookup requests. Please wait a few minutes.")
    salon = _resolve_public_salon(db, salon_slug)
    phone_norm = _phone_key(phone)
    if len(phone_norm) < 10:
        raise HTTPException(status_code=400, detail="Valid 10-digit mobile number required.")

    rows = (
        db.query(CustomerCouponModel)
        .filter(
            CustomerCouponModel.salon_id == salon.id,
            CustomerCouponModel.customer_phone == phone_norm,
        )
        .order_by(CustomerCouponModel.claimed_at.desc())
        .all()
    )
    now = datetime.utcnow()
    items = [r.to_dict(now) for r in rows]
    return {
        "coupons": items,
        "activeCoupons": [c for c in items if c["status"] == "active"],
        "expiredCoupons": [c for c in items if c["status"] == "expired"],
        "redeemedCoupons": [c for c in items if c["status"] == "redeemed"],
    }


def _find_customer_coupons(db: Session, salon_id: str, customer: CustomerModel):
    phone_norm = _phone_key(customer.phone)
    if phone_norm:
        cond = or_(
            CustomerCouponModel.customer_id == customer.id,
            CustomerCouponModel.customer_phone == phone_norm,
        )
    else:
        cond = CustomerCouponModel.customer_id == customer.id
    return (
        db.query(CustomerCouponModel)
        .filter(CustomerCouponModel.salon_id == salon_id, cond)
        .order_by(CustomerCouponModel.claimed_at.desc())
        .all()
    )


@coupons_router.get("/api/v1/customers/{customer_id}/coupons")
def list_customer_crm_coupons(
    customer_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    """Customer CRM Coupons tab endpoint: returns owned (active), redeemed, and expired coupons."""
    _, salon = context
    customer = (
        db.query(CustomerModel)
        .filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon.id)
        .first()
    )
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found.")

    rows = _find_customer_coupons(db, salon.id, customer)
    now = datetime.utcnow()
    items = [r.to_dict(now) for r in rows]
    return {
        "coupons": items,
        "activeCoupons": [c for c in items if c["status"] == "active"],
        "expiredCoupons": [c for c in items if c["status"] == "expired"],
        "redeemedCoupons": [c for c in items if c["status"] == "redeemed"],
    }


def _get_customer_coupon_scoped(
    db: Session,
    salon_id: str,
    customer_id: str,
    coupon_id: str,
) -> CustomerCouponModel:
    customer = (
        db.query(CustomerModel)
        .filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon_id)
        .first()
    )
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found.")
    coupon = (
        db.query(CustomerCouponModel)
        .filter(CustomerCouponModel.id == coupon_id, CustomerCouponModel.salon_id == salon_id)
        .first()
    )
    if not coupon:
        raise HTTPException(status_code=404, detail="Coupon not found.")
    phone_norm = _phone_key(customer.phone)
    belongs_to_customer = coupon.customer_id == customer.id or (
        bool(phone_norm) and coupon.customer_phone == phone_norm
    )
    if not belongs_to_customer:
        raise HTTPException(status_code=404, detail="Coupon not found for this customer.")
    return coupon


@coupons_router.post("/api/v1/customers/{customer_id}/coupons/{coupon_id}/redeem")
def redeem_customer_coupon(
    customer_id: str,
    coupon_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    _, salon = context
    coupon = _get_customer_coupon_scoped(db, salon.id, customer_id, coupon_id)
    now = datetime.utcnow()
    eff = coupon.effective_status(now)
    if eff == "expired":
        raise HTTPException(status_code=400, detail="This coupon has expired and cannot be redeemed.")
    if eff == "redeemed":
        raise HTTPException(status_code=400, detail="This coupon was already redeemed.")

    coupon.status = "redeemed"
    coupon.redeemed_at = now
    coupon.updated_at = now
    if not coupon.customer_id:
        coupon.customer_id = customer_id
    db.commit()
    db.refresh(coupon)
    return {"success": True, "coupon": coupon.to_dict(now)}


@coupons_router.delete("/api/v1/customers/{customer_id}/coupons/{coupon_id}")
def delete_customer_coupon(
    customer_id: str,
    coupon_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    _, salon = context
    coupon = _get_customer_coupon_scoped(db, salon.id, customer_id, coupon_id)
    db.delete(coupon)
    db.commit()
    return {"success": True, "deletedId": coupon_id}
