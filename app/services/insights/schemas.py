"""Pydantic schemas for deterministic S2-02 Business Insights and AI commentary."""

from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class MetricValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric_id: str
    label: str
    value: float
    previous_value: float = 0.0
    change_percent: Optional[float] = None
    unit: str = "INR"
    period_label: str
    definition: str
    source: str
    available: bool = True


class PeriodInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    start_date: str
    end_date: str
    previous_start_date: str
    previous_end_date: str
    timezone: str
    comparison_label: str


class DailyTrendPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str
    gross_paid_sales: float
    refunds: float
    net_collected: float
    invoice_count: int
    booking_count: int


class ServicePerformanceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_name: str
    quantity_sold: int
    previous_quantity_sold: int
    sales_amount: float
    previous_sales_amount: float
    change_percent: Optional[float] = None


class BranchPerformanceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch_id: str
    branch_name: str
    gross_paid_sales: float
    refunds: float
    net_collected: float
    invoice_count: int
    booking_count: int


class AppointmentTrendsSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_bookings: int
    completed_appointments: int
    cancelled_appointments: int
    busiest_hours: List[Dict[str, object]] = Field(default_factory=list)


class CustomerTrendsSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_customers: int
    returning_customers: int
    total_visiting_customers: int
    previous_new_customers: int


class DataQualityInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_complete: bool = True
    warnings: List[str] = Field(default_factory=list)


class AIObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., min_length=1, max_length=600)
    sentiment: Literal["positive", "attention", "neutral"] = "neutral"
    metric_ids: List[str] = Field(default_factory=list, max_length=5)


class AIRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(..., min_length=1, max_length=500)
    rationale: str = Field(..., min_length=1, max_length=600)
    priority: Literal["high", "medium", "low"] = "medium"
    metric_ids: List[str] = Field(default_factory=list, max_length=5)


class BusinessInsightsAIOutput(BaseModel):
    """Strict validated AI schema for Business Insights."""

    model_config = ConfigDict(extra="forbid")

    executive_summary: str = Field(..., min_length=1, max_length=1500)
    observations: List[AIObservation] = Field(default_factory=list, max_length=8)
    recommendations: List[AIRecommendation] = Field(default_factory=list, max_length=6)
    evidence_strength: Literal["strong", "moderate", "limited"] = "moderate"
    is_ai_generated: Literal[True] = True
    disclaimer: str = Field(
        default="AI-generated advisory commentary; all financial and operational figures come from RUVEXI backend records.",
        max_length=300,
    )
