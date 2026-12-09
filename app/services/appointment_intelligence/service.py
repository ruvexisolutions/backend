"""S2-04 AI Appointment Intelligence orchestration & TTL-cached service."""

import json
from typing import Any, Dict, Optional
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.models import SalonModel, UserModel
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai.schemas import AIFeature, AIProviderError
from app.services.appointment_intelligence.config import (
    AI_CACHE_TTL_SECONDS,
    FORECAST_CACHE_TTL_SECONDS,
    FORECAST_METHOD_VERSION,
    METRICS_CACHE_TTL_SECONDS,
    SUPPORTED_HORIZONS,
)
from app.services.appointment_intelligence.forecasting import (
    compute_appointment_demand_forecast,
)
from app.services.appointment_intelligence.metrics import (
    compute_appointment_intelligence_data,
)
from app.services.appointment_intelligence.schemas import (
    AppointmentIntelligenceAIOutput,
)
from app.services.insights.cache import insights_cache
from app.services.insights.periods import PeriodType, resolve_reporting_period


def _require_authorized_manager(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    requested_branch_id: Optional[str],
) -> Optional[str]:
    from app.api.v1.router import is_manager_or_admin, resolve_authorized_branch_id

    if not is_manager_or_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: Appointment Intelligence is available only to salon owners and managers.",
        )
    return resolve_authorized_branch_id(user, salon.id, requested_branch_id, db)


def get_cached_or_compute_appointment_metrics(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    period_type: PeriodType = PeriodType.THIS_MONTH,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    requested_branch_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Returns deterministic appointment analytics (no AI call)."""
    effective_branch = _require_authorized_manager(db, user, salon, requested_branch_id)
    is_branch_scoped = effective_branch is not None
    period = resolve_reporting_period(period_type, start_date=start_date, end_date=end_date)

    cache_key = insights_cache.build_key(
        tenant_id=salon.id,
        branch_scope=effective_branch,
        period_type=period.period_type.value,
        start_date=period.start_date,
        end_date=period.end_date,
        feature="appointment_intelligence_metrics",
    )
    cached = insights_cache.get(cache_key)
    if cached is not None:
        return cached

    data = compute_appointment_intelligence_data(
        db=db,
        salon=salon,
        effective_branch_id=effective_branch,
        is_branch_scoped=is_branch_scoped,
        period=period,
    )
    insights_cache.set(cache_key, data, ttl_seconds=METRICS_CACHE_TTL_SECONDS)
    return data


def get_cached_or_compute_forecast(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    horizon_days: int = 7,
    requested_branch_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Returns deterministic demand forecast + backtest (no AI call)."""
    if horizon_days not in SUPPORTED_HORIZONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported forecast horizon '{horizon_days}'. Supported horizons: {SUPPORTED_HORIZONS}.",
        )

    effective_branch = _require_authorized_manager(db, user, salon, requested_branch_id)
    is_branch_scoped = effective_branch is not None

    cache_key = insights_cache.build_key(
        tenant_id=salon.id,
        branch_scope=effective_branch,
        period_type=f"horizon_{horizon_days}",
        start_date="",
        end_date="",
        feature="appointment_intelligence_forecast",
        version=FORECAST_METHOD_VERSION,
    )
    cached = insights_cache.get(cache_key)
    if cached is not None:
        return cached

    forecast = compute_appointment_demand_forecast(
        db=db,
        salon=salon,
        effective_branch_id=effective_branch,
        is_branch_scoped=is_branch_scoped,
        horizon_days=horizon_days,
    ).model_dump()
    insights_cache.set(cache_key, forecast, ttl_seconds=FORECAST_CACHE_TTL_SECONDS)
    return forecast


def generate_appointment_intelligence(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    period_type: PeriodType = PeriodType.THIS_MONTH,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    requested_branch_id: Optional[str] = None,
    horizon_days: int = 7,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Generates combined deterministic metrics + deterministic forecast + AI commentary
    via S2-01 AIOrchestrator (OpenAI/Gemini). Falls back gracefully if AI is unavailable.
    """
    if horizon_days not in SUPPORTED_HORIZONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported forecast horizon '{horizon_days}'. Supported horizons: {SUPPORTED_HORIZONS}.",
        )

    effective_branch = _require_authorized_manager(db, user, salon, requested_branch_id)
    period = resolve_reporting_period(period_type, start_date=start_date, end_date=end_date)

    ai_cache_key = insights_cache.build_key(
        tenant_id=salon.id,
        branch_scope=effective_branch,
        period_type=f"{period.period_type.value}_h{horizon_days}",
        start_date=period.start_date,
        end_date=period.end_date,
        feature="appointment_intelligence_ai",
        version=FORECAST_METHOD_VERSION,
    )
    if not force_refresh:
        cached = insights_cache.get(ai_cache_key)
        if cached is not None:
            return cached

    metrics_data = get_cached_or_compute_appointment_metrics(
        db=db,
        user=user,
        salon=salon,
        period_type=period_type,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=requested_branch_id,
    )
    forecast_data = get_cached_or_compute_forecast(
        db=db,
        user=user,
        salon=salon,
        horizon_days=horizon_days,
        requested_branch_id=requested_branch_id,
    )

    ai_payload = {
        **metrics_data["ai_context"],
        "forecast_summary": {
            "horizon_days": forecast_data["horizon_days"],
            "status": forecast_data["status"],
            "sufficient_data": forecast_data["sufficient_data"],
            "method_id": forecast_data["method_id"],
            "predicted_total_appointments": forecast_data["predicted_total_appointments"],
            "historical_baseline_total": forecast_data["historical_baseline_total"],
            "trend_multiplier": forecast_data["trend_multiplier"],
            "backtest_mae": forecast_data["backtest"].get("mae"),
        },
    }

    ai_output: Optional[AppointmentIntelligenceAIOutput] = None
    ai_error: Optional[str] = None
    ai_provider: Optional[str] = None

    try:
        orchestrator = AIOrchestrator()
        prompt_data = json.dumps(ai_payload, ensure_ascii=False, default=str)
        result = orchestrator.generate(
            db=db,
            user=user,
            salon=salon,
            feature=AIFeature.APPOINTMENT_INTELLIGENCE,
            user_prompt=prompt_data,
            requested_branch_id=effective_branch,
            output_schema_override=AppointmentIntelligenceAIOutput,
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
        "forecast": forecast_data,
        "ai_insights": ai_output.model_dump() if ai_output else None,
        "ai_provider": ai_provider,
        "ai_available": ai_output is not None,
        "ai_error": ai_error,
    }
    if ai_output is not None:
        insights_cache.set(ai_cache_key, response, ttl_seconds=AI_CACHE_TTL_SECONDS)
    return response
