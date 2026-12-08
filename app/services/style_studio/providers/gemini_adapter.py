"""Google Gemini image-editing adapter for Style Studio virtual hairstyle try-on."""

from __future__ import annotations

import time
import uuid
from typing import Dict, Optional, Tuple

import httpx

from app.services.style_studio.config import StyleStudioSettings
from app.services.style_studio.face_style_catalog import get_supported_haircut
from app.services.style_studio.provider_base import (
    ProviderJobStatusResult,
    ProviderJobSubmitResult,
    StyleTryOnProvider,
    TryOnProviderError,
)

# In-memory TTL store for completed Gemini data-URI results keyed by provider_job_id
_GEMINI_JOB_RESULTS: Dict[str, Tuple[float, str]] = {}


def _prune_expired(ttl_seconds: int = 3600) -> None:
    now = time.time()
    expired = [k for k, (ts, _) in _GEMINI_JOB_RESULTS.items() if now - ts > ttl_seconds]
    for k in expired:
        _GEMINI_JOB_RESULTS.pop(k, None)


def _split_data_url(data_url: str) -> Tuple[str, str]:
    if "," in data_url and data_url.startswith("data:"):
        header, b64 = data_url.split(",", 1)
        mime = header.split(";")[0].replace("data:", "").strip() or "image/jpeg"
        return mime, b64.strip()
    return "image/jpeg", data_url.strip()


class GeminiStyleAdapter(StyleTryOnProvider):
    """Uses Gemini multimodal image generation to apply a requested hairstyle & color."""

    def __init__(self, settings: StyleStudioSettings):
        self.settings = settings

    async def submit_hairstyle_tryon(
        self,
        *,
        face_image_data_url: str,
        haircut_id: str,
        hair_color: Optional[str] = None,
        output_format: str = "png",
    ) -> ProviderJobSubmitResult:
        if not self.settings.gemini_api_key:
            raise TryOnProviderError(
                503,
                "provider_unconfigured",
                "Gemini API key is not configured.",
                definitive_rejection=True,
            )

        haircut = get_supported_haircut(haircut_id)
        haircut_name = haircut["name"] if haircut else haircut_id
        color_clause = (
            f" with hair color '{hair_color.strip()}'"
            if hair_color and hair_color.strip()
            else ", preserving their natural hair color"
        )
        prompt = (
            f"Edit this portrait photo to realistically show the person wearing a '{haircut_name}' hairstyle"
            f"{color_clause}. Keep the person's exact face, facial features, skin tone, expression, clothing, "
            f"and background unchanged. Output a natural, photorealistic salon preview."
        )

        mime_type, b64_data = _split_data_url(face_image_data_url)
        model = self.settings.gemini_image_model or "gemini-2.5-flash-image"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "contents": [
                {
                    "parts": [
                        {"inline_data": {"mime_type": mime_type, "data": b64_data}},
                        {"text": prompt},
                    ]
                }
            ],
            "generationConfig": {
                "responseModalities": ["TEXT", "IMAGE"],
            },
        }

        try:
            async with httpx.AsyncClient(timeout=float(self.settings.request_timeout_seconds)) as client:
                res = await client.post(
                    url,
                    params={"key": self.settings.gemini_api_key},
                    json=payload,
                )
        except httpx.TimeoutException as exc:
            raise TryOnProviderError(504, "provider_timeout", "Gemini image generation timed out.") from exc
        except httpx.HTTPError as exc:
            raise TryOnProviderError(502, "provider_network_error", f"Gemini request failed: {exc}") from exc

        if res.status_code != 200:
            err_detail = res.text[:240]
            definitive = res.status_code in (400, 401, 403, 404, 422)
            raise TryOnProviderError(
                502 if res.status_code >= 500 else res.status_code,
                "provider_rejected",
                f"Gemini returned HTTP {res.status_code}: {err_detail}",
                definitive_rejection=definitive,
            )

        data = res.json()
        result_data_url = None
        for cand in data.get("candidates") or []:
            parts = ((cand.get("content") or {}).get("parts")) or []
            for part in parts:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    out_mime = inline.get("mimeType") or inline.get("mime_type") or f"image/{output_format}"
                    result_data_url = f"data:{out_mime};base64,{inline['data']}"
                    break
            if result_data_url:
                break

        if not result_data_url:
            raise TryOnProviderError(
                502,
                "provider_no_image",
                "Gemini did not return a generated hairstyle image.",
            )

        _prune_expired(self.settings.job_ttl_seconds)
        job_id = f"gem_{uuid.uuid4().hex[:16]}"
        _GEMINI_JOB_RESULTS[job_id] = (time.time(), result_data_url)
        return ProviderJobSubmitResult(provider_job_id=job_id, status="completed")

    async def get_job_status(self, *, provider_job_id: str) -> ProviderJobStatusResult:
        _prune_expired(self.settings.job_ttl_seconds)
        entry = _GEMINI_JOB_RESULTS.get(provider_job_id)
        if not entry:
            return ProviderJobStatusResult(
                provider_job_id=provider_job_id,
                status="failed",
                error_message="Preview expired or not found.",
            )
        return ProviderJobStatusResult(
            provider_job_id=provider_job_id,
            status="completed",
            result_image_url=entry[1],
        )
