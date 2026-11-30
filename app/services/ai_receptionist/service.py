"""Core AI Receptionist orchestration, state machine, and deterministic safeguards for S2-07."""

import json
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.models import (
    AIReceptionistConversationModel,
    AIReceptionistSettingsModel,
    BranchModel,
    SalonModel,
    ServiceModel,
)
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai.schemas import AIFeature, AIProviderError
from app.services.ai_receptionist.booking_service import (
    cancel_confirmed_appointment,
    compute_available_slots,
    create_confirmed_appointment,
    reschedule_confirmed_appointment,
)
from app.services.ai_receptionist.config import (
    EXPLICIT_CONFIRMATION_PHRASES,
    HUMAN_HANDOFF_PHRASES,
    MAX_TOOL_CALLS_PER_TURN,
    UNSUPPORTED_MUTATION_PHRASES,
)
from app.services.ai_receptionist.conversation import (
    append_message,
    get_receptionist_session_store,
    list_recent_messages,
)
from app.services.ai_receptionist.handoff import trigger_human_handoff
from app.services.ai_receptionist.schemas import (
    BookingState,
    ReceptionistPlanOutput,
    ReceptionistReplyOutput,
)
from app.services.ai_receptionist.security import (
    SyntheticCustomerActor,
    enforce_receptionist_rate_limits,
    minimize_context_for_ai,
    sanitize_customer_input,
)
from app.services.ai_receptionist.tool_executor import execute_receptionist_tool
from app.services.ai_receptionist.tool_registry import list_public_tool_descriptions


def get_or_create_settings(db: Session, salon_id: str) -> AIReceptionistSettingsModel:
    settings = (
        db.query(AIReceptionistSettingsModel)
        .filter(AIReceptionistSettingsModel.salon_id == salon_id)
        .first()
    )
    if not settings:
        settings = AIReceptionistSettingsModel(salon_id=salon_id)
        db.add(settings)
        db.flush()
    return settings


def _is_explicit_confirmation(text: str) -> bool:
    low = (text or "").strip().lower()
    if any(neg in low for neg in ("not ", "don't", "do not", "maybe", "later", "cancel that", "wait")):
        return False
    return any(phrase in low for phrase in EXPLICIT_CONFIRMATION_PHRASES)


def _is_human_handoff_request(text: str) -> bool:
    low = (text or "").strip().lower()
    return any(phrase in low for phrase in HUMAN_HANDOFF_PHRASES)


def _is_unsupported_mutation(text: str) -> bool:
    low = (text or "").strip().lower()
    return any(phrase in low for phrase in UNSUPPORTED_MUTATION_PHRASES)


