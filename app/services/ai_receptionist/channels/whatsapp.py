"""Salon-scoped WhatsApp Business API adapter for S2-07 AI Receptionist."""

import hashlib
import json
from typing import Any, Dict, Optional
from sqlalchemy.orm import Session

from app.core.models import SalonModel, WhatsAppWebhookEventModel
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai_receptionist.conversation import get_or_create_conversation
from app.services.ai_receptionist.customer_identity import (
    match_salon_customer_by_phone,
    normalize_phone_e164,
    set_trusted_identity,
)
from app.services.ai_receptionist.handoff import trigger_human_handoff
from app.services.ai_receptionist.service import get_or_create_settings, process_receptionist_turn
from app.services.whatsapp.message_router import MessageCategory, whatsapp_message_router
from app.services.whatsapp.webhook_service import OPT_OUT_KEYWORDS, whatsapp_webhook_service


async def handle_salon_whatsapp_webhook(
    db: Session,
    raw_body: bytes,
    orchestrator: Optional[AIOrchestrator] = None,
) -> Dict[str, Any]:
    """
    Processes inbound Meta WhatsApp webhooks strictly for individual SALON accounts.
    RUVEXI platform channel and UNKNOWN phone_number_id mappings are never routed to AI Receptionist.
    """
    payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    entries = payload.get("entry", [])
    processed = 0
    deduplicated = 0
    ignored = 0
    replies_sent = 0

    for entry in entries:
        waba_id = str(entry.get("id") or "")
        for change in entry.get("changes", []):
            value = change.get("value", {})
            metadata = value.get("metadata", {})
            phone_number_id = str(metadata.get("phone_number_id") or "")

            channel_type, tenant_id = whatsapp_webhook_service.resolve_channel_and_tenant(
                db, phone_number_id, waba_id
            )

            # Enforce strict separation: never route RUVEXI platform or UNKNOWN webhooks to customer AI Receptionist
            if channel_type != "SALON" or not tenant_id:
                ignored += len(value.get("messages", []))
                continue

            salon = db.query(SalonModel).filter(SalonModel.id == tenant_id).first()
            if not salon:
                ignored += len(value.get("messages", []))
                continue

            settings = get_or_create_settings(db, salon.id)

            for msg in value.get("messages", []):
                msg_id = str(msg.get("id") or "")
                from_phone = str(msg.get("from") or "")
                text_body = str((msg.get("text") or {}).get("body") or "").strip()
                if not msg_id:
                    msg_id = hashlib.md5(json.dumps(msg, sort_keys=True).encode("utf-8")).hexdigest()

                event_id = f"rcp_inbound:{salon.id}:{msg_id}"
                if (
                    db.query(WhatsAppWebhookEventModel)
                    .filter(WhatsAppWebhookEventModel.event_id == event_id)
                    .first()
                ):
                    deduplicated += 1
                    continue

                is_opt_out = text_body.upper() in OPT_OUT_KEYWORDS
                db.add(
                    WhatsAppWebhookEventModel(
                        tenant_id=salon.id,
                        channel_type="SALON",
                        event_id=event_id,
                        event_type="opt_out" if is_opt_out else "inbound_message",
                        processing_status="processed",
                        raw_payload=json.dumps(msg),
                    )
                )
                whatsapp_webhook_service._update_customer_inbound_state(db, salon.id, from_phone, is_opt_out)
                db.flush()

                if is_opt_out or not settings.enabled or not settings.whatsapp_enabled or not text_body:
                    processed += 1
                    continue

                canonical_phone = normalize_phone_e164(from_phone, salon=salon) or from_phone
                matched_cust, is_ambiguous = match_salon_customer_by_phone(db, salon, canonical_phone)
                conv = get_or_create_conversation(
                    db,
                    salon_id=salon.id,
                    channel="whatsapp",
                    channel_account_id=phone_number_id or waba_id,
                    external_user_id=canonical_phone,
                    customer_id=matched_cust.id if matched_cust else None,
                    customer_name=matched_cust.name if matched_cust else None,
                    identity_verified=False,
                )
                if matched_cust and not is_ambiguous:
                    set_trusted_identity(
                        conv,
                        customer=matched_cust,
                        method="whatsapp_sender",
                        verified_phone=canonical_phone,
                    )
                elif is_ambiguous:
                    conv.identity_verified = False
                    conv.customer_id = None
                    if any(k in text_body.lower() for k in ("my appointment", "cancel", "reschedule")):
                        trigger_human_handoff(
                            db,
                            conv=conv,
                            reason="Ambiguous customer phone match; staff verification required",
                        )

                turn_res = process_receptionist_turn(
                    db,
                    salon=salon,
                    conv=conv,
                    settings=settings,
                    user_message=text_body,
                    external_message_id=msg_id,
                    visitor_phone=from_phone,
                    orchestrator=orchestrator,
                )
                if turn_res.get("deduplicated"):
                    deduplicated += 1
                    continue

                processed += 1
                reply_text = turn_res.get("reply")
                if reply_text and not turn_res.get("aiSuppressed"):
                    await whatsapp_message_router.route_and_send(
                        db=db,
                        tenant_id=salon.id,
                        category=MessageCategory.FOLLOW_UP,
                        recipient_number=from_phone,
                        message_text=reply_text,
                        customer_name=conv.customer_name,
                        idempotency_key=f"rcp_wa_reply:{salon.id}:{msg_id}",
                    )
                    replies_sent += 1

    db.commit()
    return {
        "status": "received",
        "processed": processed,
        "deduplicated": deduplicated,
        "ignored": ignored,
        "repliesSent": replies_sent,
    }
