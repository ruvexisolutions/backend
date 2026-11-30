"""RUVEXI provider-independent AI foundation package (S2-01)."""

from app.services.ai.config import AISettings
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai.prompts import AIPromptRegistry
from app.services.ai.registry import AIProviderRegistry
from app.services.ai.routing import AIModelRouter
from app.services.ai.schemas import (
    AIErrorCode,
    AIFeature,
    AIGenerationResult,
    AIProviderError,
    AIUsageMetadata,
    AssistantReplyOutput,
    StructuredInsightOutput,
)

__all__ = [
    "AISettings",
    "AIOrchestrator",
    "AIPromptRegistry",
    "AIProviderRegistry",
    "AIModelRouter",
    "AIErrorCode",
    "AIFeature",
    "AIGenerationResult",
    "AIProviderError",
    "AIUsageMetadata",
    "AssistantReplyOutput",
    "StructuredInsightOutput",
]
