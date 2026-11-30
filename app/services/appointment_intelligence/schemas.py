"""Strict Pydantic schemas for S2-04 AI Appointment Intelligence."""

from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class AppointmentMetricMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric_id: str
    label: str
    value: float
    previous_value: float = 0.0
    change_percent: Optional[float] = None
    unit: str = "count"
    definition: str
    source: str = "appointments"
    available: bool = True


class AppointmentOverviewSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_created_in_period: int = Field(ge=0)
    total_scheduled_in_period: int = Field(ge=0)
    active_scheduled_demand: int = Field(ge=0)
    completed_count: int = Field(ge=0)
    confirmed_count: int = Field(ge=0)
    pending_count: int = Field(ge=0)
    in_progress_count: int = Field(ge=0)
    cancelled_count: int = Field(ge=0)
    rescheduled_count: int = Field(ge=0)
    confirmed_no_show_count: int = Field(ge=0)
    unknown_outcome_count: int = Field(ge=0)
    future_booked_count: int = Field(ge=0)
    completion_rate_percent: Optional[float] = None
    cancellation_rate_percent: Optional[float] = None
    no_show_rate_percent: Optional[float] = None


class DailyAppointmentTrendPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str
    scheduled_total: int = Field(ge=0)
    created_total: int = Field(ge=0)
    completed: int = Field(ge=0)
    cancelled: int = Field(ge=0)
    no_show: int = Field(ge=0)
    rescheduled: int = Field(ge=0)


class WeekdayDemandItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weekday_index: int = Field(ge=0, le=6)
    weekday_name: str
    scheduled_count: int = Field(ge=0)
    cancelled_count: int = Field(ge=0)
    no_show_count: int = Field(ge=0)
    share_percent: float = Field(ge=0.0, le=100.0)


class HourlyDemandItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hour: int = Field(ge=0, le=23)
    hour_label: str
    scheduled_count: int = Field(ge=0)
    completed_count: int = Field(ge=0)
    cancelled_count: int = Field(ge=0)
    is_within_opening_hours: bool = True


class BranchAppointmentItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch_id: str
    branch_name: str
    scheduled_count: int = Field(ge=0)
    completed_count: int = Field(ge=0)
    cancelled_count: int = Field(ge=0)
    no_show_count: int = Field(ge=0)
    cancellation_rate_percent: Optional[float] = None
    peak_hour_label: Optional[str] = None


class ServiceBookingTrendItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_name: str
    scheduled_count: int = Field(ge=0)
    completed_count: int = Field(ge=0)
    cancelled_count: int = Field(ge=0)
    no_show_count: int = Field(ge=0)
    avg_duration_minutes: Optional[float] = None


class StaffWorkloadItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff_id: str
    staff_name: str
    assigned_appointments: int = Field(ge=0)
    assigned_minutes: int = Field(ge=0)
    overlap_conflicts: int = Field(ge=0)


class CapacityAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_staff_shift_capacity_available: bool = False
    opening_hours_label: Optional[str] = None
    opening_hour_start: Optional[int] = None
    opening_hour_end: Optional[int] = None
    configured_chairs: int = Field(ge=0)
    active_staff_count: int = Field(ge=0)
    estimated_chair_hours_available: Optional[float] = None
    booked_appointment_hours: float = Field(ge=0.0)
    chair_utilization_percent: Optional[float] = None
    underutilized_hours: List[str] = Field(default_factory=list)
    high_demand_hours: List[str] = Field(default_factory=list)
    staff_overlap_conflicts: int = Field(ge=0)
    staff_workload: List[StaffWorkloadItem] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)


class ForecastDayPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str
    weekday: str
    predicted_appointments: float = Field(ge=0.0)
    historical_weekday_avg: float = Field(ge=0.0)


class BacktestSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    executed: bool = False
    training_days: int = Field(ge=0)
    evaluation_days: int = Field(ge=0)
    mae: Optional[float] = None
    wape_percent: Optional[float] = None
    bias: Optional[float] = None
    flat_baseline_mae: Optional[float] = None
    outperforms_flat_baseline: Optional[bool] = None
    notes: str = ""


class AppointmentDemandForecast(BaseModel):
    model_config = ConfigDict(extra="forbid")

    horizon_days: int = Field(ge=1, le=30)
    status: Literal["available", "insufficient_data"]
    sufficient_data: bool
    method_id: str
    method_version: str
    predicted_total_appointments: Optional[float] = None
    historical_baseline_total: Optional[float] = None
    trend_multiplier: Optional[float] = None
    history_days_covered: int = Field(ge=0)
    history_appointments_count: int = Field(ge=0)
    daily_forecast: List[ForecastDayPoint] = Field(default_factory=list)
    weekday_forecast: Dict[str, float] = Field(default_factory=dict)
    backtest: BacktestSummary
    limitations: List[str] = Field(default_factory=list)
    generated_at: str


class AppointmentDataQualityInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_complete: bool = True
    warnings: List[str] = Field(default_factory=list)


class AppointmentAIObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., min_length=1, max_length=600)
    sentiment: Literal["positive", "attention", "neutral"] = "neutral"
    metric_ids: List[str] = Field(default_factory=list, max_length=5)


class AppointmentAIRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(..., min_length=1, max_length=500)
    rationale: str = Field(..., min_length=1, max_length=600)
    priority: Literal["high", "medium", "low"] = "medium"
    metric_ids: List[str] = Field(default_factory=list, max_length=5)


class AppointmentIntelligenceAIOutput(BaseModel):
    """Strict validated AI schema for Appointment Intelligence. No PII or fabricated counts."""

    model_config = ConfigDict(extra="forbid")

    executive_summary: str = Field(..., min_length=1, max_length=1500)
    peak_hour_summary: str = Field(..., min_length=1, max_length=600)
    forecast_explanation: str = Field(..., min_length=1, max_length=800)
    observations: List[AppointmentAIObservation] = Field(default_factory=list, max_length=8)
    recommendations: List[AppointmentAIRecommendation] = Field(default_factory=list, max_length=6)
    evidence_strength: Literal["strong", "moderate", "limited"] = "moderate"
    is_ai_generated: Literal[True] = True
    disclaimer: str = Field(
        default="AI-generated advisory commentary; all appointment counts, utilization, and forecasts come from RUVEXI backend records.",
        max_length=400,
    )
