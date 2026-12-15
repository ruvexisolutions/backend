"""Deterministic, Decimal-safe S2-02 Business Insights calculations."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.customer_filters import filter_out_staff_customers
from app.core.models import (
    AppointmentModel,
    BranchModel,
    CustomerModel,
    InvoiceModel,
    PaymentModel,
    RefundModel,
    SalonModel,
    UserModel,
)
from app.services.insights.periods import ReportingPeriod


_TWO_PLACES = Decimal("0.01")
_PAID_STATUSES = {"paid", "partially_refunded", "refunded"}


def _dec(val: Any) -> Decimal:
    try:
        return Decimal(str(val if val is not None else 0))
    except Exception:
        return Decimal("0")


def _q2(val: Decimal) -> float:
    return float(val.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP))


def _pct_change(curr: Decimal, prev: Decimal) -> Optional[float]:
    if prev == Decimal("0"):
        return None
    pct = ((curr - prev) / prev) * Decimal("100")
    return _q2(pct)


def _parse_dt(raw: Any, tz_name: str) -> Optional[datetime]:
    """Parses datetime or ISO/date string into naive UTC datetime."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        if raw.tzinfo is not None:
            return raw.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
        return raw
    s = str(raw).strip().replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s[:26], fmt)
            if fmt == "%Y-%m-%d":
                # Treat date-only strings as salon-local midnight
                local_dt = dt.replace(tzinfo=ZoneInfo(tz_name))
                return local_dt.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
            return dt
        except Exception:
            continue
    return None


def _local_date_str(dt_utc: Optional[datetime], tz_name: str) -> Optional[str]:
    if dt_utc is None:
        return None
    tz = ZoneInfo(tz_name)
    return dt_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz).strftime("%Y-%m-%d")


def _in_range(dt_utc: Optional[datetime], start_utc: datetime, end_utc: datetime) -> bool:
    return dt_utc is not None and start_utc <= dt_utc < end_utc


