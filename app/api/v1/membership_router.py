"""Enterprise Salon Membership Plans & Customer Subscriptions API (/api/v1/memberships/*)."""

from datetime import datetime, timedelta
import json
import math
from typing import Any, Dict, List, Optional
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.router import (
    _apply_invoice_settlement_to_shift,
    _build_staff_customer_ownership_sets,
    _is_customer_owned_by_staff,
    _resolve_upi,
    apply_for_update,
    assert_billing_mode_allows_caller,
    assert_record_branch_access,
    filter_branch_scoped_records,
    is_manager_or_admin,
    is_staff_user,
    quantize_money,
    require_operational_manager,
    require_trial_or_active_subscription,
    resolve_authorized_branch_id,
    resolve_user_branch_id,
    resolve_write_branch_id,
    to_decimal,
)
from app.core.database import get_db
from app.core.models import (
    BranchModel,
    CustomerMembershipModel,
    CustomerModel,
    InvoiceModel,
    MembershipPlanModel,
    PaymentModel,
    SalonModel,
    UserModel,
    WalletTransactionModel,
)
from app.services.crm_loyalty_service import (
    ensure_customer_loyalty_card_number,
    get_active_customer_membership,
)

membership_router = APIRouter(prefix="/api/v1/memberships", tags=["Memberships"])


