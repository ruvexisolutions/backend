"""Campaign approval binding, version hashing, and invalidation for S2-08."""

import hashlib
import json
from datetime import datetime
from typing import Optional
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.models import (
    MarketingCampaignEventModel,
    MarketingCampaignModel,
    UserModel,
)
from app.services.ai_marketing.template_registry import (
    validate_marketing_template,
    validate_offer_for_campaign,
)


def compute_campaign_approval_hash(campaign: MarketingCampaignModel) -> str:
    payload = {
        "id": campaign.id,
        "salon_id": campaign.salon_id,
        "branch_id": campaign.branch_id,
        "channel": campaign.channel,
        "title": campaign.title,
        "message_body": campaign.message_body,
        "cta_text": campaign.cta_text,
        "language": campaign.language,
        "audience_filter_json": campaign.audience_filter_json,
        "template_id": campaign.template_id,
        "template_params_json": campaign.template_params_json,
        "offer_id": campaign.offer_id,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def invalidate_approval_on_edit(
    db: Session,
    *,
    campaign: MarketingCampaignModel,
    actor_user_id: Optional[str],
    reason: str = "campaign_modified",
) -> None:
    if campaign.status in ("APPROVED", "SCHEDULED") or campaign.approval_hash:
        campaign.status = "DRAFT"
        campaign.approval_hash = None
        campaign.approved_by_user_id = None
        campaign.approved_at = None
        campaign.version = int(campaign.version or 1) + 1
        db.add(
            MarketingCampaignEventModel(
                salon_id=campaign.salon_id,
                campaign_id=campaign.id,
                actor_user_id=actor_user_id,
                event_type="approval_invalidated",
                details_json=json.dumps({"reason": reason, "newVersion": campaign.version}),
            )
        )
        db.flush()


def approve_campaign(
    db: Session,
    *,
    campaign: MarketingCampaignModel,
    approver: UserModel,
) -> MarketingCampaignModel:
    from app.api.v1.router import is_manager_or_admin

    if not is_manager_or_admin(approver):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only salon owners or authorized managers can approve marketing campaigns.",
        )
    if campaign.status in ("CANCELLED", "COMPLETED", "SENDING"):
        raise HTTPException(status_code=400, detail=f"Cannot approve campaign in state '{campaign.status}'.")
    if not (campaign.message_body or "").strip():
        raise HTTPException(status_code=400, detail="Campaign message body cannot be empty.")

    validate_marketing_template(db, salon_id=campaign.salon_id, template_id=campaign.template_id)
    validate_offer_for_campaign(
        db, salon_id=campaign.salon_id, offer_id=campaign.offer_id, branch_id=campaign.branch_id
    )

    now = datetime.utcnow()
    campaign.approval_hash = compute_campaign_approval_hash(campaign)
    campaign.approved_by_user_id = approver.id
    campaign.approved_at = now
    campaign.status = "APPROVED"
    campaign.updated_at = now

    db.add(
        MarketingCampaignEventModel(
            salon_id=campaign.salon_id,
            campaign_id=campaign.id,
            actor_user_id=approver.id,
            event_type="campaign_approved",
            details_json=json.dumps({"version": campaign.version, "approvalHash": campaign.approval_hash}),
        )
    )
    db.flush()
    return campaign
