"""Component C — Identity-Preserving Virtual Hairstyle Try-On Image Generation Engine."""

from __future__ import annotations

import base64
import logging
from typing import Any, Dict, Optional, Tuple

import httpx

from .config import ConsultantServiceError, ConsultantSettings

logger = logging.getLogger("ruvexi.consultant.image_engine")

IDENTITY_DISCLAIMER = (
    "AI-generated preview is illustrative only. Individual hair texture, cowlicks, density, and barber "
    "execution affect actual haircut outcomes. Regenerate if facial identity does not feel sufficiently preserved."
)


def build_identity_preserving_prompt(
    *,
    hairstyle_name: str,
    hairstyle_description: str,
    view_angle: str,
    customisation: Dict[str, Any],
) -> str:
    angle_label = {"front": "front-facing", "left": "left-side profile", "right": "right-side profile"}.get(view_angle, "front-facing")

    directives = []
    fade = str(customisation.get("fadeType") or "default").replace("_", " ").strip()
    if fade and fade != "default":
        directives.append(f"Fade style: {fade}")
    length = str(customisation.get("hairLength") or "recommended").replace("_", " ").strip()
    if length and length != "recommended":
        directives.append(f"Overall length adjustment: {length}")
    volume = str(customisation.get("frontVolume") or "medium").replace("_", " ").strip()
    if volume:
        directives.append(f"Front volume: {volume}")
    texture = str(customisation.get("hairTexture") or "natural").replace("_", " ").strip()
    if texture and texture != "natural":
        directives.append(f"Hair texture finish: {texture}")
    fringe = str(customisation.get("fringe") or "none").replace("_", " ").strip()
    if fringe and fringe != "none":
        directives.append(f"Fringe: {fringe}")
    side_part = str(customisation.get("sidePart") or "none").replace("_", " ").strip()
    if side_part and side_part != "none":
        directives.append(f"Side part: {side_part}")
    direction = str(customisation.get("hairDirection") or "natural").replace("_", " ").strip()
    if direction and direction != "natural":
        directives.append(f"Hair styling direction: {direction}")
    beard = str(customisation.get("beardCompatibility") or "keep_current").replace("_", " ").strip()
    if beard and beard != "keep_current":
        directives.append(f"Beard pairing: {beard} (blend sideburns naturally)")
    color = str(customisation.get("hairColor") or "keep_natural").replace("_", " ").strip()
    if color and color != "keep_natural":
        directives.append(f"Hair colour: {color}")
    else:
        directives.append("Preserve the person's exact natural hair colour")

    custom_block = "; ".join(directives)
    return (
        f"Edit this {angle_label} portrait photograph to show the exact same person wearing the hairstyle "
        f"'{hairstyle_name}' ({hairstyle_description}). "
        f"Customisation details: {custom_block}. "
        f"STRICT IDENTITY PRESERVATION RULES: "
        f"Keep the person's exact identity, face shape, eyes, eyebrows, nose, lips, ears, jawline, skin tone, "
        f"facial expression, glasses/accessories if any (do not add obstructions), clothing, lighting direction, "
        f"and background completely unchanged. "
        f"Only modify the hair and natural hairline transitions. "
        f"Render photorealistic individual hair strands, realistic scalp shadows, accurate head contour, and natural hair growth direction. "
        f"Do NOT apply a pasted sticker overlay, beauty smoothing filter, or change the person's age or facial features."
    )


