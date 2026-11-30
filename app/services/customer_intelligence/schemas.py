"""Pydantic schemas for S2-03 AI Customer Intelligence.

All schemas use ConfigDict(extra="forbid") to prevent field injection.
Privacy rule: customer PII (name, phone, email, allergies, formula_notes,
patch_test_status, birthday, gender) must NEVER appear in AI payloads.
"""

from enum import Enum
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Segment taxonomy
# ---------------------------------------------------------------------------

class CustomerSegment(str, Enum):
    LOYAL = "loyal"             # 5+ paid visits, recent (< AT_RISK_DAYS)
    HIGH_VALUE = "high_value"   # top-20% net_collected
    REGULAR = "regular"         # 3-4 paid visits
    NEW = "new"                 # created ≤ 30 days, 1 invoice
    AT_RISK = "at_risk"         # 45–89 days since last paid invoice
    INACTIVE = "inactive"       # 90+ days since last paid invoice
    RECOVERED = "recovered"     # was inactive, visited within last 30 days
    WALK_IN = "walk_in"         # 0 paid invoices (or only walk-in customers)


class ValueBand(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


# ---------------------------------------------------------------------------
# Per-customer summary (returned to API consumer; never to AI as-is)
# ---------------------------------------------------------------------------

class CustomerSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: str
    segment: CustomerSegment
    value_band: ValueBand
    paid_visit_count: int = Field(ge=0)
    recency_days: Optional[int] = Field(default=None, ge=0)
    net_collected: float = Field(description="Gross paid sales minus refunds (unclamped, Decimal-quantised)")
    top_services: List[str] = Field(default_factory=list, max_length=3)
    last_visit_date: Optional[str] = None  # ISO date YYYY-MM-DD


# ---------------------------------------------------------------------------
# Aggregate segment breakdown (deterministic, branch/salon scoped)
# ---------------------------------------------------------------------------

class SegmentCount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segment: CustomerSegment
    count: int = Field(ge=0)
    percentage: float = Field(ge=0.0, le=100.0)


class CustomerOverview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_customers: int = Field(ge=0)
    total_with_paid_invoices: int = Field(ge=0)
    new_customers_period: int = Field(ge=0, description="Created within current period")
    returning_customers_period: int = Field(ge=0, description="Paid visits after first visit in current period")
    segments: List[SegmentCount] = Field(default_factory=list)
    high_value_threshold_net: float = Field(description="80th-percentile net_collected threshold (INR)")


# ---------------------------------------------------------------------------
# Retention at-risk / inactive list (deterministic, branch/salon scoped)
# ---------------------------------------------------------------------------

class RetentionCustomer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: str
    segment: CustomerSegment
    recency_days: int = Field(ge=0)
    paid_visit_count: int = Field(ge=0)
    net_collected: float
    top_services: List[str] = Field(default_factory=list, max_length=3)


class RetentionReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    at_risk: List[RetentionCustomer] = Field(default_factory=list)
    inactive: List[RetentionCustomer] = Field(default_factory=list)
    at_risk_count: int = Field(ge=0)
    inactive_count: int = Field(ge=0)


# ---------------------------------------------------------------------------
# Service popularity / recommendation
# ---------------------------------------------------------------------------

class ServicePopularityItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_name: str
    times_booked: int = Field(ge=0)
    unique_customers: int = Field(ge=0)
    gross_revenue: float = Field(ge=0.0)


class ServiceRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_name: str
    rationale: str
    target_segment: CustomerSegment


# ---------------------------------------------------------------------------
# AI output schema (privacy-safe, pseudonymous payloads only)
# ---------------------------------------------------------------------------

class CustomerIntelligenceAIObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., min_length=1, max_length=600)
    sentiment: Literal["positive", "attention", "neutral"] = "neutral"
    segment: Optional[CustomerSegment] = None


class CustomerIntelligenceAIRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(..., min_length=1, max_length=500)
    rationale: str = Field(..., min_length=1, max_length=600)
    priority: Literal["high", "medium", "low"] = "medium"
    target_segment: Optional[CustomerSegment] = None


class CustomerIntelligenceAIOutput(BaseModel):
    """Strict validated AI output for Customer Intelligence. No PII allowed."""

    model_config = ConfigDict(extra="forbid")

    executive_summary: str = Field(..., min_length=1, max_length=1500)
    retention_insight: str = Field(..., min_length=1, max_length=800)
    observations: List[CustomerIntelligenceAIObservation] = Field(default_factory=list, max_length=8)
    recommendations: List[CustomerIntelligenceAIRecommendation] = Field(default_factory=list, max_length=6)
    evidence_strength: Literal["strong", "moderate", "limited"] = "moderate"
    is_ai_generated: Literal[True] = True
    disclaimer: str = Field(
        default="AI-generated advisory commentary; all customer segment and visit figures come from RUVEXI backend records. No personal customer data was shared with the AI provider.",
        max_length=400,
    )


# ---------------------------------------------------------------------------
# Data quality
# ---------------------------------------------------------------------------

class CustomerDataQualityInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_complete: bool = True
    warnings: List[str] = Field(default_factory=list)
