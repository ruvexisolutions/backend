"""Template & offer validation for S2-08 AI Marketing Campaigns."""

from datetime import datetime
from typing import Optional
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.models import (
    MarketingCampaignOfferModel,
    WhatsAppTemplateModel,
)


def validate_marketing_template(
    db: Session,
    *,
    salon_id: str,
    template_id: Optional[str],
) -> WhatsAppTemplateModel:
    """Fails closed unless the template belongs to this salon, is MARKETING category, and is APPROVED."""
    if not template_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An approved MARKETING WhatsApp template is required.",
        )
    tpl = (
        db.query(WhatsAppTemplateModel)
        .filter(
            WhatsAppTemplateModel.id == template_id,
            WhatsAppTemplateModel.tenant_id == salon_id,
            WhatsAppTemplateModel.channel_type == "SALON",
        )
        .first()
    )
    if not tpl:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="WhatsApp template not found for this salon.",
        )
    if (tpl.category or "").upper() != "MARKETING":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Template '{tpl.template_name}' has category '{tpl.category}', but MARKETING is required.",
        )
    if (tpl.approval_status or "").upper() != "APPROVED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Template '{tpl.template_name}' is not approved by Meta (status: {tpl.approval_status}).",
        )
    return tpl


def validate_offer_for_campaign(
    db: Session,
    *,
    salon_id: str,
    offer_id: Optional[str],
    branch_id: Optional[str] = None,
) -> Optional[MarketingCampaignOfferModel]:
    if not offer_id:
        return None
    offer = (
        db.query(MarketingCampaignOfferModel)
        .filter(
            MarketingCampaignOfferModel.id == offer_id,
            MarketingCampaignOfferModel.salon_id == salon_id,
        )
        .first()
    )
    if not offer:
        raise HTTPException(status_code=404, detail="Campaign offer not found for this salon.")
    if not offer.is_active:
        raise HTTPException(status_code=400, detail="Selected campaign offer is inactive.")
    now = datetime.utcnow()
    if offer.valid_until and offer.valid_until < now:
        raise HTTPException(status_code=400, detail="Selected campaign offer has expired.")
    if offer.valid_from and offer.valid_from > now:
        raise HTTPException(status_code=400, detail="Selected campaign offer is not yet valid.")
    if offer.branch_id and branch_id and offer.branch_id != branch_id:
        raise HTTPException(status_code=400, detail="Selected offer is not eligible for this branch.")
    return offer