class HairConsultantImageEngine:
    """Pluggable identity-preserving image editing engine (Gemini primary, TryItOn optional)."""

    def __init__(self, settings: Optional[ConsultantSettings] = None):
        self.settings = settings or ConsultantSettings.from_env()

    async def generate_preview_bytes(
        self,
        *,
        source_photo_bytes: bytes,
        source_mime: str = "image/jpeg",
        hairstyle_name: str,
        hairstyle_description: str,
        tryon_haircut_id: str,
        view_angle: str,
        customisation: Dict[str, Any],
    ) -> Tuple[bytes, str, str, str]:
        """Returns (image_bytes, mime_type, provider_name, model_name)."""
        if self.settings.tryon_provider == "tryiton":
            return await self._run_tryiton(
                source_photo_bytes=source_photo_bytes,
                source_mime=source_mime,
                tryon_haircut_id=tryon_haircut_id,
                customisation=customisation,
            )
        return await self._run_gemini_image(
            source_photo_bytes=source_photo_bytes,
            source_mime=source_mime,
            hairstyle_name=hairstyle_name,
            hairstyle_description=hairstyle_description,
            view_angle=view_angle,
            customisation=customisation,
        )

    async def _run_gemini_image(
        self,
        *,
        source_photo_bytes: bytes,
        source_mime: str,
        hairstyle_name: str,
        hairstyle_description: str,
        view_angle: str,
        customisation: Dict[str, Any],
    ) -> Tuple[bytes, str, str, str]:
        if not self.settings.gemini_api_key:
            raise ConsultantServiceError(
                503,
                "tryon_unconfigured",
                "Virtual try-on image provider (GEMINI_API_KEY) is not configured.",
            )

        prompt = build_identity_preserving_prompt(
            hairstyle_name=hairstyle_name,
            hairstyle_description=hairstyle_description,
            view_angle=view_angle,
            customisation=customisation,
        )
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.settings.image_model}:generateContent"
        payload = {
            "contents": [
                {
                    "parts": [
                        {"inline_data": {"mime_type": source_mime, "data": base64.b64encode(source_photo_bytes).decode("ascii")}},
                        {"text": prompt},
                    ]
                }
            ],
            "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
        }

        try:
            async with httpx.AsyncClient(timeout=float(self.settings.request_timeout_seconds)) as client:
                res = await client.post(url, params={"key": self.settings.gemini_api_key}, json=payload)
        except httpx.TimeoutException as exc:
            raise ConsultantServiceError(504, "tryon_timeout", "Virtual hairstyle preview timed out. Please retry.") from exc
        except httpx.HTTPError as exc:
            raise ConsultantServiceError(502, "tryon_network_error", f"Could not reach virtual try-on provider: {exc}") from exc

        if res.status_code != 200:
            logger.error("Gemini try-on HTTP %s: %s", res.status_code, res.text[:240])
            raise ConsultantServiceError(
                502 if res.status_code >= 500 else res.status_code,
                "tryon_provider_error",
                f"Virtual try-on provider returned HTTP {res.status_code}.",
            )

        body = res.json() or {}
        for cand in body.get("candidates") or []:
            for part in ((cand.get("content") or {}).get("parts")) or []:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    out_mime = inline.get("mimeType") or inline.get("mime_type") or "image/png"
                    raw = base64.b64decode(inline["data"])
                    return raw, out_mime, "gemini", self.settings.image_model

        raise ConsultantServiceError(
            502,
            "tryon_no_image",
            "Image generation model did not return a preview image. Try regenerating with a clearer front photo.",
        )

    async def _run_tryiton(
        self,
        *,
        source_photo_bytes: bytes,
        source_mime: str,
        tryon_haircut_id: str,
        customisation: Dict[str, Any],
    ) -> Tuple[bytes, str, str, str]:
        if not self.settings.tryiton_api_key:
            raise ConsultantServiceError(
                503,
                "tryon_unconfigured",
                "TryItOn provider selected but TRYITON_API_KEY is not configured.",
            )
        from app.services.style_studio.config import StyleStudioSettings
        from app.services.style_studio.providers.tryiton_adapter import TryItOnAdapter
        from app.services.style_studio.provider_base import TryOnProviderError

        data_url = f"data:{source_mime};base64,{base64.b64encode(source_photo_bytes).decode('ascii')}"
        adapter = TryItOnAdapter(StyleStudioSettings.from_env())
        try:
            sub = await adapter.submit_hairstyle_tryon(
                face_image_data_url=data_url,
                haircut_id=tryon_haircut_id,
                hair_color=None if customisation.get("hairColor") in (None, "", "keep_natural") else str(customisation.get("hairColor")),
                output_format="png",
            )
            import asyncio
            for _ in range(20):
                st = await adapter.get_job_status(provider_job_id=sub.provider_job_id)
                if st.status == "completed" and st.result_image_url:
                    async with httpx.AsyncClient(timeout=20.0) as client:
                        img_res = await client.get(st.result_image_url)
                        if img_res.status_code == 200:
                            return img_res.content, img_res.headers.get("content-type", "image/png"), "tryiton", "tryiton-v1"
                    break
                if st.status == "failed":
                    raise ConsultantServiceError(502, "tryon_failed", st.error_message or "TryItOn generation failed.")
                await asyncio.sleep(2.0)
            raise ConsultantServiceError(504, "tryon_timeout", "TryItOn preview did not finish in time.")
        except TryOnProviderError as exc:
            raise ConsultantServiceError(exc.status_code, exc.code, exc.message) from exc
