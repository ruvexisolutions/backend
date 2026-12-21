"""Component A — Independent AI Facial & Hair Characteristics Analysis Engine (Gemini Vision)."""

from __future__ import annotations

import base64
import json
import logging
import re
from typing import Any, Dict, List, Optional

import httpx

from .config import ConsultantServiceError, ConsultantSettings

logger = logging.getLogger("ruvexi.consultant.analysis")

NON_MEDICAL_HAIR_DISCLAIMER = (
    "Visual styling observation only based on uploaded photographs — not a medical diagnosis "
    "or assessment of hair-loss conditions. Consult a qualified dermatologist for medical concerns."
)

ANALYSIS_SYSTEM_PROMPT = """You are a senior master barber and facial-proportion styling analyst.
Analyse the provided front, left-profile, and right-profile photographs objectively (plus any MediaPipe landmark ratios supplied).
Return STRICT VALID JSON only (no markdown fences, no prose outside JSON) matching this exact schema:
{
  "facial": {
    "primaryFaceShape": "oval|round|square|oblong|heart|diamond|combination",
    "secondaryCharacteristics": ["e.g. slightly broad cheekbones", "softly tapered jaw"],
    "isHybrid": true,
    "proportions": {
      "faceLength": "short|balanced|long",
      "faceWidth": "narrow|balanced|wide",
      "foreheadWidth": "narrow|balanced|broad",
      "cheekboneWidth": "narrow|balanced|prominent",
      "jawlineStructure": "soft|rounded|balanced|angular|broad",
      "chinProportions": "narrow|pointed|rounded|square|balanced"
    },
    "hairlineShape": "straight|rounded|widows_peak|slightly_receded_temples|high|uneven|obscured",
    "symmetryNotes": "concise factual observation",
    "confidenceScore": 0.0,
    "confidenceLevel": "high|medium|low",
    "explanation": "2-3 concise sentences explaining the facial findings objectively",
    "uncertaintyNotes": "any angle, lighting, beard, or hair coverage limitations"
  },
  "hair": {
    "hairType": "straight|wavy|curly|coily|uncertain",
    "density": "low|medium|high|uncertain",
    "thickness": "fine|medium|coarse|uncertain",
    "volume": "low|medium|high|uncertain",
    "naturalDirection": "e.g. forward-right growth with mild crown lift",
    "existingLength": "short|medium|long",
    "hairlineCharacteristics": "concise visual description of framing/edges",
    "visibleRecessionNotes": "objective visual note only (never diagnose hair-loss conditions or medical issues); state 'None clearly visible' if unremarkable",
    "confidenceScore": 0.0,
    "confidenceLevel": "high|medium|low"
  }
}
Rules:
- Never force an uncertain face into one rigid category; set isHybrid=true and explain nuance.
- NEVER make medical diagnoses or infer medical hair-loss conditions.
- If a feature cannot be seen clearly, mark it 'uncertain' and explain why in uncertaintyNotes.
- confidenceScore must be between 0.0 and 1.0."""


def _extract_json_object(text: str) -> Dict[str, Any]:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    raise ConsultantServiceError(
        502,
        "analysis_invalid_json",
        "AI vision provider returned an unreadable analysis format. Please retry.",
    )


def _clamp_conf(val: Any) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return 0.5
    if f > 1.0:
        f = f / 100.0
    return round(max(0.0, min(1.0, f)), 2)


def _conf_level(score: float, raw: Any) -> str:
    txt = str(raw or "").strip().lower()
    if txt in ("high", "medium", "low"):
        return txt
    if score >= 0.78:
        return "high"
    if score >= 0.55:
        return "medium"
    return "low"