@membership_router.get("/plans")
def list_membership_plans(
    branch_id: Optional[str] = Query(default=None),
    include_inactive: bool = Query(default=False),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    user, salon = context
    eff_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    rows = (
        db.query(MembershipPlanModel)
        .filter(MembershipPlanModel.salon_id == salon.id)
        .order_by(MembershipPlanModel.price.asc(), MembershipPlanModel.created_at.desc())
        .all()
    )
    out: List[Dict[str, Any]] = []
    for r in rows:
        if not include_inactive and not r.is_active:
            continue
        if eff_branch_id and not r.all_branches and (r.branch_id or "").strip() and r.branch_id != eff_branch_id:
            continue
        out.append(r.to_dict())
    return out


@membership_router.post("/plans")
def create_membership_plan(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    user, salon = context
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Membership plan name is required.")

    price_val = float(quantize_money(to_decimal(payload.get("price"), "0.00")))
    if price_val < 0:
        raise HTTPException(status_code=400, detail="Membership plan price cannot be negative.")

    try:
        duration_days = int(payload.get("durationDays") or 365)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid durationDays.")
    if duration_days < 1 or duration_days > 3650:
        raise HTTPException(status_code=400, detail="Membership duration must be between 1 and 3650 days.")

    discount_pct = float(quantize_money(to_decimal(payload.get("discountPercent"), "10.00")))
    if discount_pct < 0 or discount_pct > 100:
        raise HTTPException(status_code=400, detail="Membership discount percent must be between 0 and 100.")

    points_mult = float(payload.get("pointsMultiplier") or 1.0)
    if points_mult < 0 or points_mult > 20:
        raise HTTPException(status_code=400, detail="Points multiplier must be between 0 and 20.")

    all_branches = bool(payload.get("allBranches", True))
    mgr_branch = resolve_user_branch_id(user, salon.id, db) if not is_manager_or_admin(user) else None
    user_role_upper = (user.role or "").strip().upper()
    assigned_branch = (getattr(user, "branch_id", None) or "").strip()
    if assigned_branch and user_role_upper in ("SALON_MANAGER", "MANAGER") and all_branches:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Branch-scoped managers can only create plans for their assigned branch.",
        )
    branch_id = ""
    if not all_branches:
        branch_id = resolve_write_branch_id(
            user, salon.id, payload.get("branchId") or payload.get("branch_id"), db, fallback=""
        )

    raw_perks = payload.get("perks")
    if isinstance(raw_perks, list):
        perks = [str(p).strip() for p in raw_perks if str(p).strip()]
    elif isinstance(raw_perks, str):
        perks = [p.strip() for p in raw_perks.split(",") if p.strip()]
    else:
        perks = []

    tier_code = str(payload.get("tierCode") or name).strip()
    plan = MembershipPlanModel(
        id=f"mpn_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        branch_id=branch_id,
        name=name,
        tier_code=tier_code,
        description=str(payload.get("description") or "").strip(),
        price=price_val,
        duration_days=duration_days,
        discount_percent=discount_pct,
        points_multiplier=points_mult,
        perks_json=json.dumps(perks),
        all_branches=all_branches,
        is_active=bool(payload.get("isActive", True)),
        created_at=datetime.utcnow(),
    )
    db.add(plan)
    db.commit()
    db.refresh(plan)
    return plan.to_dict()


@membership_router.put("/plans/{plan_id}")
def update_membership_plan(
    plan_id: str,
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    user, salon = context
    plan = (
        db.query(MembershipPlanModel)
        .filter(MembershipPlanModel.id == plan_id, MembershipPlanModel.salon_id == salon.id)
        .first()
    )
    if not plan:
        raise HTTPException(status_code=404, detail="Membership plan not found.")
    if not plan.all_branches and plan.branch_id:
        assert_record_branch_access(user, salon.id, plan.branch_id, db)
    elif (getattr(user, "branch_id", None) or "").strip() and (user.role or "").strip().upper() in ("SALON_MANAGER", "MANAGER"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Branch-scoped managers cannot modify all-branch membership plans.",
        )

    if "name" in payload and str(payload["name"] or "").strip():
        plan.name = str(payload["name"]).strip()
    if "tierCode" in payload and str(payload["tierCode"] or "").strip():
        plan.tier_code = str(payload["tierCode"]).strip()
    if "description" in payload:
        plan.description = str(payload["description"] or "").strip()
    if "price" in payload:
        price_val = float(quantize_money(to_decimal(payload["price"], "0.00")))
        if price_val < 0:
            raise HTTPException(status_code=400, detail="Membership price cannot be negative.")
        plan.price = price_val
    if "durationDays" in payload:
        dur = int(payload["durationDays"])
        if dur < 1 or dur > 3650:
            raise HTTPException(status_code=400, detail="Membership duration must be between 1 and 3650 days.")
        plan.duration_days = dur
    if "discountPercent" in payload:
        disc = float(quantize_money(to_decimal(payload["discountPercent"], "0.00")))
        if disc < 0 or disc > 100:
            raise HTTPException(status_code=400, detail="Discount percent must be between 0 and 100.")
        plan.discount_percent = disc
    if "pointsMultiplier" in payload:
        pm = float(payload["pointsMultiplier"])
        if pm < 0 or pm > 20:
            raise HTTPException(status_code=400, detail="Points multiplier must be between 0 and 20.")
        plan.points_multiplier = pm
    if "perks" in payload:
        raw_perks = payload["perks"]
        perks = (
            [str(p).strip() for p in raw_perks if str(p).strip()]
            if isinstance(raw_perks, list)
            else [p.strip() for p in str(raw_perks or "").split(",") if p.strip()]
        )
        plan.perks_json = json.dumps(perks)
    if "allBranches" in payload:
        next_all = bool(payload["allBranches"])
        if next_all and (getattr(user, "branch_id", None) or "").strip() and (user.role or "").strip().upper() in ("SALON_MANAGER", "MANAGER"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Branch-scoped managers cannot make a plan available across all branches.",
            )
        plan.all_branches = next_all
        if not next_all:
            raw_b = payload.get("branchId") or payload.get("branch_id") or plan.branch_id
            plan.branch_id = resolve_write_branch_id(user, salon.id, raw_b, db, fallback="")
        else:
            plan.branch_id = ""
    if "isActive" in payload:
        plan.is_active = bool(payload["isActive"])

    db.commit()
    db.refresh(plan)
    return plan.to_dict()


@membership_router.delete("/plans/{plan_id}")
def delete_membership_plan(
    plan_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    user, salon = context
    plan = (
        db.query(MembershipPlanModel)
        .filter(MembershipPlanModel.id == plan_id, MembershipPlanModel.salon_id == salon.id)
        .first()
    )
    if not plan:
        raise HTTPException(status_code=404, detail="Membership plan not found.")
    if not plan.all_branches and plan.branch_id:
        assert_record_branch_access(user, salon.id, plan.branch_id, db)
    elif (getattr(user, "branch_id", None) or "").strip() and (user.role or "").strip().upper() in ("SALON_MANAGER", "MANAGER"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Branch-scoped managers cannot delete all-branch membership plans.",
        )
    db.delete(plan)
    db.commit()
    return {"success": True, "id": plan_id}


@membership_router.get("")
def list_customer_memberships(
    customer_id: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    branch_id: Optional[str] = Query(default=None),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    user, salon = context
    eff_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    q = db.query(CustomerMembershipModel).filter(CustomerMembershipModel.salon_id == salon.id)
    if customer_id:
        q = q.filter(CustomerMembershipModel.customer_id == customer_id)
    rows = q.order_by(CustomerMembershipModel.created_at.desc()).all()

    now = datetime.utcnow()
    dirty = False
    for r in rows:
        if r.status == "active" and r.expires_at and r.expires_at < now:
            r.status = "expired"
            dirty = True
    if dirty:
        db.commit()

    if eff_branch_id:
        rows = filter_branch_scoped_records(rows, eff_branch_id)
    if is_staff_user(user):
        from app.api.v1.router import resolve_linked_staff_record
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=eff_branch_id)
        owned_cids, owned_phones = _build_staff_customer_ownership_sets(
            db, salon.id, eff_branch_id, linked_st, user
        )
        cust_map = {
            c.id: c
            for c in db.query(CustomerModel).filter(CustomerModel.salon_id == salon.id).all()
        }
        rows = [
            r for r in rows
            if r.customer_id in cust_map
            and _is_customer_owned_by_staff(cust_map[r.customer_id], linked_st, owned_cids, owned_phones)
        ]

    if status_filter:
        sf = status_filter.strip().lower()
        rows = [r for r in rows if (r.status or "").lower() == sf]

    return [r.to_dict() for r in rows]


@membership_router.get("/customers/{customer_id}")
def get_customer_membership_detail(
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
        from app.api.v1.router import resolve_linked_staff_record, resolve_user_branch_id
        eff_b = resolve_user_branch_id(user, salon.id, db)
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=eff_b)
        owned_cids, owned_phones = _build_staff_customer_ownership_sets(db, salon.id, eff_b, linked_st, user)
        if not _is_customer_owned_by_staff(cust, linked_st, owned_cids, owned_phones):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access restricted to your own clients.")

    active = get_active_customer_membership(db, salon.id, cust.id)
    db.commit()
    history = (
        db.query(CustomerMembershipModel)
        .filter(
            CustomerMembershipModel.salon_id == salon.id,
            CustomerMembershipModel.customer_id == cust.id,
        )
        .order_by(CustomerMembershipModel.created_at.desc())
        .all()
    )
    return {
        "customerId": cust.id,
        "vipTier": cust.vip_tier,
        "activeMembership": active.to_dict() if active else None,
        "history": [h.to_dict() for h in history],
    }


@membership_router.post("/enroll")
def enroll_customer_membership(
    request: Request,
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    user, salon = context
    customer_id = str(payload.get("customerId") or "").strip()
    if not customer_id:
        raise HTTPException(status_code=400, detail="customerId is required.")

    cust = apply_for_update(
        db.query(CustomerModel).filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon.id),
        db,
    ).first()
    if not cust:
        raise HTTPException(status_code=404, detail="Customer not found in this salon.")
    assert_record_branch_access(user, salon.id, cust.branch_id, db)

    eff_branch_id = resolve_write_branch_id(
        user, salon.id, payload.get("branchId") or payload.get("branch_id") or cust.branch_id, db, fallback=""
    )
    staff_caller = assert_billing_mode_allows_caller(user, salon, eff_branch_id, db)
    if staff_caller:
        owned_cids, owned_phones = _build_staff_customer_ownership_sets(
            db, salon.id, eff_branch_id, staff_caller, user
        )
        if not _is_customer_owned_by_staff(cust, staff_caller, owned_cids, owned_phones):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only enroll your own clients.")

    idem_key = (request.headers.get("Idempotency-Key") or payload.get("idempotencyKey") or "").strip()
    if idem_key:
        existing_mem = (
            db.query(CustomerMembershipModel)
            .filter(
                CustomerMembershipModel.salon_id == salon.id,
                CustomerMembershipModel.customer_id == cust.id,
                CustomerMembershipModel.notes.contains(f"[idem:{idem_key}]"),
            )
            .first()
        )
        if existing_mem:
            existing_inv = (
                db.query(InvoiceModel).filter(InvoiceModel.id == existing_mem.invoice_id).first()
                if existing_mem.invoice_id
                else None
            )
            return {
                "success": True,
                "idempotentReplay": True,
                "membership": existing_mem.to_dict(),
                "customer": cust.to_dict(),
                **({"invoice": existing_inv.to_dict()} if existing_inv else {}),
            }

    caller_is_mgr = is_manager_or_admin(user)
    plan_id = str(payload.get("planId") or "").strip()
    plan = None
    if plan_id:
        plan = (
            db.query(MembershipPlanModel)
            .filter(MembershipPlanModel.id == plan_id, MembershipPlanModel.salon_id == salon.id)
            .first()
        )
        if not plan:
            raise HTTPException(status_code=404, detail="Membership plan not found.")
        if not plan.is_active:
            raise HTTPException(status_code=400, detail="Selected membership plan is inactive.")
        if eff_branch_id and not plan.all_branches and (plan.branch_id or "").strip() and plan.branch_id != eff_branch_id:
            raise HTTPException(status_code=403, detail="Selected membership plan is not valid for this branch.")
    elif not caller_is_mgr:
        raise HTTPException(status_code=400, detail="Please select an active membership plan (planId is required).")

    plan_name = (plan.name if plan else str(payload.get("planName") or payload.get("tierCode") or "Gold Member")).strip()
    tier_code = (plan.tier_code if plan else str(payload.get("tierCode") or plan_name)).strip()
    discount_pct = float(
        plan.discount_percent
        if plan
        else quantize_money(to_decimal(payload.get("discountPercent"), "10.00"))
    )
    if not math.isfinite(discount_pct) or discount_pct < 0 or discount_pct > 100:
        raise HTTPException(status_code=400, detail="Membership discount percent must be between 0 and 100.")
    points_mult = float(plan.points_multiplier if plan else (payload.get("pointsMultiplier") or 1.0))
    if not math.isfinite(points_mult) or points_mult < 0 or points_mult > 20:
        raise HTTPException(status_code=400, detail="Points multiplier must be between 0 and 20.")
    try:
        duration_days = int(plan.duration_days if plan else (payload.get("durationDays") or 365))
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid durationDays.")
    if duration_days < 1 or duration_days > 3650:
        raise HTTPException(status_code=400, detail="Membership duration must be between 1 and 3650 days.")

    if plan and not caller_is_mgr:
        amount_paid_dec = quantize_money(to_decimal(plan.price, "0.00"))
    else:
        raw_amt = payload.get("amountPaid") if payload.get("amountPaid") is not None else (plan.price if plan else 0.0)
        amount_paid_dec = quantize_money(to_decimal(raw_amt, "0.00"))
    if amount_paid_dec < 0:
        raise HTTPException(status_code=400, detail="Membership amount paid cannot be negative.")
    amount_paid = float(amount_paid_dec)

    raw_pm = str(payload.get("paymentMethod") or "UPI").strip().upper()
    if "SPLIT" in raw_pm:
        payment_method = "SPLIT"
    elif "CASH" in raw_pm:
        payment_method = "CASH"
    elif "WALLET" in raw_pm:
        payment_method = "WALLET"
    elif "CARD" in raw_pm:
        payment_method = "CARD"
    elif "UPI" in raw_pm or "PHONEPE" in raw_pm or "GPAY" in raw_pm:
        payment_method = "UPI"
    else:
        raise HTTPException(status_code=400, detail=f"Unsupported payment method '{raw_pm}'.")

    split_bd: Dict[str, Any] = {}
    wallet_debit_dec = to_decimal("0.00")
    branch_obj = (
        db.query(BranchModel).filter(BranchModel.id == eff_branch_id, BranchModel.salon_id == salon.id).first()
        if eff_branch_id
        else None
    )
    eff_upi_vpa, _ = _resolve_upi(branch_obj, salon)
    if amount_paid_dec > 0:
        if payment_method == "CASH" and salon.cash_enabled is False:
            raise HTTPException(status_code=400, detail="Cash payment is disabled for this salon.")
        elif payment_method == "UPI" and not eff_upi_vpa:
            raise HTTPException(status_code=400, detail="UPI is not configured for this branch or salon.")
        elif payment_method == "WALLET":
            wallet_debit_dec = amount_paid_dec
        elif payment_method == "SPLIT":
            raw_bd = payload.get("paymentBreakdown") or payload.get("splitDetails") or {}
            if not isinstance(raw_bd, dict):
                raise HTTPException(status_code=400, detail="Invalid split payment breakdown.")
            c_d = quantize_money(to_decimal(raw_bd.get("cash"), "0.00"))
            u_d = quantize_money(to_decimal(raw_bd.get("upi"), "0.00"))
            cd_d = quantize_money(to_decimal(raw_bd.get("card"), "0.00"))
            w_d = quantize_money(to_decimal(raw_bd.get("wallet"), "0.00"))
            if any(x < 0 for x in (c_d, u_d, cd_d, w_d)):
                raise HTTPException(status_code=400, detail="Split payment amounts cannot be negative.")
            if u_d > 0 and not eff_upi_vpa:
                raise HTTPException(status_code=400, detail="UPI is not configured for this branch or salon.")
            if c_d > 0 and salon.cash_enabled is False:
                raise HTTPException(status_code=400, detail="Cash payment is disabled for this salon.")
            if quantize_money(c_d + u_d + cd_d + w_d) < amount_paid_dec:
                raise HTTPException(status_code=400, detail="Split payment total is less than membership price.")
            wallet_debit_dec = w_d
            split_bd = {"cash": float(c_d), "upi": float(u_d), "card": float(cd_d), "wallet": float(w_d)}

    provided_ref = str(payload.get("transactionReference") or payload.get("bankReference") or "").strip()
    if provided_ref:
        dup_pay = db.query(PaymentModel).filter(
            PaymentModel.salon_id == salon.id,
            PaymentModel.status == "completed",
            PaymentModel.provider_ref_id == provided_ref,
        ).first()
        if dup_pay:
            raise HTTPException(status_code=409, detail=f"Duplicate payment reference '{provided_ref}'.")

    if wallet_debit_dec > 0:
        updated_wallet = db.query(CustomerModel).filter(
            CustomerModel.id == cust.id,
            CustomerModel.salon_id == salon.id,
            CustomerModel.wallet_balance >= float(wallet_debit_dec),
        ).update(
            {CustomerModel.wallet_balance: CustomerModel.wallet_balance - float(wallet_debit_dec)},
            synchronize_session=False,
        )
        if updated_wallet != 1:
            raise HTTPException(status_code=400, detail="Insufficient customer wallet balance for membership enrollment.")
        db.refresh(cust)

    record_invoice = amount_paid_dec > 0

    # Expire/supersede any existing active memberships for this customer
    prior_active = (
        db.query(CustomerMembershipModel)
        .filter(
            CustomerMembershipModel.salon_id == salon.id,
            CustomerMembershipModel.customer_id == cust.id,
            CustomerMembershipModel.status == "active",
        )
        .all()
    )
    for row in prior_active:
        row.status = "cancelled"

    now = datetime.utcnow()
    expires_at = now + timedelta(days=max(1, duration_days))

    invoice_dict = None
    invoice_id = None
    if record_invoice:
        clean_slug = "".join(c for c in (salon.slug or salon.name or "MAIN") if c.isalnum())[:6].upper() or "MAIN"
        inv_number = f"RVX-MEM-{clean_slug}-{now.strftime('%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
        txn_ref = provided_ref or f"MEM-{uuid.uuid4().hex[:8].upper()}"
        inv_items = [
            {
                "id": plan.id if plan else f"mem_{uuid.uuid4().hex[:8]}",
                "name": f"Membership: {plan_name} ({duration_days}d)",
                "type": "membership",
                "price": amount_paid,
                "quantity": 1,
                "staffId": staff_caller.id if staff_caller else "",
                "staffName": staff_caller.name if staff_caller else user.name,
            }
        ]
        inv = InvoiceModel(
            id=f"inv_{uuid.uuid4().hex[:12]}",
            salon_id=salon.id,
            branch_id=eff_branch_id,
            invoice_number=inv_number,
            customer_id=cust.id,
            customer_name=cust.name,
            customer_phone=cust.phone,
            staff_id=staff_caller.id if staff_caller else "",
            staff_name=staff_caller.name if staff_caller else user.name,
            items_json=json.dumps(inv_items),
            subtotal=amount_paid,
            discount_percent=0.0,
            discount_amount=0.0,
            tax_percent=0.0,
            cgst=0.0,
            sgst=0.0,
            tax_amount=0.0,
            grand_total=amount_paid,
            payment_method=payment_method,
            payment_breakdown_json=json.dumps(split_bd if payment_method == "SPLIT" else {}),
            status="paid",
            amount_received=amount_paid,
            change_given=0.0,
            payment_reference=txn_ref,
            verified_by_user_id=user.id,
            verified_by_name=user.name,
            paid_at=now,
            notes=str(payload.get("notes") or f"Membership enrollment: {plan_name}").strip(),
            date=now.strftime("Today, %I:%M %p"),
        )
        db.add(inv)
        db.flush()
        if wallet_debit_dec > 0:
            bal_after = float(cust.wallet_balance or 0.0)
            bal_before = round(bal_after + float(wallet_debit_dec), 2)
            db.add(WalletTransactionModel(
                salon_id=salon.id,
                customer_id=cust.id,
                invoice_id=inv.id,
                txn_type="debit",
                amount=float(wallet_debit_dec),
                balance_before=bal_before,
                balance_after=bal_after,
                idempotency_key=f"mem_enroll:{inv.id}",
                performed_by_user_id=user.id,
                performed_by_name=user.name,
                notes=f"Membership enrollment: {plan_name}",
            ))
        db.add(
            PaymentModel(
                id=f"pay_{uuid.uuid4().hex[:12]}",
                salon_id=salon.id,
                invoice_id=inv.id,
                amount=amount_paid,
                currency="INR",
                method=payment_method,
                status="completed",
                provider_ref_id=txn_ref,
                verification_method="membership_enrollment",
                verified_by_user_id=user.id,
                verified_by_name=user.name,
                amount_received=amount_paid,
                change_given=0.0,
                created_at=now,
                confirmed_at=now,
            )
        )
        _apply_invoice_settlement_to_shift(db, salon.id, inv, payment_method, split_bd)
        cust.total_spend = float(quantize_money(to_decimal(cust.total_spend, "0.00") + amount_paid_dec))
        cust.total_spent = cust.total_spend
        invoice_id = inv.id
        invoice_dict = inv.to_dict()

    note_val = str(payload.get("notes") or "").strip()
    if idem_key:
        note_val = f"{note_val} [idem:{idem_key}]".strip()

    membership = CustomerMembershipModel(
        id=f"cmem_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        branch_id=eff_branch_id,
        customer_id=cust.id,
        plan_id=plan.id if plan else None,
        plan_name=plan_name,
        tier_code=tier_code,
        discount_percent=discount_pct,
        points_multiplier=points_mult,
        status="active",
        starts_at=now,
        expires_at=expires_at,
        amount_paid=amount_paid,
        payment_method=payment_method,
        invoice_id=invoice_id,
        notes=note_val,
        created_by_user_id=user.id,
        created_by_name=user.name,
        created_at=now,
    )
    db.add(membership)

    # Sync CustomerModel tier + card number
    cust.vip_tier = tier_code
    cust.membership_plan_id = plan.id if plan else ""
    cust.membership_expires_at = expires_at
    ensure_customer_loyalty_card_number(db, cust)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Concurrent enrollment or duplicate reference detected. Please retry.")
    db.refresh(membership)
    db.refresh(cust)
    res: Dict[str, Any] = {
        "success": True,
        "membership": membership.to_dict(),
        "customer": cust.to_dict(),
    }
    if invoice_dict:
        res["invoice"] = invoice_dict
    return res


@membership_router.post("/{membership_id}/cancel")
def cancel_customer_membership(
    membership_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    user, salon = context
    membership = (
        db.query(CustomerMembershipModel)
        .filter(
            CustomerMembershipModel.id == membership_id,
            CustomerMembershipModel.salon_id == salon.id,
        )
        .first()
    )
    if not membership:
        raise HTTPException(status_code=404, detail="Customer membership not found.")
    assert_record_branch_access(user, salon.id, membership.branch_id, db)

    membership.status = "cancelled"
    db.flush()
    cust = (
        db.query(CustomerModel)
        .filter(CustomerModel.id == membership.customer_id, CustomerModel.salon_id == salon.id)
        .first()
    )
    if cust:
        other_active = get_active_customer_membership(db, salon.id, cust.id)
        if not other_active:
            cust.vip_tier = "Standard"
            cust.membership_plan_id = ""
            cust.membership_expires_at = None
        else:
            cust.vip_tier = other_active.tier_code
            cust.membership_plan_id = other_active.plan_id or ""
            cust.membership_expires_at = other_active.expires_at

    db.commit()
    db.refresh(membership)
    return {
        "success": True,
        "membership": membership.to_dict(),
        "customer": cust.to_dict() if cust else None,
    }