def compute_business_insights_data(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    period: ReportingPeriod,
    requested_branch_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Computes all deterministic business metrics for an authorized owner/manager.
    Enforces S1-03 branch isolation and S1-04 financial accounting semantics.
    """
    from app.api.v1.router import (
        filter_branch_scoped_records,
        is_manager_or_admin,
        resolve_authorized_branch_id,
        resolve_user_branch_id,
    )

    if not is_manager_or_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: Business Insights are available only to salon owners and managers.",
        )

    effective_branch_id = resolve_authorized_branch_id(user, salon.id, requested_branch_id, db)
    user_assigned_branch = resolve_user_branch_id(user, salon.id, db)
    is_branch_scoped_manager = bool(user_assigned_branch)

    # Load tenant-scoped records exclusively for salon.id
    all_invoices = db.query(InvoiceModel).filter(InvoiceModel.salon_id == salon.id).all()
    all_payments = db.query(PaymentModel).filter(PaymentModel.salon_id == salon.id).all()
    all_refunds = db.query(RefundModel).filter(RefundModel.salon_id == salon.id).all()
    all_appts = db.query(AppointmentModel).filter(AppointmentModel.salon_id == salon.id).all()
    all_customers = filter_out_staff_customers(
        db,
        salon.id,
        db.query(CustomerModel).filter(CustomerModel.salon_id == salon.id).all(),
    )
    all_branches = db.query(BranchModel).filter(BranchModel.salon_id == salon.id).all()

    if effective_branch_id:
        all_invoices = filter_branch_scoped_records(all_invoices, effective_branch_id)
        all_appts = filter_branch_scoped_records(all_appts, effective_branch_id)
        allowed_inv_ids = {inv.id for inv in all_invoices}
        all_payments = [p for p in all_payments if p.invoice_id in allowed_inv_ids]
        all_refunds = [r for r in all_refunds if r.invoice_id in allowed_inv_ids]

    tz_name = period.timezone_name

    # Partition paid invoices into current and previous windows using trusted payment/creation timestamp
    cur_paid_invs: List[InvoiceModel] = []
    prev_paid_invs: List[InvoiceModel] = []
    for inv in all_invoices:
        if (inv.status or "").lower() not in _PAID_STATUSES:
            continue
        inv_dt = _parse_dt(inv.paid_at or inv.created_at, tz_name)
        if _in_range(inv_dt, period.current_start_utc, period.current_end_utc):
            cur_paid_invs.append(inv)
        elif _in_range(inv_dt, period.previous_start_utc, period.previous_end_utc):
            prev_paid_invs.append(inv)

    cur_refunds = [
        r for r in all_refunds if _in_range(_parse_dt(r.created_at, tz_name), period.current_start_utc, period.current_end_utc)
    ]
    prev_refunds = [
        r for r in all_refunds if _in_range(_parse_dt(r.created_at, tz_name), period.previous_start_utc, period.previous_end_utc)
    ]

    cur_gross = sum((_dec(i.grand_total) for i in cur_paid_invs), Decimal("0"))
    prev_gross = sum((_dec(i.grand_total) for i in prev_paid_invs), Decimal("0"))

    cur_refund_total = sum((_dec(r.amount) for r in cur_refunds), Decimal("0"))
    prev_refund_total = sum((_dec(r.amount) for r in prev_refunds), Decimal("0"))

    cur_net = cur_gross - cur_refund_total
    prev_net = prev_gross - prev_refund_total

    cur_inv_count = len(cur_paid_invs)
    prev_inv_count = len(prev_paid_invs)

    cur_aov = (cur_gross / Decimal(cur_inv_count)) if cur_inv_count > 0 else Decimal("0")
    prev_aov = (prev_gross / Decimal(prev_inv_count)) if prev_inv_count > 0 else Decimal("0")

    # Payment tender distribution (prefer PaymentModel completed rows; fallback to invoice method if legacy)
    cur_inv_ids = {i.id for i in cur_paid_invs}
    cur_completed_payments = [
        p for p in all_payments if p.invoice_id in cur_inv_ids and (p.status or "").lower() == "completed"
    ]
    tender_totals: Dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    invs_with_payment_rows = {p.invoice_id for p in cur_completed_payments}
    for p in cur_completed_payments:
        method = (p.method or "OTHER").strip().upper()
        tender_totals[method] += _dec(p.amount)
    for inv in cur_paid_invs:
        if inv.id not in invs_with_payment_rows:
            method = (inv.payment_method or "OTHER").strip().upper()
            tender_totals[method] += _dec(inv.grand_total)
    payment_distribution = {k: _q2(v) for k, v in sorted(tender_totals.items()) if v > 0}

    # Daily sales & booking series across current period
    day_buckets: Dict[str, Dict[str, Any]] = {}
    start_d = datetime.strptime(period.start_date, "%Y-%m-%d")
    end_d = datetime.strptime(period.end_date, "%Y-%m-%d")
    cursor = start_d
    while cursor <= end_d:
        ds = cursor.strftime("%Y-%m-%d")
        day_buckets[ds] = {
            "date": ds,
            "gross": Decimal("0"),
            "refunds": Decimal("0"),
            "invoice_count": 0,
            "booking_count": 0,
        }
        cursor += timedelta(days=1)

    for inv in cur_paid_invs:
        ds = _local_date_str(_parse_dt(inv.paid_at or inv.created_at, tz_name), tz_name)
        if ds in day_buckets:
            day_buckets[ds]["gross"] += _dec(inv.grand_total)
            day_buckets[ds]["invoice_count"] += 1
    for ref in cur_refunds:
        ds = _local_date_str(_parse_dt(ref.created_at, tz_name), tz_name)
        if ds in day_buckets:
            day_buckets[ds]["refunds"] += _dec(ref.amount)

    # Appointments & busiest hours
    cur_appts: List[AppointmentModel] = []
    hour_counts: Counter = Counter()
    for a in all_appts:
        adt = _parse_dt(a.date or a.created_at, tz_name)
        if _in_range(adt, period.current_start_utc, period.current_end_utc):
            cur_appts.append(a)
            ds = _local_date_str(adt, tz_name)
            if ds in day_buckets:
                day_buckets[ds]["booking_count"] += 1
            if getattr(a, "time", None):
                t_str = str(a.time).strip()
                if ":" in t_str:
                    hour_part = t_str.split(":")[0].zfill(2) + ":00"
                    hour_counts[hour_part] += 1

    completed_appts = sum(1 for a in cur_appts if (a.status or "").lower() == "completed")
    cancelled_appts = sum(1 for a in cur_appts if (a.status or "").lower() in ("cancelled", "canceled", "no_show"))

    daily_series = [
        {
            "date": b["date"],
            "gross_paid_sales": _q2(b["gross"]),
            "refunds": _q2(b["refunds"]),
            "net_collected": _q2(b["gross"] - b["refunds"]),
            "invoice_count": b["invoice_count"],
            "booking_count": b["booking_count"],
        }
        for b in day_buckets.values()
    ]

    # Service performance from verified invoice line items
    def _aggregate_services(invs: List[InvoiceModel]) -> Dict[str, Dict[str, Any]]:
        agg: Dict[str, Dict[str, Any]] = {}
        for inv in invs:
            try:
                items = json.loads(inv.items_json) if inv.items_json else []
            except Exception:
                items = []
            for itm in items:
                sname = str(itm.get("name") or "Salon Service").strip()
                qty = int(itm.get("quantity") or 1)
                price = _dec(itm.get("price") or 0)
                line_rev = price * Decimal(qty)
                if sname not in agg:
                    agg[sname] = {"qty": 0, "sales": Decimal("0")}
                agg[sname]["qty"] += qty
                agg[sname]["sales"] += line_rev
        return agg

    cur_svc = _aggregate_services(cur_paid_invs)
    prev_svc = _aggregate_services(prev_paid_invs)
    all_svc_names = set(cur_svc.keys()) | set(prev_svc.keys())
    service_items: List[Dict[str, Any]] = []
    for sname in all_svc_names:
        c_qty = cur_svc.get(sname, {}).get("qty", 0)
        p_qty = prev_svc.get(sname, {}).get("qty", 0)
        c_sales = cur_svc.get(sname, {}).get("sales", Decimal("0"))
        p_sales = prev_svc.get(sname, {}).get("sales", Decimal("0"))
        service_items.append(
            {
                "service_name": sname,
                "quantity_sold": c_qty,
                "previous_quantity_sold": p_qty,
                "sales_amount": _q2(c_sales),
                "previous_sales_amount": _q2(p_sales),
                "change_percent": _pct_change(c_sales, p_sales),
            }
        )
    service_items.sort(key=lambda x: (x["sales_amount"], x["quantity_sold"]), reverse=True)
    declining_services = [
        s for s in service_items if s["previous_sales_amount"] > 0 and s["sales_amount"] < s["previous_sales_amount"]
    ]

    # Aggregate customer trends (zero PII)
    cur_new_cust = 0
    prev_new_cust = 0
    if effective_branch_id:
        scoped_customers = filter_branch_scoped_records(all_customers, effective_branch_id)
    else:
        scoped_customers = all_customers

    for c in scoped_customers:
        cdt = _parse_dt(c.created_at, tz_name)
        if _in_range(cdt, period.current_start_utc, period.current_end_utc):
            cur_new_cust += 1
        elif _in_range(cdt, period.previous_start_utc, period.previous_end_utc):
            prev_new_cust += 1

    visiting_cust_ids = {
        i.customer_id for i in cur_paid_invs if i.customer_id and i.customer_id != "cst_walkin"
    }
    cust_by_id = {c.id: c for c in scoped_customers}
    returning_cust = 0
    for cid in visiting_cust_ids:
        cobj = cust_by_id.get(cid)
        if cobj:
            cdt = _parse_dt(cobj.created_at, tz_name)
            if cdt is not None and cdt < period.current_start_utc:
                returning_cust += 1
            elif int(getattr(cobj, "visits_count", 0) or getattr(cobj, "total_visits", 0) or 0) > 1:
                returning_cust += 1

    # Authorized branch comparisons
    branch_name_map = {b.id: b.name for b in all_branches}
    branch_rows: List[Dict[str, Any]] = []
    if is_branch_scoped_manager and user_assigned_branch:
        target_branch_ids = [user_assigned_branch]
    else:
        seen_bids = {b.id for b in all_branches}
        for i in cur_paid_invs:
            if i.branch_id:
                seen_bids.add(i.branch_id)
        target_branch_ids = sorted(seen_bids)

    for bid in target_branch_ids:
        b_invs = [i for i in cur_paid_invs if (i.branch_id or "").strip() == bid]
        b_inv_ids = {i.id for i in b_invs}
        b_refs = [r for r in cur_refunds if r.invoice_id in b_inv_ids]
        b_appts = [a for a in cur_appts if (a.branch_id or "").strip() == bid]
        b_gross = sum((_dec(i.grand_total) for i in b_invs), Decimal("0"))
        b_ref = sum((_dec(r.amount) for r in b_refs), Decimal("0"))
        b_net = b_gross - b_ref
        branch_rows.append(
            {
                "branch_id": bid,
                "branch_name": branch_name_map.get(bid, bid),
                "gross_paid_sales": _q2(b_gross),
                "refunds": _q2(b_ref),
                "net_collected": _q2(b_net),
                "invoice_count": len(b_invs),
                "booking_count": len(b_appts),
            }
        )
    branch_rows.sort(key=lambda x: x["net_collected"], reverse=True)

    warnings: List[str] = [
        f"SalonModel has no per-salon timezone column; dates use configured default '{tz_name}'."
    ]
    reconciliation_discrepancy = False
    if cur_net < Decimal("0"):
        reconciliation_discrepancy = True
        warnings.append(
            f"Net collected is negative ({_q2(cur_net)}) because refunds in this period exceed gross paid sales (e.g. cross-period refund)."
        )
    tender_sum = sum(tender_totals.values(), Decimal("0"))
    if cur_inv_count > 0 and abs(tender_sum - cur_gross) > Decimal("0.01"):
        reconciliation_discrepancy = True
        warnings.append(
            f"Payment tender total ({_q2(tender_sum)}) differs from gross paid sales ({_q2(cur_gross)})."
        )
    if cur_inv_count == 0 and len(cur_appts) == 0:
        warnings.append("No paid invoices or appointments recorded in the selected period.")

    metrics = {
        "net_collected": {
            "metric_id": "net_collected",
            "label": "Net Collected",
            "value": _q2(cur_net),
            "previous_value": _q2(prev_net),
            "change_percent": _pct_change(cur_net, prev_net),
            "unit": "INR",
            "period_label": period.comparison_label,
            "definition": "Gross paid sales minus verified refunds recorded in the period.",
            "source": "invoices + refunds",
            "available": True,
        },
        "gross_paid_sales": {
            "metric_id": "gross_paid_sales",
            "label": "Gross Paid Sales",
            "value": _q2(cur_gross),
            "previous_value": _q2(prev_gross),
            "change_percent": _pct_change(cur_gross, prev_gross),
            "unit": "INR",
            "period_label": period.comparison_label,
            "definition": "Sum of grand_total across paid, partially_refunded, and refunded invoices.",
            "source": "invoices",
            "available": True,
        },
        "total_refunds": {
            "metric_id": "total_refunds",
            "label": "Refunds",
            "value": _q2(cur_refund_total),
            "previous_value": _q2(prev_refund_total),
            "change_percent": _pct_change(cur_refund_total, prev_refund_total),
            "unit": "INR",
            "period_label": period.comparison_label,
            "definition": "Sum of RefundModel amounts created during the reporting period.",
            "source": "refunds",
            "available": True,
        },
        "invoice_count": {
            "metric_id": "invoice_count",
            "label": "Paid Invoices",
            "value": float(cur_inv_count),
            "previous_value": float(prev_inv_count),
            "change_percent": _pct_change(Decimal(cur_inv_count), Decimal(prev_inv_count)),
            "unit": "count",
            "period_label": period.comparison_label,
            "definition": "Count of paid/refunded invoices in the reporting period.",
            "source": "invoices",
            "available": True,
        },
        "average_invoice_value": {
            "metric_id": "average_invoice_value",
            "label": "Avg Invoice Value",
            "value": _q2(cur_aov),
            "previous_value": _q2(prev_aov),
            "change_percent": _pct_change(cur_aov, prev_aov),
            "unit": "INR",
            "period_label": period.comparison_label,
            "definition": "Gross paid sales divided by paid invoice count.",
            "source": "invoices",
            "available": cur_inv_count > 0,
        },
        "total_bookings": {
            "metric_id": "total_bookings",
            "label": "Total Bookings",
            "value": float(len(cur_appts)),
            "previous_value": 0.0,
            "change_percent": None,
            "unit": "count",
            "period_label": f"{period.start_date}..{period.end_date}",
            "definition": "Count of appointments scheduled in the reporting period.",
            "source": "appointments",
            "available": True,
        },
    }

    return {
        "salon_id": salon.id,
        "effective_branch_id": effective_branch_id,
        "is_branch_scoped_manager": is_branch_scoped_manager,
        "period": {
            "type": period.period_type.value,
            "start_date": period.start_date,
            "end_date": period.end_date,
            "previous_start_date": period.previous_start_date,
            "previous_end_date": period.previous_end_date,
            "timezone": tz_name,
            "comparison_label": period.comparison_label,
        },
        "metrics": metrics,
        "payment_distribution": payment_distribution,
        "daily_trends": daily_series,
        "appointment_trends": {
            "total_bookings": len(cur_appts),
            "completed_appointments": completed_appts,
            "cancelled_appointments": cancelled_appts,
            "busiest_hours": [{"hour": h, "bookings": cnt} for h, cnt in hour_counts.most_common(5)],
        },
        "service_performance": {
            "top_services": service_items[:10],
            "declining_services": declining_services[:5],
        },
        "branch_comparisons": {
            "comparison_available": not is_branch_scoped_manager and len(branch_rows) > 1,
            "branches": branch_rows,
        },
        "customer_trends": {
            "new_customers": cur_new_cust,
            "returning_customers": returning_cust,
            "total_visiting_customers": len(visiting_cust_ids),
            "previous_new_customers": prev_new_cust,
        },
        "data_quality": {
            "is_complete": (not reconciliation_discrepancy) and len(warnings) <= 1,
            "warnings": warnings,
        },
        "generated_at": datetime.utcnow().isoformat() + "Z",
    }