def _extract_date_from_text(text: str) -> Optional[str]:
    low = (text or "").lower()
    m = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", low)
    if m:
        return m.group(1)
    if "tomorrow" in low:
        return (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")
    if "today" in low:
        return datetime.utcnow().strftime("%Y-%m-%d")
    return None


def _extract_time_from_text(text: str) -> Optional[str]:
    low = (text or "").lower()
    m12 = re.search(r"\b(1[0-2]|[1-9])(?::([0-5]\d))?\s*(am|pm)\b", low)
    if m12:
        hr = int(m12.group(1))
        mn = m12.group(2) or "00"
        ampm = m12.group(3)
        if ampm == "pm" and hr != 12:
            hr += 12
        elif ampm == "am" and hr == 12:
            hr = 0
        return f"{hr:02d}:{mn}"
    m24 = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", low)
    if m24:
        return f"{int(m24.group(1)):02d}:{m24.group(2)}"
    return None


def _extract_time_window(text: str) -> Optional[str]:
    low = (text or "").lower()
    if "morning" in low:
        return "morning"
    if "afternoon" in low:
        return "afternoon"
    if "evening" in low:
        return "evening"
    return None


def _update_booking_draft_from_text(
    db: Session,
    salon: SalonModel,
    conv: AIReceptionistConversationModel,
    text: str,
    visitor_name: Optional[str] = None,
    visitor_phone: Optional[str] = None,
) -> Dict[str, Any]:
    try:
        draft = json.loads(conv.booking_draft_json or "{}")
    except Exception:
        draft = {}

    if visitor_name:
        draft["customerName"] = visitor_name.strip()[:120]
    if visitor_phone:
        draft["customerPhone"] = visitor_phone.strip()[:32]

    low = (text or "").lower()
    services = (
        db.query(ServiceModel)
        .filter(ServiceModel.salon_id == salon.id, ServiceModel.is_active == True)
        .all()
    )
    for svc in services:
        if (svc.name or "").lower() in low:
            draft["serviceId"] = svc.id
            draft["serviceName"] = svc.name
            draft["price"] = float(svc.price or 0.0)
            draft["durationMinutes"] = int(svc.duration_minutes or 45)
            break

    branches = db.query(BranchModel).filter(BranchModel.salon_id == salon.id, BranchModel.is_active == True).all()
    if len(branches) == 1 and not conv.branch_id:
        conv.branch_id = branches[0].id
        draft["branchId"] = branches[0].id
        draft["branchName"] = branches[0].name
    else:
        for b in branches:
            if (b.name or "").lower() in low or (b.id or "").lower() in low:
                conv.branch_id = b.id
                draft["branchId"] = b.id
                draft["branchName"] = b.name
                break

    d = _extract_date_from_text(text)
    if d:
        draft["date"] = d
    t = _extract_time_from_text(text)
    if t:
        draft["startTime"] = t
    w = _extract_time_window(text)
    if w:
        draft["timeWindow"] = w

    conv.booking_draft_json = json.dumps(draft)
    return draft


def _deterministic_fallback_reply(
    db: Session,
    salon: SalonModel,
    conv: AIReceptionistConversationModel,
    text: str,
    tool_results: List[Dict[str, Any]],
    draft: Dict[str, Any],
) -> str:
    low = (text or "").lower()
    for tr in tool_results:
        if tr.get("tool") == "get_available_appointment_slots":
            if tr.get("needsBranchSelection"):
                names = ", ".join(b["name"] for b in tr.get("branches", []))
                return f"Which branch would you prefer? We have: {names}."
            slots = tr.get("slots", [])
            if not slots:
                return f"I couldn't find open slots for {tr.get('serviceName', 'that service')} on {tr.get('date')}. Would you like another date or to speak with our team?"
            times = ", ".join(s["startTime"] for s in slots[:4])
            conv.state = BookingState.AWAITING_SLOT_SELECTION.value
            return f"We have availability for {tr['serviceName']} (₹{tr['price']:.0f}) on {tr['date']} at: {times}. Which time works best?"
        if tr.get("tool") in ("get_service_price", "get_service_duration") and tr.get("matches"):
            m = tr["matches"][0]
            return f"{m['name']} is priced at ₹{m['price']:.0f} and takes {m['durationMinutes']} minutes. Would you like me to check available slots?"
        if tr.get("tool") == "get_service_catalogue" and tr.get("services"):
            items = ", ".join(f"{s['name']} (₹{s['price']:.0f})" for s in tr["services"][:5])
            return f"Here are our available services: {items}. Which one would you like to book?"
        if tr.get("tool") == "get_salon_opening_hours":
            return f"{salon.name} is open daily from {tr['openTime']} to {tr['closeTime']}."
        if tr.get("tool") == "lookup_customer_appointments":
            if tr.get("requiresIdentityVerification"):
                return "To view or modify your existing appointments, please verify your identity first."
            appts = tr.get("appointments", [])
            if not appts:
                return "I couldn't find any appointments under your verified profile."
            lines = ", ".join(f"{a['serviceName']} on {a['date']} at {a['startTime']} ({a['status']})" for a in appts[:3])
            return f"Here are your appointments: {lines}."

    if any(w in low for w in ("hi", "hello", "hey", "book", "appointment")):
        return f"Welcome to {salon.name}! I'd be happy to help. Which service would you like to book?"
    return f"I'm here to help with {salon.name}'s services, prices, hours, or booking an appointment. How can I assist you?"


def process_receptionist_turn(
    db: Session,
    *,
    salon: SalonModel,
    conv: AIReceptionistConversationModel,
    settings: AIReceptionistSettingsModel,
    user_message: str,
    external_message_id: Optional[str] = None,
    visitor_name: Optional[str] = None,
    visitor_phone: Optional[str] = None,
    orchestrator: Optional[AIOrchestrator] = None,
) -> Dict[str, Any]:
    """Processes one customer message turn through idempotency, handoff guard, state machine, tools, and AIOrchestrator."""
    enforce_receptionist_rate_limits(salon.id, conv.id)
    cleaned = sanitize_customer_input(user_message)

    # 1. Idempotency check on external_message_id
    msg_row = append_message(
        db,
        conv=conv,
        sender_type="customer",
        sender_id=conv.customer_id,
        content=cleaned,
        external_message_id=external_message_id,
    )
    if msg_row is None:
        return {
            "conversationId": conv.id,
            "deduplicated": True,
            "aiSuppressed": True,
            "reply": None,
            "state": conv.state,
            "controlMode": conv.control_mode,
        }

    # 2. Human handoff active -> AI MUST NOT reply autonomously
    if conv.control_mode == "human":
        db.commit()
        return {
            "conversationId": conv.id,
            "deduplicated": False,
            "aiSuppressed": True,
            "reply": None,
            "state": conv.state,
            "controlMode": conv.control_mode,
        }

    # 3. Unsupported operations (refunds/payments/discounts/inventory) -> polite handoff
    if _is_unsupported_mutation(cleaned):
        if settings.handoff_enabled:
            trigger_human_handoff(db, conv=conv, reason="Unsupported transaction request", actor_id=conv.customer_id)
        reply_text = "I can't process payments, refunds, discounts, or inventory changes directly. I'm connecting you with our salon team to assist."
        append_message(db, conv=conv, sender_type="ai", content=reply_text)
        db.commit()
        return {
            "conversationId": conv.id,
            "deduplicated": False,
            "aiSuppressed": False,
            "reply": reply_text,
            "state": conv.state,
            "controlMode": conv.control_mode,
        }

    # 4. Explicit human handoff request
    if _is_human_handoff_request(cleaned):
        trigger_human_handoff(db, conv=conv, reason="Customer requested human staff", actor_id=conv.customer_id)
        reply_text = "Certainly. I'll connect you with the salon team right away."
        append_message(db, conv=conv, sender_type="ai", content=reply_text)
        db.commit()
        return {
            "conversationId": conv.id,
            "deduplicated": False,
            "aiSuppressed": False,
            "reply": reply_text,
            "state": conv.state,
            "controlMode": conv.control_mode,
        }

    draft = _update_booking_draft_from_text(
        db, salon, conv, (user_message or "").strip()[:1000], visitor_name=visitor_name, visitor_phone=visitor_phone
    )

    # 5. Controlled Booking Confirmation Execution
    if conv.state == BookingState.AWAITING_BOOKING_CONFIRMATION.value and _is_explicit_confirmation(cleaned):
        action_mode = draft.get("pendingAction", "create")
        idem_key = f"rcp_act_{conv.id}_{msg_row.id}"
        try:
            if action_mode == "cancel" and draft.get("targetAppointmentId"):
                res = cancel_confirmed_appointment(
                    db,
                    salon=salon,
                    conv=conv,
                    appointment_id=draft["targetAppointmentId"],
                    idempotency_key=idem_key,
                )
                reply_text = f"Your appointment ({res['serviceName']} on {res['date']} at {res['startTime']}) has been cancelled."
            elif action_mode == "reschedule" and draft.get("targetAppointmentId"):
                res = reschedule_confirmed_appointment(
                    db,
                    salon=salon,
                    conv=conv,
                    appointment_id=draft["targetAppointmentId"],
                    new_date=draft["date"],
                    new_start_time=draft["startTime"],
                    idempotency_key=idem_key,
                )
                reply_text = f"Your appointment has been rescheduled to {res['date']} at {res['startTime']}."
            else:
                res = create_confirmed_appointment(
                    db,
                    salon=salon,
                    conv=conv,
                    settings=settings,
                    service_id=draft["serviceId"],
                    date_str=draft["date"],
                    start_time=draft["startTime"],
                    customer_name=draft.get("customerName") or conv.customer_name or "Salon Guest",
                    customer_phone=draft.get("customerPhone") or (conv.external_user_id if conv.channel == "whatsapp" else ""),
                    branch_id=draft.get("branchId") or conv.branch_id,
                    idempotency_key=idem_key,
                )
                reply_text = (
                    f"Confirmed! Your {res['serviceName']} appointment (Ref: {res['appointmentId']}) is booked for "
                    f"{res['date']} at {res['startTime']} (₹{res['price']:.0f})."
                )
            append_message(db, conv=conv, sender_type="ai", content=reply_text, metadata={"actionResult": res})
            db.commit()
            return {
                "conversationId": conv.id,
                "deduplicated": False,
                "aiSuppressed": False,
                "reply": reply_text,
                "state": conv.state,
                "controlMode": conv.control_mode,
                "booking": res,
            }
        except HTTPException as exc:
            reply_text = f"I could not complete that booking: {exc.detail} Would you like to choose another time or speak with our staff?"
            append_message(db, conv=conv, sender_type="ai", content=reply_text)
            db.commit()
            return {
                "conversationId": conv.id,
                "deduplicated": False,
                "aiSuppressed": False,
                "reply": reply_text,
                "state": conv.state,
                "controlMode": conv.control_mode,
            }

    # 6. If customer provided service + date + time (and branch if multi-branch), move to AWAITING_BOOKING_CONFIRMATION
    if draft.get("serviceId") and draft.get("date") and draft.get("startTime"):
        branches = db.query(BranchModel).filter(BranchModel.salon_id == salon.id, BranchModel.is_active == True).all()
        if len(branches) > 1 and not (draft.get("branchId") or conv.branch_id):
            names = ", ".join(b.name for b in branches)
            reply_text = f"Which branch would you like to book at? Available branches: {names}."
            append_message(db, conv=conv, sender_type="ai", content=reply_text)
            db.commit()
            return {
                "conversationId": conv.id,
                "deduplicated": False,
                "aiSuppressed": False,
                "reply": reply_text,
                "state": conv.state,
                "controlMode": conv.control_mode,
            }
        svc = db.query(ServiceModel).filter(ServiceModel.id == draft["serviceId"], ServiceModel.salon_id == salon.id).first()
        if svc:
            slots = compute_available_slots(
                db,
                salon=salon,
                service=svc,
                date_str=draft["date"],
                branch_id=draft.get("branchId") or conv.branch_id,
            )
            if any(s["startTime"] == draft["startTime"] for s in slots):
                conv.state = BookingState.AWAITING_BOOKING_CONFIRMATION.value
                branch_label = draft.get("branchName") or draft.get("branchId") or "Main Branch"
                reply_text = (
                    f"Please confirm: {svc.name} (₹{float(svc.price or 0):.0f}, {svc.duration_minutes} mins) "
                    f"on {draft['date']} at {draft['startTime']} at {branch_label}. "
                    "Reply 'Yes, confirm' to finalize this booking."
                )
                append_message(db, conv=conv, sender_type="ai", content=reply_text)
                db.commit()
                return {
                    "conversationId": conv.id,
                    "deduplicated": False,
                    "aiSuppressed": False,
                    "reply": reply_text,
                    "state": conv.state,
                    "controlMode": conv.control_mode,
                }

    # 7. Tool Selection + AIOrchestrator (two-stage with deterministic fallback)
    orch = orchestrator or AIOrchestrator()
    actor = SyntheticCustomerActor(salon_id=salon.id, branch_id=conv.branch_id)
    history = [{"sender": m.sender_type, "text": m.content} for m in list_recent_messages(db, conv.id, limit=8)]

    # Update ephemeral Redis/in-memory session cache
    store = get_receptionist_session_store()
    store.set(f"{salon.id}:{conv.id}", {"state": conv.state, "branchId": conv.branch_id, "historyLen": len(history)})

    tool_calls_to_run: List[Dict[str, Any]] = []
    ai_provider = None
    try:
        plan_ctx = minimize_context_for_ai({
            "salon_name": salon.name,
            "state": conv.state,
            "branch_id": conv.branch_id,
            "available_tools": list_public_tool_descriptions(),
            "recent_history": history,
        })
        plan_res = orch.generate(
            db=db,
            user=actor,  # type: ignore[arg-type]
            salon=salon,
            feature=AIFeature.RECEPTIONIST,
            user_prompt=cleaned,
            context=plan_ctx,
            requested_branch_id=conv.branch_id,
            output_schema_override=ReceptionistPlanOutput,
            prompt_id_override="receptionist.intent_classification",
        )
        ai_provider = plan_res.provider
        plan_out = plan_res.output
        if plan_out.get("needs_human_handoff"):
            trigger_human_handoff(db, conv=conv, reason=plan_out.get("handoff_reason") or "AI escalated to staff")
            reply_text = "Certainly. I'll connect you with the salon team."
            append_message(db, conv=conv, sender_type="ai", content=reply_text)
            db.commit()
            return {
                "conversationId": conv.id,
                "deduplicated": False,
                "aiSuppressed": False,
                "reply": reply_text,
                "state": conv.state,
                "controlMode": conv.control_mode,
            }
        tool_calls_to_run = (plan_out.get("selected_tools") or [])[:MAX_TOOL_CALLS_PER_TURN]
    except AIProviderError:
        # Heuristic tool selection when AI provider is offline
        low = cleaned.lower()
        if any(k in low for k in ("slot", "available", "availability", "tomorrow", "today", "evening", "morning", "afternoon")):
            tool_calls_to_run.append({
                "tool_name": "get_available_appointment_slots",
                "arguments": {
                    "service_name": draft.get("serviceName", ""),
                    "date": draft.get("date") or (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d"),
                    "time_window": draft.get("timeWindow"),
                },
            })
        elif any(k in low for k in ("price", "cost", "how much", "duration", "long")):
            tool_calls_to_run.append({"tool_name": "get_service_price", "arguments": {"query": cleaned}})
        elif any(k in low for k in ("service", "menu", "offer")):
            tool_calls_to_run.append({"tool_name": "get_service_catalogue", "arguments": {}})
        elif any(k in low for k in ("hour", "open", "close", "timing")):
            tool_calls_to_run.append({"tool_name": "get_salon_opening_hours", "arguments": {}})
        elif any(k in low for k in ("my appointment", "cancel", "reschedule")):
            tool_calls_to_run.append({"tool_name": "lookup_customer_appointments", "arguments": {}})
        else:
            tool_calls_to_run.append({"tool_name": "get_salon_profile", "arguments": {}})

    tool_results: List[Dict[str, Any]] = []
    for tc in tool_calls_to_run[:MAX_TOOL_CALLS_PER_TURN]:
        tname = tc.get("tool_name", "")
        targs = tc.get("arguments") or {}
        try:
            tool_results.append(
                execute_receptionist_tool(db, salon=salon, conv=conv, settings=settings, tool_name=tname, arguments=targs)
            )
        except ValueError:
            continue

    reply_text: Optional[str] = None
    if ai_provider is not None:
        try:
            synth_ctx = minimize_context_for_ai({
                "salon_name": salon.name,
                "state": conv.state,
                "tool_results": tool_results,
                "booking_draft": draft,
            })
            synth_res = orch.generate(
                db=db,
                user=actor,  # type: ignore[arg-type]
                salon=salon,
                feature=AIFeature.RECEPTIONIST,
                user_prompt=cleaned,
                context=synth_ctx,
                requested_branch_id=conv.branch_id,
                output_schema_override=ReceptionistReplyOutput,
                prompt_id_override="receptionist.response_validation",
            )
            reply_text = synth_res.output.get("reply")
        except AIProviderError:
            reply_text = None

    if not reply_text:
        reply_text = _deterministic_fallback_reply(db, salon, conv, cleaned, tool_results, draft)

    append_message(db, conv=conv, sender_type="ai", content=reply_text, metadata={"tools": [t.get("tool") for t in tool_results]})
    db.commit()
    return {
        "conversationId": conv.id,
        "deduplicated": False,
        "aiSuppressed": False,
        "reply": reply_text,
        "state": conv.state,
        "controlMode": conv.control_mode,
        "toolResults": tool_results,
    }
