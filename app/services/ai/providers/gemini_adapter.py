"""Google Gemini provider adapter using the official google-genai SDK."""

from typing import Any, Dict

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from app.services.ai.config import AISettings
from app.services.ai.providers.base import BaseAIProvider
from app.services.ai.schemas import (
    AIErrorCode,
    AIProviderError,
    AIUsageMetadata,
    ProviderGenerationRequest,
    ProviderGenerationResult,
)


class GeminiProviderAdapter(BaseAIProvider):
    """Adapter for Google Gemini using google.genai.Client."""

    provider_name = "gemini"

    def __init__(self, settings: AISettings, client_factory: Any = None):
        self._settings = settings
        self._client_factory = client_factory

    def is_configured(self) -> bool:
        return bool(self._settings.gemini_api_key)

    def health_check(self) -> Dict[str, object]:
        return {
            "provider": self.provider_name,
            "configured": self.is_configured(),
            "default_model": self._settings.gemini_model_default,
        }

    def _build_client(self, timeout_seconds: float) -> genai.Client:
        if not self.is_configured():
            raise AIProviderError(
                code=AIErrorCode.MISSING_API_KEY,
                message="Gemini provider is not configured.",
                provider=self.provider_name,
                retryable=False,
                http_status=503,
            )
        if self._client_factory is not None:
            return self._client_factory(
                api_key=self._settings.gemini_api_key,
                timeout_seconds=timeout_seconds,
            )
        timeout_ms = max(1000, int(timeout_seconds * 1000))
        return genai.Client(
            api_key=self._settings.gemini_api_key,
            http_options=genai_types.HttpOptions(timeout=timeout_ms),
        )

    def generate_structured(self, request: ProviderGenerationRequest) -> ProviderGenerationResult:
        client = self._build_client(request.timeout_seconds)

        config_kwargs: Dict[str, Any] = {
            "system_instruction": request.system_instruction,
            "temperature": request.temperature,
            "max_output_tokens": request.max_output_tokens,
            "response_mime_type": "application/json",
        }
        if request.json_schema:
            config_kwargs["response_json_schema"] = request.json_schema

        gen_config = genai_types.GenerateContentConfig(**config_kwargs)

        attempts = max(1, request.max_retries + 1)
        last_error: AIProviderError | None = None
        resp = None

        for _ in range(attempts):
            try:
                resp = client.models.generate_content(
                    model=request.model,
                    contents=request.user_prompt,
                    config=gen_config,
                )
                last_error = None
                break
            except TimeoutError:
                last_error = AIProviderError(
                    code=AIErrorCode.TIMEOUT,
                    message="Gemini request timed out.",
                    provider=self.provider_name,
                    retryable=True,
                    http_status=504,
                )
            except genai_errors.APIError as exc:
                status_code = getattr(exc, "code", 502) or 502
                if status_code == 429:
                    last_error = AIProviderError(
                        code=AIErrorCode.RATE_LIMIT,
                        message="Gemini rate limit exceeded.",
                        provider=self.provider_name,
                        retryable=True,
                        http_status=429,
                    )
                elif status_code in (401, 403):
                    raise AIProviderError(
                        code=AIErrorCode.INVALID_CONFIG,
                        message="Gemini authentication failed.",
                        provider=self.provider_name,
                        retryable=False,
                        http_status=502,
                    )
                elif status_code in (408, 504):
                    last_error = AIProviderError(
                        code=AIErrorCode.TIMEOUT,
                        message="Gemini request timed out.",
                        provider=self.provider_name,
                        retryable=True,
                        http_status=504,
                    )
                else:
                    last_error = AIProviderError(
                        code=AIErrorCode.PROVIDER_ERROR,
                        message=f"Gemini upstream error (status {status_code}).",
                        provider=self.provider_name,
                        retryable=status_code >= 500,
                        http_status=502,
                    )
                    if status_code < 500:
                        raise last_error
            except Exception as exc:
                if "timeout" in str(exc).lower():
                    last_error = AIProviderError(
                        code=AIErrorCode.TIMEOUT,
                        message="Gemini request timed out.",
                        provider=self.provider_name,
                        retryable=True,
                        http_status=504,
                    )
                else:
                    last_error = AIProviderError(
                        code=AIErrorCode.PROVIDER_ERROR,
                        message="Gemini provider request failed.",
                        provider=self.provider_name,
                        retryable=True,
                        http_status=502,
                    )

        if last_error is not None:
            raise last_error

        raw_text = (getattr(resp, "text", None) or "").strip()
        if not raw_text:
            raise AIProviderError(
                code=AIErrorCode.MALFORMED_RESPONSE,
                message="Gemini returned empty content.",
                provider=self.provider_name,
                retryable=True,
                http_status=502,
            )

        usage_meta = getattr(resp, "usage_metadata", None)
        input_tokens = int(getattr(usage_meta, "prompt_token_count", 0) or 0)
        output_tokens = int(getattr(usage_meta, "candidates_token_count", 0) or 0)
        total_tokens = int(
            getattr(usage_meta, "total_token_count", input_tokens + output_tokens) or (input_tokens + output_tokens)
        )

        return ProviderGenerationResult(
            provider=self.provider_name,
            model=request.model,
            raw_text=raw_text,
            usage=AIUsageMetadata(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens,
            ),
        )
