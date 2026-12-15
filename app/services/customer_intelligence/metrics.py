"""Deterministic, Decimal-safe S2-03 Customer Intelligence calculations.

Data-source rules (must match S2-02 definitions):
- Paid visit proxy: InvoiceModel.status IN PAID_STATUSES (not CustomerModel.total_visits)
- Net collected: gross_paid_sales − total_refunds (unclamped; refunds by RefundModel.created_at)
- CustomerModel.total_spend / total_spent: NEVER used here (denormalized, not authoritative)
- CustomerModel.last_visit_date: used only as a fallback string when no invoices available

Privacy rules:
- AllergiesModel fields (allergies, formula_notes, patch_test_status) are NEVER returned
  in AI payloads; they may appear in operational (non-AI) responses but only to managers.
- AI payloads use pseudonymous customer_id only.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.core.customer_filters import filter_out_staff_customers
from app.core.models import (
    AppointmentModel,
    CustomerModel,
    InvoiceModel,
    RefundModel,
    ServiceModel,
)
from app.services.customer_intelligence.config import (
    AT_RISK_DAYS,
    HIGH_VALUE_PERCENTILE,
    INACTIVE_DAYS,
    LOYAL_VISITS_MIN,
    MIN_INVOICES_FOR_ANALYTICS,
    NEW_CUSTOMER_DAYS,
    PAID_STATUSES,
    RECOVERED_WINDOW_DAYS,
    REGULAR_VISITS_MIN,
)
from app.services.customer_intelligence.schemas import (
    CustomerDataQualityInfo,
    CustomerOverview,
    CustomerSegment,
    CustomerSummary,
    RetentionCustomer,
    RetentionReport,
    SegmentCount,
    ServicePopularityItem,
    ValueBand,
)

_TWO_PLACES = Decimal("0.01")


# ---------------------------------------------------------------------------
# Decimal helpers (identical to S2-02)
# ---------------------------------------------------------------------------

def _dec(val: Any) -> Decimal:
    try:
        return Decimal(str(val if val is not None else 0))
    except Exception:
        return Decimal("0")


def _q2(val: Decimal) -> float:
    return float(val.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP))


def _now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_dt(raw: Any) -> Optional[datetime]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        if raw.tzinfo is not None:
            return raw.astimezone(timezone.utc).replace(tzinfo=None)
        return raw
    s = str(raw).strip().replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:26], fmt)
        except Exception:
            continue
    return None


def _recency_days(last_dt: Optional[datetime], now: datetime) -> Optional[int]:
    if last_dt is None:
        return None
    delta = (now - last_dt).days
    return max(0, delta)


# ---------------------------------------------------------------------------
# Invoice and refund helpers
# ---------------------------------------------------------------------------

def _load_refund_amounts_by_invoice(refunds: List[RefundModel]) -> Dict[str, Decimal]:
    """Return {invoice_id: total_refund_amount} aggregated by RefundModel.created_at semantics."""
    totals: Dict[str, Decimal] = defaultdict(Decimal)
    for r in refunds:
        inv_id = getattr(r, "invoice_id", None) or ""
        totals[inv_id] += _dec(r.amount)
    return dict(totals)


def _extract_service_names(items_json: Optional[str]) -> List[str]:
    try:
        items = json.loads(items_json or "[]")
        return [
            str(item.get("serviceName") or item.get("name") or "").strip()
            for item in items
            if isinstance(item, dict) and (item.get("serviceName") or item.get("name"))
        ]
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Per-customer metric computation
# ---------------------------------------------------------------------------

def compute_customer_metrics(
    customer: CustomerModel,
    paid_invoices: List[InvoiceModel],
    refunds_by_invoice: Dict[str, Decimal],
    now: datetime,
    high_value_threshold: Decimal,
    period_start: Optional[datetime] = None,
    period_end: Optional[datetime] = None,
) -> CustomerSummary:
    """
    Compute deterministic per-customer metrics.
    paid_invoices must already be filtered to this customer AND this branch/salon.
    """
    paid_count = len(paid_invoices)

    # Net collected (unclamped; Decimal-safe)
    gross = sum((_dec(inv.grand_total) for inv in paid_invoices), Decimal("0"))
    refund_total = sum(
        (refunds_by_invoice.get(inv.id, Decimal("0")) for inv in paid_invoices),
        Decimal("0"),
    )
    net = gross - refund_total  # intentionally unclamped

    # Paid visit timestamps sorted ascending
    visit_dts = sorted(
        dt
        for inv in paid_invoices
        for dt in [_parse_dt(inv.created_at)]
        if dt is not None
    )
    last_dt: Optional[datetime] = visit_dts[-1] if visit_dts else None
    previous_dt: Optional[datetime] = visit_dts[-2] if len(visit_dts) >= 2 else None

    # Recency
    recency = _recency_days(last_dt, now)

    # Top services from items_json
    service_counter: Counter = Counter()
    for inv in paid_invoices:
        for svc in _extract_service_names(inv.items_json):
            if svc:
                service_counter[svc] += 1
    top_services = [s for s, _ in service_counter.most_common(3)]

    # Segment determination
    segment = _classify_segment(
        paid_count=paid_count,
        recency=recency,
        net=net,
        high_value_threshold=high_value_threshold,
        customer=customer,
        now=now,
        last_dt=last_dt,
        previous_dt=previous_dt,
    )

    # Value band
    if net >= high_value_threshold:
        value_band = ValueBand.HIGH
    elif net >= high_value_threshold * Decimal("0.4"):
        value_band = ValueBand.MEDIUM
    else:
        value_band = ValueBand.LOW

    return CustomerSummary(
        customer_id=customer.id,
        segment=segment,
        value_band=value_band,
        paid_visit_count=paid_count,
        recency_days=recency,
        net_collected=_q2(net),
        top_services=top_services,
        last_visit_date=last_dt.strftime("%Y-%m-%d") if last_dt else None,
    )


def _classify_segment(
    paid_count: int,
    recency: Optional[int],
    net: Decimal,
    high_value_threshold: Decimal,
    customer: CustomerModel,
    now: datetime,
    last_dt: Optional[datetime],
    previous_dt: Optional[datetime] = None,
) -> CustomerSegment:
    """Priority-ordered classification — a customer gets the first matching label."""
    if paid_count == 0:
        return CustomerSegment.WALK_IN

    if recency is not None and recency >= INACTIVE_DAYS:
        return CustomerSegment.INACTIVE

    if recency is not None and recency >= AT_RISK_DAYS:
        return CustomerSegment.AT_RISK

    # Recovered: had a prior visit >= INACTIVE_DAYS before last_dt, and returned within RECOVERED_WINDOW_DAYS
    if (
        recency is not None
        and recency < RECOVERED_WINDOW_DAYS
        and last_dt is not None
        and previous_dt is not None
        and (last_dt - previous_dt).days >= INACTIVE_DAYS
    ):
        return CustomerSegment.RECOVERED

    # New customer: created within last NEW_CUSTOMER_DAYS AND ≤ 1 paid invoice
    created_dt = _parse_dt(customer.created_at)
    if created_dt and (now - created_dt).days < NEW_CUSTOMER_DAYS and paid_count <= 1:
        return CustomerSegment.NEW

    # Loyal: frequent repeat visitor (LOYAL_VISITS_MIN+ paid visits)
    if paid_count >= LOYAL_VISITS_MIN:
        return CustomerSegment.LOYAL

    # High value: net ≥ 80th-percentile threshold
    if net >= high_value_threshold and paid_count >= 1:
        return CustomerSegment.HIGH_VALUE

    if paid_count >= REGULAR_VISITS_MIN:
        return CustomerSegment.REGULAR

    # 1-2 visits, not new, not at-risk
    return CustomerSegment.REGULAR


# ---------------------------------------------------------------------------
# High-value threshold computation
# ---------------------------------------------------------------------------

def _compute_high_value_threshold(net_values: List[Decimal]) -> Decimal:
    if not net_values:
        return Decimal("1")
    sorted_vals = sorted(net_values)
    idx = int(len(sorted_vals) * HIGH_VALUE_PERCENTILE)
    idx = min(idx, len(sorted_vals) - 1)
    return sorted_vals[idx] if sorted_vals[idx] > Decimal("0") else Decimal("1")


# ---------------------------------------------------------------------------
# Main aggregation entry point
# ---------------------------------------------------------------------------

def compute_customer_intelligence_data(
    db: Session,
    salon_id: str,
    effective_branch_id: Optional[str],
    is_branch_scoped: bool,
    period_start: Optional[datetime] = None,
    period_end: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Compute all deterministic customer intelligence metrics for a salon/branch.

    Returns a dict consumed by customer_router.py and service.py.
    Privacy: returns no PII fields in the AI-facing portions.
    """
    now = _now_utc()
    warnings: List[str] = []

    # --- Load all paid invoices for this tenant (branch-filtered below) ---
    invoice_q = (
        db.query(InvoiceModel)
        .filter(InvoiceModel.salon_id == salon_id)
        .filter(InvoiceModel.status.in_(PAID_STATUSES))
        .all()
    )

    # --- Load refunds for this tenant ---
    all_inv_ids = [inv.id for inv in invoice_q]
    if all_inv_ids:
        refunds = (
            db.query(RefundModel)
            .filter(RefundModel.invoice_id.in_(all_inv_ids))
            .all()
        )
    else:
        refunds = []
    refunds_by_invoice = _load_refund_amounts_by_invoice(refunds)

    # --- Apply branch scope ---
    def _branch_match(inv: InvoiceModel) -> bool:
        if not is_branch_scoped or effective_branch_id is None:
            return True
        return (inv.branch_id or "") == effective_branch_id

    invoices = [inv for inv in invoice_q if _branch_match(inv)]

    # --- Load customers for this tenant ---
    customer_q = (
        db.query(CustomerModel)
        .filter(CustomerModel.salon_id == salon_id)
        .all()
    )

    def _cust_branch_match(c: CustomerModel) -> bool:
        if not is_branch_scoped or effective_branch_id is None:
            return True
        return (c.branch_id or "") == effective_branch_id

    customers = [c for c in customer_q if _cust_branch_match(c)]
    customers = filter_out_staff_customers(db, salon_id, customers)

    # --- Group invoices by customer_id ---
    invoices_by_customer: Dict[str, List[InvoiceModel]] = defaultdict(list)
    for inv in invoices:
        invoices_by_customer[inv.customer_id].append(inv)

    # --- Net values for all customers (for threshold) ---
    all_net_values: List[Decimal] = []
    for cust in customers:
        cust_invoices = invoices_by_customer.get(cust.id, [])
        gross = sum((_dec(inv.grand_total) for inv in cust_invoices), Decimal("0"))
        ref = sum((refunds_by_invoice.get(inv.id, Decimal("0")) for inv in cust_invoices), Decimal("0"))
        all_net_values.append(gross - ref)

    high_value_threshold = _compute_high_value_threshold(all_net_values)

    # --- Compute per-customer summaries ---
    summaries: List[CustomerSummary] = []
    for cust in customers:
        cust_invoices = invoices_by_customer.get(cust.id, [])
        summary = compute_customer_metrics(
            customer=cust,
            paid_invoices=cust_invoices,
            refunds_by_invoice=refunds_by_invoice,
            now=now,
            high_value_threshold=high_value_threshold,
            period_start=period_start,
            period_end=period_end,
        )
        summaries.append(summary)

    # --- Segment counts ---
    seg_counter: Counter = Counter(s.segment for s in summaries)
    total = len(summaries) or 1
    segments = [
        SegmentCount(
            segment=seg,
            count=seg_counter.get(seg, 0),
            percentage=round(seg_counter.get(seg, 0) * 100 / total, 2),
        )
        for seg in CustomerSegment
    ]

    # --- New / returning in period ---
    new_in_period = 0
    returning_in_period = 0
    if period_start and period_end:
        for cust in customers:
            cdt = _parse_dt(cust.created_at)
            if cdt and period_start <= cdt < period_end:
                new_in_period += 1
        # Returning: customers with ≥2 paid invoices AND at least one invoice in period
        for cust in customers:
            cust_invoices = invoices_by_customer.get(cust.id, [])
            invoices_in_period = [
                inv for inv in cust_invoices
                if period_start and _parse_dt(inv.created_at) and
                period_start <= _parse_dt(inv.created_at) < period_end
            ]
            if len(cust_invoices) >= 2 and invoices_in_period:
                returning_in_period += 1

    overview = CustomerOverview(
        total_customers=len(customers),
        total_with_paid_invoices=sum(1 for s in summaries if s.paid_visit_count >= MIN_INVOICES_FOR_ANALYTICS),
        new_customers_period=new_in_period,
        returning_customers_period=returning_in_period,
        segments=segments,
        high_value_threshold_net=_q2(high_value_threshold),
    )

    # --- Retention report ---
    at_risk_list = [
        RetentionCustomer(
            customer_id=s.customer_id,
            segment=s.segment,
            recency_days=s.recency_days or 0,
            paid_visit_count=s.paid_visit_count,
            net_collected=s.net_collected,
            top_services=s.top_services,
        )
        for s in summaries
        if s.segment == CustomerSegment.AT_RISK
    ]
    inactive_list = [
        RetentionCustomer(
            customer_id=s.customer_id,
            segment=s.segment,
            recency_days=s.recency_days or 0,
            paid_visit_count=s.paid_visit_count,
            net_collected=s.net_collected,
            top_services=s.top_services,
        )
        for s in summaries
        if s.segment == CustomerSegment.INACTIVE
    ]
    retention = RetentionReport(
        at_risk=sorted(at_risk_list, key=lambda x: x.recency_days, reverse=True)[:50],
        inactive=sorted(inactive_list, key=lambda x: x.recency_days, reverse=True)[:50],
        at_risk_count=len(at_risk_list),
        inactive_count=len(inactive_list),
    )

    # --- Service popularity (from invoice line items) ---
    service_counts: Counter = Counter()
    service_customers: Dict[str, set] = defaultdict(set)
    service_revenue: Dict[str, Decimal] = defaultdict(Decimal)
    for inv in invoices:
        for svc_name in _extract_service_names(inv.items_json):
            if svc_name:
                service_counts[svc_name] += 1
                service_customers[svc_name].add(inv.customer_id)
        # revenue from items
        try:
            items = json.loads(inv.items_json or "[]")
            for item in items:
                if isinstance(item, dict):
                    svc = str(item.get("serviceName") or item.get("name") or "").strip()
                    if svc:
                        service_revenue[svc] += _dec(item.get("price", 0)) * _dec(item.get("quantity", 1))
        except Exception:
            pass

    popular_services: List[ServicePopularityItem] = [
        ServicePopularityItem(
            service_name=svc,
            times_booked=count,
            unique_customers=len(service_customers[svc]),
            gross_revenue=_q2(service_revenue.get(svc, Decimal("0"))),
        )
        for svc, count in service_counts.most_common(20)
    ]

    # --- Anonymised AI context (privacy-safe; no PII) ---
    ai_context = _build_ai_context(summaries, overview, retention, popular_services)

    if not summaries:
        warnings.append("No customers found for this branch/salon scope.")

    return {
        "salon_id": salon_id,
        "effective_branch_id": effective_branch_id,
        "is_branch_scoped": is_branch_scoped,
        "overview": overview.model_dump(),
        "summaries": [s.model_dump() for s in summaries],
        "retention": retention.model_dump(),
        "popular_services": [p.model_dump() for p in popular_services],
        "ai_context": ai_context,
        "data_quality": CustomerDataQualityInfo(
            is_complete=len(warnings) == 0,
            warnings=warnings,
        ).model_dump(),
        "generated_at": now.isoformat() + "Z",
    }


