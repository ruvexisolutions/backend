"""Campaign approval binding, version hashing, and invalidation for S2-08."""

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.models import (
    MarketingCampaignEventModel,
    MarketingCampaignModel,
    MarketingCampaignOfferModel,
    UserModel,
    WhatsAppConnectionModel,
    WhatsAppTemplateModel,
)
from app.services.ai_marketing.template_registry import (
    validate_marketing_template,
    validate_offer_for_campaign,
)


def _norm_dt(val: Optional[datetime]) -> Optional[str]:
    if val is None:
        return None
    if val.tzinfo is not None:
        val = val.astimezone(timezone.utc).replace(tzinfo=None)
    return val.strftime("%Y-%m-%dT%H:%M:%S.%f")


def _norm_json(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return raw


def build_campaign_approval_snapshot(
    db: Optional[Session],
    campaign: MarketingCampaignModel,
) -> Dict[str, Any]:
    """Builds a canonical, secret-free snapshot of all send-critical campaign, template, offer, and sender fields."""
    tpl_snap: Optional[Dict[str, Any]] = None
    offer_snap: Optional[Dict[str, Any]] = None
    sender_snap: Optional[Dict[str, Any]] = None

    if db is not None:
        if campaign.template_id:
            tpl = (
                db.query(WhatsAppTemplateModel)
                .filter(
                    WhatsAppTemplateModel.id == campaign.template_id,
                    WhatsAppTemplateModel.tenant_id == campaign.salon_id,
                    WhatsAppTemplateModel.channel_type == "SALON",
                )
                .first()
            )
            if tpl is not None:
                tpl_snap = {
                    "id": tpl.id,
                    "tenant_id": tpl.tenant_id,
                    "channel_type": tpl.channel_type,
                    "template_name": tpl.template_name,
                    "language": tpl.language,
                    "category": tpl.category,
                    "approval_status": tpl.approval_status,
                    "body_preview": tpl.body_preview or "",
                    "updated_at": _norm_dt(tpl.updated_at),
                }

        if campaign.offer_id:
            offer = (
                db.query(MarketingCampaignOfferModel)
                .filter(
                    MarketingCampaignOfferModel.id == campaign.offer_id,
                    MarketingCampaignOfferModel.salon_id == campaign.salon_id,
                )
                .first()
            )
            if offer is not None:
                offer_snap = {
                    "id": offer.id,
                    "salon_id": offer.salon_id,
                    "branch_id": offer.branch_id,
                    "name": offer.name,
                    "offer_type": offer.offer_type,
                    "discount_value": round(float(offer.discount_value or 0.0), 4),
                    "applicable_service_ids": _norm_json(offer.applicable_service_ids_json, []),
                    "valid_from": _norm_dt(offer.valid_from),
                    "valid_until": _norm_dt(offer.valid_until),
                    "usage_limit": offer.usage_limit,
                    "is_active": bool(offer.is_active),
                    "approved_by_user_id": offer.approved_by_user_id,
                    "approved_at": _norm_dt(offer.approved_at),
                    "updated_at": _norm_dt(offer.updated_at),
                }

        conn = (
            db.query(WhatsAppConnectionModel)
            .filter(WhatsAppConnectionModel.tenant_id == campaign.salon_id)
            .first()
        )
        if conn is not None:
            sender_snap = {
                "id": conn.id,
                "tenant_id": conn.tenant_id,
                "waba_id": conn.waba_id,
                "phone_number_id": conn.phone_number_id,
                "display_phone_number": conn.display_phone_number,
                "connection_status": conn.connection_status,
            }

    return {
        "campaign": {
            "id": campaign.id,
            "salon_id": campaign.salon_id,
            "branch_id": campaign.branch_id,
            "version": int(campaign.version or 1),
            "channel": campaign.channel,
            "category": campaign.category,
            "title": campaign.title or "",
            "message_body": campaign.message_body or "",
            "cta_text": campaign.cta_text or "",
            "language": campaign.language or "en_US",
            "audience_filter": _norm_json(campaign.audience_filter_json, {}),
            "template_id": campaign.template_id,
            "template_params": _norm_json(campaign.template_params_json, []),
            "offer_id": campaign.offer_id,
            "scheduled_at": _norm_dt(campaign.scheduled_at),
            "quiet_hours_start": int(campaign.quiet_hours_start if campaign.quiet_hours_start is not None else 21),
            "quiet_hours_end": int(campaign.quiet_hours_end if campaign.quiet_hours_end is not None else 9),
            "daily_cap_per_customer": int(campaign.daily_cap_per_customer if campaign.daily_cap_per_customer is not None else 1),
            "weekly_cap_per_customer": int(campaign.weekly_cap_per_customer if campaign.weekly_cap_per_customer is not None else 2),
            "monthly_cap_per_customer": int(campaign.monthly_cap_per_customer if campaign.monthly_cap_per_customer is not None else 4),
            "min_interval_days": int(campaign.min_interval_days if campaign.min_interval_days is not None else 3),
        },
        "template": tpl_snap,
        "offer": offer_snap,
        "sender": sender_snap,
    }


def compute_campaign_approval_hash(
    campaign: MarketingCampaignModel,
    db: Optional[Session] = None,
) -> str:
    snapshot = build_campaign_approval_snapshot(db, campaign)
    raw = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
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
    campaign.approval_hash = compute_campaign_approval_hash(campaign, db=db)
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
