"""S2-04 AI Appointment Intelligence API Router (/api/v1/ai/appointments/*)."""

from typing import Any, Dict, Optional
from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.router import get_current_user_and_salon
from app.core.database import get_db
from app.core.models import SalonModel, UserModel
from app.services.appointment_intelligence.service import (
    generate_appointment_intelligence,
    get_cached_or_compute_appointment_metrics,
    get_cached_or_compute_forecast,
)
from app.services.insights.periods import PeriodType

appointment_router = APIRouter(
    prefix="/api/v1/ai/appointments",
    tags=["AI Appointment Intelligence"],
)


@appointment_router.get("/overview")
def get_appointments_overview(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns deterministic appointment overview and status metrics without an AI call."""
    user, salon = context
    data = get_cached_or_compute_appointment_metrics(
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
        "isBranchScoped": data["is_branch_scoped"],
        "period": data["period"],
        "overview": data["overview"],
        "metrics": data["metrics"],
        "branchComparisons": data["branch_comparisons"],
        "dataQuality": data["data_quality"],
        "generatedAt": data["generated_at"],
    }


@appointment_router.get("/trends")
def get_appointments_trends(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns daily, weekday, and service booking trends (created vs scheduled separated)."""
    user, salon = context
    data = get_cached_or_compute_appointment_metrics(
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
        "weekdayDemand": data["weekday_demand"],
        "serviceTrends": data["service_trends"],
        "branchComparisons": data["branch_comparisons"],
        "dataQuality": data["data_quality"],
        "generatedAt": data["generated_at"],
    }


@appointment_router.get("/peak-hours")
def get_appointments_peak_hours(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns hourly demand buckets, peak hours, and low-demand windows."""
    user, salon = context
    data = get_cached_or_compute_appointment_metrics(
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
        "hourlyDemand": data["hourly_demand"],
        "weekdayDemand": data["weekday_demand"],
        "peakHours": data["peak_hours"],
        "lowDemandHours": data["low_demand_hours"],
        "branchComparisons": data["branch_comparisons"],
        "generatedAt": data["generated_at"],
    }


@appointment_router.get("/cancellations")
def get_appointments_cancellations(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns deterministic cancellation counts, rates, and branch/service breakdowns."""
    user, salon = context
    data = get_cached_or_compute_appointment_metrics(
        db=db,
        user=user,
        salon=salon,
        period_type=period,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=branch_id,
    )
    ov = data["overview"]
    return {
        "salonId": data["salon_id"],
        "branchId": data["effective_branch_id"],
        "period": data["period"],
        "cancelledCount": ov["cancelled_count"],
        "rescheduledCount": ov["rescheduled_count"],
        "cancellationRatePercent": ov["cancellation_rate_percent"],
        "branchComparisons": data["branch_comparisons"],
        "serviceTrends": data["service_trends"],
        "dailyTrends": data["daily_trends"],
        "generatedAt": data["generated_at"],
    }


@appointment_router.get("/no-shows")
def get_appointments_no_shows(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns confirmed no-show metrics separately from unknown past appointment outcomes."""
    user, salon = context
    data = get_cached_or_compute_appointment_metrics(
        db=db,
        user=user,
        salon=salon,
        period_type=period,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=branch_id,
    )
    ov = data["overview"]
    return {
        "salonId": data["salon_id"],
        "branchId": data["effective_branch_id"],
        "period": data["period"],
        "confirmedNoShowCount": ov["confirmed_no_show_count"],
        "unknownOutcomeCount": ov["unknown_outcome_count"],
        "noShowRatePercent": ov["no_show_rate_percent"],
        "branchComparisons": data["branch_comparisons"],
        "serviceTrends": data["service_trends"],
        "weekdayDemand": data["weekday_demand"],
        "generatedAt": data["generated_at"],
    }


@appointment_router.get("/capacity")
def get_appointments_capacity(
    period: PeriodType = Query(default=PeriodType.THIS_MONTH),
    start_date: Optional[str] = Query(default=None, alias="startDate"),
    end_date: Optional[str] = Query(default=None, alias="endDate"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns chair-window reference capacity, staff workload, and explicit shift-data limitations."""
    user, salon = context
    data = get_cached_or_compute_appointment_metrics(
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
        "capacity": data["capacity"],
        "peakHours": data["peak_hours"],
        "lowDemandHours": data["low_demand_hours"],
        "generatedAt": data["generated_at"],
    }


@appointment_router.get("/forecast")
def get_appointments_forecast(
    horizon_days: int = Query(default=7, alias="horizonDays"),
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Returns deterministic appointment demand forecast and holdout backtesting summary."""
    user, salon = context
    forecast = get_cached_or_compute_forecast(
        db=db,
        user=user,
        salon=salon,
        horizon_days=horizon_days,
        requested_branch_id=branch_id,
    )
    return {
        "salonId": salon.id,
        "branchId": branch_id,
        "forecast": forecast,
    }


@appointment_router.post("/generate")
def generate_ai_appointment_intelligence(
    payload: Dict[str, Any] = Body(default={}),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """
    Generates combined deterministic appointment metrics, demand forecast, and
    S2-01 AIOrchestrator advisory commentary. Falls back gracefully if AI is unavailable.
    """
    user, salon = context
    period_raw = payload.get("period", "this_month")
    try:
        period = PeriodType(period_raw)
    except Exception:
        period = PeriodType.THIS_MONTH

    start_date = payload.get("startDate")
    end_date = payload.get("endDate")
    branch_id = payload.get("branchId")
    horizon_days = int(payload.get("horizonDays", 7) or 7)
    force_refresh = bool(payload.get("forceRefresh", False))

    data = generate_appointment_intelligence(
        db=db,
        user=user,
        salon=salon,
        period_type=period,
        start_date=start_date,
        end_date=end_date,
        requested_branch_id=branch_id,
        horizon_days=horizon_days,
        force_refresh=force_refresh,
    )
    return {
        "salonId": data["salon_id"],
        "branchId": data["effective_branch_id"],
        "isBranchScoped": data["is_branch_scoped"],
        "period": data["period"],
        "overview": data["overview"],
        "metrics": data["metrics"],
        "dailyTrends": data["daily_trends"],
        "weekdayDemand": data["weekday_demand"],
        "hourlyDemand": data["hourly_demand"],
        "peakHours": data["peak_hours"],
        "lowDemandHours": data["low_demand_hours"],
        "branchComparisons": data["branch_comparisons"],
        "serviceTrends": data["service_trends"],
        "capacity": data["capacity"],
        "forecast": data["forecast"],
        "aiInsights": data.get("ai_insights"),
        "aiProvider": data.get("ai_provider"),
        "aiAvailable": data.get("ai_available", False),
        "aiError": data.get("ai_error"),
        "dataQuality": data["data_quality"],
        "generatedAt": data["generated_at"],
    }
