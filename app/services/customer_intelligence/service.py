"""S2-03 AI Customer Intelligence generation service using S2-01 AIOrchestrator.

Privacy rule: This service builds AI prompts from anonymised context ONLY.
CustomerModel.name, .phone, .email, .allergies, .formula_notes, .patch_test_status,
.birthday, .gender are NEVER included in AI payloads.
"""

import json
from typing import Any, Dict, Optional
from sqlalchemy.orm import Session

from app.core.models import SalonModel, UserModel
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai.schemas import AIFeature, AIProviderError
from app.services.insights.cache import insights_cache
from app.services.customer_intelligence.config import (
    AI_CACHE_TTL_SECONDS,
    METRICS_CACHE_TTL_SECONDS,
)
from app.services.customer_intelligence.metrics import compute_customer_intelligence_data
from app.services.customer_intelligence.schemas import CustomerIntelligenceAIOutput


def get_cached_or_compute_customer_intelligence(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    requested_branch_id: Optional[str] = None,
    period_start: Optional[str] = None,
    period_end: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Returns deterministic customer intelligence metrics (no AI call).
    Requires owner or manager role.
    """
    from app.api.v1.router import is_manager_or_admin, resolve_authorized_branch_id
    from fastapi import HTTPException, status

    if not is_manager_or_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: Customer Intelligence is available only to salon owners and managers.",
        )

    effective_branch = resolve_authorized_branch_id(user, salon.id, requested_branch_id, db)
    is_branch_scoped = effective_branch is not None

    cache_key = insights_cache.build_key(
        tenant_id=salon.id,
        branch_scope=effective_branch,
        period_type=period_start or "all",
        start_date=period_start or "",
        end_date=period_end or "",
        feature="customer_intelligence_metrics",
    )
    cached = insights_cache.get(cache_key)
    if cached is not None:
        return cached

    # Parse period datetimes
    from datetime import datetime
    ps = None
    pe = None
    if period_start:
        try:
            ps = datetime.fromisoformat(period_start)
        except Exception:
            pass
    if period_end:
        try:
            pe = datetime.fromisoformat(period_end)
        except Exception:
            pass

    data = compute_customer_intelligence_data(
        db=db,
        salon_id=salon.id,
        effective_branch_id=effective_branch,
        is_branch_scoped=is_branch_scoped,
        period_start=ps,
        period_end=pe,
    )
    insights_cache.set(cache_key, data, ttl_seconds=METRICS_CACHE_TTL_SECONDS)
    return data


def generate_customer_intelligence(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    requested_branch_id: Optional[str] = None,
    period_start: Optional[str] = None,
    period_end: Optional[str] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Generates full AI-enriched customer intelligence.
    1. Compute deterministic metrics.
    2. Build privacy-safe AI context.
    3. Call AIOrchestrator for CustomerIntelligenceAIOutput.
    4. Return combined response.
    """
    from app.api.v1.router import resolve_authorized_branch_id
    from fastapi import HTTPException, status

    if not hasattr(user, 'role') or not _is_manager_or_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: Customer Intelligence is available only to salon owners and managers.",
        )

    effective_branch = resolve_authorized_branch_id(user, salon.id, requested_branch_id, db)

    ai_cache_key = insights_cache.build_key(
        tenant_id=salon.id,
        branch_scope=effective_branch,
        period_type=period_start or "all",
        start_date=period_start or "",
        end_date=period_end or "",
        feature="customer_intelligence_ai",
    )
    if not force_refresh:
        cached = insights_cache.get(ai_cache_key)
        if cached is not None:
            return cached

    # Compute metrics
    metrics_data = get_cached_or_compute_customer_intelligence(
        db=db,
        user=user,
        salon=salon,
        requested_branch_id=requested_branch_id,
        period_start=period_start,
        period_end=period_end,
    )

    ai_context = metrics_data.get("ai_context", {})
    ai_output: Optional[CustomerIntelligenceAIOutput] = None
    ai_error: Optional[str] = None
    ai_provider: Optional[str] = None

    try:
        orchestrator = AIOrchestrator()
        prompt_data = json.dumps(ai_context, ensure_ascii=False, default=str)
        result = orchestrator.generate(
            db=db,
            user=user,
            salon=salon,
            feature=AIFeature.CUSTOMER_INTELLIGENCE,
            user_prompt=prompt_data,
            requested_branch_id=effective_branch,
            output_schema_override=CustomerIntelligenceAIOutput,
        )
        ai_output = getattr(result, "output", None)
        if ai_output is None:
            ai_output = getattr(result, "content", None)
        ai_provider = getattr(result, "provider", None)
    except AIProviderError as e:
        ai_error = f"{e.code.value}: {e.message}"
    except Exception as e:
        ai_error = f"AI generation unavailable: {str(e)[:200]}"

    response = {
        **metrics_data,
        "ai_insights": ai_output.model_dump() if ai_output else None,
        "ai_provider": ai_provider,
        "ai_error": ai_error,
        "ai_available": ai_output is not None,
    }
    if ai_output is not None:
        insights_cache.set(ai_cache_key, response, ttl_seconds=AI_CACHE_TTL_SECONDS)
    return response


def _is_manager_or_admin(user: UserModel) -> bool:
    """Inline role check matching router.is_manager_or_admin."""
    return getattr(user, "role", "") in {"SALON_MANAGER", "MANAGER", "ADMIN", "SUPER_ADMIN"}
