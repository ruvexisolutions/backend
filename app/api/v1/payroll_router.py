"""Staff Payroll, Muster Attendance Roll, Commissions & Payout Settlement API (/api/v1/payroll/*)."""

import calendar
from datetime import datetime, timedelta
from decimal import Decimal
import json
import re
from typing import Any, Dict, List, Optional, Tuple
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.v1.router import (
    assert_record_branch_access,
    filter_branch_scoped_records,
    quantize_money,
    require_operational_manager,
    require_trial_or_active_subscription,
    resolve_authorized_branch_id,
    resolve_linked_staff_record,
    resolve_user_branch_id,
    to_decimal,
)
from app.core.database import get_db
from app.core.models import (
    ExpenseModel,
    InvoiceModel,
    SalonModel,
    StaffAttendanceLogModel,
    StaffModel,
    StaffPayoutModel,
    UserModel,
)

payroll_router = APIRouter(prefix="/api/v1/payroll", tags=["Payroll"])


def _ist_now() -> datetime:
    return datetime.utcnow() + timedelta(hours=5, minutes=30)


def _parse_month_bounds(month_str: Optional[str]) -> Tuple[str, str, str, int]:
    now = _ist_now()
    clean = (month_str or "").strip()
    if not clean:
        cur_m = now.strftime("%Y-%m")
        days_in_month = calendar.monthrange(now.year, now.month)[1]
        return (
            cur_m,
            f"{now.year:04d}-{now.month:02d}-01",
            f"{now.year:04d}-{now.month:02d}-{days_in_month:02d}",
            days_in_month,
        )
    if re.match(r"^\d{4}-\d{2}$", clean):
        year, mon = int(clean[:4]), int(clean[5:7])
        if 1 <= mon <= 12:
            days_in_month = calendar.monthrange(year, mon)[1]
            return (
                clean,
                f"{year:04d}-{mon:02d}-01",
                f"{year:04d}-{mon:02d}-{days_in_month:02d}",
                days_in_month,
            )
    raise HTTPException(status_code=400, detail="month / periodMonth must be formatted as YYYY-MM.")


def _invoice_date_iso(inv: InvoiceModel) -> str:
    raw = ""
    if inv.paid_at:
        raw = inv.paid_at.isoformat()
    elif inv.created_at:
        raw = str(inv.created_at)
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", raw)
    return m.group(1) if m else ""


