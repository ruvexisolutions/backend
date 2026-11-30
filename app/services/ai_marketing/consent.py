"""Customer marketing consent, opt-out handling, and pending-send suppression for S2-08."""

import json
from datetime import datetime
from typing import Optional
from sqlalchemy.orm import Session

from app.core.models import (
    CustomerModel,
    MarketingCampaignEventModel,
    MarketingCampaignRecipientModel,
    MarketingConsentRecordModel,
)


def has_explicit_marketing_consent(
    db: Session,
    *,
    salon_id: str,
    customer_id: str,
    channel: str = "whatsapp",
    consent_category: str = "promotional",
) -> bool:
    """
    Requires BOTH an explicit granted MarketingConsentRecordModel AND CustomerModel opt-in flags.
    Service-message or appointment history never grants implicit marketing consent.
    """
    cust = (
        db.query(CustomerModel)
        .filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon_id)
        .first()
    )
    if not cust:
        return False
    if cust.whatsapp_opt_in is False or cust.whatsapp_marketing_opt_in is False:
        return False

    rec = (
        db.query(MarketingConsentRecordModel)
        .filter(
            MarketingConsentRecordModel.salon_id == salon_id,
            MarketingConsentRecordModel.customer_id == customer_id,
            MarketingConsentRecordModel.channel == channel,
            MarketingConsentRecordModel.consent_category == consent_category,
        )
        .first()
    )
    return bool(rec and rec.consent_status == "granted")


def grant_marketing_consent(
    db: Session,
    *,
    salon_id: str,
    customer_id: str,
    channel: str = "whatsapp",
    consent_category: str = "promotional",
    consent_source: str = "explicit_opt_in",
    evidence_ref: Optional[str] = None,
    actor_user_id: Optional[str] = None,
) -> MarketingConsentRecordModel:
    now = datetime.utcnow()
    cust = (
        db.query(CustomerModel)
        .filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon_id)
        .first()
    )
    if cust:
        cust.whatsapp_opt_in = True
        cust.whatsapp_marketing_opt_in = True

    rec = (
        db.query(MarketingConsentRecordModel)
        .filter(
            MarketingConsentRecordModel.salon_id == salon_id,
            MarketingConsentRecordModel.customer_id == customer_id,
            MarketingConsentRecordModel.channel == channel,
            MarketingConsentRecordModel.consent_category == consent_category,
        )
        .first()
    )
    if rec:
        rec.consent_status = "granted"
        rec.consent_source = consent_source
        rec.evidence_ref = evidence_ref
        rec.consented_at = now
        rec.withdrawn_at = None
        rec.updated_at = now
    else:
        rec = MarketingConsentRecordModel(
            salon_id=salon_id,
            customer_id=customer_id,
            channel=channel,
            consent_category=consent_category,
            consent_status="granted",
            consent_source=consent_source,
            evidence_ref=evidence_ref,
            consented_at=now,
        )
        db.add(rec)

    db.add(
        MarketingCampaignEventModel(
            salon_id=salon_id,
            customer_id=customer_id,
            actor_user_id=actor_user_id,
            event_type="consent_granted",
            details_json=json.dumps({"channel": channel, "source": consent_source}),
        )
    )
    db.flush()
    return rec


def withdraw_marketing_consent(
    db: Session,
    *,
    salon_id: str,
    customer_id: str,
    channel: str = "whatsapp",
    consent_category: str = "promotional",
    reason: str = "customer_opt_out",
    actor_user_id: Optional[str] = None,
) -> int:
    """
    Persists opt-out immediately, updates CustomerModel, cancels pending marketing sends,
    and records an immutable audit event. Returns count of cancelled pending recipients.
    """
    now = datetime.utcnow()
    cust = (
        db.query(CustomerModel)
        .filter(CustomerModel.id == customer_id, CustomerModel.salon_id == salon_id)
        .first()
    )
    if cust:
        cust.whatsapp_marketing_opt_in = False

    rec = (
        db.query(MarketingConsentRecordModel)
        .filter(
            MarketingConsentRecordModel.salon_id == salon_id,
            MarketingConsentRecordModel.customer_id == customer_id,
            MarketingConsentRecordModel.channel == channel,
            MarketingConsentRecordModel.consent_category == consent_category,
        )
        .first()
    )
    if rec:
        rec.consent_status = "withdrawn"
        rec.withdrawn_at = now
        rec.updated_at = now
    else:
        rec = MarketingConsentRecordModel(
            salon_id=salon_id,
            customer_id=customer_id,
            channel=channel,
            consent_category=consent_category,
            consent_status="withdrawn",
            consent_source=reason,
            withdrawn_at=now,
        )
        db.add(rec)

    cancelled_count = (
        db.query(MarketingCampaignRecipientModel)
        .filter(
            MarketingCampaignRecipientModel.salon_id == salon_id,
            MarketingCampaignRecipientModel.customer_id == customer_id,
            MarketingCampaignRecipientModel.status.in_(["pending", "queued"]),
        )
        .update(
            {"status": "cancelled_opt_out", "suppression_reason": reason, "updated_at": now},
            synchronize_session=False,
        )
    )

    db.add(
        MarketingCampaignEventModel(
            salon_id=salon_id,
            customer_id=customer_id,
            actor_user_id=actor_user_id,
            event_type="consent_withdrawn",
            details_json=json.dumps({"channel": channel, "reason": reason, "cancelledPending": cancelled_count}),
        )
    )
    db.flush()
    return int(cancelled_count or 0)
