"""S2-06 RUVEXI AI Assistant two-stage orchestration & evidence-validation service."""

from __future__ import annotations

from datetime import datetime, timezone
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.models import SalonModel, UserModel
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai.schemas import AIFeature, AIProviderError
from app.services.ai_assistant.config import (
    MAX_EXECUTION_SECONDS,
    MAX_ORCHESTRATION_ITERATIONS,
    MAX_TOOL_CALLS_PER_REQUEST,
    MAX_USER_MESSAGE_CHARS,
)
from app.services.ai_assistant.conversation import get_conversation_store
from app.services.ai_assistant.schemas import (
    AssistantChatResponse,
    AssistantPlanOutput,
    AssistantRecommendation,
    AssistantSynthesisOutput,
    ToolCallRequest,
    ToolPeriodInput,
    VerifiedFact,
)
from app.services.ai_assistant.security import (
    authorize_assistant_access,
    reject_client_assistant_overrides,
)
from app.services.ai_assistant.tool_executor import (
    ToolExecutionError,
    execute_approved_tool,
)
from app.services.ai_assistant.tool_registry import get_tool_catalogue_summary
from app.services.insights.periods import PeriodType


def _heuristic_fallback_plan(question: str) -> AssistantPlanOutput:
    """Deterministic keyword-based tool selector used only if Stage 1 AI planning is unavailable."""
    q = question.lower()
    period = PeriodType.THIS_MONTH
    if "last month" in q:
        period = PeriodType.LAST_MONTH
    elif "last week" in q:
        period = PeriodType.LAST_WEEK
    elif "this week" in q or "next week" in q:
        period = PeriodType.THIS_WEEK
    elif "yesterday" in q:
        period = PeriodType.YESTERDAY
    elif "today" in q:
        period = PeriodType.TODAY

    tools: List[ToolCallRequest] = []
    if any(k in q for k in ("revenue", "sales", "business", "performing", "profit", "branch")):
        tools.append(ToolCallRequest(tool_name="get_business_overview", arguments=ToolPeriodInput(period=period)))
    if any(k in q for k in ("customer", "retention", "inactive", "loyal", "segment")):
        tools.append(ToolCallRequest(tool_name="get_customer_retention_summary", arguments=ToolPeriodInput(period=period)))
    if any(k in q for k in ("appointment", "booking", "peak", "cancel", "no-show", "forecast", "next week")):
        if "forecast" in q or "expect" in q or "next week" in q:
            tools.append(ToolCallRequest(tool_name="get_appointment_forecast", arguments=ToolPeriodInput(period=period, horizon_days=7)))
        else:
            tools.append(ToolCallRequest(tool_name="get_appointment_overview", arguments=ToolPeriodInput(period=period)))
    if any(k in q for k in ("inventory", "stock", "reorder", "slow", "run out", "product")):
        tools.append(ToolCallRequest(tool_name="get_inventory_overview", arguments=ToolPeriodInput(period=period)))
        tools.append(ToolCallRequest(tool_name="get_low_stock_items", arguments=ToolPeriodInput(period=period)))

    if not tools:
        tools.append(ToolCallRequest(tool_name="get_business_overview", arguments=ToolPeriodInput(period=period)))

    return AssistantPlanOutput(selected_tools=tools[:MAX_TOOL_CALLS_PER_REQUEST])


_CURRENCY_NUM_RE = re.compile(r"(?:₹|INR|Rs\.?)\s*([0-9][0-9,]*(?:\.[0-9]+)?)", re.IGNORECASE)
_PERCENT_NUM_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*%")
_DOMAIN_NUM_RE = re.compile(
    r"\b([0-9][0-9,]*(?:\.[0-9]+)?)\s+(?:appointments?|bookings?|customers?|clients?|units?|bottles?|items?|products?|invoices?|days?|visits?)\b",
    re.IGNORECASE,
)
_GENERAL_NUM_RE = re.compile(r"\b([0-9][0-9,]*(?:\.[0-9]+)?)\b")
_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_TIME_RE = re.compile(r"\b\d{1,2}:\d{2}\b")