def _compute_staff_monthly_earnings(
    db: Session,
    salon_id: str,
    staff_members: List[StaffModel],
    period_start: str,
    period_end: str,
    branch_id: Optional[str],
) -> Dict[str, Dict[str, Any]]:
    inv_q = db.query(InvoiceModel).filter(
        InvoiceModel.salon_id == salon_id,
        InvoiceModel.status.in_(["paid", "partially_refunded"]),
    ).all()
    if branch_id:
        inv_q = filter_branch_scoped_records(inv_q, branch_id)

    staff_by_id = {s.id: s for s in staff_members}
    staff_by_name = {(s.name or "").strip().lower(): s.id for s in staff_members if s.name}

    metrics: Dict[str, Dict[str, Any]] = {
        s.id: {"revenue": Decimal("0.00"), "servicesCount": 0, "tips": Decimal("0.00")}
        for s in staff_members
    }

    for inv in inv_q:
        d_iso = _invoice_date_iso(inv)
        if not d_iso or d_iso < period_start or d_iso > period_end:
            continue
        subtotal_dec = to_decimal(inv.subtotal, "0.00")
        grand_dec = to_decimal(inv.grand_total, "0.00")
        refund_dec = to_decimal(inv.refund_amount, "0.00")
        tip_dec = max(Decimal("0.00"), to_decimal(inv.tip_amount, "0.00"))
        net_paid = max(Decimal("0.00"), grand_dec - tip_dec - refund_dec)
        net_scale = (net_paid / subtotal_dec) if subtotal_dec > Decimal("0.00") else Decimal("1.00")

        try:
            items = json.loads(inv.items_json) if inv.items_json else []
        except Exception:
            items = []

        if not items:
            sid = inv.staff_id if inv.staff_id in staff_by_id else staff_by_name.get((inv.staff_name or "").strip().lower(), "")
            if sid and sid in metrics:
                metrics[sid]["revenue"] += net_paid
                metrics[sid]["servicesCount"] += 1
                metrics[sid]["tips"] += tip_dec
            continue

        inv_attributed_sids: List[str] = []
        for itm in items:
            if not isinstance(itm, dict):
                continue
            qty = max(1, int(itm.get("quantity") or 1))
            price_dec = to_decimal(itm.get("price") or itm.get("unitPrice"), "0.00")
            line_rev = price_dec * Decimal(qty) * net_scale
            line_type = str(itm.get("type") or "service").strip().lower()
            if line_type == "membership":
                continue
            is_svc = line_type != "product"

            raw_list = itm.get("staffList")
            if isinstance(raw_list, list) and len(raw_list) > 0:
                valid = [e for e in raw_list if isinstance(e, dict)]
                share = line_rev / Decimal(max(1, len(valid)))
                for e in valid:
                    eid = str(e.get("staffId") or "").strip()
                    ename = str(e.get("staffName") or "").strip().lower()
                    target_sid = eid if eid in staff_by_id else staff_by_name.get(ename, "")
                    if target_sid and target_sid in metrics:
                        metrics[target_sid]["revenue"] += share
                        if is_svc:
                            metrics[target_sid]["servicesCount"] += qty
                        inv_attributed_sids.append(target_sid)
                continue

            eid = str(itm.get("staffId") or "").strip() or str(inv.staff_id or "").strip()
            ename = str(itm.get("staffName") or "").strip().lower() or str(inv.staff_name or "").strip().lower()
            target_sid = eid if eid in staff_by_id else staff_by_name.get(ename, "")
            if target_sid and target_sid in metrics:
                metrics[target_sid]["revenue"] += line_rev
                if is_svc:
                    metrics[target_sid]["servicesCount"] += qty
                inv_attributed_sids.append(target_sid)

        if tip_dec > Decimal("0.00"):
            unique_sids = list(dict.fromkeys(inv_attributed_sids))
            if unique_sids:
                tip_share = tip_dec / Decimal(len(unique_sids))
                for tsid in unique_sids:
                    metrics[tsid]["tips"] += tip_share

    return metrics


