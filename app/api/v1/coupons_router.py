"""Public Gift Wheel coupon APIs and authenticated Customer CRM coupon management."""

from __future__ import annotations

import os
import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from sqlalchemy import func, or_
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

# Gift Wheel (Men's & Women's custom wheels) is enabled ONLY for salons owned by this account.
GIFT_WHEEL_DEFAULT_EMAILS = ("outlookgood9@gmail.com",)

# Ordered clockwise matching the approved Men's & Women's wheel artwork.
# Probabilities are expressed in basis points (sum == 10000 => 100.00%).
MEN_WHEEL_SLOTS: List[Dict[str, Any]] = [
    {
        "slot_id": "men-head-massage",
        "audience": "men",
        "code_prefix": "MHEAD",
        "label": "10 MIN HEAD MASSAGE",
        "title": "Free 10 Min Head Massage",
        "condition_text": "Complimentary 10-minute head massage at the studio. Valid 15 days.",
        "discount_percent": 0.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 0,
        "weight_bps": 500,  # 5.00% — lowest probability
    },
    {
        "slot_id": "men-next-50",
        "audience": "men",
        "code_prefix": "MNEXT50",
        "label": "NEXT VISIT 50%",
        "title": "50% Off Next Visit",
        "condition_text": "Enjoy 50% off on your next grooming visit within 15 days.",
        "discount_percent": 0.0,  # Next-visit reward; does not reduce today's booking total
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 0,
        "weight_bps": 2375,  # 23.75%
    },
    {
        "slot_id": "men-hair-wash",
        "audience": "men",
        "code_prefix": "MWASH",
        "label": "HAIR WASH",
        "title": "Complimentary Hair Wash",
        "condition_text": "Free refreshing hair wash at the studio. Valid 15 days.",
        "discount_percent": 0.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 0,
        "weight_bps": 2375,  # 23.75%
    },
    {
        "slot_id": "men-beard",
        "audience": "men",
        "code_prefix": "MBEARD",
        "label": "BEARD",
        "title": "Complimentary Beard Trim",
        "condition_text": "Free beard trim & shaping with your visit. Valid 15 days.",
        "discount_percent": 0.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 0,
        "weight_bps": 2375,  # 23.75%
    },
    {
        "slot_id": "men-pct-10",
        "audience": "men",
        "code_prefix": "M10OFF",
        "label": "10% OFF",
        "title": "10% Off Your Booking",
        "condition_text": "Applies 10% off on today's grooming bill at the studio. Valid 15 days.",
        "discount_percent": 10.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 0,
        "weight_bps": 2375,  # 23.75%
    },
]

WOMEN_WHEEL_SLOTS: List[Dict[str, Any]] = [
    {
        "slot_id": "women-eyebrow",
        "audience": "women",
        "code_prefix": "WBROW",
        "label": "Free eye brow",
        "title": "Free Eyebrow Threading",
        "condition_text": "Complimentary eyebrow threading at the studio. Valid 15 days.",
        "discount_percent": 0.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 0,
        "weight_bps": 2375,  # 23.75%
    },
    {
        "slot_id": "women-next-skin-50",
        "audience": "women",
        "code_prefix": "WSKIN50",
        "label": "Next visit skin service 50 % off",
        "title": "Next Visit Skin Service 50% Off",
        "condition_text": "Enjoy 50% off any skin service on your next visit within 15 days.",
        "discount_percent": 0.0,  # Next-visit reward; does not reduce today's booking total
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 0,
        "weight_bps": 2375,  # 23.75%
    },
    {
        "slot_id": "women-pct-25",
        "audience": "women",
        "code_prefix": "W25OFF",
        "label": "25%off above 1000",
        "title": "25% Off Above ₹1,000",
        "condition_text": "Unlocked on salon bills of ₹1,000 or more. Valid 15 days.",
        "discount_percent": 25.0,
        "flat_discount": 0.0,
        "min_spend": 1000.0,
        "min_services": 0,
        "weight_bps": 2375,  # 23.75%
    },
    {
        "slot_id": "women-gel-polish",
        "audience": "women",
        "code_prefix": "WGEL2",
        "label": "Gel polish free 2 hands",
        "title": "Free Gel Polish (2 Hands)",
        "condition_text": "Complimentary gel polish application for both hands. Valid 15 days.",
        "discount_percent": 0.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 0,
        "weight_bps": 500,  # 5.00% — lowest probability
    },
    {
        "slot_id": "women-hair-wash",
        "audience": "women",
        "code_prefix": "WWASH",
        "label": "Hair wash",
        "title": "Complimentary Hair Wash",
        "condition_text": "Free refreshing hair wash at the studio. Valid 15 days.",
        "discount_percent": 0.0,
        "flat_discount": 0.0,
        "min_spend": 0.0,
        "min_services": 0,
        "weight_bps": 2375,  # 23.75%
    },
]

