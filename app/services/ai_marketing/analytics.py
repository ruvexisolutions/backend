"""Campaign delivery metrics & explicit-window conversion attribution for S2-08."""

from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, Optional
from sqlalchemy.orm import Session

from app.core.models import (
    InvoiceModel,
    MarketingCampaignModel,
    MarketingCampaignRecipientModel,
)
from app.services.ai_marketing.config import DEFAULT_ATTRIBUTION_WINDOW_DAYS
from app.services.customer_intelligence.config import PAID_STATUSES


def _parse_dt(val: Any) -> Optional[datetime]:
    if not val:
        return None
    if isinstance(val, datetime):
        return val.replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(val).replace("Z", "+00:00")).replace(tzinfo=None)
    except Exception:
        return None


def compute_campaign_analytics(
    db: Session,
    *,
    campaign: MarketingCampaignModel,
    attribution_window_days: int = DEFAULT_ATTRIBUTION_WINDOW_DAYS,
) -> Dict[str, Any]:
    rcps = (
        db.query(MarketingCampaignRecipientModel)
        .filter(MarketingCampaignRecipientModel.campaign_id == campaign.id)
        .all()
    )
    counts = Counter(r.status for r in rcps)
    suppression_reasons = Counter(r.suppression_reason for r in rcps if r.suppression_reason)

    # Direct conversion attribution: paid invoice within [sent_at, sent_at + window] for the same salon/branch, no double counting
    invoices = db.query(InvoiceModel).filter(InvoiceModel.salon_id == campaign.salon_id).all()
    if campaign.branch_id:
        invoices = [inv for inv in invoices if (inv.branch_id or "") == campaign.branch_id]

    paid_by_cust: Dict[str, list[InvoiceModel]] = {}
    for inv in invoices:
        if inv.customer_id and (inv.status or "").lower() in PAID_STATUSES:
            paid_by_cust.setdefault(inv.customer_id, []).append(inv)

    conversions = 0
    attributed_revenue = 0.0
    used_invoice_ids: set[str] = set()

    for r in rcps:
        if r.status not in ("accepted", "sent", "delivered", "read") or not r.sent_at:
            continue
        window_end = r.sent_at + timedelta(days=attribution_window_days)
        for inv in paid_by_cust.get(r.customer_id, []):
            if inv.id in used_invoice_ids:
                continue
            inv_dt = _parse_dt(inv.paid_at or inv.created_at)
            if inv_dt and r.sent_at <= inv_dt <= window_end:
                used_invoice_ids.add(inv.id)
                r.conversion_invoice_id = inv.id
                r.attributed_revenue = float(inv.grand_total or 0.0)
                conversions += 1
                attributed_revenue += float(inv.grand_total or 0.0)
                break

    accepted_count = counts["accepted"] + counts["sent"] + counts["delivered"] + counts["read"]
    return {
        "campaignId": campaign.id,
        "status": campaign.status,
        "totalRecipients": len(rcps),
        "queued": counts["queued"] + counts["pending"],
        "acceptedByProvider": accepted_count,
        "sent": counts["sent"] + counts["delivered"] + counts["read"],
        "delivered": counts["delivered"] + counts["read"],
        "read": counts["read"],
        "failed": counts["failed"],
        "suppressed": counts["suppressed"],
        "optOuts": counts["cancelled_opt_out"],
        "suppressionReasons": dict(suppression_reasons),
        "attribution": {
            "windowDays": attribution_window_days,
            "conversions": conversions,
            "estimatedAttributedRevenue": round(attributed_revenue, 2),
            "methodology": "first_paid_invoice_within_attribution_window_post_send",
        },
    }


def compute_marketing_overview(
    db: Session,
    *,
    salon_id: str,
    branch_id: Optional[str] = None,
) -> Dict[str, Any]:
    q = db.query(MarketingCampaignModel).filter(MarketingCampaignModel.salon_id == salon_id)
    if branch_id:
        q = q.filter(MarketingCampaignModel.branch_id == branch_id)
    campaigns = q.all()
    by_state = Counter(c.status for c in campaigns)
    return {
        "salonId": salon_id,
        "branchId": branch_id,
        "campaignsCreated": len(campaigns),
        "campaignsScheduled": by_state["SCHEDULED"],
        "campaignsCompleted": by_state["COMPLETED"] + by_state["PARTIALLY_COMPLETED"],
        "campaignsPaused": by_state["PAUSED"],
        "byStatus": dict(by_state),
    }
