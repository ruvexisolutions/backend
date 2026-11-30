"""S2-02 AI Business Insights API Router (/api/v1/ai/insights/*)."""

from typing import Any, Dict, Optional
from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.router import get_current_user_and_salon
from app.core.database import get_db
from app.core.models import SalonModel, UserModel
from app.services.insights.periods import PeriodType
from app.services.insights.service import generate_business_insights, get_cached_or_compute_metrics

insights_router = APIRouter(prefix="/api/v1/ai/insights", tags=["AI Business Insights"])


@insights_router.get("/overview")
def get_insights_overview(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    """Returns deterministic verified business metrics without requiring an AI provider call."""
    user, salon = context
    data = get_cached_or_compute_metrics(
        db=db,
        user=user,
        salon=salon,
        period_type=period,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=branch_id,
    )
    return {
        "salonId": data["salon_id"],
        "branchId": data["effective_branch_id"],
        "isBranchScopedManager": data["is_branch_scoped_manager"],
        "period": data["period"],
        "metrics": data["metrics"],
        "paymentDistribution": data["payment_distribution"],
        "customerTrends": data["customer_trends"],
        "dataQuality": data["data_quality"],
        "generatedAt": data["generated_at"],
    }


@insights_router.get("/trends")
def get_insights_trends(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    """Returns daily sales and booking trends for the authorized salon/branch."""
    user, salon = context
    data = get_cached_or_compute_metrics(
        db=db,
        user=user,
        salon=salon,
        period_type=period,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=branch_id,
    )
    return {
        "salonId": data["salon_id"],
        "branchId": data["effective_branch_id"],
        "period": data["period"],
        "dailyTrends": data["daily_trends"],
        "appointmentTrends": data["appointment_trends"],
        "generatedAt": data["generated_at"],
    }


@insights_router.get("/services")
def get_insights_services(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    """Returns verified service popularity, sales contribution, and declining services."""
    user, salon = context
    data = get_cached_or_compute_metrics(
        db=db,
        user=user,
        salon=salon,
        period_type=period,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=branch_id,
    )
    return {
        "salonId": data["salon_id"],
        "branchId": data["effective_branch_id"],
        "period": data["period"],
        "servicePerformance": data["service_performance"],
        "generatedAt": data["generated_at"],
    }


@insights_router.get("/branches")
def get_insights_branches(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    """Returns authorized branch performance comparison (branch-scoped managers see only their branch)."""
    user, salon = context
    data = get_cached_or_compute_metrics(
        db=db,
        user=user,
        salon=salon,
        period_type=period,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=branch_id,
    )
    return {
        "salonId": data["salon_id"],
        "branchId": data["effective_branch_id"],
        "isBranchScopedManager": data["is_branch_scoped_manager"],
        "period": data["period"],
        "branchComparisons": data["branch_comparisons"],
        "generatedAt": data["generated_at"],
    }


@insights_router.post("/generate")
def post_generate_business_insights(
    payload: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    """
    Returns full deterministic Business Insights enriched with S2-01 AIOrchestrator commentary.
    If AI is disabled or unavailable, still returns verified deterministic metrics with explicit aiStatus.
    """
    user, salon = context
    raw_period = str(payload.get("period") or PeriodType.THIS_MONTH.value).strip().lower()
    try:
        period_type = PeriodType(raw_period)
    except ValueError:
        from fastapi import HTTPException, status
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid reporting period.")

    start_date = payload.get("startDate") or payload.get("start_date")
    end_date = payload.get("endDate") or payload.get("end_date")
    branch_id = payload.get("branchId") or payload.get("branch_id")
    force_refresh = bool(payload.get("forceRefresh", False))

    result = generate_business_insights(
        db=db,
        user=user,
        salon=salon,
        period_type=period_type,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=branch_id,
        raw_payload=payload,
        force_refresh=force_refresh,
    )
    return {
        "salonId": result["salon_id"],
        "branchId": result["effective_branch_id"],
        "isBranchScopedManager": result["is_branch_scoped_manager"],
        "period": result["period"],
        "metrics": result["metrics"],
        "paymentDistribution": result["payment_distribution"],
        "dailyTrends": result["daily_trends"],
        "appointmentTrends": result["appointment_trends"],
        "servicePerformance": result["service_performance"],
        "branchComparisons": result["branch_comparisons"],
        "customerTrends": result["customer_trends"],
        "dataQuality": result["data_quality"],
        "aiStatus": result["ai_status"],
        "aiMessage": result["ai_message"],
        "aiInsights": result["ai_insights"],
        "aiMeta": result["ai_meta"],
        "cacheHit": result["cache_hit"],
        "generatedAt": result["generated_at"],
    }