SLOT_DEFINITIONS: Dict[str, Dict[str, Any]] = {
    s["slot_id"]: s for s in (*MEN_WHEEL_SLOTS, *WOMEN_WHEEL_SLOTS)
}

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _allowed_gift_wheel_emails() -> set[str]:
    raw_env = os.getenv("GIFT_WHEEL_ENABLED_EMAILS", "").strip()
    if raw_env:
        return {e.strip().lower() for e in raw_env.split(",") if e.strip()}
    return {e.lower() for e in GIFT_WHEEL_DEFAULT_EMAILS}


def is_gift_wheel_enabled_for_salon(db: Optional[Session], salon: Optional[SalonModel]) -> bool:
    """Returns True strictly if the salon belongs to an allowlisted Gift Wheel account."""
    if salon is None:
        return False
    allowlist = _allowed_gift_wheel_emails()
    if not allowlist:
        return False
    salon_email = (getattr(salon, "email", None) or "").strip().lower()
    if salon_email and salon_email in allowlist:
        return True
    if db is None:
        return False
    matched_user = (
        db.query(UserModel.id)
        .filter(
            UserModel.salon_id == salon.id,
            UserModel.is_active == True,
            func.lower(UserModel.email).in_(allowlist),
        )
        .first()
    )
    return matched_user is not None


def pick_weighted_slot(audience: str, roll_override: Optional[int] = None) -> Tuple[int, Dict[str, Any]]:
    """Selects a wheel slice using basis-point weights summing to 10000 via CSPRNG."""
    slots = MEN_WHEEL_SLOTS if audience == "men" else WOMEN_WHEEL_SLOTS
    total_bps = sum(int(s["weight_bps"]) for s in slots)
    roll = secrets.randbelow(total_bps) if roll_override is None else (roll_override % total_bps)
    acc = 0
    for idx, slot in enumerate(slots):
        acc += int(slot["weight_bps"])
        if roll < acc:
            return idx, slot
    return len(slots) - 1, slots[-1]


def _make_coupon_code(prefix: str) -> str:
    suffix = "".join(_CODE_ALPHABET[secrets.randbelow(len(_CODE_ALPHABET))] for _ in range(4))
    return f"{prefix}-{suffix}"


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
    if not is_gift_wheel_enabled_for_salon(db, salon):
        raise HTTPException(status_code=403, detail="Gift wheel offers are not enabled for this salon.")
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
    if not spec:
        raise HTTPException(status_code=400, detail="Unrecognized Gift Wheel coupon offer.")
    audience = spec["audience"]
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
        title=spec["title"][:160],
        condition_text=spec["condition_text"],
        discount_percent=float(spec["discount_percent"]),
        flat_discount=float(spec["flat_discount"]),
        min_spend=float(spec["min_spend"]),
        min_services=int(spec["min_services"]),
        status="expired" if now >= expires_at else "active",
        source="gift_wheel",
        claimed_at=claimed_at,
        expires_at=expires_at,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@coupons_router.post("/api/v1/public/salons/{salon_slug}/coupons/spin")
def spin_public_gift_wheel(
    salon_slug: str,
    request: Request,
    data: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
):
    """Performs a server-weighted spin for the salon's Men's or Women's Gift Wheel."""
    _enforce_ip_rate_limit(
        request,
        "public_coupon_spin_ip",
        max_requests=25,
        window_seconds=600,
        detail="Too many spin attempts. Please wait a few minutes.",
    )
    _resolve_public_salon(db, salon_slug)

    audience = str(data.get("audience") or "women").strip().lower()
    if audience not in ("men", "women"):
        raise HTTPException(status_code=400, detail="Audience must be 'men' or 'women'.")

    idx, slot = pick_weighted_slot(audience)
    now = datetime.utcnow()
    expires = now + timedelta(days=COUPON_EXPIRY_DAYS)
    return {
        "success": True,
        "index": idx,
        "offer": {
            "slotId": slot["slot_id"],
            "audience": audience,
            "code": _make_coupon_code(slot["code_prefix"]),
            "title": slot["title"],
            "conditionText": slot["condition_text"],
            "claimedAt": now.isoformat(),
            "expiresAt": expires.isoformat(),
        },
    }


@coupons_router.post("/api/v1/public/salons/{salon_slug}/coupons/claim")
def claim_public_coupon(
    salon_slug: str,
    request: Request,
    data: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
):
    """Saves a customer's spun Gift Wheel coupon directly into the salon's Customer CRM."""
    _enforce_ip_rate_limit(
        request,
        "public_coupon_claim_ip",
        max_requests=25,
        window_seconds=600,
        detail="Too many coupon requests. Please wait a few minutes.",
    )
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
    _enforce_ip_rate_limit(
        request,
        "public_coupon_lookup_ip",
        max_requests=30,
        window_seconds=600,
        detail="Too many coupon lookup requests. Please wait a few minutes.",
    )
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