class HairConsultantAnalysisEngine:
    """Independent facial + hair visual analysis component (upgradeable without touching recommendations/try-on)."""

    def __init__(self, settings: Optional[ConsultantSettings] = None):
        self.settings = settings or ConsultantSettings.from_env()

    async def analyze_photos(
        self,
        *,
        front_bytes: bytes,
        left_bytes: bytes,
        right_bytes: bytes,
        mediapipe_metrics: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if not self.settings.analysis_configured:
            raise ConsultantServiceError(
                503,
                "analysis_unconfigured",
                "AI analysis provider (GEMINI_API_KEY) is not configured on the backend.",
            )

        metrics_note = ""
        if mediapipe_metrics:
            metrics_note = (
                f"\nClient-side MediaPipe landmark ratios (treat as supportive geometric evidence): "
                f"{json.dumps(mediapipe_metrics)}"
            )

        parts: List[Dict[str, Any]] = [
            {"text": ANALYSIS_SYSTEM_PROMPT + metrics_note},
            {"text": "Photograph 1 — Front-facing:"},
            {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(front_bytes).decode("ascii")}},
            {"text": "Photograph 2 — Left-side profile:"},
            {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(left_bytes).decode("ascii")}},
            {"text": "Photograph 3 — Right-side profile:"},
            {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(right_bytes).decode("ascii")}},
        ]

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.settings.analysis_model}:generateContent"
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        }

        try:
            async with httpx.AsyncClient(timeout=float(self.settings.request_timeout_seconds)) as client:
                res = await client.post(url, params={"key": self.settings.gemini_api_key}, json=payload)
        except httpx.TimeoutException as exc:
            raise ConsultantServiceError(504, "analysis_timeout", "AI facial & hair analysis timed out. Please retry.") from exc
        except httpx.HTTPError as exc:
            raise ConsultantServiceError(502, "analysis_network_error", f"Could not reach AI analysis provider: {exc}") from exc

        if res.status_code != 200:
            logger.error("Gemini analysis HTTP %s: %s", res.status_code, res.text[:240])
            raise ConsultantServiceError(
                502 if res.status_code >= 500 else res.status_code,
                "analysis_provider_error",
                f"AI analysis provider rejected the request (HTTP {res.status_code}).",
            )

        body = res.json() or {}
        raw_text = ""
        for cand in body.get("candidates") or []:
            for p in ((cand.get("content") or {}).get("parts")) or []:
                if isinstance(p.get("text"), str):
                    raw_text += p["text"]
        if not raw_text.strip():
            raise ConsultantServiceError(502, "analysis_empty_response", "AI analysis provider returned an empty response.")

        parsed = _extract_json_object(raw_text)
        facial = parsed.get("facial") if isinstance(parsed.get("facial"), dict) else {}
        hair = parsed.get("hair") if isinstance(parsed.get("hair"), dict) else {}

        allowed_shapes = {"oval", "round", "square", "oblong", "heart", "diamond", "combination", "uncertain"}
        shape_raw = str(facial.get("primaryFaceShape") or "uncertain").strip().lower()
        primary_shape = shape_raw if shape_raw in allowed_shapes else "combination"
        f_conf = _clamp_conf(facial.get("confidenceScore"))
        h_conf = _clamp_conf(hair.get("confidenceScore"))

        secondary_raw = facial.get("secondaryCharacteristics")
        secondary = [str(s).strip() for s in secondary_raw if str(s).strip()][:6] if isinstance(secondary_raw, list) else []

        return {
            "provider": "gemini",
            "model": self.settings.analysis_model,
            "facial": {
                "primaryFaceShape": primary_shape,
                "secondaryCharacteristics": secondary,
                "isHybrid": bool(facial.get("isHybrid", primary_shape == "combination" or len(secondary) > 0)),
                "proportions": facial.get("proportions") if isinstance(facial.get("proportions"), dict) else {},
                "hairlineShape": str(facial.get("hairlineShape") or "").strip()[:64],
                "symmetryNotes": str(facial.get("symmetryNotes") or "").strip(),
                "confidenceScore": f_conf,
                "confidenceLevel": _conf_level(f_conf, facial.get("confidenceLevel")),
                "explanation": str(facial.get("explanation") or "").strip(),
                "uncertaintyNotes": str(facial.get("uncertaintyNotes") or "").strip(),
            },
            "hair": {
                "hairType": str(hair.get("hairType") or "uncertain").strip().lower(),
                "density": str(hair.get("density") or "uncertain").strip().lower(),
                "thickness": str(hair.get("thickness") or "uncertain").strip().lower(),
                "volume": str(hair.get("volume") or "uncertain").strip().lower(),
                "naturalDirection": str(hair.get("naturalDirection") or "").strip()[:128],
                "existingLength": str(hair.get("existingLength") or "").strip()[:64],
                "hairlineCharacteristics": str(hair.get("hairlineCharacteristics") or "").strip(),
                "visibleRecessionNotes": str(hair.get("visibleRecessionNotes") or "None clearly visible.").strip(),
                "confidenceScore": h_conf,
                "confidenceLevel": _conf_level(h_conf, hair.get("confidenceLevel")),
                "nonMedicalDisclaimer": NON_MEDICAL_HAIR_DISCLAIMER,
            },
        }
