"""Transactional outbox, send-time consent/cap/template checks, and WhatsApp execution for S2-08."""

import json
import os
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.models import (
    CustomerModel,
    MarketingCampaignEventModel,
    MarketingCampaignModel,
    MarketingCampaignRecipientModel,
    SalonModel,
    WhatsAppConnectionModel,
    WhatsAppMessageLogModel,
)
from app.services.ai_marketing.approval_service import compute_campaign_approval_hash
from app.services.ai_marketing.audience_builder import build_deterministic_audience
from app.services.ai_marketing.consent import has_explicit_marketing_consent
from app.services.ai_marketing.frequency_controls import (
    check_customer_frequency_cap,
    is_within_quiet_hours,
)
from app.services.ai_marketing.schemas import AudienceFilterSpec
from app.services.ai_marketing.template_registry import (
    validate_marketing_template,
    validate_offer_for_campaign,
)
from app.services.ai_receptionist.customer_identity import normalize_phone_e164
from app.services.whatsapp.message_router import MessageCategory, whatsapp_message_router

try:
    import redis  # type: ignore
except Exception:  # pragma: no cover
    redis = None


_LOCAL_EXEC_LOCKS: Dict[str, threading.Lock] = {}
_LOCAL_EXEC_META_LOCK = threading.Lock()


def _acquire_campaign_lock(campaign_id: str) -> Optional[Any]:
    redis_url = (os.getenv("REDIS_URL") or "").strip()
    if redis_url and redis is not None:
        client = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            protocol=2,
            lib_name=None,
            lib_version=None,
            socket_connect_timeout=2.0,
            socket_timeout=2.0,
        )
        lock = client.lock(f"mkt_exec:{campaign_id}", timeout=60, blocking_timeout=0)
        if not lock.acquire(blocking=False):
            return None
        return ("redis", lock, client)

    with _LOCAL_EXEC_META_LOCK:
        lk = _LOCAL_EXEC_LOCKS.setdefault(campaign_id, threading.Lock())
    if not lk.acquire(blocking=False):
        return None
    return ("local", lk, None)


def _release_campaign_lock(handle: Any) -> None:
    if not handle:
        return
    kind, lock, client = handle
    try:
        lock.release()
    except Exception:
        pass
    if kind == "redis" and client is not None:
        try:
            client.close()
        except Exception:
            pass


def _render_template_params(campaign: MarketingCampaignModel, customer: CustomerModel, salon: SalonModel) -> List[str]:
    try:
        raw_params = json.loads(campaign.template_params_json or "[]")
    except Exception:
        raw_params = []
    if not raw_params:
        return [customer.name or "Guest", salon.name]
    rendered = []
    for p in raw_params:
        val = str(p)
        val = val.replace("{{customer_name}}", customer.name or "Guest")
        val = val.replace("{{salon_name}}", salon.name or "Salon")
        rendered.append(val[:120])
    return rendered


