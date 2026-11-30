"""Strict Pydantic schemas for S2-08 AI Marketing Campaigns, audiences, AI outputs, and APIs."""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class AudienceFilterSpec(BaseModel):
    """Fixed, schema-validated audience filter catalogue (no raw SQL or arbitrary ORM fields)."""
    model_config = ConfigDict(extra="forbid")

    segment: Optional[
        Literal[
            "loyal",
            "high_value",
            "regular",
            "new",
            "at_risk",
            "inactive",
            "recovered",
            "walk_in",
        ]
    ] = None
    last_visit_operator: Optional[Literal["greater_than_or_equal", "less_than_or_equal"]] = None
    last_visit_days: Optional[int] = Field(default=None, ge=1, le=1095)
    min_completed_appointments: Optional[int] = Field(default=None, ge=0, le=500)
    service_category: Optional[str] = Field(default=None, max_length=120)
    birthday_within_days: Optional[int] = Field(default=None, ge=0, le=31)
    branch_id: Optional[str] = Field(default=None, max_length=64)
    channel: Literal["whatsapp"] = "whatsapp"


class MarketingStrategyAIOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recommended_category: Literal[
        "reengagement",
        "birthday",
        "new_service",
        "loyal",
        "seasonal",
        "service_specific",
        "custom",
    ] = "reengagement"
    campaign_objective: str = Field(..., min_length=1, max_length=400)
    recommended_audience: AudienceFilterSpec = Field(default_factory=AudienceFilterSpec)
    rationale: str = Field(..., min_length=1, max_length=600)


class MarketingContentAIOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=180)
    message_body: str = Field(..., min_length=1, max_length=1000)
    cta_text: str = Field(..., min_length=1, max_length=100)
    short_variant: Optional[str] = Field(default=None, max_length=400)
    template_parameters: List[str] = Field(default_factory=list, max_length=5)


class MarketingPerformanceAIOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(..., min_length=1, max_length=600)
    recommendations: List[str] = Field(default_factory=list, max_length=5)


# ---------------------------------------------------------------------------
# API Request Schemas
# ---------------------------------------------------------------------------

class CampaignOfferCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=160)
    offer_type: Literal["percentage_discount", "flat_discount", "bundle", "seasonal_promo"] = Field(
        default="percentage_discount", alias="offerType"
    )
    discount_value: float = Field(default=0.0, ge=0.0, alias="discountValue")
    applicable_service_ids: List[str] = Field(default_factory=list, alias="applicableServiceIds")
    branch_id: Optional[str] = Field(default=None, alias="branchId", max_length=64)
    valid_from: Optional[datetime] = Field(default=None, alias="validFrom")
    valid_until: Optional[datetime] = Field(default=None, alias="validUntil")
    usage_limit: Optional[int] = Field(default=None, ge=1, alias="usageLimit")


class CampaignCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=200)
    category: Literal[
        "reengagement",
        "birthday",
        "new_service",
        "loyal",
        "seasonal",
        "service_specific",
        "custom",
    ] = "reengagement"
    objective: str = Field(default="", max_length=1000)
    branch_id: Optional[str] = Field(default=None, alias="branchId", max_length=64)
    audience_filter: AudienceFilterSpec = Field(default_factory=AudienceFilterSpec, alias="audienceFilter")
    title: str = Field(default="", max_length=200)
    message_body: str = Field(default="", alias="messageBody", max_length=1024)
    cta_text: str = Field(default="", alias="ctaText", max_length=120)
    language: str = Field(default="en_US", max_length=32)
    template_id: Optional[str] = Field(default=None, alias="templateId", max_length=64)
    template_params: List[str] = Field(default_factory=list, alias="templateParams", max_length=5)
    offer_id: Optional[str] = Field(default=None, alias="offerId", max_length=64)
    scheduled_at: Optional[datetime] = Field(default=None, alias="scheduledAt")
    quiet_hours_start: Optional[int] = Field(default=None, ge=0, le=23, alias="quietHoursStart")
    quiet_hours_end: Optional[int] = Field(default=None, ge=0, le=23, alias="quietHoursEnd")
    daily_cap_per_customer: Optional[int] = Field(default=None, ge=1, le=20, alias="dailyCapPerCustomer")
    weekly_cap_per_customer: Optional[int] = Field(default=None, ge=1, le=50, alias="weeklyCapPerCustomer")
    monthly_cap_per_customer: Optional[int] = Field(default=None, ge=1, le=200, alias="monthlyCapPerCustomer")
    min_interval_days: Optional[int] = Field(default=None, ge=0, le=90, alias="minIntervalDays")


class CampaignUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    objective: Optional[str] = Field(default=None, max_length=1000)
    branch_id: Optional[str] = Field(default=None, alias="branchId", max_length=64)
    audience_filter: Optional[AudienceFilterSpec] = Field(default=None, alias="audienceFilter")
    title: Optional[str] = Field(default=None, max_length=200)
    message_body: Optional[str] = Field(default=None, alias="messageBody", max_length=1024)
    cta_text: Optional[str] = Field(default=None, alias="ctaText", max_length=120)
    language: Optional[str] = Field(default=None, max_length=32)
    template_id: Optional[str] = Field(default=None, alias="templateId", max_length=64)
    template_params: Optional[List[str]] = Field(default=None, alias="templateParams", max_length=5)
    offer_id: Optional[str] = Field(default=None, alias="offerId", max_length=64)
    scheduled_at: Optional[datetime] = Field(default=None, alias="scheduledAt")
    quiet_hours_start: Optional[int] = Field(default=None, ge=0, le=23, alias="quietHoursStart")
    quiet_hours_end: Optional[int] = Field(default=None, ge=0, le=23, alias="quietHoursEnd")
    daily_cap_per_customer: Optional[int] = Field(default=None, ge=1, le=20, alias="dailyCapPerCustomer")
    weekly_cap_per_customer: Optional[int] = Field(default=None, ge=1, le=50, alias="weeklyCapPerCustomer")
    monthly_cap_per_customer: Optional[int] = Field(default=None, ge=1, le=200, alias="monthlyCapPerCustomer")
    min_interval_days: Optional[int] = Field(default=None, ge=0, le=90, alias="minIntervalDays")


class CampaignContentGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(default="", max_length=600)
    language: str = Field(default="en_US", max_length=32)


class CampaignScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scheduled_at: Optional[datetime] = Field(default=None, alias="scheduledAt")
    execute_now: bool = Field(default=False, alias="executeNow")


class ConsentUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Literal["whatsapp"] = "whatsapp"
    consent_category: str = Field(default="promotional", alias="consentCategory", max_length=48)
    consent_source: str = Field(default="staff_recorded", alias="consentSource", max_length=64)
    evidence_ref: Optional[str] = Field(default=None, alias="evidenceRef", max_length=255)
