"""Provider registry for RUVEXI AI Foundation (S2-01)."""

from typing import Dict, List, Optional

from app.services.ai.config import AISettings, VALID_PROVIDERS
from app.services.ai.providers.base import BaseAIProvider
from app.services.ai.providers.gemini_adapter import GeminiProviderAdapter
from app.services.ai.providers.openai_adapter import OpenAIProviderAdapter
from app.services.ai.schemas import AIErrorCode, AIProviderError


class AIProviderRegistry:
    """Central registry managing configured AI provider adapters."""

    def __init__(self, settings: AISettings, providers: Optional[Dict[str, BaseAIProvider]] = None):
        self._settings = settings
        if providers is not None:
            self._providers = dict(providers)
        else:
            self._providers = {
                "openai": OpenAIProviderAdapter(settings),
                "gemini": GeminiProviderAdapter(settings),
            }

    def get(self, provider_name: str) -> BaseAIProvider:
        key = (provider_name or "").strip().lower()
        adapter = self._providers.get(key)
        if not adapter:
            raise AIProviderError(
                code=AIErrorCode.INVALID_CONFIG,
                message=f"Unsupported AI provider: '{provider_name}'.",
                provider=provider_name,
                retryable=False,
                http_status=500,
            )
        return adapter

    def list_providers(self) -> List[str]:
        return [p for p in VALID_PROVIDERS if p in self._providers]

    def health_summary(self) -> Dict[str, object]:
        ok, issues = self._settings.validate_config()
        return {
            "ai_enabled": self._settings.ai_enabled,
            "config_valid": ok,
            "config_issues": issues,
            "default_provider": self._settings.default_provider,
            "fallback_enabled": self._settings.fallback_enabled,
            "providers": {
                name: adapter.health_check()
                for name, adapter in self._providers.items()
            },
        }
