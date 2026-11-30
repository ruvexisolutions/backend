"""Tenant-scoped frequency cap & quiet-hours enforcement for S2-08."""

from datetime import datetime, timedelta
from typing import Optional, Tuple
from sqlalchemy.orm import Session

from app.core.models import (
    MarketingCampaignModel,
    MarketingCampaignRecipientModel,
    SalonModel,
)


SENT_COUNTED_STATUSES = {"accepted", "sent", "delivered", "read"}


def is_within_quiet_hours(salon: SalonModel, campaign: MarketingCampaignModel, now_utc: Optional[datetime] = None) -> bool:
    now = now_utc or datetime.utcnow()
    # Convert to salon local time (IST +05:30 for INR/+91 salons, UTC otherwise)
    currency = (salon.currency or "").strip().upper()
    if currency in ("INR", "₹", "RS") or (salon.phone or "").strip().startswith("+91"):
        local_dt = now + timedelta(hours=5, minutes=30)
    else:
        local_dt = now
    hr = local_dt.hour
    start = int(campaign.quiet_hours_start if campaign.quiet_hours_start is not None else 21)
    end = int(campaign.quiet_hours_end if campaign.quiet_hours_end is not None else 9)
    if start > end:
        return hr >= start or hr < end
    return start <= hr < end


def check_customer_frequency_cap(
    db: Session,
    *,
    salon_id: str,
    customer_id: str,
    daily_cap: int = 1,
    weekly_cap: int = 2,
    monthly_cap: int = 4,
    min_interval_days: int = 3,
    now_utc: Optional[datetime] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Enforces marketing frequency caps across ALL branches of the salon.
    Retries do not inflate counts because only actual sent/accepted/delivered/read sends count.
    """
    now = now_utc or datetime.utcnow()
    month_ago = now - timedelta(days=30)

    recent_sends = (
        db.query(MarketingCampaignRecipientModel)
        .filter(
            MarketingCampaignRecipientModel.salon_id == salon_id,
            MarketingCampaignRecipientModel.customer_id == customer_id,
            MarketingCampaignRecipientModel.status.in_(SENT_COUNTED_STATUSES),
            MarketingCampaignRecipientModel.sent_at != None,
            MarketingCampaignRecipientModel.sent_at >= month_ago,
        )
        .all()
    )

    if not recent_sends:
        return True, None

    day_ago = now - timedelta(days=1)
    week_ago = now - timedelta(days=7)

    day_count = sum(1 for r in recent_sends if r.sent_at and r.sent_at >= day_ago)
    week_count = sum(1 for r in recent_sends if r.sent_at and r.sent_at >= week_ago)
    month_count = len(recent_sends)

    if day_count >= daily_cap:
        return False, "frequency_cap_daily"
    if week_count >= weekly_cap:
        return False, "frequency_cap_weekly"
    if month_count >= monthly_cap:
        return False, "frequency_cap_monthly"

    latest_sent = max(r.sent_at for r in recent_sends if r.sent_at is not None)
    if min_interval_days > 0 and (now - latest_sent) < timedelta(days=min_interval_days):
        return False, "frequency_cap_min_interval"

    return True, None