def _build_ai_context(
    summaries: List[CustomerSummary],
    overview: CustomerOverview,
    retention: RetentionReport,
    popular_services: List[ServicePopularityItem],
) -> Dict[str, Any]:
    """
    Build a privacy-safe, anonymised AI context dict.
    NEVER includes: name, phone, email, allergies, formula_notes,
    patch_test_status, birthday, gender.
    Only pseudonymous customer_id and aggregated/anonymised metrics.
    """
    from app.services.customer_intelligence.config import AI_CUSTOMER_SAMPLE_MAX, AI_TOP_SERVICES_MAX

    seg_breakdown = {s.segment.value: s.count for s in overview.segments}

    # Anonymised per-customer rows (top 50, ordered by net_collected desc)
    top_customers = sorted(summaries, key=lambda s: s.net_collected, reverse=True)[
        :AI_CUSTOMER_SAMPLE_MAX
    ]
    anon_rows = [
        {
            "customer_id": s.customer_id,  # opaque ID; no name
            "segment": s.segment.value,
            "recency_days": s.recency_days,
            "paid_visit_count": s.paid_visit_count,
            "value_band": s.value_band.value,
            "top_services": s.top_services[:AI_TOP_SERVICES_MAX],
        }
        for s in top_customers
    ]

    return {
        "total_customers": overview.total_customers,
        "total_with_paid_visits": overview.total_with_paid_invoices,
        "segment_breakdown": seg_breakdown,
        "at_risk_count": retention.at_risk_count,
        "inactive_count": retention.inactive_count,
        "popular_services": [
            {"service_name": p.service_name, "times_booked": p.times_booked}
            for p in popular_services[:10]
        ],
        "anonymised_customer_sample": anon_rows,
    }
