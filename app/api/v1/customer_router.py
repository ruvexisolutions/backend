"""S2-03 AI Customer Intelligence API Router (/api/v1/ai/customers/*)."""

from typing import Any, Dict, Optional
from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.v1.router import get_current_user_and_salon, is_manager_or_admin
from app.core.database import get_db
from app.core.models import CustomerModel, SalonModel, UserModel
from app.services.customer_intelligence.service import (
    generate_customer_intelligence,
    get_cached_or_compute_customer_intelligence,
)

customer_router = APIRouter(prefix="/api/v1/ai/customers", tags=["AI Customer Intelligence"])


def _require_manager(user: UserModel) -> None:
    if not is_manager_or_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: Customer Intelligence is available only to salon owners and managers.",
        )


@customer_router.get("/overview")
def get_customer_overview(
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    period_start: Optional[str] = Query(default=None, alias="periodStart"),
    period_end: Optional[str] = Query(default=None, alias="periodEnd"),
    context: tuple = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns deterministic customer segment overview without an AI call."""
    user, salon = context
    _require_manager(user)
    data = get_cached_or_compute_customer_intelligence(
        db=db, user=user, salon=salon,
        requested_branch_id=branch_id,
        period_start=period_start, period_end=period_end,
    )
    return {
        "salonId": data["salon_id"],
        "branchId": data["effective_branch_id"],
        "isBranchScoped": data["is_branch_scoped"],
        "overview": data["overview"],
        "dataQuality": data["data_quality"],
        "generatedAt": data["generated_at"],
    }


@customer_router.get("/segments")
def get_customer_segments(
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    period_start: Optional[str] = Query(default=None, alias="periodStart"),
    period_end: Optional[str] = Query(default=None, alias="periodEnd"),
    context: tuple = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns per-customer summaries with segment classification."""
    user, salon = context
    _require_manager(user)
    data = get_cached_or_compute_customer_intelligence(
        db=db, user=user, salon=salon,
        requested_branch_id=branch_id,
        period_start=period_start, period_end=period_end,
    )
    return {
        "salonId": data["salon_id"],
        "branchId": data["effective_branch_id"],
        "segments": data["overview"]["segments"],
        "customers": data["summaries"],
        "dataQuality": data["data_quality"],
        "generatedAt": data["generated_at"],
    }


@customer_router.get("/retention")
def get_customer_retention(
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    period_start: Optional[str] = Query(default=None, alias="periodStart"),
    period_end: Optional[str] = Query(default=None, alias="periodEnd"),
    context: tuple = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns at-risk and inactive customer lists for retention action."""
    user, salon = context
    _require_manager(user)
    data = get_cached_or_compute_customer_intelligence(
        db=db, user=user, salon=salon,
        requested_branch_id=branch_id,
        period_start=period_start, period_end=period_end,
    )
    return {
        "salonId": data["salon_id"],
        "branchId": data["effective_branch_id"],
        "retention": data["retention"],
        "dataQuality": data["data_quality"],
        "generatedAt": data["generated_at"],
    }


@customer_router.get("/services")
def get_customer_service_popularity(
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    period_start: Optional[str] = Query(default=None, alias="periodStart"),
    period_end: Optional[str] = Query(default=None, alias="periodEnd"),
    context: tuple = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns service popularity derived from invoice line items."""
    user, salon = context
    _require_manager(user)
    data = get_cached_or_compute_customer_intelligence(
        db=db, user=user, salon=salon,
        requested_branch_id=branch_id,
        period_start=period_start, period_end=period_end,
    )
    return {
        "salonId": data["salon_id"],
        "branchId": data["effective_branch_id"],
        "popularServices": data["popular_services"],
        "dataQuality": data["data_quality"],
        "generatedAt": data["generated_at"],
    }


@customer_router.post("/generate")
def generate_ai_customer_intelligence(
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    period_start: Optional[str] = Query(default=None, alias="periodStart"),
    period_end: Optional[str] = Query(default=None, alias="periodEnd"),
    force_refresh: bool = Query(default=False, alias="forceRefresh"),
    context: tuple = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """
    Returns AI-enriched customer intelligence using S2-01 AIOrchestrator.
    AI context is anonymised (no PII). Falls back gracefully if AI unavailable.
    """
    user, salon = context
    _require_manager(user)
    data = generate_customer_intelligence(
        db=db, user=user, salon=salon,
        requested_branch_id=branch_id,
        period_start=period_start, period_end=period_end,
        force_refresh=force_refresh,
    )
    return {
        "salonId": data["salon_id"],
        "branchId": data["effective_branch_id"],
        "isBranchScoped": data["is_branch_scoped"],
        "overview": data["overview"],
        "retention": data["retention"],
        "popularServices": data["popular_services"],
        "aiInsights": data.get("ai_insights"),
        "aiProvider": data.get("ai_provider"),
        "aiAvailable": data.get("ai_available", False),
        "aiError": data.get("ai_error"),
        "dataQuality": data["data_quality"],
        "generatedAt": data["generated_at"],
    }


@customer_router.get("/{customer_id}/insights")
def get_individual_customer_insights(
    customer_id: str,
    context: tuple = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """
    Returns metrics for an individual customer. Verifies tenant ownership.
    Privacy: excludes allergies, formula_notes, patch_test_status from response.
    """
    user, salon = context
    _require_manager(user)

    customer = (
        db.query(CustomerModel)
        .filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon.id)
        .first()
    )
    if not customer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found.")

    # Branch-scoped manager check
    from app.api.v1.router import resolve_authorized_branch_id, filter_branch_scoped_records
    effective_branch = resolve_authorized_branch_id(user, salon.id, None, db)
    if effective_branch and (customer.branch_id or "") != effective_branch:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied for this customer's branch.")

    from app.services.customer_intelligence.metrics import (
        compute_customer_metrics,
        _load_refund_amounts_by_invoice,
        _compute_high_value_threshold,
        _dec,
    )
    from app.core.models import InvoiceModel, RefundModel
    from app.services.customer_intelligence.config import PAID_STATUSES

    paid_invoices = (
        db.query(InvoiceModel)
        .filter(InvoiceModel.salon_id == salon.id, InvoiceModel.customer_id == customer_id)
        .filter(InvoiceModel.status.in_(PAID_STATUSES))
        .all()
    )
    all_inv_ids = [inv.id for inv in paid_invoices]
    refunds = (
        db.query(RefundModel).filter(RefundModel.invoice_id.in_(all_inv_ids)).all()
        if all_inv_ids else []
    )
    refunds_by_invoice = _load_refund_amounts_by_invoice(refunds)

    # Need threshold from salon context (approximate: use this customer's net only)
    from decimal import Decimal
    all_nets = []
    all_invs = db.query(InvoiceModel).filter(InvoiceModel.salon_id == salon.id).filter(InvoiceModel.status.in_(PAID_STATUSES)).all()
    all_refunds_map = _load_refund_amounts_by_invoice(
        db.query(RefundModel).filter(RefundModel.invoice_id.in_([i.id for i in all_invs])).all()
        if all_invs else []
    )
    from collections import defaultdict
    by_cust: dict = defaultdict(list)
    for inv in all_invs:
        by_cust[inv.customer_id].append(inv)
    for _cid, _invs in by_cust.items():
        g = sum((_dec(i.grand_total) for i in _invs), Decimal("0"))
        r = sum((all_refunds_map.get(i.id, Decimal("0")) for i in _invs), Decimal("0"))
        all_nets.append(g - r)
    high_val_thr = _compute_high_value_threshold(all_nets)

    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    summary = compute_customer_metrics(
        customer=customer,
        paid_invoices=paid_invoices,
        refunds_by_invoice=refunds_by_invoice,
        now=now,
        high_value_threshold=high_val_thr,
    )

    return {
        "customerId": customer.id,
        "salonId": salon.id,
        "segment": summary.segment.value,
        "valueBand": summary.value_band.value,
        "paidVisitCount": summary.paid_visit_count,
        "recencyDays": summary.recency_days,
        "netCollected": summary.net_collected,
        "topServices": summary.top_services,
        "lastVisitDate": summary.last_visit_date,
    }
