"""API router for S2-07 AI Receptionist (WhatsApp, Webchat, Settings & Staff Inbox)."""

import hmac
import json
import os
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.api.v1.router import (
    get_current_user_and_salon,
    require_salon_manager,
    resolve_authorized_branch_id,
)
from app.core.database import get_db
from app.core.models import (
    AIReceptionistConversationModel,
    AppointmentModel,
    SalonModel,
    UserModel,
    WhatsAppConnectionModel,
)
from app.services.ai_receptionist.channels.webchat import (
    _verify_webchat_conversation,
    create_webchat_session,
    get_webchat_conversation_history,
    handle_webchat_message,
)
from app.services.ai_receptionist.channels.whatsapp import handle_salon_whatsapp_webhook
from app.services.ai_receptionist.conversation import append_message, list_recent_messages
from app.services.ai_receptionist.customer_identity import (
    request_webchat_identity_otp,
    verify_webchat_identity_otp,
)
from app.services.ai_receptionist.handoff import (
    staff_resume_ai_control,
    staff_takeover_conversation,
    trigger_human_handoff,
)
from app.services.ai_receptionist.schemas import (
    ReceptionistSettingsUpdateRequest,
    StaffHandoffRequest,
    StaffReplyRequest,
    WebchatMessageRequest,
    WebchatOTPRequest,
    WebchatOTPVerifyRequest,
    WebchatSessionCreateRequest,
)
from app.services.ai_receptionist.security import assert_staff_conversation_access
from app.services.ai_receptionist.service import get_or_create_settings
from app.services.whatsapp.base_client import whatsapp_base_client
from app.services.whatsapp.message_router import MessageCategory, whatsapp_message_router


ai_receptionist_router = APIRouter(prefix="/api/v1/ai-receptionist", tags=["AI Receptionist"])


# ============================================================================
# 1. Salon-Scoped WhatsApp Webhooks
# ============================================================================

@ai_receptionist_router.get("/webhooks/whatsapp")
def verify_receptionist_whatsapp_webhook(request: Request):
    mode = request.query_params.get("hub.mode")
    token = request.query_params.get("hub.verify_token")
    challenge = request.query_params.get("hub.challenge")

    verify_token = (
        os.getenv("META_WEBHOOK_VERIFY_TOKEN")
        or os.getenv("WHATSAPP_WEBHOOK_VERIFY_TOKEN")
        or ""
    ).strip()
    if not verify_token:
        raise HTTPException(status_code=503, detail="META_WEBHOOK_VERIFY_TOKEN is not configured.")
    if mode == "subscribe" and token and hmac.compare_digest(str(token), verify_token):
        return PlainTextResponse(content=challenge or "", status_code=200)
    raise HTTPException(status_code=403, detail="Verification token mismatch")


@ai_receptionist_router.post("/webhooks/whatsapp")
async def receive_receptionist_whatsapp_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    raw_body = await request.body()
    sig_header = request.headers.get("X-Hub-Signature-256")
    if not whatsapp_base_client.verify_webhook_signature(raw_body, sig_header):
        raise HTTPException(status_code=403, detail="Invalid X-Hub-Signature-256 webhook signature.")
    return await handle_salon_whatsapp_webhook(db, raw_body)


# ============================================================================
# 2. Public Tenant-Scoped Website Chat
# ============================================================================

@ai_receptionist_router.post("/webchat/session")
def start_webchat_session(
    payload: WebchatSessionCreateRequest,
    db: Session = Depends(get_db),
):
    return create_webchat_session(db, payload)


@ai_receptionist_router.post("/webchat/message")
def post_webchat_message(
    payload: WebchatMessageRequest,
    db: Session = Depends(get_db),
):
    return handle_webchat_message(db, payload)


@ai_receptionist_router.get("/webchat/conversations/{conversation_id}")
def get_webchat_history(
    conversation_id: str,
    salonSlug: str = Query(..., min_length=1),
    sessionToken: Optional[str] = Query(default=None),
    request: Request = None,  # type: ignore[assignment]
    db: Session = Depends(get_db),
):
    token = sessionToken or (request.headers.get("X-Session-Token") if request else "") or ""
    return get_webchat_conversation_history(
        db,
        salon_slug=salonSlug,
        conversation_id=conversation_id,
        session_token=token,
    )


