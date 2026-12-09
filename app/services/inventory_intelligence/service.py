"""S2-05 AI Inventory Intelligence orchestration & TTL-cached service."""

import json
from typing import Any, Dict, List, Optional
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.models import SalonModel, UserModel
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai.schemas import AIFeature, AIProviderError
from app.services.insights.cache import insights_cache
from app.services.insights.periods import PeriodType, resolve_reporting_period
from app.services.inventory_intelligence.config import (
    AI_CACHE_TTL_SECONDS,
    FORECAST_CACHE_TTL_SECONDS,
    FORECAST_METHOD_VERSION,
    METRICS_CACHE_TTL_SECONDS,
    SUPPORTED_HORIZONS,
)
from app.services.inventory_intelligence.forecasting import (
    compute_inventory_depletion_forecasts,
)
from app.services.inventory_intelligence.metrics import (
    compute_inventory_intelligence_data,
)
from app.services.inventory_intelligence.schemas import (
    InventoryIntelligenceAIOutput,
)


def _require_manager(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    requested_branch_id: Optional[str] = None,
) -> Optional[str]:
    from app.api.v1.router import is_manager_or_admin, resolve_authorized_branch_id

    if not is_manager_or_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: Inventory Intelligence is available only to salon owners and managers.",
        )
    return resolve_authorized_branch_id(user, salon.id, requested_branch_id, db)


def get_cached_or_compute_inventory_metrics(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    period_type: PeriodType = PeriodType.THIS_MONTH,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    requested_branch_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Returns deterministic salon-wide inventory intelligence (no AI call)."""
    effective_branch = _require_manager(db, user, salon, requested_branch_id)
    is_branch_scoped = effective_branch is not None
    period = resolve_reporting_period(period_type, start_date=start_date, end_date=end_date)

    cache_key = insights_cache.build_key(
        tenant_id=salon.id,
        branch_scope=effective_branch or "SALON_WIDE",
        period_type=period.period_type.value,
        start_date=period.start_date,
        end_date=period.end_date,
        feature="inventory_intelligence_metrics",
    )
    cached = insights_cache.get(cache_key)
    if cached is not None:
        return cached

    data = compute_inventory_intelligence_data(
        db=db,
        salon=salon,
        period=period,
        is_branch_scoped=is_branch_scoped,
        effective_branch_id=effective_branch,
    )
    insights_cache.set(cache_key, data, ttl_seconds=METRICS_CACHE_TTL_SECONDS)
    return data


def get_cached_or_compute_inventory_forecasts(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    horizon_days: int = 14,
    requested_branch_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Returns deterministic depletion forecasts for all inventory items in salon."""
    if horizon_days not in SUPPORTED_HORIZONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported forecast horizon '{horizon_days}'. Supported horizons: {SUPPORTED_HORIZONS}.",
        )

    effective_branch = _require_manager(db, user, salon, requested_branch_id)
    cache_key = insights_cache.build_key(
        tenant_id=salon.id,
        branch_scope=effective_branch or "SALON_WIDE",
        period_type=f"horizon_{horizon_days}",
        start_date="",
        end_date="",
        feature="inventory_intelligence_forecast",
        version=FORECAST_METHOD_VERSION,
    )
    cached = insights_cache.get(cache_key)
    if cached is not None:
        return cached

    forecasts = compute_inventory_depletion_forecasts(
        db=db,
        salon=salon,
        horizon_days=horizon_days,
    )
    insights_cache.set(cache_key, forecasts, ttl_seconds=FORECAST_CACHE_TTL_SECONDS)
    return forecasts


def generate_inventory_intelligence(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    period_type: PeriodType = PeriodType.THIS_MONTH,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    requested_branch_id: Optional[str] = None,
    horizon_days: int = 14,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Generates combined deterministic inventory metrics + depletion forecasts +
    S2-01 AIOrchestrator advisory commentary. Falls back gracefully if AI is unavailable.
    """
    if horizon_days not in SUPPORTED_HORIZONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported forecast horizon '{horizon_days}'. Supported horizons: {SUPPORTED_HORIZONS}.",
        )

    effective_branch = _require_manager(db, user, salon, requested_branch_id)
    period = resolve_reporting_period(period_type, start_date=start_date, end_date=end_date)

    ai_cache_key = insights_cache.build_key(
        tenant_id=salon.id,
        branch_scope=effective_branch or "SALON_WIDE",
        period_type=f"{period.period_type.value}_h{horizon_days}",
        start_date=period.start_date,
        end_date=period.end_date,
        feature="inventory_intelligence_ai",
        version=FORECAST_METHOD_VERSION,
    )
    if not force_refresh:
        cached = insights_cache.get(ai_cache_key)
        if cached is not None:
            return cached

    metrics_data = get_cached_or_compute_inventory_metrics(
        db=db,
        user=user,
        salon=salon,
        period_type=period_type,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=requested_branch_id,
    )
    forecasts = get_cached_or_compute_inventory_forecasts(
        db=db,
        user=user,
        salon=salon,
        horizon_days=horizon_days,
        requested_branch_id=requested_branch_id,
    )

    ai_payload = {
        **metrics_data["ai_context"],
        "depletion_forecasts_sample": [
            {
                "item_id": f["item_id"],
                "name": f["name"],
                "status": f["status"],
                "current_stock": f["current_stock"],
                "avg_daily_consumption": f["avg_daily_consumption"],
                "estimated_days_until_stockout": f["estimated_days_until_stockout"],
            }
            for f in forecasts[:15]
        ],
    }

    ai_output: Optional[InventoryIntelligenceAIOutput] = None
    ai_error: Optional[str] = None
    ai_provider: Optional[str] = None

    try:
        orchestrator = AIOrchestrator()
        prompt_data = json.dumps(ai_payload, ensure_ascii=False, default=str)
        result = orchestrator.generate(
            db=db,
            user=user,
            salon=salon,
            feature=AIFeature.INVENTORY_INTELLIGENCE,
            user_prompt=prompt_data,
            requested_branch_id=effective_branch,
            output_schema_override=InventoryIntelligenceAIOutput,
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
        "forecasts": forecasts,
        "ai_insights": ai_output.model_dump() if ai_output else None,
        "ai_provider": ai_provider,
        "ai_available": ai_output is not None,
        "ai_error": ai_error,
    }
    if ai_output is not None:
        insights_cache.set(ai_cache_key, response, ttl_seconds=AI_CACHE_TTL_SECONDS)
    return response
