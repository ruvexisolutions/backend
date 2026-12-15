"""S2-06 RUVEXI AI Assistant API Router (/api/v1/ai/assistant/*)."""

from typing import Any, Dict, Optional
from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.router import get_current_user_and_salon
from app.core.database import get_db
from app.core.models import SalonModel, UserModel
from app.services.ai.config import AISettings
from app.services.ai_assistant.conversation import get_conversation_store
from app.services.ai_assistant.security import authorize_assistant_access
from app.services.ai_assistant.service import run_assistant_chat
from app.services.ai_assistant.tool_registry import get_tool_catalogue_summary

assistant_router = APIRouter(
    prefix="/api/v1/ai/assistant",
    tags=["RUVEXI AI Assistant"],
)


@assistant_router.get("/capabilities")
def get_assistant_capabilities(
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns approved read-only assistant capabilities and suggested questions for authorized owners/managers."""
    user, salon = context
    authorized_branch = authorize_assistant_access(db=db, user=user, salon=salon, requested_branch_id=branch_id)
    settings = AISettings.from_env()
    return {
        "salonId": salon.id,
        "branchScope": authorized_branch or "SALON_WIDE",
        "aiEnabled": settings.ai_enabled,
        "readOnly": True,
        "tools": list(get_tool_catalogue_summary()),
        "suggestedQuestions": [
            "How is my salon performing this month?",
            "Which customer segments need retention attention?",
            "What is the appointment forecast for next week?",
            "Which salon products are low on stock or need reorder review?",
            "How are my branches performing compared to each other?",
            "What are the top three priorities I should focus on this week?",
        ],
    }


@assistant_router.post("/chat")
def post_assistant_chat(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Submits a natural-language question to the read-only, evidence-backed RUVEXI AI Assistant."""
    user, salon = context
    message = str(payload.get("message") or "")
    conversation_id = payload.get("conversationId") or payload.get("conversation_id")
    branch_id = payload.get("branchId") or payload.get("branch_id")

    res = run_assistant_chat(
        db=db,
        user=user,
        salon=salon,
        message=message,
        conversation_id=conversation_id,
        requested_branch_id=branch_id,
        raw_payload=payload,
    )
    return {
        "conversationId": res.conversation_id,
        "messageId": res.message_id,
        "answer": res.answer,
        "facts": [f.model_dump() for f in res.facts],
        "observations": res.observations,
        "recommendations": [r.model_dump() for r in res.recommendations],
        "limitations": res.limitations,
        "usedTools": res.used_tools,
        "aiStatus": res.ai_status,
        "aiProvider": res.ai_provider,
        "generatedAt": res.generated_at,
    }


@assistant_router.get("/conversations")
def list_assistant_conversations(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Lists active bounded conversations belonging strictly to the authenticated user & salon."""
    user, salon = context
    authorize_assistant_access(db=db, user=user, salon=salon)
    return {
        "salonId": salon.id,
        "conversations": get_conversation_store().list_for_user(salon_id=salon.id, user_id=user.id),
    }


@assistant_router.get("/conversations/{conversation_id}")
def get_assistant_conversation(
    conversation_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Retrieves a specific conversation if owned by the authenticated user & salon."""
    user, salon = context
    authorize_assistant_access(db=db, user=user, salon=salon)
    return get_conversation_store().get_for_user(
        salon_id=salon.id,
        user_id=user.id,
        conversation_id=conversation_id,
    )


@assistant_router.delete("/conversations/{conversation_id}")
def delete_assistant_conversation(
    conversation_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Deletes a conversation owned by the authenticated user & salon."""
    user, salon = context
    authorize_assistant_access(db=db, user=user, salon=salon)
    get_conversation_store().delete_for_user(
        salon_id=salon.id,
        user_id=user.id,
        conversation_id=conversation_id,
    )
    return {"success": True, "conversationId": conversation_id}