async def execute_campaign(
    db: Session,
    *,
    campaign: MarketingCampaignModel,
    actor_user_id: Optional[str] = None,
    ignore_quiet_hours: bool = False,
) -> Dict[str, Any]:
    """
    Executes an approved/scheduled campaign through a transactional outbox and the salon's own WhatsApp account.
    Revalidates approval hash, template approval, offer validity, quiet hours, consent, opt-outs, and frequency caps.
    """
    if campaign.status == "COMPLETED":
        return {
            "campaignId": campaign.id,
            "status": campaign.status,
            "accepted": 0,
            "failed": 0,
            "suppressed": 0,
            "idempotent": True,
        }
    if campaign.status not in ("APPROVED", "SCHEDULED", "QUEUED", "SENDING"):
        raise HTTPException(
            status_code=400,
            detail=f"Campaign must be APPROVED or SCHEDULED to execute (current state: {campaign.status}).",
        )

    expected_hash = compute_campaign_approval_hash(campaign)
    if not campaign.approval_hash or campaign.approval_hash != expected_hash:
        raise HTTPException(
            status_code=409,
            detail="Campaign approval hash mismatch; reapproval is required before sending.",
        )

    salon = db.query(SalonModel).filter(SalonModel.id == campaign.salon_id).first()
    if not salon:
        raise HTTPException(status_code=404, detail="Salon not found.")

    if not ignore_quiet_hours and is_within_quiet_hours(salon, campaign):
        raise HTTPException(status_code=409, detail="Campaign execution paused during salon quiet hours.")

    conn = (
        db.query(WhatsAppConnectionModel)
        .filter(
            WhatsAppConnectionModel.tenant_id == salon.id,
            WhatsAppConnectionModel.connection_status == "connected",
        )
        .first()
    )
    if not conn:
        raise HTTPException(status_code=400, detail="Salon WhatsApp Business account is not connected.")

    tpl = validate_marketing_template(db, salon_id=salon.id, template_id=campaign.template_id)
    validate_offer_for_campaign(db, salon_id=salon.id, offer_id=campaign.offer_id, branch_id=campaign.branch_id)

    lock_handle = _acquire_campaign_lock(campaign.id)
    if not lock_handle:
        raise HTTPException(status_code=409, detail="Campaign execution is already in progress.")

    try:
        now = datetime.utcnow()
        campaign.status = "SENDING"
        campaign.started_at = campaign.started_at or now
        db.flush()

        # Build outbox recipients deterministically if not yet materialized
        existing_rcps = (
            db.query(MarketingCampaignRecipientModel)
            .filter(MarketingCampaignRecipientModel.campaign_id == campaign.id)
            .all()
        )
        if not existing_rcps:
            spec = AudienceFilterSpec.model_validate(json.loads(campaign.audience_filter_json or "{}"))
            aud = build_deterministic_audience(
                db, salon=salon, spec=spec, authorized_branch_id=campaign.branch_id
            )
            for cid in aud["eligibleCustomerIds"]:
                idem_key = f"mkt:{campaign.id}:v{campaign.version}:{cid}:whatsapp"
                db.add(
                    MarketingCampaignRecipientModel(
                        campaign_id=campaign.id,
                        salon_id=salon.id,
                        branch_id=campaign.branch_id,
                        customer_id=cid,
                        idempotency_key=idem_key,
                        status="pending",
                    )
                )
            db.flush()
            existing_rcps = (
                db.query(MarketingCampaignRecipientModel)
                .filter(MarketingCampaignRecipientModel.campaign_id == campaign.id)
                .all()
            )

        accepted = 0
        suppressed = 0
        failed = 0

        for rcp in existing_rcps:
            # Refresh campaign status each iteration to honor pause/cancel immediately
            db.refresh(campaign)
            if campaign.status in ("PAUSED", "CANCELLED"):
                break

            if rcp.status not in ("pending", "queued"):
                continue

            # Send-time consent & opt-out recheck
            if not has_explicit_marketing_consent(db, salon_id=salon.id, customer_id=rcp.customer_id):
                rcp.status = "cancelled_opt_out"
                rcp.suppression_reason = "consent_withdrawn_before_dispatch"
                suppressed += 1
                continue

            # Send-time atomic frequency cap recheck
            freq_ok, freq_reason = check_customer_frequency_cap(
                db,
                salon_id=salon.id,
                customer_id=rcp.customer_id,
                daily_cap=campaign.daily_cap_per_customer,
                weekly_cap=campaign.weekly_cap_per_customer,
                monthly_cap=campaign.monthly_cap_per_customer,
                min_interval_days=campaign.min_interval_days,
            )
            if not freq_ok:
                rcp.status = "suppressed"
                rcp.suppression_reason = freq_reason
                suppressed += 1
                continue

            cust = db.query(CustomerModel).filter(CustomerModel.id == rcp.customer_id, CustomerModel.salon_id == salon.id).first()
            canon_phone = normalize_phone_e164(cust.phone, salon=salon) if cust else None
            if not cust or not canon_phone:
                rcp.status = "suppressed"
                rcp.suppression_reason = "invalid_contact"
                suppressed += 1
                continue

            params = _render_template_params(campaign, cust, salon)
            send_res = await whatsapp_message_router.route_and_send(
                db=db,
                tenant_id=salon.id,
                category=MessageCategory.CUSTOMER_PROMOTION,
                recipient_number=canon_phone,
                message_text=campaign.message_body,
                customer_name=cust.name,
                template_name=tpl.template_name,
                template_params=params,
                language_code=tpl.language or campaign.language,
                idempotency_key=rcp.idempotency_key,
                actor_user_id=actor_user_id,
            )
            log_dict = send_res.get("log") or {}
            rcp.whatsapp_log_id = log_dict.get("id")
            if rcp.whatsapp_log_id:
                log_row = db.query(WhatsAppMessageLogModel).filter(WhatsAppMessageLogModel.id == rcp.whatsapp_log_id).first()
                if log_row:
                    rcp.meta_message_id = log_row.meta_message_id

            if send_res.get("success"):
                rcp.status = "accepted"
                rcp.sent_at = datetime.utcnow()
                accepted += 1
            else:
                rcp.status = "failed"
                rcp.failure_reason = str(send_res.get("error") or "Provider dispatch failed")
                failed += 1

        db.refresh(campaign)
        if campaign.status not in ("PAUSED", "CANCELLED"):
            if failed > 0 and accepted > 0:
                campaign.status = "PARTIALLY_COMPLETED"
            elif failed > 0 and accepted == 0:
                campaign.status = "FAILED"
            else:
                campaign.status = "COMPLETED"
            campaign.completed_at = datetime.utcnow()

        db.add(
            MarketingCampaignEventModel(
                salon_id=salon.id,
                campaign_id=campaign.id,
                actor_user_id=actor_user_id,
                event_type="campaign_executed",
                details_json=json.dumps({"accepted": accepted, "suppressed": suppressed, "failed": failed, "status": campaign.status}),
            )
        )
        db.commit()
        return {
            "campaignId": campaign.id,
            "status": campaign.status,
            "accepted": accepted,
            "suppressed": suppressed,
            "failed": failed,
        }
    finally:
        _release_campaign_lock(lock_handle)