def _build_payroll_summary_rows(
    db: Session,
    salon_id: str,
    staff_members: List[StaffModel],
    period_month: str,
    period_start: str,
    period_end: str,
    days_in_month: int,
    branch_id: Optional[str],
) -> List[Dict[str, Any]]:
    earnings_map = _compute_staff_monthly_earnings(
        db, salon_id, staff_members, period_start, period_end, branch_id
    )
    att_rows = (
        db.query(StaffAttendanceLogModel)
        .filter(
            StaffAttendanceLogModel.salon_id == salon_id,
            StaffAttendanceLogModel.work_date >= period_start,
            StaffAttendanceLogModel.work_date <= period_end,
        )
        .all()
    )
    if branch_id:
        att_rows = filter_branch_scoped_records(att_rows, branch_id)
    att_by_staff: Dict[str, List[StaffAttendanceLogModel]] = {}
    for a in att_rows:
        att_by_staff.setdefault(a.staff_id, []).append(a)

    payout_rows = (
        db.query(StaffPayoutModel)
        .filter(
            StaffPayoutModel.salon_id == salon_id,
            StaffPayoutModel.period_month == period_month,
        )
        .order_by(StaffPayoutModel.created_at.desc())
        .all()
    )
    if branch_id:
        payout_rows = filter_branch_scoped_records(payout_rows, branch_id)
    payouts_by_staff: Dict[str, List[StaffPayoutModel]] = {}
    for p in payout_rows:
        payouts_by_staff.setdefault(p.staff_id, []).append(p)

    # Load linked user system roles (email first, phone tail-10 fallback)
    users = db.query(UserModel).filter(UserModel.salon_id == salon_id).all()
    role_by_email = {(u.email or "").strip().lower(): (u.role or "SALON_RECEPTIONIST").upper() for u in users if u.email}
    role_by_phone: Dict[str, str] = {}
    for u in users:
        digits = "".join(c for c in (u.phone or "") if c.isdigit())
        if len(digits) >= 10:
            role_by_phone[digits[-10:]] = (u.role or "SALON_RECEPTIONIST").upper()

    summary: List[Dict[str, Any]] = []
    for st in staff_members:
        st_logs = att_by_staff.get(st.id, [])
        present_days = sum(1.0 for l in st_logs if l.status == "present")
        half_days = sum(1.0 for l in st_logs if l.status == "half_day")
        leaves = sum(1.0 for l in st_logs if l.status == "leave")
        absents = sum(1.0 for l in st_logs if l.status == "absent")
        effective_days = present_days + (half_days * 0.5)

        m_data = earnings_map.get(st.id, {"revenue": Decimal("0.00"), "servicesCount": 0, "tips": Decimal("0.00")})
        rev_dec = quantize_money(m_data["revenue"])
        tips_dec = quantize_money(m_data["tips"])
        comm_rate_dec = to_decimal(st.commission_rate, "15.00")
        salary_type = (st.salary_type or "commission_only").strip().lower()
        base_salary_dec = quantize_money(to_decimal(st.base_salary, "0.00"))

        pay_cycle = (st.pay_cycle or "monthly").strip().lower()
        effective_base_dec = base_salary_dec
        if pay_cycle == "weekly" and days_in_month > 0:
            effective_base_dec = quantize_money(base_salary_dec * Decimal(days_in_month) / Decimal("7"))

        if salary_type == "fixed_salary":
            comm_dec = Decimal("0.00")
            base_earned_dec = effective_base_dec
        elif salary_type == "base_plus_commission":
            comm_dec = quantize_money((rev_dec * comm_rate_dec) / Decimal("100.00"))
            base_earned_dec = effective_base_dec
        else:
            # commission_only (default)
            comm_dec = quantize_money((rev_dec * comm_rate_dec) / Decimal("100.00"))
            base_earned_dec = Decimal("0.00")

        # Prorate fixed/base salary when absents OR half-days are recorded
        if base_earned_dec > Decimal("0.00") and (absents > 0 or half_days > 0) and days_in_month > 0:
            payable_days = max(0.0, float(days_in_month) - absents - (half_days * 0.5))
            base_earned_dec = quantize_money((base_earned_dec * Decimal(str(payable_days))) / Decimal(days_in_month))

        st_payouts = payouts_by_staff.get(st.id, [])
        active_payouts = [p for p in st_payouts if (p.status or "").lower() not in ("draft", "cancelled")]
        bonus_dec = sum((to_decimal(p.bonus_amount, "0.00") for p in active_payouts), Decimal("0.00"))
        deduction_dec = sum((to_decimal(p.deduction_amount, "0.00") for p in active_payouts), Decimal("0.00"))
        advance_dec = sum((to_decimal(p.advance_amount, "0.00") for p in active_payouts), Decimal("0.00"))
        paid_dec = sum((to_decimal(p.paid_amount, "0.00") for p in st_payouts if (p.status or "").lower() == "paid"), Decimal("0.00"))

        gross_earned_dec = quantize_money(base_earned_dec + comm_dec + tips_dec + bonus_dec)
        net_payable_dec = max(Decimal("0.00"), quantize_money(gross_earned_dec - deduction_dec - advance_dec))
        balance_due_dec = max(Decimal("0.00"), quantize_money(net_payable_dec - paid_dec))

        payout_status = "settled" if balance_due_dec <= Decimal("0.00") and (paid_dec > Decimal("0.00") or net_payable_dec == Decimal("0.00")) else (
            "partial" if paid_dec > Decimal("0.00") else "pending"
        )

        st_email = (st.email or "").strip().lower()
        st_digits = "".join(c for c in (st.phone or "") if c.isdigit())
        linked_role = role_by_email.get(st_email, "") or (role_by_phone.get(st_digits[-10:], "") if len(st_digits) >= 10 else "")
        summary.append({
            "staffId": st.id,
            "staffName": st.name,
            "role": st.role,
            "systemRole": linked_role,
            "branchId": st.branch_id or "",
            "periodMonth": period_month,
            "salaryType": salary_type,
            "baseSalary": float(base_salary_dec),
            "payCycle": st.pay_cycle or "monthly",
            "payoutUpi": st.payout_upi or "",
            "daysPresent": present_days,
            "halfDays": half_days,
            "leaves": leaves,
            "absents": absents,
            "effectiveWorkDays": effective_days,
            "servicesCount": int(m_data["servicesCount"]),
            "salesRevenue": float(rev_dec),
            "commissionRate": float(comm_rate_dec),
            "commissionEarned": float(comm_dec),
            "baseSalaryEarned": float(base_earned_dec),
            "tipsEarned": float(tips_dec),
            "bonusTotal": float(quantize_money(bonus_dec)),
            "deductionTotal": float(quantize_money(deduction_dec)),
            "advanceTotal": float(quantize_money(advance_dec)),
            "grossEarned": float(gross_earned_dec),
            "netPayable": float(net_payable_dec),
            "paidAmount": float(quantize_money(paid_dec)),
            "balanceDue": float(balance_due_dec),
            "payoutStatus": payout_status,
            "payouts": [p.to_dict() for p in st_payouts],
        })
    summary.sort(key=lambda r: r["grossEarned"], reverse=True)
    return summary


