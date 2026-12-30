"""Human handoff, staff takeover, and controlled AI resumption for S2-07."""

import json
import uuid
from datetime import datetime
from typing import Optional
from sqlalchemy.orm import Session

from app.core.models import (
    AIReceptionistActionAuditModel,
    AIReceptionistConversationModel,
    UserModel,
)
from app.services.ai_receptionist.conversation import append_message
from app.services.ai_receptionist.schemas import BookingState


def trigger_human_handoff(
    db: Session,
    *,
    conv: AIReceptionistConversationModel,
    reason: str,
    assigned_staff_id: Optional[str] = None,
    actor_type: str = "customer",
    actor_id: Optional[str] = None,
) -> AIReceptionistConversationModel:
    now = datetime.utcnow()
    conv.control_mode = "human"
    conv.state = BookingState.AWAITING_HUMAN.value
    conv.handoff_reason = (reason or "Customer requested human assistance")[:250]
    conv.handoff_at = now
    if assigned_staff_id:
        conv.assigned_staff_id = assigned_staff_id
    conv.updated_at = now

    db.add(
        AIReceptionistActionAuditModel(
            salon_id=conv.salon_id,
            conversation_id=conv.id,
            action_type="request_handoff",
            idempotency_key=f"handoff_{conv.id}_{uuid.uuid4().hex[:10]}",
            actor_type=actor_type,
            actor_id=actor_id,
            status="succeeded",
            details_json=json.dumps({"reason": conv.handoff_reason}),
        )
    )
    db.flush()
    if actor_type != "staff":
        try:
            from app.services.push_service import create_and_dispatch_notification

            create_and_dispatch_notification(
                salon_id=conv.salon_id,
                notification_type="ai_handoff",
                title="AI Receptionist handoff requested",
                body=conv.handoff_reason,
                target_roles=["SALON_MANAGER", "SALON_RECEPTIONIST"],
                data={"conversationId": conv.id, "route": "ai_receptionist"},
                dedupe_key=f"ai_handoff:{conv.id}",
                dedupe_window_minutes=15,
                db=db,
            )
        except Exception:
            pass
    return conv


def staff_takeover_conversation(
    db: Session,
    *,
    conv: AIReceptionistConversationModel,
    staff_user: UserModel,
) -> AIReceptionistConversationModel:
    now = datetime.utcnow()
    conv.control_mode = "human"
    conv.state = BookingState.AWAITING_HUMAN.value
    conv.assigned_staff_id = staff_user.id
    conv.handoff_at = conv.handoff_at or now
    conv.unread_count = 0
    conv.updated_at = now

    append_message(
        db,
        conv=conv,
        sender_type="system",
        sender_id=staff_user.id,
        content=f"Staff member {staff_user.name} took over the conversation.",
    )
    db.add(
        AIReceptionistActionAuditModel(
            salon_id=conv.salon_id,
            conversation_id=conv.id,
            action_type="takeover",
            idempotency_key=f"takeover_{conv.id}_{uuid.uuid4().hex[:10]}",
            actor_type="staff",
            actor_id=staff_user.id,
            status="succeeded",
            details_json=json.dumps({"staffId": staff_user.id}),
        )
    )
    db.flush()
    return conv


def staff_resume_ai_control(
    db: Session,
    *,
    conv: AIReceptionistConversationModel,
    staff_user: UserModel,
) -> AIReceptionistConversationModel:
    now = datetime.utcnow()
    conv.control_mode = "ai"
    if conv.state == BookingState.AWAITING_HUMAN.value:
        conv.state = BookingState.COLLECTING_DETAILS.value
    conv.updated_at = now

    append_message(
        db,
        conv=conv,
        sender_type="system",
        sender_id=staff_user.id,
        content=f"AI Receptionist resumed by {staff_user.name}.",
    )
    db.add(
        AIReceptionistActionAuditModel(
            salon_id=conv.salon_id,
            conversation_id=conv.id,
            action_type="resume_ai",
            idempotency_key=f"resume_{conv.id}_{uuid.uuid4().hex[:10]}",
            actor_type="staff",
            actor_id=staff_user.id,
            status="succeeded",
            details_json=json.dumps({"staffId": staff_user.id}),
        )
    )
    db.flush()
    return conv
