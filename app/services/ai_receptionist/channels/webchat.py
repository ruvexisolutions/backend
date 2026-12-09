"""Tenant-scoped Website Live Chat adapter for S2-07 AI Receptionist."""

from typing import Any, Dict, Optional
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import is_subscription_gating_enabled
from app.core.models import AIReceptionistConversationModel, BranchModel, SalonModel
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai_receptionist.conversation import (
    append_message,
    get_or_create_conversation,
    list_recent_messages,
)
from app.services.ai_receptionist.schemas import (
    WebchatMessageRequest,
    WebchatSessionCreateRequest,
)
from app.services.ai_receptionist.security import (
    generate_webchat_session_token,
    verify_webchat_session_token,
)
from app.services.ai_receptionist.service import get_or_create_settings, process_receptionist_turn


def _resolve_public_salon(db: Session, salon_slug: str) -> SalonModel:
    salon = db.query(SalonModel).filter(SalonModel.slug == salon_slug).first()
    if not salon:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Salon not found.")
    if (salon.subscription_status or "").strip().lower() == "suspended":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This salon is not currently accepting online bookings.")
    if is_subscription_gating_enabled() and not salon.is_trial_active():
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Website chat booking is unavailable because this salon's 7-day trial or subscription has expired.",
        )
    return salon


def create_webchat_session(db: Session, req: WebchatSessionCreateRequest) -> Dict[str, Any]:
    salon = _resolve_public_salon(db, req.salon_slug)
    settings = get_or_create_settings(db, salon.id)
    if not settings.enabled or not settings.webchat_enabled:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Website chat is disabled for this salon.")

    branch_id = req.branch_id
    if branch_id:
        br = db.query(BranchModel).filter(BranchModel.id == branch_id, BranchModel.salon_id == salon.id).first()
        if not br:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Branch not found for salon.")

    conv = get_or_create_conversation(
        db,
        salon_id=salon.id,
        channel="webchat",
        channel_account_id=salon.slug,
        external_user_id=f"web_{salon.slug}",
        branch_id=branch_id,
        customer_name=req.visitor_name,
        identity_verified=False,
    )
    raw_token, token_hash = generate_webchat_session_token(conv.id, salon.id)
    conv.external_user_id = token_hash
    append_message(db, conv=conv, sender_type="ai", content=settings.welcome_message)
    db.commit()

    return {
        "conversationId": conv.id,
        "sessionToken": raw_token,
        "salonName": salon.name,
        "welcomeMessage": settings.welcome_message,
        "state": conv.state,
        "controlMode": conv.control_mode,
    }


def _verify_webchat_conversation(
    db: Session,
    *,
    salon_slug: str,
    conversation_id: str,
    session_token: str,
) -> tuple[SalonModel, AIReceptionistConversationModel]:
    salon = _resolve_public_salon(db, salon_slug)
    conv = (
        db.query(AIReceptionistConversationModel)
        .filter(
            AIReceptionistConversationModel.id == conversation_id,
            AIReceptionistConversationModel.salon_id == salon.id,
            AIReceptionistConversationModel.channel == "webchat",
        )
        .first()
    )
    if not conv or not verify_webchat_session_token(session_token, conv.id, salon.id, conv.external_user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid webchat session credentials.")
    return salon, conv


def handle_webchat_message(
    db: Session,
    req: WebchatMessageRequest,
    orchestrator: Optional[AIOrchestrator] = None,
) -> Dict[str, Any]:
    salon, conv = _verify_webchat_conversation(
        db,
        salon_slug=req.salon_slug,
        conversation_id=req.conversation_id,
        session_token=req.session_token,
    )
    settings = get_or_create_settings(db, salon.id)
    if not settings.enabled or not settings.webchat_enabled:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Website chat is disabled for this salon.")

    if req.branch_id and not conv.branch_id:
        br = db.query(BranchModel).filter(BranchModel.id == req.branch_id, BranchModel.salon_id == salon.id).first()
        if not br:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Branch not found for salon.")
        conv.branch_id = req.branch_id

    return process_receptionist_turn(
        db,
        salon=salon,
        conv=conv,
        settings=settings,
        user_message=req.message,
        external_message_id=req.client_message_id,
        visitor_name=req.visitor_name,
        visitor_phone=req.visitor_phone,
        orchestrator=orchestrator,
    )


def get_webchat_conversation_history(
    db: Session,
    *,
    salon_slug: str,
    conversation_id: str,
    session_token: str,
) -> Dict[str, Any]:
    salon, conv = _verify_webchat_conversation(
        db,
        salon_slug=salon_slug,
        conversation_id=conversation_id,
        session_token=session_token,
    )
    msgs = list_recent_messages(db, conv.id, limit=50)
    return {
        "conversation": conv.to_dict(),
        "messages": [m.to_dict() for m in msgs],
    }
