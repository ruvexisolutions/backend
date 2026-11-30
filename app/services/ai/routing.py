"""Trusted backend-only model routing and controlled fallback policy."""

from dataclasses import dataclass
from typing import List, Optional

from app.services.ai.config import AISettings, VALID_PROVIDERS
from app.services.ai.registry import AIProviderRegistry
from app.services.ai.schemas import AIErrorCode, AIFeature, AIProviderError


@dataclass(frozen=True)
class RouteTarget:
    provider: str
    model: str
    is_fallback: bool = False


class AIModelRouter:
    """Selects provider and model strictly from trusted backend configuration."""

    def __init__(self, settings: AISettings, registry: AIProviderRegistry):
        self._settings = settings
        self._registry = registry

    def resolve_routes(self, feature: AIFeature) -> List[RouteTarget]:
        """
        Returns ordered [primary, optional_fallback] targets for a feature.
        Never accepts client-supplied provider or model overrides.
        """
        primary_provider = self._settings.feature_providers.get(
            feature.value, self._settings.default_provider
        )
        if primary_provider not in VALID_PROVIDERS:
            raise AIProviderError(
                code=AIErrorCode.INVALID_CONFIG,
                message=f"Invalid configured provider '{primary_provider}' for feature '{feature.value}'.",
                provider=primary_provider,
                http_status=500,
            )

        primary_model = self._settings.feature_models.get(
            feature.value, self._settings.default_model_for(primary_provider)
        )
        if not primary_model:
            raise AIProviderError(
                code=AIErrorCode.INVALID_CONFIG,
                message=f"No model configured for provider '{primary_provider}'.",
                provider=primary_provider,
                http_status=500,
            )

        routes: List[RouteTarget] = [
            RouteTarget(provider=primary_provider, model=primary_model, is_fallback=False)
        ]

        if self._settings.fallback_enabled:
            secondary: Optional[str] = self._settings.fallback_provider
            if not secondary:
                secondary = "openai" if primary_provider == "gemini" else "gemini"
            if secondary != primary_provider and secondary in VALID_PROVIDERS:
                adapter = self._registry.get(secondary)
                if adapter.is_configured():
                    sec_model = self._settings.default_model_for(secondary)
                    if sec_model:
                        routes.append(
                            RouteTarget(provider=secondary, model=sec_model, is_fallback=True)
                        )

        return routes
