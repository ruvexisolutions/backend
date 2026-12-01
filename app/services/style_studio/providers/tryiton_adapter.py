"""TryItOn Hairstyle Try-On API adapter (https://docs.tryiton.now/docs/api-reference/hairstyle-tryon)."""

from typing import Any, Dict, Optional
from urllib.parse import urlparse
import httpx

from app.services.style_studio.config import StyleStudioSettings
from app.services.style_studio.provider_base import (
    ProviderJobStatusResult,
    ProviderJobSubmitResult,
    StyleTryOnProvider,
    TryOnProviderError,
)


def _normalize_status(raw_status: Optional[str]) -> str:
    val = (raw_status or "").strip().lower()
    if val in ("completed", "complete", "succeeded", "success", "done"):
        return "completed"
    if val in ("failed", "error", "cancelled", "rejected"):
        return "failed"
    if val in ("processing", "running", "in_progress"):
        return "processing"
    return "pending"


def validate_provider_result_url(url: str, settings: StyleStudioSettings) -> str:
    """Validates that provider result URL uses HTTPS and an approved TryItOn CDN hostname."""
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise TryOnProviderError(
            502,
            "provider_invalid_result_url",
            "Virtual try-on provider returned an invalid result URL.",
        )
    if parsed.username or parsed.password:
        raise TryOnProviderError(
            502,
            "provider_invalid_result_url",
            "Virtual try-on provider returned an untrusted result URL.",
        )
    host = parsed.hostname.lower()
    if host not in settings.allowed_result_hosts:
        raise TryOnProviderError(
            502,
            "provider_untrusted_result_host",
            "Virtual try-on provider returned an untrusted result host.",
        )
    return cleaned