def _detect_evidence_conflict(answer_text: str, facts: List[VerifiedFact]) -> Optional[str]:
    """
    Detect any currency, percentage, count/quantity, or unsupported numeric claim
    in the AI narrative that does not match an authoritative backend VerifiedFact.
    Returns a descriptive conflict reason, or None if consistent.
    """
    verified_nums: List[float] = [
        float(f.value) for f in facts if isinstance(f.value, (int, float))
    ]

    def _matches_verified(num: float) -> bool:
        return any(abs(num - v) <= 0.05 or abs(num - round(v)) <= 0.01 for v in verified_nums)

    cleaned = _TIME_RE.sub(" ", _ISO_DATE_RE.sub(" ", answer_text))

    for pattern, label in (
        (_CURRENCY_NUM_RE, "currency"),
        (_PERCENT_NUM_RE, "percentage"),
        (_DOMAIN_NUM_RE, "metric count/quantity"),
    ):
        for m in pattern.finditer(cleaned):
            raw = m.group(1).replace(",", "")
            try:
                num = float(raw)
            except Exception:
                continue
            if not verified_nums or not _matches_verified(num):
                return f"AI narrative contained unverified or conflicting {label} figure '{m.group(0).strip()}'."

    # Catch standalone unsupported numbers >= 4 (excluding years 2020-2035)
    for m in _GENERAL_NUM_RE.finditer(cleaned):
        raw = m.group(1).replace(",", "")
        try:
            num = float(raw)
        except Exception:
            continue
        if 2020 <= num <= 2035:
            continue
        if num >= 4 and (not verified_nums or not _matches_verified(num)):
            return f"AI narrative contained unsupported numeric claim '{m.group(1)}'."

    return None


def _validate_recommendations(
    recs: List[AssistantRecommendation],
    valid_metric_ids: set,
) -> List[AssistantRecommendation]:
    """Filter out fabricated metric references so recommendations only cite verified backend metrics."""
    cleaned: List[AssistantRecommendation] = []
    for r in recs:
        valid_refs = [m for m in r.supporting_metric_ids if m in valid_metric_ids]
        cleaned.append(
            AssistantRecommendation(
                text=r.text,
                supporting_metric_ids=valid_refs,
                priority=r.priority,
            )
        )
    return cleaned