@payroll_router.get("/summary")
def get_payroll_summary(
    month: Optional[str] = Query(default=None),
    branch_id: Optional[str] = Query(default=None),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    user, salon = context
    eff_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    period_month, period_start, period_end, days_in_month = _parse_month_bounds(month)

    staff_q = db.query(StaffModel).filter(StaffModel.salon_id == salon.id).all()
    if eff_branch_id:
        staff_q = filter_branch_scoped_records(staff_q, eff_branch_id)

    rows = _build_payroll_summary_rows(
        db, salon.id, staff_q, period_month, period_start, period_end, days_in_month, eff_branch_id
    )
    return {
        "periodMonth": period_month,
        "periodStart": period_start,
        "periodEnd": period_end,
        "totals": {
            "totalGrossEarned": round(sum(r["grossEarned"] for r in rows), 2),
            "totalNetPayable": round(sum(r["netPayable"] for r in rows), 2),
            "totalPaid": round(sum(r["paidAmount"] for r in rows), 2),
            "totalBalanceDue": round(sum(r["balanceDue"] for r in rows), 2),
            "totalSalesRevenue": round(sum(r["salesRevenue"] for r in rows), 2),
            "totalCommission": round(sum(r["commissionEarned"] for r in rows), 2),
        },
        "staffPayroll": rows,
    }


@payroll_router.get("/my-summary")
def get_my_payroll_summary(
    month: Optional[str] = Query(default=None),
    context: tuple[UserModel, SalonModel] = Depends(require_trial_or_active_subscription),
    db: Session = Depends(get_db),
):
    """Allows a logged-in staff member to inspect strictly their own payroll/earnings summary."""
    user, salon = context
    eff_branch_id = resolve_user_branch_id(user, salon.id, db)
    period_month, period_start, period_end, days_in_month = _parse_month_bounds(month)
    linked_st = resolve_linked_staff_record(db, user, salon.id, branch_id=eff_branch_id)
    if not linked_st:
        return {
            "periodMonth": period_month,
            "periodStart": period_start,
            "periodEnd": period_end,
            "totals": {
                "totalGrossEarned": 0.0,
                "totalNetPayable": 0.0,
                "totalPaid": 0.0,
                "totalBalanceDue": 0.0,
                "totalSalesRevenue": 0.0,
                "totalCommission": 0.0,
            },
            "staffPayroll": [],
        }
    rows = _build_payroll_summary_rows(
        db, salon.id, [linked_st], period_month, period_start, period_end, days_in_month, eff_branch_id
    )
    return {
        "periodMonth": period_month,
        "periodStart": period_start,
        "periodEnd": period_end,
        "totals": {
            "totalGrossEarned": round(sum(r["grossEarned"] for r in rows), 2),
            "totalNetPayable": round(sum(r["netPayable"] for r in rows), 2),
            "totalPaid": round(sum(r["paidAmount"] for r in rows), 2),
            "totalBalanceDue": round(sum(r["balanceDue"] for r in rows), 2),
            "totalSalesRevenue": round(sum(r["salesRevenue"] for r in rows), 2),
            "totalCommission": round(sum(r["commissionEarned"] for r in rows), 2),
        },
        "staffPayroll": rows,
    }


@payroll_router.get("/attendance")
def list_staff_attendance(
    month: Optional[str] = Query(default=None),
    staff_id: Optional[str] = Query(default=None),
    branch_id: Optional[str] = Query(default=None),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    user, salon = context
    eff_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    period_month, period_start, period_end, _ = _parse_month_bounds(month)
    q = db.query(StaffAttendanceLogModel).filter(
        StaffAttendanceLogModel.salon_id == salon.id,
        StaffAttendanceLogModel.work_date >= period_start,
        StaffAttendanceLogModel.work_date <= period_end,
    )
    if staff_id:
        q = q.filter(StaffAttendanceLogModel.staff_id == staff_id)
    rows = q.order_by(StaffAttendanceLogModel.work_date.desc()).all()
    if eff_branch_id:
        rows = filter_branch_scoped_records(rows, eff_branch_id)
    return {"periodMonth": period_month, "logs": [r.to_dict() for r in rows]}


@payroll_router.post("/attendance")
def upsert_staff_attendance(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    user, salon = context
    staff_id = str(payload.get("staffId") or "").strip()
    if not staff_id:
        raise HTTPException(status_code=400, detail="staffId is required.")

    st = db.query(StaffModel).filter(StaffModel.id == staff_id, StaffModel.salon_id == salon.id).first()
    if not st:
        raise HTTPException(status_code=404, detail="Staff member not found.")
    assert_record_branch_access(user, salon.id, st.branch_id, db)

    work_date = str(payload.get("workDate") or _ist_now().strftime("%Y-%m-%d")).strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", work_date):
        raise HTTPException(status_code=400, detail="workDate must be YYYY-MM-DD.")
    try:
        datetime.strptime(work_date, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="workDate is not a valid calendar date.")

    att_status = str(payload.get("status") or "present").strip().lower()
    if att_status not in ("present", "half_day", "absent", "leave", "holiday"):
        raise HTTPException(status_code=400, detail="Invalid attendance status.")

    raw_hours = payload.get("hoursWorked")
    default_hours = 8.0 if att_status == "present" else (4.0 if att_status == "half_day" else 0.0)
    hours_worked = float(default_hours if raw_hours is None or str(raw_hours).strip() == "" else raw_hours)
    if hours_worked < 0 or hours_worked > 24:
        raise HTTPException(status_code=400, detail="hoursWorked must be between 0 and 24.")

    row = (
        db.query(StaffAttendanceLogModel)
        .filter(
            StaffAttendanceLogModel.salon_id == salon.id,
            StaffAttendanceLogModel.staff_id == st.id,
            StaffAttendanceLogModel.work_date == work_date,
        )
        .first()
    )
    if not row:
        row = StaffAttendanceLogModel(
            id=f"att_{uuid.uuid4().hex[:14]}",
            salon_id=salon.id,
            branch_id=st.branch_id or "",
            staff_id=st.id,
            staff_name=st.name,
            work_date=work_date,
            status=att_status,
            clock_in_at=str(payload.get("clockInAt") or "").strip(),
            clock_out_at=str(payload.get("clockOutAt") or "").strip(),
            hours_worked=hours_worked,
            notes=str(payload.get("notes") or "").strip(),
            marked_by_user_id=user.id,
            created_at=datetime.utcnow(),
        )
        db.add(row)
    else:
        row.status = att_status
        if "clockInAt" in payload:
            row.clock_in_at = str(payload["clockInAt"] or "").strip()
        if "clockOutAt" in payload:
            row.clock_out_at = str(payload["clockOutAt"] or "").strip()
        row.hours_worked = hours_worked
        if "notes" in payload:
            row.notes = str(payload["notes"] or "").strip()
        row.marked_by_user_id = user.id

    db.commit()
    db.refresh(row)
    return row.to_dict()


@payroll_router.get("/payouts")
def list_staff_payouts(
    month: Optional[str] = Query(default=None),
    staff_id: Optional[str] = Query(default=None),
    branch_id: Optional[str] = Query(default=None),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    user, salon = context
    eff_branch_id = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    q = db.query(StaffPayoutModel).filter(StaffPayoutModel.salon_id == salon.id)
    if month:
        period_month, _, _, _ = _parse_month_bounds(month)
        q = q.filter(StaffPayoutModel.period_month == period_month)
    if staff_id:
        q = q.filter(StaffPayoutModel.staff_id == staff_id)
    rows = q.order_by(StaffPayoutModel.created_at.desc()).all()
    if eff_branch_id:
        rows = filter_branch_scoped_records(rows, eff_branch_id)
    return [r.to_dict() for r in rows]


@payroll_router.post("/payouts")
def create_staff_payout(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    user, salon = context
    staff_id = str(payload.get("staffId") or "").strip()
    if not staff_id:
        raise HTTPException(status_code=400, detail="staffId is required.")

    st = db.query(StaffModel).filter(StaffModel.id == staff_id, StaffModel.salon_id == salon.id).first()
    if not st:
        raise HTTPException(status_code=404, detail="Staff member not found.")
    assert_record_branch_access(user, salon.id, st.branch_id, db)

    period_month, period_start, period_end, days_in_month = _parse_month_bounds(payload.get("periodMonth"))
    summary_list = _build_payroll_summary_rows(
        db, salon.id, [st], period_month, period_start, period_end, days_in_month, st.branch_id or None
    )
    snap = summary_list[0]

    bonus_dec = quantize_money(to_decimal(payload.get("bonusAmount"), "0.00"))
    deduction_dec = quantize_money(to_decimal(payload.get("deductionAmount"), "0.00"))
    advance_dec = quantize_money(to_decimal(payload.get("advanceAmount"), "0.00"))
    if bonus_dec < Decimal("0") or deduction_dec < Decimal("0") or advance_dec < Decimal("0"):
        raise HTTPException(status_code=400, detail="Bonus, deduction, and advance amounts cannot be negative.")

    default_due_dec = max(
        Decimal("0.00"),
        quantize_money(
            to_decimal(snap["balanceDue"], "0.00") + bonus_dec - deduction_dec - advance_dec
        ),
    )
    paid_dec = quantize_money(
        to_decimal(payload.get("paidAmount") if payload.get("paidAmount") is not None else default_due_dec, "0.00")
    )
    if paid_dec < Decimal("0"):
        raise HTTPException(status_code=400, detail="Paid amount cannot be negative.")

    payout_status = str(payload.get("status") or ("paid" if paid_dec > Decimal("0") else "draft")).strip().lower()
    if payout_status not in ("draft", "approved", "paid", "cancelled"):
        raise HTTPException(status_code=400, detail="Status must be draft, approved, paid, or cancelled.")
    if payout_status == "paid" and paid_dec > default_due_dec + Decimal("0.01") and not payload.get("allowOverpayment"):
        raise HTTPException(
            status_code=400,
            detail=f"Paid amount (₹{float(paid_dec):,.2f}) exceeds remaining balance due (₹{float(default_due_dec):,.2f}).",
        )

    payment_method = str(payload.get("paymentMethod") or "Bank Transfer").strip()
    payment_ref = str(payload.get("paymentReference") or "").strip()
    notes = str(payload.get("notes") or "").strip()
    now = datetime.utcnow()

    expense_id = None
    if payout_status == "paid" and paid_dec > Decimal("0") and payload.get("recordExpense", True) is not False:
        exp = ExpenseModel(
            id=f"exp_{uuid.uuid4().hex[:12]}",
            salon_id=salon.id,
            branch_id=st.branch_id or "",
            title=f"Payroll: {st.name} ({period_month})",
            category="Staff Payroll",
            amount=float(paid_dec),
            payment_method=payment_method,
            date=_ist_now().strftime("%Y-%m-%d"),
            recorded_by_name=user.name,
            notes=notes or f"Payroll payout {period_month} ({st.role})",
            created_at=now,
        )
        db.add(exp)
        db.flush()
        expense_id = exp.id

    payout = StaffPayoutModel(
        id=f"payr_{uuid.uuid4().hex[:12]}",
        salon_id=salon.id,
        branch_id=st.branch_id or "",
        staff_id=st.id,
        staff_name=st.name,
        period_month=period_month,
        period_start=period_start,
        period_end=period_end,
        days_worked=float(snap["effectiveWorkDays"]),
        base_salary_amount=float(snap["baseSalaryEarned"]),
        sales_revenue=float(snap["salesRevenue"]),
        commission_rate=float(snap["commissionRate"]),
        commission_amount=float(snap["commissionEarned"]),
        tips_amount=float(snap["tipsEarned"]),
        bonus_amount=float(bonus_dec),
        deduction_amount=float(deduction_dec),
        advance_amount=float(advance_dec),
        net_payable=float(default_due_dec),
        paid_amount=float(paid_dec) if payout_status == "paid" else 0.0,
        status=payout_status,
        payment_method=payment_method,
        payment_reference=payment_ref,
        paid_at=now if payout_status == "paid" else None,
        expense_id=expense_id,
        notes=notes,
        created_by_user_id=user.id,
        created_by_name=user.name,
        created_at=now,
    )
    db.add(payout)
    db.commit()
    db.refresh(payout)
    return payout.to_dict()


@payroll_router.put("/payouts/{payout_id}")
def update_staff_payout(
    payout_id: str,
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(require_operational_manager),
    db: Session = Depends(get_db),
):
    user, salon = context
    payout = (
        db.query(StaffPayoutModel)
        .filter(StaffPayoutModel.id == payout_id, StaffPayoutModel.salon_id == salon.id)
        .first()
    )
    if not payout:
        raise HTTPException(status_code=404, detail="Payroll payout not found.")
    assert_record_branch_access(user, salon.id, payout.branch_id, db)

    if "bonusAmount" in payload:
        val = quantize_money(to_decimal(payload["bonusAmount"], "0.00"))
        if val < Decimal("0"):
            raise HTTPException(status_code=400, detail="Bonus cannot be negative.")
        payout.bonus_amount = float(val)
    if "deductionAmount" in payload:
        val = quantize_money(to_decimal(payload["deductionAmount"], "0.00"))
        if val < Decimal("0"):
            raise HTTPException(status_code=400, detail="Deduction cannot be negative.")
        payout.deduction_amount = float(val)
    if "advanceAmount" in payload:
        val = quantize_money(to_decimal(payload["advanceAmount"], "0.00"))
        if val < Decimal("0"):
            raise HTTPException(status_code=400, detail="Advance cannot be negative.")
        payout.advance_amount = float(val)
    if "paidAmount" in payload:
        val = quantize_money(to_decimal(payload["paidAmount"], "0.00"))
        if val < Decimal("0"):
            raise HTTPException(status_code=400, detail="Paid amount cannot be negative.")
        payout.paid_amount = float(val)
    if "paymentMethod" in payload and payload["paymentMethod"]:
        payout.payment_method = str(payload["paymentMethod"]).strip()
    if "paymentReference" in payload:
        payout.payment_reference = str(payload["paymentReference"] or "").strip()
    if "notes" in payload:
        payout.notes = str(payload["notes"] or "").strip()

    payout.net_payable = max(
        0.0,
        float(
            quantize_money(
                to_decimal(payout.base_salary_amount, "0.00")
                + to_decimal(payout.commission_amount, "0.00")
                + to_decimal(payout.tips_amount, "0.00")
                + to_decimal(payout.bonus_amount, "0.00")
                - to_decimal(payout.deduction_amount, "0.00")
                - to_decimal(payout.advance_amount, "0.00")
            )
        ),
    )

    next_status = str(payload.get("status") or payout.status).strip().lower()
    if next_status not in ("draft", "approved", "paid", "cancelled"):
        raise HTTPException(status_code=400, detail="Invalid payout status.")

    if next_status == "cancelled":
        if payout.expense_id:
            linked_exp = db.query(ExpenseModel).filter(
                ExpenseModel.id == payout.expense_id,
                ExpenseModel.salon_id == salon.id,
            ).first()
            if linked_exp:
                db.delete(linked_exp)
            payout.expense_id = None
        payout.paid_amount = 0.0
    elif next_status == "paid":
        if payout.status != "paid":
            if float(payout.paid_amount or 0.0) <= 0:
                payout.paid_amount = float(payout.net_payable or 0.0)
            payout.paid_at = datetime.utcnow()
        if payout.expense_id:
            linked_exp = db.query(ExpenseModel).filter(
                ExpenseModel.id == payout.expense_id,
                ExpenseModel.salon_id == salon.id,
            ).first()
            if linked_exp:
                linked_exp.amount = float(payout.paid_amount)
                linked_exp.payment_method = payout.payment_method or linked_exp.payment_method
                linked_exp.notes = payout.notes or linked_exp.notes
        elif float(payout.paid_amount or 0.0) > 0 and payload.get("recordExpense", True) is not False:
            exp = ExpenseModel(
                id=f"exp_{uuid.uuid4().hex[:12]}",
                salon_id=salon.id,
                branch_id=payout.branch_id or "",
                title=f"Payroll: {payout.staff_name} ({payout.period_month})",
                category="Staff Payroll",
                amount=float(payout.paid_amount),
                payment_method=payout.payment_method or "Bank Transfer",
                date=_ist_now().strftime("%Y-%m-%d"),
                recorded_by_name=user.name,
                notes=payout.notes or f"Payroll payout {payout.period_month}",
                created_at=datetime.utcnow(),
            )
            db.add(exp)
            db.flush()
            payout.expense_id = exp.id
    elif payout.expense_id:
        # Moving back from paid to draft/approved removes linked paid expense
        linked_exp = db.query(ExpenseModel).filter(
            ExpenseModel.id == payout.expense_id,
            ExpenseModel.salon_id == salon.id,
        ).first()
        if linked_exp:
            db.delete(linked_exp)
        payout.expense_id = None
        payout.paid_amount = 0.0
    payout.status = next_status

    db.commit()
    db.refresh(payout)
    return payout.to_dict()