class TryItOnAdapter(StyleTryOnProvider):
    """Async adapter for TryItOn Hairstyle Try-On API."""

    def __init__(self, settings: StyleStudioSettings):
        self._settings = settings

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._settings.tryiton_api_key}",
            "Content-Type": "application/json",
        }

    def _parse_error_name(self, resp: httpx.Response) -> str:
        try:
            body = resp.json() if resp.content else {}
            if isinstance(body, dict):
                err = body.get("error")
                if isinstance(err, dict):
                    return str(err.get("name") or "").strip()
                return str(body.get("name") or "").strip()
        except Exception:
            pass
        return ""

    def _handle_http_error(self, resp: httpx.Response) -> None:
        code = resp.status_code
        err_name = self._parse_error_name(resp)

        if code in (401, 403):
            raise TryOnProviderError(
                503,
                "provider_auth_failed",
                "Virtual try-on provider authentication is unavailable.",
                definitive_rejection=True,
            )
        if code == 402 or err_name == "OutOfCredits":
            raise TryOnProviderError(
                503,
                "provider_credits_exhausted",
                "Virtual try-on service is temporarily unavailable (credits exhausted).",
                definitive_rejection=True,
            )
        if code == 429 or err_name in ("RateLimitExceeded", "ConcurrencyLimitExceeded"):
            raise TryOnProviderError(
                429,
                "provider_rate_limited",
                "Virtual try-on provider is busy. Please wait a moment and try again.",
                definitive_rejection=True,
            )
        if code in (400, 422):
            raise TryOnProviderError(
                400,
                "provider_invalid_input",
                "The uploaded photo or hairstyle could not be processed. Please try a clear front-facing photo.",
                definitive_rejection=True,
            )
        if code == 500 and err_name == "InternalServerError":
            raise TryOnProviderError(
                502,
                "provider_error",
                "Virtual try-on provider rejected the request before queueing.",
                definitive_rejection=True,
            )
        if code == 504:
            raise TryOnProviderError(
                504,
                "provider_gateway_timeout",
                "Virtual try-on submission timed out before provider confirmation.",
                definitive_rejection=False,
            )
        if code in (500, 502, 503) or code >= 500:
            raise TryOnProviderError(
                502 if code == 500 else code,
                "provider_uncertain_error",
                "Virtual try-on submission status is uncertain because the provider returned an unconfirmed server error.",
                definitive_rejection=False,
            )
        raise TryOnProviderError(
            502,
            "provider_uncertain_error",
            "Virtual try-on submission status is uncertain because the provider returned an unrecognized response.",
            definitive_rejection=False,
        )

    async def submit_hairstyle_tryon(
        self,
        *,
        face_image_data_url: str,
        haircut_id: str,
        hair_color: Optional[str] = None,
        output_format: str = "png",
    ) -> ProviderJobSubmitResult:
        if not self._settings.tryiton_api_key:
            raise TryOnProviderError(
                503,
                "missing_credentials",
                "Virtual try-on credentials are not configured.",
                definitive_rejection=True,
            )

        payload: Dict[str, Any] = {
            "face_image": face_image_data_url,
            "haircut": haircut_id,
            "num_samples": 1,
            "output_format": output_format,
        }
        if hair_color and hair_color.strip():
            payload["hair_color"] = hair_color.strip()[:80]

        url = f"{self._settings.tryiton_base_url}/tryon/hairstyle"
        try:
            async with httpx.AsyncClient(timeout=self._settings.request_timeout_seconds) as client:
                resp = await client.post(url, headers=self._headers(), json=payload)
        except httpx.TimeoutException as exc:
            raise TryOnProviderError(
                504,
                "provider_timeout",
                "Virtual try-on submission timed out; job creation could not be confirmed.",
                definitive_rejection=False,
            ) from exc
        except httpx.RequestError as exc:
            raise TryOnProviderError(
                502,
                "provider_network_error",
                "Unable to confirm virtual try-on submission due to a network interruption.",
                definitive_rejection=False,
            ) from exc

        if resp.status_code >= 400:
            self._handle_http_error(resp)

        try:
            data = resp.json() if resp.content else {}
        except Exception as exc:
            raise TryOnProviderError(
                502,
                "provider_invalid_response",
                "Virtual try-on provider returned an unreadable response; submission status is uncertain.",
                definitive_rejection=False,
            ) from exc

        if not isinstance(data, dict):
            raise TryOnProviderError(
                502,
                "provider_invalid_response",
                "Virtual try-on provider returned an unexpected response; submission status is uncertain.",
                definitive_rejection=False,
            )

        job_id = str(data.get("jobId") or data.get("job_id") or data.get("id") or "").strip()
        if not job_id:
            raise TryOnProviderError(
                502,
                "provider_invalid_response",
                "Virtual try-on provider response did not include a job ID; submission status is uncertain.",
                definitive_rejection=False,
            )
        return ProviderJobSubmitResult(
            provider_job_id=job_id,
            status=_normalize_status(data.get("status")),
        )

    async def get_job_status(self, *, provider_job_id: str) -> ProviderJobStatusResult:
        if not self._settings.tryiton_api_key:
            raise TryOnProviderError(503, "missing_credentials", "Virtual try-on credentials are not configured.")

        url = f"{self._settings.tryiton_base_url}/status/{provider_job_id}"
        try:
            async with httpx.AsyncClient(timeout=self._settings.request_timeout_seconds) as client:
                resp = await client.get(url, headers=self._headers())
        except httpx.TimeoutException as exc:
            raise TryOnProviderError(504, "provider_timeout", "Timed out checking virtual try-on status.") from exc
        except httpx.RequestError as exc:
            raise TryOnProviderError(502, "provider_network_error", "Unable to reach virtual try-on provider.") from exc

        if resp.status_code >= 400:
            self._handle_http_error(resp)

        data = resp.json() if resp.content else {}
        status_norm = _normalize_status(data.get("status"))
        result_url: Optional[str] = None
        if isinstance(data.get("output"), list) and data["output"]:
            result_url = str(data["output"][0])
        elif isinstance(data.get("images"), list) and data["images"]:
            result_url = str(data["images"][0])
        elif data.get("result_url") or data.get("imageUrl") or data.get("url"):
            result_url = str(data.get("result_url") or data.get("imageUrl") or data.get("url"))

        if result_url:
            result_url = validate_provider_result_url(result_url, self._settings)

        err_msg = "Virtual try-on generation failed. Please try another style or continue booking." if status_norm == "failed" else None
        return ProviderJobStatusResult(
            provider_job_id=provider_job_id,
            status=status_norm,
            result_image_url=result_url,
            error_message=err_msg,
        )
