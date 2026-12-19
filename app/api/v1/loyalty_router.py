"""Digital Loyalty Card, Rules Configuration & Point Ledger API (/api/v1/loyalty/*)."""

from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, Optional
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.api.v1.router import (
    _build_staff_customer_ownership_sets,
    _enforce_ip_rate_limit,
    _find_salon_customer_by_phone,
    _is_customer_owned_by_staff,
    assert_record_branch_access,
    is_staff_user,
    quantize_money,
    require_operational_manager,
    require_trial_or_active_subscription,
    resolve_linked_staff_record,
    resolve_user_branch_id,
    to_decimal,
)
from app.core.database import get_db
from app.core.models import (
    CustomerMembershipModel,
    CustomerModel,
    LoyaltyConfigModel,
    LoyaltyTransactionModel,
    SalonModel,
    UserModel,
)
from app.services.crm_loyalty_service import (
    ensure_customer_loyalty_card_number,
    get_active_customer_membership,
    get_effective_loyalty_config,
    get_loyalty_config_row,
    record_loyalty_transaction,
)

loyalty_router = APIRouter(prefix="/api/v1", tags=["Loyalty"])


@loyalty_router.get("/loyalty/config")
def get_loyalty_config(
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    _, salon = context
    return get_effective_loyalty_config(db, salon.id)


@loyalty_router.put("/loyalty/config")
def update_loyalty_config(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    _, salon = context
    cfg = get_loyalty_config_row(db, salon.id)
    if not cfg:
        cfg = LoyaltyConfigModel(
            id=f"lcfg_{uuid.uuid4().hex[:12]}",
            salon_id=salon.id,
        )
        db.add(cfg)

    if "isEnabled" in payload:
        cfg.is_enabled = bool(payload["isEnabled"])
    if "cardTitle" in payload and str(payload["cardTitle"] or "").strip():
        cfg.card_title = str(payload["cardTitle"]).strip()[:128]
    if "earnRatePercent" in payload:
        rate = float(quantize_money(to_decimal(payload["earnRatePercent"], "5.00")))
        if rate < 0 or rate > 100:
            raise HTTPException(status_code=400, detail="Earn rate percent must be between 0 and 100.")
        cfg.earn_rate_percent = rate
    if "pointValueInr" in payload:
        pv = float(quantize_money(to_decimal(payload["pointValueInr"], "1.00")))
        if pv <= 0 or pv > 100:
            raise HTTPException(status_code=400, detail="Point value in INR must be between 0.01 and 100.")
        cfg.point_value_inr = pv
    if "minRedeemPoints" in payload:
        mrp = int(payload["minRedeemPoints"])
        if mrp < 0 or mrp > 100000:
            raise HTTPException(status_code=400, detail="Invalid minRedeemPoints.")
        cfg.min_redeem_points = mrp
    if "maxRedeemPercent" in payload:
        mr_pct = float(quantize_money(to_decimal(payload["maxRedeemPercent"], "50.00")))
        if mr_pct < 0 or mr_pct > 100:
            raise HTTPException(status_code=400, detail="Max redeem percent must be between 0 and 100.")
        cfg.max_redeem_percent = mr_pct
    if "stampTarget" in payload:
        st_tgt = int(payload["stampTarget"])
        if st_tgt < 1 or st_tgt > 50:
            raise HTTPException(status_code=400, detail="Stamp target must be between 1 and 50.")
        cfg.stamp_target = st_tgt
    if "stampRewardTitle" in payload and str(payload["stampRewardTitle"] or "").strip():
        cfg.stamp_reward_title = str(payload["stampRewardTitle"]).strip()[:160]
    if "welcomeBonusPoints" in payload:
        wb = int(payload["welcomeBonusPoints"])
        if wb < 0 or wb > 10000:
            raise HTTPException(status_code=400, detail="Welcome bonus points must be between 0 and 10000.")
        cfg.welcome_bonus_points = wb

    cfg.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(cfg)
    return cfg.to_dict()


def _build_digital_card_payload(
    db: Session,
    salon: SalonModel,
    cust: CustomerModel,
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    card_num = ensure_customer_loyalty_card_number(db, cust, commit=True)
    active_mem = get_active_customer_membership(db, salon.id, cust.id)
    db.commit()

    txns = (
        db.query(LoyaltyTransactionModel)
        .filter(
            LoyaltyTransactionModel.salon_id == salon.id,
            LoyaltyTransactionModel.customer_id == cust.id,
        )
        .order_by(LoyaltyTransactionModel.created_at.desc())
        .limit(30)
        .all()
    )
    stamp_target = max(1, int(cfg.get("stampTarget") or 10))
    stamps = int(cust.loyalty_stamps or 0)
    points = max(0, int(cust.loyalty_points or 0))
    point_val = float(cfg.get("pointValueInr") or 1.0)
    rewards_available = stamps // stamp_target
    stamps_in_cycle = stamps % stamp_target

    return {
        "cardNumber": card_num,
        "qrPayload": f"RUVEXI:LOYALTY:{salon.slug}:{card_num}",
        "sharePath": f"/book/{salon.slug}?card={card_num}",
        "salonId": salon.id,
        "salonName": salon.name,
        "salonLogo": salon.logo_url or salon.logo,
        "customer": cust.to_dict(),
        "customerId": cust.id,
        "customerName": cust.name,
        "customerPhone": cust.phone,
        "vipTier": cust.vip_tier or "Standard",
        "activeMembership": active_mem.to_dict() if active_mem else None,
        "pointsBalance": points,
        "pointsValueInr": float(quantize_money(Decimal(points) * Decimal(str(point_val)))),
        "lifetimePoints": int(cust.loyalty_lifetime_points or points),
        "stampsCount": stamps,
        "stampTarget": stamp_target,
        "stampsInCurrentCycle": stamps_in_cycle,
        "rewardsAvailable": rewards_available,
        "stampRewardTitle": cfg.get("stampRewardTitle") or "Complimentary Signature Service",
        "config": cfg,
        "transactions": [t.to_dict() for t in txns],
    }


@loyalty_router.get("/loyalty/customers/{customer_id}/card")
def get_customer_loyalty_card(
    customer_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    user, salon = context
    cust = (
        db.query(CustomerModel)
        .filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon.id)
        .first()
    )
    if not cust:
        raise HTTPException(status_code=404, detail="Customer not found.")
    assert_record_branch_access(user, salon.id, cust.branch_id, db)

    if is_staff_user(user):
        eff_b = resolve_user_branch_id(user, salon.id, db)
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=eff_b)
        owned_cids, owned_phones = _build_staff_customer_ownership_sets(db, salon.id, eff_b, linked_st, user)
        if not _is_customer_owned_by_staff(cust, linked_st, owned_cids, owned_phones):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access restricted to your own clients.")

    cfg = get_effective_loyalty_config(db, salon.id)
    return _build_digital_card_payload(db, salon, cust, cfg)


@loyalty_router.get("/loyalty/lookup")
def lookup_loyalty_card(
    code: str = Query(..., min_length=2),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    user, salon = context
    clean = code.strip()
    if clean.upper().startswith("RUVEXI:LOYALTY:"):
        clean = clean.split(":")[-1].strip()

    cust = (
        db.query(CustomerModel)
        .filter(
            CustomerModel.salon_id == salon.id,
            CustomerModel.loyalty_card_number == clean.upper(),
        )
        .first()
    )
    if not cust:
        cust = _find_salon_customer_by_phone(db, salon.id, clean)
    if not cust:
        raise HTTPException(status_code=404, detail="No customer loyalty card matches that code or phone.")

    assert_record_branch_access(user, salon.id, cust.branch_id, db)
    if is_staff_user(user):
        eff_b = resolve_user_branch_id(user, salon.id, db)
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=eff_b)
        owned_cids, owned_phones = _build_staff_customer_ownership_sets(db, salon.id, eff_b, linked_st, user)
        if not _is_customer_owned_by_staff(cust, linked_st, owned_cids, owned_phones):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access restricted to your own clients.")

    cfg = get_effective_loyalty_config(db, salon.id)
    return _build_digital_card_payload(db, salon, cust, cfg)


@loyalty_router.post("/loyalty/customers/{customer_id}/adjust")
def adjust_customer_loyalty(
    customer_id: str,
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    user, salon = context
    cust = (
        db.query(CustomerModel)
        .filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon.id)
        .first()
    )
    if not cust:
        raise HTTPException(status_code=404, detail="Customer not found.")
    assert_record_branch_access(user, salon.id, cust.branch_id, db)

    try:
        points_delta = int(payload.get("pointsDelta") or 0)
        stamps_delta = int(payload.get("stampsDelta") or 0)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="pointsDelta and stampsDelta must be integers.")
    if points_delta == 0 and stamps_delta == 0:
        raise HTTPException(status_code=400, detail="Provide a non-zero pointsDelta or stampsDelta.")

    reason = str(payload.get("reason") or payload.get("description") or "Manual loyalty adjustment").strip()
    filters = [CustomerModel.id == customer_id, CustomerModel.salon_id == salon.id]
    if points_delta < 0:
        filters.append(CustomerModel.loyalty_points >= abs(points_delta))
    if stamps_delta < 0:
        filters.append(CustomerModel.loyalty_stamps >= abs(stamps_delta))

    updates: Dict[Any, Any] = {
        CustomerModel.loyalty_points: CustomerModel.loyalty_points + points_delta,
        CustomerModel.loyalty_stamps: CustomerModel.loyalty_stamps + stamps_delta,
    }
    if points_delta > 0:
        updates[CustomerModel.loyalty_lifetime_points] = CustomerModel.loyalty_lifetime_points + points_delta

    updated = db.query(CustomerModel).filter(*filters).update(updates, synchronize_session=False)
    if updated != 1:
        raise HTTPException(status_code=400, detail="Adjustment would make customer loyalty points or stamps negative.")
    db.refresh(cust)
    ensure_customer_loyalty_card_number(db, cust)

    record_loyalty_transaction(
        db,
        salon_id=salon.id,
        branch_id=cust.branch_id or "",
        customer=cust,
        txn_type="bonus" if points_delta > 0 else "adjustment",
        points_delta=points_delta,
        stamps_delta=stamps_delta,
        description=reason,
        performed_by_user_id=user.id,
        performed_by_name=user.name,
    )
    db.commit()
    db.refresh(cust)
    cfg = get_effective_loyalty_config(db, salon.id)
    return _build_digital_card_payload(db, salon, cust, cfg)


@loyalty_router.post("/loyalty/customers/{customer_id}/redeem-stamp")
def redeem_loyalty_stamp_reward(
    customer_id: str,
    payload: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    user, salon = context
    cust = (
        db.query(CustomerModel)
        .filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon.id)
        .first()
    )
    if not cust:
        raise HTTPException(status_code=404, detail="Customer not found.")
    assert_record_branch_access(user, salon.id, cust.branch_id, db)

    if is_staff_user(user):
        eff_b = resolve_user_branch_id(user, salon.id, db)
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=eff_b)
        owned_cids, owned_phones = _build_staff_customer_ownership_sets(db, salon.id, eff_b, linked_st, user)
        if not _is_customer_owned_by_staff(cust, linked_st, owned_cids, owned_phones):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access restricted to your own clients.")

    cfg = get_effective_loyalty_config(db, salon.id)
    if not cfg.get("isEnabled", True):
        raise HTTPException(status_code=400, detail="Loyalty program is currently disabled for this salon.")
    stamp_target = max(1, int(cfg.get("stampTarget") or 10))
    updated = (
        db.query(CustomerModel)
        .filter(
            CustomerModel.id == customer_id,
            CustomerModel.salon_id == salon.id,
            CustomerModel.loyalty_stamps >= stamp_target,
        )
        .update(
            {CustomerModel.loyalty_stamps: CustomerModel.loyalty_stamps - stamp_target},
            synchronize_session=False,
        )
    )
    if updated != 1:
        cur_stamps = int(cust.loyalty_stamps or 0)
        raise HTTPException(
            status_code=400,
            detail=f"Customer has {cur_stamps}/{stamp_target} stamps. Need {max(0, stamp_target - cur_stamps)} more visit(s) to unlock '{cfg.get('stampRewardTitle')}'.",
        )
    db.refresh(cust)
    reward_title = str(payload.get("notes") or cfg.get("stampRewardTitle") or "Stamp Reward Redeemed").strip()
    record_loyalty_transaction(
        db,
        salon_id=salon.id,
        branch_id=cust.branch_id or "",
        customer=cust,
        txn_type="stamp_redeem",
        points_delta=0,
        stamps_delta=-stamp_target,
        description=f"Redeemed {stamp_target} stamps: {reward_title}",
        performed_by_user_id=user.id,
        performed_by_name=user.name,
    )
    db.commit()
    db.refresh(cust)
    return _build_digital_card_payload(db, salon, cust, cfg)


