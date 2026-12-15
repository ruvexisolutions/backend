"""Deterministic, S2-03-aligned audience builder & preview engine for S2-08."""

import json
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy.orm import Session

from app.core.models import (
    AppointmentModel,
    CustomerModel,
    InvoiceModel,
    SalonModel,
    ServiceModel,
)
from app.services.ai_marketing.consent import has_explicit_marketing_consent
from app.services.ai_marketing.schemas import AudienceFilterSpec
from app.services.ai_receptionist.customer_identity import normalize_phone_e164
from app.services.customer_intelligence.config import PAID_STATUSES
from app.services.customer_intelligence.metrics import (
    _classify_segment,
    _compute_high_value_threshold,
)


def _parse_iso_dt(val: Any) -> Optional[datetime]:
    if not val:
        return None
    if isinstance(val, datetime):
        return val.replace(tzinfo=None)
    raw = str(val).strip()
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=None)
    except Exception:
        try:
            return datetime.strptime(raw[:10], "%Y-%m-%d")
        except Exception:
            return None


def _birthday_matches(bday_str: Optional[str], within_days: int, today: date) -> bool:
    if not bday_str:
        return False
    raw = bday_str.strip()
    m_d: Optional[Tuple[int, int]] = None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%m-%d", "%d/%m"):
        try:
            parsed = datetime.strptime(raw[:10], fmt)
            m_d = (parsed.month, parsed.day)
            break
        except Exception:
            continue
    if not m_d:
        return False
    for offset in range(within_days + 1):
        d = today + timedelta(days=offset)
        if (d.month, d.day) == m_d:
            return True
    return False


