"""Provider-independent schemas, error normalization, and output contracts for RUVEXI AI."""

from enum import Enum
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class AIFeature(str, Enum):
    BUSINESS_INSIGHTS = "business_insights"
    CUSTOMER_INTELLIGENCE = "customer_intelligence"
    APPOINTMENT_INTELLIGENCE = "appointment_intelligence"
    INVENTORY_INTELLIGENCE = "inventory_intelligence"
    ASSISTANT = "assistant"
    RECEPTIONIST = "receptionist"
    MARKETING = "marketing"


class AIErrorCode(str, Enum):
    AI_DISABLED = "AI_DISABLED"
    MISSING_API_KEY = "MISSING_API_KEY"
    INVALID_CONFIG = "INVALID_CONFIG"
    TIMEOUT = "TIMEOUT"
    RATE_LIMIT = "RATE_LIMIT"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    MALFORMED_RESPONSE = "MALFORMED_RESPONSE"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    FORBIDDEN = "FORBIDDEN"


class AIProviderError(Exception):
    """Normalized provider/orchestration error that never leaks secrets or raw traces."""

    def __init__(
        self,
        code: AIErrorCode,
        message: str,
        provider: Optional[str] = None,
        retryable: bool = False,
        http_status: int = 502,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.provider = provider
        self.retryable = retryable
        self.http_status = http_status


class AIUsageMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    estimated_cost: Optional[float] = Field(default=None, ge=0.0)
    currency: str = "USD"
    pricing_known: bool = False


class StructuredInsightOutput(BaseModel):
    """Strict output schema for AI intelligence features."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(..., min_length=1, max_length=2000)
    recommendations: List[str] = Field(default_factory=list, max_length=10)
    confidence_note: str = Field(default="Advisory only", min_length=1, max_length=300)
    is_ai_generated: Literal[True] = True
    verified_facts_disclaimer: str = Field(
        default="AI-generated advisory insight; verified figures are sourced solely from RUVEXI backend records.",
        max_length=300,
    )


class AssistantReplyOutput(BaseModel):
    """Strict output schema for the RUVEXI AI Assistant."""

    model_config = ConfigDict(extra="forbid")

    reply: str = Field(..., min_length=1, max_length=4000)
    suggested_actions: List[str] = Field(default_factory=list, max_length=6)
    is_ai_generated: Literal[True] = True
    verified_facts_disclaimer: str = Field(
        default="AI-generated response; financial and operational records remain authoritative in RUVEXI.",
        max_length=300,
    )


class ProviderGenerationRequest(BaseModel):
    """Normalized request passed from orchestrator to a provider adapter."""

    model_config = ConfigDict(extra="forbid")

    feature: AIFeature
    model: str = Field(..., min_length=1, max_length=128)
    system_instruction: str = Field(..., min_length=1, max_length=8000)
    user_prompt: str = Field(..., min_length=1, max_length=16000)
    max_output_tokens: int = Field(default=1000, ge=64, le=8192)
    timeout_seconds: float = Field(default=20.0, ge=1.0, le=120.0)
    max_retries: int = Field(default=2, ge=0, le=5)
    temperature: float = Field(default=0.2, ge=0.0, le=1.0)
    json_schema: Optional[Dict[str, Any]] = None
    schema_name: str = "ruvexi_ai_output"


class ProviderGenerationResult(BaseModel):
    """Normalized result returned by a provider adapter before schema validation."""

    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    raw_text: str
    usage: AIUsageMetadata = Field(default_factory=AIUsageMetadata)


class AIGenerationResult(BaseModel):
    """Validated final response returned by AIOrchestrator."""

    model_config = ConfigDict(extra="forbid")

    feature: AIFeature
    provider: str
    model: str
    prompt_id: str
    prompt_version: str
    output: Dict[str, Any]
    usage: AIUsageMetadata
    duration_ms: int = Field(ge=0)
    fallback_used: bool = False