@ai_receptionist_router.post("/webchat/otp/request")
def webchat_otp_request(
    payload: WebchatOTPRequest,
    db: Session = Depends(get_db),
):
    salon, conv = _verify_webchat_conversation(
        db,
        salon_slug=payload.salon_slug,
        conversation_id=payload.conversation_id,
        session_token=payload.session_token,
    )
    res = request_webchat_identity_otp(db, salon=salon, conv=conv, email=payload.email)
    db.commit()
    return res


@ai_receptionist_router.post("/webchat/otp/verify")
def webchat_otp_verify(
    payload: WebchatOTPVerifyRequest,
    db: Session = Depends(get_db),
):
    salon, conv = _verify_webchat_conversation(
        db,
        salon_slug=payload.salon_slug,
        conversation_id=payload.conversation_id,
        session_token=payload.session_token,
    )
    cust = verify_webchat_identity_otp(db, salon=salon, conv=conv, email=payload.email, otp=payload.otp)
    db.commit()
    return {"verified": True, "customerId": cust.id, "customerName": cust.name}


# ============================================================================
# 3. Salon Configuration & Integration Status (Manager / Owner)
# ============================================================================

@ai_receptionist_router.get("/settings")
def get_receptionist_settings(
    auth: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    _user, salon = auth
    settings = get_or_create_settings(db, salon.id)
    db.commit()
    return settings.to_dict()


@ai_receptionist_router.put("/settings")
def update_receptionist_settings(
    payload: ReceptionistSettingsUpdateRequest,
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    _user, salon = auth
    settings = get_or_create_settings(db, salon.id)
    if payload.enabled is not None:
        settings.enabled = payload.enabled
    if payload.webchat_enabled is not None:
        settings.webchat_enabled = payload.webchat_enabled
    if payload.whatsapp_enabled is not None:
        settings.whatsapp_enabled = payload.whatsapp_enabled
    if payload.handoff_enabled is not None:
        settings.handoff_enabled = payload.handoff_enabled
    if payload.auto_create_customer is not None:
        settings.auto_create_customer = payload.auto_create_customer
    if payload.welcome_message is not None:
        settings.welcome_message = payload.welcome_message.strip()
    if payload.booking_policies is not None:
        settings.booking_policies = payload.booking_policies.strip()
    if payload.faqs is not None:
        settings.faq_json = json.dumps(payload.faqs[:30])
    db.commit()
    return settings.to_dict()


@ai_receptionist_router.get("/integration-status")
def get_receptionist_integration_status(
    auth: tuple[UserModel, SalonModel] = Depends(require_salon_manager),
    db: Session = Depends(get_db),
):
    _user, salon = auth
    settings = get_or_create_settings(db, salon.id)
    conn = (
        db.query(WhatsAppConnectionModel)
        .filter(WhatsAppConnectionModel.tenant_id == salon.id)
        .first()
    )
    db.commit()
    return {
        "salonId": salon.id,
        "receptionistEnabled": settings.enabled,
        "webchatEnabled": settings.webchat_enabled,
        "whatsappEnabled": settings.whatsapp_enabled,
        "whatsappConnected": bool(conn and conn.connection_status == "connected"),
        "connectionStatus": conn.connection_status if conn else "disconnected",
        "phoneNumberId": conn.phone_number_id if conn else None,
        "wabaId": conn.waba_id if conn else None,
        "webhookSubscriptionStatus": conn.webhook_subscription_status if conn else None,
    }


# ============================================================================
# 4. Staff Inbox, Human Takeover & AI Resumption
# ============================================================================

@ai_receptionist_router.get("/conversations")
def list_staff_conversations(
    branchId: Optional[str] = Query(default=None),
    controlMode: Optional[str] = Query(default=None),
    auth: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = auth
    authorized_branch = resolve_authorized_branch_id(user, salon.id, branchId, db)
    q = db.query(AIReceptionistConversationModel).filter(AIReceptionistConversationModel.salon_id == salon.id)
    if authorized_branch:
        q = q.filter(AIReceptionistConversationModel.branch_id == authorized_branch)
    if controlMode:
        q = q.filter(AIReceptionistConversationModel.control_mode == controlMode)
    rows = q.order_by(AIReceptionistConversationModel.updated_at.desc()).limit(50).all()
    return {"conversations": [r.to_dict() for r in rows]}


@ai_receptionist_router.get("/conversations/{conversation_id}")
def get_staff_conversation_detail(
    conversation_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = auth
    conv = (
        db.query(AIReceptionistConversationModel)
        .filter(
            AIReceptionistConversationModel.id == conversation_id,
            AIReceptionistConversationModel.salon_id == salon.id,
        )
        .first()
    )
    if not conv:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    assert_staff_conversation_access(user, salon.id, conv, db)

    msgs = list_recent_messages(db, conv.id, limit=50)
    appts = []
    if conv.customer_id:
        appts = [
            {
                "id": a.id,
                "serviceName": a.service_name,
                "date": a.date,
                "startTime": a.start_time or a.time,
                "status": a.status,
                "branchId": a.branch_id,
            }
            for a in (
                db.query(AppointmentModel)
                .filter(AppointmentModel.salon_id == salon.id, AppointmentModel.customer_id == conv.customer_id)
                .order_by(AppointmentModel.date.desc())
                .limit(5)
                .all()
            )
        ]

    return {
        "conversation": conv.to_dict(),
        "messages": [m.to_dict() for m in msgs],
        "appointments": appts,
    }


@ai_receptionist_router.post("/conversations/{conversation_id}/handoff")
def staff_handoff_conversation(
    conversation_id: str,
    payload: StaffHandoffRequest,
    auth: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = auth
    conv = db.query(AIReceptionistConversationModel).filter(
        AIReceptionistConversationModel.id == conversation_id,
        AIReceptionistConversationModel.salon_id == salon.id,
    ).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    assert_staff_conversation_access(user, salon.id, conv, db)
    trigger_human_handoff(
        db,
        conv=conv,
        reason=payload.reason,
        assigned_staff_id=payload.assigned_staff_id or user.id,
        actor_type="staff",
        actor_id=user.id,
    )
    db.commit()
    return conv.to_dict()


@ai_receptionist_router.post("/conversations/{conversation_id}/takeover")
def takeover_conversation(
    conversation_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = auth
    conv = db.query(AIReceptionistConversationModel).filter(
        AIReceptionistConversationModel.id == conversation_id,
        AIReceptionistConversationModel.salon_id == salon.id,
    ).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    assert_staff_conversation_access(user, salon.id, conv, db)
    staff_takeover_conversation(db, conv=conv, staff_user=user)
    db.commit()
    return conv.to_dict()


@ai_receptionist_router.post("/conversations/{conversation_id}/resume-ai")
def resume_ai_conversation(
    conversation_id: str,
    auth: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = auth
    conv = db.query(AIReceptionistConversationModel).filter(
        AIReceptionistConversationModel.id == conversation_id,
        AIReceptionistConversationModel.salon_id == salon.id,
    ).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    assert_staff_conversation_access(user, salon.id, conv, db)
    staff_resume_ai_control(db, conv=conv, staff_user=user)
    db.commit()
    return conv.to_dict()


@ai_receptionist_router.post("/conversations/{conversation_id}/reply")
async def send_staff_reply(
    conversation_id: str,
    payload: StaffReplyRequest,
    auth: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = auth
    conv = db.query(AIReceptionistConversationModel).filter(
        AIReceptionistConversationModel.id == conversation_id,
        AIReceptionistConversationModel.salon_id == salon.id,
    ).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    assert_staff_conversation_access(user, salon.id, conv, db)

    if conv.control_mode != "human":
        staff_takeover_conversation(db, conv=conv, staff_user=user)

    msg = append_message(db, conv=conv, sender_type="staff", sender_id=user.id, content=payload.message.strip())
    if conv.channel == "whatsapp" and conv.external_user_id and msg is not None:
        await whatsapp_message_router.route_and_send(
            db=db,
            tenant_id=salon.id,
            category=MessageCategory.FOLLOW_UP,
            recipient_number=conv.external_user_id,
            message_text=msg.content,
            customer_name=conv.customer_name,
            idempotency_key=f"rcp_staff_wa:{salon.id}:{msg.id}",
        )
    db.commit()
    return {"message": msg.to_dict() if msg else None, "conversation": conv.to_dict()}
