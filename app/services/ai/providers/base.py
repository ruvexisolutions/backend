"""Abstract base class for provider-independent AI adapters."""

from abc import ABC, abstractmethod
from typing import Dict

from app.services.ai.schemas import ProviderGenerationRequest, ProviderGenerationResult


class BaseAIProvider(ABC):
    """Common provider contract supporting OpenAI and Google Gemini."""

    provider_name: str

    @abstractmethod
    def is_configured(self) -> bool:
        """Returns True if the server-side API key and config are present."""

    @abstractmethod
    def health_check(self) -> Dict[str, object]:
        """Returns safe, secret-free provider availability metadata."""

    @abstractmethod
    def generate_structured(self, request: ProviderGenerationRequest) -> ProviderGenerationResult:
        """Executes structured text generation and returns normalized text + usage."""