@loyalty_router.get("/public/salons/{salon_slug}/loyalty-card/{card_or_phone}")
def get_public_customer_loyalty_card(
    salon_slug: str,
    card_or_phone: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """Public masked digital loyalty card view by opaque card number only (no phone enumeration, read-only)."""
    _enforce_ip_rate_limit(
        request,
        "public_loyalty_card",
        max_requests=30,
        window_seconds=300,
        detail="Too many loyalty card lookups. Please wait a few minutes.",
    )
    salon = db.query(SalonModel).filter(SalonModel.slug.ilike(salon_slug.strip())).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon not found.")

    clean = card_or_phone.strip().upper()
    if not clean.startswith("RVX-"):
        raise HTTPException(status_code=404, detail="Please use your digital loyalty card number (RVX-...).")
    cust = (
        db.query(CustomerModel)
        .filter(
            CustomerModel.salon_id == salon.id,
            CustomerModel.loyalty_card_number == clean,
        )
        .first()
    )
    if not cust:
        raise HTTPException(status_code=404, detail="Loyalty card not found.")

    cfg = get_effective_loyalty_config(db, salon.id)
    # Read-only lookup: avoid mutating DB rows on public unauthenticated GET
    now = datetime.utcnow()
    active_mem_rows = (
        db.query(CustomerMembershipModel)
        .filter(
            CustomerMembershipModel.salon_id == salon.id,
            CustomerMembershipModel.customer_id == cust.id,
            CustomerMembershipModel.status == "active",
        )
        .order_by(CustomerMembershipModel.created_at.desc())
        .all()
    )
    active_mem = next(
        (r for r in active_mem_rows if not r.expires_at or r.expires_at.replace(tzinfo=None) >= now),
        None,
    )
    card_num = cust.loyalty_card_number or clean

    phone_digits = "".join(c for c in (cust.phone or "") if c.isdigit())
    masked_phone = f"******{phone_digits[-4:]}" if len(phone_digits) >= 4 else ""
    stamp_target = max(1, int(cfg.get("stampTarget") or 10))
    stamps = int(cust.loyalty_stamps or 0)
    points = max(0, int(cust.loyalty_points or 0))
    point_val = float(cfg.get("pointValueInr") or 1.0)

    return {
        "cardNumber": card_num,
        "salonName": salon.name,
        "salonSlug": salon.slug,
        "salonLogo": salon.logo_url or salon.logo,
        "customerName": cust.name,
        "maskedPhone": masked_phone,
        "vipTier": cust.vip_tier or "Standard",
        "activeMembership": {
            "planName": active_mem.plan_name,
            "discountPercent": float(active_mem.discount_percent),
            "expiresAt": active_mem.expires_at.isoformat() if active_mem.expires_at else None,
        }
        if active_mem
        else None,
        "cardTitle": cfg.get("cardTitle") or "Privilege Loyalty Card",
        "pointsBalance": points,
        "pointsValueInr": float(quantize_money(Decimal(points) * Decimal(str(point_val)))),
        "stampsCount": stamps,
        "stampTarget": stamp_target,
        "stampsInCurrentCycle": stamps % stamp_target,
        "rewardsAvailable": stamps // stamp_target,
        "stampRewardTitle": cfg.get("stampRewardTitle") or "Complimentary Signature Service",
    }
