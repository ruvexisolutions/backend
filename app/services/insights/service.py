"""AI Business Insights generation service using S2-01 AIOrchestrator."""

import json
from typing import Any, Dict, Optional
from sqlalchemy.orm import Session

from app.core.models import SalonModel, UserModel
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai.schemas import AIErrorCode, AIFeature, AIProviderError
from app.services.insights.cache import insights_cache
from app.services.insights.metrics import compute_business_insights_data
from app.services.insights.periods import PeriodType, resolve_reporting_period
from app.services.insights.schemas import BusinessInsightsAIOutput


METRICS_CACHE_TTL_SECONDS = 120
AI_INSIGHTS_CACHE_TTL_SECONDS = 300


def get_cached_or_compute_metrics(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    period_type: PeriodType,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    requested_branch_id: Optional[str] = None,
) -> Dict[str, Any]:
    from app.api.v1.router import is_manager_or_admin, resolve_authorized_branch_id
    from fastapi import HTTPException, status

    if not is_manager_or_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: Business Insights are available only to salon owners and managers.",
        )

    effective_branch = resolve_authorized_branch_id(user, salon.id, requested_branch_id, db)
    period = resolve_reporting_period(period_type, start_date=start_date, end_date=end_date)
    cache_key = insights_cache.build_key(
        tenant_id=salon.id,
        branch_scope=effective_branch,
        period_type=period.period_type.value,
        start_date=period.start_date,
        end_date=period.end_date,
        feature="deterministic_metrics",
    )
    cached = insights_cache.get(cache_key)
    if cached is not None:
        return cached

    data = compute_business_insights_data(
        db=db,
        user=user,
        salon=salon,
        period=period,
        requested_branch_id=requested_branch_id,
    )
    insights_cache.set(cache_key, data, ttl_seconds=METRICS_CACHE_TTL_SECONDS)
    return data


def _build_minimal_ai_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    """Builds strictly aggregated, PII-free payload for AI interpretation."""
    return {
        "period": data["period"],
        "metrics": {
            k: {
                "metric_id": v["metric_id"],
                "value": v["value"],
                "previous_value": v["previous_value"],
                "change_percent": v["change_percent"],
                "unit": v["unit"],
            }
            for k, v in data["metrics"].items()
        },
        "payment_distribution": data["payment_distribution"],
        "appointment_trends": data["appointment_trends"],
        "top_services": data["service_performance"]["top_services"][:5],
        "declining_services": data["service_performance"]["declining_services"][:3],
        "branch_comparisons": data["branch_comparisons"]["branches"][:5],
        "customer_trends": data["customer_trends"],
        "data_quality": data["data_quality"],
    }


def _filter_valid_metric_refs(ai_out: Dict[str, Any], valid_ids: set[str]) -> Dict[str, Any]:
    """Ensures every metric_id referenced by AI exists in deterministic backend metrics."""
    observations = []
    for obs in ai_out.get("observations", []):
        refs = [m for m in obs.get("metric_ids", []) if m in valid_ids]
        observations.append({**obs, "metric_ids": refs})

    recommendations = []
    for rec in ai_out.get("recommendations", []):
        refs = [m for m in rec.get("metric_ids", []) if m in valid_ids]
        recommendations.append({**rec, "metric_ids": refs})

    return {
        **ai_out,
        "observations": observations,
        "recommendations": recommendations,
    }


def generate_business_insights(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    period_type: PeriodType,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    requested_branch_id: Optional[str] = None,
    raw_payload: Optional[Dict[str, Any]] = None,
    orchestrator: Optional[AIOrchestrator] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Computes deterministic business metrics and optionally enriches them with
    S2-01 AIOrchestrator commentary. Never fabricates AI output on provider failure.
    """
    data = get_cached_or_compute_metrics(
        db=db,
        user=user,
        salon=salon,
        period_type=period_type,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=requested_branch_id,
    )

    effective_branch = data["effective_branch_id"]
    p = data["period"]
    ai_cache_key = insights_cache.build_key(
        tenant_id=salon.id,
        branch_scope=effective_branch,
        period_type=p["type"],
        start_date=p["start_date"],
        end_date=p["end_date"],
        feature="business_insights_ai",
        version="1.0.0",
    )

    if not force_refresh:
        cached_ai = insights_cache.get(ai_cache_key)
        if cached_ai is not None:
            return {**data, **cached_ai, "cache_hit": True}

    orch = orchestrator or AIOrchestrator()
    minimal_context = _build_minimal_ai_payload(data)
    valid_ids = set(data["metrics"].keys())

    prompt_text = (
        "Analyze the verified salon metrics in AUTHORIZED_CONTEXT_SUMMARY. "
        "Provide an executive_summary, observations, and actionable recommendations referencing valid metric_ids. "
        "Do not invent or alter any numbers."
    )

    try:
        res = orch.generate(
            db=db,
            user=user,
            salon=salon,
            feature=AIFeature.BUSINESS_INSIGHTS,
            user_prompt=prompt_text,
            context=minimal_context,
            requested_branch_id=requested_branch_id,
            raw_payload=raw_payload,
            output_schema_override=BusinessInsightsAIOutput,
            prompt_id_override="business_insights.executive_summary",
        )
        cleaned_ai = _filter_valid_metric_refs(res.output, valid_ids)
        ai_envelope = {
            "ai_status": "available",
            "ai_message": None,
            "ai_insights": cleaned_ai,
            "ai_meta": {
                "provider": res.provider,
                "model": res.model,
                "prompt_id": res.prompt_id,
                "prompt_version": res.prompt_version,
                "fallback_used": res.fallback_used,
                "usage": res.usage.model_dump(),
            },
        }
        insights_cache.set(ai_cache_key, ai_envelope, ttl_seconds=AI_INSIGHTS_CACHE_TTL_SECONDS)
        return {**data, **ai_envelope, "cache_hit": False}
    except AIProviderError as exc:
        if exc.code == AIErrorCode.FORBIDDEN:
            from fastapi import HTTPException
            raise HTTPException(status_code=exc.http_status, detail=exc.message)
        status_map = {
            AIErrorCode.AI_DISABLED: "disabled",
            AIErrorCode.QUOTA_EXCEEDED: "quota_exceeded",
            AIErrorCode.TIMEOUT: "timeout",
        }
        return {
            **data,
            "ai_status": status_map.get(exc.code, "unavailable"),
            "ai_message": exc.message,
            "ai_insights": None,
            "ai_meta": None,
            "cache_hit": False,
        }