def build_deterministic_audience(
    db: Session,
    *,
    salon: SalonModel,
    spec: AudienceFilterSpec,
    authorized_branch_id: Optional[str] = None,
    frequency_check_fn=None,
) -> Dict[str, Any]:
    """
    Deterministically computes matching, consented, eligible, and suppressed customers.
    Never sends raw customer PII to AI; returns anonymized summary alongside eligible IDs.
    """
    now = datetime.utcnow()
    today = now.date()
    effective_branch = authorized_branch_id or spec.branch_id

    from app.core.customer_filters import filter_out_staff_customers

    cust_q = db.query(CustomerModel).filter(CustomerModel.salon_id == salon.id)
    if effective_branch:
        cust_q = cust_q.filter(CustomerModel.branch_id == effective_branch)
    customers = filter_out_staff_customers(db, salon.id, cust_q.all())

    inv_q = db.query(InvoiceModel).filter(InvoiceModel.salon_id == salon.id)
    if effective_branch:
        inv_q = inv_q.filter(InvoiceModel.branch_id == effective_branch)
    invoices = inv_q.all()

    appt_q = db.query(AppointmentModel).filter(AppointmentModel.salon_id == salon.id)
    if effective_branch:
        appt_q = appt_q.filter(AppointmentModel.branch_id == effective_branch)
    appointments = appt_q.all()

    svc_cat_by_id = {
        s.id: (s.category or "").strip().lower()
        for s in db.query(ServiceModel).filter(ServiceModel.salon_id == salon.id).all()
    }

    # Build per-customer invoice & appointment stats (matching S2-03 semantics)
    paid_by_cust: Dict[str, List[Tuple[datetime, float]]] = {}
    for inv in invoices:
        if not inv.customer_id or (inv.status or "").lower() not in PAID_STATUSES:
            continue
        dt = _parse_iso_dt(inv.paid_at or inv.created_at)
        if not dt:
            continue
        paid_by_cust.setdefault(inv.customer_id, []).append((dt, float(inv.grand_total or 0.0)))

    completed_appts_by_cust: Dict[str, List[AppointmentModel]] = {}
    for a in appointments:
        if not a.customer_id or (a.status or "").lower() != "completed":
            continue
        completed_appts_by_cust.setdefault(a.customer_id, []).append(a)

    net_totals = [Decimal(str(sum(amt for _, amt in v))) for v in paid_by_cust.values()]
    hv_threshold = Decimal(str(_compute_high_value_threshold(net_totals)))

    total_matching = 0
    consented_count = 0
    eligible_customer_ids: List[str] = []
    seen_phones: set[str] = set()
    exclusions = Counter()
    branch_dist = Counter()
    segment_dist = Counter()

    for cust in customers:
        cust_paid = sorted(paid_by_cust.get(cust.id, []), key=lambda x: x[0])
        paid_count = len(cust_paid)
        net_total = sum(amt for _, amt in cust_paid)
        last_dt = cust_paid[-1][0] if cust_paid else None
        prev_dt = cust_paid[-2][0] if len(cust_paid) >= 2 else None
        recency_days = (now - last_dt).days if last_dt else None
        created_dt = _parse_iso_dt(cust.created_at)

        # Fallback to completed appointments for recency if no invoices seeded
        comp_appts = completed_appts_by_cust.get(cust.id, [])
        if recency_days is None and comp_appts:
            appt_dts = [d for d in (_parse_iso_dt(a.date) for a in comp_appts) if d is not None]
            if appt_dts:
                recency_days = max(0, (now - max(appt_dts)).days)

        seg = _classify_segment(
            paid_count=paid_count,
            recency=recency_days,
            net=Decimal(str(net_total)),
            high_value_threshold=hv_threshold,
            customer=cust,
            now=now,
            last_dt=last_dt,
            previous_dt=prev_dt,
        )

        # Apply deterministic filters
        if spec.segment and seg.value != spec.segment:
            continue
        if spec.last_visit_days is not None and spec.last_visit_operator:
            if recency_days is None:
                continue
            if spec.last_visit_operator == "greater_than_or_equal" and recency_days < spec.last_visit_days:
                continue
            if spec.last_visit_operator == "less_than_or_equal" and recency_days > spec.last_visit_days:
                continue
        if spec.min_completed_appointments is not None:
            if max(paid_count, len(comp_appts)) < spec.min_completed_appointments:
                continue
        if spec.service_category:
            target_cat = spec.service_category.strip().lower()
            has_cat = any(
                svc_cat_by_id.get(a.service_id or "", "") == target_cat
                or target_cat in (a.service_name or "").lower()
                for a in comp_appts
            )
            if not has_cat:
                continue
        if spec.birthday_within_days is not None:
            if not _birthday_matches(cust.birthday, spec.birthday_within_days, today):
                continue

        total_matching += 1

        # 1. Contact validation (canonical E.164) & duplicate phone suppression
        canon_phone = normalize_phone_e164(cust.phone, salon=salon)
        if not canon_phone:
            exclusions["invalid_contact"] += 1
            continue
        if canon_phone in seen_phones:
            exclusions["duplicate_phone"] += 1
            continue
        seen_phones.add(canon_phone)

        # 2. Explicit marketing consent (no implicit consent)
        if not has_explicit_marketing_consent(db, salon_id=salon.id, customer_id=cust.id, channel=spec.channel):
            if cust.whatsapp_marketing_opt_in is False or cust.whatsapp_opt_in is False:
                exclusions["opted_out"] += 1
            else:
                exclusions["missing_marketing_consent"] += 1
            continue
        consented_count += 1

        # 3. Frequency cap suppression preview
        if frequency_check_fn is not None:
            allowed_freq, freq_reason = frequency_check_fn(cust.id)
            if not allowed_freq:
                exclusions[freq_reason or "frequency_capped"] += 1
                continue

        eligible_customer_ids.append(cust.id)
        branch_dist[cust.branch_id or "Flagship"] += 1
        segment_dist[seg.value] += 1

    suppressed_count = sum(exclusions.values())
    summary = {
        "totalMatching": total_matching,
        "consentedCount": consented_count,
        "eligibleCount": len(eligible_customer_ids),
        "suppressedCount": suppressed_count,
        "exclusions": dict(exclusions),
        "branchDistribution": dict(branch_dist),
        "segmentDistribution": dict(segment_dist),
        "approximateReach": len(eligible_customer_ids),
    }
    return {
        "eligibleCustomerIds": eligible_customer_ids,
        "summary": summary,
    }
