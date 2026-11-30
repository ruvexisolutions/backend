"""Strict Pydantic schemas for S2-06 RUVEXI AI Assistant."""

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field

from app.services.insights.periods import PeriodType


class ToolPeriodInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: PeriodType = PeriodType.THIS_MONTH
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    horizon_days: int = Field(default=7, ge=1, le=30)


class ToolCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_name: str = Field(..., min_length=1, max_length=64)
    arguments: ToolPeriodInput = Field(default_factory=ToolPeriodInput)


class VerifiedFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric_id: str
    label: str
    value: Any
    formatted_value: str
    unit: str = ""
    period: Dict[str, Any] = Field(default_factory=dict)
    source_tool: str
    calculated_at: str
    is_estimate: bool = False


class AssistantRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., min_length=1, max_length=500)
    supporting_metric_ids: List[str] = Field(default_factory=list, max_length=5)
    priority: Literal["high", "medium", "low"] = "medium"


class AssistantPlanOutput(BaseModel):
    """Structured output for Stage 1 tool selection."""

    model_config = ConfigDict(extra="forbid")

    selected_tools: List[ToolCallRequest] = Field(default_factory=list, max_length=4)
    clarification_needed: bool = False
    clarification_question: Optional[str] = Field(default=None, max_length=400)


class AssistantSynthesisOutput(BaseModel):
    """Structured output for Stage 2 evidence-backed response synthesis."""

    model_config = ConfigDict(extra="forbid")

    answer: str = Field(..., min_length=1, max_length=2500)
    observations: List[str] = Field(default_factory=list, max_length=8)
    recommendations: List[AssistantRecommendation] = Field(default_factory=list, max_length=6)
    limitations: List[str] = Field(default_factory=list, max_length=6)


class AssistantChatResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    message_id: str
    answer: str
    facts: List[VerifiedFact] = Field(default_factory=list)
    observations: List[str] = Field(default_factory=list)
    recommendations: List[AssistantRecommendation] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)
    used_tools: List[str] = Field(default_factory=list)
    ai_status: Literal["success", "partial", "unavailable", "clarification"] = "success"
    ai_provider: Optional[str] = None
    generated_at: str