def run_assistant_chat(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    message: str,
    conversation_id: Optional[str] = None,
    requested_branch_id: Optional[str] = None,
    raw_payload: Optional[Dict[str, Any]] = None,
    orchestrator: Optional[AIOrchestrator] = None,
) -> AssistantChatResponse:
    """
    Execute an authenticated, authorized, bounded, evidence-backed conversational
    AI Assistant turn.
    """
    if raw_payload:
        reject_client_assistant_overrides(raw_payload)

    clean_msg = (message or "").strip()
    if not clean_msg:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Message cannot be empty.",
        )
    if len(clean_msg) > MAX_USER_MESSAGE_CHARS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Message exceeds maximum length of {MAX_USER_MESSAGE_CHARS} characters.",
        )

    authorized_branch_id = authorize_assistant_access(
        db=db,
        user=user,
        salon=salon,
        requested_branch_id=requested_branch_id,
    )

    store = get_conversation_store()
    session = store.get_or_create(
        salon_id=salon.id,
        user_id=user.id,
        branch_scope=authorized_branch_id,
        conversation_id=conversation_id,
    )

    history_turns = [
        {"role": m.role, "content": m.content[:400]}
        for m in session.messages[-6:]
    ]

    orch = orchestrator or AIOrchestrator()
    started = time.monotonic()
    ai_provider: Optional[str] = None
    ai_status: str = "success"
    limitations: List[str] = []

    # ── Stage 1: Tool selection ─────────────────────────────────────────────
    plan: Optional[AssistantPlanOutput] = None
    try:
        plan_res = orch.generate(
            db=db,
            user=user,
            salon=salon,
            feature=AIFeature.ASSISTANT,
            user_prompt=clean_msg,
            context={
                "available_tools": get_tool_catalogue_summary(),
                "recent_history": history_turns,
                "branch_scope": authorized_branch_id or "SALON_WIDE",
            },
            requested_branch_id=authorized_branch_id,
            output_schema_override=AssistantPlanOutput,
            prompt_id_override="assistant.tool_selection",
        )
        plan = plan_res.content
        ai_provider = plan_res.provider
    except AIProviderError as exc:
        ai_status = "unavailable"
        limitations.append(f"AI planner unavailable ({exc.code.value}); used deterministic keyword routing.")
        plan = _heuristic_fallback_plan(clean_msg)
    except Exception:
        ai_status = "unavailable"
        limitations.append("AI planner unavailable; used deterministic keyword routing.")
        plan = _heuristic_fallback_plan(clean_msg)

    if plan.clarification_needed and plan.clarification_question:
        msg_id = store.append_turn(
            session=session,
            user_text=clean_msg,
            assistant_text=plan.clarification_question,
            used_tools=[],
        )
        return AssistantChatResponse(
            conversation_id=session.conversation_id,
            message_id=msg_id,
            answer=plan.clarification_question,
            ai_status="clarification",
            ai_provider=ai_provider,
            generated_at=datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z",
        )

    # ── Bounded Tool Execution Loop (deduplicated) ──────────────────────────
    tool_results: Dict[str, Any] = {}
    all_facts: List[VerifiedFact] = []
    used_tools: List[str] = []
    seen_calls: set = set()

    for idx, call in enumerate(plan.selected_tools[:MAX_TOOL_CALLS_PER_REQUEST]):
        if idx >= MAX_ORCHESTRATION_ITERATIONS * MAX_TOOL_CALLS_PER_REQUEST:
            break
        if (time.monotonic() - started) > MAX_EXECUTION_SECONDS:
            limitations.append("Execution time limit reached; partial tool results returned.")
            ai_status = "partial"
            break

        sig = (
            call.tool_name,
            call.arguments.period.value,
            call.arguments.start_date,
            call.arguments.end_date,
            call.arguments.horizon_days,
        )
        if sig in seen_calls:
            continue
        seen_calls.add(sig)

        try:
            payload, facts = execute_approved_tool(
                db=db,
                user=user,
                salon=salon,
                authorized_branch_id=authorized_branch_id,
                request=call,
            )
            tool_results[call.tool_name] = payload
            all_facts.extend(facts)
            used_tools.append(call.tool_name)
        except ToolExecutionError as exc:
            limitations.append(f"Tool '{call.tool_name}' rejected: {exc.message}")
            ai_status = "partial"
        except Exception:
            limitations.append(f"Tool '{call.tool_name}' failed during execution; figures omitted.")
            ai_status = "partial"

    # ── Stage 2: Evidence-backed synthesis ──────────────────────────────────
    synthesis: Optional[AssistantSynthesisOutput] = None
    if ai_status != "unavailable":
        try:
            synth_res = orch.generate(
                db=db,
                user=user,
                salon=salon,
                feature=AIFeature.ASSISTANT,
                user_prompt=clean_msg,
                context={
                    "tool_results": tool_results,
                    "verified_metric_ids": [f.metric_id for f in all_facts],
                    "recent_history": history_turns,
                    "limitations": limitations,
                },
                requested_branch_id=authorized_branch_id,
                output_schema_override=AssistantSynthesisOutput,
                prompt_id_override="assistant.final_response",
            )
            synthesis = synth_res.content
            ai_provider = synth_res.provider
        except AIProviderError as exc:
            ai_status = "unavailable"
            limitations.append(f"AI synthesis unavailable ({exc.code.value}); returning verified backend facts only.")
        except Exception:
            ai_status = "unavailable"
            limitations.append("AI synthesis unavailable; returning verified backend facts only.")

    if synthesis is not None:
        valid_ids = {f.metric_id for f in all_facts}
        cleaned_recs = _validate_recommendations(synthesis.recommendations, valid_ids)
        combined_limitations = list(dict.fromkeys(limitations + synthesis.limitations))
        conflict_reason = _detect_evidence_conflict(synthesis.answer, all_facts)
        if conflict_reason:
            ai_status = "partial"
            combined_limitations.append(
                f"{conflict_reason} Authoritative backend figures in 'facts' govern."
            )
            if all_facts:
                fact_lines = ", ".join(f"{f.label}: {f.formatted_value}" for f in all_facts[:5])
                answer_text = f"Verified backend figures: {fact_lines}."
            else:
                answer_text = "No verified backend figures were retrieved to support numeric claims."
            observations = []
        else:
            answer_text = synthesis.answer
            observations = synthesis.observations
    else:
        cleaned_recs = []
        combined_limitations = limitations
        observations = []
        if all_facts:
            fact_lines = ", ".join(f"{f.label}: {f.formatted_value}" for f in all_facts[:5])
            answer_text = f"AI narrative synthesis is unavailable. Verified backend figures: {fact_lines}."
        else:
            answer_text = "AI narrative synthesis is currently unavailable and no matching metrics were retrieved."

    msg_id = store.append_turn(
        session=session,
        user_text=clean_msg,
        assistant_text=answer_text,
        used_tools=used_tools,
    )

    return AssistantChatResponse(
        conversation_id=session.conversation_id,
        message_id=msg_id,
        answer=answer_text,
        facts=all_facts,
        observations=observations,
        recommendations=cleaned_recs,
        limitations=combined_limitations,
        used_tools=used_tools,
        ai_status=ai_status,
        ai_provider=ai_provider,
        generated_at=datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z",
    )
