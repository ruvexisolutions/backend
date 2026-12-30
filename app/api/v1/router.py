import os
import json
import uuid
import secrets
import hashlib
import re
import io
import math
import base64
import urllib.parse
import httpx
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Body, Request, status, Query, UploadFile, File, Form
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.core.config import is_subscription_gating_enabled
from app.core.database import get_db
from app.services.email_service import (
    send_staff_invitation_email,
    send_password_reset_email,
    send_otp_email,
    send_welcome_email,
)
from app.core.models import (
    SalonModel,
    UserModel,
    BranchModel,
    InvitationModel,
    OTPModel,
    CustomerModel,
    ServiceModel,
    StaffModel,
    InventoryModel,
    AppointmentModel,
    InvoiceModel,
    FollowUpModel,
    FeedbackModel,
    WhatsAppMessageModel,
    CashRegisterShiftModel,
    ExpenseModel,
    InventoryLedgerModel,
    PaymentModel,
    WalletTransactionModel,
    RefundModel,
    MembershipPlanModel,
    CustomerMembershipModel,
    LoyaltyConfigModel,
    LoyaltyTransactionModel,
    StaffAttendanceLogModel,
    StaffPayoutModel,
    StaffLocationLogModel,
)
from app.services.geofence_service import (
    DEFAULT_GEOFENCE_RADIUS_METERS,
    apply_location_ping,
    assert_staff_can_bill_with_geofence,
    evaluate_staff_presence,
    parse_accuracy,
    parse_lat_lng,
    parse_radius_meters,
    perform_staff_check_in,
    perform_staff_check_out,
    resolve_branch_for_staff,
    resolve_geofence_config,
)
from app.services.crm_loyalty_service import (
    ensure_customer_loyalty_card_number,
    get_active_customer_membership,
    get_effective_loyalty_config,
    get_loyalty_config_row,
    calculate_salon_loyalty_earn_points,
    record_loyalty_transaction,
)
from app.core.security import (
    _IS_PRODUCTION,
    hash_password,
    verify_password,
    create_access_token,
    decode_access_token,
    decode_supabase_token,
    is_legacy_no_iss_allowed,
    hash_invitation_token,
    check_rate_limit,
    encrypt_secret,
    decrypt_secret,
)
from app.core.customer_filters import (
    collect_team_identities,
    filter_out_staff_customers,
    is_team_member_contact,
    matches_team_identity,
    normalize_contact_phone,
)
from app.core.entitlements import (
    ADDONS,
    PLAN_ORDER,
    PLANS,
    enforce_feature_or_403,
    enforce_plan_limit_or_403,
    get_public_plans_catalog,
    has_full_access_override,
    is_feature_enabled,
    normalize_plan_id,
    resolve_salon_entitlements,
)
from app.services.razorpay_service import razorpay_service
from app.services.whatsapp_service import whatsapp_service

router = APIRouter(prefix="/api/v1")

# Standard UPI VPA format: e.g. salon@okhdfcbank, 9845011223@paytm
UPI_VPA_REGEX = re.compile(r"^[a-zA-Z0-9.\-_]{2,256}@[a-zA-Z]{2,64}$")

def _to_naive_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Converts aware datetimes to naive UTC for safe PostgreSQL/SQLite comparisons."""
    if dt is None:
        return None
    if getattr(dt, "tzinfo", None) is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _resolve_upi(branch, salon) -> tuple:
    """Returns (effective_vpa, effective_payee_name) using branch UPI first, falling back to salon, respecting upi_enabled."""
    if branch and (branch.upi_id or "").strip():
        if branch.upi_enabled is False:
            return "", ""
        payee = (branch.upi_payee_name or "").strip() or salon.name or ""
        return (branch.upi_id or "").strip(), payee
    if salon.upi_enabled is False:
        return "", ""
    vpa = (salon.upi_id or "").strip()
    if not vpa:
        return "", ""
    payee = (salon.upi_payee_name or salon.name or "")
    return vpa, payee


def generate_upi_payment_uri(vpa: str, payee_name: str, amount: float, invoice_ref: str) -> str:
    """
    Constructs standard NPCI UPI payment intent URI.
    Format: upi://pay?pa={vpa}&pn={payee_name}&am={amount:.2f}&cu=INR&tn={invoice_ref}
    """
    encoded_name = urllib.parse.quote(payee_name)
    encoded_ref = urllib.parse.quote(invoice_ref)
    amt_str = f"{amount:.2f}"
    return f"upi://pay?pa={vpa}&pn={encoded_name}&am={amt_str}&cu=INR&tn={encoded_ref}"

def generate_qr_base64(data: str) -> str:
    """
    Generates high-resolution base64 PNG data URL for UPI QR scanning.
    """
    try:
        import qrcode
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=8,
            border=2,
        )
        qr.add_data(data)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#000000", back_color="#FFFFFF")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{b64}"
    except Exception:
        return f"https://api.qrserver.com/v1/create-qr-code/?size=300x300&margin=10&data={urllib.parse.quote_plus(data)}"


def parse_time_to_minutes(time_str: Optional[str]) -> int:
    """Parses 12h ('02:30 PM') or 24h ('14:30') strings into minutes since midnight."""
    raw = str(time_str or "11:00").strip().upper()
    m = re.match(r"^(\d{1,2}):(\d{2})(?:\s*(AM|PM))?$", raw)
    if not m:
        return 11 * 60
    hour = int(m.group(1))
    minute = int(m.group(2))
    meridiem = m.group(3)
    if meridiem == "PM" and hour < 12:
        hour += 12
    elif meridiem == "AM" and hour == 12:
        hour = 0
    return max(0, min(23 * 60 + 59, hour * 60 + minute))


def minutes_to_24h(total_mins: int) -> str:
    """Formats minutes since midnight into zero-padded HH:MM (24-hour)."""
    mins = total_mins % (24 * 60)
    return f"{mins // 60:02d}:{mins % 60:02d}"


def to_decimal(val: Any, default: str = "0.00") -> Decimal:
    """Safely converts a numeric input to Decimal without binary float drift."""
    if val is None or val == "":
        return Decimal(default)
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(status_code=400, detail=f"Invalid numeric amount: {val}")


def quantize_money(val: Decimal) -> Decimal:
    """Rounds monetary Decimal to 2 decimal places using ROUND_HALF_UP."""
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def apply_for_update(query, db: Session):
    """Applies row-level locking on dialects that support SELECT ... FOR UPDATE (e.g. PostgreSQL)."""
    try:
        bind = db.get_bind()
        if bind is not None and bind.dialect.name != "sqlite":
            return query.with_for_update()
    except Exception:
        pass
    return query


def normalize_appt_status(status_val: Optional[str]) -> str:
    return str(status_val or "confirmed").strip().lower().replace("-", "_").replace(" ", "_")


def update_staff_performance_for_invoice(
    db: Session,
    salon_id: str,
    invoice: InvoiceModel,
    items: List[Dict[str, Any]],
) -> None:
    """Credits staff revenue, commission, and completed services count when an invoice is paid."""
    credits: Dict[str, tuple[float, int]] = {}
    for itm in items or []:
        qty = max(1, int(itm.get("quantity") or 1))
        line_val = float(itm.get("price") or 0.0) * qty
        is_service = itm.get("type") != "product"
        raw_staff_list = itm.get("staffList")
        if isinstance(raw_staff_list, list) and len(raw_staff_list) > 0:
            share_val = line_val / len(raw_staff_list)
            for st_entry in raw_staff_list:
                if not isinstance(st_entry, dict):
                    continue
                sid = str(st_entry.get("staffId") or "").strip()
                sname = str(st_entry.get("staffName") or "").strip().lower()
                key = sid or sname
                if key:
                    prev_rev, prev_cnt = credits.get(key, (0.0, 0))
                    credits[key] = (prev_rev + share_val, prev_cnt + (qty if is_service else 0))
            continue

        sid = str(itm.get("staffId") or "").strip()
        sname = str(itm.get("staffName") or "").strip().lower()
        key = sid or sname
        if key:
            prev_rev, prev_cnt = credits.get(key, (0.0, 0))
            credits[key] = (prev_rev + line_val, prev_cnt + (qty if is_service else 0))

    if not credits and (invoice.staff_id or invoice.staff_name):
        key = (invoice.staff_id or "").strip() or (invoice.staff_name or "").strip().lower()
        if key:
            credits[key] = (float(invoice.grand_total or 0.0), 1)

    if not credits:
        return

    all_staff = db.query(StaffModel).filter(StaffModel.salon_id == salon_id).all()
    for st in all_staff:
        st_name_key = (st.name or "").strip().lower()
        rev_by_id, svc_by_id = credits.get(st.id, (0.0, 0))
        rev_by_name, svc_by_name = credits.get(st_name_key, (0.0, 0)) if st_name_key else (0.0, 0)
        rev_add = rev_by_id + rev_by_name
        svc_add = svc_by_id + svc_by_name
        if rev_add > 0.0 or svc_add > 0:
            st.today_revenue = float(quantize_money(to_decimal(st.today_revenue, "0.00") + to_decimal(rev_add, "0.00")))
            st.today_services_count = int(st.today_services_count or 0) + max(0, svc_add)
            st.total_services_completed = int(st.total_services_completed or 0) + max(0, svc_add)


LOYALTY_EARN_RATE = Decimal("0.05")


def _calculate_loyalty_earn_points(grand_total_dec: Decimal) -> int:
    """Calculates loyalty points awarded for an invoice using the current earn rate."""
    if grand_total_dec <= Decimal("0.00"):
        return 0
    return int(grand_total_dec * LOYALTY_EARN_RATE)


def _get_invoice_tender_breakdown(invoice: InvoiceModel) -> Dict[str, Decimal]:
    """
    Returns the original paid tender allocation (cash, upi, razorpay, card, wallet)
    summing to grand_total. Keeps Razorpay gateway payments distinct from ordinary salon UPI.
    """
    gt_dec = quantize_money(to_decimal(invoice.grand_total, "0.00"))
    pm = str(invoice.payment_method or "").upper()
    tenders = {
        "cash": Decimal("0.00"),
        "upi": Decimal("0.00"),
        "razorpay": Decimal("0.00"),
        "card": Decimal("0.00"),
        "wallet": Decimal("0.00"),
    }
    if pm == "SPLIT":
        try:
            bd = json.loads(invoice.payment_breakdown_json) if invoice.payment_breakdown_json else {}
        except Exception:
            bd = {}
        u_p = quantize_money(to_decimal(bd.get("upi"), "0.00"))
        rzp_p = quantize_money(to_decimal(bd.get("razorpay"), "0.00"))
        card_p = quantize_money(to_decimal(bd.get("card"), "0.00"))
        w_p = quantize_money(to_decimal(bd.get("wallet"), "0.00"))
        # Net cash settled against invoice (excluding change_given)
        c_p = max(Decimal("0.00"), quantize_money(gt_dec - u_p - rzp_p - card_p - w_p))
        tenders["cash"] = c_p
        tenders["upi"] = u_p
        tenders["razorpay"] = rzp_p
        tenders["card"] = card_p
        tenders["wallet"] = w_p
    elif "WALLET" in pm:
        tenders["wallet"] = gt_dec
    elif "RAZORPAY" in pm:
        tenders["razorpay"] = gt_dec
    elif "UPI" in pm:
        tenders["upi"] = gt_dec
    elif "CASH" in pm:
        tenders["cash"] = gt_dec
    else:
        tenders["card"] = gt_dec
    return tenders


def reverse_staff_performance_for_invoice(
    db: Session,
    salon_id: str,
    invoice: InvoiceModel,
    items: List[Dict[str, Any]],
    prev_refunded_ratio: Decimal = Decimal("0.00"),
    new_refunded_ratio: Decimal = Decimal("1.00"),
) -> None:
    """Reverses staff revenue and (on full refund) completed services count without stylist commission calculations."""
    prev_r = max(Decimal("0.00"), min(Decimal("1.00"), prev_refunded_ratio))
    new_r = max(prev_r, min(Decimal("1.00"), new_refunded_ratio))
    is_completing_full = prev_r < Decimal("0.9999") and new_r >= Decimal("0.9999")
    debits: Dict[str, tuple[float, int]] = {}
    for itm in items or []:
        qty = max(1, int(itm.get("quantity") or 1))
        full_line = to_decimal(itm.get("price"), "0.00") * Decimal(qty)
        line_val = float(quantize_money(full_line * new_r) - quantize_money(full_line * prev_r))
        is_service = itm.get("type") != "product"
        raw_staff_list = itm.get("staffList")
        if isinstance(raw_staff_list, list) and len(raw_staff_list) > 0:
            valid_entries = [e for e in raw_staff_list if isinstance(e, dict)]
            share_val = line_val / len(raw_staff_list) if valid_entries else line_val
            for st_entry in valid_entries:
                sid = str(st_entry.get("staffId") or "").strip()
                sname = str(st_entry.get("staffName") or "").strip().lower()
                key = sid or sname
                if key:
                    prev_rev, prev_cnt = debits.get(key, (0.0, 0))
                    debits[key] = (prev_rev + share_val, prev_cnt + (qty if (is_service and is_completing_full) else 0))
            continue

        sid = str(itm.get("staffId") or "").strip()
        sname = str(itm.get("staffName") or "").strip().lower()
        key = sid or sname
        if key:
            prev_rev, prev_cnt = debits.get(key, (0.0, 0))
            debits[key] = (prev_rev + line_val, prev_cnt + (qty if (is_service and is_completing_full) else 0))

    if not debits and (invoice.staff_id or invoice.staff_name):
        key = (invoice.staff_id or "").strip() or (invoice.staff_name or "").strip().lower()
        if key:
            gt_dec = to_decimal(invoice.grand_total, "0.00")
            rev_val = float(quantize_money(gt_dec * new_r) - quantize_money(gt_dec * prev_r))
            debits[key] = (rev_val, 1 if is_completing_full else 0)

    if not debits:
        return

    all_staff = db.query(StaffModel).filter(StaffModel.salon_id == salon_id).all()
    for st in all_staff:
        st_name_key = (st.name or "").strip().lower()
        rev_by_id, svc_by_id = debits.get(st.id, (0.0, 0))
        rev_by_name, svc_by_name = debits.get(st_name_key, (0.0, 0)) if st_name_key else (0.0, 0)
        rev_sub = rev_by_id + rev_by_name
        svc_sub = svc_by_id + svc_by_name
        if rev_sub > 0.0 or svc_sub > 0:
            st.today_revenue = max(0.0, float(quantize_money(to_decimal(st.today_revenue, "0.00") - to_decimal(rev_sub, "0.00"))))
            st.today_services_count = max(0, int(st.today_services_count or 0) - max(0, svc_sub))
            st.total_services_completed = max(0, int(st.total_services_completed or 0) - max(0, svc_sub))


def _apply_invoice_settlement_to_shift(
    db: Session,
    salon_id: str,
    invoice: InvoiceModel,
    payment_method: str,
    split_breakdown: Optional[Dict[str, Any]] = None,
) -> None:
    """Applies a settled invoice's net tender amounts to the open branch cash register shift."""
    shift_q = db.query(CashRegisterShiftModel).filter(
        CashRegisterShiftModel.salon_id == salon_id,
        CashRegisterShiftModel.status == "open",
    )
    if invoice.branch_id:
        shift_q = shift_q.filter(CashRegisterShiftModel.branch_id == invoice.branch_id)
    active_shift = shift_q.order_by(CashRegisterShiftModel.opened_at.desc()).first()
    if not active_shift:
        return

    grand_total_dec = quantize_money(to_decimal(invoice.grand_total, "0.00"))
    active_shift.total_sales = float(quantize_money(to_decimal(active_shift.total_sales, "0.00") + grand_total_dec))
    pm_upper = (payment_method or "").strip().upper()
    if pm_upper == "CASH":
        active_shift.cash_sales = float(quantize_money(to_decimal(active_shift.cash_sales, "0.00") + grand_total_dec))
        active_shift.expected_cash = float(quantize_money(to_decimal(active_shift.expected_cash, "0.00") + grand_total_dec))
    elif "RAZORPAY" in pm_upper or "UPI" in pm_upper:
        active_shift.upi_sales = float(quantize_money(to_decimal(active_shift.upi_sales, "0.00") + grand_total_dec))
    elif pm_upper == "WALLET":
        # Wallet settlements contribute to total_sales without inflating cash/upi/card register buckets.
        pass
    elif pm_upper == "SPLIT":
        bd = split_breakdown or {}
        upi_dec = quantize_money(to_decimal(bd.get("upi"), "0.00"))
        rzp_dec = quantize_money(to_decimal(bd.get("razorpay"), "0.00"))
        card_dec = quantize_money(to_decimal(bd.get("card"), "0.00"))
        wallet_dec = quantize_money(to_decimal(bd.get("wallet"), "0.00"))
        cash_raw_dec = quantize_money(to_decimal(bd.get("cash"), "0.00"))
        # Net cash kept in register excludes change returned on over-tendered cash splits.
        net_cash_dec = max(
            Decimal("0.00"),
            min(cash_raw_dec, quantize_money(grand_total_dec - upi_dec - rzp_dec - card_dec - wallet_dec)),
        )
        active_shift.cash_sales = float(quantize_money(to_decimal(active_shift.cash_sales, "0.00") + net_cash_dec))
        active_shift.expected_cash = float(quantize_money(to_decimal(active_shift.expected_cash, "0.00") + net_cash_dec))
        active_shift.upi_sales = float(quantize_money(to_decimal(active_shift.upi_sales, "0.00") + upi_dec + rzp_dec))
        active_shift.card_sales = float(quantize_money(to_decimal(active_shift.card_sales, "0.00") + card_dec))
    else:
        active_shift.card_sales = float(quantize_money(to_decimal(active_shift.card_sales, "0.00") + grand_total_dec))


def _settle_pending_invoice_side_effects(
    db: Session,
    salon_id: str,
    invoice: InvoiceModel,
    user: Optional[UserModel],
    payment_method: str,
    split_breakdown: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Applies CRM visits/loyalty, aggregated inventory/consumable deductions, staff revenue,
    and cash register shift totals when a pending invoice becomes paid.
    """
    grand_total_dec = quantize_money(to_decimal(invoice.grand_total, "0.00"))
    try:
        items = json.loads(invoice.items_json) if invoice.items_json else []
    except Exception:
        items = []

    if invoice.customer_id and invoice.customer_id != "cst_walkin":
        cust = apply_for_update(
            db.query(CustomerModel).filter(
                CustomerModel.id == invoice.customer_id,
                CustomerModel.salon_id == salon_id,
            ),
            db,
        ).first()
        if cust:
            redeem_req = int(invoice.points_redeemed or 0)
            if redeem_req > 0:
                if int(cust.loyalty_points or 0) < redeem_req:
                    raise HTTPException(
                        status_code=400,
                        detail="Customer no longer has enough loyalty points to settle this pending invoice.",
                    )
                cust.loyalty_points = int(cust.loyalty_points or 0) - redeem_req
                record_loyalty_transaction(
                    db,
                    salon_id=salon_id,
                    branch_id=invoice.branch_id or "",
                    customer=cust,
                    txn_type="redeem",
                    points_delta=-redeem_req,
                    invoice_id=invoice.id,
                    description=f"Redeemed on invoice {invoice.invoice_number}",
                    performed_by_user_id=user.id if user else None,
                    performed_by_name=user.name if user else "POS System",
                )

            active_mem = get_active_customer_membership(db, salon_id, cust.id)
            points_mult = float(active_mem.points_multiplier or 1.0) if active_mem else 1.0
            loy_cfg_settle = get_loyalty_config_row(db, salon_id)
            loyalty_enabled = True if loy_cfg_settle is None else bool(loy_cfg_settle.is_enabled)
            awarded_pts = calculate_salon_loyalty_earn_points(
                db, salon_id, grand_total_dec, default_rate=LOYALTY_EARN_RATE, points_multiplier=points_mult
            )
            invoice.points_earned = awarded_pts
            cust.total_visits = int(cust.total_visits or 0) + 1
            cust.visits_count = cust.total_visits
            cust.total_spend = float(quantize_money(to_decimal(cust.total_spend, "0.00") + grand_total_dec))
            cust.total_spent = cust.total_spend
            cust.loyalty_points = int(cust.loyalty_points or 0) + awarded_pts
            cust.loyalty_lifetime_points = int(cust.loyalty_lifetime_points or 0) + awarded_pts
            stamp_inc = 1 if (loyalty_enabled and grand_total_dec > Decimal("0.00")) else 0
            cust.loyalty_stamps = int(cust.loyalty_stamps or 0) + stamp_inc
            cust.last_visit_date = datetime.utcnow().strftime("%Y-%m-%d")
            ensure_customer_loyalty_card_number(db, cust)
            if awarded_pts > 0 or stamp_inc > 0:
                record_loyalty_transaction(
                    db,
                    salon_id=salon_id,
                    branch_id=invoice.branch_id or "",
                    customer=cust,
                    txn_type="earn",
                    points_delta=awarded_pts,
                    stamps_delta=stamp_inc,
                    invoice_id=invoice.id,
                    description=f"Earned on settled invoice {invoice.invoice_number}",
                    performed_by_user_id=user.id if user else None,
                    performed_by_name=user.name if user else "POS System",
                )

    agg_needed: Dict[str, int] = {}
    inv_cache: Dict[str, InventoryModel] = {}
    product_lines: List[tuple[InventoryModel, int]] = []
    consumable_lines: List[tuple[ServiceModel, InventoryModel, int]] = []

    for itm in items:
        if not isinstance(itm, dict):
            continue
        qty = max(1, int(itm.get("quantity") or 1))
        itm_type = str(itm.get("type") or "service").strip().lower()
        itm_id = str(itm.get("id") or itm.get("productId") or "").strip()
        if itm_type == "product" and itm_id:
            inv_item = inv_cache.get(itm_id) or apply_for_update(
                db.query(InventoryModel).filter(
                    InventoryModel.id == itm_id,
                    InventoryModel.salon_id == salon_id,
                ),
                db,
            ).first()
            if inv_item:
                inv_cache[inv_item.id] = inv_item
                agg_needed[inv_item.id] = agg_needed.get(inv_item.id, 0) + qty
                product_lines.append((inv_item, qty))
        elif itm_id:
            srv = db.query(ServiceModel).filter(
                ServiceModel.id == itm_id,
                ServiceModel.salon_id == salon_id,
            ).first()
            if srv and srv.material_item_id:
                stock_item = inv_cache.get(srv.material_item_id) or apply_for_update(
                    db.query(InventoryModel).filter(
                        InventoryModel.id == srv.material_item_id,
                        InventoryModel.salon_id == salon_id,
                    ),
                    db,
                ).first()
                if stock_item:
                    c_qty = max(1, int(srv.material_quantity or 1)) * qty
                    inv_cache[stock_item.id] = stock_item
                    agg_needed[stock_item.id] = agg_needed.get(stock_item.id, 0) + c_qty
                    consumable_lines.append((srv, stock_item, c_qty))

    for inv_id, total_needed in agg_needed.items():
        inv_obj = inv_cache[inv_id]
        if int(inv_obj.current_stock or 0) < total_needed:
            raise HTTPException(
                status_code=400,
                detail=f"Insufficient stock for '{inv_obj.name}'. Available: {int(inv_obj.current_stock or 0)}, required: {total_needed}.",
            )

    for inv_item, qty in product_lines:
        prev_stock = int(inv_item.current_stock or 0)
        updated_inv = db.query(InventoryModel).filter(
            InventoryModel.id == inv_item.id,
            InventoryModel.salon_id == salon_id,
            InventoryModel.current_stock >= qty,
        ).update(
            {InventoryModel.current_stock: InventoryModel.current_stock - qty},
            synchronize_session=False,
        )
        if updated_inv == 0:
            raise HTTPException(status_code=400, detail=f"Insufficient stock for '{inv_item.name}'.")
        db.refresh(inv_item)
        if not inv_item.baseline_stock or int(inv_item.baseline_stock or 0) <= 0:
            inv_item.baseline_stock = prev_stock
            db.flush()
        db.add(InventoryLedgerModel(
            salon_id=salon_id,
            item_id=inv_item.id,
            item_name=inv_item.name,
            change_qty=-qty,
            previous_stock=prev_stock,
            new_stock=inv_item.current_stock,
            reason=f"sale_invoice_{invoice.invoice_number}",
            performed_by=user.name if user else "POS Checkout",
        ))

    for srv, stock_item, qty_to_deduct in consumable_lines:
        prev_stock = int(stock_item.current_stock or 0)
        updated_inv = db.query(InventoryModel).filter(
            InventoryModel.id == stock_item.id,
            InventoryModel.salon_id == salon_id,
            InventoryModel.current_stock >= qty_to_deduct,
        ).update(
            {InventoryModel.current_stock: InventoryModel.current_stock - qty_to_deduct},
            synchronize_session=False,
        )
        if updated_inv == 0:
            raise HTTPException(status_code=400, detail=f"Insufficient consumable stock for '{srv.name}'.")
        db.refresh(stock_item)
        if not stock_item.baseline_stock or int(stock_item.baseline_stock or 0) <= 0:
            stock_item.baseline_stock = prev_stock
            db.flush()
        db.add(InventoryLedgerModel(
            salon_id=salon_id,
            item_id=stock_item.id,
            item_name=stock_item.name,
            change_qty=-qty_to_deduct,
            previous_stock=prev_stock,
            new_stock=stock_item.current_stock,
            reason=f"service_consumption_{invoice.invoice_number}",
            performed_by=f"Service: {srv.name} ({user.name if user else 'Staff'})",
        ))

    update_staff_performance_for_invoice(db, salon_id, invoice, items)
    _apply_invoice_settlement_to_shift(db, salon_id, invoice, payment_method, split_breakdown)


# ============================================================================
# Multi-Tenant Auth & Role Security Dependencies
# ============================================================================
def get_auth_context(
    request: Request,
    db: Session = Depends(get_db)
) -> tuple[Optional[UserModel], Optional[SalonModel]]:
    """
    Extracts authenticated user and tenant salon strictly from a verified Bearer JWT.
    Loads the user and their role/salon directly from the database. Never auto-provisions
    users or trusts unverified claims.
    """
    auth_header = request.headers.get("Authorization")
    token = None
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()

    if not token:
        return None, None

    is_supabase = False
    payload = decode_access_token(token)
    if not payload:
        payload = decode_supabase_token(token)
        is_supabase = payload is not None
    if not payload:
        return None, None

    sub = str(payload.get("sub") or "").strip()
    if not sub:
        return None, None

    user = db.query(UserModel).filter(UserModel.id == sub).first()
    if not user or getattr(user, "is_active", True) is False or not user.salon_id:
        return None, None

    if is_supabase:
        revoked_at = getattr(user, "sessions_revoked_at", None)
        if revoked_at is not None:
            iat = payload.get("iat")
            try:
                revoked_ts = int(revoked_at.replace(tzinfo=timezone.utc).timestamp()) if revoked_at.tzinfo is None else int(revoked_at.timestamp())
                if iat is None or int(iat) <= revoked_ts:
                    return None, None
            except (TypeError, ValueError):
                return None, None
    else:
        current_tv = int(getattr(user, "token_version", 1) or 1)
        token_tv = payload.get("tv")
        if token_tv is not None:
            try:
                if int(token_tv) != current_tv:
                    return None, None
            except (TypeError, ValueError):
                return None, None
        elif current_tv > 1 or not is_legacy_no_iss_allowed():
            # Reject pre-hardening tokens without `tv` once sessions have been revoked or after legacy sunset.
            return None, None

    salon = db.query(SalonModel).filter(SalonModel.id == user.salon_id).first()
    if not salon:
        return None, None

    return user, salon

def _utc_now() -> datetime:
    """Central UTC clock helper (overrideable in deterministic tests)."""
    return datetime.utcnow()


def is_salon_operationally_entitled(
    salon: SalonModel,
    now: Optional[datetime] = None,
    user: Optional[UserModel] = None,
) -> bool:
    """Returns True when the salon has an active paid subscription, active trial, full-access override, or gating is bypassed."""
    if has_full_access_override(salon=salon, user=user):
        return True
    status_val = (salon.subscription_status or "").strip().lower()
    if status_val == "suspended":
        return False
    if not is_subscription_gating_enabled():
        return True
    if status_val == "active":
        return True
    if status_val == "trial":
        return salon.is_trial_active(now=now or _utc_now())
    return False


def compute_salon_feature_flags(
    salon: SalonModel,
    now: Optional[datetime] = None,
    user: Optional[UserModel] = None,
) -> Dict[str, bool]:
    """Computes effective server-side feature availability from the combined packages matrix."""
    current = now or _utc_now()
    ent = resolve_salon_entitlements(salon, user=user, now=current)
    features = ent["features"]
    entitled = is_salon_operationally_entitled(salon, now=current, user=user)
    is_paid = (
        ent.get("fullAccessOverride")
        or (not is_subscription_gating_enabled() and (salon.subscription_status or "").strip().lower() != "suspended")
        or (salon.subscription_status or "").strip().lower() == "active"
    )
    return {
        **features,
        # Legacy aliases kept for backward compatibility with existing clients
        "receptionist_pos": bool(entitled and features.get("pos_billing", True)),
        "customer_crm": bool(features.get("customers_crm", entitled)),
        "branch_management": bool(is_paid and (ent["limits"].get("maxBranches") is None or ent["limits"].get("maxBranches", 0) > 1)),
        "gst_tax_configuration": bool(is_paid),
        "whatsapp_custom_integration": bool(is_paid and features.get("whatsapp_automation", False)),
        "advanced_financial_reports": bool(features.get("full_reports_expenses", False)),
    }


def get_current_user_and_salon(
    request: Request,
    db: Session = Depends(get_db)
) -> tuple[UserModel, SalonModel]:
    """Strict dependency requiring authenticated user and active salon (without implicit billing mutations)."""
    user, salon = get_auth_context(request, db)
    if not user or not salon:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token required. Please sign in to your Ruvexi workspace."
        )
    return user, salon


def require_trial_or_active_subscription(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon)
) -> tuple[UserModel, SalonModel]:
    """Enforces that the salon has an active paid plan or an unexpired 7-day trial."""
    user, salon = context
    if is_master_admin_user(user) or has_full_access_override(salon=salon, user=user):
        return user, salon
    status_val = (salon.subscription_status or "").strip().lower()
    if status_val == "suspended":
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Workspace subscription is suspended. Please contact support or upgrade your plan."
        )
    if not is_salon_operationally_entitled(salon, now=_utc_now(), user=user):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Your 7-day free trial has expired. Please upgrade to a paid Ruvexi plan to continue."
        )
    return user, salon


def require_salon_manager(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon)
) -> tuple[UserModel, SalonModel]:
    """Enforces that the authenticated user possesses the SALON_MANAGER role."""
    user, salon = context
    role = (user.role or "").upper()
    if role not in ("SALON_MANAGER", "OWNER", "MANAGER", "ADMIN", "MASTER_ADMIN"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: This action requires Salon Manager authorization."
        )
    return user, salon


def require_operational_manager(
    context: tuple[UserModel, SalonModel] = Depends(require_salon_manager)
) -> tuple[UserModel, SalonModel]:
    """Enforces both SALON_MANAGER role and active trial or paid subscription."""
    return require_trial_or_active_subscription(context)


def require_active_subscription(
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription)
) -> tuple[UserModel, SalonModel]:
    """Enforces an active paid subscription (Starter, Growth, or Enterprise) unless bypassed."""
    user, salon = context
    if is_master_admin_user(user) or has_full_access_override(salon=salon, user=user):
        return user, salon
    if not is_subscription_gating_enabled() and (salon.subscription_status or "").strip().lower() != "suspended":
        return user, salon
    if (salon.subscription_status or "").strip().lower() != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This feature is locked during the 7-day free trial and requires an active paid subscription. Upgrade to Starter or Growth."
        )
    return user, salon


def require_paid_manager(
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager)
) -> tuple[UserModel, SalonModel]:
    """Enforces SALON_MANAGER role, unexpired trial/paid status (402), and active paid plan (403 on trial)."""
    return require_active_subscription(context)


def require_feature_access(feature_key: str):
    """Dependency factory enforcing entitlement for a specific combined-package feature."""
    def _dependency(
        context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription)
    ) -> tuple[UserModel, SalonModel]:
        user, salon = context
        if is_master_admin_user(user) or has_full_access_override(salon=salon, user=user):
            return user, salon
        enforce_feature_or_403(salon, feature_key, user=user, now=_utc_now())
        return user, salon
    return _dependency


def is_master_admin_user(user: Optional[UserModel]) -> bool:
    if not user:
        return False
    if (user.role or "").strip().upper() == "MASTER_ADMIN":
        return True
    email_clean = (user.email or "").strip().lower()
    raw_env = os.getenv("MASTER_ADMIN_EMAILS") or os.getenv("MASTER_ADMIN_EMAIL") or ""
    allowed = {e.strip().lower() for e in raw_env.split(",") if e.strip()}
    return email_clean in allowed


def normalize_billing_mode(raw: Optional[str]) -> str:
    val = str(raw or "").strip().lower()
    if val in ("staff_self_billing", "staff", "self_billing", "self"):
        return "staff_self_billing"
    return "receptionist"


def normalize_branch_billing_mode(raw: Optional[str]) -> Optional[str]:
    val = str(raw or "").strip().lower()
    if not val or val in ("inherit", "default", "salon", "none", "null"):
        return None
    return normalize_billing_mode(val)


def resolve_effective_billing_mode(salon: SalonModel, branch_id: Optional[str], db: Session) -> str:
    bid = (branch_id or "").strip()
    if bid:
        br = db.query(BranchModel).filter(
            BranchModel.salon_id == salon.id,
            BranchModel.id == bid,
        ).first()
        if br and (getattr(br, "billing_mode", None) or "").strip():
            return normalize_billing_mode(br.billing_mode)
    return normalize_billing_mode(getattr(salon, "billing_mode", None))


def _normalize_user_role(user: UserModel) -> str:
    if is_master_admin_user(user):
        return "MASTER_ADMIN"
    raw = (user.role or "").strip().upper()
    if raw in ("OWNER", "MANAGER", "ADMIN", "SALON_MANAGER"):
        return "SALON_MANAGER"
    if raw in ("SALON_STAFF", "STAFF", "STYLIST"):
        return "SALON_STAFF"
    return "SALON_RECEPTIONIST"


def is_staff_user(user: Optional[UserModel]) -> bool:
    if not user or is_master_admin_user(user):
        return False
    return (user.role or "").strip().upper() in ("SALON_STAFF", "STAFF", "STYLIST")


def resolve_linked_staff_record(
    db: Session,
    user: UserModel,
    salon_id: str,
    branch_id: Optional[str] = None,
) -> Optional[StaffModel]:
    """Resolves the StaffModel row corresponding to a logged-in user within their branch/salon."""
    staff_q = db.query(StaffModel).filter(StaffModel.salon_id == salon_id).all()
    target_branch = (branch_id or getattr(user, "branch_id", None) or "").strip()
    scoped = (
        [st for st in staff_q if (st.branch_id or "").strip() == target_branch]
        if target_branch
        else []
    )
    search_pool = scoped if scoped else staff_q

    email_clean = (user.email or "").strip().lower()
    if email_clean:
        for st in search_pool:
            if (st.email or "").strip().lower() == email_clean:
                return st

    phone_digits = "".join(c for c in (user.phone or "") if c.isdigit())
    if len(phone_digits) >= 10:
        tail = phone_digits[-10:]
        for st in search_pool:
            st_digits = "".join(c for c in (st.phone or "") if c.isdigit())
            if len(st_digits) >= 10 and st_digits[-10:] == tail:
                return st

    name_clean = (user.name or "").strip().lower()
    if name_clean:
        name_matches = [st for st in search_pool if (st.name or "").strip().lower() == name_clean]
        if len(name_matches) == 1:
            return name_matches[0]
    return None


def serialize_user_effective(
    user: UserModel,
    db: Optional[Session] = None,
    salon: Optional[SalonModel] = None,
) -> Dict[str, Any]:
    d = user.to_dict()
    if is_master_admin_user(user):
        d["role"] = "MASTER_ADMIN"
    if not d.get("branchId") and db and user.salon_id:
        try:
            stf = resolve_linked_staff_record(db, user, user.salon_id)
            if stf and stf.branch_id:
                d["branchId"] = stf.branch_id
        except Exception:
            pass
    if db and user.salon_id:
        try:
            linked_st = resolve_linked_staff_record(db, user, user.salon_id, branch_id=d.get("branchId"))
            if linked_st:
                d["staffId"] = linked_st.id
                d["staffName"] = linked_st.name
            salon_obj = salon or db.query(SalonModel).filter(SalonModel.id == user.salon_id).first()
            if salon_obj:
                d["effectiveBillingMode"] = resolve_effective_billing_mode(
                    salon_obj, d.get("branchId"), db
                )
        except Exception:
            pass
    return d


def require_master_admin(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon)
) -> tuple[UserModel, SalonModel]:
    """Enforces platform-wide MASTER_ADMIN privileges."""
    user, salon = context
    if not is_master_admin_user(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Restricted to platform Master Admin accounts."
        )
    return user, salon

def require_salon_receptionist(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon)
) -> tuple[UserModel, SalonModel]:
    """Allows operational access to SALON_RECEPTIONIST and SALON_MANAGER."""
    user, salon = context
    return user, salon


def is_manager_or_admin(user: UserModel) -> bool:
    role = (user.role or "").upper()
    return is_master_admin_user(user) or role in ("SALON_MANAGER", "OWNER", "MANAGER", "ADMIN")


def _get_primary_branch_id(salon_id: str, db: Session) -> Optional[str]:
    first_branch = (
        db.query(BranchModel)
        .filter(BranchModel.salon_id == salon_id)
        .order_by(BranchModel.created_at.asc())
        .first()
    )
    return first_branch.id if first_branch else None


def resolve_user_branch_id(user: UserModel, salon_id: str, db: Session) -> Optional[str]:
    """
    Returns the caller's assigned branch ID if branch-scoped, or None if salon-wide.
    Never trusts client-supplied branch headers or query params as proof of assignment.
    For non-managers/receptionists without an explicit branch_id in a salon that has branches,
    defaults to the salon's primary branch so they never gain cross-branch access.
    """
    assigned = (getattr(user, "branch_id", None) or "").strip()
    if assigned:
        return assigned
    if not is_manager_or_admin(user):
        linked_st = resolve_linked_staff_record(db, user, salon_id)
        if linked_st and (linked_st.branch_id or "").strip():
            return linked_st.branch_id.strip()
        return _get_primary_branch_id(salon_id, db)
    return None


def resolve_authorized_branch_id(
    user: UserModel,
    salon_id: str,
    requested_branch_id: Optional[str],
    db: Session,
) -> Optional[str]:
    """
    Validates and resolves the effective branch ID for list/create operations.
    - Branch-scoped users (receptionists or branch-scoped managers) are locked to their assigned branch;
      passing a different branch ID raises 403 Forbidden.
    - Salon-wide owners/managers may filter or target any branch verified to belong to their salon;
      referencing a branch outside their salon raises 400 Bad Request.
    """
    req = (requested_branch_id or "").strip()
    if req.lower() in ("", "all", "none", "null"):
        req = ""

    assigned = resolve_user_branch_id(user, salon_id, db)
    if assigned:
        if req and req != assigned:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access restricted: you are only authorized for your assigned branch.",
            )
        return assigned

    if req:
        branch_obj = db.query(BranchModel).filter(
            BranchModel.id == req,
            BranchModel.salon_id == salon_id,
        ).first()
        if not branch_obj:
            if req == "Flagship" and not _get_primary_branch_id(salon_id, db):
                return "Flagship"
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid branch ID for this salon.",
            )
        return branch_obj.id

    return None


def resolve_write_branch_id(
    user: UserModel,
    salon_id: str,
    requested_branch_id: Optional[str],
    db: Session,
    *,
    fallback: str = "",
) -> str:
    """Resolves a target branch ID for record creation, defaulting to primary branch when salon has branches."""
    resolved = resolve_authorized_branch_id(user, salon_id, requested_branch_id, db)
    if resolved:
        return resolved
    return _get_primary_branch_id(salon_id, db) or fallback


def assert_record_branch_access(
    user: UserModel,
    salon_id: str,
    record_branch_id: Optional[str],
    db: Session,
) -> None:
    """
    Enforces branch isolation on single-record reads, updates, and deletes.
    If the caller is branch-scoped and the record belongs to another branch or is unassigned, raises 403.
    """
    assigned = resolve_user_branch_id(user, salon_id, db)
    rec_branch = (record_branch_id or "").strip()
    if assigned and rec_branch != assigned:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: this record belongs to another branch.",
        )


def filter_branch_scoped_records(records: list, branch_id: Optional[str]) -> list:
    """Filters records strictly to the authorized branch when branch_id is set."""
    if not branch_id:
        return records
    return [r for r in records if (getattr(r, "branch_id", None) or "").strip() == branch_id]


def _is_appointment_owned_by_staff(
    apt: AppointmentModel,
    linked_staff: Optional[StaffModel],
) -> bool:
    if not linked_staff:
        return False
    st_id = linked_staff.id
    st_name = (linked_staff.name or "").strip().lower()
    if (apt.staff_id or "").strip() == st_id:
        return True
    if st_name and (apt.staff_name or "").strip().lower() == st_name:
        return True
    try:
        parsed = json.loads(apt.services_json) if apt.services_json else []
        if isinstance(parsed, list):
            for srv in parsed:
                if not isinstance(srv, dict):
                    continue
                if str(srv.get("staffId") or "").strip() == st_id:
                    return True
                if st_name and str(srv.get("staffName") or "").strip().lower() == st_name:
                    return True
    except Exception:
        pass
    return False


def _is_invoice_owned_by_staff(
    inv: InvoiceModel,
    linked_staff: Optional[StaffModel],
    user: UserModel,
) -> bool:
    if not linked_staff:
        return False
    st_id = linked_staff.id
    st_name = (linked_staff.name or "").strip().lower()
    if (inv.staff_id or "").strip() == st_id:
        return True
    if st_name and (inv.staff_name or "").strip().lower() == st_name:
        return True
    if getattr(inv, "verified_by_user_id", None) == user.id:
        return True
    try:
        items = json.loads(inv.items_json) if inv.items_json else []
        if isinstance(items, list):
            for itm in items:
                if not isinstance(itm, dict):
                    continue
                if str(itm.get("staffId") or "").strip() == st_id:
                    return True
                if st_name and str(itm.get("staffName") or "").strip().lower() == st_name:
                    return True
                slist = itm.get("staffList")
                if isinstance(slist, list):
                    for entry in slist:
                        if isinstance(entry, dict):
                            if str(entry.get("staffId") or "").strip() == st_id:
                                return True
                            if st_name and str(entry.get("staffName") or "").strip().lower() == st_name:
                                return True
    except Exception:
        pass
    return False


def _phone_tail10(val: Optional[str]) -> str:
    digits = "".join(c for c in (val or "") if c.isdigit())
    return digits[-10:] if len(digits) >= 10 else ""


_PLACEHOLDER_CUSTOMER_NAMES = {
    "",
    "walk-in guest",
    "walk-in customer",
    "walkin",
    "guest",
    "anonymous",
    "walk-in",
    "valued guest",
    "valued client",
    "new client",
    "salon guest",
    "block",
    "blocked",
    "break",
    "time block",
}


def _is_placeholder_customer_name(val: Any) -> bool:
    norm = " ".join(str(val or "").strip().lower().split())
    return norm in _PLACEHOLDER_CUSTOMER_NAMES


def _find_salon_customer_by_phone(
    db: Session,
    salon_id: str,
    phone: Any,
    *,
    lock_row: bool = False,
) -> Optional[CustomerModel]:
    """Finds the first salon CustomerModel matching canonical tail/local digits regardless of formatting."""
    target_key = normalize_contact_phone(phone)
    if not target_key:
        return None
    candidates = (
        db.query(CustomerModel)
        .filter(CustomerModel.salon_id == salon_id)
        .order_by(CustomerModel.created_at.asc(), CustomerModel.id.asc())
        .all()
    )
    matched = next(
        (c for c in candidates if normalize_contact_phone(c.phone) == target_key),
        None,
    )
    if matched and lock_row:
        matched = apply_for_update(
            db.query(CustomerModel).filter(
                CustomerModel.id == matched.id,
                CustomerModel.salon_id == salon_id,
            ),
            db,
        ).first()
    return matched


def _upsert_salon_customer(
    db: Session,
    *,
    salon_id: str,
    branch_id: str = "",
    name: Any = "",
    phone: Any = "",
    email: Any = "",
    gender: Any = "",
    birthday: Any = "",
    notes: Any = "",
    preferred_staff: Any = "",
    assigned_staff_id: Any = "",
    tags: Optional[List[str]] = None,
    last_visit_date: Optional[str] = None,
    last_service: Optional[str] = None,
    caller: Optional[UserModel] = None,
    linked_staff: Optional[StaffModel] = None,
    allow_create_without_phone: bool = False,
    append_consultation_notes: bool = False,
    lock_row: bool = False,
) -> Optional[CustomerModel]:
    """Finds or creates a non-team salon customer without phone-format duplicates."""
    clean_name = str(name or "").strip()
    clean_phone = str(phone or "").strip()
    clean_email = str(email or "").strip()
    phone_key = normalize_contact_phone(clean_phone)

    if phone_key:
        existing = _find_salon_customer_by_phone(
            db, salon_id, clean_phone, lock_row=lock_row
        )
        if existing:
            if caller is not None:
                assert_record_branch_access(caller, salon_id, existing.branch_id, db)
                if is_staff_user(caller):
                    eff_branch = branch_id or resolve_user_branch_id(caller, salon_id, db)
                    owned_cids, owned_phones = _build_staff_customer_ownership_sets(
                        db, salon_id, eff_branch, linked_staff, caller
                    )
                    if not _is_customer_owned_by_staff(
                        existing, linked_staff, owned_cids, owned_phones
                    ):
                        raise HTTPException(
                            status_code=status.HTTP_403_FORBIDDEN,
                            detail="Access restricted: this client belongs to another stylist in your branch.",
                        )
            if clean_name and not _is_placeholder_customer_name(clean_name) and _is_placeholder_customer_name(existing.name):
                existing.name = clean_name[:128]
            if branch_id and not (existing.branch_id or "").strip():
                existing.branch_id = branch_id
            if clean_email and not (existing.email or "").strip():
                existing.email = clean_email
            if birthday and not (existing.birthday or "").strip():
                existing.birthday = str(birthday).strip()
            if preferred_staff and not (existing.preferred_staff or "").strip():
                existing.preferred_staff = str(preferred_staff).strip()
            if last_visit_date:
                existing.last_visit_date = str(last_visit_date).strip()
            if last_service and not (existing.last_service or "").strip():
                existing.last_service = str(last_service).strip()
            notes_str = str(notes or "").strip()
            if notes_str:
                if append_consultation_notes:
                    old_notes = (existing.notes or "").strip()
                    existing.notes = f"{notes_str}\n---\n{old_notes}" if old_notes else notes_str
                elif not (existing.notes or "").strip():
                    existing.notes = notes_str
            return existing
    elif not allow_create_without_phone:
        return None
    elif not _is_placeholder_customer_name(clean_name):
        name_low = clean_name.lower()
        name_match = next(
            (
                c
                for c in db.query(CustomerModel)
                .filter(CustomerModel.salon_id == salon_id)
                .all()
                if (c.name or "").strip().lower() == name_low
                and not normalize_contact_phone(c.phone)
                and (not branch_id or not (c.branch_id or "").strip() or (c.branch_id or "").strip() == branch_id)
            ),
            None,
        )
        if name_match:
            if caller is not None:
                assert_record_branch_access(caller, salon_id, name_match.branch_id, db)
            return name_match

    if _is_placeholder_customer_name(clean_name):
        return None

    notes_str = str(notes or "").strip()
    if is_team_member_contact(
        db,
        salon_id,
        name=clean_name,
        phone=clean_phone,
        email=clean_email,
        notes=notes_str,
    ):
        return None

    loy_cfg_up = get_loyalty_config_row(db, salon_id)
    welcome_pts = (
        max(0, int(loy_cfg_up.welcome_bonus_points))
        if (loy_cfg_up is not None and loy_cfg_up.is_enabled and loy_cfg_up.welcome_bonus_points is not None)
        else (0 if (loy_cfg_up is not None and not loy_cfg_up.is_enabled) else 50)
    )
    cust = CustomerModel(
        id=f"cst_{uuid.uuid4().hex[:12]}",
        salon_id=salon_id,
        branch_id=branch_id or "",
        name=clean_name[:128],
        phone=clean_phone[:32],
        email=clean_email[:128],
        gender=str(gender or "Female").capitalize(),
        birthday=str(birthday or "").strip(),
        total_visits=0,
        visits_count=0,
        total_spend=0.0,
        total_spent=0.0,
        loyalty_points=welcome_pts,
        loyalty_lifetime_points=welcome_pts,
        last_visit_date=str(last_visit_date or datetime.utcnow().strftime("%Y-%m-%d")),
        tags_json=json.dumps(tags or ["Client"]),
        notes=notes_str,
        last_service=str(last_service or "").strip(),
        preferred_staff=str(preferred_staff or "").strip(),
        assigned_staff_id=str(assigned_staff_id or "").strip(),
        vip_tier="Silver Member",
    )
    ensure_customer_loyalty_card_number(db, cust)
    db.add(cust)
    db.flush()
    return cust


def _filter_feedbacks_for_scope(
    feedbacks: list,
    *,
    is_staff: bool,
    linked_staff: Optional[StaffModel],
    scoped_customers: list,
    all_salon_customers: list,
    scoped_staff: list,
) -> list:
    if is_staff:
        st_name_low = (linked_staff.name.strip().lower() if linked_staff and linked_staff.name else "")
        my_phones = {_phone_tail10(c.phone) for c in scoped_customers if _phone_tail10(c.phone)}
        return [
            fb for fb in feedbacks
            if (
                (st_name_low and (getattr(fb, "staff_name", "") or "").strip().lower() == st_name_low)
                or (_phone_tail10(getattr(fb, "customer_phone", None)) in my_phones)
            )
        ]
    all_phones = {_phone_tail10(c.phone) for c in all_salon_customers if _phone_tail10(c.phone)}
    branch_phones = {_phone_tail10(c.phone) for c in scoped_customers if _phone_tail10(c.phone)}
    branch_staff_names = {st.name.strip().lower() for st in scoped_staff if st.name}
    return [
        fb for fb in feedbacks
        if (
            not _phone_tail10(getattr(fb, "customer_phone", None))
            or _phone_tail10(getattr(fb, "customer_phone", None)) not in all_phones
            or _phone_tail10(getattr(fb, "customer_phone", None)) in branch_phones
        )
        and (
            not getattr(fb, "staff_name", None)
            or fb.staff_name.strip().lower() in branch_staff_names
        )
    ]


def _build_staff_customer_ownership_sets(
    db: Session,
    salon_id: str,
    branch_id: Optional[str],
    linked_staff: Optional[StaffModel],
    user: UserModel,
    *,
    appts: Optional[list] = None,
    invoices: Optional[list] = None,
) -> tuple[set[str], set[str]]:
    if not linked_staff:
        return set(), set()
    all_appts = appts if appts is not None else db.query(AppointmentModel).filter(AppointmentModel.salon_id == salon_id).all()
    all_invoices = invoices if invoices is not None else db.query(InvoiceModel).filter(InvoiceModel.salon_id == salon_id).all()
    if branch_id:
        all_appts = filter_branch_scoped_records(all_appts, branch_id)
        all_invoices = filter_branch_scoped_records(all_invoices, branch_id)
    owned_cids: set[str] = set()
    owned_phones: set[str] = set()
    for apt in all_appts:
        if _is_appointment_owned_by_staff(apt, linked_staff):
            if apt.customer_id and apt.customer_id != "cst_walkin":
                owned_cids.add(apt.customer_id)
            t10 = _phone_tail10(apt.customer_phone)
            if t10:
                owned_phones.add(t10)
    for inv in all_invoices:
        if _is_invoice_owned_by_staff(inv, linked_staff, user):
            if inv.customer_id and inv.customer_id != "cst_walkin":
                owned_cids.add(inv.customer_id)
            t10 = _phone_tail10(inv.customer_phone)
            if t10:
                owned_phones.add(t10)
    return owned_cids, owned_phones


def _is_customer_owned_by_staff(
    cust: CustomerModel,
    linked_staff: Optional[StaffModel],
    owned_cids: set[str],
    owned_phones: set[str],
) -> bool:
    if not linked_staff:
        return False
    if (getattr(cust, "assigned_staff_id", "") or "").strip() == linked_staff.id:
        return True
    st_name = (linked_staff.name or "").strip().lower()
    if st_name and (cust.preferred_staff or "").strip().lower() == st_name:
        return True
    if cust.id in owned_cids:
        return True
    t10 = _phone_tail10(cust.phone)
    if t10 and t10 in owned_phones:
        return True
    return False


def assert_billing_mode_allows_caller(
    user: UserModel,
    salon: SalonModel,
    branch_id: Optional[str],
    db: Session,
) -> Optional[StaffModel]:
    """
    Validates checkout/billing authorization under the branch's effective billing mode.
    Returns the caller's linked StaffModel when user is SALON_STAFF, otherwise None.
    """
    if not is_staff_user(user):
        return None
    mode = resolve_effective_billing_mode(salon, branch_id, db)
    if mode != "staff_self_billing":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Staff self-billing is disabled for this branch. Please forward checkout to the Front Desk Receptionist.",
        )
    linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=branch_id)
    if not linked_st:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your stylist profile could not be matched in this branch for self-billing.",
        )
    return linked_st


def serialize_salon_for_role(
    salon: SalonModel,
    user: UserModel,
    *,
    db: Optional[Session] = None,
    branch_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Strips manager-only banking, subscription, and WhatsApp config from non-manager responses."""
    data = salon.to_dict()
    ent = resolve_salon_entitlements(salon, user=user, now=_utc_now())
    data["entitlements"] = ent
    data["fullAccessOverride"] = bool(ent.get("fullAccessOverride"))
    if ent.get("fullAccessOverride"):
        data["subscriptionStatus"] = "active"
        data["subscriptionPlan"] = "enterprise"
        data["isTrialActive"] = True
        data["trialDaysLeft"] = 0
    if db is not None:
        from app.api.v1.coupons_router import is_gift_wheel_enabled_for_salon

        eff_branch = branch_id or resolve_user_branch_id(user, salon.id, db)
        data["effectiveBillingMode"] = resolve_effective_billing_mode(salon, eff_branch, db)
        data["giftWheelEnabled"] = is_gift_wheel_enabled_for_salon(db, salon)
    if not is_manager_or_admin(user):
        for key in (
            "bankAccountName",
            "bankAccountNumber",
            "bankIfsc",
            "bankName",
            "trialStartedAt",
            "trialEndsAt",
            "subscriptionStatus",
            "subscriptionPlan",
            "isTrialActive",
            "trialDaysLeft",
            "whatsapp",
        ):
            data.pop(key, None)
    return data


def serialize_staff_for_role(
    member: StaffModel,
    user: UserModel,
    linked_system_role: Optional[str] = None,
) -> Dict[str, Any]:
    """Strips manager-only commission, salary, and revenue fields from non-manager responses."""
    data = member.to_dict()
    if is_manager_or_admin(user):
        data["systemRole"] = (linked_system_role or "").upper()
    else:
        for key in (
            "commissionRate",
            "todayEarnings",
            "todayCommission",
            "todayRevenue",
            "baseSalary",
            "salaryType",
            "payCycle",
            "payoutUpi",
        ):
            data.pop(key, None)
    return data


def _attach_staff_system_roles(
    db: Session,
    salon_id: str,
    staff_list: List[StaffModel],
    user: UserModel,
) -> List[Dict[str, Any]]:
    salon = db.query(SalonModel).filter(SalonModel.id == salon_id).first()
    branches = db.query(BranchModel).filter(BranchModel.salon_id == salon_id).all()
    branch_map = {b.id: b for b in branches}
    first_branch = sorted(branches, key=lambda b: b.created_at or datetime.min)[0] if branches else None
    is_mgr = is_manager_or_admin(user)
    role_by_email: Dict[str, str] = {}
    role_by_phone: Dict[str, str] = {}
    if is_mgr:
        users = db.query(UserModel).filter(UserModel.salon_id == salon_id).all()
        role_by_email = {(u.email or "").strip().lower(): (u.role or "").upper() for u in users if u.email}
        for u in users:
            digits = "".join(c for c in (u.phone or "") if c.isdigit())
            if len(digits) >= 10:
                role_by_phone[digits[-10:]] = (u.role or "").upper()

    out: List[Dict[str, Any]] = []
    for st in staff_list:
        em = (st.email or "").strip().lower()
        ph = "".join(c for c in (st.phone or "") if c.isdigit())
        sys_role = (
            (role_by_email.get(em) or (role_by_phone.get(ph[-10:]) if len(ph) >= 10 else None) or "")
            if is_mgr
            else None
        )
        row = serialize_staff_for_role(st, user, linked_system_role=sys_role)
        if salon is not None:
            br = branch_map.get(st.branch_id or "") or first_branch
            gf_cfg = resolve_geofence_config(salon, br)
            row.update(evaluate_staff_presence(st, gf_cfg))
        out.append(row)
    return out


def serialize_inventory_for_role(item: InventoryModel, user: UserModel) -> Dict[str, Any]:
    """Strips manager-only cost price and supplier fields from non-manager responses."""
    data = item.to_dict()
    if not is_manager_or_admin(user):
        for key in ("costPrice", "supplier"):
            data.pop(key, None)
    return data


# ============================================================================
# Bootstrap Sync (Tenant Scoped)
# ============================================================================
@router.get("/bootstrap", tags=["Sync"])
def get_bootstrap_data(
    branch_id: Optional[str] = Query(None),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db)
):
    """Loads operational state for the caller's authorized salon (optionally scoped to branch_id)."""
    user, salon = context

    salon_id = salon.id
    auth_branch_id = resolve_authorized_branch_id(user, salon_id, branch_id, db)

    customers_q = db.query(CustomerModel).filter(CustomerModel.salon_id == salon_id).all()
    filtered_customers = filter_branch_scoped_records(customers_q, auth_branch_id)
    filtered_customers = filter_out_staff_customers(db, salon_id, filtered_customers)
    services_query = db.query(ServiceModel).filter(ServiceModel.salon_id == salon_id).all()
    services = [s.to_dict(branch_id=auth_branch_id) for s in services_query]
    staff_q = db.query(StaffModel).filter(StaffModel.salon_id == salon_id).all()
    filtered_staff = filter_branch_scoped_records(staff_q, auth_branch_id)
    inventory = [
        serialize_inventory_for_role(i, user)
        for i in db.query(InventoryModel).filter(InventoryModel.salon_id == salon_id).all()
    ]
    appts_q = (
        db.query(AppointmentModel)
        .filter(AppointmentModel.salon_id == salon_id)
        .order_by(AppointmentModel.start_time.asc())
        .all()
    )
    filtered_appts = filter_branch_scoped_records(appts_q, auth_branch_id)
    invoices_q = (
        db.query(InvoiceModel)
        .filter(InvoiceModel.salon_id == salon_id)
        .order_by(InvoiceModel.id.desc())
        .all()
    )
    filtered_invoices = filter_branch_scoped_records(invoices_q, auth_branch_id)

    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon_id, branch_id=auth_branch_id)
        owned_cids, owned_phones = _build_staff_customer_ownership_sets(
            db, salon_id, auth_branch_id, linked_st, user,
            appts=filtered_appts, invoices=filtered_invoices,
        )
        filtered_appts = [a for a in filtered_appts if _is_appointment_owned_by_staff(a, linked_st)]
        filtered_invoices = [inv for inv in filtered_invoices if _is_invoice_owned_by_staff(inv, linked_st, user)]
        filtered_customers = [
            c for c in filtered_customers
            if _is_customer_owned_by_staff(c, linked_st, owned_cids, owned_phones)
        ]
        filtered_staff = [linked_st] if linked_st else []

    customers = [c.to_dict() for c in filtered_customers]
    staff = _attach_staff_system_roles(db, salon_id, filtered_staff, user)
    appointments = [a.to_dict() for a in filtered_appts]
    invoices = [inv.to_dict() for inv in filtered_invoices]

    all_followups = db.query(FollowUpModel).filter(FollowUpModel.salon_id == salon_id).all()
    all_feedbacks = db.query(FeedbackModel).filter(FeedbackModel.salon_id == salon_id).all()
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon_id, branch_id=auth_branch_id)
        my_cust_ids = {c.id for c in filtered_customers}
        followups = [
            flw.to_dict()
            for flw in all_followups
            if flw.customer_id and flw.customer_id in my_cust_ids
        ]
        feedbacks = [
            fb.to_dict()
            for fb in _filter_feedbacks_for_scope(
                all_feedbacks,
                is_staff=True,
                linked_staff=linked_st,
                scoped_customers=filtered_customers,
                all_salon_customers=customers_q,
                scoped_staff=filtered_staff,
            )
        ]
    elif auth_branch_id:
        branch_cust_ids = {c.id for c in filtered_customers}
        all_salon_cust_ids = {c.id for c in customers_q}
        followups = [
            flw.to_dict()
            for flw in all_followups
            if (not flw.customer_id or flw.customer_id not in all_salon_cust_ids or flw.customer_id in branch_cust_ids)
        ]
        feedbacks = [
            fb.to_dict()
            for fb in _filter_feedbacks_for_scope(
                all_feedbacks,
                is_staff=False,
                linked_staff=None,
                scoped_customers=filtered_customers,
                all_salon_customers=customers_q,
                scoped_staff=filtered_staff,
            )
        ]
    else:
        followups = [flw.to_dict() for flw in all_followups]
        feedbacks = [fb.to_dict() for fb in all_feedbacks]

    plans_q = (
        db.query(MembershipPlanModel)
        .filter(MembershipPlanModel.salon_id == salon_id, MembershipPlanModel.is_active == True)
        .all()
    )
    membership_plans = [
        p.to_dict()
        for p in plans_q
        if not auth_branch_id or p.all_branches or not (p.branch_id or "").strip() or p.branch_id == auth_branch_id
    ]
    loyalty_config = get_effective_loyalty_config(db, salon_id)
    visible_cust_ids = {c.id for c in filtered_customers}
    active_memberships = []
    if visible_cust_ids:
        now_utc = datetime.utcnow()
        mem_rows = (
            db.query(CustomerMembershipModel)
            .filter(
                CustomerMembershipModel.salon_id == salon_id,
                CustomerMembershipModel.customer_id.in_(visible_cust_ids),
                CustomerMembershipModel.status == "active",
            )
            .all()
        )
        for mr in mem_rows:
            if not mr.expires_at or mr.expires_at >= now_utc:
                active_memberships.append(mr.to_dict())

    return {
        "salon": serialize_salon_for_role(salon, user, db=db, branch_id=auth_branch_id),
        "user": serialize_user_effective(user, db=db, salon=salon),
        "customers": customers,
        "services": services,
        "staff": staff,
        "inventory": inventory,
        "appointments": appointments,
        "invoices": invoices,
        "followUps": followups,
        "feedbacks": feedbacks,
        "membershipPlans": membership_plans,
        "loyaltyConfig": loyalty_config,
        "activeMemberships": active_memberships,
    }


# ============================================================================
# Authentication: Password Login, Signup, Reset
# ============================================================================
def _enforce_ip_rate_limit(
    request: Request,
    bucket: str,
    max_requests: int,
    window_seconds: int = 600,
    detail: str = "Too many requests. Please wait a few minutes and try again.",
) -> None:
    """Enforces per-IP sliding-window rate limits on public and auth endpoints."""
    if not check_rate_limit(bucket, _get_client_ip(request), max_requests=max_requests, window_seconds=window_seconds):
        raise HTTPException(status_code=429, detail=detail)


@router.post("/auth/login", tags=["Auth"])
def login(request: Request, payload: Dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    _enforce_ip_rate_limit(request, "auth_login_ip", max_requests=15, window_seconds=600, detail="Too many login attempts. Please wait 10 minutes.")
    identifier = (payload.get("email") or payload.get("identifier") or payload.get("phone") or "").strip().lower()
    password = payload.get("password") or ""

    if not identifier or not password:
        raise HTTPException(status_code=400, detail="Email/phone and password are required")

    user = db.query(UserModel).filter(UserModel.email.ilike(identifier)).first()
    if not user:
        digits = "".join(filter(str.isdigit, identifier))
        if len(digits) >= 10:
            user = db.query(UserModel).filter(UserModel.phone.ilike(f"%{digits[-10:]}%")).first()

    if not user:
        raise HTTPException(status_code=401, detail="Invalid email or password")

    if getattr(user, "is_active", True) is False:
        raise HTTPException(status_code=403, detail="Account has been deactivated. Contact your salon administrator.")

    if not verify_password(password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    salon = db.query(SalonModel).filter(SalonModel.id == user.salon_id).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon workspace not found")

    user_email = (user.email or "").strip().lower()

    normalized_role = _normalize_user_role(user)

    token = create_access_token({
        "sub": user.id,
        "email": user.email,
        "name": user.name,
        "role": normalized_role,
        "salon_id": user.salon_id,
        "tv": int(getattr(user, "token_version", 1) or 1),
    })

    return {
        "success": True,
        "token": token,
        "user": serialize_user_effective(user, db=db, salon=salon),
        "salon": serialize_salon_for_role(salon, user, db=db),
    }


@router.post("/auth/google", tags=["Auth"])
async def google_oauth_login(request: Request, payload: Dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    """
    Verifies Google OAuth access_token or ID token (credential) with Google servers,
    enforces email_verified and client_id (aud) check, and mints a real Ruvexi JWT.
    """
    _enforce_ip_rate_limit(request, "auth_google_ip", max_requests=15, window_seconds=600, detail="Too many Google sign-in attempts. Please wait 10 minutes.")
    access_token = str(payload.get("accessToken") or "").strip()
    credential = str(payload.get("credential") or "").strip()
    expected_client_id = (
        os.getenv("GOOGLE_CLIENT_ID")
        or os.getenv("NEXT_PUBLIC_GOOGLE_CLIENT_ID")
        or ""
    ).strip()
    if not expected_client_id:
        raise HTTPException(
            status_code=503,
            detail="Google Sign-In is not configured (GOOGLE_CLIENT_ID missing in backend environment).",
        )

    google_user: Optional[Dict[str, Any]] = None
    async with httpx.AsyncClient(timeout=10.0) as client:
        if access_token:
            token_info_res = await client.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"access_token": access_token},
            )
            if token_info_res.status_code != 200:
                raise HTTPException(status_code=401, detail="Invalid or expired Google access token.")
            tinfo = token_info_res.json()
            aud = tinfo.get("aud") or tinfo.get("azp")
            if expected_client_id and aud and aud != expected_client_id:
                raise HTTPException(status_code=401, detail="Google token audience mismatch.")
            user_res = await client.get(
                "https://www.googleapis.com/oauth2/v3/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if user_res.status_code != 200:
                raise HTTPException(status_code=401, detail="Unable to retrieve Google profile.")
            google_user = user_res.json()
        elif credential:
            res = await client.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"id_token": credential},
            )
            if res.status_code != 200:
                raise HTTPException(status_code=401, detail="Invalid Google ID credential.")
            google_user = res.json()
            if expected_client_id and google_user.get("aud") != expected_client_id:
                raise HTTPException(status_code=401, detail="Google credential audience mismatch.")
        else:
            raise HTTPException(status_code=400, detail="Google accessToken or credential is required.")

    if not google_user or not google_user.get("email"):
        raise HTTPException(status_code=400, detail="Google account email not available.")

    email_verified = google_user.get("email_verified")
    if str(email_verified).lower() not in ("true", "1"):
        raise HTTPException(status_code=403, detail="Please verify your email address with Google before signing in.")

    email = google_user["email"].strip().lower()
    display_name = (google_user.get("name") or email.split("@")[0]).strip()
    google_picture = (google_user.get("picture") or "").strip()
    user = db.query(UserModel).filter(UserModel.email.ilike(email)).first()
    is_new_user = False

    if not user:
        is_new_user = True
        salon_name = f"{display_name}'s Atelier"
        slug = re.sub(r"[^a-z0-9]+", "-", salon_name.lower()).strip("-") or "atelier"
        now = datetime.utcnow()
        new_salon = SalonModel(
            id=f"sln_{uuid.uuid4().hex[:12]}",
            name=salon_name,
            slug=f"{slug}-{uuid.uuid4().hex[:4]}",
            branch="Main Studio",
            city="Mumbai",
            currency="₹",
            chairs=6,
            category="Hair Studio & Aesthetic Spa",
            phone="",
            email=email,
            address="",
            trial_started_at=now,
            trial_ends_at=now + timedelta(days=7),
            subscription_status="trial",
            subscription_plan="free_trial",
        )
        db.add(new_salon)
        db.flush()

        user = UserModel(
            id=f"usr_{uuid.uuid4().hex[:12]}",
            salon_id=new_salon.id,
            name=display_name,
            email=email,
            phone="",
            password_hash=hash_password(secrets.token_urlsafe(32)),
            role="SALON_MANAGER",
            avatar=google_picture or display_name[0].upper(),
        )
        db.add(user)
        db.commit()
        db.refresh(new_salon)
        db.refresh(user)
        salon = new_salon
    else:
        if getattr(user, "is_active", True) is False:
            raise HTTPException(status_code=403, detail="Account has been deactivated. Contact your salon administrator.")
        salon = db.query(SalonModel).filter(SalonModel.id == user.salon_id).first()
        if not salon:
            raise HTTPException(status_code=404, detail="Salon workspace not found.")
        if google_picture and user.avatar != google_picture:
            user.avatar = google_picture
            db.commit()
            db.refresh(user)

    normalized_role = _normalize_user_role(user)
    token = create_access_token({
        "sub": user.id,
        "email": user.email,
        "name": user.name,
        "role": normalized_role,
        "salon_id": user.salon_id,
        "tv": int(getattr(user, "token_version", 1) or 1),
    })

    return {
        "success": True,
        "isNewUser": is_new_user,
        "token": token,
        "user": serialize_user_effective(user, db=db, salon=salon),
        "salon": serialize_salon_for_role(salon, user, db=db),
    }


def _assert_unique_salon_name(db: Session, raw_name: str, exclude_salon_id: Optional[str] = None) -> str:
    """Enforces case-insensitive & whitespace-normalized uniqueness of salon names across owners."""
    cleaned = " ".join((raw_name or "").strip().split())
    if not cleaned:
        return ""
    target = cleaned.lower()
    for existing in db.query(SalonModel).all():
        if exclude_salon_id and existing.id == exclude_salon_id:
            continue
        existing_norm = " ".join((existing.name or "").strip().split()).lower()
        if existing_norm == target:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"A salon named '{cleaned}' is already registered. "
                    "Only one salon owner can register this salon name; ask the owner to add you or create a branch."
                ),
            )
    return cleaned


@router.post("/auth/signup", tags=["Auth"])
def signup(request: Request, payload: Dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    _enforce_ip_rate_limit(request, "auth_signup_ip", max_requests=8, window_seconds=600, detail="Too many signup attempts. Please wait 10 minutes.")
    user_data = payload.get("user") or {}
    salon_data = payload.get("salon") or {}

    email = (user_data.get("email") or "").strip().lower()
    password = user_data.get("password") or ""
    name = (user_data.get("name") or "").strip()
    phone = (user_data.get("phone") or "").strip()

    if not email:
        raise HTTPException(status_code=400, detail="Work email address is required")
    if not password or len(password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters long")
    if not name:
        raise HTTPException(status_code=400, detail="Full name is required")

    existing_user = db.query(UserModel).filter(UserModel.email.ilike(email)).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="An account with this email address already exists. Please sign in.")

    raw_salon_name = (salon_data.get("name") or "").strip()
    if raw_salon_name:
        salon_name = _assert_unique_salon_name(db, raw_salon_name)
    else:
        salon_name = f"{name}'s Atelier"
        # Ensure auto-generated fallback name is also unique if needed
        existing_fallback = db.query(SalonModel).filter(SalonModel.name.ilike(salon_name)).first()
        if existing_fallback:
            salon_name = f"{salon_name} ({uuid.uuid4().hex[:4].upper()})"
    slug = salon_name.lower().replace(" ", "-").replace("'", "")
    now = datetime.utcnow()
    trial_end = now + timedelta(days=7)

    new_salon = SalonModel(
        id=f"sln_{uuid.uuid4().hex[:12]}",
        name=salon_name,
        slug=f"{slug}-{uuid.uuid4().hex[:4]}",
        branch=salon_data.get("branch") or f"{salon_data.get('city', 'Flagship')} Studio",
        city=salon_data.get("city") or "Mumbai",
        currency=salon_data.get("currency") or "₹",
        chairs=int(salon_data.get("chairs") or 6),
        category=salon_data.get("category") or "Hair & Beauty Atelier",
        gstin=salon_data.get("gstin") or "",
        auto_gst=False,
        phone=phone or "",
        email=email,
        trial_started_at=now,
        trial_ends_at=trial_end,
        subscription_status="trial",
        subscription_plan="free_trial",
    )
    db.add(new_salon)
    db.flush()

    new_user = UserModel(
        id=f"usr_{uuid.uuid4().hex[:12]}",
        salon_id=new_salon.id,
        name=name,
        email=email,
        phone=phone,
        password_hash=hash_password(password),
        role="SALON_MANAGER",
        avatar=name[0].upper(),
    )
    db.add(new_user)
    db.commit()

    send_welcome_email(new_user.email, new_user.name, new_salon.name)

    token = create_access_token({
        "sub": new_user.id,
        "email": new_user.email,
        "name": new_user.name,
        "role": "SALON_MANAGER",
        "salon_id": new_user.salon_id,
        "tv": int(getattr(new_user, "token_version", 1) or 1),
    })

    return {
        "success": True,
        "token": token,
        "user": new_user.to_dict(),
        "salon": new_salon.to_dict(),
    }


@router.get("/auth/public-config", tags=["Auth"])
def get_public_auth_config():
    """Returns non-secret public OAuth and Supabase client configuration sourced strictly from Railway environment."""
    return {
        "googleClientId": (
            os.getenv("GOOGLE_CLIENT_ID")
            or os.getenv("NEXT_PUBLIC_GOOGLE_CLIENT_ID")
            or ""
        ).strip(),
        "supabaseUrl": (
            os.getenv("SUPABASE_URL")
            or os.getenv("NEXT_PUBLIC_SUPABASE_URL")
            or ""
        ).strip(),
        "supabaseAnonKey": (
            os.getenv("SUPABASE_ANON_KEY")
            or os.getenv("NEXT_PUBLIC_SUPABASE_ANON_KEY")
            or ""
        ).strip(),
    }


@router.get("/auth/me", tags=["Auth"])
def get_current_user_me(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db)
):
    user, salon = context
    return {
        "user": serialize_user_effective(user, db=db, salon=salon),
        "salon": serialize_salon_for_role(salon, user, db=db),
    }


@router.post("/auth/refresh", tags=["Auth"])
def refresh_access_token(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    """Issues a fresh sliding-window JWT for an active, unrevoked session."""
    user, salon = context
    normalized_role = _normalize_user_role(user)
    claims = {
        "sub": user.id,
        "email": user.email,
        "name": user.name,
        "role": normalized_role,
        "salon_id": user.salon_id,
        "tv": int(getattr(user, "token_version", 1) or 1),
    }
    if getattr(user, "branch_id", None):
        claims["branch_id"] = user.branch_id
    token = create_access_token(claims)
    return {
        "success": True,
        "token": token,
        "user": serialize_user_effective(user, db=db, salon=salon),
        "salon": serialize_salon_for_role(salon, user, db=db),
    }


@router.post("/auth/forgot-password", tags=["Auth"])
def forgot_password(request: Request, payload: Dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    _enforce_ip_rate_limit(request, "auth_forgot_ip", max_requests=8, window_seconds=600, detail="Too many password reset requests. Please wait 10 minutes.")
    email = (payload.get("email") or "").strip().lower()
    if not email:
        raise HTTPException(status_code=400, detail="Work email address is required")

    user = db.query(UserModel).filter(UserModel.email.ilike(email)).first()
    if not user:
        raise HTTPException(
            status_code=404,
            detail="No account found for this email. Please create an account first (Sign Up or Continue with Google)."
        )
    if getattr(user, "is_active", True) is False:
        raise HTTPException(status_code=403, detail="Account has been deactivated. Contact your salon administrator.")

    pwd_fp = hashlib.sha256((user.password_hash or "").encode("utf-8")).hexdigest()[:12]
    reset_token = create_access_token(
        {"sub": user.id, "email": user.email, "purpose": "password_reset", "pwd_fp": pwd_fp},
        expires_delta=timedelta(hours=1),
    )
    email_res = send_password_reset_email(user.email, user.name, reset_token)
    if not email_res.get("sent"):
        raise HTTPException(
            status_code=502,
            detail=f"Could not send password reset email: {email_res.get('error') or 'Email service unavailable'}"
        )

    response = {
        "success": True,
        "message": f"Password reset link sent to {user.email}. Please check your inbox.",
    }
    # Security: Never return reset tokens in production HTTP payloads
    if not _IS_PRODUCTION and os.getenv("ALLOW_DEV_RESET_TOKEN", "").lower() == "true":
        response["reset_token"] = reset_token
    return response


@router.post("/auth/reset-password", tags=["Auth"])
def reset_password(payload: Dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    token = (payload.get("token") or "").strip()
    new_password = payload.get("new_password") or ""

    if not token:
        raise HTTPException(status_code=400, detail="Reset token is required")
    if not new_password or len(new_password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters long")

    decoded = decode_access_token(token, expected_purpose="password_reset")
    if not decoded:
        raise HTTPException(status_code=400, detail="Reset link is invalid or has expired")

    user = db.query(UserModel).filter(UserModel.id == decoded.get("sub")).first()
    if not user:
        raise HTTPException(status_code=404, detail="User account not found")
    if getattr(user, "is_active", True) is False:
        raise HTTPException(status_code=403, detail="Account has been deactivated. Contact your salon administrator.")

    expected_fp = decoded.get("pwd_fp")
    current_fp = hashlib.sha256((user.password_hash or "").encode("utf-8")).hexdigest()[:12]
    if not isinstance(expected_fp, str) or not expected_fp or not secrets.compare_digest(expected_fp, current_fp):
        raise HTTPException(status_code=400, detail="Reset link has already been used or is no longer valid")

    old_hash = user.password_hash or ""
    new_hash = hash_password(new_password)
    current_tv = int(getattr(user, "token_version", 1) or 1)
    updated_rows = (
        db.query(UserModel)
        .filter(
            UserModel.id == user.id,
            UserModel.password_hash == old_hash,
            UserModel.token_version == current_tv,
        )
        .update(
            {
                "password_hash": new_hash,
                "token_version": current_tv + 1,
                "sessions_revoked_at": datetime.utcnow(),
            },
            synchronize_session="fetch",
        )
    )
    db.commit()
    if updated_rows != 1:
        raise HTTPException(status_code=400, detail="Reset link has already been used or is no longer valid")

    return {
        "success": True,
        "message": "Password updated successfully. You may now sign in.",
    }


@router.post("/auth/logout-all", tags=["Auth"])
def revoke_all_sessions(
    auth: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    """Revokes all active JWT sessions (RUVEXI and Supabase) for the authenticated user."""
    user, _ = auth
    db.query(UserModel).filter(UserModel.id == user.id).update(
        {
            UserModel.token_version: UserModel.token_version + 1,
            UserModel.sessions_revoked_at: datetime.utcnow(),
        },
        synchronize_session="fetch",
    )
    db.commit()
    return {"success": True, "message": "All active sessions have been revoked."}


# ============================================================================
# User Authentication via Email / Phone OTP
# ============================================================================
def _get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client else "unknown"


@router.post("/auth/otp/request", tags=["Auth"])
def request_manager_otp(request: Request, payload: Dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    """
    Dispatches a cryptographically generated 6-digit OTP to a registered user via Email (or Phone).
    Includes per-IP & per-account rate-limiting (max 5 in 10 mins), resend cooldown (30s), and attempt tracking.
    """
    client_ip = _get_client_ip(request)
    if not check_rate_limit("otp_request_ip", client_ip, max_requests=10, window_seconds=600):
        raise HTTPException(status_code=429, detail="Too many OTP requests from this IP. Please wait 10 minutes.")

    raw_email = (payload.get("email") or payload.get("identifier") or "").strip().lower()
    raw_phone = (payload.get("phone") or "").strip()

    is_email = bool("@" in raw_email or "@" in raw_phone)
    if is_email:
        clean_target = raw_email if "@" in raw_email else raw_phone.strip().lower()
        if not clean_target or "@" not in clean_target:
            raise HTTPException(status_code=400, detail="A valid registered email address is required")
        user = db.query(UserModel).filter(UserModel.email.ilike(clean_target)).first()
        otp_key = clean_target
    else:
        raw_digits = "".join(c for c in raw_phone if c.isdigit())
        if len(raw_digits) < 10:
            raise HTTPException(status_code=400, detail="A valid registered email or 10-digit phone number is required")
        otp_key = raw_digits[-10:]
        clean_target = "".join(c for c in raw_phone if c.isdigit() or c == "+")
        user = None
        for u in db.query(UserModel).all():
            u_digits = "".join(c for c in (u.phone or "") if c.isdigit())
            if len(u_digits) >= 10 and u_digits[-10:] == otp_key:
                user = u
                break

    # Rate limiting: max 5 requests per 10 minutes
    ten_min_ago = datetime.utcnow() - timedelta(minutes=10)
    filter_cond = (OTPModel.email == otp_key) if is_email else (OTPModel.phone == otp_key)
    recent_count = db.query(OTPModel).filter(
        filter_cond,
        OTPModel.created_at >= ten_min_ago
    ).count()
    if recent_count >= 5:
        raise HTTPException(status_code=429, detail="Too many OTP requests. Please wait 10 minutes.")

    # Resend cooldown: at least 30 seconds
    latest_otp = db.query(OTPModel).filter(filter_cond).order_by(OTPModel.created_at.desc()).first()
    if latest_otp and (datetime.utcnow() - latest_otp.created_at).total_seconds() < 30:
        raise HTTPException(status_code=429, detail="Please wait 30 seconds before requesting a new code.")

    # Explicit error if account does not exist yet
    if not user:
        raise HTTPException(
            status_code=404,
            detail=(
                "No account found for this email. Please create an account first (Sign Up or Continue with Google)."
                if is_email
                else "No account found for this mobile number. Please create an account first or sign in with your registered email."
            ),
        )
    if getattr(user, "is_active", True) is False:
        raise HTTPException(status_code=403, detail="Account has been deactivated. Contact your salon administrator.")

    # Invalidate previous unused OTPs for this target
    db.query(OTPModel).filter(filter_cond, OTPModel.is_used == False).update(
        {"is_used": True}, synchronize_session="fetch"
    )

    # Generate cryptographically secure 6-digit code
    otp_code = f"{secrets.randbelow(900000) + 100000}"
    otp_record = OTPModel(
        phone=otp_key if not is_email else (user.phone or clean_target[:32]),
        email=otp_key if is_email else user.email,
        otp_hash=hash_password(otp_code),
        expires_at=datetime.utcnow() + timedelta(minutes=5),
        attempts=0,
        is_used=False
    )
    db.add(otp_record)
    db.commit()

    if user.email:
        email_res = send_otp_email(user.email, user.name, otp_code)
        if not email_res.get("sent"):
            raise HTTPException(
                status_code=502,
                detail=f"Could not deliver OTP email: {email_res.get('error') or 'Email service unavailable'}"
            )
    else:
        raise HTTPException(
            status_code=400,
            detail="This account has no email address linked for OTP delivery. Please sign in with password or Google."
        )

    response_payload = {
        "success": True,
        "message": f"6-digit verification code sent to {user.email or clean_target}. Valid for 5 minutes.",
    }
    # Security: dev_otp only exposed if explicitly activated via ALLOW_DEV_OTP outside production
    if not _IS_PRODUCTION and os.getenv("ALLOW_DEV_OTP", "").lower() == "true":
        response_payload["dev_otp"] = otp_code

    return response_payload


@router.post("/auth/otp/verify", tags=["Auth"])
def verify_manager_otp(request: Request, payload: Dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    """
    Verifies 6-digit OTP, prevents brute force (max 5 tries), and issues session token.
    """
    if not check_rate_limit("otp_verify_ip", _get_client_ip(request), max_requests=15, window_seconds=600):
        raise HTTPException(status_code=429, detail="Too many OTP verification attempts. Please wait 10 minutes.")
    raw_email = (payload.get("email") or payload.get("identifier") or "").strip().lower()
    raw_phone = (payload.get("phone") or "").strip()
    otp_code = (payload.get("otp") or "").strip()

    is_email = bool("@" in raw_email or "@" in raw_phone)
    if is_email:
        clean_target = raw_email if "@" in raw_email else raw_phone.strip().lower()
        otp_key = clean_target
    else:
        raw_digits = "".join(c for c in raw_phone if c.isdigit())
        if len(raw_digits) < 10:
            raise HTTPException(status_code=400, detail="A valid 10-digit phone number and 6-digit OTP are required")
        otp_key = raw_digits[-10:]
        clean_target = "".join(c for c in raw_phone if c.isdigit() or c == "+")

    if not otp_key or not otp_code:
        raise HTTPException(status_code=400, detail="Email address and 6-digit OTP are required")

    filter_cond = (OTPModel.email == otp_key) if is_email else (OTPModel.phone == otp_key)

    otp_record = apply_for_update(
        db.query(OTPModel).filter(
            filter_cond,
            OTPModel.is_used == False,
            OTPModel.expires_at >= datetime.utcnow()
        ).order_by(OTPModel.created_at.desc()),
        db,
    ).first()

    if not otp_record:
        raise HTTPException(status_code=400, detail="Invalid or expired OTP. Please request a new code.")

    if otp_record.attempts >= 5:
        otp_record.is_used = True
        db.commit()
        raise HTTPException(status_code=400, detail="Maximum OTP verification attempts exceeded. Please request a new code.")

    otp_record.attempts += 1
    if not verify_password(otp_code, otp_record.otp_hash):
        db.commit()
        remaining = 5 - otp_record.attempts
        raise HTTPException(status_code=400, detail=f"Incorrect OTP code. {remaining} attempt(s) remaining.")

    # Mark OTP used atomically to prevent concurrent replay
    consumed = db.query(OTPModel).filter(
        OTPModel.id == otp_record.id,
        OTPModel.is_used == False,
    ).update({OTPModel.is_used: True}, synchronize_session=False)
    db.commit()
    if consumed == 0:
        raise HTTPException(status_code=400, detail="OTP has already been used. Please request a new code.")

    if is_email:
        user = db.query(UserModel).filter(UserModel.email.ilike(otp_key)).first()
    else:
        user = None
        for u in db.query(UserModel).all():
            u_digits = "".join(c for c in (u.phone or "") if c.isdigit())
            if len(u_digits) >= 10 and u_digits[-10:] == otp_key:
                user = u
                break

    if not user:
        raise HTTPException(status_code=404, detail="Account not found for this email address")
    if getattr(user, "is_active", True) is False:
        raise HTTPException(status_code=403, detail="Account has been deactivated. Contact your salon administrator.")

    salon = db.query(SalonModel).filter(SalonModel.id == user.salon_id).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon workspace not found")

    normalized_role = _normalize_user_role(user)

    token = create_access_token({
        "sub": user.id,
        "email": user.email,
        "name": user.name,
        "role": normalized_role,
        "salon_id": user.salon_id,
        "branch_id": getattr(user, "branch_id", None),
        "tv": int(getattr(user, "token_version", 1) or 1),
    })

    return {
        "success": True,
        "token": token,
        "user": serialize_user_effective(user, db=db, salon=salon),
        "salon": serialize_salon_for_role(salon, user, db=db),
    }


# ============================================================================
# Receptionist Invitation & Salon Enrollment Flow
# ============================================================================
_EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _find_invitation_by_token(db: Session, raw_token: str) -> Optional[InvitationModel]:
    if not raw_token:
        return None
    token_hash = hash_invitation_token(raw_token)
    return db.query(InvitationModel).filter(InvitationModel.token == token_hash).first()


_INVITE_PHONE_PREFIX = "phone:"


def _normalize_invite_phone(raw_phone: str) -> str:
    digits = "".join(filter(str.isdigit, raw_phone or ""))
    if 10 <= len(digits) <= 15:
        return digits
    return ""


def _parse_invitation_target(raw_target: str) -> tuple[str, Optional[str], Optional[str]]:
    val = (raw_target or "").strip()
    if val.lower().startswith(_INVITE_PHONE_PREFIX):
        phone_digits = val[len(_INVITE_PHONE_PREFIX):].strip()
        return ("phone", None, phone_digits or None)
    return ("email", val.lower() or None, None)


def _normalize_invitation_role(raw_role: Optional[str]) -> str:
    val = str(raw_role or "").strip().upper()
    if val in ("SALON_STAFF", "STAFF", "STYLIST"):
        return "SALON_STAFF"
    # Unrecognized or privileged roles safely fall back to SALON_RECEPTIONIST (prevent privilege escalation)
    return "SALON_RECEPTIONIST"


@router.post("/invitations", tags=["Invitations"])
def create_receptionist_invitation(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db)
):
    """Salon Manager creates a single-use, hashed-token invitation for a receptionist or stylist via email or phone."""
    user, salon = context
    invite_role = _normalize_invitation_role(payload.get("role"))
    role_label = "Stylist / Staff" if invite_role == "SALON_STAFF" else "Front Desk Receptionist"
    raw_email = (payload.get("email") or "").strip().lower()
    raw_phone = (payload.get("phone") or "").strip()
    raw_contact = (payload.get("contact") or payload.get("identifier") or "").strip()
    raw_branch_id = payload.get("branchId") or payload.get("branch_id")
    branch_id = str(raw_branch_id).strip() if raw_branch_id else None

    if raw_contact and not raw_email and not raw_phone:
        if "@" in raw_contact:
            raw_email = raw_contact.lower()
        else:
            raw_phone = raw_contact

    # Allow callers passing a phone number in the `email` field as a fallback
    if raw_email and not _EMAIL_REGEX.match(raw_email) and not raw_phone:
        maybe_digits = _normalize_invite_phone(raw_email)
        if maybe_digits:
            raw_phone = raw_email
            raw_email = ""

    invite_type = "email"
    email = ""
    phone_digits = ""
    if raw_email:
        if not _EMAIL_REGEX.match(raw_email):
            raise HTTPException(status_code=400, detail="A valid email address is required")
        email = raw_email
        invite_target = email
    elif raw_phone:
        phone_digits = _normalize_invite_phone(raw_phone)
        if not phone_digits:
            raise HTTPException(status_code=400, detail="A valid 10-to-15 digit phone number is required")
        invite_type = "phone"
        invite_target = f"{_INVITE_PHONE_PREFIX}{phone_digits}"
    else:
        raise HTTPException(status_code=400, detail="A valid email address or phone number is required")

    if invite_type == "email":
        existing_user = db.query(UserModel).filter(UserModel.email.ilike(email)).first()
    else:
        existing_user = db.query(UserModel).filter(UserModel.phone.ilike(f"%{phone_digits[-10:]}%")).first()

    if existing_user:
        if existing_user.salon_id != salon.id:
            raise HTTPException(
                status_code=400,
                detail="This user is already registered to another salon. Each receptionist can strictly belong to only ONE salon."
            )
        existing_role = (existing_user.role or "").upper()
        if existing_role in ("SALON_MANAGER", "MASTER_ADMIN", "OWNER", "MANAGER", "ADMIN"):
            raise HTTPException(
                status_code=400,
                detail="Cannot invite an existing manager or administrator as a receptionist."
            )

    # Prevent simultaneous invitation from another salon (strict 1 receptionist = 1 salon rule)
    other_filter = (
        InvitationModel.email.ilike(email)
        if invite_type == "email"
        else InvitationModel.email.ilike(f"{_INVITE_PHONE_PREFIX}%{phone_digits[-10:]}")
    )
    active_other_invite = db.query(InvitationModel).filter(
        other_filter,
        InvitationModel.is_accepted == False,
        InvitationModel.is_revoked == False,
        InvitationModel.expires_at >= datetime.utcnow(),
        InvitationModel.salon_id != salon.id
    ).first()
    if active_other_invite:
        raise HTTPException(
            status_code=400,
            detail="This receptionist has an active pending invitation to another salon. Each receptionist can strictly belong to only ONE salon."
        )

    # Enforce manager branch authorization if the manager is branch-scoped
    manager_branch_id = getattr(user, "branch_id", None)
    if manager_branch_id:
        if branch_id and branch_id != manager_branch_id:
            raise HTTPException(status_code=403, detail="You are not authorized to invite staff to another branch.")
        branch_id = manager_branch_id

    branch_name = None
    if not branch_id:
        branch_id = _get_primary_branch_id(salon.id, db)
    if branch_id:
        branch_obj = db.query(BranchModel).filter(
            BranchModel.id == branch_id,
            BranchModel.salon_id == salon.id
        ).first()
        if not branch_obj:
            raise HTTPException(status_code=400, detail="Selected branch does not belong to this salon.")
        branch_name = branch_obj.name

    # Revoke any previous pending invitations for the same (salon, target)
    same_target_filter = (
        InvitationModel.email.ilike(email)
        if invite_type == "email"
        else InvitationModel.email.ilike(f"{_INVITE_PHONE_PREFIX}%{phone_digits[-10:]}")
    )
    db.query(InvitationModel).filter(
        InvitationModel.salon_id == salon.id,
        same_target_filter,
        InvitationModel.is_accepted == False,
        InvitationModel.is_revoked == False,
    ).update({"is_revoked": True}, synchronize_session="fetch")

    raw_invite_token = secrets.token_urlsafe(32)
    token_hash = hash_invitation_token(raw_invite_token)
    invitation = InvitationModel(
        salon_id=salon.id,
        branch_id=branch_id,
        email=invite_target,
        role=invite_role,
        token=token_hash,
        expires_at=datetime.utcnow() + timedelta(hours=48),
        is_accepted=False,
        is_revoked=False,
    )
    db.add(invitation)
    db.commit()
    db.refresh(invitation)

    if invite_type == "email":
        email_result = send_staff_invitation_email(
            to_email=email,
            salon_name=salon.name,
            inviter_name=user.name,
            invite_token=raw_invite_token,
            branch_name=branch_name,
        )
    else:
        email_result = {"sent": False, "error": None}

    inv_dict = invitation.to_dict()
    inv_dict["token"] = raw_invite_token  # Returned once at creation time for manager share link
    inv_dict["inviteType"] = invite_type
    inv_dict["role"] = invite_role
    if invite_type == "phone":
        inv_dict["phone"] = phone_digits

    if invite_type == "email":
        msg = (
            f"{role_label} invitation emailed to {email} via Resend. Valid for 48 hours."
            if email_result.get("sent")
            else f"{role_label} invitation generated for {email} (email delivery pending: {email_result.get('error')})."
        )
    else:
        msg = f"{role_label} invite link generated for {raw_phone or phone_digits}. Share it so they can add their recovery email and set a password."

    return {
        "success": True,
        "invitation": inv_dict,
        "inviteUrl": f"/join/{raw_invite_token}",
        "inviteType": invite_type,
        "role": invite_role,
        "phone": phone_digits if invite_type == "phone" else None,
        "emailSent": bool(email_result.get("sent")),
        "emailError": email_result.get("error"),
        "message": msg,
    }


@router.get("/invitations/{token}", tags=["Invitations"])
def get_invitation_details(token: str, request: Request, db: Session = Depends(get_db)):
    """Validates an invitation token and returns minimal non-sensitive metadata for acceptance."""
    if not check_rate_limit("invite_lookup_ip", _get_client_ip(request), max_requests=20, window_seconds=60):
        raise HTTPException(status_code=429, detail="Too many invitation lookup requests. Please try again shortly.")

    invitation = _find_invitation_by_token(db, token)
    if (
        not invitation
        or getattr(invitation, "is_revoked", False)
        or invitation.is_accepted
        or invitation.expires_at < datetime.utcnow()
    ):
        raise HTTPException(status_code=404, detail="Invitation link is invalid or has expired")

    salon = db.query(SalonModel).filter(SalonModel.id == invitation.salon_id).first()
    branch = (
        db.query(BranchModel).filter(BranchModel.id == invitation.branch_id).first()
        if invitation.branch_id
        else None
    )

    invite_type, invited_email, invited_phone = _parse_invitation_target(invitation.email)

    invite_role = _normalize_invitation_role(getattr(invitation, "role", None))
    return {
        "valid": True,
        "email": invited_email,
        "phone": invited_phone,
        "inviteType": invite_type,
        "requiresEmail": invite_type == "phone",
        "role": invite_role,
        "salonName": salon.name if salon else "Ruvexi Studio",
        "branchName": branch.name if branch else (salon.branch if salon else "Main Branch"),
        "expiresAt": invitation.expires_at.isoformat(),
    }


@router.get("/invitations", tags=["Invitations"])
def list_salon_invitations(
    context: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db)
):
    """Returns all receptionist invitations for the active salon (without token hashes)."""
    _, salon = context
    invitations = (
        db.query(InvitationModel)
        .filter(InvitationModel.salon_id == salon.id)
        .order_by(InvitationModel.created_at.desc())
        .all()
    )
    return [inv.to_dict() for inv in invitations]


@router.delete("/invitations/{invitation_id}", tags=["Invitations"])
def cancel_invitation(
    invitation_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db)
):
    """Revokes a pending receptionist invitation so it can no longer be accepted."""
    _, salon = context
    invitation = db.query(InvitationModel).filter(
        InvitationModel.id == invitation_id,
        InvitationModel.salon_id == salon.id
    ).first()
    if not invitation:
        raise HTTPException(status_code=404, detail="Invitation not found")
    invitation.is_revoked = True
    db.commit()
    return {"success": True, "message": "Invitation cancelled successfully"}


@router.post("/invitations/request-otp", tags=["Invitations"])
def request_invitation_otp(request: Request, payload: Dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    """
    Sends a cryptographically random 6-digit OTP to the invited email address.
    Fails closed when delivery is unavailable and enforces per-IP/per-email limits and cooldowns.
    """
    if not check_rate_limit("invite_otp_ip", _get_client_ip(request), max_requests=10, window_seconds=600):
        raise HTTPException(status_code=429, detail="Too many OTP requests from this IP. Please wait 10 minutes.")

    token = (payload.get("token") or "").strip()
    name = (payload.get("name") or "Receptionist").strip()
    user_email = (payload.get("email") or "").strip().lower()

    if not token:
        raise HTTPException(status_code=400, detail="Invitation token is required")

    invitation = _find_invitation_by_token(db, token)
    if (
        not invitation
        or getattr(invitation, "is_revoked", False)
        or invitation.is_accepted
        or invitation.expires_at < datetime.utcnow()
    ):
        raise HTTPException(status_code=400, detail="Invitation link is invalid or has expired")

    invite_type, invited_email, _invited_phone = _parse_invitation_target(invitation.email)
    if invite_type == "phone":
        if not user_email or not _EMAIL_REGEX.match(user_email):
            raise HTTPException(
                status_code=400,
                detail="A valid email address is required for verification and password reset",
            )
        clean_email = user_email
    else:
        clean_email = invited_email or invitation.email.strip().lower()
        if user_email and user_email != clean_email:
            raise HTTPException(status_code=400, detail="Email address does not match the invitation")

    # Per-account rate limiting: max 5 requests per 10 minutes
    ten_min_ago = datetime.utcnow() - timedelta(minutes=10)
    recent_count = db.query(OTPModel).filter(
        OTPModel.email == clean_email,
        OTPModel.created_at >= ten_min_ago
    ).count()
    if recent_count >= 5:
        raise HTTPException(status_code=429, detail="Too many OTP requests. Please wait 10 minutes.")

    # Resend cooldown: at least 30 seconds
    latest_otp = db.query(OTPModel).filter(OTPModel.email == clean_email).order_by(OTPModel.created_at.desc()).first()
    if latest_otp and (datetime.utcnow() - latest_otp.created_at).total_seconds() < 30:
        raise HTTPException(status_code=429, detail="Please wait 30 seconds before requesting a new code.")

    # Invalidate any previously issued unused OTPs for this email
    db.query(OTPModel).filter(OTPModel.email == clean_email, OTPModel.is_used == False).update(
        {"is_used": True}, synchronize_session="fetch"
    )

    # Generate cryptographically secure 6-digit code
    otp_code = f"{secrets.randbelow(900000) + 100000}"
    otp_record = OTPModel(
        phone=None,
        email=clean_email,
        otp_hash=hash_password(otp_code),
        expires_at=datetime.utcnow() + timedelta(minutes=10),
        attempts=0,
        is_used=False
    )
    db.add(otp_record)
    db.commit()

    email_result = send_otp_email(clean_email, name, otp_code)
    if not email_result.get("sent"):
        raise HTTPException(
            status_code=502,
            detail=f"Could not deliver verification code: {email_result.get('error') or 'Email service unavailable'}"
        )

    response_payload = {
        "success": True,
        "emailSent": True,
        "message": f"6-digit verification code sent to {clean_email}. Valid for 10 minutes.",
    }
    if not _IS_PRODUCTION and os.getenv("ALLOW_DEV_OTP", "").lower() == "true":
        response_payload["dev_otp"] = otp_code

    return response_payload


@router.post("/invitations/accept", tags=["Invitations"])
def accept_receptionist_invitation(
    request: Request,
    payload: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
):
    """
    Securely accepts a receptionist invitation after mandatory OTP verification.
    - Existing users must authenticate with their account before accepting.
    - New users must provide name and password.
    - Consumes both the OTP and the invitation atomically to prevent replay/concurrency races.
    """
    if not check_rate_limit("invite_accept_ip", _get_client_ip(request), max_requests=10, window_seconds=600):
        raise HTTPException(status_code=429, detail="Too many acceptance attempts. Please wait 10 minutes.")

    token = (payload.get("token") or "").strip()
    name = (payload.get("name") or "").strip()
    password = payload.get("password") or ""
    phone = (payload.get("phone") or "").strip()
    otp_code = (payload.get("otp") or "").strip()
    user_email = (payload.get("email") or "").strip().lower()

    if not token:
        raise HTTPException(status_code=400, detail="Invitation token is required")
    if not otp_code:
        raise HTTPException(status_code=400, detail="6-digit verification code (OTP) is required")

    invitation = _find_invitation_by_token(db, token)
    if (
        not invitation
        or getattr(invitation, "is_revoked", False)
        or invitation.is_accepted
        or invitation.expires_at < datetime.utcnow()
    ):
        raise HTTPException(status_code=400, detail="Invitation link is invalid, expired, or has already been used")

    salon = db.query(SalonModel).filter(SalonModel.id == invitation.salon_id).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon workspace not found")

    invite_type, invited_email, invited_phone = _parse_invitation_target(invitation.email)
    if invite_type == "phone":
        if not user_email or not _EMAIL_REGEX.match(user_email):
            raise HTTPException(
                status_code=400,
                detail="A valid email address is required for verification and password reset",
            )
        clean_email = user_email
        if not phone and invited_phone:
            phone = invited_phone
    else:
        clean_email = invited_email or invitation.email.strip().lower()
        if user_email and user_email != clean_email:
            raise HTTPException(status_code=400, detail="Email address does not match the invitation")

    branch_id = invitation.branch_id
    existing_user = db.query(UserModel).filter(UserModel.email.ilike(clean_email)).first()
    if not existing_user and invited_phone:
        existing_user = db.query(UserModel).filter(UserModel.phone.ilike(f"%{invited_phone[-10:]}%")).first()

    # Existing-user check: must authenticate BEFORE accepting (never issue a JWT by invite alone)
    if existing_user:
        auth_user, _ = get_auth_context(request, db)
        if not auth_user:
            raise HTTPException(
                status_code=401,
                detail="An account already exists for this email or phone. Please sign in first to accept this invitation."
            )
        if auth_user.id != existing_user.id or (
            invite_type == "email" and (auth_user.email or "").strip().lower() != clean_email
        ):
            raise HTTPException(
                status_code=403,
                detail="Authenticated account does not match the invited account."
            )
        if existing_user.salon_id != salon.id:
            raise HTTPException(
                status_code=400,
                detail="This account is already registered to another salon. Each receptionist can strictly belong to only ONE salon."
            )
        existing_role = (existing_user.role or "").upper()
        if existing_role in ("SALON_MANAGER", "MASTER_ADMIN", "OWNER", "MANAGER", "ADMIN"):
            raise HTTPException(
                status_code=403,
                detail="Manager and administrator accounts cannot be overwritten by a receptionist invitation."
            )
    else:
        if not name or len(name) < 2:
            raise HTTPException(status_code=400, detail="Full name is required")
        if not password or len(password) < 6:
            raise HTTPException(status_code=400, detail="Password must be at least 6 characters")

    # Mandatory OTP verification (zero hardcoded bypasses)
    otp_record = db.query(OTPModel).filter(
        OTPModel.email == clean_email,
        OTPModel.is_used == False,
        OTPModel.expires_at >= datetime.utcnow()
    ).order_by(OTPModel.created_at.desc()).first()

    if not otp_record:
        raise HTTPException(status_code=400, detail="Invalid or expired verification code. Please request a new code.")

    if otp_record.attempts >= 5:
        otp_record.is_used = True
        db.commit()
        raise HTTPException(status_code=400, detail="Maximum verification attempts exceeded. Please request a new code.")

    if not verify_password(otp_code, otp_record.otp_hash):
        otp_record.attempts += 1
        if otp_record.attempts >= 5:
            otp_record.is_used = True
        db.commit()
        remaining = max(0, 5 - otp_record.attempts)
        raise HTTPException(status_code=400, detail=f"Incorrect verification code. {remaining} attempt(s) remaining.")

    # Atomically consume OTP
    otp_consumed = db.query(OTPModel).filter(
        OTPModel.id == otp_record.id,
        OTPModel.is_used == False,
    ).update({"is_used": True}, synchronize_session="fetch")
    if otp_consumed != 1:
        db.rollback()
        raise HTTPException(status_code=400, detail="Verification code has already been used. Please request a new code.")

    # Atomically consume invitation (prevents replay and concurrent acceptance)
    inv_consumed = db.query(InvitationModel).filter(
        InvitationModel.id == invitation.id,
        InvitationModel.is_accepted == False,
        InvitationModel.is_revoked == False,
        InvitationModel.expires_at >= datetime.utcnow(),
    ).update({"is_accepted": True}, synchronize_session="fetch")
    if inv_consumed != 1:
        db.rollback()
        raise HTTPException(status_code=400, detail="Invitation link is invalid, expired, or has already been used")

    target_role = _normalize_invitation_role(getattr(invitation, "role", None))
    is_stylist_invite = target_role == "SALON_STAFF"

    def _find_matching_staff() -> Optional[StaffModel]:
        all_salon_st = db.query(StaffModel).filter(StaffModel.salon_id == salon.id).all()
        for st in all_salon_st:
            if clean_email and (st.email or "").strip().lower() == clean_email:
                return st
        phone_t10 = _phone_tail10(phone or invited_phone)
        if phone_t10:
            for st in all_salon_st:
                if _phone_tail10(st.phone) == phone_t10:
                    return st
        return None

    if existing_user:
        existing_user.role = target_role
        existing_user.branch_id = branch_id
        existing_staff = _find_matching_staff()
        if existing_staff:
            existing_staff.branch_id = branch_id
            if clean_email and not (existing_staff.email or "").strip():
                existing_staff.email = clean_email
            if phone and not (existing_staff.phone or "").strip():
                existing_staff.phone = phone
        elif is_stylist_invite:
            db.add(StaffModel(
                id=f"stf_{uuid.uuid4().hex[:12]}",
                salon_id=salon.id,
                branch_id=branch_id,
                name=existing_user.name,
                email=clean_email,
                phone=phone,
                role="Stylist",
                commission_rate=0.0,
                is_clocked_in=True,
                clocked_in_at=(datetime.utcnow() + timedelta(hours=5, minutes=30)).strftime("%I:%M %p"),
                avatar=(existing_user.name or "S")[0].upper(),
                specialties_json=json.dumps(["Hair Specialist"]),
                status="clocked_in",
            ))
        db.commit()
        db.refresh(existing_user)

        auth_token = create_access_token({
            "sub": existing_user.id,
            "email": existing_user.email,
            "name": existing_user.name,
            "role": target_role,
            "salon_id": salon.id,
            "branch_id": branch_id,
            "tv": int(getattr(existing_user, "token_version", 1) or 1),
        })
        return {
            "success": True,
            "token": auth_token,
            "user": serialize_user_effective(existing_user, db, salon=salon),
            "salon": serialize_salon_for_role(salon, existing_user, db=db, branch_id=branch_id),
            "message": f"Welcome back, {existing_user.name}! Your {'Stylist Self-Billing' if is_stylist_invite else 'Front Desk'} branch access has been updated."
        }

    new_user = UserModel(
        id=f"usr_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        branch_id=branch_id,
        name=name,
        email=clean_email,
        phone=phone,
        role=target_role,
        password_hash=hash_password(password),
        avatar=name[0].upper()
    )
    db.add(new_user)

    existing_staff = _find_matching_staff()
    if not existing_staff:
        new_staff = StaffModel(
            id=f"stf_{uuid.uuid4().hex[:12]}",
            salon_id=salon.id,
            branch_id=branch_id,
            name=name,
            email=clean_email,
            phone=phone,
            role="Stylist" if is_stylist_invite else "Salon Receptionist",
            commission_rate=0.0,
            is_clocked_in=True,
            clocked_in_at=(datetime.utcnow() + timedelta(hours=5, minutes=30)).strftime("%I:%M %p"),
            avatar=name[0].upper(),
            specialties_json=json.dumps(["Hair Specialist"] if is_stylist_invite else ["Front Desk POS", "Guest Management"]),
            status="clocked_in"
        )
        db.add(new_staff)
    else:
        existing_staff.branch_id = branch_id
        if clean_email and not (existing_staff.email or "").strip():
            existing_staff.email = clean_email
        if phone and not (existing_staff.phone or "").strip():
            existing_staff.phone = phone

    db.commit()
    db.refresh(new_user)

    auth_token = create_access_token({
        "sub": new_user.id,
        "email": new_user.email,
        "name": new_user.name,
        "role": target_role,
        "salon_id": salon.id,
        "branch_id": branch_id,
        "tv": int(getattr(new_user, "token_version", 1) or 1),
    })

    return {
        "success": True,
        "token": auth_token,
        "user": serialize_user_effective(new_user, db, salon=salon),
        "salon": serialize_salon_for_role(salon, new_user, db=db, branch_id=branch_id),
        "message": f"Welcome to {salon.name}! Your {'Stylist' if is_stylist_invite else 'Front Desk'} account is ready."
    }


# ============================================================================
# Subscription & 7-Day Free Trial Management (Combined Web + App Packages)
# ============================================================================
@router.get("/subscription/plans", tags=["Subscription"])
def get_subscription_plans():
    """Public catalog of combined Website + Mobile App packages for landing, web & app."""
    return get_public_plans_catalog()


@router.get("/subscription/status", tags=["Subscription"])
def get_subscription_status(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
):
    """Returns server-authoritative trial countdown and effective combined-package entitlements."""
    user, salon = context
    now = _utc_now()
    ent = resolve_salon_entitlements(salon, user=user, now=now)
    gating_enabled = is_subscription_gating_enabled()
    override = bool(ent.get("fullAccessOverride"))
    trial_active = True if override else salon.is_trial_active(now=now)
    effective_end = salon.effective_trial_ends_at()
    raw_status = (salon.subscription_status or "trial").strip().lower()
    if override or (not gating_enabled and raw_status != "suspended"):
        effective_status = "active"
        upgrade_eligible = False
    else:
        effective_status = "expired" if (raw_status == "trial" and not trial_active) else raw_status
        upgrade_eligible = raw_status != "active" or ent["plan"] != "enterprise"

    return {
        "status": effective_status,
        "plan": "enterprise" if override else (salon.subscription_plan or "free_trial"),
        "effectivePlan": ent["plan"],
        "planName": ent["planName"],
        "fullAccessOverride": override,
        "isTrialPreview": bool(ent.get("isTrialPreview")),
        "isTrialActive": trial_active,
        "trialDaysLeft": 0 if override else salon.trial_days_left(now=now),
        "trialStartedAt": salon.trial_started_at.isoformat() if salon.trial_started_at else None,
        "trialEndsAt": effective_end.isoformat() if effective_end else None,
        "upgradeEligible": upgrade_eligible,
        "subscriptionGatingEnabled": gating_enabled,
        "razorpayConfigured": razorpay_service.is_configured,
        "conciergeWhatsapp": os.getenv("PLATFORM_WHATSAPP_NUMBER", ""),
        "conciergeUpiId": os.getenv("PLATFORM_UPI_ID", ""),
        "limits": ent["limits"],
        "addons": ent.get("addons", []),
        "entitlements": ent,
        "features": compute_salon_feature_flags(salon, now=now, user=user),
    }


@router.post("/subscription/upgrade", tags=["Subscription"])
def upgrade_subscription(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_master_admin),
    db: Session = Depends(get_db)
):
    """Master-Admin only manual override to activate a salon subscription."""
    _, default_salon = context
    target_salon_id = payload.get("salonId") or default_salon.id
    salon = db.query(SalonModel).filter(SalonModel.id == target_salon_id).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon not found")
    plan = normalize_plan_id(payload.get("plan") or "growth")
    salon.subscription_status = "active"
    salon.subscription_plan = plan
    salon.trial_ends_at = None
    db.commit()
    db.refresh(salon)
    return {
        "success": True,
        "message": f"Successfully activated {PLANS[plan]['name']} subscription for {salon.name}!",
        "salon": salon.to_dict()
    }


@router.post("/subscription/create-order", tags=["Subscription"])
def create_subscription_order(
    payload: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(require_salon_manager)
):
    """
    Creates a Razorpay checkout order strictly for Ruvexi combined Web + App subscriptions.
    (Starter: ₹1,799/mo, Growth: ₹5,999/mo, Enterprise: ₹12,999/mo; annual up to -20%).
    """
    user, salon = context
    plan = normalize_plan_id(payload.get("plan", "growth"))
    billing_cycle = "annual" if str(payload.get("billingCycle") or payload.get("billing_cycle") or "monthly").strip().lower() in ("annual", "yearly") else "monthly"

    order_result = razorpay_service.create_subscription_order(
        salon_id=salon.id,
        salon_name=salon.name,
        plan=plan,
        manager_email=user.email,
        billing_cycle=billing_cycle,
    )

    if not order_result.get("success"):
        status_code = 503 if not order_result.get("is_live", False) else 500
        raise HTTPException(
            status_code=status_code,
            detail=f"Unable to initialize Razorpay subscription order: {order_result.get('error')}"
        )

    return {
        "success": True,
        "order_id": order_result["order_id"],
        "amount": order_result["amount"],
        "currency": "INR",
        "key_id": order_result["key_id"],
        "plan": plan,
        "billingCycle": billing_cycle,
        "salon_name": salon.name,
        "manager_name": user.name,
        "manager_email": user.email,
        "manager_phone": user.phone or "",
        "is_live": order_result.get("is_live", False),
        "notice": order_result.get("notice")
    }


@router.post("/subscription/verify-payment", tags=["Subscription"])
def verify_subscription_payment(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db)
):
    """
    Verifies Razorpay HMAC signature for Ruvexi platform subscription and activates paid plan.
    """
    _, salon = context
    order_id = str(payload.get("razorpay_order_id", "")).strip()
    payment_id = str(payload.get("razorpay_payment_id", "")).strip()
    signature = str(payload.get("razorpay_signature", "")).strip()
    raw_plan = str(payload.get("plan", "growth")).strip().lower()
    billing_cycle = "annual" if str(payload.get("billingCycle") or payload.get("billing_cycle") or "monthly").strip().lower() in ("annual", "yearly") else "monthly"

    if not order_id or not payment_id or not signature:
        raise HTTPException(status_code=400, detail="Missing razorpay_order_id, razorpay_payment_id, or razorpay_signature")
    if raw_plan not in ("starter", "growth", "pro", "enterprise"):
        raise HTTPException(status_code=400, detail="Invalid subscription plan. Allowed: 'starter', 'growth' (or legacy 'pro'), 'enterprise'.")
    plan = normalize_plan_id(raw_plan)

    is_valid = razorpay_service.verify_payment_signature(order_id, payment_id, signature)
    if not is_valid:
        raise HTTPException(status_code=400, detail="Invalid Razorpay subscription payment signature")

    if razorpay_service.is_configured and razorpay_service.client:
        gw_data = razorpay_service.fetch_payment_and_order(order_id, payment_id)
        if not gw_data:
            raise HTTPException(status_code=400, detail="Unable to verify subscription payment with Razorpay gateway.")
        gw_payment = gw_data.get("payment") or {}
        gw_order = gw_data.get("order") or {}
        if str(gw_payment.get("order_id") or "") != order_id:
            raise HTTPException(status_code=400, detail="Payment does not belong to the specified Razorpay order.")
        if str(gw_payment.get("status") or "").lower() != "captured":
            raise HTTPException(status_code=400, detail="Razorpay subscription payment is not captured.")
        if str(gw_payment.get("currency") or "").upper() != "INR":
            raise HTTPException(status_code=400, detail="Invalid subscription payment currency; expected INR.")
        expected_paise = int(round(razorpay_service.get_plan_price(plan, billing_cycle=billing_cycle) * 100))
        if int(gw_payment.get("amount") or 0) != expected_paise:
            raise HTTPException(status_code=400, detail="Razorpay subscription amount does not match selected plan price.")
        gw_notes = gw_order.get("notes") or gw_payment.get("notes") or {}
        if str(gw_notes.get("salon_id") or "") != salon.id:
            raise HTTPException(status_code=403, detail="Razorpay subscription order does not belong to this salon.")
        if gw_notes.get("plan") and normalize_plan_id(gw_notes.get("plan")) != plan:
            raise HTTPException(status_code=400, detail="Razorpay subscription order plan mismatch.")
        if gw_notes.get("type") and str(gw_notes.get("type")) != "Ruvexi_platform_subscription":
            raise HTTPException(status_code=400, detail="Invalid Razorpay order type for subscription activation.")
    elif _IS_PRODUCTION:
        raise HTTPException(status_code=503, detail="Razorpay subscription verification gateway is not configured.")

    salon.subscription_status = "active"
    salon.subscription_plan = plan
    salon.trial_ends_at = None
    db.commit()
    db.refresh(salon)

    return {
        "success": True,
        "message": f"Ruvexi {PLANS[plan]['name']} subscription activated successfully!",
        "payment_id": payment_id,
        "salon": salon.to_dict()
    }


# ============================================================================
# Salon Profile & Business Settings (Manager Only)
# ============================================================================
@router.get("/salon", tags=["Salon"])
def get_salon(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    return serialize_salon_for_role(salon, user, db=db)


@router.put("/salon", tags=["Salon"])
def update_salon(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    user, salon = context

    # Enforce 7-day trial restriction on GSTIN / tax customization when gating is enabled
    is_paid = (
        not is_subscription_gating_enabled()
        or (salon.subscription_status or "").strip().lower() == "active"
        or is_master_admin_user(user)
        or has_full_access_override(salon=salon, user=user)
    )
    if not is_paid and ("gstin" in data or "autoGst" in data):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="GSTIN and tax customization is locked during the 7-day trial. Upgrade to Starter or Growth."
        )

    if "name" in data:
        new_name = _assert_unique_salon_name(db, str(data["name"] or ""), exclude_salon_id=salon.id)
        if not new_name:
            raise HTTPException(status_code=400, detail="Salon name cannot be empty.")
        salon.name = new_name
    if "branch" in data: salon.branch = data["branch"]
    if "city" in data: salon.city = data["city"]
    if "currency" in data: salon.currency = data["currency"]
    if "chairs" in data: salon.chairs = int(data["chairs"])
    if "category" in data: salon.category = data["category"]
    if "gstin" in data: salon.gstin = data["gstin"]
    if "autoGst" in data: salon.auto_gst = bool(data["autoGst"])
    if "phone" in data: salon.phone = data["phone"]
    if "email" in data: salon.email = data["email"]
    if "address" in data: salon.address = data["address"]
    if "timing" in data: salon.timing = data["timing"]
    if "billingMode" in data or "billing_mode" in data:
        raw_mode = data.get("billingMode") if "billingMode" in data else data.get("billing_mode")
        next_mode = normalize_billing_mode(raw_mode)
        if next_mode != normalize_billing_mode(salon.billing_mode) and is_subscription_gating_enabled() and not has_full_access_override(salon=salon, user=user):
            enforce_feature_or_403(salon, "dual_billing_modes", user=user, now=_utc_now())
        salon.billing_mode = next_mode
    if "latitude" in data or "longitude" in data:
        lat_val, lng_val = parse_lat_lng(data.get("latitude"), data.get("longitude"), required=False)
        salon.latitude = lat_val
        salon.longitude = lng_val
    if "geofenceRadiusMeters" in data or "geofence_radius_meters" in data:
        raw_rad = data.get("geofenceRadiusMeters") if "geofenceRadiusMeters" in data else data.get("geofence_radius_meters")
        salon.geofence_radius_meters = parse_radius_meters(raw_rad, default=DEFAULT_GEOFENCE_RADIUS_METERS)
    if "geofenceEnabled" in data or "geofence_enabled" in data:
        raw_ge = data.get("geofenceEnabled") if "geofenceEnabled" in data else data.get("geofence_enabled")
        salon.geofence_enabled = bool(raw_ge)
    if "logoUrl" in data:
        raw_logo = str(data["logoUrl"] or "")
        if raw_logo.startswith("data:") and len(raw_logo) > 4_200_000:
            raise HTTPException(status_code=413, detail="Salon logo exceeds 2MB maximum size.")
        salon.logo_url = data["logoUrl"] or "/logo.png"
        salon.logo = data["logoUrl"] or "/logo.png"
    elif "logo" in data:
        raw_logo = str(data["logo"] or "")
        if raw_logo.startswith("data:") and len(raw_logo) > 4_200_000:
            raise HTTPException(status_code=413, detail="Salon logo exceeds 2MB maximum size.")
        salon.logo = data["logo"] or "/logo.png"
        salon.logo_url = data["logo"] or "/logo.png"
    if "tagline" in data: salon.tagline = str(data["tagline"] or "")
    if "bannerPreset" in data: salon.banner_preset = str(data["bannerPreset"] or "blurple-nitro")
    if "bannerUrl" in data:
        raw_banner = str(data["bannerUrl"] or "")
        if raw_banner.startswith("data:") and len(raw_banner) > 8_400_000:
            raise HTTPException(status_code=413, detail="Salon banner exceeds 5MB maximum size.")
        salon.banner_url = data["bannerUrl"] or None
    if "bannerGradient" in data: salon.banner_gradient = data["bannerGradient"] or None
    if "accentColor" in data: salon.accent_color = str(data["accentColor"] or "#FACC15")
    if "upiId" in data:
        raw_upi = str(data["upiId"] or "").strip()
        salon.upi_id = raw_upi or None
        salon.upi_enabled = bool(raw_upi)
    if "upiPayeeName" in data:
        salon.upi_payee_name = str(data["upiPayeeName"] or "").strip() or salon.name
    if "bankAccountName" in data:
        salon.bank_account_name = data["bankAccountName"]
    if "bankAccountNumber" in data:
        salon.bank_account_number = data["bankAccountNumber"]
    if "bankIfsc" in data:
        salon.bank_ifsc = data["bankIfsc"]
    if "bankName" in data:
        salon.bank_name = data["bankName"]

    # Keep the salon's primary/main branch in sync with onboarding & salon profile updates
    main_branch = db.query(BranchModel).filter(
        BranchModel.salon_id == salon.id
    ).order_by(BranchModel.created_at.asc()).first()
    if main_branch:
        if "branch" in data and str(data["branch"] or "").strip():
            main_branch.name = str(data["branch"]).strip()
        if "city" in data:
            main_branch.city = str(data["city"] or "").strip()
        if "address" in data:
            main_branch.address = str(data["address"] or "").strip()
        if "phone" in data:
            main_branch.phone = str(data["phone"] or "").strip()
        if "email" in data:
            main_branch.email = str(data["email"] or "").strip()
        if "chairs" in data:
            main_branch.chairs = int(data["chairs"])
        if ("latitude" in data or "longitude" in data) and main_branch.latitude is None and main_branch.longitude is None:
            main_branch.latitude = salon.latitude
            main_branch.longitude = salon.longitude

    db.commit()
    db.refresh(salon)
    return salon.to_dict()


# ============================================================================
# Branch Management (Manager Only)
# ============================================================================
@router.get("/branches", tags=["Branches"])
def get_branches(
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    raw_role = (user.role or "").upper()
    is_admin = is_master_admin_user(user) or raw_role in ("OWNER", "MANAGER", "ADMIN", "SALON_MANAGER")

    # If the user is non-manager (receptionist or staff), lock output strictly to their assigned branch
    def _serialize_branch(b: BranchModel) -> Dict[str, Any]:
        bd = b.to_dict()
        bd["effectiveBillingMode"] = normalize_billing_mode(b.billing_mode or salon.billing_mode)
        return bd

    if not is_admin:
        assigned_branch_id = resolve_user_branch_id(user, salon.id, db)

        if assigned_branch_id:
            branches = db.query(BranchModel).filter(
                BranchModel.salon_id == salon.id,
                (BranchModel.id == assigned_branch_id) | (BranchModel.name.ilike(assigned_branch_id))
            ).all()
            if branches:
                return [_serialize_branch(b) for b in branches]

        first_branch = db.query(BranchModel).filter(
            BranchModel.salon_id == salon.id
        ).order_by(BranchModel.created_at.asc()).first()
        if first_branch:
            return [_serialize_branch(first_branch)]

    branches = db.query(BranchModel).filter(BranchModel.salon_id == salon.id).all()
    if not branches:
        default_branch = BranchModel(
            salon_id=salon.id,
            name=salon.branch or "Main Branch",
            address=salon.address or "",
            city=salon.city or "",
            phone=salon.phone or "",
            email=salon.email or "",
            chairs=salon.chairs or 6,
            is_active=True
        )
        db.add(default_branch)
        db.commit()
        db.refresh(default_branch)
        branches = [default_branch]
    return [_serialize_branch(b) for b in branches]


@router.post("/branches", tags=["Branches"])
def create_branch(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_paid_manager),
    db: Session = Depends(get_db)
):
    user, salon = context
    if resolve_user_branch_id(user, salon.id, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Branch-scoped managers cannot create new branches.",
        )

    existing_branch_count = db.query(BranchModel).filter(BranchModel.salon_id == salon.id).count()
    enforce_plan_limit_or_403(salon, user, "maxBranches", existing_branch_count, now=_utc_now())

    branch_code = (data.get("code") or "").strip().upper()
    if not branch_code:
        branch_code = f"BR_{uuid.uuid4().hex[:4].upper()}"

    branch = BranchModel(
        salon_id=salon.id,
        name=data.get("name", "New Branch Studio"),
        code=branch_code,
        address=data.get("address", ""),
        city=data.get("city", ""),
        phone=data.get("phone", ""),
        email=data.get("email", ""),
        chairs=int(data.get("chairs") or 6),
        is_active=bool(data.get("isActive", True))
    )
    # Per-branch UPI (optional)
    raw_branch_upi = str(data.get("upiId") or "").strip()
    if raw_branch_upi:
        if not UPI_VPA_REGEX.match(raw_branch_upi):
            raise HTTPException(status_code=422, detail="Invalid UPI ID format for branch. Use format username@bank (e.g., mybranch@okhdfcbank).")
        branch.upi_id = raw_branch_upi
        branch.upi_enabled = True
    branch.upi_payee_name = str(data.get("upiPayeeName") or "").strip() or None
    # Optional per-branch billing mode override
    raw_bm = data.get("billingMode") if "billingMode" in data else data.get("billing_mode")
    if raw_bm is not None:
        branch.billing_mode = normalize_branch_billing_mode(raw_bm)
    if "latitude" in data or "longitude" in data:
        b_lat, b_lng = parse_lat_lng(data.get("latitude"), data.get("longitude"), required=False)
        branch.latitude = b_lat
        branch.longitude = b_lng
    if "geofenceRadiusMeters" in data or "geofence_radius_meters" in data:
        raw_rad = data.get("geofenceRadiusMeters") if "geofenceRadiusMeters" in data else data.get("geofence_radius_meters")
        branch.geofence_radius_meters = None if (raw_rad is None or str(raw_rad).strip() == "") else parse_radius_meters(raw_rad)
    if "geofenceEnabled" in data or "geofence_enabled" in data:
        raw_ge = data.get("geofenceEnabled") if "geofenceEnabled" in data else data.get("geofence_enabled")
        branch.geofence_enabled = None if raw_ge is None else bool(raw_ge)
    db.add(branch)
    db.commit()
    db.refresh(branch)
    res_b = branch.to_dict()
    res_b["effectiveBillingMode"] = normalize_billing_mode(branch.billing_mode or salon.billing_mode)
    return res_b


@router.put("/branches/{branch_id}", tags=["Branches"])
def update_branch(
    branch_id: str,
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_paid_manager),
    db: Session = Depends(get_db)
):
    user, salon = context
    assert_record_branch_access(user, salon.id, branch_id, db)
    branch = db.query(BranchModel).filter(
        BranchModel.id == branch_id,
        BranchModel.salon_id == salon.id
    ).first()
    if not branch:
        raise HTTPException(status_code=404, detail="Branch not found")

    for k, v in data.items():
        if k == "name": branch.name = v
        elif k == "address": branch.address = v
        elif k == "city": branch.city = v
        elif k == "phone": branch.phone = v
        elif k == "email": branch.email = v
        elif k == "chairs": branch.chairs = int(v)
        elif k == "isActive": branch.is_active = bool(v)
        elif k == "upiId":
            raw_branch_upi = str(v or "").strip()
            if raw_branch_upi:
                if not UPI_VPA_REGEX.match(raw_branch_upi):
                    raise HTTPException(status_code=422, detail="Invalid UPI ID format for branch. Use format username@bank (e.g., mybranch@okhdfcbank).")
                branch.upi_id = raw_branch_upi
                branch.upi_enabled = True
            else:
                branch.upi_id = None
                branch.upi_enabled = False
        elif k == "upiPayeeName": branch.upi_payee_name = str(v or "").strip() or None
        elif k == "upiEnabled":
            if bool(v) and not branch.upi_id:
                raise HTTPException(status_code=400, detail="Cannot enable UPI for branch without configuring a valid UPI ID.")
            branch.upi_enabled = bool(v)
        elif k in ("billingMode", "billing_mode"):
            branch.billing_mode = normalize_branch_billing_mode(v)
        elif k in ("geofenceRadiusMeters", "geofence_radius_meters"):
            branch.geofence_radius_meters = None if (v is None or str(v).strip() == "") else parse_radius_meters(v)
        elif k in ("geofenceEnabled", "geofence_enabled"):
            branch.geofence_enabled = None if v is None else bool(v)

    if "latitude" in data or "longitude" in data:
        b_lat, b_lng = parse_lat_lng(data.get("latitude"), data.get("longitude"), required=False)
        branch.latitude = b_lat
        branch.longitude = b_lng

    db.commit()
    db.refresh(branch)
    res_b = branch.to_dict()
    res_b["effectiveBillingMode"] = normalize_billing_mode(branch.billing_mode or salon.billing_mode)
    return res_b


@router.delete("/branches/{branch_id}", tags=["Branches"])
def delete_branch(
    branch_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_paid_manager),
    db: Session = Depends(get_db)
):
    user, salon = context
    assert_record_branch_access(user, salon.id, branch_id, db)
    branch = db.query(BranchModel).filter(
        BranchModel.id == branch_id,
        BranchModel.salon_id == salon.id
    ).first()
    if branch:
        db.delete(branch)
        db.commit()
    return {"success": True, "id": branch_id}


# ============================================================================
# Customers CRUD (Operational: Receptionist & Manager)
# ============================================================================
@router.get("/customers", tags=["Customers"])
def get_customers(
    branch_id: Optional[str] = Query(None),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    customers = (
        db.query(CustomerModel)
        .filter(CustomerModel.salon_id == salon.id)
        .order_by(CustomerModel.id.desc())
        .all()
    )
    customers = filter_branch_scoped_records(customers, effective_branch_id)
    customers = filter_out_staff_customers(db, salon.id, customers)
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=effective_branch_id)
        owned_cids, owned_phones = _build_staff_customer_ownership_sets(
            db, salon.id, effective_branch_id, linked_st, user
        )
        customers = [
            c for c in customers
            if _is_customer_owned_by_staff(c, linked_st, owned_cids, owned_phones)
        ]
    return [c.to_dict() for c in customers]


@router.post("/customers", tags=["Customers"])
def create_customer(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    effective_branch_id = resolve_write_branch_id(
        user, salon.id, data.get("branchId") or data.get("branch_id"), db, fallback=""
    )
    linked_staff = (
        resolve_linked_staff_record(db, user, salon.id, branch_id=effective_branch_id)
        if is_staff_user(user)
        else None
    )
    if is_staff_user(user) and not linked_staff:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your staff profile is not linked to this branch.",
        )
    phone_input = str(data.get("phone", "")).strip()
    digits = "".join(filter(str.isdigit, phone_input))
    email_input = str(data.get("email") or "").strip()

    if is_team_member_contact(
        db,
        salon.id,
        name=data.get("name"),
        phone=phone_input,
        email=email_input,
        match_full_name_without_conflict=False,
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This contact belongs to a salon staff member or team user and cannot be added to Customers.",
        )

    # Duplicate detection by canonical phone number in this salon (handles spaces/dashes/+91 variants)
    existing = _find_salon_customer_by_phone(db, salon.id, phone_input)
    if existing:
        assert_record_branch_access(user, salon.id, existing.branch_id, db)
        if is_staff_user(user):
            owned_cids, owned_phones = _build_staff_customer_ownership_sets(
                db, salon.id, effective_branch_id, linked_staff, user
            )
            if not _is_customer_owned_by_staff(existing, linked_staff, owned_cids, owned_phones):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This client is assigned to another stylist in your branch.",
                )
        if data.get("updateExisting") or data.get("merge"):
            if data.get("name") and not _is_placeholder_customer_name(data.get("name")):
                existing.name = str(data["name"]).strip()
            if phone_input and not (existing.phone or "").strip():
                existing.phone = phone_input
            if data.get("email"): existing.email = data["email"]
            if data.get("gender"): existing.gender = str(data["gender"]).capitalize()
            if data.get("birthday") or data.get("dob") or data.get("dateOfBirth"):
                existing.birthday = str(data.get("birthday") or data.get("dob") or data.get("dateOfBirth") or "").strip()
            if data.get("notes"): existing.notes = data["notes"]
            if data.get("allergies"): existing.allergies = data["allergies"]
            if data.get("formulaNotes"): existing.formula_notes = data["formulaNotes"]
            if effective_branch_id and not (existing.branch_id or "").strip():
                existing.branch_id = effective_branch_id
            db.commit()
            db.refresh(existing)
            return existing.to_dict()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A customer with phone {phone_input} already exists in your salon ({existing.name})."
        )

    tags = data.get("tags") or ["Client"]
    loy_cfg = get_loyalty_config_row(db, salon.id)
    default_pts = (
        max(0, int(loy_cfg.welcome_bonus_points))
        if (loy_cfg is not None and loy_cfg.is_enabled and loy_cfg.welcome_bonus_points is not None)
        else (0 if (loy_cfg is not None and not loy_cfg.is_enabled) else 50)
    )
    if is_manager_or_admin(user):
        init_pts = max(0, int(data["loyaltyPoints"])) if "loyaltyPoints" in data and data.get("loyaltyPoints") is not None else int(default_pts)
        init_visits = max(0, int(data.get("totalVisits") or data.get("visitsCount") or 0))
        init_spend = max(0.0, float(data.get("totalSpend") or data.get("totalSpent") or 0.0))
    else:
        init_pts = int(default_pts)
        init_visits = 0
        init_spend = 0.0
    customer = CustomerModel(
        id=f"cst_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        branch_id=effective_branch_id or "",
        name=data.get("name", "New Client"),
        phone=phone_input,
        email=data.get("email", ""),
        gender=str(data.get("gender") or "Female").capitalize(),
        birthday=str(data.get("birthday") or data.get("dob") or data.get("dateOfBirth") or "").strip(),
        total_visits=init_visits,
        visits_count=init_visits,
        total_spend=init_spend,
        total_spent=init_spend,
        loyalty_points=init_pts,
        loyalty_lifetime_points=init_pts,
        last_visit_date=data.get("lastVisitDate") or datetime.utcnow().strftime("%Y-%m-%d"),
        tags_json=json.dumps(tags),
        notes=data.get("notes", ""),
        last_service=data.get("lastService", ""),
        preferred_staff=(
            (data.get("preferredStaff") or (linked_staff.name if linked_staff else ""))
            if is_staff_user(user)
            else data.get("preferredStaff", "")
        ),
        assigned_staff_id=(
            linked_staff.id if (is_staff_user(user) and linked_staff) else str(data.get("assignedStaffId") or "")
        ),
        vip_tier=data.get("vipTier", "Silver Member"),
        formula_notes=data.get("formulaNotes", ""),
        patch_test_status=data.get("patchTestStatus", "Verified Safe"),
        patch_test_date=data.get("patchTestDate", ""),
        allergies=data.get("allergies", "None Reported"),
        rebooking_cadence_days=int(data.get("rebookingCadenceDays") or 28),
    )
    ensure_customer_loyalty_card_number(db, customer)
    db.add(customer)
    db.flush()
    if init_pts > 0:
        record_loyalty_transaction(
            db,
            salon_id=salon.id,
            branch_id=effective_branch_id or "",
            customer=customer,
            txn_type="bonus",
            points_delta=init_pts,
            description="Welcome loyalty bonus points",
            performed_by_user_id=user.id,
            performed_by_name=user.name,
        )
    db.commit()
    db.refresh(customer)
    return customer.to_dict()


@router.get("/customers/export", tags=["Customers"])
def export_customers(
    branch_id: Optional[str] = Query(None),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """Exports salon client profiles as CSV format for reporting or backup (branch-scoped when applicable)."""
    import io
    import csv
    from fastapi.responses import Response

    user, salon = context
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    customers = db.query(CustomerModel).filter(CustomerModel.salon_id == salon.id).all()
    customers = filter_branch_scoped_records(customers, effective_branch_id)
    customers = filter_out_staff_customers(db, salon.id, customers)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["ID", "Name", "Phone", "Email", "Gender", "TotalVisits", "TotalSpend", "LoyaltyPoints", "VIPTier", "Allergies", "Notes", "LastVisitDate"])
    for c in customers:
        writer.writerow([
            c.id, c.name, c.phone, c.email, c.gender, c.total_visits, c.total_spend, c.loyalty_points, c.vip_tier, c.allergies, c.notes, c.last_visit_date
        ])

    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=customers_{salon.slug}.csv"}
    )


@router.post("/customers/import", tags=["Customers"])
def import_customers(
    payload: Any = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """Bulk imports client profiles with phone duplicate detection and optional merge strategy."""
    user, salon = context
    if is_staff_user(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Staff accounts cannot bulk import client lists.",
        )
    duplicate_strategy = "skip"
    req_branch_id = None
    if isinstance(payload, list):
        clients_list = payload
    elif isinstance(payload, dict):
        clients_list = payload.get("customers", [])
        duplicate_strategy = payload.get("duplicateStrategy", "skip").lower()
        req_branch_id = payload.get("branchId") or payload.get("branch_id")
    else:
        clients_list = []

    effective_branch_id = resolve_write_branch_id(user, salon.id, req_branch_id, db, fallback="")

    if len(clients_list) > 1000:
        raise HTTPException(status_code=400, detail="Maximum 1,000 clients per import batch.")

    imported_count = 0
    updated_count = 0
    skipped_count = 0
    team_identities = collect_team_identities(db, salon.id)
    existing_by_phone: Dict[str, CustomerModel] = {}
    for c_row in db.query(CustomerModel).filter(CustomerModel.salon_id == salon.id).all():
        p_key = normalize_contact_phone(c_row.phone)
        if p_key and p_key not in existing_by_phone:
            existing_by_phone[p_key] = c_row

    for itm in clients_list:
        raw_phone = str(itm.get("phone", "")).strip()
        phone_normalized = normalize_contact_phone(raw_phone)
        if not raw_phone or not phone_normalized or len(phone_normalized) < 10:
            skipped_count += 1
            continue

        name = str(itm.get("name") or "Valued Client").strip()
        if name.islower():
            name = name.title()

        if matches_team_identity(
            name=name,
            phone=raw_phone,
            email=itm.get("email"),
            notes=itm.get("notes"),
            team=team_identities,
        ):
            skipped_count += 1
            continue

        existing = existing_by_phone.get(phone_normalized)

        if existing:
            if duplicate_strategy == "merge":
                assigned_branch = resolve_user_branch_id(user, salon.id, db)
                if assigned_branch and (existing.branch_id or "").strip() != assigned_branch:
                    skipped_count += 1
                    continue
                if itm.get("email") and not existing.email:
                    existing.email = str(itm.get("email")).strip()
                if itm.get("gender") and (not existing.gender or existing.gender == "unisex"):
                    existing.gender = str(itm.get("gender")).lower()
                if itm.get("totalVisits"):
                    existing.total_visits = max(int(existing.total_visits or 1), int(itm.get("totalVisits") or 1))
                if itm.get("totalSpend"):
                    existing.total_spend = max(float(existing.total_spend or 0.0), float(itm.get("totalSpend") or 0.0))
                if itm.get("notes") and str(itm.get("notes")) not in (existing.notes or ""):
                    existing.notes = f"{existing.notes or ''}; {str(itm.get('notes'))}".strip("; ")
                if itm.get("formulaNotes") and not existing.formula_notes:
                    existing.formula_notes = str(itm.get("formulaNotes"))
                if itm.get("allergies") and not existing.allergies:
                    existing.allergies = str(itm.get("allergies"))
                updated_count += 1
            else:
                skipped_count += 1
            continue

        cst = CustomerModel(
            id=f"cst_{uuid.uuid4().hex[:12]}",
            salon_id=salon.id,
            branch_id=effective_branch_id,
            name=name,
            phone=raw_phone if len(raw_phone) <= 15 else phone_normalized,
            email=str(itm.get("email") or "").strip(),
            gender=str(itm.get("gender") or "female").lower(),
            vip_tier=str(itm.get("vipTier") or "Silver Regular"),
            total_visits=int(itm.get("totalVisits") or 1),
            total_spend=float(itm.get("totalSpend") or 0.0),
            notes=str(itm.get("notes") or "Imported via bulk CRM upload"),
            allergies=str(itm.get("allergies") or "None Reported"),
            formula_notes=str(itm.get("formulaNotes") or ""),
        )
        db.add(cst)
        existing_by_phone[phone_normalized] = cst
        imported_count += 1

    db.commit()
    return {
        "success": True,
        "imported": imported_count,
        "updated": updated_count,
        "skippedDuplicates": skipped_count,
        "totalProcessed": len(clients_list)
    }



@router.get("/customers/{customer_id}", tags=["Customers"])
def get_customer_by_id(
    customer_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    customer = db.query(CustomerModel).filter(
        CustomerModel.id == customer_id,
        CustomerModel.salon_id == salon.id
    ).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")
    assert_record_branch_access(user, salon.id, customer.branch_id, db)
    if is_staff_user(user):
        eff_b = resolve_user_branch_id(user, salon.id, db)
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=eff_b)
        owned_cids, owned_phones = _build_staff_customer_ownership_sets(
            db, salon.id, eff_b, linked_st, user
        )
        if not _is_customer_owned_by_staff(customer, linked_st, owned_cids, owned_phones):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access restricted: you can only view your own clients.",
            )
    return customer.to_dict()


@router.put("/customers/{customer_id}", tags=["Customers"])
def update_customer(
    customer_id: str,
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    customer = db.query(CustomerModel).filter(
        CustomerModel.id == customer_id,
        CustomerModel.salon_id == salon.id
    ).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")

    assert_record_branch_access(user, salon.id, customer.branch_id, db)
    if is_staff_user(user):
        eff_b = resolve_user_branch_id(user, salon.id, db)
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=eff_b)
        owned_cids, owned_phones = _build_staff_customer_ownership_sets(
            db, salon.id, eff_b, linked_st, user
        )
        if not _is_customer_owned_by_staff(customer, linked_st, owned_cids, owned_phones):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access restricted: you can only update your own clients.",
            )

    if "walletBalance" in data or "wallet_balance" in data:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Direct wallet balance modification is not permitted."
        )

    if "branchId" in data or "branch_id" in data:
        if not is_manager_or_admin(user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Receptionists cannot reassign customer branches."
            )
        resolved_b = resolve_authorized_branch_id(
            user, salon.id, data.get("branchId") or data.get("branch_id"), db
        )
        customer.branch_id = resolved_b or ""

    if "phone" in data and str(data.get("phone") or "").strip():
        next_phone = str(data.get("phone") or "").strip()
        if normalize_contact_phone(next_phone):
            dup_phone_cust = _find_salon_customer_by_phone(db, salon.id, next_phone)
            if dup_phone_cust and dup_phone_cust.id != customer.id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"A customer with phone {next_phone} already exists in your salon ({dup_phone_cust.name}).",
                )

    for k, v in data.items():
        if k == "name":
            cleaned = str(v or "").strip()
            if cleaned:
                customer.name = cleaned
        elif k == "phone":
            cleaned = str(v or "").strip()
            if cleaned:
                customer.phone = cleaned
        elif k == "email":
            customer.email = str(v or "").strip()
        elif k == "gender":
            customer.gender = str(v or "").strip()
        elif k == "notes":
            customer.notes = str(v or "")
        elif k == "formulaNotes":
            customer.formula_notes = str(v or "")
        elif k == "preferredStaff":
            customer.preferred_staff = str(v or "").strip()
        elif k == "vipTier":
            if is_manager_or_admin(user):
                customer.vip_tier = str(v or "").strip() or "Standard"
        elif k == "tags": customer.tags_json = json.dumps(v)
        elif k in ("totalSpend", "totalSpent"):
            if is_manager_or_admin(user):
                val_f = max(0.0, float(v))
                customer.total_spend = val_f
                customer.total_spent = val_f
        elif k in ("totalVisits", "visitsCount"):
            if is_manager_or_admin(user):
                val_i = max(0, int(v))
                customer.total_visits = val_i
                customer.visits_count = val_i
        elif k == "loyaltyPoints":
            if is_manager_or_admin(user):
                customer.loyalty_points = max(0, int(v))
        elif k == "lastVisitDate": customer.last_visit_date = str(v)
        elif k == "allergies": customer.allergies = str(v)
        elif k == "patchTestStatus": customer.patch_test_status = str(v)
        elif k == "patchTestDate": customer.patch_test_date = str(v)
        elif k == "rebookingCadenceDays": customer.rebooking_cadence_days = int(v or 28)
        elif k in ("birthday", "dateOfBirth", "dob"):
            customer.birthday = str(v or "").strip()
        elif k == "lastService": customer.last_service = str(v)

    db.commit()
    db.refresh(customer)
    return customer.to_dict()


@router.post("/customers/{customer_id}/wallet", tags=["Customers"])
def topup_customer_wallet(
    customer_id: str,
    request: Request,
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """Adds prepaid credit / top-up to customer wallet balance (Manager only, idempotent & atomic)."""
    user, salon = context
    customer = apply_for_update(
        db.query(CustomerModel).filter(
            CustomerModel.id == customer_id,
            CustomerModel.salon_id == salon.id
        ),
        db,
    ).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")

    assert_record_branch_access(user, salon.id, customer.branch_id, db)

    amount_dec = quantize_money(to_decimal(data.get("amount"), "0.00"))
    if amount_dec <= Decimal("0.00"):
        raise HTTPException(status_code=400, detail="Top-up amount must be greater than zero.")

    idempotency_key = (
        request.headers.get("Idempotency-Key") or data.get("idempotencyKey") or ""
    ).strip() or None

    if idempotency_key:
        existing_txn = db.query(WalletTransactionModel).filter(
            WalletTransactionModel.salon_id == salon.id,
            WalletTransactionModel.idempotency_key == idempotency_key,
        ).first()
        if existing_txn:
            return {
                "success": True,
                "idempotentReplay": True,
                "message": f"Wallet top-up already processed for idempotency key '{idempotency_key}'.",
                "customer": customer.to_dict(),
                "transaction": existing_txn.to_dict(),
            }

    bal_before = quantize_money(to_decimal(customer.wallet_balance, "0.00"))
    bal_after = quantize_money(bal_before + amount_dec)

    db.query(CustomerModel).filter(
        CustomerModel.id == customer.id,
        CustomerModel.salon_id == salon.id,
    ).update(
        {CustomerModel.wallet_balance: float(bal_after)},
        synchronize_session=False,
    )

    txn = WalletTransactionModel(
        salon_id=salon.id,
        customer_id=customer.id,
        txn_type="topup",
        amount=float(amount_dec),
        balance_before=float(bal_before),
        balance_after=float(bal_after),
        idempotency_key=idempotency_key,
        performed_by_user_id=user.id if user else None,
        performed_by_name=user.name if user else "Salon Manager",
        notes=str(data.get("notes") or "Manager wallet top-up"),
    )
    db.add(txn)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            existing_txn = db.query(WalletTransactionModel).filter(
                WalletTransactionModel.salon_id == salon.id,
                WalletTransactionModel.idempotency_key == idempotency_key,
            ).first()
            if existing_txn:
                db.refresh(customer)
                return {
                    "success": True,
                    "idempotentReplay": True,
                    "message": f"Wallet top-up already processed for idempotency key '{idempotency_key}'.",
                    "customer": customer.to_dict(),
                    "transaction": existing_txn.to_dict(),
                }
        raise HTTPException(status_code=409, detail="Concurrent wallet transaction conflict.")

    db.refresh(customer)
    db.refresh(txn)
    return {
        "success": True,
        "message": f"Added ₹{float(amount_dec):,.2f} credit to {customer.name}'s wallet. New balance: ₹{customer.wallet_balance:,.2f}.",
        "customer": customer.to_dict(),
        "transaction": txn.to_dict(),
    }


@router.delete("/customers/{customer_id}", tags=["Customers"])
def delete_customer(
    customer_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    user, salon = context
    customer = db.query(CustomerModel).filter(
        CustomerModel.id == customer_id,
        CustomerModel.salon_id == salon.id
    ).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")
    assert_record_branch_access(user, salon.id, customer.branch_id, db)
    db.delete(customer)
    db.commit()
    return {"success": True, "id": customer_id}


# ============================================================================
# Services & Pricing
# ============================================================================
@router.post("/public/system/wipe-all-data", tags=["SystemAdmin"])
@router.post("/public/salons/purge-decommissioned", tags=["SystemAdmin"])
def wipe_all_data_endpoint(
    context: tuple[UserModel, SalonModel] = Depends(require_master_admin),
    db: Session = Depends(get_db)
):
    """Master-Admin only: Permanently purges ALL accounts, salons, branches, appointments, services, customers, staff, invoices, and operational data."""
    user, _ = context
    if not is_master_admin_user(user):
        raise HTTPException(status_code=403, detail="Master Admin authorization required.")
    try:
        from app.core.seed import wipe_all_data
        counts = wipe_all_data(db)
        return {"status": "ok", "message": "All database accounts and operational data permanently wiped.", "counts": counts}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/public/system/remove-services", tags=["SystemAdmin"])
def remove_services_endpoint(
    payload: Optional[Dict[str, Any]] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(require_master_admin),
    db: Session = Depends(get_db)
):
    """
    Master-Admin only: Removes existing services for a specified account email
    or legacy 'srv_olg_' demo services. Never wipes all salons unless clean_all=True explicitly.
    """
    user, _ = context
    if not is_master_admin_user(user):
        raise HTTPException(status_code=403, detail="Master Admin authorization required.")
    try:
        target_email = (payload.get("email") or "").strip().lower()
        salon_ids = set()

        if target_email:
            users = db.query(UserModel).filter(UserModel.email.ilike(f"%{target_email}%")).all()
            for u in users:
                if u.salon_id:
                    salon_ids.add(u.salon_id)
            salons = db.query(SalonModel).filter(SalonModel.email.ilike(f"%{target_email}%")).all()
            for s in salons:
                salon_ids.add(s.id)

        deleted_count = 0

        if salon_ids:
            cnt1 = db.query(ServiceModel).filter(ServiceModel.salon_id.in_(list(salon_ids))).delete(synchronize_session=False)
            deleted_count += cnt1

        # Remove legacy 125 services (ids starting with 'srv_olg_')
        cnt2 = db.query(ServiceModel).filter(ServiceModel.id.like("srv_olg_%")).delete(synchronize_session=False)
        deleted_count += cnt2

        # Only wipe all services if explicitly requested with clean_all=True
        if payload.get("clean_all") is True:
            cnt3 = db.query(ServiceModel).delete(synchronize_session=False)
            deleted_count += cnt3

        db.commit()
        remaining = db.query(ServiceModel).count()
        return {
            "status": "ok",
            "message": f"Successfully removed services. {deleted_count} deleted, {remaining} remaining.",
            "target_email": target_email,
            "deleted_count": deleted_count,
            "remaining_count": remaining,
        }
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/services", tags=["Services"])
def get_services(
    branch_id: Optional[str] = None,
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    services = db.query(ServiceModel).filter(ServiceModel.salon_id == salon.id).all()
    return [s.to_dict(branch_id=effective_branch_id) for s in services]


@router.post("/services", tags=["Services"])
def create_service(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    user, salon = context
    if resolve_user_branch_id(user, salon.id, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Branch-scoped managers cannot create salon-wide catalog services.",
        )
    req_branch_id = str(data.get("branchId") or data.get("branch_id") or "").strip()
    branch_id = resolve_authorized_branch_id(user, salon.id, req_branch_id, db) or ""
    base_price = float(data.get("price") or 0.0)
    bp_json = json.dumps({branch_id: base_price}) if branch_id else "{}"
    service = ServiceModel(
        id=f"srv_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        category=data.get("category", "Hair"),
        name=data.get("name", "New Service"),
        duration_minutes=int(data.get("durationMinutes") or 45),
        buffer_minutes=int(data.get("bufferMinutes") or 5),
        price=base_price,
        description=data.get("description", ""),
        material_used=data.get("materialUsed") or data.get("averageMaterialUsed") or "",
        material_item_id=data.get("materialItemId") or None,
        material_quantity=float(data.get("materialQuantity") or 0.0),
        material_unit=data.get("materialUnit") or "ml",
        is_online_bookable=bool(data.get("isOnlineBookable", True)),
        is_active=bool(data.get("isActive", True)),
        popular=bool(data.get("popular", False)),
        image_url=str(data.get("imageUrl") or ""),
        branch_prices_json=bp_json,
    )
    db.add(service)
    db.commit()
    db.refresh(service)
    return service.to_dict(branch_id=branch_id or None)


@router.put("/services/{service_id}", tags=["Services"])
def update_service(
    service_id: str,
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    user, salon = context
    service = db.query(ServiceModel).filter(
        ServiceModel.id == service_id,
        ServiceModel.salon_id == salon.id
    ).first()
    if not service:
        raise HTTPException(status_code=404, detail="Service not found")

    assigned_branch = resolve_user_branch_id(user, salon.id, db)
    req_branch_id = str(data.get("branchId") or data.get("branch_id") or "").strip()
    if assigned_branch:
        # Branch-scoped manager can only update pricing for their assigned branch
        if req_branch_id and req_branch_id != assigned_branch:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access restricted: you are only authorized for your assigned branch.")
        non_price_keys = {k for k in data.keys() if k not in ("price", "branchId", "branch_id")}
        if non_price_keys:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Branch-scoped managers can only adjust branch pricing for existing services.")
        branch_id = assigned_branch
    else:
        branch_id = resolve_authorized_branch_id(user, salon.id, req_branch_id, db) or ""

    for k, v in data.items():
        if k == "name": service.name = v
        elif k == "category": service.category = v
        elif k == "durationMinutes": service.duration_minutes = int(v)
        elif k == "bufferMinutes": service.buffer_minutes = int(v)
        elif k == "price":
            new_price = float(v)
            if branch_id:
                bp = service.get_branch_prices()
                bp[branch_id] = new_price
                service.branch_prices_json = json.dumps(bp)
            else:
                service.price = new_price
        elif k == "description": service.description = v
        elif k in ("materialUsed", "averageMaterialUsed"): service.material_used = str(v)
        elif k == "materialItemId": service.material_item_id = str(v) if v else None
        elif k == "materialQuantity": service.material_quantity = float(v or 0.0)
        elif k == "materialUnit": service.material_unit = str(v or "ml")
        elif k == "isOnlineBookable": service.is_online_bookable = bool(v)
        elif k == "isActive": service.is_active = bool(v)
        elif k == "popular": service.popular = bool(v)
        elif k == "imageUrl": service.image_url = str(v or "")

    db.commit()
    db.refresh(service)
    return service.to_dict(branch_id=branch_id or None)


@router.delete("/services/{service_id}", tags=["Services"])
def delete_service(
    service_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    user, salon = context
    if resolve_user_branch_id(user, salon.id, db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Branch-scoped managers cannot delete salon-wide services.",
        )
    service = db.query(ServiceModel).filter(
        ServiceModel.id == service_id,
        ServiceModel.salon_id == salon.id
    ).first()
    if not service:
        raise HTTPException(status_code=404, detail="Service not found")
    db.delete(service)
    db.commit()
    return {"success": True, "id": service_id}


# ============================================================================
# Staff & Availability
# ============================================================================
@router.get("/staff", tags=["Staff"])
def get_staff(
    branch_id: Optional[str] = Query(None),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    staff = db.query(StaffModel).filter(StaffModel.salon_id == salon.id).all()
    staff = filter_branch_scoped_records(staff, effective_branch_id)
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=effective_branch_id)
        staff = [linked_st] if linked_st else []
    return _attach_staff_system_roles(db, salon.id, staff, user)


@router.get("/staff/presence", tags=["Staff"])
def get_staff_presence(
    branch_id: Optional[str] = Query(None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    """Owner/manager live staff online/offline presence & recent geofence exit logs."""
    user, salon = context
    enforce_feature_or_403(salon, "staff_geofence", user=user, now=_utc_now())
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    staff_rows = db.query(StaffModel).filter(StaffModel.salon_id == salon.id).all()
    staff_rows = filter_branch_scoped_records(staff_rows, effective_branch_id)
    enriched = _attach_staff_system_roles(db, salon.id, staff_rows, user)

    target_br = resolve_branch_for_staff(db, salon.id, effective_branch_id)
    gf_cfg = resolve_geofence_config(salon, target_br)

    logs_q = db.query(StaffLocationLogModel).filter(
        StaffLocationLogModel.salon_id == salon.id,
        StaffLocationLogModel.created_at >= datetime.utcnow() - timedelta(hours=24),
    )
    if effective_branch_id:
        logs_q = logs_q.filter(StaffLocationLogModel.branch_id == effective_branch_id)
    recent_logs = logs_q.order_by(StaffLocationLogModel.created_at.desc()).limit(50).all()

    online_count = sum(1 for s in enriched if s.get("isOnline"))
    out_of_bounds_count = sum(1 for s in enriched if s.get("outOfBounds"))
    return {
        "geofence": gf_cfg,
        "onlineCount": online_count,
        "offlineCount": len(enriched) - online_count,
        "outOfBoundsCount": out_of_bounds_count,
        "staff": enriched,
        "events": [ev.to_dict() for ev in recent_logs],
    }


@router.get("/staff/me/geofence-status", tags=["Staff"])
def get_my_geofence_status(
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    """Returns the caller's own check-in, geofence distance, and billing eligibility."""
    user, salon = context
    linked_st = resolve_linked_staff_record(db, user, salon.id)
    if not linked_st:
        br = resolve_branch_for_staff(db, salon.id, getattr(user, "branch_id", None))
        return {
            "linkedStaff": False,
            "geofence": resolve_geofence_config(salon, br),
            "isClockedIn": False,
            "isOnline": not is_staff_user(user),
            "canBillNow": not is_staff_user(user),
            "presenceReason": "No staff profile linked to this account." if is_staff_user(user) else "",
        }
    br = resolve_branch_for_staff(db, salon.id, linked_st.branch_id or getattr(user, "branch_id", None))
    gf_cfg = resolve_geofence_config(salon, br)
    presence = evaluate_staff_presence(linked_st, gf_cfg)
    return {
        "linkedStaff": True,
        "staffId": linked_st.id,
        "staffName": linked_st.name,
        "clockedInAt": linked_st.clocked_in_at or "",
        "clockedOutAt": linked_st.clocked_out_at or "",
        "geofence": gf_cfg,
        **presence,
    }


@router.post("/staff/me/check-in", tags=["Staff"])
def staff_geofence_check_in(
    payload: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    """Checks in the authenticated staff member after verifying GPS radius."""
    user, salon = context
    linked_st = resolve_linked_staff_record(db, user, salon.id)
    if not linked_st:
        raise HTTPException(status_code=404, detail="No staff profile linked to your login.")
    lat, lng = parse_lat_lng(payload.get("latitude"), payload.get("longitude"), required=False)
    acc = parse_accuracy(payload.get("accuracyMeters") if "accuracyMeters" in payload else payload.get("accuracy"))
    br = resolve_branch_for_staff(db, salon.id, linked_st.branch_id or getattr(user, "branch_id", None))
    bypass = is_manager_or_admin(user)
    gf_cfg = perform_staff_check_in(db, salon, br, linked_st, user.id, lat, lng, acc, bypass_geofence=bypass)
    db.commit()
    db.refresh(linked_st)
    return {
        "staff": _attach_staff_system_roles(db, salon.id, [linked_st], user)[0],
        "geofence": gf_cfg,
        **evaluate_staff_presence(linked_st, gf_cfg),
    }


@router.post("/staff/me/location-ping", tags=["Staff"])
def staff_location_ping(
    background_tasks: BackgroundTasks,
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    """Updates staff member's live GPS location; flags offline & leftGeofenceAt if outside radius."""
    user, salon = context
    linked_st = resolve_linked_staff_record(db, user, salon.id)
    if not linked_st:
        raise HTTPException(status_code=404, detail="No staff profile linked to your login.")
    lat, lng = parse_lat_lng(payload.get("latitude"), payload.get("longitude"), required=True)
    acc = parse_accuracy(payload.get("accuracyMeters") if "accuracyMeters" in payload else payload.get("accuracy"))
    br = resolve_branch_for_staff(db, salon.id, linked_st.branch_id or getattr(user, "branch_id", None))
    was_out = bool(linked_st.status == "out_of_bounds" or linked_st.left_geofence_at is not None)
    was_clocked_in = bool(linked_st.is_clocked_in)
    is_inside, dist_m, gf_cfg = apply_location_ping(db, salon, br, linked_st, lat, lng, acc)
    db.commit()
    db.refresh(linked_st)
    if was_clocked_in and not is_inside and not was_out:
        from app.services.push_service import create_and_dispatch_notification

        radius_m = int(gf_cfg.get("radiusMeters") or 100)
        background_tasks.add_task(
            create_and_dispatch_notification,
            salon_id=salon.id,
            branch_id=linked_st.branch_id or getattr(user, "branch_id", None),
            notification_type="geofence_exit",
            title=f"{linked_st.name} left the salon radius",
            body=f"{round(dist_m)}m away (limit {radius_m}m). Billing is paused until return.",
            target_roles=["SALON_MANAGER"],
            target_user_id=user.id,
            data={"staffId": linked_st.id, "route": "staff", "distanceMeters": str(round(dist_m))},
            dedupe_key=f"geofence_exit:{linked_st.id}",
            dedupe_window_minutes=15,
        )
    return {
        "isInside": is_inside,
        "distanceMeters": dist_m,
        "geofence": gf_cfg,
        "staff": _attach_staff_system_roles(db, salon.id, [linked_st], user)[0],
        **evaluate_staff_presence(linked_st, gf_cfg),
    }


@router.post("/staff/me/check-out", tags=["Staff"])
def staff_geofence_check_out(
    payload: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    """Checks out the authenticated staff member and calculates shift hours worked."""
    user, salon = context
    linked_st = resolve_linked_staff_record(db, user, salon.id)
    if not linked_st:
        raise HTTPException(status_code=404, detail="No staff profile linked to your login.")
    lat, lng = parse_lat_lng(payload.get("latitude"), payload.get("longitude"), required=False)
    acc = parse_accuracy(payload.get("accuracyMeters") if "accuracyMeters" in payload else payload.get("accuracy"))
    br = resolve_branch_for_staff(db, salon.id, linked_st.branch_id or getattr(user, "branch_id", None))
    gf_cfg = perform_staff_check_out(db, salon, br, linked_st, user.id, lat, lng, acc)
    db.commit()
    db.refresh(linked_st)
    return {
        "staff": _attach_staff_system_roles(db, salon.id, [linked_st], user)[0],
        "geofence": gf_cfg,
        **evaluate_staff_presence(linked_st, gf_cfg),
    }


@router.post("/staff", tags=["Staff"])
def create_staff(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    user, salon = context
    existing_staff_count = db.query(StaffModel).filter(StaffModel.salon_id == salon.id).count()
    enforce_plan_limit_or_403(salon, user, "maxStaff", existing_staff_count, now=_utc_now())
    effective_branch_id = resolve_write_branch_id(
        user, salon.id, data.get("branchId") or data.get("branch_id"), db, fallback=""
    )
    raw_spec = data.get("specialty")
    if isinstance(raw_spec, str):
        specialties = [s.strip() for s in raw_spec.split(",") if s.strip()] or ["Hair Specialist"]
    elif isinstance(raw_spec, list) and raw_spec:
        specialties = [str(s).strip() for s in raw_spec if str(s).strip()] or ["Hair Specialist"]
    else:
        specialties = ["Hair Specialist"]
    raw_comm = data.get("commissionRate")
    commission_rate = float(raw_comm) if raw_comm is not None and str(raw_comm).strip() != "" else 15.0
    if not math.isfinite(commission_rate) or commission_rate < 0 or commission_rate > 100:
        raise HTTPException(status_code=400, detail="commissionRate must be between 0 and 100.")
    raw_base_sal = data.get("baseSalary")
    base_salary = float(raw_base_sal) if raw_base_sal is not None and str(raw_base_sal).strip() != "" else 0.0
    if not math.isfinite(base_salary) or base_salary < 0:
        raise HTTPException(status_code=400, detail="baseSalary cannot be negative.")
    clean_email = (data.get("email") or "").strip().lower()
    if clean_email:
        dup_stf = db.query(StaffModel).filter(StaffModel.salon_id == salon.id, StaffModel.email.ilike(clean_email)).first()
        if dup_stf:
            raise HTTPException(status_code=409, detail=f"A staff member with email '{clean_email}' already exists.")
    salary_type = str(data.get("salaryType") or ("base_plus_commission" if base_salary > 0 and commission_rate > 0 else "commission_only")).strip().lower()
    if salary_type not in ("commission_only", "base_plus_commission", "fixed_salary"):
        salary_type = "commission_only"
    pay_cycle = str(data.get("payCycle") or "monthly").strip().lower()
    if pay_cycle not in ("monthly", "weekly"):
        pay_cycle = "monthly"
    raw_rating = data.get("rating")
    rating_val = float(raw_rating) if raw_rating is not None and str(raw_rating).strip() != "" else None
    new_staff = StaffModel(
        id=f"stf_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        branch_id=effective_branch_id,
        name=(data.get("name") or "New Stylist").strip(),
        phone=(data.get("phone") or "").strip(),
        email=clean_email,
        role=(data.get("role") or "Stylist").strip(),
        commission_rate=commission_rate,
        base_salary=base_salary,
        salary_type=salary_type,
        pay_cycle=pay_cycle,
        payout_upi=str(data.get("payoutUpi") or "").strip(),
        is_clocked_in=bool(data.get("isClockedIn", True)),
        clocked_in_at=(datetime.utcnow() + timedelta(hours=5, minutes=30)).strftime("%I:%M %p"),
        avatar=(data.get("avatar") or "").strip(),
        specialties_json=json.dumps(specialties),
        status="clocked_in",
        rating=rating_val,
    )
    db.add(new_staff)
    db.commit()
    db.refresh(new_staff)
    return _attach_staff_system_roles(db, salon.id, [new_staff], user)[0]


@router.put("/staff/{staff_id}", tags=["Staff"])
def update_staff(
    staff_id: str,
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    user, salon = context
    member = db.query(StaffModel).filter(
        StaffModel.id == staff_id,
        StaffModel.salon_id == salon.id
    ).first()
    if not member:
        raise HTTPException(status_code=404, detail="Staff member not found")
    assert_record_branch_access(user, salon.id, member.branch_id, db)

    old_email = (member.email or "").strip().lower()
    old_phone = (member.phone or "").strip()
    _mgr_roles = ("SALON_MANAGER", "OWNER", "MANAGER", "ADMIN", "MASTER_ADMIN")
    raw_branch = (data.get("branchId") if "branchId" in data else data.get("branch_id"))
    if raw_branch is not None and str(raw_branch).strip() != "":
        resolved_b = resolve_authorized_branch_id(user, salon.id, str(raw_branch).strip(), db)
        member.branch_id = resolved_b
        if old_email:
            user_rec = db.query(UserModel).filter(
                UserModel.salon_id == salon.id,
                UserModel.email.ilike(old_email),
                ~func.upper(func.coalesce(UserModel.role, "")).in_(_mgr_roles),
            ).first()
            if user_rec:
                user_rec.branch_id = resolved_b

    for k, v in data.items():
        if k == "name" and v is not None:
            clean_name = str(v).strip()
            if clean_name:
                member.name = clean_name
        elif k == "phone" and v is not None:
            member.phone = str(v).strip()
        elif k == "email" and v is not None:
            next_email = str(v).strip().lower()
            if next_email and next_email != old_email:
                dup_stf = db.query(StaffModel).filter(
                    StaffModel.salon_id == salon.id,
                    StaffModel.email.ilike(next_email),
                    StaffModel.id != member.id,
                ).first()
                if dup_stf:
                    raise HTTPException(status_code=409, detail=f"Another staff member already uses email '{next_email}'.")
            member.email = next_email
        elif k == "role" and v is not None:
            clean_role = str(v).strip()
            if clean_role:
                member.role = clean_role
        elif k == "commissionRate" and v is not None and str(v).strip() != "":
            cr = float(v)
            if not math.isfinite(cr) or cr < 0 or cr > 100:
                raise HTTPException(status_code=400, detail="commissionRate must be between 0 and 100.")
            member.commission_rate = cr
        elif k == "baseSalary" and v is not None and str(v).strip() != "":
            bs = float(v)
            if not math.isfinite(bs) or bs < 0:
                raise HTTPException(status_code=400, detail="baseSalary cannot be negative.")
            member.base_salary = bs
        elif k == "salaryType" and v is not None:
            st_type = str(v).strip().lower()
            if st_type in ("commission_only", "base_plus_commission", "fixed_salary"):
                member.salary_type = st_type
        elif k == "payCycle" and v is not None:
            pc = str(v).strip().lower()
            if pc in ("monthly", "weekly"):
                member.pay_cycle = pc
        elif k == "payoutUpi" and v is not None:
            member.payout_upi = str(v).strip()
        elif k == "isClockedIn" and v is not None:
            member.is_clocked_in = bool(v)
        elif k == "isActive" and v is not None:
            member.is_active = bool(v)
        elif k == "clockedInAt" and v is not None:
            member.clocked_in_at = str(v)
        elif k == "status" and v is not None:
            member.status = str(v)
        elif k == "avatar" and v is not None:
            member.avatar = str(v).strip()
        elif k == "specialty" and v is not None:
            if isinstance(v, str):
                specs = [s.strip() for s in v.split(",") if s.strip()]
            elif isinstance(v, list):
                specs = [str(s).strip() for s in v if str(s).strip()]
            else:
                specs = []
            member.specialties_json = json.dumps(specs)
        elif k == "todayRevenue" and v is not None:
            member.today_revenue = float(v)
        elif k == "todayCommission" and v is not None:
            member.today_commission = float(v)

    # Validate systemRole strictly if provided
    req_sys_role = None
    if "systemRole" in data and str(data.get("systemRole") or "").strip():
        raw_sr = str(data.get("systemRole")).strip().upper()
        if raw_sr in ("SALON_STAFF", "STAFF", "STYLIST"):
            req_sys_role = "SALON_STAFF"
        elif raw_sr in ("SALON_RECEPTIONIST", "RECEPTIONIST", "FRONT_DESK"):
            req_sys_role = "SALON_RECEPTIONIST"
        else:
            raise HTTPException(
                status_code=400,
                detail="systemRole must be either 'SALON_STAFF' or 'SALON_RECEPTIONIST'.",
            )

    # Keep linked non-manager login account contact info & access role synchronized
    linked_user = None
    if old_email:
        linked_user = db.query(UserModel).filter(
            UserModel.salon_id == salon.id,
            UserModel.email.ilike(old_email),
            ~func.upper(func.coalesce(UserModel.role, "")).in_(_mgr_roles),
        ).first()
    if not linked_user and old_phone:
        p_digits = "".join(c for c in old_phone if c.isdigit())
        if len(p_digits) >= 10:
            linked_user = db.query(UserModel).filter(
                UserModel.salon_id == salon.id,
                UserModel.phone.ilike(f"%{p_digits[-10:]}%"),
                ~func.upper(func.coalesce(UserModel.role, "")).in_(_mgr_roles),
            ).first()
    if linked_user:
        bump_token = False
        if "name" in data and member.name:
            linked_user.name = member.name
        if "phone" in data:
            linked_user.phone = member.phone
        if "email" in data and member.email and member.email != old_email:
            email_taken = db.query(UserModel).filter(
                UserModel.email.ilike(member.email),
                UserModel.id != linked_user.id,
            ).first()
            if email_taken:
                raise HTTPException(status_code=409, detail=f"Email '{member.email}' is already registered to another user.")
            linked_user.email = member.email
            bump_token = True
        if req_sys_role and linked_user.role != req_sys_role:
            linked_user.role = req_sys_role
            bump_token = True
        if "isActive" in data and data.get("isActive") is not None:
            next_active = bool(data.get("isActive"))
            if bool(getattr(linked_user, "is_active", True)) != next_active:
                linked_user.is_active = next_active
                bump_token = True
        if bump_token:
            linked_user.token_version = int(getattr(linked_user, "token_version", 1) or 1) + 1

    db.commit()
    db.refresh(member)
    return _attach_staff_system_roles(db, salon.id, [member], user)[0]


@router.post("/staff/{staff_id}/toggle-clock", tags=["Staff"])
def toggle_clock(
    staff_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    member = db.query(StaffModel).filter(
        StaffModel.id == staff_id,
        StaffModel.salon_id == salon.id
    ).first()
    if not member:
        raise HTTPException(status_code=404, detail="Staff member not found")
    assert_record_branch_access(user, salon.id, member.branch_id, db)
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=member.branch_id)
        if not linked_st or linked_st.id != member.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You can only clock in or out of your own staff profile.",
            )

    body = payload if isinstance(payload, dict) else {}
    lat, lng = parse_lat_lng(body.get("latitude"), body.get("longitude"), required=False)
    acc = parse_accuracy(body.get("accuracyMeters") if "accuracyMeters" in body else body.get("accuracy"))
    br = resolve_branch_for_staff(db, salon.id, member.branch_id or getattr(user, "branch_id", None))
    next_state = not member.is_clocked_in

    if next_state:
        perform_staff_check_in(
            db, salon, br, member, user.id, lat, lng, acc,
            bypass_geofence=is_manager_or_admin(user),
        )
    else:
        perform_staff_check_out(db, salon, br, member, user.id, lat, lng, acc)

    db.commit()
    db.refresh(member)
    return _attach_staff_system_roles(db, salon.id, [member], user)[0]


@router.delete("/staff/{staff_id}", tags=["Staff"])
def delete_staff(
    staff_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    user, salon = context
    member = db.query(StaffModel).filter(
        StaffModel.id == staff_id,
        StaffModel.salon_id == salon.id
    ).first()
    if member:
        assert_record_branch_access(user, salon.id, member.branch_id, db)
        # Revoke linked non-manager login & clean pending invites
        _mgr_roles = ("SALON_MANAGER", "OWNER", "MANAGER", "ADMIN", "MASTER_ADMIN")
        if member.email:
            for cand in db.query(UserModel).filter(
                UserModel.email.ilike(member.email),
                UserModel.salon_id == salon.id,
                ~func.upper(func.coalesce(UserModel.role, "")).in_(_mgr_roles),
            ).all():
                cand.is_active = False
                cand.token_version = int(getattr(cand, "token_version", 1) or 1) + 1
            db.query(InvitationModel).filter(
                InvitationModel.email.ilike(member.email),
                InvitationModel.salon_id == salon.id
            ).delete(synchronize_session=False)
        elif member.phone:
            m_digits = "".join(c for c in member.phone if c.isdigit())
            if len(m_digits) >= 10:
                m_tail = m_digits[-10:]
                candidates = db.query(UserModel).filter(
                    UserModel.salon_id == salon.id,
                    ~func.upper(func.coalesce(UserModel.role, "")).in_(_mgr_roles),
                ).all()
                for cand in candidates:
                    c_digits = "".join(c for c in (cand.phone or "") if c.isdigit())
                    if len(c_digits) >= 10 and c_digits[-10:] == m_tail:
                        cand.is_active = False
                        cand.token_version = int(getattr(cand, "token_version", 1) or 1) + 1

        has_payouts = db.query(StaffPayoutModel.id).filter(
            StaffPayoutModel.salon_id == salon.id, StaffPayoutModel.staff_id == member.id
        ).first() is not None
        has_att = db.query(StaffAttendanceLogModel.id).filter(
            StaffAttendanceLogModel.salon_id == salon.id, StaffAttendanceLogModel.staff_id == member.id
        ).first() is not None
        if has_payouts or has_att:
            member.is_active = False
            member.is_clocked_in = False
            member.status = "inactive"
        else:
            db.delete(member)
        db.commit()
    return {"success": True, "id": staff_id}


# ============================================================================
# Inventory & Stock Movements
# ============================================================================
@router.get("/inventory", tags=["Inventory"])
def get_inventory(
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    items = db.query(InventoryModel).filter(InventoryModel.salon_id == salon.id).all()
    return [serialize_inventory_for_role(item, user) for item in items]


@router.post("/inventory", tags=["Inventory"])
def create_inventory(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    _, salon = context
    sku_val = str(data.get("sku") or f"SKU-{uuid.uuid4().hex[:6].upper()}").strip()
    existing_sku = db.query(InventoryModel).filter(
        InventoryModel.salon_id == salon.id,
        InventoryModel.sku == sku_val,
    ).first()
    if existing_sku:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"SKU '{sku_val}' already exists in your inventory ({existing_sku.name})."
        )
    curr_stock = int(data.get("currentStock") if data.get("currentStock") is not None else 10)
    raw_baseline = data.get("baselineStock") or data.get("initialStock")
    baseline_val = max(int(raw_baseline or 0), curr_stock)
    default_min_thr = max(1, (baseline_val * 25) // 100) if baseline_val > 0 else 1
    item = InventoryModel(
        id=f"inv_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        name=data.get("name", "Product"),
        category=data.get("category", "Hair Care"),
        sku=sku_val,
        current_stock=curr_stock,
        baseline_stock=baseline_val,
        min_threshold=int(data.get("minThreshold")) if data.get("minThreshold") is not None else default_min_thr,
        cost_price=float(data.get("costPrice") or 0.0),
        selling_price=float(data.get("sellingPrice") or data.get("retailPrice") or 0.0),
        retail_price=float(data.get("retailPrice") or data.get("sellingPrice") or 0.0),
        brand=data.get("brand", "Salon Professional"),
        usage_type=data.get("usageType", "Salon Professional"),
        unit=data.get("unit", "bottle"),
        supplier=data.get("supplier", "Official Distributor"),
        last_restocked=data.get("lastRestocked") or datetime.utcnow().strftime("%Y-%m-%d"),
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item.to_dict()


@router.put("/inventory/{item_id}", tags=["Inventory"])
def update_inventory(
    item_id: str,
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    _, salon = context
    item = db.query(InventoryModel).filter(
        InventoryModel.id == item_id,
        InventoryModel.salon_id == salon.id
    ).first()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    for k, v in data.items():
        if k == "name": item.name = v
        elif k == "currentStock":
            new_curr = max(0, int(v))
            prev_curr = int(item.current_stock or 0)
            if not item.baseline_stock or int(item.baseline_stock or 0) <= 0:
                item.baseline_stock = max(prev_curr, new_curr)
            elif new_curr > int(item.baseline_stock or 0):
                item.baseline_stock = new_curr
            item.current_stock = new_curr
        elif k in ("baselineStock", "initialStock") and v is not None:
            item.baseline_stock = max(0, int(v))
        elif k == "minThreshold": item.min_threshold = int(v)
        elif k == "costPrice": item.cost_price = float(v)
        elif k == "sellingPrice": item.selling_price = float(v)
        elif k == "retailPrice": item.retail_price = float(v)
        elif k == "brand": item.brand = v
        elif k == "category": item.category = v
        elif k == "lastRestocked": item.last_restocked = str(v)

    db.commit()
    db.refresh(item)
    return item.to_dict()


@router.post("/inventory/{item_id}/adjust-stock", tags=["Inventory"])
def adjust_stock(
    item_id: str,
    background_tasks: BackgroundTasks,
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    user, salon = context
    change = int(payload.get("change") or 0)
    reason = str(payload.get("reason") or ("manual_restock" if change > 0 else "manual_consumption")).strip()
    item = db.query(InventoryModel).filter(
        InventoryModel.id == item_id,
        InventoryModel.salon_id == salon.id
    ).first()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    from app.services.push_service import queue_low_stock_alert_if_crossed, stock_percentage_for_item

    prev_stock = int(item.current_stock or 0)
    if not item.baseline_stock or int(item.baseline_stock or 0) <= 0:
        min_thr_fallback = int(item.min_threshold or 0)
        item.baseline_stock = max(prev_stock, min_thr_fallback * 4 if min_thr_fallback > 0 and prev_stock <= min_thr_fallback else prev_stock)
    prev_pct = stock_percentage_for_item(item, prev_stock)
    item.current_stock = max(0, prev_stock + change)
    if change > 0:
        item.last_restocked = datetime.utcnow().strftime("%Y-%m-%d")
        item.baseline_stock = max(int(item.baseline_stock or 0), int(item.current_stock or 0))
    new_pct = stock_percentage_for_item(item, int(item.current_stock or 0))

    ledger = InventoryLedgerModel(
        salon_id=salon.id,
        item_id=item.id,
        item_name=item.name,
        change_qty=item.current_stock - prev_stock,
        previous_stock=prev_stock,
        new_stock=item.current_stock,
        reason=reason,
        performed_by=user.name if user else "Salon Manager",
    )
    db.add(ledger)
    db.commit()
    db.refresh(item)
    queue_low_stock_alert_if_crossed(
        salon_id=salon.id,
        item_id=item.id,
        item_name=item.name,
        prev_pct=prev_pct,
        new_pct=new_pct,
        new_stock=int(item.current_stock or 0),
        unit=str(item.unit or "pcs"),
        branch_id=getattr(item, "branch_id", None) or None,
        background_tasks=background_tasks,
    )
    return item.to_dict()


@router.delete("/inventory/{item_id}", tags=["Inventory"])
def delete_inventory(
    item_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    _, salon = context
    item = db.query(InventoryModel).filter(
        InventoryModel.id == item_id,
        InventoryModel.salon_id == salon.id
    ).first()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    db.delete(item)
    db.commit()
    return {"success": True, "id": item_id}


# ============================================================================
# Appointments & Calendar (Receptionist & Manager)
# ============================================================================
@router.get("/appointments", tags=["Appointments"])
def get_appointments(
    branch_id: Optional[str] = Query(None),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)

    if effective_branch_id:
        br_obj = db.query(BranchModel).filter(
            BranchModel.salon_id == salon.id,
            (BranchModel.id == effective_branch_id) | (BranchModel.name.ilike(effective_branch_id))
        ).first()
        allowed_bids = {effective_branch_id}
        if br_obj:
            allowed_bids.add(br_obj.id)
            allowed_bids.add(br_obj.name)

        appointments = (
            db.query(AppointmentModel)
            .filter(
                AppointmentModel.salon_id == salon.id,
                AppointmentModel.branch_id.in_(allowed_bids),
            )
            .order_by(AppointmentModel.id.desc())
            .all()
        )
    else:
        appointments = (
            db.query(AppointmentModel)
            .filter(AppointmentModel.salon_id == salon.id)
            .order_by(AppointmentModel.id.desc())
            .all()
        )

    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=effective_branch_id)
        appointments = [a for a in appointments if _is_appointment_owned_by_staff(a, linked_st)]

    return [a.to_dict() for a in appointments]


def _normalize_visit_services_list(
    db: Session,
    salon_id: str,
    raw_items: List[Dict[str, Any]],
    *,
    fallback_staff_id: str = "",
    fallback_staff_name: str = "",
    fallback_status: str = "in_service",
) -> List[Dict[str, Any]]:
    """Normalizes per-service visit items with authoritative catalog & stylist resolution."""
    catalog = db.query(ServiceModel).filter(ServiceModel.salon_id == salon_id).all()
    srv_by_id = {s.id: s for s in catalog}
    srv_by_name = {(s.name or "").strip().lower(): s for s in catalog if (s.name or "").strip()}
    staff_rows = db.query(StaffModel).filter(StaffModel.salon_id == salon_id).all()
    stf_by_id = {s.id: s for s in staff_rows}
    stf_by_name = {(s.name or "").strip().lower(): s for s in staff_rows if (s.name or "").strip()}

    fb_staff = stf_by_id.get(fallback_staff_id) or stf_by_name.get(fallback_staff_name.strip().lower())
    fb_sid = fb_staff.id if fb_staff else fallback_staff_id
    fb_sname = fb_staff.name if fb_staff else fallback_staff_name

    normalized: List[Dict[str, Any]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        req_sid_val = str(raw.get("serviceId") or raw.get("id") or "").strip()
        req_sname = str(raw.get("name") or raw.get("serviceName") or "").strip()
        matched_srv = srv_by_id.get(req_sid_val) or srv_by_name.get(req_sname.lower())

        resolved_sid = matched_srv.id if matched_srv else req_sid_val
        resolved_sname = req_sname or (matched_srv.name if matched_srv else "Salon Service")
        resolved_price = (
            float(raw["price"])
            if raw.get("price") is not None and str(raw.get("price")).strip() != ""
            else float(matched_srv.price if matched_srv else 0.0)
        )
        resolved_dur = int(
            raw.get("durationMinutes")
            or raw.get("duration")
            or (matched_srv.duration_minutes if matched_srv else 45)
        )

        item_stf_id = str(raw.get("staffId") or "").strip()
        item_stf_name = str(raw.get("staffName") or "").strip()
        matched_stf = stf_by_id.get(item_stf_id) or stf_by_name.get(item_stf_name.lower())
        if matched_stf:
            resolved_stf_id = matched_stf.id
            resolved_stf_name = matched_stf.name
        elif item_stf_id or item_stf_name:
            resolved_stf_id = item_stf_id
            resolved_stf_name = item_stf_name
        else:
            resolved_stf_id = fb_sid
            resolved_stf_name = fb_sname

        normalized.append(
            {
                "id": str(raw.get("itemId") or raw.get("visitItemId") or f"vsi_{uuid.uuid4().hex[:10]}"),
                "serviceId": resolved_sid,
                "name": resolved_sname,
                "price": round(resolved_price, 2),
                "durationMinutes": max(5, resolved_dur),
                "staffId": resolved_stf_id,
                "staffName": resolved_stf_name,
                "status": str(raw.get("status") or fallback_status),
            }
        )
    return normalized


def _read_existing_visit_services(apt: AppointmentModel) -> List[Dict[str, Any]]:
    """Extracts structured visit services from AppointmentModel or synthesizes from top-level fields."""
    try:
        parsed = json.loads(apt.services_json) if getattr(apt, "services_json", None) else []
        if isinstance(parsed, list):
            items = [dict(x) for x in parsed if isinstance(x, dict)]
            if items:
                return items
    except Exception:
        pass
    if (apt.service_name or "").strip():
        return [
            {
                "id": f"vsi_{uuid.uuid4().hex[:10]}",
                "serviceId": apt.service_id or "",
                "name": apt.service_name,
                "price": float(apt.price or 0.0),
                "durationMinutes": int(apt.duration_minutes or 45),
                "staffId": apt.staff_id or "",
                "staffName": apt.staff_name or "",
                "status": apt.status or "confirmed",
            }
        ]
    return []


@router.post("/appointments", tags=["Appointments"])
def create_appointment(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    effective_branch_id = resolve_write_branch_id(
        user, salon.id, data.get("branchId") or data.get("branch_id"), db, fallback=""
    )
    if not effective_branch_id:
        primary_branch = (
            db.query(BranchModel)
            .filter(BranchModel.salon_id == salon.id)
            .order_by(BranchModel.created_at.asc())
            .first()
        )
        effective_branch_id = primary_branch.id if primary_branch else "Flagship"
    req_cust_id = data.get("customerId")
    cust_rec: Optional[CustomerModel] = None
    linked_st_caller = (
        resolve_linked_staff_record(db, user, salon.id, branch_id=effective_branch_id)
        if is_staff_user(user)
        else None
    )
    if req_cust_id and not str(req_cust_id).startswith("tmp_") and str(req_cust_id) != "cst_walkin":
        cust_rec = db.query(CustomerModel).filter(
            CustomerModel.id == req_cust_id,
            CustomerModel.salon_id == salon.id
        ).first()
        if not cust_rec:
            raise HTTPException(status_code=404, detail="Customer not found in this salon")
        assert_record_branch_access(user, salon.id, cust_rec.branch_id, db)
        if is_staff_user(user):
            owned_cids, owned_phones = _build_staff_customer_ownership_sets(
                db, salon.id, effective_branch_id, linked_st_caller, user
            )
            if not _is_customer_owned_by_staff(cust_rec, linked_st_caller, owned_cids, owned_phones):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access restricted: you can only book appointments for your own clients.",
                )
    date_val = data.get("date") or datetime.utcnow().strftime("%Y-%m-%d")
    raw_start = data.get("startTime") or data.get("time") or "11:00"
    duration_val = int(data.get("duration") or data.get("durationMinutes") or 45)
    start_mins = parse_time_to_minutes(raw_start)
    start_time_val = minutes_to_24h(start_mins)

    if data.get("endTime"):
        end_mins = parse_time_to_minutes(data["endTime"])
        end_time_val = minutes_to_24h(end_mins)
    else:
        end_mins = start_mins + duration_val
        end_time_val = minutes_to_24h(end_mins)

    staff_id_val = data.get("staffId", "")
    staff_name_val = data.get("staffName", "")
    if is_staff_user(user):
        linked_st_book = resolve_linked_staff_record(db, user, salon.id, branch_id=effective_branch_id)
        if not linked_st_book:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your staff profile is not linked to this branch.",
            )
        req_sid_clean = str(staff_id_val or "").strip()
        req_sname_clean = str(staff_name_val or "").strip().lower()
        if req_sid_clean and req_sid_clean.lower() != "any" and req_sid_clean != linked_st_book.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Salon staff can only create appointments under their own stylist profile.",
            )
        if req_sname_clean and req_sname_clean != "any" and req_sname_clean != (linked_st_book.name or "").strip().lower():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Salon staff can only create appointments under their own stylist profile.",
            )
        staff_id_val = linked_st_book.id
        staff_name_val = linked_st_book.name
    chair_val = int(data.get("chairNumber") or 1)

    allow_double_booking = bool(data.get("allowDoubleBooking", False))
    staff_id_val, staff_name_val = _check_and_assign_appointment_slot(
        db,
        salon,
        date_val=date_val,
        start_mins=start_mins,
        end_mins=end_mins,
        raw_start=str(data.get("time") or start_time_val),
        staff_id_val=staff_id_val,
        staff_name_val=staff_name_val,
        branch_id=effective_branch_id,
        allow_double_booking=allow_double_booking,
    )

    raw_services_list = data.get("servicesList")
    init_services: List[Dict[str, Any]] = []
    if isinstance(raw_services_list, list) and raw_services_list:
        init_services = _normalize_visit_services_list(
            db,
            salon.id,
            raw_services_list,
            fallback_staff_id=staff_id_val,
            fallback_staff_name=staff_name_val,
            fallback_status=str(data.get("status") or "confirmed"),
        )
    else:
        init_services = _normalize_visit_services_list(
            db,
            salon.id,
            [
                {
                    "serviceId": data.get("serviceId", ""),
                    "name": data.get("serviceName", "Salon Service"),
                    "price": data.get("price", 1500.0),
                    "durationMinutes": int(data.get("durationMinutes") or 45),
                    "staffId": staff_id_val,
                    "staffName": staff_name_val,
                    "status": data.get("status", "confirmed"),
                }
            ],
            fallback_staff_id=staff_id_val,
            fallback_staff_name=staff_name_val,
            fallback_status=str(data.get("status") or "confirmed"),
        )

    combined_service_name = (
        " + ".join(s["name"] for s in init_services if s.get("name"))
        if init_services
        else data.get("serviceName", "Salon Service")
    )
    combined_price = (
        round(sum(float(s.get("price") or 0.0) for s in init_services), 2)
        if isinstance(raw_services_list, list) and raw_services_list
        else float(data.get("price") or 1500.0)
    )
    combined_duration = (
        sum(int(s.get("durationMinutes") or 45) for s in init_services)
        if isinstance(raw_services_list, list) and raw_services_list
        else int(data.get("durationMinutes") or 45)
    )

    raw_cust_name = str(data.get("customerName") or "").strip()
    raw_cust_phone = str(data.get("customerPhone") or "").strip()
    is_block_slot = (
        str(data.get("status") or "").strip().lower() == "blocked"
        or str(data.get("type") or "").strip().lower() == "block"
    )
    if cust_rec is None and not is_block_slot:
        cust_rec = _upsert_salon_customer(
            db,
            salon_id=salon.id,
            branch_id=effective_branch_id,
            name=raw_cust_name,
            phone=raw_cust_phone,
            email=data.get("customerEmail"),
            gender=data.get("gender") or data.get("customerGender"),
            birthday=data.get("birthday") or data.get("dob") or data.get("dateOfBirth"),
            notes=data.get("notes"),
            preferred_staff=staff_name_val,
            assigned_staff_id=linked_st_caller.id if linked_st_caller else "",
            tags=["Walk-In"] if str(data.get("source") or "").strip().lower() == "front_desk" else ["Appointment"],
            last_visit_date=date_val,
            last_service=combined_service_name,
            caller=user,
            linked_staff=linked_st_caller,
            allow_create_without_phone=False,
        )

    final_apt_cust_id = (
        cust_rec.id
        if cust_rec
        else (data.get("customerId") or f"cst_walkin_{uuid.uuid4().hex[:6]}")
    )
    final_apt_cust_name = (
        raw_cust_name
        if (raw_cust_name and not _is_placeholder_customer_name(raw_cust_name))
        else (cust_rec.name if cust_rec else (raw_cust_name or "Walk-in Guest"))
    )
    final_apt_cust_phone = raw_cust_phone or (cust_rec.phone if cust_rec else "")

    apt = AppointmentModel(
        id=f"apt_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        branch_id=effective_branch_id,
        customer_id=final_apt_cust_id,
        customer_name=final_apt_cust_name,
        customer_phone=final_apt_cust_phone,
        staff_id=staff_id_val,
        staff_name=staff_name_val,
        service_id=data.get("serviceId") or (init_services[0].get("serviceId", "") if init_services else ""),
        service_name=combined_service_name,
        chair_number=chair_val,
        date=date_val,
        start_time=start_time_val,
        end_time=end_time_val,
        time=data.get("time") or start_time_val,
        duration_minutes=combined_duration,
        price=combined_price,
        status=data.get("status", "confirmed"),
        source=data.get("source", "front_desk"),
        services_json=json.dumps(init_services),
        notes=data.get("notes", ""),
    )
    db.add(apt)
    db.commit()
    db.refresh(apt)

    # Non-blocking queue of customer booking confirmation via Salon's own WhatsApp connection
    if apt.customer_phone:
        try:
            from app.core.models import WhatsAppConnectionModel, WhatsAppNotificationPreferenceModel
            from app.services.whatsapp import whatsapp_message_router, MessageCategory
            conn = db.query(WhatsAppConnectionModel).filter(
                WhatsAppConnectionModel.tenant_id == salon.id,
                WhatsAppConnectionModel.connection_status == "connected",
            ).first()
            if conn:
                pref = db.query(WhatsAppNotificationPreferenceModel).filter(
                    WhatsAppNotificationPreferenceModel.tenant_id == salon.id,
                    WhatsAppNotificationPreferenceModel.channel_type == "SALON",
                    WhatsAppNotificationPreferenceModel.notification_type == "BOOKING_CONFIRMATION",
                ).first()
                if not pref or pref.is_enabled:
                    msg_text = (
                        f"📅 *Booking Confirmed with {salon.name}!*\n\n"
                        f"Hello {apt.customer_name},\n"
                        f"• Service: {apt.service_name}\n"
                        f"• Stylist: {apt.staff_name}\n"
                        f"• Date & Time: {apt.date} {apt.start_time}"
                    )
                    whatsapp_message_router.enqueue_message(
                        db=db,
                        tenant_id=salon.id,
                        category=MessageCategory.BOOKING_CONFIRMATION,
                        recipient_number=apt.customer_phone,
                        customer_name=apt.customer_name,
                        message_text=msg_text,
                        template_name="ruvexi_appointment_confirmation",
                        template_params=[apt.customer_name, salon.name, apt.service_name, apt.staff_name, f"{apt.date} {apt.start_time}"],
                        idempotency_key=f"appt_confirm:{apt.id}",
                    )
        except Exception:
            pass

    apt_res = apt.to_dict()
    if cust_rec is not None:
        apt_res["customer"] = cust_rec.to_dict()
    return apt_res


@router.put("/appointments/{appointment_id}", tags=["Appointments"])
def update_appointment(
    appointment_id: str,
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """Full appointment reschedule & details update with slot/chair/staff validation."""
    user, salon = context
    apt = db.query(AppointmentModel).filter(
        AppointmentModel.id == appointment_id,
        AppointmentModel.salon_id == salon.id
    ).first()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    assert_record_branch_access(user, salon.id, apt.branch_id, db)
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=apt.branch_id)
        if not _is_appointment_owned_by_staff(apt, linked_st):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access restricted: you can only modify your own appointments.",
            )

    target_branch_id = apt.branch_id
    if data.get("branchId") or data.get("branch_id"):
        target_branch_id = resolve_authorized_branch_id(
            user, salon.id, data.get("branchId") or data.get("branch_id"), db
        ) or apt.branch_id

    new_date = str(data.get("date") or apt.date or "").strip()
    raw_start = str(data.get("startTime") or data.get("time") or apt.start_time or apt.time or "11:00").strip()
    start_mins = parse_time_to_minutes(raw_start)
    start_time_val = minutes_to_24h(start_mins)
    duration_val = int(data.get("duration") or data.get("durationMinutes") or apt.duration_minutes or 45)
    if data.get("endTime"):
        end_mins = parse_time_to_minutes(str(data["endTime"]))
    elif any(k in data for k in ("startTime", "time", "duration", "durationMinutes")) or not apt.end_time:
        end_mins = start_mins + duration_val
    else:
        end_mins = parse_time_to_minutes(str(apt.end_time))
    end_time_val = minutes_to_24h(end_mins)

    new_status = str(data.get("status") if "status" in data else (apt.status or "confirmed"))
    req_staff_id = str(data.get("staffId") if "staffId" in data else (apt.staff_id or ""))
    req_staff_name = str(data.get("staffName") if "staffName" in data else (apt.staff_name or ""))

    if normalize_appt_status(new_status) in ("confirmed", "in_service", "scheduled"):
        assigned_staff_id, assigned_staff_name = _check_and_assign_appointment_slot(
            db,
            salon,
            date_val=new_date,
            start_mins=start_mins,
            end_mins=end_mins,
            raw_start=raw_start,
            staff_id_val=req_staff_id,
            staff_name_val=req_staff_name,
            branch_id=target_branch_id if target_branch_id and target_branch_id != "Flagship" else None,
            allow_double_booking=bool(data.get("allowDoubleBooking", False)),
            exclude_appointment_id=apt.id,
        )
        apt.staff_id = assigned_staff_id
        apt.staff_name = assigned_staff_name
    else:
        if "staffId" in data: apt.staff_id = req_staff_id
        if "staffName" in data: apt.staff_name = req_staff_name

    apt.branch_id = target_branch_id
    if "date" in data: apt.date = new_date
    if any(k in data for k in ("startTime", "time", "endTime", "duration", "durationMinutes")):
        apt.start_time = start_time_val
        apt.end_time = end_time_val
        apt.duration_minutes = duration_val
        if "time" in data:
            apt.time = data["time"]
        elif "startTime" in data:
            apt.time = start_time_val
    if "chairNumber" in data: apt.chair_number = int(data["chairNumber"])
    if isinstance(data.get("servicesList"), list):
        norm_services = _normalize_visit_services_list(
            db,
            salon.id,
            data["servicesList"],
            fallback_staff_id=apt.staff_id or "",
            fallback_staff_name=apt.staff_name or "",
            fallback_status=apt.status or "in_service",
        )
        apt.services_json = json.dumps(norm_services)
        if norm_services:
            apt.service_name = " + ".join(s["name"] for s in norm_services if s.get("name"))
            apt.price = round(sum(float(s.get("price") or 0.0) for s in norm_services), 2)
            apt.duration_minutes = sum(int(s.get("durationMinutes") or 45) for s in norm_services)
    else:
        if "serviceId" in data: apt.service_id = data["serviceId"]
        if "serviceName" in data: apt.service_name = data["serviceName"]
        if "price" in data: apt.price = float(data["price"])
    if "status" in data: apt.status = new_status
    if "notes" in data: apt.notes = data["notes"]

    db.commit()
    db.refresh(apt)
    return apt.to_dict()


@router.post("/appointments/{appointment_id}/services", tags=["Appointments"])
def append_service_to_appointment(
    appointment_id: str,
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    """Appends a new service with its own assigned stylist to an ongoing customer visit."""
    user, salon = context
    apt = db.query(AppointmentModel).filter(
        AppointmentModel.id == appointment_id,
        AppointmentModel.salon_id == salon.id,
    ).first()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    assert_record_branch_access(user, salon.id, apt.branch_id, db)
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=apt.branch_id)
        if not _is_appointment_owned_by_staff(apt, linked_st):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access restricted: you can only add services to your own appointments.",
            )
        req_add_sid = str(data.get("staffId") or "").strip()
        if req_add_sid and linked_st and req_add_sid != linked_st.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Salon staff cannot assign services to another stylist.",
            )

    mark_prev_done = bool(data.get("markPreviousDone", True))
    existing_services = _read_existing_visit_services(apt)
    if mark_prev_done:
        for item in existing_services:
            if normalize_appt_status(item.get("status")) in ("confirmed", "in_service", "scheduled", "waiting"):
                item["status"] = "done"

    new_items = _normalize_visit_services_list(
        db,
        salon.id,
        [data],
        fallback_staff_id=apt.staff_id or "",
        fallback_staff_name=apt.staff_name or "",
        fallback_status=str(data.get("status") or "in_service"),
    )
    if not new_items:
        raise HTTPException(status_code=400, detail="Valid service item is required.")

    visit_services = [*existing_services, *new_items]
    apt.services_json = json.dumps(visit_services)
    apt.service_name = " + ".join(s["name"] for s in visit_services if s.get("name"))
    apt.price = round(sum(float(s.get("price") or 0.0) for s in visit_services), 2)
    apt.duration_minutes = sum(int(s.get("durationMinutes") or 45) for s in visit_services)
    if apt.start_time:
        start_m = parse_time_to_minutes(apt.start_time)
        apt.end_time = minutes_to_24h(start_m + apt.duration_minutes)
    if normalize_appt_status(apt.status) not in ("in_service", "completed"):
        apt.status = "In-Service"

    db.commit()
    db.refresh(apt)
    return apt.to_dict()


@router.put("/appointments/{appointment_id}/status", tags=["Appointments"])
def update_appointment_status(
    appointment_id: str,
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    status_val = payload.get("status", "confirmed")
    apt = db.query(AppointmentModel).filter(
        AppointmentModel.id == appointment_id,
        AppointmentModel.salon_id == salon.id
    ).first()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    assert_record_branch_access(user, salon.id, apt.branch_id, db)
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=apt.branch_id)
        if not _is_appointment_owned_by_staff(apt, linked_st):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access restricted: you can only update your own appointments.",
            )

    was_active = normalize_appt_status(apt.status) in ("confirmed", "in_service", "scheduled")
    will_be_active = normalize_appt_status(status_val) in ("confirmed", "in_service", "scheduled")
    if not was_active and will_be_active and not bool(payload.get("allowDoubleBooking", False)):
        start_mins = parse_time_to_minutes(apt.start_time or apt.time or "11:00")
        end_mins = (
            parse_time_to_minutes(apt.end_time)
            if apt.end_time
            else (start_mins + int(apt.duration_minutes or 45))
        )
        _check_and_assign_appointment_slot(
            db,
            salon,
            date_val=apt.date,
            start_mins=start_mins,
            end_mins=end_mins,
            raw_start=apt.time or apt.start_time or "11:00",
            staff_id_val=apt.staff_id or "",
            staff_name_val=apt.staff_name or "",
            branch_id=apt.branch_id if apt.branch_id and apt.branch_id != "Flagship" else None,
            allow_double_booking=False,
            exclude_appointment_id=apt.id,
        )

    apt.status = status_val
    if "chairNumber" in payload:
        apt.chair_number = int(payload["chairNumber"])

    db.commit()
    db.refresh(apt)
    return apt.to_dict()


@router.delete("/appointments/{appointment_id}", tags=["Appointments"])
def delete_appointment(
    appointment_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    apt = db.query(AppointmentModel).filter(
        AppointmentModel.id == appointment_id,
        AppointmentModel.salon_id == salon.id
    ).first()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    assert_record_branch_access(user, salon.id, apt.branch_id, db)
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=apt.branch_id)
        if not _is_appointment_owned_by_staff(apt, linked_st):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access restricted: you can only delete your own appointments.",
            )
    db.delete(apt)
    db.commit()
    return {"success": True, "id": appointment_id}


# ============================================================================
# POS Billing, Checkout & Server-Recalculated Invoices
# ============================================================================
@router.get("/invoices", tags=["Invoices"])
def get_invoices(
    branch_id: Optional[str] = Query(None),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    query = db.query(InvoiceModel).filter(InvoiceModel.salon_id == salon.id)
    invoices = query.order_by(InvoiceModel.id.desc()).all()
    invoices = filter_branch_scoped_records(invoices, effective_branch_id)
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=effective_branch_id)
        invoices = [inv for inv in invoices if _is_invoice_owned_by_staff(inv, linked_st, user)]
    return [inv.to_dict() for inv in invoices]


@router.get("/invoices/{invoice_id}", tags=["Invoices"])
def get_invoice_by_id(
    invoice_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    invoice = db.query(InvoiceModel).filter(
        InvoiceModel.id == invoice_id,
        InvoiceModel.salon_id == salon.id
    ).first()
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")
    assert_record_branch_access(user, salon.id, invoice.branch_id, db)
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=invoice.branch_id)
        if not _is_invoice_owned_by_staff(invoice, linked_st, user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access restricted: you can only view your own invoices.",
            )
    return invoice.to_dict()


@router.post("/invoices", tags=["Invoices"])
def create_invoice(
    request: Request,
    background_tasks: BackgroundTasks,
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """
    Creates POS invoice with server-side authoritative catalog pricing, Decimal arithmetic,
    discount authorization, atomic inventory/wallet deductions, and idempotency protection.
    """
    user, salon = context
    salon_id = salon.id
    effective_branch_id = resolve_write_branch_id(
        user, salon_id, data.get("branchId") or data.get("branch_id"), db, fallback=""
    )
    staff_caller = assert_billing_mode_allows_caller(user, salon, effective_branch_id, db)
    if staff_caller:
        staff_branch = resolve_branch_for_staff(
            db, salon_id, effective_branch_id or staff_caller.branch_id
        )
        assert_staff_can_bill_with_geofence(db, salon, staff_branch, staff_caller, data)
        req_apt_id = str(data.get("appointmentId") or "").strip()
        if req_apt_id:
            apt_chk = db.query(AppointmentModel).filter(
                AppointmentModel.id == req_apt_id,
                AppointmentModel.salon_id == salon_id,
            ).first()
            if not apt_chk:
                raise HTTPException(status_code=404, detail="Appointment not found")
            assert_record_branch_access(user, salon_id, apt_chk.branch_id, db)
            if not _is_appointment_owned_by_staff(apt_chk, staff_caller):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access restricted: you can only bill your own appointments.",
                )

    idempotency_key = (
        request.headers.get("Idempotency-Key") or data.get("idempotencyKey") or ""
    ).strip() or None
    if idempotency_key:
        existing_inv = db.query(InvoiceModel).filter(
            InvoiceModel.salon_id == salon_id,
            InvoiceModel.idempotency_key == idempotency_key,
        ).first()
        if existing_inv:
            return existing_inv.to_dict()

    clean_slug = "".join(c for c in (salon.slug or salon.name or "MAIN") if c.isalnum())[:6].upper() or "MAIN"
    year = datetime.utcnow().year

    inv_number = data.get("invoiceNumber")
    # Verify inv_number is provided and does not collide with ANY invoice across the entire database
    if not inv_number or db.query(InvoiceModel).filter(
        InvoiceModel.invoice_number == inv_number
    ).first():
        inv_number = f"RVX-{clean_slug}-{year}-{datetime.utcnow().strftime('%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"

    raw_items = data.get("items") or []
    if not isinstance(raw_items, list) or len(raw_items) == 0:
        raise HTTPException(status_code=400, detail="Invoice must contain at least one valid service or product item.")

    # Resolve authoritative prices & validate quantities from DB catalog (never trust client price or subtotal)
    computed_subtotal_dec = Decimal("0.00")
    normalized_items: List[Dict[str, Any]] = []
    agg_needed_by_inv_id: Dict[str, int] = {}
    inv_cache: Dict[str, InventoryModel] = {}
    product_deductions: List[tuple[InventoryModel, int]] = []
    service_consumables: List[tuple[ServiceModel, InventoryModel, int]] = []

    for itm in raw_items:
        if not isinstance(itm, dict):
            raise HTTPException(status_code=400, detail="Invalid line item format.")
        try:
            raw_qty = itm.get("quantity") if itm.get("quantity") is not None else itm.get("qty")
            qty = int(raw_qty if raw_qty is not None else 1)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Invalid item quantity.")
        if qty <= 0:
            raise HTTPException(status_code=400, detail="Item quantity must be at least 1.")

        item_type = str(itm.get("type") or "service").strip().lower()
        item_id = str(itm.get("id") or itm.get("productId") or "").strip()
        item_name = str(itm.get("name") or "").strip()

        if item_type == "product":
            if not item_id:
                raise HTTPException(status_code=400, detail="Product item must include a valid inventory ID.")
            inv_item = inv_cache.get(item_id) or apply_for_update(
                db.query(InventoryModel).filter(
                    InventoryModel.id == item_id,
                    InventoryModel.salon_id == salon_id,
                ),
                db,
            ).first()
            if not inv_item:
                raise HTTPException(status_code=404, detail=f"Inventory product '{item_id}' not found in this salon.")
            inv_cache[inv_item.id] = inv_item
            agg_needed_by_inv_id[inv_item.id] = agg_needed_by_inv_id.get(inv_item.id, 0) + qty
            unit_price_dec = quantize_money(to_decimal(inv_item.retail_price or inv_item.selling_price, "0.00"))
            product_deductions.append((inv_item, qty))
            norm_itm = dict(itm)
            norm_itm["id"] = inv_item.id
            norm_itm["name"] = inv_item.name
            norm_itm["type"] = "product"
            norm_itm["quantity"] = qty
            norm_itm["price"] = float(unit_price_dec)
            normalized_items.append(norm_itm)
        else:
            srv = None
            if item_id:
                srv = db.query(ServiceModel).filter(
                    ServiceModel.id == item_id,
                    ServiceModel.salon_id == salon_id,
                ).first()
            if not srv and item_name:
                srv = db.query(ServiceModel).filter(
                    func.lower(func.trim(ServiceModel.name)) == item_name.lower(),
                    ServiceModel.salon_id == salon_id,
                ).first()
            if not srv:
                if item_id.startswith("custom_") and item_name:
                    custom_price_dec = quantize_money(to_decimal(itm.get("price") or itm.get("unitPrice"), "0.00"))
                    if custom_price_dec <= Decimal("0.00"):
                        raise HTTPException(status_code=400, detail="Custom service price must be greater than zero.")
                    norm_itm = dict(itm)
                    norm_itm["id"] = item_id
                    norm_itm["name"] = item_name[:128]
                    norm_itm["type"] = "service"
                    norm_itm["quantity"] = qty
                    norm_itm["price"] = float(custom_price_dec)
                    normalized_items.append(norm_itm)
                    computed_subtotal_dec = quantize_money(computed_subtotal_dec + (custom_price_dec * Decimal(qty)))
                    continue
                raise HTTPException(
                    status_code=404,
                    detail=f"Service '{item_id or item_name}' not found in this salon's catalog."
                )
            srv_price = (
                srv.get_branch_prices().get(effective_branch_id, srv.price)
                if effective_branch_id
                else srv.price
            )
            unit_price_dec = quantize_money(to_decimal(srv_price, "0.00"))
            if srv.material_item_id:
                stock_item = inv_cache.get(srv.material_item_id) or apply_for_update(
                    db.query(InventoryModel).filter(
                        InventoryModel.id == srv.material_item_id,
                        InventoryModel.salon_id == salon_id,
                    ),
                    db,
                ).first()
                if stock_item:
                    inv_cache[stock_item.id] = stock_item
                    qty_to_deduct = max(1, int(srv.material_quantity or 1)) * qty
                    agg_needed_by_inv_id[stock_item.id] = agg_needed_by_inv_id.get(stock_item.id, 0) + qty_to_deduct
                    service_consumables.append((srv, stock_item, qty_to_deduct))
            norm_itm = dict(itm)
            norm_itm["id"] = srv.id
            norm_itm["name"] = srv.name
            norm_itm["type"] = "service"
            norm_itm["quantity"] = qty
            norm_itm["price"] = float(unit_price_dec)
            normalized_items.append(norm_itm)

        computed_subtotal_dec = quantize_money(computed_subtotal_dec + (unit_price_dec * Decimal(qty)))

    for inv_id, total_needed in agg_needed_by_inv_id.items():
        inv_obj = inv_cache[inv_id]
        available = int(inv_obj.current_stock or 0)
        if available < total_needed:
            raise HTTPException(
                status_code=400,
                detail=f"Insufficient stock for '{inv_obj.name}'. Available: {available}, requested: {total_needed}."
            )

    if staff_caller:
        for norm_itm in normalized_items:
            itm_sid = str(norm_itm.get("staffId") or "").strip()
            itm_sname = str(norm_itm.get("staffName") or "").strip().lower()
            if itm_sid and itm_sid != staff_caller.id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Staff self-billing can only bill under your own stylist profile.",
                )
            if itm_sname and itm_sname != (staff_caller.name or "").strip().lower():
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Staff self-billing can only bill under your own stylist profile.",
                )
            if isinstance(norm_itm.get("staffList"), list) and len(norm_itm["staffList"]) > 0:
                for st_entry in norm_itm["staffList"]:
                    if isinstance(st_entry, dict):
                        esid = str(st_entry.get("staffId") or "").strip()
                        if esid and esid != staff_caller.id:
                            raise HTTPException(
                                status_code=status.HTTP_403_FORBIDDEN,
                                detail="Staff self-billing cannot credit other stylists on an invoice.",
                            )
            norm_itm["staffId"] = staff_caller.id
            norm_itm["staffName"] = staff_caller.name

    items = normalized_items
    computed_subtotal = float(computed_subtotal_dec)

    # Validated discount (Decimal-safe, negative/excessive rejected, receptionist >20% requires manager)
    discount_percent_dec = to_decimal(data.get("discountPercent"), "0.00")
    raw_discount_amt = data.get("discountAmount") if data.get("discountAmount") is not None else data.get("discount")
    discount_amount_dec = quantize_money(to_decimal(raw_discount_amt, "0.00"))

    if discount_percent_dec < Decimal("0.00") or discount_amount_dec < Decimal("0.00"):
        raise HTTPException(status_code=400, detail="Discount cannot be negative.")
    if discount_percent_dec > Decimal("100.00"):
        raise HTTPException(status_code=400, detail="Discount percentage cannot exceed 100%.")
    if discount_percent_dec > Decimal("0.00"):
        discount_amount_dec = quantize_money((computed_subtotal_dec * discount_percent_dec) / Decimal("100.00"))
    if discount_amount_dec > computed_subtotal_dec:
        raise HTTPException(status_code=400, detail="Discount amount cannot exceed invoice subtotal.")

    discount_percent = float(discount_percent_dec)
    discount_amount = float(discount_amount_dec)
    taxable_amount_dec = max(Decimal("0.00"), quantize_money(computed_subtotal_dec - discount_amount_dec))

    # Loyalty points redemption
    try:
        points_redeemed = int(data.get("loyaltyPointsRedeemed") or data.get("pointsRedeemed") or 0)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid loyalty points value.")
    if points_redeemed < 0:
        raise HTTPException(status_code=400, detail="Loyalty points redeemed cannot be negative.")
    points_discount_dec = Decimal("0.00")

    cust_id = data.get("customerId")
    cust_name = str(data.get("customerName") or "").strip()
    cust_phone = str(data.get("customerPhone") or "").strip()
    cust = None
    if cust_id and not str(cust_id).startswith("tmp_") and str(cust_id) != "cst_walkin":
        cust = apply_for_update(
            db.query(CustomerModel).filter(
                CustomerModel.id == cust_id,
                CustomerModel.salon_id == salon_id
            ),
            db,
        ).first()
        if not cust:
            raise HTTPException(status_code=404, detail="Customer not found in this salon")
        assert_record_branch_access(user, salon_id, cust.branch_id, db)
        if staff_caller:
            owned_cids, owned_phones = _build_staff_customer_ownership_sets(
                db, salon_id, effective_branch_id, staff_caller, user
            )
            if not _is_customer_owned_by_staff(cust, staff_caller, owned_cids, owned_phones):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access restricted: you can only bill your own clients.",
                )

    # Look up by canonical phone digits or create without duplicate if not found by ID
    if not cust:
        cust = _upsert_salon_customer(
            db,
            salon_id=salon_id,
            branch_id=effective_branch_id,
            name=cust_name,
            phone=cust_phone,
            email=data.get("customerEmail"),
            gender=data.get("gender") or data.get("customerGender") or "Female",
            birthday=data.get("birthday") or data.get("dob") or data.get("customerDob") or "",
            notes="Auto-registered during checkout",
            preferred_staff=staff_caller.name if staff_caller else "",
            assigned_staff_id=staff_caller.id if staff_caller else "",
            tags=["Client"],
            caller=user,
            linked_staff=staff_caller,
            allow_create_without_phone=True,
            lock_row=True,
        )

    requested_status = str(data.get("status") or data.get("paymentStatus") or "paid").strip().lower()
    if requested_status not in ("paid", "pending"):
        raise HTTPException(status_code=400, detail="Invalid initial invoice status. Allowed: 'paid' or 'pending'.")

    membership_discount_percent = 0.0
    membership_discount_amount = 0.0
    membership_tier_snapshot = ""
    if cust:
        active_mem = get_active_customer_membership(db, salon_id, cust.id)
        mem_branch_ok = True
        if active_mem and effective_branch_id and active_mem.plan_id:
            mem_plan = db.query(MembershipPlanModel).filter(
                MembershipPlanModel.id == active_mem.plan_id,
                MembershipPlanModel.salon_id == salon_id,
            ).first()
            if mem_plan and not mem_plan.all_branches and (mem_plan.branch_id or "").strip() and mem_plan.branch_id != effective_branch_id:
                mem_branch_ok = False
        if (
            active_mem
            and mem_branch_ok
            and float(active_mem.discount_percent or 0.0) > 0.0
            and discount_percent_dec == Decimal("0.00")
            and discount_amount_dec == Decimal("0.00")
            and data.get("applyMembershipDiscount") is not False
        ):
            mem_pct_dec = quantize_money(to_decimal(active_mem.discount_percent, "0.00"))
            mem_amt_dec = quantize_money((computed_subtotal_dec * mem_pct_dec) / Decimal("100.00"))
            discount_percent_dec = mem_pct_dec
            discount_amount_dec = mem_amt_dec
            discount_percent = float(mem_pct_dec)
            discount_amount = float(mem_amt_dec)
            membership_discount_percent = discount_percent
            membership_discount_amount = discount_amount
            membership_tier_snapshot = active_mem.plan_name or active_mem.tier_code or cust.vip_tier or ""
            taxable_amount_dec = max(Decimal("0.00"), quantize_money(computed_subtotal_dec - discount_amount_dec))

    loy_cfg_row = get_loyalty_config_row(db, salon_id)
    point_value_dec = (
        to_decimal(loy_cfg_row.point_value_inr, "1.00")
        if (loy_cfg_row and loy_cfg_row.point_value_inr and float(loy_cfg_row.point_value_inr) > 0)
        else Decimal("1.00")
    )
    if points_redeemed > 0 and cust:
        if loy_cfg_row is not None:
            if not loy_cfg_row.is_enabled:
                raise HTTPException(status_code=400, detail="Loyalty redemption is disabled for this salon.")
            min_pts = int(loy_cfg_row.min_redeem_points or 0)
            if min_pts > 0 and points_redeemed < min_pts:
                raise HTTPException(
                    status_code=400,
                    detail=f"Minimum {min_pts} loyalty points required to redeem.",
                )
            max_pct = to_decimal(loy_cfg_row.max_redeem_percent if loy_cfg_row.max_redeem_percent is not None else 100, "100.00")
            max_redeem_inr = quantize_money((taxable_amount_dec * max_pct) / Decimal("100.00"))
        else:
            max_redeem_inr = taxable_amount_dec
        actual_redeem = min(points_redeemed, int(cust.loyalty_points or 0))
        max_pts_for_taxable = int((max_redeem_inr / point_value_dec)) if point_value_dec > Decimal("0") else actual_redeem
        points_redeemed = min(actual_redeem, max_pts_for_taxable)
        points_discount_dec = min(quantize_money(Decimal(points_redeemed) * point_value_dec), max_redeem_inr)
        taxable_amount_dec = max(Decimal("0.00"), quantize_money(taxable_amount_dec - points_discount_dec))
        if requested_status == "paid" and points_redeemed > 0:
            updated_pts = db.query(CustomerModel).filter(
                CustomerModel.id == cust.id,
                CustomerModel.salon_id == salon_id,
                CustomerModel.loyalty_points >= points_redeemed,
            ).update(
                {CustomerModel.loyalty_points: CustomerModel.loyalty_points - points_redeemed},
                synchronize_session=False,
            )
            if updated_pts != 1:
                raise HTTPException(status_code=400, detail="Insufficient loyalty points balance.")
            db.refresh(cust)
    else:
        points_redeemed = 0

    points_discount = float(points_discount_dec)

    # Server-authoritative GST (ignores client taxPercent / taxAmount / gstAmount; preserves 0% tax model)
    tax_percent = 0.0
    tax_amount_dec = Decimal("0.00")
    tax_amount = 0.0
    cgst = 0.0
    sgst = 0.0

    tip_amount_dec = quantize_money(to_decimal(data.get("tipAmount"), "0.00"))
    if tip_amount_dec < Decimal("0.00"):
        raise HTTPException(status_code=400, detail="Tip amount cannot be negative.")
    tip_amount = float(tip_amount_dec)

    grand_total_dec = quantize_money(taxable_amount_dec + tax_amount_dec + tip_amount_dec)
    grand_total = float(grand_total_dec)

    # Infer top-level staff_id/staff_name from items if omitted
    top_staff_id = staff_caller.id if staff_caller else str(data.get("staffId") or "").strip()
    top_staff_name = staff_caller.name if staff_caller else str(data.get("staffName") or "").strip()
    if not top_staff_id and items:
        first_with_staff = next((itm for itm in items if itm.get("staffId") or itm.get("staffName")), None)
        if first_with_staff:
            top_staff_id = str(first_with_staff.get("staffId") or "")
            top_staff_name = top_staff_name or str(first_with_staff.get("staffName") or "")

    invoice = InvoiceModel(
        id=f"inv_{uuid.uuid4().hex[:12]}",
        salon_id=salon_id,
        branch_id=effective_branch_id,
        invoice_number=inv_number,
        customer_id=cust.id if cust else data.get("customerId", "cst_walkin"),
        customer_name=cust.name if cust else (cust_name or "Walk-in Guest"),
        customer_phone=cust.phone if cust else cust_phone,
        staff_id=top_staff_id,
        staff_name=top_staff_name,
        items_json=json.dumps(items),
        subtotal=computed_subtotal,
        discount_percent=discount_percent,
        discount_amount=discount_amount,
        points_redeemed=points_redeemed,
        points_discount=points_discount,
        tip_amount=tip_amount,
        membership_discount_percent=membership_discount_percent,
        membership_discount_amount=membership_discount_amount,
        membership_tier_snapshot=membership_tier_snapshot,
        tax_percent=tax_percent,
        cgst=cgst,
        sgst=sgst,
        tax_amount=tax_amount,
        grand_total=grand_total,
        payment_method=data.get("paymentMethod", "CASH"),
        payment_breakdown_json=json.dumps(data.get("paymentBreakdown") or data.get("splitDetails") or {}),
        status="pending",
        notes=data.get("notes", ""),
        idempotency_key=idempotency_key,
        date=data.get("date") or datetime.utcnow().strftime("Today, %I:%M %p"),
    )
    db.add(invoice)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            existing_inv = db.query(InvoiceModel).filter(
                InvoiceModel.salon_id == salon_id,
                InvoiceModel.idempotency_key == idempotency_key,
            ).first()
            if existing_inv:
                return existing_inv.to_dict()
        raise

    raw_method = str(data.get("paymentMethod") or "CASH").upper()
    if "SPLIT" in raw_method:
        payment_method = "SPLIT"
    elif "CASH" in raw_method:
        payment_method = "CASH"
    elif "UPI" in raw_method:
        payment_method = "UPI"
    elif "WALLET" in raw_method:
        payment_method = "WALLET"
    else:
        payment_method = raw_method

    split_breakdown = data.get("paymentBreakdown") or data.get("splitDetails") or {}

    # Resolve effective UPI for this invoice's branch (branch UPI overrides salon UPI)
    _invoice_branch = db.query(BranchModel).filter(
        BranchModel.id == effective_branch_id,
        BranchModel.salon_id == salon_id
    ).first() if effective_branch_id else None
    effective_upi_vpa, effective_upi_payee = _resolve_upi(_invoice_branch, salon)

    if requested_status == "paid":
        amount_received = grand_total
        change_given = 0.0

        if payment_method == "SPLIT":
            cash_part_dec = quantize_money(to_decimal(split_breakdown.get("cash"), "0.00"))
            upi_part_dec = quantize_money(to_decimal(split_breakdown.get("upi"), "0.00"))
            card_part_dec = quantize_money(to_decimal(split_breakdown.get("card"), "0.00"))
            wallet_part_dec = quantize_money(to_decimal(split_breakdown.get("wallet"), "0.00"))
            if any(p < Decimal("0.00") for p in (cash_part_dec, upi_part_dec, card_part_dec, wallet_part_dec)):
                raise HTTPException(status_code=400, detail="Split payment amounts cannot be negative.")

            split_sum_dec = quantize_money(cash_part_dec + upi_part_dec + card_part_dec + wallet_part_dec)
            if split_sum_dec <= Decimal("0.00"):
                raise HTTPException(status_code=400, detail="Split payment requires an explicit non-zero payment breakdown.")
            if split_sum_dec < grand_total_dec:
                raise HTTPException(
                    status_code=400,
                    detail=f"Split payment breakdown (₹{float(split_sum_dec):,.2f}) is less than grand total (₹{grand_total:,.2f})."
                )
            if cash_part_dec == Decimal("0.00") and split_sum_dec > grand_total_dec:
                raise HTTPException(
                    status_code=400,
                    detail="Non-cash split payment cannot exceed invoice grand total."
                )
            if upi_part_dec > Decimal("0.00") and (not effective_upi_vpa):
                raise HTTPException(status_code=400, detail="UPI is disabled or unconfigured for the UPI portion of this split bill.")
            if wallet_part_dec > Decimal("0.00"):
                if not cust:
                    raise HTTPException(status_code=400, detail="Wallet split payment requires a registered salon customer.")
                bal_before = quantize_money(to_decimal(cust.wallet_balance, "0.00"))
                updated_rows = db.query(CustomerModel).filter(
                    CustomerModel.id == cust.id,
                    CustomerModel.salon_id == salon_id,
                    CustomerModel.wallet_balance >= float(wallet_part_dec),
                ).update(
                    {CustomerModel.wallet_balance: CustomerModel.wallet_balance - float(wallet_part_dec)},
                    synchronize_session=False,
                )
                if updated_rows == 0:
                    raise HTTPException(status_code=400, detail="Insufficient customer wallet balance for split portion.")
                db.refresh(cust)
                bal_after = quantize_money(to_decimal(cust.wallet_balance, "0.00"))
                db.add(WalletTransactionModel(
                    salon_id=salon_id,
                    customer_id=cust.id,
                    invoice_id=invoice.id,
                    txn_type="debit",
                    amount=float(wallet_part_dec),
                    balance_before=float(bal_before),
                    balance_after=float(bal_after),
                    idempotency_key=f"inv_debit:{invoice.id}",
                    performed_by_user_id=user.id if user else None,
                    performed_by_name=user.name if user else "POS Checkout",
                    notes=f"Split invoice {inv_number}",
                ))
            amount_received = float(split_sum_dec)
            change_given = max(0.0, float(quantize_money(split_sum_dec - grand_total_dec)))
            txn_ref = str(data.get("transactionReference") or f"BC-TXN-SPLIT-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}").strip()
            verification_method = "split_counter_verification"
        elif payment_method == "CASH":
            if not salon.cash_enabled:
                raise HTTPException(status_code=400, detail="Cash payment is currently disabled for this salon.")
            raw_amt = data.get("amountReceived") if data.get("amountReceived") is not None else (data.get("amountTendered") if data.get("amountTendered") is not None else grand_total)
            amt_rec_dec = quantize_money(to_decimal(raw_amt, "0.00"))
            if amt_rec_dec < Decimal("0.00"):
                raise HTTPException(status_code=400, detail="Cash amount received must be non-negative.")
            if amt_rec_dec < grand_total_dec:
                raise HTTPException(
                    status_code=400,
                    detail=f"Insufficient cash received. Final payable amount is ₹{grand_total:,.2f}, but only ₹{float(amt_rec_dec):,.2f} received."
                )
            amount_received = float(amt_rec_dec)
            change_given = float(quantize_money(amt_rec_dec - grand_total_dec))
            txn_ref = data.get("transactionReference") or f"BC-TXN-CASH-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
            verification_method = "manual_cash_counter"
        elif payment_method == "UPI":
            if not effective_upi_vpa:
                raise HTTPException(
                    status_code=400,
                    detail="UPI payment is disabled or unconfigured for this salon/branch."
                )
            if data.get("amountReceived") is not None:
                amt_rec_dec = quantize_money(to_decimal(data.get("amountReceived"), "0.00"))
                if amt_rec_dec != grand_total_dec:
                    raise HTTPException(
                        status_code=400,
                        detail=f"UPI payment amount (₹{float(amt_rec_dec):,.2f}) must equal grand total (₹{grand_total:,.2f})."
                    )
            provided_ref = str(data.get("transactionReference") or data.get("upiReference") or data.get("paymentReference") or "").strip()
            if provided_ref and not provided_ref.startswith("BC-"):
                duplicate_payment = db.query(PaymentModel).filter(
                    PaymentModel.salon_id == salon_id,
                    PaymentModel.status == "completed",
                    PaymentModel.provider_ref_id == provided_ref,
                ).first()
                if duplicate_payment:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Duplicate Bank Reference / UTR '{provided_ref}' detected. This reference was already used for another paid bill."
                    )
            txn_ref = provided_ref or f"BC-TXN-UPI-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
            verification_method = "manual_receptionist_upi_verification"
        elif payment_method == "WALLET":
            if not cust:
                raise HTTPException(status_code=400, detail="Wallet payment requires a registered salon customer.")
            bal_before = quantize_money(to_decimal(cust.wallet_balance, "0.00"))
            if bal_before < grand_total_dec:
                raise HTTPException(
                    status_code=400,
                    detail=f"Insufficient wallet balance. Customer has ₹{float(bal_before):,.2f}, required: ₹{grand_total:,.2f}."
                )
            updated_rows = db.query(CustomerModel).filter(
                CustomerModel.id == cust.id,
                CustomerModel.salon_id == salon_id,
                CustomerModel.wallet_balance >= float(grand_total_dec),
            ).update(
                {CustomerModel.wallet_balance: CustomerModel.wallet_balance - float(grand_total_dec)},
                synchronize_session=False,
            )
            if updated_rows == 0:
                raise HTTPException(status_code=400, detail="Insufficient wallet balance.")
            db.refresh(cust)
            bal_after = quantize_money(to_decimal(cust.wallet_balance, "0.00"))
            db.add(WalletTransactionModel(
                salon_id=salon_id,
                customer_id=cust.id,
                invoice_id=invoice.id,
                txn_type="debit",
                amount=grand_total,
                balance_before=float(bal_before),
                balance_after=float(bal_after),
                idempotency_key=f"inv_debit:{invoice.id}",
                performed_by_user_id=user.id if user else None,
                performed_by_name=user.name if user else "POS Checkout",
                notes=f"Wallet invoice {inv_number}",
            ))
            amount_received = grand_total
            change_given = 0.0
            txn_ref = data.get("transactionReference") or f"BC-TXN-WALLET-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
            verification_method = "prepaid_customer_wallet"
        else:
            if data.get("amountReceived") is not None:
                amt_rec_dec = quantize_money(to_decimal(data.get("amountReceived"), "0.00"))
                if amt_rec_dec != grand_total_dec:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Payment amount (₹{float(amt_rec_dec):,.2f}) must equal grand total (₹{grand_total:,.2f})."
                    )
            txn_ref = data.get("transactionReference") or f"BC-TXN-{payment_method}-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
            verification_method = "manual_counter"

        # Record payment entry
        payment = PaymentModel(
            id=f"pay_{uuid.uuid4().hex[:12]}",
            salon_id=salon_id,
            invoice_id=invoice.id,
            amount=grand_total,
            currency="INR",
            method=payment_method,
            status="completed",
            provider_ref_id=txn_ref,
            verification_method=verification_method,
            verified_by_user_id=user.id if user else None,
            verified_by_name=user.name if user else "Front Desk Staff",
            amount_received=amount_received,
            change_given=change_given,
            upi_vpa_snapshot=effective_upi_vpa if payment_method == "UPI" else None,
            upi_payee_name_snapshot=effective_upi_payee if payment_method == "UPI" else None,
            upi_uri_snapshot=generate_upi_payment_uri(effective_upi_vpa, effective_upi_payee, grand_total, inv_number) if payment_method == "UPI" and effective_upi_vpa else None,
            notes=data.get("notes", ""),
            audit_metadata_json=json.dumps({"ip": "127.0.0.1", "user_role": user.role if user else "STAFF", "timestamp": datetime.utcnow().isoformat()}),
            created_at=datetime.utcnow(),
            confirmed_at=datetime.utcnow(),
        )
        db.add(payment)

        invoice.status = "paid"
        invoice.payment_method = payment_method
        invoice.amount_received = amount_received
        invoice.change_given = change_given
        invoice.payment_reference = txn_ref
        invoice.verified_by_name = user.name if user else "Front Desk Staff"
        invoice.verified_by_user_id = user.id if user else None
        invoice.paid_at = datetime.utcnow()

        # Credit customer visits & loyalty points (persisting original points_earned)
        if cust:
            active_mem = get_active_customer_membership(db, salon_id, cust.id)
            points_mult = float(active_mem.points_multiplier or 1.0) if active_mem else 1.0
            loyalty_enabled = True if loy_cfg_row is None else bool(loy_cfg_row.is_enabled)
            awarded_pts = calculate_salon_loyalty_earn_points(
                db, salon_id, grand_total_dec, default_rate=LOYALTY_EARN_RATE, points_multiplier=points_mult
            )
            invoice.points_earned = awarded_pts
            cust.total_visits = int(cust.total_visits or 0) + 1
            cust.visits_count = cust.total_visits
            cust.total_spend = float(quantize_money(to_decimal(cust.total_spend, "0.00") + grand_total_dec))
            cust.total_spent = cust.total_spend
            cust.loyalty_points = int(cust.loyalty_points or 0) + awarded_pts
            cust.loyalty_lifetime_points = int(cust.loyalty_lifetime_points or 0) + awarded_pts
            stamp_inc = 1 if (loyalty_enabled and grand_total_dec > Decimal("0.00")) else 0
            cust.loyalty_stamps = int(cust.loyalty_stamps or 0) + stamp_inc
            cust.last_visit_date = datetime.utcnow().strftime("%Y-%m-%d")
            ensure_customer_loyalty_card_number(db, cust)
            if points_redeemed > 0:
                record_loyalty_transaction(
                    db,
                    salon_id=salon_id,
                    branch_id=effective_branch_id or "",
                    customer=cust,
                    txn_type="redeem",
                    points_delta=-points_redeemed,
                    invoice_id=invoice.id,
                    description=f"Redeemed on invoice {inv_number}",
                    performed_by_user_id=user.id if user else None,
                    performed_by_name=user.name if user else "POS Checkout",
                )
            if awarded_pts > 0 or stamp_inc > 0:
                record_loyalty_transaction(
                    db,
                    salon_id=salon_id,
                    branch_id=effective_branch_id or "",
                    customer=cust,
                    txn_type="earn",
                    points_delta=awarded_pts,
                    stamps_delta=stamp_inc,
                    invoice_id=invoice.id,
                    description=f"Earned on invoice {inv_number}",
                    performed_by_user_id=user.id if user else None,
                    performed_by_name=user.name if user else "POS Checkout",
                )

        # Atomically deduct retail inventory and service consumable material, and log in inventory ledger
        from app.services.push_service import queue_low_stock_alert_if_crossed, stock_percentage_for_item
        _low_stock_alerts: List[Dict[str, Any]] = []
        for inv_item, qty in product_deductions:
            prev_stock = int(inv_item.current_stock or 0)
            prev_pct = stock_percentage_for_item(inv_item, prev_stock)
            updated_inv = db.query(InventoryModel).filter(
                InventoryModel.id == inv_item.id,
                InventoryModel.salon_id == salon_id,
                InventoryModel.current_stock >= qty,
            ).update(
                {InventoryModel.current_stock: InventoryModel.current_stock - qty},
                synchronize_session=False,
            )
            if updated_inv == 0:
                raise HTTPException(status_code=400, detail=f"Insufficient stock for '{inv_item.name}'.")
            db.refresh(inv_item)
            if not inv_item.baseline_stock or int(inv_item.baseline_stock or 0) <= 0:
                inv_item.baseline_stock = prev_stock
                db.flush()
            new_pct = stock_percentage_for_item(inv_item, int(inv_item.current_stock or 0))
            if prev_pct >= 30 and new_pct < 30:
                _low_stock_alerts.append({
                    "item_id": inv_item.id,
                    "item_name": inv_item.name,
                    "prev_pct": prev_pct,
                    "new_pct": new_pct,
                    "new_stock": int(inv_item.current_stock or 0),
                    "unit": str(inv_item.unit or "pcs"),
                    "branch_id": getattr(inv_item, "branch_id", None) or effective_branch_id or None,
                })
            db.add(InventoryLedgerModel(
                salon_id=salon_id,
                item_id=inv_item.id,
                item_name=inv_item.name,
                change_qty=-qty,
                previous_stock=prev_stock,
                new_stock=inv_item.current_stock,
                reason=f"sale_invoice_{inv_number}",
                performed_by=data.get("staffName") or "POS Checkout"
            ))

        for srv, stock_item, qty_to_deduct in service_consumables:
            prev_stock = int(stock_item.current_stock or 0)
            prev_pct = stock_percentage_for_item(stock_item, prev_stock)
            updated_inv = db.query(InventoryModel).filter(
                InventoryModel.id == stock_item.id,
                InventoryModel.salon_id == salon_id,
                InventoryModel.current_stock >= qty_to_deduct,
            ).update(
                {InventoryModel.current_stock: InventoryModel.current_stock - qty_to_deduct},
                synchronize_session=False,
            )
            if updated_inv == 0:
                raise HTTPException(status_code=400, detail=f"Insufficient consumable stock for '{srv.name}'.")
            db.refresh(stock_item)
            if not stock_item.baseline_stock or int(stock_item.baseline_stock or 0) <= 0:
                stock_item.baseline_stock = prev_stock
                db.flush()
            new_pct = stock_percentage_for_item(stock_item, int(stock_item.current_stock or 0))
            if prev_pct >= 30 and new_pct < 30:
                _low_stock_alerts.append({
                    "item_id": stock_item.id,
                    "item_name": stock_item.name,
                    "prev_pct": prev_pct,
                    "new_pct": new_pct,
                    "new_stock": int(stock_item.current_stock or 0),
                    "unit": str(stock_item.unit or "pcs"),
                    "branch_id": getattr(stock_item, "branch_id", None) or effective_branch_id or None,
                })
            db.add(InventoryLedgerModel(
                salon_id=salon_id,
                item_id=stock_item.id,
                item_name=stock_item.name,
                change_qty=-qty_to_deduct,
                previous_stock=prev_stock,
                new_stock=stock_item.current_stock,
                reason=f"service_consumption_{inv_number}",
                performed_by=f"Service: {srv.name} ({data.get('staffName') or 'Staff'})"
            ))

        # Credit staff productivity & commission
        update_staff_performance_for_invoice(db, salon_id, invoice, items)

        # Update active cash register shift if open (scoped to branch, excluding WALLET from card_sales)
        _apply_invoice_settlement_to_shift(db, salon_id, invoice, payment_method, split_breakdown)
    else:
        # Save as pending payment request
        invoice.status = "pending"
        pending_payment = PaymentModel(
            id=f"pay_{uuid.uuid4().hex[:12]}",
            salon_id=salon_id,
            invoice_id=invoice.id,
            amount=grand_total,
            currency="INR",
            method=payment_method,
            status="pending",
            provider_ref_id=f"BC-TXN-PENDING-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}",
            verification_method="unconfirmed",
            amount_received=0.0,
            change_given=0.0,
            upi_vpa_snapshot=effective_upi_vpa if payment_method == "UPI" else None,
            upi_payee_name_snapshot=effective_upi_payee if payment_method == "UPI" else None,
            created_at=datetime.utcnow(),
        )
        db.add(pending_payment)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            existing_inv = db.query(InvoiceModel).filter(
                InvoiceModel.salon_id == salon_id,
                InvoiceModel.idempotency_key == idempotency_key,
            ).first()
            if existing_inv:
                return existing_inv.to_dict()
        raise
    db.refresh(invoice)

    # Queue low-stock (<30%) & opt-in invoice_created push notifications outside DB commit latency
    try:
        from app.services.push_service import create_and_dispatch_notification, queue_low_stock_alert_if_crossed

        for alert in locals().get("_low_stock_alerts", []):
            queue_low_stock_alert_if_crossed(
                salon_id=salon_id,
                background_tasks=background_tasks,
                **alert,
            )
        if invoice.status == "paid":
            background_tasks.add_task(
                create_and_dispatch_notification,
                salon_id=salon_id,
                branch_id=effective_branch_id or None,
                notification_type="invoice_created",
                title=f"New bill #{invoice.invoice_number}",
                body=f"₹{float(invoice.grand_total or 0):,.0f} • {invoice.customer_name} ({invoice.payment_method})",
                target_roles=["SALON_MANAGER"],
                data={"invoiceId": invoice.id, "route": "overview"},
                dedupe_key=f"invoice:{invoice.id}",
                dedupe_window_minutes=60,
                exclude_user_id=user.id if user else None,
            )
    except Exception:
        pass

    # Non-blocking queue of digital invoice / payment confirmation via Salon's own WhatsApp connection
    if invoice.status == "paid" and invoice.customer_phone:
        try:
            from app.core.models import WhatsAppConnectionModel, WhatsAppNotificationPreferenceModel
            from app.services.whatsapp import whatsapp_message_router, MessageCategory
            conn = db.query(WhatsAppConnectionModel).filter(
                WhatsAppConnectionModel.tenant_id == salon_id,
                WhatsAppConnectionModel.connection_status == "connected",
            ).first()
            if conn:
                pref = db.query(WhatsAppNotificationPreferenceModel).filter(
                    WhatsAppNotificationPreferenceModel.tenant_id == salon_id,
                    WhatsAppNotificationPreferenceModel.channel_type == "SALON",
                    WhatsAppNotificationPreferenceModel.notification_type == "CUSTOMER_INVOICE",
                ).first()
                if not pref or pref.is_enabled:
                    msg_text = (
                        f"✨ *Thank you for visiting {salon.name}, {invoice.customer_name}!*\n\n"
                        f"🧾 Invoice: *#{invoice.invoice_number}*\n"
                        f"💰 Amount Paid: *₹{float(invoice.grand_total or 0):,.2f}*\n"
                        f"💳 Method: {invoice.payment_method}"
                    )
                    whatsapp_message_router.enqueue_message(
                        db=db,
                        tenant_id=salon_id,
                        category=MessageCategory.CUSTOMER_INVOICE,
                        recipient_number=invoice.customer_phone,
                        customer_name=invoice.customer_name,
                        message_text=msg_text,
                        template_name="ruvexi_service_receipt",
                        template_params=[invoice.customer_name, salon.name, invoice.invoice_number, f"₹{float(invoice.grand_total or 0):,.2f}"],
                        idempotency_key=f"inv_paid:{invoice.id}",
                    )
        except Exception:
            pass
    inv_res = invoice.to_dict()
    if cust is not None:
        inv_res["customer"] = cust.to_dict()
    return inv_res


def _aggregate_invoice_inventory_needs(
    db: Session,
    salon_id: str,
    items: List[Dict[str, Any]],
) -> tuple[Dict[str, int], Dict[str, InventoryModel], Dict[str, str]]:
    """Aggregates total product and service consumable inventory quantities required for an items list."""
    needed: Dict[str, int] = {}
    inv_cache: Dict[str, InventoryModel] = {}
    reasons: Dict[str, str] = {}
    for itm in items or []:
        if not isinstance(itm, dict):
            continue
        qty = max(1, int(itm.get("quantity") or itm.get("qty") or 1))
        itm_type = str(itm.get("type") or "service").strip().lower()
        itm_id = str(itm.get("id") or itm.get("productId") or "").strip()
        if itm_type == "product" and itm_id:
            inv_obj = inv_cache.get(itm_id) or apply_for_update(
                db.query(InventoryModel).filter(InventoryModel.id == itm_id, InventoryModel.salon_id == salon_id),
                db,
            ).first()
            if inv_obj:
                inv_cache[inv_obj.id] = inv_obj
                needed[inv_obj.id] = needed.get(inv_obj.id, 0) + qty
                reasons.setdefault(inv_obj.id, "retail_product")
        elif itm_id:
            srv = db.query(ServiceModel).filter(ServiceModel.id == itm_id, ServiceModel.salon_id == salon_id).first()
            if srv and srv.material_item_id:
                stock_obj = inv_cache.get(srv.material_item_id) or apply_for_update(
                    db.query(InventoryModel).filter(InventoryModel.id == srv.material_item_id, InventoryModel.salon_id == salon_id),
                    db,
                ).first()
                if stock_obj:
                    inv_cache[stock_obj.id] = stock_obj
                    needed[stock_obj.id] = needed.get(stock_obj.id, 0) + max(1, int(srv.material_quantity or 1)) * qty
                    reasons.setdefault(stock_obj.id, f"consumable:{srv.name}")
    return needed, inv_cache, reasons


@router.put("/invoices/{invoice_id}", tags=["Invoices"])
def edit_invoice(
    invoice_id: str,
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    """
    Edits an existing pending or paid invoice with atomic inventory, customer spend,
    loyalty points, wallet tender, staff performance, shift drawer reconciliation,
    and immutable edit history audit logging.
    """
    user, salon = context
    salon_id = salon.id

    invoice = apply_for_update(
        db.query(InvoiceModel).filter(
            InvoiceModel.id == invoice_id,
            InvoiceModel.salon_id == salon_id,
        ),
        db,
    ).first()
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")

    assert_record_branch_access(user, salon_id, invoice.branch_id, db)

    inv_status = (invoice.status or "").strip().lower()
    if inv_status in ("refunded", "partially_refunded", "cancelled") or float(invoice.refund_amount or 0.0) > 0:
        raise HTTPException(
            status_code=400,
            detail="Cannot edit a cancelled, refunded, or partially refunded invoice.",
        )

    staff_caller = None
    if inv_status == "paid":
        if not is_manager_or_admin(user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only Salon Owners or Managers can edit a paid bill. Pending bills can be edited before settlement.",
            )
    else:
        staff_caller = assert_billing_mode_allows_caller(user, salon, invoice.branch_id, db)
        if staff_caller and not _is_invoice_owned_by_staff(invoice, staff_caller, user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access restricted: you can only edit your own bills.",
            )

    effective_branch_id = invoice.branch_id or ""
    try:
        old_items = json.loads(invoice.items_json) if invoice.items_json else []
    except Exception:
        old_items = []

    raw_items = data.get("items") if "items" in data else old_items
    if not isinstance(raw_items, list) or len(raw_items) == 0:
        raise HTTPException(status_code=400, detail="Invoice must contain at least one valid service or product item.")

    computed_subtotal_dec = Decimal("0.00")
    normalized_items: List[Dict[str, Any]] = []
    for itm in raw_items:
        if not isinstance(itm, dict):
            raise HTTPException(status_code=400, detail="Invalid line item format.")
        try:
            raw_qty = itm.get("quantity") if itm.get("quantity") is not None else itm.get("qty")
            qty = int(raw_qty if raw_qty is not None else 1)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Invalid item quantity.")
        if qty <= 0:
            raise HTTPException(status_code=400, detail="Item quantity must be at least 1.")

        item_type = str(itm.get("type") or "service").strip().lower()
        item_id = str(itm.get("id") or itm.get("productId") or "").strip()
        item_name = str(itm.get("name") or "").strip()

        if item_type == "product":
            if not item_id:
                raise HTTPException(status_code=400, detail="Product item must include a valid inventory ID.")
            inv_item = db.query(InventoryModel).filter(
                InventoryModel.id == item_id,
                InventoryModel.salon_id == salon_id,
            ).first()
            if not inv_item:
                raise HTTPException(status_code=404, detail=f"Inventory product '{item_id}' not found in this salon.")
            unit_price_dec = quantize_money(to_decimal(inv_item.retail_price or inv_item.selling_price, "0.00"))
            norm_itm = dict(itm)
            norm_itm["id"] = inv_item.id
            norm_itm["name"] = inv_item.name
            norm_itm["type"] = "product"
            norm_itm["quantity"] = qty
            norm_itm["price"] = float(unit_price_dec)
            normalized_items.append(norm_itm)
        else:
            srv = None
            if item_id:
                srv = db.query(ServiceModel).filter(ServiceModel.id == item_id, ServiceModel.salon_id == salon_id).first()
            if not srv and item_name:
                srv = db.query(ServiceModel).filter(
                    func.lower(func.trim(ServiceModel.name)) == item_name.lower(),
                    ServiceModel.salon_id == salon_id,
                ).first()
            if srv:
                srv_price = srv.get_branch_prices().get(effective_branch_id, srv.price) if effective_branch_id else srv.price
                unit_price_dec = quantize_money(to_decimal(srv_price, "0.00"))
                norm_itm = dict(itm)
                norm_itm["id"] = srv.id
                norm_itm["name"] = srv.name
                norm_itm["type"] = "service"
                norm_itm["quantity"] = qty
                norm_itm["price"] = float(unit_price_dec)
                normalized_items.append(norm_itm)
            elif item_type == "membership":
                old_mem_map = {
                    str(x.get("id") or ""): x
                    for x in old_items
                    if isinstance(x, dict) and str(x.get("type") or "").lower() == "membership"
                }
                orig_mem = old_mem_map.get(item_id)
                if not orig_mem:
                    raise HTTPException(
                        status_code=400,
                        detail="Membership line items cannot be added or modified via bill editing.",
                    )
                unit_price_dec = quantize_money(to_decimal(orig_mem.get("price"), "0.00"))
                norm_itm = dict(orig_mem)
                norm_itm["quantity"] = 1
                norm_itm["price"] = float(unit_price_dec)
                normalized_items.append(norm_itm)
            elif item_id.startswith("custom_") and item_name:
                unit_price_dec = quantize_money(to_decimal(itm.get("price") or itm.get("unitPrice"), "0.00"))
                if unit_price_dec <= Decimal("0.00"):
                    raise HTTPException(status_code=400, detail="Custom service price must be greater than zero.")
                norm_itm = dict(itm)
                norm_itm["id"] = item_id
                norm_itm["name"] = item_name[:128]
                norm_itm["type"] = "service"
                norm_itm["quantity"] = qty
                norm_itm["price"] = float(unit_price_dec)
                normalized_items.append(norm_itm)
            else:
                raise HTTPException(status_code=404, detail=f"Service '{item_id or item_name}' not found in catalog.")

        computed_subtotal_dec = quantize_money(computed_subtotal_dec + (unit_price_dec * Decimal(qty)))

    if staff_caller:
        for norm_itm in normalized_items:
            itm_sid = str(norm_itm.get("staffId") or "").strip()
            itm_sname = str(norm_itm.get("staffName") or "").strip().lower()
            if itm_sid and itm_sid != staff_caller.id:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Staff self-billing can only attribute items to yourself.")
            if itm_sname and itm_sname != (staff_caller.name or "").strip().lower():
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Staff self-billing can only attribute items to yourself.")
            norm_itm["staffId"] = staff_caller.id
            norm_itm["staffName"] = staff_caller.name

    old_subtotal_dec = quantize_money(to_decimal(invoice.subtotal, "0.00"))
    old_grand_total_dec = quantize_money(to_decimal(invoice.grand_total, "0.00"))
    old_points_redeemed = int(invoice.points_redeemed or 0)
    old_points_earned = (
        int(invoice.points_earned)
        if invoice.points_earned is not None
        else _calculate_loyalty_earn_points(old_grand_total_dec)
    )
    old_payment_method = str(invoice.payment_method or "CASH").upper()
    old_tenders = _get_invoice_tender_breakdown(invoice)

    # Compute discount
    has_pct = "discountPercent" in data
    has_amt = "discountAmount" in data or "discount" in data
    if has_pct or has_amt:
        disc_pct_dec = to_decimal(data.get("discountPercent"), "0.00")
        raw_d = data.get("discountAmount") if data.get("discountAmount") is not None else data.get("discount")
        disc_amt_dec = quantize_money(to_decimal(raw_d, "0.00"))
    else:
        disc_pct_dec = to_decimal(invoice.discount_percent, "0.00")
        disc_amt_dec = quantize_money(to_decimal(invoice.discount_amount, "0.00"))

    if disc_pct_dec < Decimal("0.00") or disc_amt_dec < Decimal("0.00"):
        raise HTTPException(status_code=400, detail="Discount cannot be negative.")
    if disc_pct_dec > Decimal("100.00"):
        raise HTTPException(status_code=400, detail="Discount percentage cannot exceed 100%.")
    if disc_pct_dec > Decimal("0.00"):
        disc_amt_dec = quantize_money((computed_subtotal_dec * disc_pct_dec) / Decimal("100.00"))
    if disc_amt_dec > computed_subtotal_dec:
        raise HTTPException(status_code=400, detail="Discount amount cannot exceed invoice subtotal.")
    taxable_amount_dec = max(Decimal("0.00"), quantize_money(computed_subtotal_dec - disc_amt_dec))

    cust = None
    if invoice.customer_id and invoice.customer_id != "cst_walkin":
        cust = apply_for_update(
            db.query(CustomerModel).filter(CustomerModel.id == invoice.customer_id, CustomerModel.salon_id == salon_id),
            db,
        ).first()

    # Loyalty points redemption on edit
    loy_cfg_row = get_loyalty_config_row(db, salon_id)
    point_value_dec = (
        to_decimal(loy_cfg_row.point_value_inr, "1.00")
        if (loy_cfg_row and loy_cfg_row.point_value_inr and float(loy_cfg_row.point_value_inr) > 0)
        else Decimal("1.00")
    )
    if "loyaltyPointsRedeemed" in data or "pointsRedeemed" in data:
        try:
            req_redeem = int(data.get("loyaltyPointsRedeemed") if data.get("loyaltyPointsRedeemed") is not None else data.get("pointsRedeemed"))
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Invalid loyalty points value.")
        if req_redeem < 0:
            raise HTTPException(status_code=400, detail="Loyalty points redeemed cannot be negative.")
    else:
        req_redeem = old_points_redeemed

    new_points_redeemed = 0
    new_points_discount_dec = Decimal("0.00")
    if req_redeem > 0 and cust:
        if loy_cfg_row is not None and req_redeem != old_points_redeemed:
            if not loy_cfg_row.is_enabled:
                raise HTTPException(status_code=400, detail="Loyalty redemption is disabled for this salon.")
            min_pts = int(loy_cfg_row.min_redeem_points or 0)
            if min_pts > 0 and req_redeem < min_pts:
                raise HTTPException(status_code=400, detail=f"Minimum {min_pts} loyalty points required to redeem.")
            max_pct = to_decimal(loy_cfg_row.max_redeem_percent if loy_cfg_row.max_redeem_percent is not None else 100, "100.00")
            max_redeem_inr = quantize_money((taxable_amount_dec * max_pct) / Decimal("100.00"))
        elif loy_cfg_row is not None:
            max_pct = to_decimal(loy_cfg_row.max_redeem_percent if loy_cfg_row.max_redeem_percent is not None else 100, "100.00")
            max_redeem_inr = quantize_money((taxable_amount_dec * max_pct) / Decimal("100.00"))
        else:
            max_redeem_inr = taxable_amount_dec
        # Exclude old_points_earned from available balance so customer cannot spend points earned from this same bill
        avail_pts = max(0, int(cust.loyalty_points or 0) + (old_points_redeemed - old_points_earned if inv_status == "paid" else 0))
        actual_redeem = min(req_redeem, avail_pts)
        max_pts_for_taxable = int((max_redeem_inr / point_value_dec)) if point_value_dec > Decimal("0") else actual_redeem
        new_points_redeemed = min(actual_redeem, max_pts_for_taxable)
        new_points_discount_dec = min(quantize_money(Decimal(new_points_redeemed) * point_value_dec), max_redeem_inr)
        taxable_amount_dec = max(Decimal("0.00"), quantize_money(taxable_amount_dec - new_points_discount_dec))

    tip_dec = quantize_money(to_decimal(data.get("tipAmount") if "tipAmount" in data else invoice.tip_amount, "0.00"))
    if tip_dec < Decimal("0.00"):
        raise HTTPException(status_code=400, detail="Tip amount cannot be negative.")
    new_grand_total_dec = quantize_money(taxable_amount_dec + tip_dec)

    raw_method = str(data.get("paymentMethod") if "paymentMethod" in data else invoice.payment_method or "CASH").upper()
    if "SPLIT" in raw_method:
        new_pm = "SPLIT"
    elif "RAZORPAY" in raw_method:
        new_pm = "RAZORPAY"
    elif "CASH" in raw_method:
        new_pm = "CASH"
    elif "UPI" in raw_method or "PHONEPE" in raw_method or "GPAY" in raw_method:
        new_pm = "UPI"
    elif "WALLET" in raw_method:
        new_pm = "WALLET"
    elif "CARD" in raw_method:
        new_pm = "CARD"
    else:
        new_pm = raw_method

    try:
        existing_bd = json.loads(invoice.payment_breakdown_json) if invoice.payment_breakdown_json else {}
    except Exception:
        existing_bd = {}
    split_bd = data.get("paymentBreakdown") or data.get("splitDetails") or existing_bd or {}

    if inv_status == "paid":
        # Validate inventory deltas first
        old_needs, inv_cache_old, old_reasons = _aggregate_invoice_inventory_needs(db, salon_id, old_items)
        new_needs, inv_cache_new, new_reasons = _aggregate_invoice_inventory_needs(db, salon_id, normalized_items)
        all_inv_ids = set(old_needs.keys()) | set(new_needs.keys())
        combined_cache = {**inv_cache_old, **inv_cache_new}

        for iid in all_inv_ids:
            delta_needed = new_needs.get(iid, 0) - old_needs.get(iid, 0)
            if delta_needed > 0:
                inv_obj = combined_cache[iid]
                if int(inv_obj.current_stock or 0) < delta_needed:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Insufficient stock for '{inv_obj.name}'. Available: {int(inv_obj.current_stock or 0)}, extra needed: {delta_needed}.",
                    )

        # Validate payment method / wallet delta
        edit_branch_obj = (
            db.query(BranchModel).filter(BranchModel.id == effective_branch_id, BranchModel.salon_id == salon_id).first()
            if effective_branch_id
            else None
        )
        eff_upi_vpa, _ = _resolve_upi(edit_branch_obj, salon)
        provided_edit_ref = str(data.get("transactionReference") or "").strip()
        if provided_edit_ref and provided_edit_ref != (invoice.payment_reference or ""):
            dup_ref = db.query(PaymentModel).filter(
                PaymentModel.salon_id == salon_id,
                PaymentModel.status == "completed",
                PaymentModel.provider_ref_id == provided_edit_ref,
                PaymentModel.invoice_id != invoice.id,
            ).first()
            if dup_ref:
                raise HTTPException(status_code=409, detail=f"Duplicate Bank Reference / UTR '{provided_edit_ref}'.")

        new_wallet_dec = Decimal("0.00")
        new_amt_rec = float(new_grand_total_dec)
        new_change = 0.0
        if new_pm == "SPLIT":
            c_p = quantize_money(to_decimal(split_bd.get("cash"), "0.00"))
            u_p = quantize_money(to_decimal(split_bd.get("upi"), "0.00"))
            cd_p = quantize_money(to_decimal(split_bd.get("card"), "0.00"))
            w_p = quantize_money(to_decimal(split_bd.get("wallet"), "0.00"))
            if any(p < Decimal("0.00") for p in (c_p, u_p, cd_p, w_p)):
                raise HTTPException(status_code=400, detail="Split payment amounts cannot be negative.")
            if u_p > Decimal("0.00") and not eff_upi_vpa and old_tenders["upi"] == Decimal("0.00"):
                raise HTTPException(status_code=400, detail="UPI is not configured for this branch or salon.")
            if c_p > Decimal("0.00") and salon.cash_enabled is False and old_tenders["cash"] == Decimal("0.00"):
                raise HTTPException(status_code=400, detail="Cash payment is disabled for this salon.")
            s_sum = quantize_money(c_p + u_p + cd_p + w_p)
            if s_sum < new_grand_total_dec:
                raise HTTPException(status_code=400, detail=f"Split payment total (₹{float(s_sum):,.2f}) is less than new grand total (₹{float(new_grand_total_dec):,.2f}).")
            new_wallet_dec = w_p
            new_amt_rec = float(s_sum)
            new_change = max(0.0, float(quantize_money(s_sum - new_grand_total_dec)))
        elif new_pm == "WALLET":
            if not cust:
                raise HTTPException(status_code=400, detail="Wallet payment requires a registered salon customer.")
            new_wallet_dec = new_grand_total_dec
        elif new_pm == "UPI":
            if not eff_upi_vpa and old_payment_method != "UPI":
                raise HTTPException(status_code=400, detail="UPI is not configured for this branch or salon.")
        elif new_pm == "CASH":
            if salon.cash_enabled is False and old_payment_method != "CASH":
                raise HTTPException(status_code=400, detail="Cash payment is disabled for this salon.")
            if "amountReceived" in data and data.get("amountReceived") is not None:
                rec_d = quantize_money(to_decimal(data.get("amountReceived"), "0.00"))
                if rec_d < new_grand_total_dec:
                    raise HTTPException(status_code=400, detail="Cash amount received cannot be less than new grand total.")
                new_amt_rec = float(rec_d)
                new_change = float(quantize_money(rec_d - new_grand_total_dec))

        wallet_delta = quantize_money(new_wallet_dec - old_tenders["wallet"])
        if wallet_delta != Decimal("0.00"):
            if not cust:
                raise HTTPException(status_code=400, detail="Customer account required for wallet adjustment.")
            bal_before = quantize_money(to_decimal(cust.wallet_balance, "0.00"))
            if wallet_delta > Decimal("0.00"):
                upd_w = db.query(CustomerModel).filter(
                    CustomerModel.id == cust.id,
                    CustomerModel.salon_id == salon_id,
                    CustomerModel.wallet_balance >= float(wallet_delta),
                ).update(
                    {CustomerModel.wallet_balance: CustomerModel.wallet_balance - float(wallet_delta)},
                    synchronize_session=False,
                )
                if upd_w != 1:
                    raise HTTPException(status_code=400, detail=f"Insufficient customer wallet balance for edit (available ₹{float(bal_before):,.2f}).")
                db.refresh(cust)
                db.add(WalletTransactionModel(
                    salon_id=salon_id,
                    customer_id=cust.id,
                    invoice_id=invoice.id,
                    txn_type="debit",
                    amount=float(wallet_delta),
                    balance_before=float(bal_before),
                    balance_after=float(cust.wallet_balance),
                    idempotency_key=f"inv_edit:{invoice.id}:{uuid.uuid4().hex[:8]}",
                    performed_by_user_id=user.id,
                    performed_by_name=user.name,
                    notes=f"Bill edit debit on {invoice.invoice_number}",
                ))
            else:
                credit_amt = abs(wallet_delta)
                db.query(CustomerModel).filter(
                    CustomerModel.id == cust.id,
                    CustomerModel.salon_id == salon_id,
                ).update(
                    {CustomerModel.wallet_balance: CustomerModel.wallet_balance + float(credit_amt)},
                    synchronize_session=False,
                )
                db.refresh(cust)
                db.add(WalletTransactionModel(
                    salon_id=salon_id,
                    customer_id=cust.id,
                    invoice_id=invoice.id,
                    txn_type="refund_credit",
                    amount=float(credit_amt),
                    balance_before=float(bal_before),
                    balance_after=float(cust.wallet_balance),
                    idempotency_key=f"inv_edit:{invoice.id}:{uuid.uuid4().hex[:8]}",
                    performed_by_user_id=user.id,
                    performed_by_name=user.name,
                    notes=f"Bill edit wallet credit on {invoice.invoice_number}",
                ))

        # Apply inventory stock deltas atomically
        for iid in all_inv_ids:
            delta_needed = new_needs.get(iid, 0) - old_needs.get(iid, 0)
            if delta_needed == 0:
                continue
            inv_obj = combined_cache[iid]
            prev_stock = int(inv_obj.current_stock or 0)
            if delta_needed > 0:
                upd_inv = db.query(InventoryModel).filter(
                    InventoryModel.id == inv_obj.id,
                    InventoryModel.salon_id == salon_id,
                    InventoryModel.current_stock >= delta_needed,
                ).update(
                    {InventoryModel.current_stock: InventoryModel.current_stock - delta_needed},
                    synchronize_session=False,
                )
                if upd_inv != 1:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Insufficient stock for '{inv_obj.name}'. Available: {prev_stock}, extra needed: {delta_needed}.",
                    )
            else:
                db.query(InventoryModel).filter(
                    InventoryModel.id == inv_obj.id,
                    InventoryModel.salon_id == salon_id,
                ).update(
                    {InventoryModel.current_stock: InventoryModel.current_stock + abs(delta_needed)},
                    synchronize_session=False,
                )
            db.refresh(inv_obj)
            db.add(InventoryLedgerModel(
                salon_id=salon_id,
                item_id=inv_obj.id,
                item_name=inv_obj.name,
                change_qty=-delta_needed,
                previous_stock=prev_stock,
                new_stock=inv_obj.current_stock,
                reason=f"bill_edit_{invoice.invoice_number}",
                performed_by=user.name,
            ))

        # Reverse old staff performance BEFORE mutating invoice fields
        reverse_staff_performance_for_invoice(db, salon_id, invoice, old_items)

        # Update customer spend & loyalty points
        if cust:
            spend_delta = quantize_money(new_grand_total_dec - old_grand_total_dec)
            cust.total_spend = max(0.0, float(quantize_money(to_decimal(cust.total_spend, "0.00") + spend_delta)))
            cust.total_spent = cust.total_spend
            active_mem = get_active_customer_membership(db, salon_id, cust.id)
            points_mult = float(active_mem.points_multiplier or 1.0) if active_mem else 1.0
            new_points_earned = calculate_salon_loyalty_earn_points(
                db, salon_id, new_grand_total_dec, default_rate=LOYALTY_EARN_RATE, points_multiplier=points_mult
            )
            pts_net_delta = (old_points_redeemed - new_points_redeemed) + (new_points_earned - old_points_earned)
            cust.loyalty_points = max(0, int(cust.loyalty_points or 0) + pts_net_delta)
            cust.loyalty_lifetime_points = max(0, int(cust.loyalty_lifetime_points or 0) + (new_points_earned - old_points_earned))
            stamp_delta = 0
            if old_grand_total_dec > Decimal("0.00") and new_grand_total_dec <= Decimal("0.00") and int(cust.loyalty_stamps or 0) > 0:
                cust.loyalty_stamps = max(0, int(cust.loyalty_stamps or 0) - 1)
                stamp_delta = -1
            invoice.points_earned = new_points_earned
            if pts_net_delta != 0 or stamp_delta != 0:
                record_loyalty_transaction(
                    db,
                    salon_id=salon_id,
                    branch_id=invoice.branch_id or "",
                    customer=cust,
                    txn_type="edit_adjustment",
                    points_delta=pts_net_delta,
                    stamps_delta=stamp_delta,
                    invoice_id=invoice.id,
                    description=f"Bill edit loyalty adjustment ({invoice.invoice_number})",
                    performed_by_user_id=user.id,
                    performed_by_name=user.name,
                )

        invoice.amount_received = new_amt_rec
        invoice.change_given = new_change
    else:
        # Pending bill: update breakdown & optional customer display info
        if "customerName" in data and str(data["customerName"] or "").strip():
            invoice.customer_name = str(data["customerName"]).strip()
        if "customerPhone" in data:
            invoice.customer_phone = str(data["customerPhone"] or "").strip()

    # Update top-level staff attribution
    top_staff_id = str(data.get("staffId") if "staffId" in data else (invoice.staff_id or "")).strip()
    top_staff_name = str(data.get("staffName") if "staffName" in data else (invoice.staff_name or "")).strip()
    first_with_staff = next((itm for itm in normalized_items if itm.get("staffId") or itm.get("staffName")), None)
    if first_with_staff:
        top_staff_id = str(first_with_staff.get("staffId") or top_staff_id)
        top_staff_name = str(first_with_staff.get("staffName") or top_staff_name)

    edit_reason = str(data.get("reason") or data.get("editReason") or "Bill updated").strip()
    try:
        hist = json.loads(invoice.edit_history_json) if invoice.edit_history_json else []
        if not isinstance(hist, list):
            hist = []
    except Exception:
        hist = []

    now_utc = datetime.utcnow()
    hist.append({
        "editedAt": now_utc.isoformat(),
        "editedByUserId": user.id,
        "editedByName": user.name,
        "reason": edit_reason,
        "previousSubtotal": float(old_subtotal_dec),
        "newSubtotal": float(computed_subtotal_dec),
        "previousGrandTotal": float(old_grand_total_dec),
        "newGrandTotal": float(new_grand_total_dec),
        "previousPaymentMethod": old_payment_method,
        "newPaymentMethod": new_pm,
        "previousItemsCount": len(old_items),
        "newItemsCount": len(normalized_items),
    })

    invoice.items_json = json.dumps(normalized_items)
    invoice.subtotal = float(computed_subtotal_dec)
    invoice.discount_percent = float(disc_pct_dec)
    invoice.discount_amount = float(disc_amt_dec)
    if has_pct or has_amt:
        # Clear membership snapshot if operator explicitly changed the discount
        invoice.membership_discount_percent = 0.0
        invoice.membership_discount_amount = 0.0
        invoice.membership_tier_snapshot = ""
    elif float(invoice.membership_discount_percent or 0.0) > 0.0:
        # Scale membership snapshot proportionally when items changed without manual discount override
        invoice.membership_discount_amount = float(
            quantize_money((computed_subtotal_dec * to_decimal(invoice.membership_discount_percent, "0.00")) / Decimal("100.00"))
        )
    invoice.points_redeemed = new_points_redeemed
    invoice.points_discount = float(new_points_discount_dec)
    invoice.tip_amount = float(tip_dec)
    invoice.grand_total = float(new_grand_total_dec)
    invoice.payment_method = new_pm
    invoice.payment_breakdown_json = json.dumps(split_bd if new_pm == "SPLIT" else {})
    invoice.staff_id = top_staff_id
    invoice.staff_name = top_staff_name
    if "notes" in data:
        invoice.notes = str(data["notes"] or "").strip()
    if "transactionReference" in data and str(data["transactionReference"] or "").strip():
        invoice.payment_reference = str(data["transactionReference"]).strip()
    invoice.edited_at = now_utc
    invoice.edited_by_user_id = user.id
    invoice.edited_by_name = user.name
    invoice.edit_history_json = json.dumps(hist)

    if inv_status == "paid":
        # Credit new staff performance
        update_staff_performance_for_invoice(db, salon_id, invoice, normalized_items)

        # Update latest PaymentModel record
        payment_row = (
            db.query(PaymentModel)
            .filter(PaymentModel.invoice_id == invoice.id, PaymentModel.salon_id == salon_id)
            .order_by(PaymentModel.created_at.desc())
            .first()
        )
        if payment_row:
            payment_row.amount = float(new_grand_total_dec)
            payment_row.method = new_pm
            payment_row.amount_received = float(invoice.amount_received or 0.0)
            payment_row.change_given = float(invoice.change_given or 0.0)
            if invoice.payment_reference:
                payment_row.provider_ref_id = invoice.payment_reference
            payment_row.notes = f"Edited by {user.name}: {edit_reason}"

        # Reconcile open cash register shift if applicable
        shift_q = db.query(CashRegisterShiftModel).filter(
            CashRegisterShiftModel.salon_id == salon_id,
            CashRegisterShiftModel.status == "open",
        )
        if invoice.branch_id:
            shift_q = shift_q.filter(CashRegisterShiftModel.branch_id == invoice.branch_id)
        active_shift = shift_q.order_by(CashRegisterShiftModel.opened_at.desc()).first()
        if active_shift and invoice.paid_at and active_shift.opened_at and _to_naive_utc(invoice.paid_at) >= _to_naive_utc(active_shift.opened_at):
            _recalculate_shift_totals(db, active_shift)
    else:
        pending_pay = (
            db.query(PaymentModel)
            .filter(PaymentModel.invoice_id == invoice.id, PaymentModel.salon_id == salon_id, PaymentModel.status == "pending")
            .order_by(PaymentModel.created_at.desc())
            .first()
        )
        if pending_pay:
            pending_pay.amount = float(new_grand_total_dec)
            pending_pay.method = new_pm

    db.commit()
    db.refresh(invoice)
    if cust:
        db.refresh(cust)
    return {
        "success": True,
        "message": f"Invoice {invoice.invoice_number} updated successfully.",
        "invoice": invoice.to_dict(),
        "customer": cust.to_dict() if cust else None,
    }


@router.post("/invoices/{invoice_id}/refund", tags=["Invoices"])
def refund_invoice(
    invoice_id: str,
    request: Request,
    payload: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """
    Manager-only full or partial invoice refund.
    - Tracks cumulative refund_amount and remaining refundable balance.
    - Records immutable RefundModel audit entry and supports Idempotency-Key.
    - Atomically transitions paid -> partially_refunded -> refunded.
    - Restores only eligible un-restocked inventory, reverses wallet credits,
      proportionally adjusts customer/staff metrics, and reconciles open shift totals.
    """
    user, salon = context
    invoice = apply_for_update(
        db.query(InvoiceModel).filter(
            InvoiceModel.id == invoice_id,
            InvoiceModel.salon_id == salon.id
        ),
        db,
    ).first()
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")
    assert_record_branch_access(user, salon.id, invoice.branch_id, db)

    idempotency_key = (
        request.headers.get("Idempotency-Key") or payload.get("idempotencyKey") or ""
    ).strip() or None
    if idempotency_key:
        existing_refund = db.query(RefundModel).filter(
            RefundModel.salon_id == salon.id,
            RefundModel.idempotency_key == idempotency_key,
        ).first()
        if existing_refund:
            if existing_refund.invoice_id != invoice.id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Idempotency key '{idempotency_key}' was already used on a different invoice.",
                )
            return {
                "success": True,
                "idempotentReplay": True,
                "message": f"Refund already processed for idempotency key '{idempotency_key}'.",
                "invoice": invoice.to_dict(),
                "refund": existing_refund.to_dict(),
            }

    if invoice.status == "refunded":
        raise HTTPException(status_code=400, detail="Invoice has already been fully refunded")
    if invoice.status not in ("paid", "partially_refunded"):
        raise HTTPException(status_code=400, detail="Only paid or partially refunded invoices can be refunded.")

    grand_total_dec = quantize_money(to_decimal(invoice.grand_total, "0.00"))
    already_refunded_dec = quantize_money(to_decimal(invoice.refund_amount, "0.00"))
    remaining_refundable_dec = quantize_money(grand_total_dec - already_refunded_dec)
    if remaining_refundable_dec <= Decimal("0.00"):
        raise HTTPException(status_code=400, detail="No refundable balance remaining on this invoice.")

    refund_reason = str(payload.get("reason") or "Customer requested cancellation / refund").strip()
    raw_refund_amt = payload.get("amount") if payload.get("amount") is not None else remaining_refundable_dec
    refund_amount_dec = quantize_money(to_decimal(raw_refund_amt, "0.00"))

    if refund_amount_dec <= Decimal("0.00"):
        raise HTTPException(status_code=400, detail="Refund amount must be greater than zero.")
    if refund_amount_dec > remaining_refundable_dec:
        raise HTTPException(
            status_code=400,
            detail=f"Refund amount (₹{float(refund_amount_dec):,.2f}) cannot exceed remaining refundable balance (₹{float(remaining_refundable_dec):,.2f})."
        )

    prior_refunds = db.query(RefundModel).filter(
        RefundModel.salon_id == salon.id,
        RefundModel.invoice_id == invoice.id,
    ).all()

    # Compute remaining refundable balance per original payment tender
    orig_tenders = _get_invoice_tender_breakdown(invoice)
    prior_tenders = {
        "cash": Decimal("0.00"),
        "upi": Decimal("0.00"),
        "razorpay": Decimal("0.00"),
        "card": Decimal("0.00"),
        "wallet": Decimal("0.00"),
    }
    for pr in prior_refunds:
        try:
            tb = json.loads(pr.tender_breakdown_json or "{}")
            for t_k in prior_tenders:
                prior_tenders[t_k] += quantize_money(to_decimal(tb.get(t_k), "0.00"))
        except Exception:
            pass
    remaining_tenders = {
        t_k: max(Decimal("0.00"), quantize_money(orig_tenders[t_k] - prior_tenders[t_k]))
        for t_k in orig_tenders
    }

    # Allocate this refund across tenders (explicit tenderBreakdown / refundMethod, or deterministic cash->upi->razorpay->card->wallet)
    alloc_tenders = {
        "cash": Decimal("0.00"),
        "upi": Decimal("0.00"),
        "razorpay": Decimal("0.00"),
        "card": Decimal("0.00"),
        "wallet": Decimal("0.00"),
    }
    req_breakdown = payload.get("tenderBreakdown") or payload.get("refundBreakdown")
    req_method = str(payload.get("refundMethod") or payload.get("tender") or "").strip().lower()

    if isinstance(req_breakdown, dict) and len(req_breakdown) > 0:
        alloc_sum = Decimal("0.00")
        for k, v in req_breakdown.items():
            t_k = str(k).strip().lower()
            if t_k not in alloc_tenders:
                raise HTTPException(status_code=400, detail=f"Unsupported refund tender '{k}'.")
            amt_v = quantize_money(to_decimal(v, "0.00"))
            if amt_v < Decimal("0.00"):
                raise HTTPException(status_code=400, detail=f"Refund amount for '{t_k}' cannot be negative.")
            if amt_v > remaining_tenders[t_k]:
                raise HTTPException(
                    status_code=400,
                    detail=f"Refund amount for {t_k} (₹{float(amt_v):,.2f}) exceeds remaining refundable {t_k} balance (₹{float(remaining_tenders[t_k]):,.2f})."
                )
            alloc_tenders[t_k] = amt_v
            alloc_sum += amt_v
        if quantize_money(alloc_sum) != refund_amount_dec:
            raise HTTPException(
                status_code=400,
                detail=f"Refund tender breakdown total (₹{float(alloc_sum):,.2f}) must equal refund amount (₹{float(refund_amount_dec):,.2f})."
            )
    elif req_method:
        if req_method not in alloc_tenders:
            raise HTTPException(status_code=400, detail=f"Unsupported refund tender '{req_method}'.")
        if refund_amount_dec > remaining_tenders[req_method]:
            raise HTTPException(
                status_code=400,
                detail=f"Refund amount for {req_method} (₹{float(refund_amount_dec):,.2f}) exceeds remaining refundable {req_method} balance (₹{float(remaining_tenders[req_method]):,.2f})."
            )
        alloc_tenders[req_method] = refund_amount_dec
    else:
        left = refund_amount_dec
        for t_k in ("cash", "upi", "razorpay", "card", "wallet"):
            if left <= Decimal("0.00"):
                break
            take = min(left, remaining_tenders[t_k])
            if take > Decimal("0.00"):
                alloc_tenders[t_k] = take
                left = quantize_money(left - take)

    new_total_refunded_dec = quantize_money(already_refunded_dec + refund_amount_dec)
    new_status = "refunded" if new_total_refunded_dec >= grand_total_dec else "partially_refunded"
    refund_amount = float(refund_amount_dec)
    new_total_refunded = float(new_total_refunded_dec)

    # Atomic conditional update to prevent concurrent/duplicate refunds exceeding remaining balance
    updated_inv = db.query(InvoiceModel).filter(
        InvoiceModel.id == invoice.id,
        InvoiceModel.salon_id == salon.id,
        InvoiceModel.status.in_(["paid", "partially_refunded"]),
        InvoiceModel.refund_amount == float(already_refunded_dec),
    ).update(
        {
            InvoiceModel.status: new_status,
            InvoiceModel.refund_amount: new_total_refunded,
            InvoiceModel.refund_reason: refund_reason,
            InvoiceModel.refunded_at: datetime.utcnow(),
        },
        synchronize_session=False,
    )
    if updated_inv == 0:
        raise HTTPException(status_code=409, detail="Invoice was modified concurrently. Please retry.")
    db.refresh(invoice)

    # Determine eligible inventory restocking without exceeding originally sold quantities
    items = []
    try:
        items = json.loads(invoice.items_json) if invoice.items_json else []
    except Exception:
        items = []

    already_restocked: Dict[str, int] = {}
    for pr in prior_refunds:
        try:
            for r_itm in json.loads(pr.restocked_items_json or "[]"):
                iid = str(r_itm.get("id") or "")
                if iid:
                    already_restocked[iid] = already_restocked.get(iid, 0) + int(r_itm.get("quantity") or 0)
        except Exception:
            pass

    sold_product_qty: Dict[str, int] = {}
    for itm in items:
        if itm.get("type") == "product" and itm.get("id"):
            iid = str(itm["id"])
            sold_product_qty[iid] = sold_product_qty.get(iid, 0) + max(1, int(itm.get("quantity") or 1))

    restocked_now: List[Dict[str, Any]] = []
    if payload.get("restockInventory", True) is not False:
        requested_restock = payload.get("items")
        targets: Dict[str, int] = {}
        if isinstance(requested_restock, list) and len(requested_restock) > 0:
            for r_itm in requested_restock:
                iid = str(r_itm.get("id") or "").strip()
                qty_req = int(r_itm.get("quantity") or 0)
                if iid not in sold_product_qty:
                    raise HTTPException(status_code=400, detail=f"Item '{iid}' was not a product on this invoice.")
                eligible = max(0, sold_product_qty[iid] - already_restocked.get(iid, 0))
                if qty_req <= 0 or qty_req > eligible:
                    raise HTTPException(status_code=400, detail=f"Restock quantity ({qty_req}) exceeds eligible quantity ({eligible}) for '{iid}'.")
                targets[iid] = targets.get(iid, 0) + qty_req
        elif new_status == "refunded":
            for iid, sold_q in sold_product_qty.items():
                eligible = max(0, sold_q - already_restocked.get(iid, 0))
                if eligible > 0:
                    targets[iid] = eligible

        for iid, qty in targets.items():
            inv_item = apply_for_update(
                db.query(InventoryModel).filter(
                    InventoryModel.id == iid,
                    InventoryModel.salon_id == salon.id
                ),
                db,
            ).first()
            if inv_item:
                prev_stock = int(inv_item.current_stock or 0)
                inv_item.current_stock = prev_stock + qty
                db.add(InventoryLedgerModel(
                    salon_id=salon.id,
                    item_id=inv_item.id,
                    item_name=inv_item.name,
                    change_qty=qty,
                    previous_stock=prev_stock,
                    new_stock=inv_item.current_stock,
                    reason=f"Refund restock: Invoice {invoice.invoice_number} ({refund_reason})",
                    performed_by=user.name if user else "Salon Manager"
                ))
                restocked_now.append({"id": iid, "quantity": qty})

    tender_breakdown_out = {k: float(v) for k, v in alloc_tenders.items() if v > Decimal("0.00")}
    refund_rec = RefundModel(
        id=f"ref_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        invoice_id=invoice.id,
        amount=refund_amount,
        reason=refund_reason,
        restock_inventory=bool(payload.get("restockInventory", True) is not False),
        restocked_items_json=json.dumps(restocked_now),
        tender_breakdown_json=json.dumps(tender_breakdown_out),
        idempotency_key=idempotency_key,
        performed_by_user_id=user.id if user else None,
        performed_by_name=user.name if user else "Salon Manager",
    )
    db.add(refund_rec)
    db.flush()

    # Reverse customer wallet ONLY by the wallet tender portion allocated to this refund
    wallet_refund_dec = alloc_tenders["wallet"]

    if invoice.customer_id and invoice.customer_id != "cst_walkin":
        cust = apply_for_update(
            db.query(CustomerModel).filter(
                CustomerModel.id == invoice.customer_id,
                CustomerModel.salon_id == salon.id
            ),
            db,
        ).first()
        if cust:
            stamp_rev = 0
            if new_status == "refunded":
                cust.total_visits = max(0, int(cust.total_visits or 0) - 1)
                cust.visits_count = cust.total_visits
                if int(cust.loyalty_stamps or 0) > 0 and not (invoice.invoice_number or "").startswith("RVX-MEM-"):
                    cust.loyalty_stamps = max(0, int(cust.loyalty_stamps or 0) - 1)
                    stamp_rev = -1
                if invoice.points_redeemed:
                    cust.loyalty_points = int(cust.loyalty_points or 0) + int(invoice.points_redeemed)
                    record_loyalty_transaction(
                        db,
                        salon_id=salon.id,
                        branch_id=invoice.branch_id or "",
                        customer=cust,
                        txn_type="refund_reversal",
                        points_delta=int(invoice.points_redeemed),
                        invoice_id=invoice.id,
                        description=f"Returned redeemed points from refunded invoice {invoice.invoice_number}",
                        performed_by_user_id=user.id if user else None,
                        performed_by_name=user.name if user else "Salon Manager",
                    )
                # Cancel linked membership subscription if refunding a membership invoice
                if (invoice.invoice_number or "").startswith("RVX-MEM-"):
                    linked_mems = db.query(CustomerMembershipModel).filter(
                        CustomerMembershipModel.salon_id == salon.id,
                        CustomerMembershipModel.invoice_id == invoice.id,
                        CustomerMembershipModel.status == "active",
                    ).all()
                    for lm in linked_mems:
                        lm.status = "cancelled"
                    if linked_mems:
                        db.flush()
                        other_active = get_active_customer_membership(db, salon.id, cust.id)
                        if not other_active:
                            cust.vip_tier = "Standard"
                            cust.membership_plan_id = ""
                            cust.membership_expires_at = None
                        else:
                            cust.vip_tier = other_active.tier_code
                            cust.membership_plan_id = other_active.plan_id or ""
                            cust.membership_expires_at = other_active.expires_at
            cust.total_spend = max(0.0, float(quantize_money(to_decimal(cust.total_spend, "0.00") - refund_amount_dec)))
            cust.total_spent = cust.total_spend

            # Cumulative exact loyalty point reversal using original points_earned (immune to later policy changes)
            total_earned_pts = (
                int(invoice.points_earned)
                if invoice.points_earned is not None
                else _calculate_loyalty_earn_points(grand_total_dec)
            )
            pts_to_reverse = 0
            if total_earned_pts > 0 and grand_total_dec > Decimal("0.00"):
                prior_pts_reversed = int(invoice.points_reversed or 0)
                target_pts_reversed = (
                    total_earned_pts
                    if new_status == "refunded"
                    else int((Decimal(total_earned_pts) * new_total_refunded_dec) / grand_total_dec)
                )
                pts_to_reverse = max(0, min(total_earned_pts - prior_pts_reversed, target_pts_reversed - prior_pts_reversed))
                cust.loyalty_points = max(0, int(cust.loyalty_points or 0) - pts_to_reverse)
                cust.loyalty_lifetime_points = max(0, int(cust.loyalty_lifetime_points or 0) - pts_to_reverse)
                invoice.points_reversed = prior_pts_reversed + pts_to_reverse
            if pts_to_reverse > 0 or stamp_rev != 0:
                record_loyalty_transaction(
                    db,
                    salon_id=salon.id,
                    branch_id=invoice.branch_id or "",
                    customer=cust,
                    txn_type="refund_reversal",
                    points_delta=-pts_to_reverse,
                    stamps_delta=stamp_rev,
                    invoice_id=invoice.id,
                    description=f"Reversed earned points/stamp ({new_status}) on invoice {invoice.invoice_number}",
                    performed_by_user_id=user.id if user else None,
                    performed_by_name=user.name if user else "Salon Manager",
                )

            if wallet_refund_dec > Decimal("0.00"):
                bal_before = quantize_money(to_decimal(cust.wallet_balance, "0.00"))
                bal_after = quantize_money(bal_before + wallet_refund_dec)
                cust.wallet_balance = float(bal_after)
                db.add(WalletTransactionModel(
                    salon_id=salon.id,
                    customer_id=cust.id,
                    invoice_id=invoice.id,
                    txn_type="refund_credit",
                    amount=float(wallet_refund_dec),
                    balance_before=float(bal_before),
                    balance_after=float(bal_after),
                    idempotency_key=f"inv_refund:{refund_rec.id}",
                    performed_by_user_id=user.id if user else None,
                    performed_by_name=user.name if user else "Salon Manager",
                    notes=f"Refund credit ({new_status}) for invoice {invoice.invoice_number}",
                ))

    # Proportionally reverse staff performance metrics (cumulative delta, no stylist commissions)
    prev_ratio = (already_refunded_dec / grand_total_dec) if grand_total_dec > Decimal("0.00") else Decimal("0.00")
    new_ratio = (new_total_refunded_dec / grand_total_dec) if grand_total_dec > Decimal("0.00") else Decimal("1.00")
    reverse_staff_performance_for_invoice(
        db, salon.id, invoice, items, prev_refunded_ratio=prev_ratio, new_refunded_ratio=new_ratio
    )

    # Reconcile open cash register shift totals only if this invoice was paid in the currently open shift
    shift_q = db.query(CashRegisterShiftModel).filter(
        CashRegisterShiftModel.salon_id == salon.id,
        CashRegisterShiftModel.status == "open",
    )
    if invoice.branch_id:
        shift_q = shift_q.filter(CashRegisterShiftModel.branch_id == invoice.branch_id)
    active_shift = shift_q.order_by(CashRegisterShiftModel.opened_at.desc()).first()
    if active_shift and invoice.paid_at and active_shift.opened_at and _to_naive_utc(invoice.paid_at) >= _to_naive_utc(active_shift.opened_at):
        _recalculate_shift_totals(db, active_shift)

    # Preserve historical PaymentModel audit trail; mark refunded only when fully refunded
    payments = db.query(PaymentModel).filter(
        PaymentModel.invoice_id == invoice.id,
        PaymentModel.salon_id == salon.id
    ).all()
    for p in payments:
        if new_status == "refunded":
            p.status = "refunded"
        p.notes = f"{new_status.replace('_', ' ').title()}: {refund_reason} (Total refunded: ₹{new_total_refunded:,.2f})"

    db.commit()
    db.refresh(invoice)
    db.refresh(refund_rec)

    remaining_by_tender = {
        t_k: float(max(Decimal("0.00"), quantize_money(remaining_tenders[t_k] - alloc_tenders[t_k])))
        for t_k in alloc_tenders
    }

    return {
        "success": True,
        "message": f"Invoice {invoice.invoice_number} {new_status.replace('_', ' ')} for ₹{refund_amount:,.2f}.",
        "remainingRefundable": float(quantize_money(grand_total_dec - new_total_refunded_dec)),
        "remainingByTender": remaining_by_tender,
        "invoice": invoice.to_dict(),
        "refund": refund_rec.to_dict(),
    }


# ============================================================================
# Dynamic Direct Salon Payments (Cash & UPI Direct-to-Salon)
# ============================================================================

@router.get("/payments/settings", tags=["Payments"])
def get_payment_settings(
    branch_id: Optional[str] = Query(None),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """
    Returns current salon payment settings.
    Accessible to all authenticated staff (managers & receptionists).
    Receptionists can view salon UPI and cash configuration for checkout.
    If branchId is provided, also returns branch-specific UPI override info.
    """
    user, salon = context
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    _settings_branch = None
    if effective_branch_id:
        _settings_branch = db.query(BranchModel).filter(
            BranchModel.id == effective_branch_id,
            BranchModel.salon_id == salon.id
        ).first()
    eff_vpa, eff_payee = _resolve_upi(_settings_branch, salon)
    return {
        "salonId": salon.id,
        "salonName": salon.name,
        "cashEnabled": salon.cash_enabled if salon.cash_enabled is not None else True,
        "upiEnabled": bool(eff_vpa),
        "isUpiConfigured": bool(eff_vpa),
        "upiId": eff_vpa,
        "upiPayeeName": eff_payee,
        "salonUpiId": salon.upi_id or "",
        "salonUpiPayeeName": salon.upi_payee_name or salon.name,
        "branchUpiId": _settings_branch.upi_id or "" if _settings_branch else "",
        "branchUpiPayeeName": _settings_branch.upi_payee_name or "" if _settings_branch else "",
        "paymentInstructions": salon.payment_instructions or "",
        "bankAccountName": salon.bank_account_name or "",
        "bankAccountNumber": salon.bank_account_number or "",
        "bankIfsc": salon.bank_ifsc or "",
        "bankName": salon.bank_name or "",
    }


@router.put("/payments/settings", tags=["Payments"])
def update_payment_settings(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """
    Manager-only endpoint to configure salon (or branch) direct payment destination.
    If payload contains 'branchId', updates that branch's UPI fields instead of the salon.
    Validates UPI VPA format, toggles Cash and UPI availability.
    Strictly tenant-isolated. Receptionists are rejected with 403 Forbidden.
    """
    user, salon = context

    # Branch-scoped UPI update
    assigned_branch = resolve_user_branch_id(user, salon.id, db)
    _target_branch_id = str(payload.get("branchId") or payload.get("branch_id") or "").strip()
    if assigned_branch:
        if _target_branch_id and _target_branch_id != assigned_branch:
            raise HTTPException(status_code=403, detail="Access restricted: you are only authorized for your assigned branch.")
        _target_branch_id = assigned_branch
    _target_branch = None
    if _target_branch_id:
        _target_branch = db.query(BranchModel).filter(
            BranchModel.id == _target_branch_id,
            BranchModel.salon_id == salon.id
        ).first()
        if not _target_branch:
            raise HTTPException(status_code=404, detail="Branch not found or does not belong to this salon.")
    elif assigned_branch:
        raise HTTPException(status_code=403, detail="Branch-scoped managers cannot modify salon-wide payment settings.")

    if _target_branch:
        # Update branch UPI only
        if "upiId" in payload:
            raw_upi = (payload.get("upiId") or "").strip()
            if raw_upi:
                if not UPI_VPA_REGEX.match(raw_upi):
                    raise HTTPException(status_code=422, detail="Invalid UPI ID format for branch. Use format username@bank.")
                _target_branch.upi_id = raw_upi
                _target_branch.upi_enabled = True
            else:
                _target_branch.upi_id = None
                _target_branch.upi_enabled = False
        if "upiPayeeName" in payload:
            _target_branch.upi_payee_name = (payload.get("upiPayeeName") or "").strip() or None
        if "upiEnabled" in payload:
            want_upi = bool(payload["upiEnabled"])
            if want_upi and not _target_branch.upi_id:
                raise HTTPException(status_code=400, detail="Cannot enable UPI for branch without a valid UPI ID.")
            _target_branch.upi_enabled = want_upi
        db.commit()
        db.refresh(_target_branch)
        db.refresh(salon)
        eff_vpa, eff_payee = _resolve_upi(_target_branch, salon)
        return {
            "success": True,
            "message": f"Branch '{_target_branch.name}' UPI settings updated.",
            "settings": {
                "branchId": _target_branch.id,
                "branchName": _target_branch.name,
                "upiId": eff_vpa,
                "upiPayeeName": eff_payee,
                "branchUpiId": _target_branch.upi_id or "",
                "branchUpiPayeeName": _target_branch.upi_payee_name or "",
                "upiEnabled": bool(_target_branch.upi_enabled and _target_branch.upi_id),
                "salonUpiId": salon.upi_id or "",
                "salonUpiPayeeName": salon.upi_payee_name or salon.name,
            }
        }

    # Salon-level update (existing behavior unchanged)
    if "cashEnabled" in payload:
        salon.cash_enabled = bool(payload["cashEnabled"])

    if "upiId" in payload:
        raw_upi = (payload.get("upiId") or "").strip()
        if raw_upi:
            if not UPI_VPA_REGEX.match(raw_upi):
                raise HTTPException(
                    status_code=422,
                    detail="Invalid UPI ID format. Standard UPI VPA must follow format username@bank (e.g., salon@okhdfcbank or 9845011223@paytm)."
                )
            salon.upi_id = raw_upi
        else:
            salon.upi_id = None
            salon.upi_enabled = False

    if "upiPayeeName" in payload:
        salon.upi_payee_name = (payload["upiPayeeName"] or "").strip() or salon.name

    if "upiEnabled" in payload:
        want_upi = bool(payload["upiEnabled"])
        if want_upi and not salon.upi_id:
            raise HTTPException(
                status_code=400,
                detail="Cannot enable UPI payments without configuring a valid UPI ID (VPA)."
            )
        salon.upi_enabled = want_upi

    if "paymentInstructions" in payload:
        salon.payment_instructions = str(payload.get("paymentInstructions") or "").strip()

    if "bankAccountName" in payload:
        salon.bank_account_name = str(payload.get("bankAccountName") or "").strip()
    if "bankAccountNumber" in payload:
        salon.bank_account_number = str(payload.get("bankAccountNumber") or "").strip()
    if "bankIfsc" in payload:
        salon.bank_ifsc = str(payload.get("bankIfsc") or "").strip().upper()
    if "bankName" in payload:
        salon.bank_name = str(payload.get("bankName") or "").strip()

    db.commit()
    db.refresh(salon)

    return {
        "success": True,
        "message": "Salon payment settings successfully updated.",
        "settings": {
            "salonId": salon.id,
            "salonName": salon.name,
            "cashEnabled": salon.cash_enabled if salon.cash_enabled is not None else True,
            "upiEnabled": bool(salon.upi_enabled and salon.upi_id),
            "isUpiConfigured": bool(salon.upi_id and salon.upi_id.strip()),
            "upiId": salon.upi_id or "",
            "upiPayeeName": salon.upi_payee_name or salon.name,
            "paymentInstructions": salon.payment_instructions or "",
            "bankAccountName": salon.bank_account_name or "",
            "bankAccountNumber": salon.bank_account_number or "",
            "bankIfsc": salon.bank_ifsc or "",
            "bankName": salon.bank_name or "",
        }
    }


@router.post("/payments/generate-upi-qr", tags=["Payments"])
def generate_upi_qr(
    payload: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """
    Generates dynamic UPI QR code data and intent URI for salon customer counter scan.
    Recalculates or validates invoice totals server-side.
    Supports per-branch UPI: pass branchId in payload to use branch UPI (falls back to salon UPI).
    """
    user, salon = context

    invoice_id = payload.get("invoiceId")
    invoice_number = payload.get("invoiceNumber")
    amount = 0.0
    invoice_obj = None

    if invoice_id:
        invoice_obj = db.query(InvoiceModel).filter(
            InvoiceModel.id == invoice_id,
            InvoiceModel.salon_id == salon.id
        ).first()
        if not invoice_obj:
            raise HTTPException(status_code=404, detail="Invoice not found")
        assert_record_branch_access(user, salon.id, invoice_obj.branch_id, db)
        amount = invoice_obj.grand_total
        invoice_number = invoice_obj.invoice_number
    elif invoice_number:
        invoice_obj = db.query(InvoiceModel).filter(
            InvoiceModel.invoice_number == invoice_number,
            InvoiceModel.salon_id == salon.id
        ).first()
        if invoice_obj:
            assert_record_branch_access(user, salon.id, invoice_obj.branch_id, db)
            amount = invoice_obj.grand_total
        else:
            amount = float(payload.get("amount") or 0.0)
    else:
        amount = float(payload.get("amount") or 0.0)

    req_qr_branch_id = str(payload.get("branchId") or payload.get("branch_id") or "").strip()
    if not req_qr_branch_id and invoice_obj and invoice_obj.branch_id:
        req_qr_branch_id = invoice_obj.branch_id
    eff_qr_branch_id = resolve_authorized_branch_id(user, salon.id, req_qr_branch_id or None, db)
    qr_staff = assert_billing_mode_allows_caller(user, salon, eff_qr_branch_id, db)
    if qr_staff and invoice_obj and not _is_invoice_owned_by_staff(invoice_obj, qr_staff, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: you can only generate payment QR codes for your own bills.",
        )
    _qr_branch = db.query(BranchModel).filter(
        BranchModel.id == eff_qr_branch_id,
        BranchModel.salon_id == salon.id
    ).first() if eff_qr_branch_id else None
    payee_vpa, payee_name = _resolve_upi(_qr_branch, salon)

    if not payee_vpa:
        raise HTTPException(
            status_code=400,
            detail="UPI payments are currently disabled or not configured for this salon. Please select Cash or configure UPI in Salon Settings."
        )

    if amount <= 0:
        raise HTTPException(status_code=400, detail="Payable amount must be greater than zero.")

    payee_vpa = payee_vpa  # already resolved via _resolve_upi above
    payee_name = payee_name  # already resolved via _resolve_upi above
    txn_ref = f"RVX-{invoice_number or uuid.uuid4().hex[:8].upper()}"
    note = f"Invoice {invoice_number or 'POS'}"

    upi_intent = generate_upi_payment_uri(
        vpa=payee_vpa,
        payee_name=payee_name,
        amount=amount,
        invoice_ref=note
    )
    qr_data_url = generate_qr_base64(upi_intent)

    instructions = (
        salon.payment_instructions
        or "Instruct customer to scan QR code with any UPI app (Google Pay, PhonePe, Paytm, BHIM, Cred). Front desk staff must verify funds arrival in the salon bank/UPI account before confirming payment."
    )

    return {
        "success": True,
        "merchantVpa": payee_vpa,
        "payeeName": payee_name,
        "amount": round(amount, 2),
        "currency": "INR",
        "invoiceNumber": invoice_number,
        "transactionRef": txn_ref,
        "upiIntent": upi_intent,
        "upi_intent": upi_intent,
        "qrDataUrl": qr_data_url,
        "qr_svg_url": qr_data_url,
        "instructions": instructions,
        "verificationRequired": True,
        "verificationType": "manual_counter_verification",
    }


@router.post("/invoices/{invoice_id}/payments/confirm", tags=["Payments"])
def confirm_invoice_payment(
    invoice_id: str,
    payload: Dict[str, Any] = Body(default={}),
    request: Request = None,
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """
    Explicit payment confirmation endpoint for Cash & UPI.
    - Cash: validates amount received >= grand_total, calculates change given.
    - UPI: requires explicit manual receptionist confirmation that funds entered salon account.
    - Prevents duplicate confirmations.
    - Atomically writes Payment record, updates Invoice status to PAID, and logs cash register shift.
    """
    user, salon = context

    invoice = apply_for_update(
        db.query(InvoiceModel).filter(
            InvoiceModel.id == invoice_id,
            InvoiceModel.salon_id == salon.id
        ),
        db,
    ).first()

    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")

    assert_record_branch_access(user, salon.id, invoice.branch_id, db)
    conf_staff = assert_billing_mode_allows_caller(user, salon, invoice.branch_id, db)
    if conf_staff and not _is_invoice_owned_by_staff(invoice, conf_staff, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: you can only confirm payments for your own bills.",
        )

    if invoice.status == "paid":
        raise HTTPException(status_code=400, detail="Invoice has already been paid and settled. Duplicate payment confirmation blocked.")
    if invoice.status != "pending":
        raise HTTPException(status_code=400, detail=f"Cannot confirm payment for invoice with status '{invoice.status}'.")

    raw_method = str(payload.get("paymentMethod") or invoice.payment_method or "CASH").upper()
    if "SPLIT" in raw_method:
        payment_method = "SPLIT"
    elif "WALLET" in raw_method:
        payment_method = "WALLET"
    elif "CASH" in raw_method:
        payment_method = "CASH"
    elif "UPI" in raw_method or "PHONEPE" in raw_method or "GPAY" in raw_method:
        payment_method = "UPI"
    elif "CARD" in raw_method:
        payment_method = "CARD"
    else:
        payment_method = raw_method

    # Resolve effective UPI for the invoice's branch
    _confirm_branch = db.query(BranchModel).filter(
        BranchModel.id == invoice.branch_id,
        BranchModel.salon_id == salon.id
    ).first() if invoice.branch_id else None
    conf_upi_vpa, conf_upi_payee = _resolve_upi(_confirm_branch, salon)

    grand_total_dec = quantize_money(to_decimal(invoice.grand_total, "0.00"))
    amount_received = float(grand_total_dec)
    change_given = 0.0
    split_bd_confirm: Dict[str, Any] = {}
    wallet_debit_confirm = Decimal("0.00")

    if payment_method == "CASH":
        if not salon.cash_enabled:
            raise HTTPException(status_code=400, detail="Cash payment is currently disabled for this salon.")

        raw_amt = payload.get("amountReceived") if payload.get("amountReceived") is not None else (
            payload.get("amountTendered") if payload.get("amountTendered") is not None else invoice.grand_total
        )
        amt_rec_dec = quantize_money(to_decimal(raw_amt, "0.00"))

        if amt_rec_dec < Decimal("0.00"):
            raise HTTPException(status_code=400, detail="Amount received must be non-negative.")

        if amt_rec_dec < grand_total_dec:
            raise HTTPException(
                status_code=400,
                detail=f"Insufficient cash received. Final payable amount is ₹{invoice.grand_total:,.2f}, but only ₹{float(amt_rec_dec):,.2f} received."
            )

        amount_received = float(amt_rec_dec)
        change_given = float(quantize_money(amt_rec_dec - grand_total_dec))
        txn_ref = payload.get("transactionReference") or f"BC-TXN-CASH-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        verification_method = "manual_cash_counter"

    elif payment_method == "UPI":
        if not conf_upi_vpa:
            raise HTTPException(
                status_code=400,
                detail="UPI payment is currently disabled or not configured for this salon. Please select Cash or configure UPI in Salon Settings."
            )

        explicit_verification = payload.get("explicitVerification")
        if explicit_verification is not True and payload.get("confirmedByStaff") is not True:
            raise HTTPException(
                status_code=400,
                detail="Payment verification required. Front desk staff must explicitly verify that funds were received in the salon bank/UPI account before confirming payment."
            )

        if payload.get("amountReceived") is not None:
            amt_rec_dec = quantize_money(to_decimal(payload.get("amountReceived"), "0.00"))
            if amt_rec_dec != grand_total_dec:
                raise HTTPException(
                    status_code=400,
                    detail=f"UPI payment amount (₹{float(amt_rec_dec):,.2f}) must equal grand total (₹{float(grand_total_dec):,.2f})."
                )

        provided_ref = str(payload.get("transactionReference") or payload.get("bankReference") or "").strip()
        if provided_ref:
            duplicate_payment = db.query(PaymentModel).filter(
                PaymentModel.salon_id == salon.id,
                PaymentModel.status == "completed",
                PaymentModel.provider_ref_id == provided_ref,
            ).first()
            if duplicate_payment:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Duplicate Bank Reference / UTR '{provided_ref}' detected. This reference has already been used for another paid bill."
                )

        txn_ref = provided_ref or f"BC-TXN-UPI-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        verification_method = "manual_receptionist_upi_verification"

    elif payment_method == "WALLET":
        if not invoice.customer_id or invoice.customer_id == "cst_walkin":
            raise HTTPException(status_code=400, detail="Wallet payment requires a registered salon customer.")
        wallet_debit_confirm = grand_total_dec
        txn_ref = payload.get("transactionReference") or f"BC-TXN-WALLET-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        verification_method = "wallet_debit"

    elif payment_method == "SPLIT":
        raw_bd = payload.get("paymentBreakdown") or payload.get("splitDetails")
        if not raw_bd and invoice.payment_breakdown_json:
            try:
                raw_bd = json.loads(invoice.payment_breakdown_json)
            except Exception:
                raw_bd = {}
        if not isinstance(raw_bd, dict):
            raise HTTPException(status_code=400, detail="Valid split payment breakdown is required.")
        c_p = quantize_money(to_decimal(raw_bd.get("cash"), "0.00"))
        u_p = quantize_money(to_decimal(raw_bd.get("upi"), "0.00"))
        cd_p = quantize_money(to_decimal(raw_bd.get("card"), "0.00"))
        w_p = quantize_money(to_decimal(raw_bd.get("wallet"), "0.00"))
        if any(x < Decimal("0.00") for x in (c_p, u_p, cd_p, w_p)):
            raise HTTPException(status_code=400, detail="Split payment amounts cannot be negative.")
        if c_p > Decimal("0.00") and not salon.cash_enabled:
            raise HTTPException(status_code=400, detail="Cash payment is currently disabled for this salon.")
        if u_p > Decimal("0.00") and not conf_upi_vpa:
            raise HTTPException(status_code=400, detail="UPI payment is not configured for this branch or salon.")
        s_sum = quantize_money(c_p + u_p + cd_p + w_p)
        if s_sum < grand_total_dec:
            raise HTTPException(
                status_code=400,
                detail=f"Split payment total (₹{float(s_sum):,.2f}) is less than grand total (₹{float(grand_total_dec):,.2f})."
            )
        if w_p > Decimal("0.00") and (not invoice.customer_id or invoice.customer_id == "cst_walkin"):
            raise HTTPException(status_code=400, detail="Wallet portion requires a registered salon customer.")
        wallet_debit_confirm = w_p
        split_bd_confirm = {"cash": float(c_p), "upi": float(u_p), "card": float(cd_p), "wallet": float(w_p)}
        amount_received = float(s_sum)
        change_given = max(0.0, float(quantize_money(s_sum - grand_total_dec)))
        txn_ref = payload.get("transactionReference") or f"BC-TXN-SPLIT-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        verification_method = "split_payment_confirmation"

    else:
        if payload.get("amountReceived") is not None:
            amt_rec_dec = quantize_money(to_decimal(payload.get("amountReceived"), "0.00"))
            if amt_rec_dec != grand_total_dec:
                raise HTTPException(
                    status_code=400,
                    detail=f"Payment amount (₹{float(amt_rec_dec):,.2f}) must equal grand total (₹{float(grand_total_dec):,.2f})."
                )
        txn_ref = payload.get("transactionReference") or f"BC-TXN-{payment_method}-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        verification_method = "manual_counter"

    # Atomic conditional status transition from 'pending' -> 'paid' to block duplicate confirmations
    paid_ts = datetime.utcnow()
    updated_inv = db.query(InvoiceModel).filter(
        InvoiceModel.id == invoice.id,
        InvoiceModel.salon_id == salon.id,
        InvoiceModel.status == "pending",
    ).update(
        {
            InvoiceModel.status: "paid",
            InvoiceModel.payment_method: payment_method,
            InvoiceModel.amount_received: amount_received,
            InvoiceModel.change_given: change_given,
            InvoiceModel.payment_reference: txn_ref,
            InvoiceModel.verified_by_name: user.name if user else "Front Desk Staff",
            InvoiceModel.verified_by_user_id: user.id if user else None,
            InvoiceModel.paid_at: paid_ts,
        },
        synchronize_session=False,
    )
    if updated_inv == 0:
        raise HTTPException(status_code=400, detail="Invoice has already been paid and settled. Duplicate payment confirmation blocked.")
    db.refresh(invoice)

    if wallet_debit_confirm > Decimal("0.00"):
        upd_w = db.query(CustomerModel).filter(
            CustomerModel.id == invoice.customer_id,
            CustomerModel.salon_id == salon.id,
            CustomerModel.wallet_balance >= float(wallet_debit_confirm),
        ).update(
            {CustomerModel.wallet_balance: CustomerModel.wallet_balance - float(wallet_debit_confirm)},
            synchronize_session=False,
        )
        if upd_w != 1:
            db.rollback()
            raise HTTPException(status_code=400, detail="Insufficient customer wallet balance to confirm this payment.")
        w_cust = db.query(CustomerModel).filter(CustomerModel.id == invoice.customer_id, CustomerModel.salon_id == salon.id).first()
        bal_after = float(w_cust.wallet_balance or 0.0) if w_cust else 0.0
        db.add(WalletTransactionModel(
            salon_id=salon.id,
            customer_id=invoice.customer_id,
            invoice_id=invoice.id,
            txn_type="debit",
            amount=float(wallet_debit_confirm),
            balance_before=round(bal_after + float(wallet_debit_confirm), 2),
            balance_after=bal_after,
            idempotency_key=f"inv_confirm:{invoice.id}",
            performed_by_user_id=user.id if user else None,
            performed_by_name=user.name if user else "Front Desk Staff",
            notes=f"Wallet settlement on invoice {invoice.invoice_number}",
        ))
    if payment_method == "SPLIT":
        invoice.payment_breakdown_json = json.dumps(split_bd_confirm)

    # Create completed Payment record
    payment = PaymentModel(
        id=f"pay_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        invoice_id=invoice.id,
        amount=invoice.grand_total,
        currency="INR",
        method=payment_method,
        status="completed",
        provider_ref_id=txn_ref,
        verification_method=verification_method,
        verified_by_user_id=user.id if user else None,
        verified_by_name=user.name if user else "Front Desk Staff",
        amount_received=amount_received,
        change_given=change_given,
        upi_vpa_snapshot=conf_upi_vpa if payment_method == "UPI" else None,
        upi_payee_name_snapshot=conf_upi_payee if payment_method == "UPI" else None,
        upi_uri_snapshot=generate_upi_payment_uri(conf_upi_vpa, conf_upi_payee, invoice.grand_total, invoice.invoice_number) if payment_method == "UPI" and conf_upi_vpa else None,
        notes=payload.get("notes") or invoice.notes or "",
        audit_metadata_json=json.dumps({
            "confirmed_by_role": user.role if user else "STAFF",
            "confirmed_by_name": user.name if user else "Staff",
            "timestamp": datetime.utcnow().isoformat(),
        }),
        created_at=datetime.utcnow(),
        confirmed_at=datetime.utcnow(),
    )
    db.add(payment)

    # Mark invoice paid
    invoice.status = "paid"
    invoice.payment_method = payment_method
    invoice.amount_received = amount_received
    invoice.change_given = change_given
    invoice.payment_reference = txn_ref
    invoice.verified_by_name = user.name if user else "Front Desk Staff"
    invoice.verified_by_user_id = user.id if user else None
    invoice.paid_at = datetime.utcnow()

    split_bd = payload.get("paymentBreakdown") or payload.get("splitDetails")
    if not split_bd and invoice.payment_breakdown_json:
        try:
            split_bd = json.loads(invoice.payment_breakdown_json)
        except Exception:
            split_bd = {}
    _settle_pending_invoice_side_effects(db, salon.id, invoice, user, payment_method, split_breakdown=split_bd)

    db.commit()
    db.refresh(invoice)

    # Non-blocking queue of digital invoice / payment confirmation via Salon's own WhatsApp connection
    if invoice.status == "paid" and invoice.customer_phone:
        try:
            from app.core.models import WhatsAppConnectionModel, WhatsAppNotificationPreferenceModel
            from app.services.whatsapp import whatsapp_message_router, MessageCategory
            conn = db.query(WhatsAppConnectionModel).filter(
                WhatsAppConnectionModel.tenant_id == salon.id,
                WhatsAppConnectionModel.connection_status == "connected",
            ).first()
            if conn:
                pref = db.query(WhatsAppNotificationPreferenceModel).filter(
                    WhatsAppNotificationPreferenceModel.tenant_id == salon.id,
                    WhatsAppNotificationPreferenceModel.channel_type == "SALON",
                    WhatsAppNotificationPreferenceModel.notification_type == "CUSTOMER_INVOICE",
                ).first()
                if not pref or pref.is_enabled:
                    msg_text = (
                        f"✨ *Thank you for visiting {salon.name}, {invoice.customer_name}!*\n\n"
                        f"🧾 Invoice: *#{invoice.invoice_number}*\n"
                        f"💰 Amount Paid: *₹{float(invoice.grand_total or 0):,.2f}*\n"
                        f"💳 Method: {invoice.payment_method}"
                    )
                    whatsapp_message_router.enqueue_message(
                        db=db,
                        tenant_id=salon.id,
                        category=MessageCategory.CUSTOMER_INVOICE,
                        recipient_number=invoice.customer_phone,
                        customer_name=invoice.customer_name,
                        message_text=msg_text,
                        template_name="ruvexi_service_receipt",
                        template_params=[invoice.customer_name, salon.name, invoice.invoice_number, f"₹{float(invoice.grand_total or 0):,.2f}"],
                        idempotency_key=f"inv_paid:{invoice.id}",
                    )
        except Exception:
            pass
    db.refresh(payment)

    # Automated WhatsApp Receipt Dispatch
    whatsapp_dispatched = False
    clean_customer_phone = "".join(filter(str.isdigit, str(invoice.customer_phone or "")))
    if clean_customer_phone and len(clean_customer_phone) >= 10:
        if salon.whatsapp_status == "connected" and salon.whatsapp_access_token:
            try:
                import asyncio
                import threading
                try:
                    inv_items_parsed = json.loads(invoice.items_json or "[]")
                except Exception:
                    inv_items_parsed = []
                dec_token = decrypt_secret(salon.whatsapp_access_token) or salon.whatsapp_access_token

                def _send_wa_bg():
                    try:
                        asyncio.run(
                            whatsapp_service.send_bill_notification(
                                to_phone=clean_customer_phone,
                                customer_name=invoice.customer_name or "Valued Client",
                                invoice_number=invoice.invoice_number,
                                total_amount=invoice.grand_total,
                                items=inv_items_parsed,
                                salon_name=salon.name,
                                phone_number_id=salon.whatsapp_phone_number_id,
                                access_token=dec_token,
                            )
                        )
                    except Exception:
                        pass

                threading.Thread(target=_send_wa_bg, daemon=True).start()
                whatsapp_dispatched = True
            except Exception as wa_err:
                print(f"[Auto-WhatsApp Dispatch Notice] {wa_err}")

    return {
        "success": True,
        "message": f"Payment of ₹{invoice.grand_total:,.2f} via {payment_method} successfully confirmed.",
        "invoice": invoice.to_dict(),
        "payment": payment.to_dict(),
        "receipt": {
            "salonName": salon.name,
            "branch": salon.branch,
            "address": salon.address,
            "phone": salon.phone,
            "gstin": salon.gstin,
            "invoiceNumber": invoice.invoice_number,
            "customerName": invoice.customer_name,
            "customerPhone": invoice.customer_phone,
            "subtotal": invoice.subtotal,
            "discount": invoice.discount_amount,
            "taxAmount": invoice.tax_amount,
            "grandTotal": invoice.grand_total,
            "paymentMethod": payment_method,
            "amountReceived": amount_received,
            "changeGiven": change_given,
            "transactionReference": txn_ref,
            "confirmedAt": payment.confirmed_at.isoformat() if payment.confirmed_at else None,
            "confirmedBy": payment.verified_by_name,
            "status": "PAID",
        }
    }


@router.get("/invoices/{invoice_id}/payments", tags=["Payments"])
def get_invoice_payments(
    invoice_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """
    Returns audit trail of payments recorded for a specific invoice.
    Tenant-isolated.
    """
    user, salon = context
    invoice = db.query(InvoiceModel).filter(
        InvoiceModel.id == invoice_id,
        InvoiceModel.salon_id == salon.id
    ).first()

    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")
    assert_record_branch_access(user, salon.id, invoice.branch_id, db)
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=invoice.branch_id)
        if not _is_invoice_owned_by_staff(invoice, linked_st, user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access restricted: you can only view payments for your own invoices.",
            )

    payments = db.query(PaymentModel).filter(
        PaymentModel.invoice_id == invoice.id,
        PaymentModel.salon_id == salon.id
    ).order_by(PaymentModel.created_at.desc()).all()

    return [p.to_dict() for p in payments]




# ============================================================================
# Retention Follow-ups
# ============================================================================
@router.get("/followups", tags=["FollowUps"])
def get_followups(
    branch_id: Optional[str] = Query(None),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    followups = (
        db.query(FollowUpModel)
        .filter(FollowUpModel.salon_id == salon.id)
        .order_by(FollowUpModel.id.desc())
        .all()
    )
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=effective_branch_id)
        owned_cids, owned_phones = _build_staff_customer_ownership_sets(
            db, salon.id, effective_branch_id, linked_st, user
        )
        custs = db.query(CustomerModel).filter(CustomerModel.salon_id == salon.id).all()
        custs = filter_branch_scoped_records(custs, effective_branch_id)
        my_cids = {
            c.id for c in custs
            if _is_customer_owned_by_staff(c, linked_st, owned_cids, owned_phones)
        }
        followups = [flw for flw in followups if flw.customer_id and flw.customer_id in my_cids]
    elif effective_branch_id:
        all_custs = db.query(CustomerModel).filter(CustomerModel.salon_id == salon.id).all()
        all_cids = {c.id for c in all_custs}
        br_cids = {c.id for c in filter_branch_scoped_records(all_custs, effective_branch_id)}
        followups = [
            flw for flw in followups
            if (not flw.customer_id or flw.customer_id not in all_cids or flw.customer_id in br_cids)
        ]
    return [flw.to_dict() for flw in followups]


@router.post("/followups", tags=["FollowUps"])
def create_followup(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    raw_status = str(data.get("status") or "pending").strip().lower()
    norm_status = "sent" if raw_status in ("sent", "delivered") else "pending"
    eff_branch = resolve_write_branch_id(
        user, salon.id, data.get("branchId") or data.get("branch_id"), db, fallback=""
    )
    linked_st = (
        resolve_linked_staff_record(db, user, salon.id, branch_id=eff_branch)
        if is_staff_user(user)
        else None
    )
    flw_cust = None
    req_flw_cid = str(data.get("customerId") or "").strip()
    if req_flw_cid and not req_flw_cid.startswith("tmp_") and req_flw_cid != "cst_walkin":
        flw_cust = db.query(CustomerModel).filter(
            CustomerModel.id == req_flw_cid,
            CustomerModel.salon_id == salon.id,
        ).first()
    if flw_cust is None:
        flw_cust = _upsert_salon_customer(
            db,
            salon_id=salon.id,
            branch_id=eff_branch,
            name=data.get("customerName"),
            phone=data.get("customerPhone"),
            tags=["Follow-Up"],
            assigned_staff_id=linked_st.id if linked_st else "",
            preferred_staff=linked_st.name if linked_st else "",
            caller=user,
            linked_staff=linked_st,
            allow_create_without_phone=False,
        )
    flw = FollowUpModel(
        id=f"flw_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        customer_id=flw_cust.id if flw_cust else req_flw_cid,
        customer_name=str(data.get("customerName") or (flw_cust.name if flw_cust else "Valued Client")).strip(),
        customer_phone=str(data.get("customerPhone") or (flw_cust.phone if flw_cust else "")).strip(),
        service_name=data.get("serviceName") or data.get("serviceTrigger") or "Service",
        trigger_reason=data.get("triggerReason") or data.get("serviceTrigger") or "Rebooking Check-In",
        suggested_message=data.get("suggestedMessage", ""),
        status=norm_status,
        due_date=data.get("dueDate") or data.get("scheduledFor") or "",
        campaign_type=data.get("campaignType", "Rebooking Reminder"),
        discount_offer=data.get("discountOffer", ""),
    )
    db.add(flw)
    db.commit()
    db.refresh(flw)
    return flw.to_dict()


@router.post("/followups/{followup_id}/sent", tags=["FollowUps"])
def mark_followup_sent(
    followup_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    flw = db.query(FollowUpModel).filter(
        FollowUpModel.id == followup_id,
        FollowUpModel.salon_id == salon.id
    ).first()
    if flw:
        cust = (
            db.query(CustomerModel).filter(CustomerModel.id == flw.customer_id, CustomerModel.salon_id == salon.id).first()
            if flw.customer_id
            else None
        )
        if cust:
            assert_record_branch_access(user, salon.id, cust.branch_id, db)
        if is_staff_user(user):
            eff_b = resolve_user_branch_id(user, salon.id, db)
            linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=eff_b)
            owned_cids, owned_phones = _build_staff_customer_ownership_sets(
                db, salon.id, eff_b, linked_st, user
            )
            if not cust or not _is_customer_owned_by_staff(cust, linked_st, owned_cids, owned_phones):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Access restricted: you can only update follow-ups for your own clients.",
                )
        flw.status = "sent"
        db.commit()
        db.refresh(flw)
        return flw.to_dict()
    raise HTTPException(status_code=404, detail="Followup not found")


# ============================================================================
# Feedbacks & Reviews
# ============================================================================
@router.get("/feedbacks", tags=["Feedbacks"])
def get_feedbacks(
    branch_id: Optional[str] = Query(None),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    feedbacks = (
        db.query(FeedbackModel)
        .filter(FeedbackModel.salon_id == salon.id)
        .order_by(FeedbackModel.id.desc())
        .all()
    )
    if is_staff_user(user):
        linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=effective_branch_id)
        all_custs = db.query(CustomerModel).filter(CustomerModel.salon_id == salon.id).all()
        br_custs = filter_branch_scoped_records(all_custs, effective_branch_id)
        owned_cids, owned_phones = _build_staff_customer_ownership_sets(
            db, salon.id, effective_branch_id, linked_st, user
        )
        my_custs = [c for c in br_custs if _is_customer_owned_by_staff(c, linked_st, owned_cids, owned_phones)]
        feedbacks = _filter_feedbacks_for_scope(
            feedbacks,
            is_staff=True,
            linked_staff=linked_st,
            scoped_customers=my_custs,
            all_salon_customers=all_custs,
            scoped_staff=[linked_st] if linked_st else [],
        )
    elif effective_branch_id:
        all_custs = db.query(CustomerModel).filter(CustomerModel.salon_id == salon.id).all()
        br_custs = filter_branch_scoped_records(all_custs, effective_branch_id)
        br_staff = filter_branch_scoped_records(
            db.query(StaffModel).filter(StaffModel.salon_id == salon.id).all(),
            effective_branch_id,
        )
        feedbacks = _filter_feedbacks_for_scope(
            feedbacks,
            is_staff=False,
            linked_staff=None,
            scoped_customers=br_custs,
            all_salon_customers=all_custs,
            scoped_staff=br_staff,
        )
    return [fb.to_dict() for fb in feedbacks]


@router.post("/feedbacks", tags=["Feedbacks"])
def create_feedback(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    user, salon = context
    eff_branch = resolve_write_branch_id(
        user, salon.id, data.get("branchId") or data.get("branch_id"), db, fallback=""
    )
    linked_st = (
        resolve_linked_staff_record(db, user, salon.id, branch_id=eff_branch)
        if is_staff_user(user)
        else None
    )
    _upsert_salon_customer(
        db,
        salon_id=salon.id,
        branch_id=eff_branch,
        name=data.get("customerName"),
        phone=data.get("customerPhone"),
        preferred_staff=data.get("staffName"),
        last_service=data.get("serviceName"),
        assigned_staff_id=linked_st.id if linked_st else "",
        tags=["Feedback Client"],
        caller=user,
        linked_staff=linked_st,
        allow_create_without_phone=False,
    )
    tags = data.get("tags") or data.get("improvementTags") or ["Service Experience"]
    rating_val = int(data.get("rating") or data.get("serviceRating") or 5)
    fb = FeedbackModel(
        id=f"fb_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        customer_name=data.get("customerName", "Guest"),
        customer_phone=str(data.get("customerPhone") or ""),
        staff_name=data.get("staffName", ""),
        service_name=data.get("serviceName", ""),
        rating=max(1, min(5, rating_val)),
        comment=data.get("comment", ""),
        date=data.get("date") or datetime.utcnow().strftime("%Y-%m-%d"),
        tags_json=json.dumps(tags),
    )
    db.add(fb)
    db.commit()
    db.refresh(fb)
    return fb.to_dict()


# ============================================================================
# Server-Side Reports & Business Intelligence (Manager Only)
# ============================================================================
@router.get("/reports/summary", tags=["Reports"])
def get_reports_summary(
    range_filter: Optional[str] = Query("month", alias="range"),
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    branch_id: Optional[str] = None,
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """
    Computes server-side revenue, tax, discount, commission, expense, service popularity,
    feedback ratings, and profitability analytics filtered by date range and branch.
    """
    user, salon = context
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    all_invoices = db.query(InvoiceModel).filter(InvoiceModel.salon_id == salon.id).all()
    all_expenses = db.query(ExpenseModel).filter(ExpenseModel.salon_id == salon.id).all()
    staff_members = db.query(StaffModel).filter(StaffModel.salon_id == salon.id).all()
    appointments = db.query(AppointmentModel).filter(AppointmentModel.salon_id == salon.id).all()
    customers = filter_out_staff_customers(
        db,
        salon.id,
        db.query(CustomerModel).filter(CustomerModel.salon_id == salon.id).all(),
    )
    feedbacks = db.query(FeedbackModel).filter(FeedbackModel.salon_id == salon.id).all()

    all_customers = customers
    if effective_branch_id:
        all_invoices = filter_branch_scoped_records(all_invoices, effective_branch_id)
        all_expenses = filter_branch_scoped_records(all_expenses, effective_branch_id)
        appointments = filter_branch_scoped_records(appointments, effective_branch_id)
        staff_members = filter_branch_scoped_records(staff_members, effective_branch_id)
        customers = filter_branch_scoped_records(customers, effective_branch_id)
        feedbacks = _filter_feedbacks_for_scope(
            feedbacks,
            is_staff=False,
            linked_staff=None,
            scoped_customers=customers,
            all_salon_customers=all_customers,
            scoped_staff=staff_members,
        )

    now = datetime.utcnow()
    range_key = str(range_filter or "month").lower()
    if range_key == "today":
        cutoff = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elif range_key == "week":
        cutoff = now - timedelta(days=7)
    elif range_key == "month":
        cutoff = now - timedelta(days=30)
    else:
        cutoff = None

    def parse_iso_dt(raw: Any) -> Optional[datetime]:
        if isinstance(raw, datetime):
            return _to_naive_utc(raw)
        if not raw:
            return None
        s = str(raw).strip().replace("Z", "")
        for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(s[:26], fmt)
            except Exception:
                continue
        return None

    start_bound = parse_iso_dt(start_date) if start_date else None
    end_bound = parse_iso_dt(end_date) if end_date else None
    if end_bound and len(str(end_date or "").strip()) <= 10:
        end_bound = end_bound.replace(hour=23, minute=59, second=59, microsecond=999999)

    def in_window(dt_val: Any) -> bool:
        parsed = parse_iso_dt(dt_val)
        if not parsed:
            return not (cutoff or start_bound or end_bound)
        if start_bound and parsed < start_bound:
            return False
        if end_bound and parsed > end_bound:
            return False
        if not start_bound and not end_bound and cutoff and parsed < cutoff:
            return False
        return True

    invoices = [i for i in all_invoices if in_window(i.paid_at or i.created_at)]
    expenses = [e for e in all_expenses if in_window(e.date)]
    appts_in_range = [a for a in appointments if in_window(a.date or a.created_at)]

    settled_invoices = [i for i in invoices if (i.status or "").lower() in ("paid", "partially_refunded")]
    all_billed_invoices = [i for i in invoices if (i.status or "").lower() in ("paid", "partially_refunded", "refunded")]
    paid_invoices = settled_invoices
    refunded_invoices = [i for i in invoices if (i.status or "").lower() in ("refunded", "partially_refunded")]
    pending_invoices = [i for i in invoices if (i.status or "").lower() in ("pending", "partially_paid", "draft")]

    gross_revenue = sum(float(i.grand_total or 0.0) for i in all_billed_invoices)
    subtotal_revenue = sum(float(i.subtotal or 0.0) for i in all_billed_invoices)
    total_discounts = sum(float(i.discount_amount or 0.0) for i in all_billed_invoices)
    total_tax = sum(float(i.tax_amount or 0.0) for i in all_billed_invoices)
    cgst_total = sum(float(i.cgst or 0.0) for i in all_billed_invoices)
    sgst_total = sum(float(i.sgst or 0.0) for i in all_billed_invoices)
    refunds_total = sum(
        float(i.refund_amount if (i.refund_amount is not None and float(i.refund_amount or 0.0) > 0) else (i.grand_total if (i.status or "").lower() == "refunded" else 0.0))
        for i in refunded_invoices
    )
    pending_total = sum(float(i.grand_total or 0.0) for i in pending_invoices)
    net_revenue = max(0.0, round(gross_revenue - refunds_total, 2))

    # Payment method breakdown (decomposes SPLIT tenders and scales for partial refunds)
    payment_breakdown = {"UPI": 0.0, "Cash": 0.0, "Card": 0.0, "Split": 0.0, "Wallet": 0.0}
    for inv in settled_invoices:
        pm = (inv.payment_method or "UPI").lower()
        gt_val = float(inv.grand_total or 0.0)
        ref_val = float(inv.refund_amount or 0.0)
        net_val = max(0.0, gt_val - ref_val)
        ratio = (net_val / gt_val) if gt_val > 0 else 0.0
        if "split" in pm:
            try:
                bd = json.loads(inv.payment_breakdown_json) if inv.payment_breakdown_json else {}
            except Exception:
                bd = {}
            if isinstance(bd, dict) and any(float(bd.get(k) or 0.0) > 0 for k in ("cash", "upi", "card", "wallet")):
                payment_breakdown["Cash"] += float(bd.get("cash") or 0.0) * ratio
                payment_breakdown["UPI"] += float(bd.get("upi") or 0.0) * ratio
                payment_breakdown["Card"] += float(bd.get("card") or 0.0) * ratio
                payment_breakdown["Wallet"] += float(bd.get("wallet") or 0.0) * ratio
            else:
                payment_breakdown["Split"] += net_val
        elif "upi" in pm or "razorpay" in pm:
            payment_breakdown["UPI"] += net_val
        elif "cash" in pm:
            payment_breakdown["Cash"] += net_val
        elif "card" in pm:
            payment_breakdown["Card"] += net_val
        elif "wallet" in pm:
            payment_breakdown["Wallet"] += net_val
        else:
            payment_breakdown["UPI"] += net_val

    # Category + service popularity breakdown (excludes membership lines & tips, scales by net paid/subtotal ratio)
    service_revenue = 0.0
    product_revenue = 0.0
    service_stats: Dict[str, Dict[str, Any]] = {}
    staff_rev_map: Dict[str, float] = {}
    staff_cnt_map: Dict[str, int] = {}
    staff_tip_map: Dict[str, float] = {}

    for inv in settled_invoices:
        try:
            itms = json.loads(inv.items_json) if inv.items_json else []
        except Exception:
            itms = []

        gt_val = float(inv.grand_total or 0.0)
        tip_val = max(0.0, float(inv.tip_amount or 0.0))
        ref_val = max(0.0, float(inv.refund_amount or 0.0))
        net_ex_tip = max(0.0, gt_val - tip_val - ref_val)
        sub_val = float(inv.subtotal or 0.0)
        net_scale = (net_ex_tip / sub_val) if sub_val > 0 else 1.0

        if not itms:
            service_revenue += net_ex_tip
            skey = inv.staff_id or (inv.staff_name or "").strip().lower()
            if skey:
                staff_rev_map[skey] = staff_rev_map.get(skey, 0.0) + net_ex_tip
                staff_cnt_map[skey] = staff_cnt_map.get(skey, 0) + 1
                staff_tip_map[skey] = staff_tip_map.get(skey, 0.0) + tip_val
            continue

        inv_skeys: List[str] = []
        for itm in itms:
            if not isinstance(itm, dict):
                continue
            price = float(itm.get("price") or 0.0)
            qty = max(1, int(itm.get("quantity") or 1))
            line_rev = price * qty * net_scale
            sname = str(itm.get("name") or "Salon Service").strip()
            line_type = str(itm.get("type") or "service").strip().lower()
            if line_type == "membership":
                continue
            is_service = line_type != "product"

            if not is_service:
                product_revenue += line_rev
            else:
                service_revenue += line_rev
                entry = service_stats.get(sname) or {"name": sname, "bookings": 0, "revenue": 0.0}
                entry["bookings"] += qty
                entry["revenue"] = round(entry["revenue"] + line_rev, 2)
                service_stats[sname] = entry

            raw_staff_list = itm.get("staffList")
            if isinstance(raw_staff_list, list) and len(raw_staff_list) > 0:
                valid_entries = [e for e in raw_staff_list if isinstance(e, dict)]
                share_rev = line_rev / max(1, len(valid_entries))
                share_cnt = qty if len(valid_entries) == 1 else 0
                for idx_e, st_entry in enumerate(valid_entries):
                    eid = str(st_entry.get("staffId") or "").strip()
                    ename = str(st_entry.get("staffName") or "").strip().lower()
                    ekey = eid or ename
                    if ekey:
                        staff_rev_map[ekey] = staff_rev_map.get(ekey, 0.0) + share_rev
                        if is_service and (share_cnt > 0 or idx_e == 0):
                            staff_cnt_map[ekey] = staff_cnt_map.get(ekey, 0) + (share_cnt if share_cnt > 0 else qty)
                        inv_skeys.append(ekey)
                continue

            skey_id = str(itm.get("staffId") or "").strip()
            skey_name = str(itm.get("staffName") or "").strip().lower()
            skey = skey_id or skey_name or str(inv.staff_id or "").strip() or str(inv.staff_name or "").strip().lower()
            if skey:
                staff_rev_map[skey] = staff_rev_map.get(skey, 0.0) + line_rev
                if is_service:
                    staff_cnt_map[skey] = staff_cnt_map.get(skey, 0) + qty
                inv_skeys.append(skey)

        if tip_val > 0 and inv_skeys:
            uniq_skeys = list(dict.fromkeys(inv_skeys))
            tip_share = tip_val / len(uniq_skeys)
            for tkey in uniq_skeys:
                staff_tip_map[tkey] = staff_tip_map.get(tkey, 0.0) + tip_share

    sorted_services = sorted(service_stats.values(), key=lambda x: x["revenue"], reverse=True)

    # Staff performance & commissions
    staff_perf = []
    for st in staff_members:
        st_name_key = (st.name or "").strip().lower()
        st_rev = round(
            staff_rev_map.get(st.id, 0.0)
            + (staff_rev_map.get(st_name_key, 0.0) if st_name_key else 0.0),
            2,
        )
        st_cnt = staff_cnt_map.get(st.id, 0) + (
            staff_cnt_map.get(st_name_key, 0) if st_name_key else 0
        )
        st_tips = round(
            staff_tip_map.get(st.id, 0.0)
            + (staff_tip_map.get(st_name_key, 0.0) if st_name_key else 0.0),
            2,
        )
        sal_type = (getattr(st, "salary_type", None) or "commission_only").strip().lower()
        comm_rate = 0.0 if sal_type == "fixed_salary" else (float(st.commission_rate) if st.commission_rate is not None else 15.0)
        comm_amount = round((st_rev * comm_rate) / 100.0, 2)
        staff_perf.append({
            "staffId": st.id,
            "staffName": st.name,
            "role": st.role,
            "servicesCount": st_cnt,
            "revenue": st_rev,
            "tipsEarned": st_tips,
            "commissionRate": comm_rate,
            "commissionEarned": comm_amount,
        })
    staff_perf.sort(key=lambda x: x["revenue"], reverse=True)

    # Real repeat customer rate & feedback averages
    repeat_customers = sum(1 for c in customers if int(c.total_visits or c.visits_count or 0) > 1)
    repeat_pct = round((repeat_customers / len(customers)) * 100) if customers else 0
    avg_rating = round(sum(float(f.rating or 5) for f in feedbacks) / len(feedbacks), 2) if feedbacks else 0.0

    # Expenses & Net Profitability
    total_expenses = sum(float(e.amount or 0.0) for e in expenses)
    net_profit = round(net_revenue - total_expenses, 2)
    avg_ticket = round(gross_revenue / max(1, len(paid_invoices)), 2)

    # Real Growth % (current window vs prior equal-length window)
    all_paid = [i for i in all_invoices if (i.status or "").lower() == "paid"]
    prev_revenue = 0.0
    if cutoff:
        window_delta = (now - cutoff) if range_key != "today" else timedelta(days=1)
        prev_start = cutoff - window_delta
        for inv in all_paid:
            dt = parse_iso_dt(inv.paid_at or inv.created_at)
            if dt and prev_start <= dt < cutoff:
                prev_revenue += float(inv.grand_total or 0.0)
    if prev_revenue > 0:
        growth_pct = round(((gross_revenue - prev_revenue) / prev_revenue) * 100.0, 1)
    elif gross_revenue > 0:
        growth_pct = 100.0
    else:
        growth_pct = 0.0

    # Real Revenue Trend Series for Charts
    revenue_trend = []
    if range_key == "today":
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        buckets = [0.0] * 6  # 4-hour buckets: 0-4, 4-8, 8-12, 12-16, 16-20, 20-24
        labels = ["00:00", "04:00", "08:00", "12:00", "16:00", "20:00"]
        for inv in paid_invoices:
            dt = parse_iso_dt(inv.paid_at or inv.created_at)
            if dt and dt >= day_start:
                idx = min(5, max(0, dt.hour // 4))
                buckets[idx] += float(inv.grand_total or 0.0)
        revenue_trend = [{"label": labels[i], "amount": round(buckets[i], 2)} for i in range(6)]
    else:
        days_count = 7 if range_key == "week" else 14
        step_days = 1 if range_key == "week" else 2
        today_date = now.replace(hour=0, minute=0, second=0, microsecond=0)
        start_date_win = today_date - timedelta(days=days_count * step_days - step_days)
        for idx in range(days_count):
            b_start = start_date_win + timedelta(days=idx * step_days)
            b_end = b_start + timedelta(days=step_days)
            amt = 0.0
            for inv in paid_invoices:
                dt = parse_iso_dt(inv.paid_at or inv.created_at)
                if dt and b_start <= dt < b_end:
                    amt += float(inv.grand_total or 0.0)
            revenue_trend.append({"label": b_start.strftime("%d %b"), "amount": round(amt, 2)})

    return {
        "range": range_key,
        "metrics": {
            "grossRevenue": round(gross_revenue, 2),
            "subtotal": round(subtotal_revenue, 2),
            "totalDiscounts": round(total_discounts, 2),
            "taxTotal": round(total_tax, 2),
            "cgst": round(cgst_total, 2),
            "sgst": round(sgst_total, 2),
            "refundsCount": len(refunded_invoices),
            "refundsTotal": round(refunds_total, 2),
            "pendingTotal": round(pending_total, 2),
            "pendingCount": len(pending_invoices),
            "netRevenue": round(net_revenue, 2),
            "totalExpenses": round(total_expenses, 2),
            "netProfit": net_profit,
            "invoicesCount": len(paid_invoices),
            "appointmentsCount": len(appts_in_range),
            "averageTicketSize": avg_ticket,
            "repeatClientPercentage": repeat_pct,
            "growthPercentage": growth_pct,
        },
        "revenueTrend": revenue_trend,
        "paymentBreakdown": payment_breakdown,
        "categoryBreakdown": {
            "serviceRevenue": round(service_revenue, 2),
            "productRevenue": round(product_revenue, 2),
        },
        "serviceBreakdown": {
            "topServices": sorted_services[:5],
            "slowServices": list(reversed(sorted_services[-5:])) if len(sorted_services) > 3 else [],
        },
        "feedbackSummary": {
            "count": len(feedbacks),
            "averageRating": avg_rating,
        },
        "staffPerformance": staff_perf,
        "recentExpenses": [e.to_dict() for e in expenses[:10]],
    }


# ============================================================================
# Cash Register & Shift Reconciliation (Front Desk & Manager)
# ============================================================================
def _recalculate_shift_totals(db: Session, shift: CashRegisterShiftModel) -> None:
    """
    Reconciles a shift's net sales totals strictly from invoices settled during
    the shift's open window (paid_at >= shift.opened_at), subtracting actual
    per-tender refund allocations from RefundModel, scoped to salon & branch.
    """
    inv_q = db.query(InvoiceModel).filter(
        InvoiceModel.salon_id == shift.salon_id,
        InvoiceModel.status.in_(["paid", "partially_refunded"]),
    )
    if shift.opened_at is not None:
        inv_q = inv_q.filter(InvoiceModel.paid_at.isnot(None), InvoiceModel.paid_at >= shift.opened_at)
    if shift.branch_id:
        inv_q = inv_q.filter(InvoiceModel.branch_id == shift.branch_id)

    invoices_in_shift = inv_q.all()
    inv_ids = [inv.id for inv in invoices_in_shift]
    refunded_by_inv: Dict[str, Dict[str, Decimal]] = {}
    if inv_ids:
        for ref in db.query(RefundModel).filter(
            RefundModel.salon_id == shift.salon_id,
            RefundModel.invoice_id.in_(inv_ids),
        ).all():
            bucket = refunded_by_inv.setdefault(
                ref.invoice_id,
                {"cash": Decimal("0.00"), "upi": Decimal("0.00"), "razorpay": Decimal("0.00"), "card": Decimal("0.00"), "wallet": Decimal("0.00")},
            )
            try:
                tb = json.loads(ref.tender_breakdown_json or "{}")
                for t_k in bucket:
                    bucket[t_k] += quantize_money(to_decimal(tb.get(t_k), "0.00"))
            except Exception:
                pass

    cash_dec = Decimal("0.00")
    upi_dec = Decimal("0.00")
    card_dec = Decimal("0.00")
    total_dec = Decimal("0.00")

    for inv in invoices_in_shift:
        orig_t = _get_invoice_tender_breakdown(inv)
        ref_t = refunded_by_inv.get(inv.id)
        if ref_t:
            net_c = max(Decimal("0.00"), quantize_money(orig_t["cash"] - ref_t["cash"]))
            net_u = max(Decimal("0.00"), quantize_money(orig_t["upi"] - ref_t["upi"]))
            net_rzp = max(Decimal("0.00"), quantize_money(orig_t["razorpay"] - ref_t["razorpay"]))
            net_card = max(Decimal("0.00"), quantize_money(orig_t["card"] - ref_t["card"]))
            net_w = max(Decimal("0.00"), quantize_money(orig_t["wallet"] - ref_t["wallet"]))
        else:
            # Fallback if refund_amount was set without tender_breakdown_json
            gt_dec = quantize_money(to_decimal(inv.grand_total, "0.00"))
            ref_dec = quantize_money(to_decimal(inv.refund_amount, "0.00"))
            ratio = (max(Decimal("0.00"), gt_dec - ref_dec) / gt_dec) if gt_dec > Decimal("0.00") else Decimal("0.00")
            net_c = quantize_money(orig_t["cash"] * ratio)
            net_u = quantize_money(orig_t["upi"] * ratio)
            net_rzp = quantize_money(orig_t["razorpay"] * ratio)
            net_card = quantize_money(orig_t["card"] * ratio)
            net_w = quantize_money(orig_t["wallet"] * ratio)

        cash_dec += net_c
        upi_dec += (net_u + net_rzp)
        card_dec += net_card
        total_dec += (net_c + net_u + net_rzp + net_card + net_w)

    opening_dec = quantize_money(to_decimal(shift.opening_float, "0.00"))
    shift.cash_sales = float(quantize_money(cash_dec))
    shift.upi_sales = float(quantize_money(upi_dec))
    shift.card_sales = float(quantize_money(card_dec))
    shift.total_sales = float(quantize_money(total_dec))
    shift.expected_cash = float(quantize_money(opening_dec + cash_dec))


@router.get("/register/current", tags=["Register"])
def get_current_register_shift(
    branch_id: Optional[str] = Query(None),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """Returns the current open cash register shift and real-time sales balances."""
    user, salon = context
    if is_staff_user(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cash register drawer controls are restricted to Receptionist and Manager accounts.",
        )
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    shift_q = db.query(CashRegisterShiftModel).filter(
        CashRegisterShiftModel.salon_id == salon.id,
        CashRegisterShiftModel.status == "open"
    )
    if effective_branch_id:
        shift_q = shift_q.filter(CashRegisterShiftModel.branch_id == effective_branch_id)
    shift = shift_q.order_by(CashRegisterShiftModel.opened_at.desc()).first()

    if not shift:
        return {
            "hasOpenShift": False,
            "defaultOpeningFloat": 2000.0,
            "message": "No register shift currently open. Open a new register shift to track cash variance."
        }

    _recalculate_shift_totals(db, shift)
    db.commit()

    return {"hasOpenShift": True, "shift": shift.to_dict()}


@router.post("/register/open", tags=["Register"])
def open_register_shift(
    payload: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """Opens a new register shift with the starting cash float."""
    user, salon = context
    if is_staff_user(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cash register drawer controls are restricted to Receptionist and Manager accounts.",
        )
    effective_branch_id = resolve_authorized_branch_id(
        user, salon.id, payload.get("branchId") or payload.get("branch_id"), db
    )
    existing_q = db.query(CashRegisterShiftModel).filter(
        CashRegisterShiftModel.salon_id == salon.id,
        CashRegisterShiftModel.status == "open"
    )
    if effective_branch_id:
        existing_q = existing_q.filter(CashRegisterShiftModel.branch_id == effective_branch_id)
    existing = existing_q.first()
    if existing:
        return {"success": True, "message": "Register shift already open", "shift": existing.to_dict()}

    opening_float = float(payload.get("openingFloat") or 2000.0)
    shift = CashRegisterShiftModel(
        salon_id=salon.id,
        branch_id=effective_branch_id,
        opened_by_user_id=user.id,
        opened_by_name=user.name,
        opening_float=opening_float,
        expected_cash=opening_float,
        status="open",
        notes=payload.get("notes", "Shift opened at Front Desk")
    )
    db.add(shift)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        race_existing = existing_q.first()
        if race_existing:
            return {"success": True, "message": "Register shift already open", "shift": race_existing.to_dict()}
        raise
    db.refresh(shift)
    return {"success": True, "message": "Register shift opened successfully", "shift": shift.to_dict()}


@router.post("/register/close", tags=["Register"])
def close_register_shift(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """Performs day-end cash register closing, calculates cash variance, and atomically locks shift."""
    user, salon = context
    if is_staff_user(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cash register drawer controls are restricted to Receptionist and Manager accounts.",
        )
    effective_branch_id = resolve_authorized_branch_id(
        user, salon.id, payload.get("branchId") or payload.get("branch_id"), db
    )
    shift_q = apply_for_update(
        db.query(CashRegisterShiftModel).filter(
            CashRegisterShiftModel.salon_id == salon.id,
            CashRegisterShiftModel.status == "open"
        ),
        db,
    )
    if effective_branch_id:
        shift_q = shift_q.filter(CashRegisterShiftModel.branch_id == effective_branch_id)
    shift = shift_q.first()
    if not shift:
        raise HTTPException(status_code=400, detail="No open register shift found to close")

    _recalculate_shift_totals(db, shift)

    counted_dec = quantize_money(to_decimal(payload.get("countedCash"), "0.00"))
    if counted_dec < Decimal("0.00"):
        raise HTTPException(status_code=400, detail="Counted cash cannot be negative.")
    expected_dec = quantize_money(to_decimal(shift.expected_cash, "0.00"))
    variance = float(quantize_money(counted_dec - expected_dec))
    counted_cash = float(counted_dec)
    closed_at_ts = datetime.utcnow()
    notes_val = payload.get("notes") or f"Closed with variance of ₹{variance:,.2f}"

    updated_rows = db.query(CashRegisterShiftModel).filter(
        CashRegisterShiftModel.id == shift.id,
        CashRegisterShiftModel.salon_id == salon.id,
        CashRegisterShiftModel.status == "open",
    ).update(
        {
            CashRegisterShiftModel.closed_by_user_id: user.id,
            CashRegisterShiftModel.closed_by_name: user.name,
            CashRegisterShiftModel.cash_sales: shift.cash_sales,
            CashRegisterShiftModel.upi_sales: shift.upi_sales,
            CashRegisterShiftModel.card_sales: shift.card_sales,
            CashRegisterShiftModel.total_sales: shift.total_sales,
            CashRegisterShiftModel.expected_cash: shift.expected_cash,
            CashRegisterShiftModel.counted_cash: counted_cash,
            CashRegisterShiftModel.cash_variance: variance,
            CashRegisterShiftModel.status: "closed",
            CashRegisterShiftModel.closed_at: closed_at_ts,
            CashRegisterShiftModel.notes: notes_val,
        },
        synchronize_session=False,
    )
    if updated_rows == 0:
        raise HTTPException(status_code=400, detail="Shift has already been closed.")

    db.commit()
    db.refresh(shift)
    return {
        "success": True,
        "message": f"Register shift closed. Cash variance: ₹{variance:,.2f}",
        "shift": shift.to_dict()
    }


# ============================================================================
# Salon Floor Expenses
# ============================================================================
@router.get("/expenses", tags=["Expenses"])
def get_expenses(
    branch_id: Optional[str] = Query(None),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """Lists salon expenses ordered by date (Manager only)."""
    user, salon = context
    effective_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    query = db.query(ExpenseModel).filter(ExpenseModel.salon_id == salon.id)
    if effective_branch_id:
        query = query.filter(ExpenseModel.branch_id == effective_branch_id)
    expenses = query.order_by(ExpenseModel.id.desc()).all()
    return [e.to_dict() for e in expenses]


@router.post("/expenses", tags=["Expenses"])
def create_expense(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """Records a salon floor operational expense."""
    user, salon = context
    effective_branch_id = resolve_write_branch_id(
        user, salon.id, data.get("branchId") or data.get("branch_id"), db, fallback=""
    ) or ""
    title = str(data.get("title", "")).strip()
    amount = float(data.get("amount") or 0.0)
    if not title or amount <= 0:
        raise HTTPException(status_code=400, detail="Expense title and valid positive amount are required")

    expense = ExpenseModel(
        salon_id=salon.id,
        branch_id=effective_branch_id,
        title=title,
        category=data.get("category", "Supplies"),
        amount=amount,
        payment_method=data.get("paymentMethod", "Cash"),
        date=data.get("date") or datetime.utcnow().strftime("%Y-%m-%d"),
        recorded_by_name=user.name,
        notes=data.get("notes", "")
    )
    db.add(expense)
    db.commit()
    db.refresh(expense)
    return expense.to_dict()


@router.delete("/expenses/{expense_id}", tags=["Expenses"])
def delete_expense(
    expense_id: str,
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """Deletes an expense record (Manager only)."""
    user, salon = context
    exp = db.query(ExpenseModel).filter(
        ExpenseModel.id == expense_id,
        ExpenseModel.salon_id == salon.id
    ).first()
    if not exp:
        raise HTTPException(status_code=404, detail="Expense not found")
    assert_record_branch_access(user, salon.id, exp.branch_id, db)
    db.delete(exp)
    db.commit()
    return {"success": True, "id": expense_id}


# ============================================================================
# Inventory Audit Ledger (Manager Only)
# ============================================================================
@router.get("/inventory/ledger", tags=["Inventory"])
def get_inventory_ledger(
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """Returns the immutable stock ledger audit history."""
    _, salon = context
    entries = (
        db.query(InventoryLedgerModel)
        .filter(InventoryLedgerModel.salon_id == salon.id)
        .order_by(InventoryLedgerModel.created_at.desc())
        .limit(100)
        .all()
    )
    return [e.to_dict() for e in entries]


# ============================================================================
# Razorpay Payment Endpoints
# ============================================================================
@router.post("/payments/create-order", tags=["Payments"])
def create_razorpay_order(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    """Creates a Razorpay checkout order for salon POS or online booking (server-authoritative amount)."""
    user, salon = context
    eff_b = resolve_write_branch_id(user, salon.id, data.get("branchId") or data.get("branch_id"), db, fallback="")
    bill_staff = assert_billing_mode_allows_caller(user, salon, eff_b, db)
    notes = dict(data.get("notes") or {})
    invoice_id = str(data.get("invoice_id") or notes.get("invoice_id") or "").strip()
    if invoice_id:
        inv = db.query(InvoiceModel).filter(
            InvoiceModel.id == invoice_id,
            InvoiceModel.salon_id == salon.id,
        ).first()
        if not inv:
            raise HTTPException(status_code=404, detail="Invoice not found")
        assert_record_branch_access(user, salon.id, inv.branch_id, db)
        if bill_staff and not _is_invoice_owned_by_staff(inv, bill_staff, user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access restricted: you can only create orders for your own bills.",
            )
        if inv.status != "pending":
            raise HTTPException(status_code=400, detail="Order can only be created for a pending invoice.")
        amount = float(quantize_money(to_decimal(inv.grand_total, "0.00")))
        notes["invoice_id"] = inv.id
    else:
        amount = float(quantize_money(to_decimal(data.get("amount"), "0.00")))
        if amount <= 0:
            raise HTTPException(status_code=400, detail="Order amount must be greater than zero.")
    receipt = str(data.get("receipt") or f"rcpt_{uuid.uuid4().hex[:8]}")
    notes["salon_id"] = salon.id
    return razorpay_service.create_order(amount=amount, receipt=receipt, notes=notes)


@router.post("/payments/create-payment-link", tags=["Payments"])
def create_razorpay_payment_link(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    """Creates a Razorpay payment link sent to client phone/WhatsApp."""
    user, salon = context
    eff_b = resolve_user_branch_id(user, salon.id, db)
    assert_billing_mode_allows_caller(user, salon, eff_b, db)
    amount = float(data.get("amount", 0))
    customer_name = str(data.get("customerName", "Valued Client"))
    customer_phone = str(data.get("customerPhone", ""))
    customer_email = data.get("customerEmail")
    description = str(data.get("description", "Salon Service Invoice"))
    receipt = str(data.get("receipt", f"inv_{uuid.uuid4().hex[:8]}"))

    return razorpay_service.create_payment_link(
        amount=amount,
        customer_name=customer_name,
        customer_phone=customer_phone,
        customer_email=customer_email,
        description=description,
        receipt=receipt
    )


@router.post("/payments/verify", tags=["Payments"])
def verify_razorpay_payment(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """
    Verifies Razorpay HMAC signature AND authoritative gateway payment/order details
    (order_id match, captured status, INR currency, exact invoice amount, salon & invoice
    ownership) before atomically settling a pending invoice.
    """
    user, salon = context
    order_id = str(data.get("razorpay_order_id") or "").strip()
    payment_id = str(data.get("razorpay_payment_id") or "").strip()
    signature = str(data.get("razorpay_signature") or "").strip()
    invoice_id = str(data.get("invoice_id") or "").strip()

    if not order_id or not payment_id or not signature:
        raise HTTPException(status_code=400, detail="Missing Razorpay verification parameters.")

    is_valid = razorpay_service.verify_payment_signature(order_id, payment_id, signature)
    if not is_valid:
        raise HTTPException(status_code=400, detail="Invalid Razorpay payment signature")

    if not invoice_id:
        raise HTTPException(status_code=400, detail="invoice_id is required for payment verification.")

    inv = apply_for_update(
        db.query(InvoiceModel).filter(
            InvoiceModel.id == invoice_id,
            InvoiceModel.salon_id == salon.id
        ),
        db,
    ).first()
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")
    assert_record_branch_access(user, salon.id, inv.branch_id, db)
    ver_staff = assert_billing_mode_allows_caller(user, salon, inv.branch_id, db)
    if ver_staff and not _is_invoice_owned_by_staff(inv, ver_staff, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: you can only verify payments for your own bills.",
        )

    if inv.status != "pending":
        raise HTTPException(status_code=400, detail=f"Invoice is already '{inv.status}' and cannot be verified again.")

    existing_pay = db.query(PaymentModel).filter(
        PaymentModel.salon_id == salon.id,
        PaymentModel.provider_ref_id == payment_id,
    ).first()
    if existing_pay:
        raise HTTPException(status_code=409, detail="Duplicate Razorpay payment reference.")

    gw_data = razorpay_service.fetch_payment_and_order(order_id, payment_id)
    if not gw_data:
        raise HTTPException(status_code=400, detail="Unable to verify payment status with Razorpay gateway.")

    gw_payment = gw_data.get("payment") or {}
    gw_order = gw_data.get("order") or {}

    if str(gw_payment.get("order_id") or "") != order_id:
        raise HTTPException(status_code=400, detail="Payment does not belong to the specified Razorpay order.")
    if str(gw_payment.get("status") or "").lower() != "captured":
        raise HTTPException(status_code=400, detail="Razorpay payment is not captured.")
    if str(gw_payment.get("currency") or "").upper() != "INR":
        raise HTTPException(status_code=400, detail="Invalid payment currency; expected INR.")

    expected_paise = int((quantize_money(to_decimal(inv.grand_total, "0.00")) * Decimal("100")))
    if int(gw_payment.get("amount") or 0) != expected_paise:
        raise HTTPException(status_code=400, detail="Razorpay payment amount does not match invoice grand total.")

    gw_notes = gw_order.get("notes") or gw_payment.get("notes") or {}
    if str(gw_notes.get("salon_id") or "") != salon.id:
        raise HTTPException(status_code=403, detail="Razorpay order does not belong to this salon.")
    if str(gw_notes.get("invoice_id") or "") != inv.id:
        raise HTTPException(status_code=400, detail="Razorpay order does not belong to this invoice.")

    paid_ts = datetime.utcnow()
    updated = db.query(InvoiceModel).filter(
        InvoiceModel.id == inv.id,
        InvoiceModel.salon_id == salon.id,
        InvoiceModel.status == "pending",
    ).update(
        {
            InvoiceModel.status: "paid",
            InvoiceModel.payment_method: "Razorpay / UPI",
            InvoiceModel.payment_reference: payment_id,
            InvoiceModel.amount_received: inv.grand_total,
            InvoiceModel.paid_at: paid_ts,
            InvoiceModel.verified_by_user_id: user.id if user else None,
            InvoiceModel.verified_by_name: f"Razorpay HMAC ({user.name})" if user else "Razorpay HMAC",
        },
        synchronize_session=False,
    )
    if not updated:
        raise HTTPException(status_code=409, detail="Invoice has already been settled.")

    payment_rec = PaymentModel(
        id=f"pay_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        invoice_id=inv.id,
        amount=inv.grand_total,
        currency="INR",
        method="RAZORPAY",
        status="completed",
        provider_ref_id=payment_id,
        verification_method="razorpay_hmac_signature",
        verified_by_user_id=user.id if user else None,
        verified_by_name=user.name if user else "Razorpay HMAC",
        amount_received=inv.grand_total,
        change_given=0.0,
        created_at=paid_ts,
        confirmed_at=paid_ts,
    )
    db.add(payment_rec)
    inv.status = "paid"
    inv.payment_method = "Razorpay / UPI"
    inv.payment_reference = payment_id
    inv.amount_received = inv.grand_total
    inv.paid_at = paid_ts
    _settle_pending_invoice_side_effects(db, salon.id, inv, user, "RAZORPAY")
    db.commit()
    db.refresh(inv)
    db.refresh(payment_rec)

    return {"success": True, "payment_id": payment_id, "status": "verified", "invoice": inv.to_dict(), "payment": payment_rec.to_dict()}


@router.post("/payments/create-auto-verify-qr", tags=["Payments"])
def create_auto_verify_upi_qr(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
):
    """Creates a single-use gateway UPI QR (when Razorpay keys exist) for webhook-free status polling."""
    _, salon = context
    amount = float(data.get("amount") or 0)
    invoice_number = str(data.get("invoiceNumber") or f"INV-{uuid.uuid4().hex[:6].upper()}")
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be greater than zero.")
    return razorpay_service.create_upi_qr_code(
        amount=amount,
        invoice_number=invoice_number,
        salon_id=salon.id,
        salon_name=salon.name,
    )


@router.get("/payments/poll-status/{reference_id}", tags=["Payments"])
def poll_payment_status_without_webhook(
    reference_id: str,
    invoice_id: Optional[str] = None,
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    """
    Polls Razorpay directly for Order / UPI QR / Payment Link completion (zero webhooks required).
    If `invoice_id` is passed and gateway confirms paid, settles the invoice idempotently.
    """
    user, salon = context
    inv = None
    if invoice_id:
        inv = apply_for_update(
            db.query(InvoiceModel).filter(
                InvoiceModel.id == invoice_id,
                InvoiceModel.salon_id == salon.id
            ),
            db,
        ).first()
        if not inv:
            raise HTTPException(status_code=404, detail="Invoice not found")
        assert_record_branch_access(user, salon.id, inv.branch_id, db)

    poll_res = razorpay_service.poll_payment_status(reference_id)

    if poll_res.get("paid") and inv and inv.status == "pending":
        gw_notes = poll_res.get("notes") or {}
        if str(gw_notes.get("salon_id") or "") != salon.id:
            raise HTTPException(status_code=403, detail="Razorpay payment reference does not belong to this salon.")
        note_inv_num = str(gw_notes.get("invoice_number") or "")
        note_inv_id = str(gw_notes.get("invoice_id") or "")
        if not note_inv_num and not note_inv_id:
            raise HTTPException(status_code=400, detail="Razorpay reference is missing invoice metadata.")
        if note_inv_id and note_inv_id != inv.id:
            raise HTTPException(status_code=400, detail="Razorpay reference does not belong to this invoice.")
        if note_inv_num and note_inv_num != (inv.invoice_number or ""):
            raise HTTPException(status_code=400, detail="Razorpay reference invoice number mismatch.")
        expected_paise = int((quantize_money(to_decimal(inv.grand_total, "0.00")) * Decimal("100")))
        if poll_res.get("amount_paise") is not None and int(poll_res.get("amount_paise") or 0) != expected_paise:
            raise HTTPException(status_code=400, detail="Razorpay payment amount does not match invoice grand total.")

        ref_token = str(poll_res.get("utr") or poll_res.get("payment_id") or reference_id).strip()
        existing_pay = db.query(PaymentModel).filter(
            PaymentModel.salon_id == salon.id,
            PaymentModel.provider_ref_id == ref_token,
        ).first()
        if existing_pay:
            raise HTTPException(status_code=409, detail="Duplicate payment reference already applied.")

        paid_ts = datetime.utcnow()
        updated_rows = db.query(InvoiceModel).filter(
            InvoiceModel.id == inv.id,
            InvoiceModel.salon_id == salon.id,
            InvoiceModel.status == "pending",
        ).update(
            {
                InvoiceModel.status: "paid",
                InvoiceModel.payment_method: "UPI / Gateway Verified",
                InvoiceModel.payment_reference: ref_token,
                InvoiceModel.amount_received: inv.grand_total,
                InvoiceModel.paid_at: paid_ts,
                InvoiceModel.verified_by_user_id: user.id,
                InvoiceModel.verified_by_name: f"Gateway Poll ({user.name})",
            },
            synchronize_session=False,
        )
        if updated_rows > 0:
            db.refresh(inv)
            db.add(PaymentModel(
                id=f"pay_{uuid.uuid4().hex[:12]}",
                salon_id=salon.id,
                invoice_id=inv.id,
                amount=inv.grand_total,
                currency="INR",
                method="RAZORPAY",
                status="completed",
                provider_ref_id=ref_token,
                verification_method="razorpay_gateway_poll",
                verified_by_user_id=user.id,
                verified_by_name=user.name,
                amount_received=inv.grand_total,
                change_given=0.0,
                created_at=paid_ts,
                confirmed_at=paid_ts,
            ))
            _settle_pending_invoice_side_effects(db, salon.id, inv, user, "RAZORPAY")
            db.commit()

    return poll_res


@router.post("/payments/webhook", tags=["Payments"])
async def razorpay_webhook(request: Request, db: Session = Depends(get_db)):
    """Handles incoming Razorpay Webhook events (Platform SaaS subscriptions and renewals)."""
    body_bytes = await request.body()
    signature = request.headers.get("X-Razorpay-Signature", "")

    if not razorpay_service.verify_webhook_signature(body_bytes, signature):
        raise HTTPException(status_code=400, detail="Invalid Razorpay webhook signature")

    try:
        event_data = json.loads(body_bytes.decode("utf-8"))
        event_type = event_data.get("event")

        if event_type in ("payment.captured", "order.paid", "subscription.charged"):
            payment_entity = event_data.get("payload", {}).get("payment", {}).get("entity", {}) or \
                             event_data.get("payload", {}).get("order", {}).get("entity", {})
            notes = payment_entity.get("notes", {})

            # 1. Ruvexi Platform SaaS Subscription Auto-Activation
            if notes.get("type") == "Ruvexi_platform_subscription":
                salon_id = notes.get("salon_id")
                plan = normalize_plan_id(notes.get("plan") or "growth")
                if salon_id:
                    target_salon = db.query(SalonModel).filter(SalonModel.id == salon_id).first()
                    if target_salon:
                        target_salon.subscription_status = "active"
                        target_salon.subscription_plan = plan
                        target_salon.trial_ends_at = None
                        db.commit()

            # 2. Invoice reconciliation with idempotency, salon, currency & amount checks
            invoice_id = notes.get("invoice_id") or notes.get("receipt")
            if invoice_id and not str(invoice_id).startswith("sub_"):
                inv = apply_for_update(
                    db.query(InvoiceModel).filter(InvoiceModel.id == invoice_id),
                    db,
                ).first()
                if inv and str(notes.get("salon_id") or inv.salon_id) == inv.salon_id:
                    gw_pay_id = str(payment_entity.get("id") or "").strip()
                    gw_currency = str(payment_entity.get("currency") or "INR").upper()
                    gw_amount = payment_entity.get("amount")
                    expected_paise = int(quantize_money(to_decimal(inv.grand_total, "0.00")) * Decimal("100"))
                    already_paid = inv.status != "pending" or (
                        gw_pay_id and db.query(PaymentModel).filter(
                            PaymentModel.salon_id == inv.salon_id,
                            PaymentModel.provider_ref_id == gw_pay_id,
                        ).first() is not None
                    )
                    if (
                        not already_paid
                        and gw_currency == "INR"
                        and (gw_amount is None or int(gw_amount) == expected_paise)
                    ):
                        paid_ts = datetime.utcnow()
                        updated = db.query(InvoiceModel).filter(
                            InvoiceModel.id == inv.id,
                            InvoiceModel.salon_id == inv.salon_id,
                            InvoiceModel.status == "pending",
                        ).update(
                            {
                                InvoiceModel.status: "paid",
                                InvoiceModel.payment_method: "Razorpay Auto-Captured",
                                InvoiceModel.payment_reference: gw_pay_id or inv.payment_reference,
                                InvoiceModel.amount_received: inv.grand_total,
                                InvoiceModel.paid_at: paid_ts,
                                InvoiceModel.verified_by_name: "Razorpay Webhook",
                            },
                            synchronize_session=False,
                        )
                        if updated:
                            db.refresh(inv)
                            db.add(PaymentModel(
                                id=f"pay_{uuid.uuid4().hex[:12]}",
                                salon_id=inv.salon_id,
                                invoice_id=inv.id,
                                amount=inv.grand_total,
                                currency="INR",
                                method="RAZORPAY",
                                status="completed",
                                provider_ref_id=gw_pay_id or f"RZP-WH-{uuid.uuid4().hex[:8]}",
                                verification_method="razorpay_webhook",
                                verified_by_name="Razorpay Webhook",
                                amount_received=inv.grand_total,
                                change_given=0.0,
                                created_at=paid_ts,
                                confirmed_at=paid_ts,
                            ))
                            _settle_pending_invoice_side_effects(db, inv.salon_id, inv, None, "RAZORPAY")
                            db.commit()

        return {"status": "ok", "event": event_type}
    except Exception as e:
        return {"status": "error", "message": str(e)}


# ============================================================================
# Meta WhatsApp Cloud API Endpoints
# ============================================================================

@router.get("/whatsapp/status", tags=["WhatsApp"])
async def get_whatsapp_status(
    request: Request,
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """
    Returns the salon's current WhatsApp Business Platform connection status.
    Strictly restricted to Salon Managers. Never returns raw access tokens.
    """
    _, salon = context

    templates = []
    decrypted_token = decrypt_secret(salon.whatsapp_access_token) if salon.whatsapp_access_token else ""
    if salon.whatsapp_status == "connected" and decrypted_token:
        try:
            templates = await whatsapp_service.fetch_templates(salon.whatsapp_waba_id, decrypted_token)
        except Exception:
            templates = []

    approved_count = sum(1 for t in templates if t.get("status") == "APPROVED")
    if salon.whatsapp_status != "connected":
        computed_tpl_status = "unverified"
    elif templates:
        if any(t.get("status") == "SANDBOX_PREVIEW" for t in templates):
            computed_tpl_status = f"Sandbox ({len(templates)} Preview)"
        else:
            computed_tpl_status = f"{approved_count} Approved / {len(templates)} Total"
    else:
        computed_tpl_status = salon.whatsapp_templates_status or "No Templates Found (Add in Meta)"

    salon_dict = salon.to_dict()
    wa_info = salon_dict.get("whatsapp", {})

    base_url = str(request.base_url).rstrip("/")
    webhook_url = f"{base_url}/api/v1/whatsapp/webhook"
    verify_token = os.getenv("WHATSAPP_WEBHOOK_VERIFY_TOKEN", "")

    return {
        "status": salon.whatsapp_status or "not_connected",
        "isConnected": bool(salon.whatsapp_phone_number_id and decrypted_token and salon.whatsapp_status == "connected"),
        "displayNumber": salon.whatsapp_display_number or salon.phone,
        "verifiedName": salon.whatsapp_verified_name or salon.name,
        "phoneNumberId": salon.whatsapp_phone_number_id,
        "wabaId": salon.whatsapp_waba_id,
        "maskedToken": wa_info.get("maskedToken"),
        "qualityRating": salon.whatsapp_quality_rating or "GREEN",
        "webhookVerified": bool(salon.whatsapp_webhook_verified),
        "webhookUrl": webhook_url,
        "webhookVerifyToken": verify_token,
        "templatesStatus": computed_tpl_status,
        "templates": templates,
        "lastTestedAt": salon.whatsapp_last_tested_at.isoformat() if salon.whatsapp_last_tested_at else None,
        "errorMessage": salon.whatsapp_error_message,
        "subscriptionStatus": "active" if (not is_subscription_gating_enabled() and (salon.subscription_status or "").strip().lower() != "suspended") else salon.subscription_status,
        "canConfigure": (not is_subscription_gating_enabled()) or (salon.subscription_status != "trial"),
        "isTrial": is_subscription_gating_enabled() and (salon.subscription_status == "trial"),
    }


@router.post("/whatsapp/configure", tags=["WhatsApp"])
async def configure_whatsapp_manual(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """
    Saves manually provided Meta WhatsApp Cloud API credentials.
    Validates credentials with Meta Graph API before activating.
    Trial accounts are prohibited from configuring external integrations.
    """
    user, salon = context
    enforce_feature_or_403(salon, "whatsapp_automation", user=user, now=_utc_now())

    # Check trial restriction: WhatsApp credentials locked during trial when gating is enabled
    if is_subscription_gating_enabled() and salon.subscription_status == "trial" and not has_full_access_override(salon=salon, user=user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Custom WhatsApp Cloud API connection requires an active subscription. Upgrade to Pro."
        )

    phone_number_id = str(data.get("phoneNumberId") or data.get("phone_number_id") or "").strip()
    waba_id = str(data.get("wabaId") or data.get("waba_id") or "").strip()
    access_token = str(data.get("accessToken") or data.get("access_token") or "").strip()
    display_number = str(data.get("displayNumber") or data.get("phone") or "").strip()
    verified_name = str(data.get("verifiedName") or data.get("businessName") or "").strip()

    if not phone_number_id:
        raise HTTPException(status_code=400, detail="Phone Number ID is required.")
    if not access_token:
        raise HTTPException(status_code=400, detail="Permanent System User Access Token is required.")

    # Validate against Meta Graph API
    validation = await whatsapp_service.validate_credentials(
        phone_number_id=phone_number_id,
        access_token=access_token,
        waba_id=waba_id or None
    )

    if not validation.get("success"):
        error_msg = validation.get("error", "Failed to validate credentials with Meta Graph API.")
        salon.whatsapp_error_message = error_msg
        salon.whatsapp_status = "error"
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Meta WhatsApp credentials verification failed: {error_msg}"
        )

    # Validated: Persist encrypted credentials scoped to authenticated manager's salon
    fetched_templates = await whatsapp_service.fetch_templates(waba_id=waba_id or None, access_token=access_token)
    approved_cnt = sum(1 for t in fetched_templates if t.get("status") == "APPROVED")
    if fetched_templates:
        tpl_status_label = (
            f"Sandbox ({len(fetched_templates)} Preview)"
            if any(t.get("status") == "SANDBOX_PREVIEW" for t in fetched_templates)
            else f"{approved_cnt} Approved / {len(fetched_templates)} Total"
        )
    else:
        tpl_status_label = "No Templates Found (Add in Meta)"

    salon.whatsapp_phone_number_id = phone_number_id
    salon.whatsapp_waba_id = waba_id or None
    salon.whatsapp_access_token = encrypt_secret(access_token)
    salon.whatsapp_display_number = display_number or validation.get("display_phone_number") or salon.phone
    salon.whatsapp_verified_name = verified_name or validation.get("verified_name") or salon.name
    salon.whatsapp_quality_rating = validation.get("quality_rating") or "GREEN"
    salon.whatsapp_status = "connected"
    salon.whatsapp_last_tested_at = datetime.utcnow()
    salon.whatsapp_error_message = None
    salon.whatsapp_templates_status = tpl_status_label

    db.commit()
    db.refresh(salon)

    return {
        "success": True,
        "message": f"Successfully verified and connected WhatsApp Business sender for {salon.name}!",
        "salon": salon.to_dict()
    }


@router.post("/whatsapp/test-connection", tags=["WhatsApp"])
async def test_whatsapp_connection(
    data: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """
    Tests live connection to Meta WhatsApp Cloud API for the authenticated salon.
    Restricted to Salon Managers.
    """
    _, salon = context

    # Allow testing with payload credentials or decrypted existing saved credentials
    phone_number_id = data.get("phoneNumberId") or salon.whatsapp_phone_number_id
    access_token = data.get("accessToken") or decrypt_secret(salon.whatsapp_access_token)
    waba_id = data.get("wabaId") or salon.whatsapp_waba_id

    if not phone_number_id or not access_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No WhatsApp credentials configured yet. Please configure credentials first."
        )

    validation = await whatsapp_service.validate_credentials(
        phone_number_id=phone_number_id,
        access_token=access_token,
        waba_id=waba_id
    )

    salon.whatsapp_last_tested_at = datetime.utcnow()

    if validation.get("success"):
        salon.whatsapp_error_message = None
        salon.whatsapp_status = "connected"
        if validation.get("quality_rating"):
            salon.whatsapp_quality_rating = validation.get("quality_rating")
        db.commit()
        return {
            "success": True,
            "message": "Connection to Meta WhatsApp Cloud API verified successfully!",
            "verifiedName": validation.get("verified_name") or salon.whatsapp_verified_name,
            "displayNumber": validation.get("display_phone_number") or salon.whatsapp_display_number,
            "qualityRating": salon.whatsapp_quality_rating,
            "testedAt": salon.whatsapp_last_tested_at.isoformat(),
        }
    else:
        err_msg = validation.get("error", "Connection test failed.")
        salon.whatsapp_error_message = err_msg
        salon.whatsapp_status = "error"
        db.commit()
        return {
            "success": False,
            "message": f"Connection test failed: {err_msg}",
            "testedAt": salon.whatsapp_last_tested_at.isoformat(),
        }


@router.post("/whatsapp/embedded-signup", tags=["WhatsApp"])
async def handle_whatsapp_embedded_signup(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """Official Meta Embedded Signup OAuth Callback for verified WhatsApp sender."""
    user, salon = context
    enforce_feature_or_403(salon, "whatsapp_automation", user=user, now=_utc_now())

    # Check trial restriction: WhatsApp credentials locked during trial when gating is enabled
    if is_subscription_gating_enabled() and salon.subscription_status == "trial" and not has_full_access_override(salon=salon, user=user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Custom WhatsApp Cloud API connection requires an active subscription. Upgrade to Growth."
        )

    code = str(data.get("code") or "").strip()
    waba_id = data.get("wabaId") or data.get("waba_id")
    phone_number_id = data.get("phoneNumberId") or data.get("phone_number_id")
    display_number = data.get("displayNumber") or data.get("phone")
    verified_name = data.get("verifiedName") or data.get("businessName")

    if not code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Meta authorization code is required from Embedded Signup session."
        )

    token_exchange = await whatsapp_service.exchange_embedded_signup_code(code)
    access_token = token_exchange.get("access_token")

    if not access_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to exchange authorization code with Meta. Please check your Meta App credentials."
        )

    if not phone_number_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Meta Phone Number ID is required from Embedded Signup session."
        )

    salon.whatsapp_phone_number_id = str(phone_number_id)
    salon.whatsapp_waba_id = str(waba_id) if waba_id else None
    salon.whatsapp_access_token = encrypt_secret(str(access_token))
    salon.whatsapp_display_number = str(display_number or salon.phone)
    salon.whatsapp_verified_name = str(verified_name or salon.name)
    salon.whatsapp_quality_rating = "GREEN"
    salon.whatsapp_status = "connected"
    salon.whatsapp_last_tested_at = datetime.utcnow()
    salon.whatsapp_error_message = None
    salon.whatsapp_templates_status = "Connected (Sync Templates in Meta)"

    db.commit()
    db.refresh(salon)

    return {
        "success": True,
        "message": f"Successfully connected official Meta WhatsApp sender for {salon.name}!",
        "salon": salon.to_dict(),
        "is_live": token_exchange.get("is_live", False)
    }


@router.post("/whatsapp/disconnect", tags=["WhatsApp"])
def disconnect_whatsapp(
    data: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """Disconnects the salon's custom WhatsApp sender and wipes credentials."""
    _, salon = context
    salon.whatsapp_status = "not_connected"
    salon.whatsapp_phone_number_id = None
    salon.whatsapp_waba_id = None
    salon.whatsapp_access_token = None
    salon.whatsapp_error_message = None
    salon.whatsapp_webhook_verified = False
    salon.whatsapp_templates_status = "unverified"
    db.commit()
    db.refresh(salon)

    return {"success": True, "message": "WhatsApp sender disconnected successfully", "salon": salon.to_dict()}


@router.get("/whatsapp/messages", tags=["WhatsApp"])
def get_whatsapp_messages(
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """Returns recent outgoing WhatsApp messages and delivery statuses for this salon."""
    _, salon = context
    messages = (
        db.query(WhatsAppMessageModel)
        .filter(WhatsAppMessageModel.salon_id == salon.id)
        .order_by(WhatsAppMessageModel.created_at.desc())
        .limit(50)
        .all()
    )
    return {"messages": [m.to_dict() for m in messages]}


@router.post("/whatsapp/send-bill", tags=["WhatsApp"])
async def send_whatsapp_bill(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """
    Sends official GST Salon Bill via Meta WhatsApp Cloud API from the salon's verified number.
    Accessible to both Receptionists and Managers for operational bill checkout.
    Guarantees failure tolerance: If WhatsApp is offline or fails, billing continues smoothly.
    Prevents duplicate messages via idempotency.
    """
    user, salon = context
    enforce_feature_or_403(salon, "whatsapp_automation", user=user, now=_utc_now())
    eff_b = resolve_user_branch_id(user, salon.id, db)
    assert_billing_mode_allows_caller(user, salon, eff_b, db)
    to_phone = str(data.get("customerPhone") or data.get("to_phone") or data.get("phone") or "")
    customer_name = str(data.get("customerName") or data.get("customer_name") or "Valued Client")
    invoice_number = str(data.get("invoiceNumber") or data.get("invoice_number") or "INV-1001")
    total_amount = float(data.get("totalAmount") or data.get("total_amount") or 0)
    items = data.get("items", [])
    payment_link = data.get("paymentLink") or data.get("payment_link")

    idempotency_key = f"bill_{invoice_number}_{to_phone}"

    # Check for duplicate send
    existing_msg = db.query(WhatsAppMessageModel).filter(
        WhatsAppMessageModel.salon_id == salon.id,
        WhatsAppMessageModel.idempotency_key == idempotency_key,
        WhatsAppMessageModel.status.in_(["sent", "delivered", "read"])
    ).first()
    if existing_msg:
        return {
            "success": True,
            "duplicate": True,
            "message": "Bill receipt already dispatched to this recipient.",
            "message_id": existing_msg.meta_message_id
        }

    # Safe failure tolerance: If salon hasn't connected WhatsApp, don't break billing!
    if salon.whatsapp_status != "connected" or not salon.whatsapp_access_token:
        # Record skipped log
        msg_record = WhatsAppMessageModel(
            salon_id=salon.id,
            recipient_phone=to_phone,
            customer_name=customer_name,
            message_type="bill_receipt",
            template_name="Ruvexi_service_receipt",
            status="skipped_not_configured",
            idempotency_key=idempotency_key,
            error_details="WhatsApp Business sender not configured for this salon."
        )
        db.add(msg_record)
        db.commit()
        return {
            "success": False,
            "is_fallback": True,
            "message": "WhatsApp not configured. Bill was generated and saved locally without digital dispatch."
        }

    try:
        decrypted_token = decrypt_secret(salon.whatsapp_access_token)
        result = await whatsapp_service.send_bill_notification(
            to_phone=to_phone,
            customer_name=customer_name,
            invoice_number=invoice_number,
            total_amount=total_amount,
            items=items,
            salon_name=salon.name,
            payment_link=payment_link,
            phone_number_id=salon.whatsapp_phone_number_id,
            access_token=decrypted_token,
            waba_id=salon.whatsapp_waba_id,
        )

        msg_record = WhatsAppMessageModel(
            salon_id=salon.id,
            recipient_phone=to_phone,
            customer_name=customer_name,
            message_type="bill_receipt",
            template_name=result.get("template_name") or "ruvexi_service_receipt",
            meta_message_id=result.get("message_id"),
            status="sent" if result.get("success") else "failed",
            idempotency_key=idempotency_key,
            error_details=result.get("error") if not result.get("success") else None
        )
        db.add(msg_record)
        db.commit()
        return result
    except Exception as e:
        msg_record = WhatsAppMessageModel(
            salon_id=salon.id,
            recipient_phone=to_phone,
            customer_name=customer_name,
            message_type="bill_receipt",
            template_name="Ruvexi_service_receipt",
            status="failed",
            idempotency_key=idempotency_key,
            error_details=str(e)
        )
        db.add(msg_record)
        db.commit()
        return {
            "success": False,
            "is_fallback": True,
            "error": str(e),
            "message": "WhatsApp delivery encountered a transient error. Bill was successfully saved in POS."
        }


@router.post("/whatsapp/send-reminder", tags=["WhatsApp"])
async def send_whatsapp_appointment_reminder(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db)
):
    """Sends appointment booking confirmation / reminder via WhatsApp from the salon's verified number."""
    user, salon = context
    enforce_feature_or_403(salon, "whatsapp_automation", user=user, now=_utc_now())
    to_phone = str(data.get("customerPhone") or data.get("to_phone") or data.get("phone") or "")
    customer_name = str(data.get("customerName") or data.get("customer_name") or "Valued Client")
    service_name = str(data.get("serviceName") or data.get("service_name") or "Salon Service")
    staff_name = str(data.get("staffName") or data.get("staff_name") or "Master Stylist")
    date_time = str(data.get("dateTime") or data.get("date_time") or "Tomorrow")
    appointment_id = str(data.get("appointmentId") or data.get("appointment_id") or "")

    idempotency_key = f"appt_{appointment_id}_{to_phone}" if appointment_id else None

    if idempotency_key:
        existing_msg = db.query(WhatsAppMessageModel).filter(
            WhatsAppMessageModel.salon_id == salon.id,
            WhatsAppMessageModel.idempotency_key == idempotency_key,
            WhatsAppMessageModel.status.in_(["sent", "delivered", "read"])
        ).first()
        if existing_msg:
            return {
                "success": True,
                "duplicate": True,
                "message": "Appointment confirmation already sent.",
                "message_id": existing_msg.meta_message_id
            }

    if salon.whatsapp_status != "connected" or not salon.whatsapp_access_token:
        return {
            "success": False,
            "is_fallback": True,
            "message": "WhatsApp not connected. Appointment saved locally."
        }

    try:
        decrypted_token = decrypt_secret(salon.whatsapp_access_token)
        result = await whatsapp_service.send_appointment_confirmation(
            to_phone=to_phone,
            customer_name=customer_name,
            service_name=service_name,
            staff_name=staff_name,
            date_time=date_time,
            salon_name=salon.name,
            phone_number_id=salon.whatsapp_phone_number_id,
            access_token=decrypted_token,
            waba_id=salon.whatsapp_waba_id,
        )

        msg_record = WhatsAppMessageModel(
            salon_id=salon.id,
            recipient_phone=to_phone,
            customer_name=customer_name,
            message_type="appointment_confirmation",
            template_name=result.get("template_name") or "ruvexi_appointment_confirmation",
            meta_message_id=result.get("message_id"),
            status="sent" if result.get("success") else "failed",
            idempotency_key=idempotency_key,
            error_details=result.get("error") if not result.get("success") else None
        )
        db.add(msg_record)
        db.commit()
        return result
    except Exception as e:
        return {"success": False, "is_fallback": True, "error": str(e)}


@router.post("/whatsapp/send-campaign", tags=["WhatsApp"])
async def send_whatsapp_campaign(
    data: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db)
):
    """Sends CRM retention messages via WhatsApp Cloud API from the salon's verified number."""
    user, salon = context
    enforce_feature_or_403(salon, "whatsapp_automation", user=user, now=_utc_now())
    to_phone = str(data.get("customerPhone") or data.get("targetPhone") or data.get("to_phone") or "")
    customer_name = str(data.get("customerName") or data.get("customer_name") or "Valued Client")
    raw_msg = str(data.get("message") or "")
    message_text = urllib.parse.unquote(raw_msg) if "%" in raw_msg else raw_msg
    followup_id = data.get("followupId") or data.get("followup_id")

    idempotency_key = f"campaign_{followup_id}_{to_phone}" if followup_id else None

    if salon.whatsapp_status != "connected" or not salon.whatsapp_access_token:
        return {
            "success": False,
            "is_fallback": True,
            "message": "WhatsApp not connected. Campaign notification deferred."
        }

    decrypted_token = decrypt_secret(salon.whatsapp_access_token)
    result = await whatsapp_service.send_retention_campaign(
        to_phone=to_phone,
        customer_name=customer_name,
        custom_message=message_text,
        salon_name=salon.name,
        phone_number_id=salon.whatsapp_phone_number_id,
        access_token=decrypted_token,
        waba_id=salon.whatsapp_waba_id,
    )

    msg_record = WhatsAppMessageModel(
        salon_id=salon.id,
        recipient_phone=to_phone,
        customer_name=customer_name,
        message_type="retention_campaign",
        template_name=result.get("template_name") or "ruvexi_rebooking_touchup",
        meta_message_id=result.get("message_id"),
        status="sent" if result.get("success") else "failed",
        idempotency_key=idempotency_key,
        error_details=result.get("error") if not result.get("success") else None
    )
    db.add(msg_record)

    if followup_id:
        flw = db.query(FollowUpModel).filter(
            FollowUpModel.id == followup_id,
            FollowUpModel.salon_id == salon.id
        ).first()
        if flw:
            flw.status = "sent"

    db.commit()
    return result


@router.get("/whatsapp/webhook", tags=["WhatsApp"])
def meta_webhook_verification(request: Request):
    """Handles Meta Graph API Webhook Verification Challenge."""
    mode = request.query_params.get("hub.mode")
    token = request.query_params.get("hub.verify_token")
    challenge = request.query_params.get("hub.challenge")

    verify_token = os.getenv("WHATSAPP_WEBHOOK_VERIFY_TOKEN", "")
    if not verify_token:
        raise HTTPException(status_code=503, detail="WhatsApp webhook verify token not configured on server.")

    import hmac as _hmac
    if mode == "subscribe" and token and _hmac.compare_digest(str(token), verify_token):
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(content=challenge, status_code=200)

    raise HTTPException(status_code=403, detail="Verification token mismatch")


@router.post("/ai/generate", tags=["AI"])
def generate_ai_content(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    """
    Authenticated server-side AI endpoint routed through the provider-independent AIOrchestrator.
    Rejects client-supplied tenant/provider/model overrides and enforces quotas & sanitization.
    """
    from app.services.ai.orchestrator import AIOrchestrator
    from app.services.ai.schemas import AIFeature, AIProviderError

    user, salon = context
    enforce_feature_or_403(salon, "ai_suite", user=user, now=_utc_now())
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt or len(prompt) > 8000:
        raise HTTPException(status_code=400, detail="Valid prompt under 8,000 characters is required.")

    raw_feature = str(payload.get("feature") or AIFeature.ASSISTANT.value).strip()
    try:
        feature = AIFeature(raw_feature)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid AI feature identifier.")

    requested_branch_id = payload.get("branchId") or payload.get("branch_id")
    extra_context = payload.get("context") if isinstance(payload.get("context"), dict) else None

    orchestrator = AIOrchestrator()
    try:
        result = orchestrator.generate(
            db=db,
            user=user,
            salon=salon,
            feature=feature,
            user_prompt=prompt,
            context=extra_context,
            requested_branch_id=requested_branch_id,
            raw_payload=payload,
        )
    except AIProviderError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.message)

    text_out = str(result.output.get("reply") or result.output.get("summary") or "").strip()
    return {
        "success": True,
        "text": text_out,
        "data": result.output,
        "feature": result.feature.value,
        "provider": result.provider,
        "model": result.model,
        "promptVersion": result.prompt_version,
        "usage": result.usage.model_dump(),
        "fallbackUsed": result.fallback_used,
    }


@router.post("/whatsapp/webhook", tags=["WhatsApp"])
async def meta_webhook_event_handler(
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Handles incoming WhatsApp delivery status reports (sent, delivered, read, failed),
    verifies Meta X-Hub-Signature-256 HMAC when configured, & updates WhatsAppMessageModel idempotently.
    """
    raw_body = await request.body()
    sig_header = request.headers.get("X-Hub-Signature-256")
    if not whatsapp_service.verify_webhook_signature(raw_body, sig_header):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid X-Hub-Signature-256 webhook signature."
        )

    try:
        body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        entries = body.get("entry", [])

        status_hierarchy = {"pending": 0, "sent": 1, "delivered": 2, "read": 3, "failed": 4}

        for entry in entries:
            changes = entry.get("changes", [])
            for change in changes:
                value = change.get("value", {})
                statuses = value.get("statuses", [])

                for st in statuses:
                    meta_msg_id = st.get("id")
                    new_status = st.get("status") # 'sent', 'delivered', 'read', 'failed'

                    if not meta_msg_id or not new_status:
                        continue

                    # Lookup matching message record
                    msg = db.query(WhatsAppMessageModel).filter(
                        WhatsAppMessageModel.meta_message_id == meta_msg_id
                    ).first()

                    if msg:
                        # Prevent duplicate / out-of-order state regression (e.g. read -> delivered)
                        current_rank = status_hierarchy.get(msg.status, 0)
                        new_rank = status_hierarchy.get(new_status, 0)

                        if new_rank >= current_rank or new_status == "failed":
                            msg.status = new_status
                            msg.updated_at = datetime.utcnow()

                            # If errors array present
                            errors = st.get("errors", [])
                            if errors:
                                err_title = errors[0].get("title", "Delivery failure")
                                err_code = errors[0].get("code", "")
                                msg.error_details = f"Code {err_code}: {err_title}"

                            # Mark webhook verified on the salon
                            salon = db.query(SalonModel).filter(SalonModel.id == msg.salon_id).first()
                            if salon and not salon.whatsapp_webhook_verified:
                                salon.whatsapp_webhook_verified = True

        db.commit()
        return {"status": "ok", "processed": True}
    except Exception as e:
        return {"status": "error", "message": str(e)}


# ============================================================================
# Public Salon Discovery, Online Booking & Public Feedback (Unauthenticated)
# ============================================================================
def _serialize_public_salon(salon: SalonModel) -> Dict[str, Any]:
    return {
        "id": salon.id,
        "name": salon.name,
        "slug": salon.slug,
        "branch": salon.branch,
        "city": salon.city,
        "address": salon.address,
        "phone": salon.phone,
        "email": salon.email,
        "timing": salon.timing,
        "currency": salon.currency or "₹",
        "chairs": salon.chairs or 6,
        "category": salon.category,
        "logoUrl": salon.logo_url or salon.logo or "/logo.png",
        "logo": salon.logo or salon.logo_url or "/logo.png",
        "tagline": salon.tagline or "",
        "bannerPreset": salon.banner_preset or "blurple-nitro",
        "bannerUrl": salon.banner_url or "",
        "bannerGradient": salon.banner_gradient or "",
        "accentColor": salon.accent_color or "#FACC15",
        "rating": salon.rating or 4.9,
        "reviewCount": salon.review_count or 0,
    }


@router.get("/public/salons", tags=["PublicBooking"])
def list_public_salons(db: Session = Depends(get_db)):
    """Returns operationally entitled salons (all non-suspended when trial gating is bypassed)."""
    if not is_subscription_gating_enabled():
        salons = db.query(SalonModel).filter(
            func.lower(func.coalesce(SalonModel.subscription_status, "trial")) != "suspended"
        ).all()
        return {"salons": [_serialize_public_salon(s) for s in salons]}

    now = _utc_now()
    legacy_cutoff = now - timedelta(days=7)
    salons = db.query(SalonModel).filter(
        or_(
            SalonModel.subscription_status == "active",
            and_(
                SalonModel.subscription_status == "trial",
                or_(
                    SalonModel.trial_ends_at > now,
                    and_(
                        SalonModel.trial_ends_at.is_(None),
                        SalonModel.trial_started_at.isnot(None),
                        SalonModel.trial_started_at > legacy_cutoff,
                    ),
                ),
            ),
        )
    ).all()
    return {"salons": [_serialize_public_salon(s) for s in salons]}


@router.get("/public/salons/{salon_slug}", tags=["PublicBooking"])
def get_public_salon_profile(
    salon_slug: str,
    date: Optional[str] = None,
    branch_id: Optional[str] = None,
    db: Session = Depends(get_db)
):
    """Loads public salon metadata, branches, online-bookable services, branch stylists, and booked slots."""
    slug_clean = (salon_slug or "").strip().lower()
    salon = db.query(SalonModel).filter(
        (SalonModel.slug.ilike(slug_clean)) | (SalonModel.id == salon_slug)
    ).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon booking page not found.")

    now = _utc_now()
    if (salon.subscription_status or "").strip().lower() == "suspended":
        raise HTTPException(status_code=403, detail="This salon is not currently accepting online bookings.")
    if not is_salon_operationally_entitled(salon, now=now):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Online booking is unavailable because this salon's 7-day trial or subscription has expired.",
        )

    branches = (
        db.query(BranchModel)
        .filter(BranchModel.salon_id == salon.id, BranchModel.is_active == True)
        .order_by(BranchModel.created_at.asc())
        .all()
    )
    if not branches:
        branches = (
            db.query(BranchModel)
            .filter(BranchModel.salon_id == salon.id)
            .order_by(BranchModel.created_at.asc())
            .all()
        )

    target_branch = None
    req_bid = (branch_id or "").strip()
    if req_bid:
        target_branch = next((b for b in branches if b.id == req_bid), None)
        if not target_branch:
            raise HTTPException(status_code=400, detail="Selected branch not found for this salon.")
    elif branches:
        target_branch = branches[0]

    public_branch_id = target_branch.id if target_branch else None
    is_primary_branch = bool(target_branch and branches and target_branch.id == branches[0].id)

    services = [
        s.to_dict(branch_id=public_branch_id)
        for s in db.query(ServiceModel)
        .filter(ServiceModel.salon_id == salon.id, ServiceModel.is_active == True)
        .all()
        if s.is_online_bookable
    ]

    staff_q = db.query(StaffModel).filter(StaffModel.salon_id == salon.id, StaffModel.is_active == True)
    if public_branch_id:
        staff_q = staff_q.filter(
            (StaffModel.branch_id == public_branch_id)
            | (StaffModel.branch_id == None)
            | (StaffModel.branch_id == "")
        )
    staff_list = [
        {
            "id": st.id,
            "name": st.name,
            "role": st.role,
            "branchId": st.branch_id or "",
            "specialty": (json.loads(st.specialties_json)[0] if st.specialties_json else "Stylist"),
            "avatar": st.avatar,
            "rating": st.rating or 4.9,
            "isActive": st.is_active,
        }
        for st in staff_q.all()
    ]

    booked_slots = []
    if date:
        appts_q = db.query(AppointmentModel).filter(
            AppointmentModel.salon_id == salon.id,
            AppointmentModel.date == date,
        )
        if public_branch_id:
            if is_primary_branch or len(branches) <= 1:
                appts_q = appts_q.filter(
                    (AppointmentModel.branch_id == public_branch_id)
                    | (AppointmentModel.branch_id == "Flagship")
                    | (AppointmentModel.branch_id == None)
                    | (AppointmentModel.branch_id == "")
                )
            else:
                appts_q = appts_q.filter(AppointmentModel.branch_id == public_branch_id)
        for apt in appts_q.all():
            if normalize_appt_status(apt.status) in ("confirmed", "in_service", "scheduled"):
                booked_slots.append({
                    "staffId": apt.staff_id,
                    "staffName": apt.staff_name,
                    "branchId": apt.branch_id or "",
                    "startTime": apt.start_time,
                    "endTime": apt.end_time,
                })

    from app.api.v1.coupons_router import is_gift_wheel_enabled_for_salon

    salon_payload = _serialize_public_salon(salon)
    salon_payload["giftWheelEnabled"] = is_gift_wheel_enabled_for_salon(db, salon)
    if target_branch:
        salon_payload["chairs"] = target_branch.chairs if target_branch.chairs is not None else salon.chairs
        salon_payload["branch"] = target_branch.name
        if target_branch.city:
            salon_payload["city"] = target_branch.city
        if target_branch.address:
            salon_payload["address"] = target_branch.address
        if target_branch.phone:
            salon_payload["phone"] = target_branch.phone

    branches_payload = [
        {
            "id": b.id,
            "name": b.name,
            "code": b.code or "",
            "city": b.city or salon.city or "",
            "address": b.address or salon.address or "",
            "phone": b.phone or salon.phone or "",
            "chairs": b.chairs if b.chairs is not None else (salon.chairs or 6),
        }
        for b in branches
    ]

    return {
        "salon": salon_payload,
        "branches": branches_payload,
        "selectedBranchId": public_branch_id,
        "services": services,
        "staff": staff_list,
        "bookedSlots": booked_slots,
    }


def _check_and_assign_appointment_slot(
    db: Session,
    salon: SalonModel,
    *,
    date_val: str,
    start_mins: int,
    end_mins: int,
    raw_start: str,
    staff_id_val: str = "",
    staff_name_val: str = "",
    branch_id: Optional[str] = None,
    allow_double_booking: bool = False,
    exclude_appointment_id: Optional[str] = None,
) -> tuple[str, str]:
    """
    Enforces salon/branch chair capacity and stylist availability with row locking,
    and automatically assigns a free active stylist when 'any' is requested.
    """
    day_query = db.query(AppointmentModel).filter(
        AppointmentModel.salon_id == salon.id,
        AppointmentModel.date == date_val,
    )
    if branch_id:
        if branch_id == "Flagship":
            day_query = day_query.filter(
                (AppointmentModel.branch_id == branch_id)
                | (AppointmentModel.branch_id == None)
                | (AppointmentModel.branch_id == "")
            )
        else:
            day_query = day_query.filter(AppointmentModel.branch_id == branch_id)
    day_appts = apply_for_update(day_query, db).all()

    overlapping_appts = []
    for c_apt in day_appts:
        if exclude_appointment_id and c_apt.id == exclude_appointment_id:
            continue
        if normalize_appt_status(c_apt.status) not in ("confirmed", "in_service", "scheduled"):
            continue
        c_start = parse_time_to_minutes(c_apt.start_time or c_apt.time)
        c_end = parse_time_to_minutes(c_apt.end_time) if c_apt.end_time else (c_start + int(c_apt.duration_minutes or 45))
        if (start_mins < c_end) and (end_mins > c_start):
            overlapping_appts.append(c_apt)

    if not allow_double_booking:
        chair_limit = salon.chairs or 6
        if branch_id:
            br = db.query(BranchModel).filter(BranchModel.id == branch_id, BranchModel.salon_id == salon.id).first()
            if br and br.chairs is not None and br.chairs > 0:
                chair_limit = br.chairs
        if len(overlapping_appts) >= max(1, int(chair_limit)):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"All {chair_limit} studio chairs are booked at {raw_start} on {date_val}. Please pick another time slot.",
            )

    wants_any = (
        (staff_id_val or "").strip().lower() in ("", "any")
        and (staff_name_val or "").strip().lower() in ("", "any", "any available specialist", "senior specialist")
    )

    if wants_any:
        staff_query = db.query(StaffModel).filter(StaffModel.salon_id == salon.id, StaffModel.is_active == True)
        if branch_id:
            staff_query = staff_query.filter(
                (StaffModel.branch_id == branch_id)
                | (StaffModel.branch_id == None)
                | (StaffModel.branch_id == "")
            )
        active_staff = staff_query.all()
        if active_staff:
            for st in active_staff:
                busy = any(
                    (c_apt.staff_id == st.id) or (c_apt.staff_name == st.name)
                    for c_apt in overlapping_appts
                )
                if not busy:
                    return st.id, st.name
            if not allow_double_booking:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"All stylists are booked at {raw_start} on {date_val}. Please pick another time slot.",
                )
            return active_staff[0].id, active_staff[0].name
        return "", (staff_name_val or "Senior Specialist")

    resolved_id = (staff_id_val or "").strip()
    resolved_name = (staff_name_val or "").strip()
    st_match = None
    if resolved_id:
        st_match = db.query(StaffModel).filter(StaffModel.id == resolved_id, StaffModel.salon_id == salon.id).first()
        if st_match:
            if not resolved_name:
                resolved_name = st_match.name
    elif resolved_name:
        st_match = db.query(StaffModel).filter(StaffModel.salon_id == salon.id, StaffModel.name.ilike(resolved_name)).first()
        if st_match:
            resolved_id = st_match.id

    if st_match and branch_id and (st_match.branch_id or "").strip() and st_match.branch_id.strip() != branch_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Stylist {st_match.name} is assigned to a different branch.",
        )

    if not allow_double_booking:
        for c_apt in overlapping_appts:
            same_staff = (resolved_id and c_apt.staff_id == resolved_id) or (
                resolved_name and c_apt.staff_name == resolved_name
            )
            if same_staff:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Double-booking conflict: Stylist {resolved_name or resolved_id} is already booked at {raw_start} on {date_val}. Please pick another time slot.",
                )

    return resolved_id, resolved_name


def _resolve_public_branch(
    db: Session,
    salon_id: str,
    raw_branch_id: Optional[str],
) -> tuple[Optional[str], str]:
    """Resolves public booking/consultation target branch ID for a salon."""
    req = (raw_branch_id or "").strip()
    if req.lower() in ("all", "none", "null"):
        req = ""
    if req and req != "Flagship":
        br = db.query(BranchModel).filter(
            BranchModel.id == req,
            BranchModel.salon_id == salon_id,
        ).first()
        if not br:
            raise HTTPException(status_code=400, detail="Selected branch not found for this salon.")
        return br.id, br.id

    primary = (
        db.query(BranchModel)
        .filter(BranchModel.salon_id == salon_id, BranchModel.is_active == True)
        .order_by(BranchModel.created_at.asc())
        .first()
    )
    if not primary:
        primary = (
            db.query(BranchModel)
            .filter(BranchModel.salon_id == salon_id)
            .order_by(BranchModel.created_at.asc())
            .first()
        )
    if primary:
        return primary.id, primary.id
    return None, "Flagship"


@router.post("/public/salons/{salon_slug}/book", tags=["PublicBooking"])
def create_public_booking(
    salon_slug: str,
    request: Request,
    background_tasks: BackgroundTasks,
    data: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db)
):
    """Creates a verified appointment from the public salon booking portal without staff login."""
    _enforce_ip_rate_limit(request, "public_booking_ip", max_requests=15, window_seconds=600, detail="Too many booking requests. Please wait 10 minutes.")
    slug_clean = (salon_slug or "").strip().lower()
    salon = db.query(SalonModel).filter(
        (SalonModel.slug.ilike(slug_clean)) | (SalonModel.id == salon_slug)
    ).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon not found.")

    now = _utc_now()
    if (salon.subscription_status or "").strip().lower() == "suspended":
        raise HTTPException(status_code=403, detail="This salon is not currently accepting online bookings.")
    if not is_salon_operationally_entitled(salon, now=now):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Online booking is unavailable because this salon's 7-day trial or subscription has expired.",
        )

    customer_name = str(data.get("customerName") or "").strip()
    customer_phone = str(data.get("customerPhone") or "").strip()
    digits = "".join(filter(str.isdigit, customer_phone))
    if not customer_name or len(digits) < 10:
        raise HTTPException(status_code=400, detail="Valid full name and 10-digit WhatsApp/mobile number are required.")

    public_branch_id, stored_branch_id = _resolve_public_branch(
        db, salon.id, data.get("branchId") or data.get("branch_id")
    )

    date_val = str(data.get("date") or datetime.utcnow().strftime("%Y-%m-%d")).strip()
    raw_start = str(data.get("startTime") or data.get("time") or "11:00 AM").strip()
    start_mins = parse_time_to_minutes(raw_start)
    start_time_val = minutes_to_24h(start_mins)

    service_ids = data.get("serviceIds") or ([data.get("serviceId")] if data.get("serviceId") else [])
    db_services = []
    if service_ids:
        db_services = db.query(ServiceModel).filter(
            ServiceModel.salon_id == salon.id,
            ServiceModel.id.in_(service_ids),
            ServiceModel.is_active == True,
            ServiceModel.is_online_bookable == True,
        ).all()

    if db_services:
        total_duration = sum(int(s.duration_minutes or 45) for s in db_services)
        total_price = sum(
            float(
                (s.get_branch_prices().get(public_branch_id, s.price) if public_branch_id else s.price)
                or 0.0
            )
            for s in db_services
        )
        service_names = " + ".join(s.name for s in db_services)
        primary_service_id = db_services[0].id
    else:
        total_duration = int(data.get("durationMinutes") or 45)
        total_price = float(data.get("price") or 0.0)
        service_names = str(data.get("serviceName") or "Salon Service")
        primary_service_id = str(data.get("serviceId") or "")

    end_mins = start_mins + total_duration
    end_time_val = minutes_to_24h(end_mins)

    staff_id_val, staff_name_val = _check_and_assign_appointment_slot(
        db,
        salon,
        date_val=date_val,
        start_mins=start_mins,
        end_mins=end_mins,
        raw_start=raw_start,
        staff_id_val=str(data.get("staffId") or "").strip(),
        staff_name_val=str(data.get("staffName") or "").strip(),
        branch_id=public_branch_id,
    )

    # Upsert customer within this salon using canonical phone match (skip team/staff contacts)
    customer = _upsert_salon_customer(
        db,
        salon_id=salon.id,
        branch_id=public_branch_id or "",
        name=customer_name,
        phone=customer_phone,
        email=data.get("customerEmail"),
        notes=data.get("notes"),
        preferred_staff=staff_name_val,
        last_visit_date=date_val,
        last_service=service_names,
        tags=["Online Booking"],
        allow_create_without_phone=False,
    )
    stored_customer_id = customer.id if customer else "cst_walkin"

    apt = AppointmentModel(
        id=f"apt_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        branch_id=stored_branch_id,
        customer_id=stored_customer_id,
        customer_name=customer_name,
        customer_phone=customer_phone,
        staff_id=staff_id_val,
        staff_name=staff_name_val,
        service_id=primary_service_id,
        service_name=service_names,
        date=date_val,
        start_time=start_time_val,
        end_time=end_time_val,
        time=raw_start,
        duration_minutes=total_duration,
        price=total_price,
        status="Confirmed",
        source="website",
        notes=str(data.get("notes") or ""),
    )
    db.add(apt)
    db.commit()
    db.refresh(apt)

    try:
        from app.services.push_service import create_and_dispatch_notification

        target_staff_user = None
        if staff_id_val:
            st_rec = db.query(StaffModel).filter(StaffModel.id == staff_id_val, StaffModel.salon_id == salon.id).first()
            if st_rec and st_rec.email:
                u_rec = (
                    db.query(UserModel)
                    .filter(UserModel.salon_id == salon.id, func.lower(UserModel.email) == st_rec.email.lower())
                    .first()
                )
                if u_rec:
                    target_staff_user = u_rec.id
        background_tasks.add_task(
            create_and_dispatch_notification,
            salon_id=salon.id,
            branch_id=stored_branch_id or None,
            notification_type="new_booking",
            title=f"New online booking: {customer_name}",
            body=f"{service_names} • {date_val} at {raw_start}",
            target_roles=["SALON_MANAGER", "SALON_RECEPTIONIST"],
            target_user_id=target_staff_user,
            data={"appointmentId": apt.id, "route": "appointments"},
            dedupe_key=f"booking:{apt.id}",
            dedupe_window_minutes=60,
        )
    except Exception:
        pass

    # Persist Gift Wheel coupon directly onto Customer CRM record (15-day expiry) only when enabled for this salon
    raw_gift_offer = data.get("giftOffer")
    if isinstance(raw_gift_offer, dict) and str(raw_gift_offer.get("code") or "").strip():
        try:
            from app.api.v1.coupons_router import (
                is_gift_wheel_enabled_for_salon,
                upsert_customer_coupon,
            )

            if is_gift_wheel_enabled_for_salon(db, salon):
                upsert_customer_coupon(
                    db,
                    salon_id=salon.id,
                    customer_id=customer.id if customer else None,
                    customer_phone=customer_phone,
                    customer_name=customer_name,
                    offer=raw_gift_offer,
                )
        except Exception as coupon_err:
            print(f"[PublicBooking Coupon Save Notice] {coupon_err}")

    return {
        "success": True,
        "bookingCode": f"RX-{apt.id[-6:].upper()}",
        "appointment": apt.to_dict(),
        **({"customer": customer.to_dict()} if customer is not None else {}),
        "salon": _serialize_public_salon(salon),
    }


@router.post("/public/salons/{salon_slug}/consultation", tags=["PublicBooking"])
def submit_public_consultation(
    salon_slug: str,
    request: Request,
    data: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db)
):
    """Submits a salon-branded Hair & Scalp Consultation Card and schedules a consultation slot."""
    _enforce_ip_rate_limit(request, "public_consultation_ip", max_requests=10, window_seconds=600, detail="Too many consultation submissions. Please wait 10 minutes.")
    slug_clean = (salon_slug or "").strip().lower()
    salon = db.query(SalonModel).filter(
        (SalonModel.slug.ilike(slug_clean)) | (SalonModel.id == salon_slug)
    ).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon not found.")

    now = _utc_now()
    if (salon.subscription_status or "").strip().lower() == "suspended":
        raise HTTPException(status_code=403, detail="This salon is not currently accepting consultations.")
    if not is_salon_operationally_entitled(salon, now=now):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Online consultation is unavailable because this salon's 7-day trial or subscription has expired.",
        )

    client_name = str(data.get("clientName") or "").strip()
    contact = str(data.get("contact") or "").strip()
    digits = "".join(filter(str.isdigit, contact))
    if not client_name or len(digits) < 10:
        raise HTTPException(status_code=400, detail="Client name and valid 10-digit contact number are required.")

    public_branch_id, stored_branch_id = _resolve_public_branch(
        db, salon.id, data.get("branchId") or data.get("branch_id")
    )

    email = str(data.get("email") or "").strip().lower()
    stylist_name = str(data.get("stylistName") or "Senior Specialist").strip() or "Senior Specialist"
    date_val = str(data.get("preferredDate") or datetime.utcnow().strftime("%Y-%m-%d")).strip()
    raw_time = str(data.get("preferredTime") or "11:00 AM").strip()
    start_mins = parse_time_to_minutes(raw_time)
    start_time_val = minutes_to_24h(start_mins)
    end_time_val = minutes_to_24h(start_mins + 30)

    # Format structured consultation card details
    summary_parts = [
        f"CONSULTATION CARD ({salon.name})",
        f"Stylist: {stylist_name}",
        f"Scalp Condition: {', '.join(data.get('scalpConditions') or []) or 'Not specified'}",
        f"Hair Texture: {', '.join(data.get('hairTextures') or []) or 'Not specified'}",
        f"Curl Pattern: {data.get('curlPattern') or 'Not specified'}",
        f"Existing Chemical Treatments: {', '.join(data.get('chemicalTreatments') or []) or 'None'}",
        f"Last Chemical Service: {data.get('lastChemicalDate') or 'N/A'}",
        f"Treatment Expectation: {', '.join(data.get('expectations') or []) or 'Not specified'}",
        f"Suggested Aftercare: {', '.join(data.get('aftercare') or []) or 'Not specified'}",
        f"Health / Allergy Disclosure: {data.get('healthNotes') or 'None reported'}",
        f"Client Signature: {data.get('clientSignature') or client_name}",
    ]
    if data.get("stylistSignature"):
        summary_parts.append(f"Stylist Signature: {data.get('stylistSignature')}")
    consultation_summary = "\n".join(summary_parts)

    # Upsert Customer profile using canonical phone match so CRM holds the consultation card without duplicates
    cust = _upsert_salon_customer(
        db,
        salon_id=salon.id,
        branch_id=public_branch_id or "",
        name=client_name,
        phone=contact,
        email=email,
        notes=consultation_summary,
        preferred_staff=stylist_name,
        last_visit_date=date_val,
        last_service="Hair & Scalp Consultation",
        tags=["Consultation"],
        allow_create_without_phone=False,
        append_consultation_notes=True,
    )
    stored_consult_customer_id = cust.id if cust else "cst_walkin"

    staff_id_val, stylist_name = _check_and_assign_appointment_slot(
        db,
        salon,
        date_val=date_val,
        start_mins=start_mins,
        end_mins=start_mins + 30,
        raw_start=raw_time,
        staff_id_val=str(data.get("stylistId") or "").strip(),
        staff_name_val=stylist_name,
        branch_id=public_branch_id,
    )

    apt = AppointmentModel(
        id=f"apt_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        branch_id=stored_branch_id,
        customer_id=stored_consult_customer_id,
        customer_name=client_name,
        customer_phone=contact,
        service_id="",
        service_name="Hair & Scalp Consultation",
        staff_id=staff_id_val,
        staff_name=stylist_name,
        date=date_val,
        start_time=start_time_val,
        end_time=end_time_val,
        time=raw_time,
        duration_minutes=30,
        price=0.0,
        status="Confirmed",
        source="website_consultation",
        notes=consultation_summary,
    )
    db.add(apt)
    db.commit()
    db.refresh(apt)

    return {
        "success": True,
        "consultationCode": f"RXC-{apt.id[-6:].upper()}",
        "appointment": apt.to_dict(),
        "salon": _serialize_public_salon(salon),
    }


@router.post("/public/salons/{salon_slug}/feedback", tags=["PublicBooking"])
def submit_public_feedback(
    salon_slug: str,
    request: Request,
    data: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db)
):
    _enforce_ip_rate_limit(request, "public_feedback_ip", max_requests=10, window_seconds=600, detail="Too many feedback submissions. Please wait 10 minutes.")
    """Saves public customer review directly into the matched salon without requiring staff auth."""
    slug_clean = (salon_slug or "").strip().lower()
    salon = db.query(SalonModel).filter(
        (SalonModel.slug.ilike(slug_clean)) | (SalonModel.id == salon_slug)
    ).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon not found.")

    fb_cust = _upsert_salon_customer(
        db,
        salon_id=salon.id,
        branch_id="",
        name=data.get("customerName"),
        phone=data.get("customerPhone"),
        preferred_staff=data.get("staffName"),
        last_service=data.get("serviceName"),
        tags=["Feedback Client"],
        allow_create_without_phone=False,
    )
    rating_val = max(1, min(5, int(data.get("rating") or data.get("serviceRating") or 5)))
    tags = data.get("tags") or data.get("improvementTags") or []
    fb = FeedbackModel(
        id=f"fb_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        customer_name=str(data.get("customerName") or "Guest").strip(),
        customer_phone=str(data.get("customerPhone") or "").strip(),
        staff_name=str(data.get("staffName") or "").strip(),
        service_name=str(data.get("serviceName") or "").strip(),
        rating=rating_val,
        comment=str(data.get("comment") or "").strip(),
        date=datetime.utcnow().strftime("%Y-%m-%d"),
        tags_json=json.dumps(tags if isinstance(tags, list) else []),
    )
    db.add(fb)
    salon.review_count = int(salon.review_count or 0) + 1
    db.commit()
    db.refresh(fb)
    res_fb: Dict[str, Any] = {"success": True, "feedback": fb.to_dict()}
    if fb_cust is not None:
        res_fb["customer"] = fb_cust.to_dict()
    return res_fb


# ============================================================================
# Master Admin Endpoints (Strictly Gated to MASTER_ADMIN Role)
# ============================================================================
@router.get("/admin/salons", tags=["MasterAdmin"])
def admin_list_salons(
    context: tuple[UserModel, SalonModel] = Depends(require_master_admin),
    db: Session = Depends(get_db)
):
    salons = db.query(SalonModel).all()
    results = []
    for s in salons:
        manager = db.query(UserModel).filter(
            UserModel.salon_id == s.id,
            UserModel.role.in_(["SALON_MANAGER", "owner", "manager"]),
        ).first()
        inv_total = sum(
            float(inv.grand_total or 0.0)
            for inv in db.query(InvoiceModel).filter(InvoiceModel.salon_id == s.id, InvoiceModel.status == "paid").all()
        )
        cust_count = db.query(CustomerModel).filter(CustomerModel.salon_id == s.id).count()
        results.append({
            **s.to_dict(),
            "ownerName": manager.name if manager else s.name,
            "ownerPhone": (manager.phone if manager and manager.phone else s.phone),
            "totalGmv": round(inv_total, 2),
            "customersCount": cust_count,
        })
    return {"salons": results}


@router.post("/admin/salons/{salon_id}/mark-paid", tags=["MasterAdmin"])
def admin_mark_salon_paid(
    salon_id: str,
    payload: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(require_master_admin),
    db: Session = Depends(get_db)
):
    salon = db.query(SalonModel).filter(SalonModel.id == salon_id).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon not found")
    plan = normalize_plan_id(payload.get("plan") or salon.subscription_plan or "growth")
    salon.subscription_status = "active"
    salon.subscription_plan = plan
    salon.trial_ends_at = None
    db.commit()
    db.refresh(salon)
    return {"success": True, "salon": salon.to_dict()}


@router.post("/admin/salons/{salon_id}/set-entitlements", tags=["MasterAdmin"])
def admin_set_salon_entitlements(
    salon_id: str,
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_master_admin),
    db: Session = Depends(get_db),
):
    """Master Admin endpoint to assign combined package tier, add-ons, and feature overrides."""
    salon = db.query(SalonModel).filter(SalonModel.id == salon_id).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon not found")

    if "plan" in payload and payload["plan"] is not None:
        raw_plan = str(payload["plan"]).strip().lower()
        if raw_plan in ("free_trial", "trial"):
            salon.subscription_plan = "free_trial"
        else:
            salon.subscription_plan = normalize_plan_id(raw_plan)
            salon.subscription_status = "active"
            salon.trial_ends_at = None

    if "addons" in payload and isinstance(payload["addons"], list):
        clean_addons = [str(a).strip() for a in payload["addons"] if str(a).strip() in ADDONS]
        salon.addons_json = json.dumps(sorted(set(clean_addons)))

    if "featureOverrides" in payload and isinstance(payload["featureOverrides"], dict):
        clean_overrides = {
            str(k).strip(): bool(v)
            for k, v in payload["featureOverrides"].items()
            if isinstance(v, bool)
        }
        salon.feature_overrides_json = json.dumps(clean_overrides)

    db.commit()
    db.refresh(salon)
    return {"success": True, "salon": salon.to_dict()}


@router.post("/admin/salons/{salon_id}/set-status", tags=["MasterAdmin"])
def admin_set_salon_status(
    salon_id: str,
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_master_admin),
    db: Session = Depends(get_db)
):
    """Master Admin manual override to activate Starter/Growth/Enterprise, extend trials, or suspend non-paying salons."""
    salon = db.query(SalonModel).filter(SalonModel.id == salon_id).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon not found")

    next_status = str(payload.get("status") or "").strip().lower()
    if next_status not in ("active", "trial", "expired", "suspended"):
        raise HTTPException(status_code=400, detail="Status must be active, trial, expired, or suspended.")

    salon.subscription_status = next_status
    if next_status == "active":
        plan = normalize_plan_id(payload.get("plan") or salon.subscription_plan or "growth")
        salon.subscription_plan = plan
        salon.trial_ends_at = None
    elif next_status == "trial":
        trial_days = max(1, min(90, int(payload.get("trialDays") or 7)))
        salon.subscription_plan = "free_trial"
        salon.trial_started_at = salon.trial_started_at or datetime.utcnow()
        salon.trial_ends_at = datetime.utcnow() + timedelta(days=trial_days)

    db.commit()
    db.refresh(salon)
    return {"success": True, "salon": salon.to_dict()}

