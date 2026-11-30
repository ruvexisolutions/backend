"""OpenAI provider adapter using the official openai SDK."""

from typing import Any, Dict

import openai
from openai import OpenAI

from app.services.ai.config import AISettings
from app.services.ai.providers.base import BaseAIProvider
from app.services.ai.schemas import (
    AIErrorCode,
    AIProviderError,
    AIUsageMetadata,
    ProviderGenerationRequest,
    ProviderGenerationResult,
)


class OpenAIProviderAdapter(BaseAIProvider):
    """Adapter for OpenAI Chat Completions with strict structured JSON output."""

    provider_name = "openai"

    def __init__(self, settings: AISettings, client_factory: Any = None):
        self._settings = settings
        self._client_factory = client_factory

    def is_configured(self) -> bool:
        return bool(self._settings.openai_api_key)

    def health_check(self) -> Dict[str, object]:
        return {
            "provider": self.provider_name,
            "configured": self.is_configured(),
            "default_model": self._settings.openai_model_default,
        }

    def _build_client(self, timeout_seconds: float, max_retries: int) -> OpenAI:
        if not self.is_configured():
            raise AIProviderError(
                code=AIErrorCode.MISSING_API_KEY,
                message="OpenAI provider is not configured.",
                provider=self.provider_name,
                retryable=False,
                http_status=503,
            )
        if self._client_factory is not None:
            return self._client_factory(
                api_key=self._settings.openai_api_key,
                timeout=timeout_seconds,
                max_retries=max_retries,
            )
        return OpenAI(
            api_key=self._settings.openai_api_key,
            timeout=timeout_seconds,
            max_retries=max_retries,
        )

    def generate_structured(self, request: ProviderGenerationRequest) -> ProviderGenerationResult:
        client = self._build_client(request.timeout_seconds, request.max_retries)

        response_format: Dict[str, Any]
        if request.json_schema:
            response_format = {
                "type": "json_schema",
                "json_schema": {
                    "name": request.schema_name,
                    "strict": True,
                    "schema": request.json_schema,
                },
            }
        else:
            response_format = {"type": "json_object"}

        try:
            resp = client.chat.completions.create(
                model=request.model,
                messages=[
                    {"role": "system", "content": request.system_instruction},
                    {"role": "user", "content": request.user_prompt},
                ],
                temperature=request.temperature,
                max_tokens=request.max_output_tokens,
                response_format=response_format,
            )
        except openai.APITimeoutError:
            raise AIProviderError(
                code=AIErrorCode.TIMEOUT,
                message="OpenAI request timed out.",
                provider=self.provider_name,
                retryable=True,
                http_status=504,
            )
        except openai.RateLimitError:
            raise AIProviderError(
                code=AIErrorCode.RATE_LIMIT,
                message="OpenAI rate limit exceeded.",
                provider=self.provider_name,
                retryable=True,
                http_status=429,
            )
        except openai.AuthenticationError:
            raise AIProviderError(
                code=AIErrorCode.INVALID_CONFIG,
                message="OpenAI authentication failed.",
                provider=self.provider_name,
                retryable=False,
                http_status=502,
            )
        except openai.APIStatusError as exc:
            status_code = getattr(exc, "status_code", 502) or 502
            raise AIProviderError(
                code=AIErrorCode.PROVIDER_ERROR,
                message=f"OpenAI upstream error (status {status_code}).",
                provider=self.provider_name,
                retryable=status_code >= 500,
                http_status=502,
            )
        except Exception:
            raise AIProviderError(
                code=AIErrorCode.PROVIDER_ERROR,
                message="OpenAI provider request failed.",
                provider=self.provider_name,
                retryable=True,
                http_status=502,
            )

        choices = getattr(resp, "choices", None) or []
        if not choices or not getattr(choices[0], "message", None):
            raise AIProviderError(
                code=AIErrorCode.MALFORMED_RESPONSE,
                message="OpenAI returned an empty completion.",
                provider=self.provider_name,
                retryable=True,
                http_status=502,
            )

        raw_text = (choices[0].message.content or "").strip()
        if not raw_text:
            raise AIProviderError(
                code=AIErrorCode.MALFORMED_RESPONSE,
                message="OpenAI returned empty content.",
                provider=self.provider_name,
                retryable=True,
                http_status=502,
            )

        usage_obj = getattr(resp, "usage", None)
        input_tokens = int(getattr(usage_obj, "prompt_tokens", 0) or 0)
        output_tokens = int(getattr(usage_obj, "completion_tokens", 0) or 0)
        total_tokens = int(getattr(usage_obj, "total_tokens", input_tokens + output_tokens) or (input_tokens + output_tokens))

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
