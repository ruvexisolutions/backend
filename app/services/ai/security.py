"""AI authorization, branch scoping, input sanitization, PII minimization, and output hygiene."""

import re
from typing import Any, Dict, Iterable, Optional, Set
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.models import UserModel
from app.services.ai.schemas import AIErrorCode, AIFeature, AIProviderError


# Features restricted strictly to salon managers/owners/admins
OWNER_ONLY_FEATURES: Set[AIFeature] = {
    AIFeature.BUSINESS_INSIGHTS,
    AIFeature.CUSTOMER_INTELLIGENCE,
    AIFeature.INVENTORY_INTELLIGENCE,
    AIFeature.MARKETING,
}

# Sensitive keys that must never leave the backend to external AI providers
SENSITIVE_FIELD_NAMES = {
    "password",
    "password_hash",
    "otp",
    "otp_code",
    "token",
    "access_token",
    "refresh_token",
    "jwt",
    "secret",
    "api_key",
    "openai_api_key",
    "gemini_api_key",
    "razorpay_key_secret",
    "webhook_secret",
    "encrypted_access_token",
    "bank_account_number",
    "bankaccountnumber",
    "bank_ifsc",
    "bankifsc",
    "phone",
    "customer_phone",
    "recipient_phone",
    "email",
    "customer_email",
    "upi_id",
    "upi_vpa_snapshot",
    "authorization",
}

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s\-]{7,14}\d)(?!\w)")
_BEARER_OR_KEY_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\b")
_HTML_SCRIPT_RE = re.compile(r"<\s*script[^>]*>.*?<\s*/\s*script\s*>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def authorize_ai_feature(
    user: UserModel,
    salon_id: str,
    feature: AIFeature,
    requested_branch_id: Optional[str],
    db: Session,
) -> Optional[str]:
    """
    Enforces role + branch authorization using existing RUVEXI helpers.
    Returns the authorized branch_id (or None if salon-wide manager).
    """
    from app.api.v1.router import is_manager_or_admin, resolve_authorized_branch_id
    from app.core.models import BranchModel

    if getattr(user, "is_customer_actor", False):
        if feature != AIFeature.RECEPTIONIST or getattr(user, "salon_id", None) != salon_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Customer-facing receptionist actor is restricted to its own salon receptionist feature.",
            )
        if requested_branch_id:
            branch = (
                db.query(BranchModel)
                .filter(BranchModel.id == requested_branch_id, BranchModel.salon_id == salon_id)
                .first()
            )
            if not branch:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Branch not found for salon.")
        return requested_branch_id

    if feature in OWNER_ONLY_FEATURES and not is_manager_or_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access restricted: '{feature.value}' is available only to salon managers/owners.",
        )

    return resolve_authorized_branch_id(user, salon_id, requested_branch_id, db)


def reject_client_overrides(payload: Dict[str, Any]) -> None:
    """Rejects client attempts to override tenant, provider, or model routing."""
    forbidden_override_keys = ("provider", "model", "modelId", "providerOverride")
    for key in forbidden_override_keys:
        if key in payload and payload.get(key) not in (None, ""):
            raise AIProviderError(
                code=AIErrorCode.FORBIDDEN,
                message="Client-supplied provider or model overrides are not permitted.",
                http_status=403,
            )


def sanitize_untrusted_text(text: str, max_len: int = 4000) -> str:
    """Strips control chars and bounds untrusted text before wrapping in data delimiters."""
    cleaned = "".join(ch for ch in (text or "") if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    cleaned = cleaned.replace("</UNTRUSTED_USER_DATA>", "[/UNTRUSTED_USER_DATA]")
    cleaned = cleaned.replace("<UNTRUSTED_USER_DATA>", "[UNTRUSTED_USER_DATA]")
    cleaned = _BEARER_OR_KEY_RE.sub("[REDACTED_SECRET]", cleaned)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    return cleaned.strip()[:max_len]


def minimize_payload_for_ai(data: Any) -> Any:
    """
    Recursively removes sensitive credentials, PII fields, and tokens from context
    before sending any payload to an external AI provider.
    """
    if isinstance(data, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in data.items():
            norm_k = str(k).strip().lower()
            if norm_k in SENSITIVE_FIELD_NAMES or "secret" in norm_k or "password" in norm_k or "token" in norm_k:
                continue
            sanitized[str(k)] = minimize_payload_for_ai(v)
        return sanitized
    if isinstance(data, list):
        return [minimize_payload_for_ai(item) for item in data[:50]]
    if isinstance(data, str):
        return sanitize_untrusted_text(data, max_len=2000)
    return data


def sanitize_output_value(value: Any) -> Any:
    """Removes HTML/script tags from AI-generated output strings."""
    if isinstance(value, str):
        no_script = _HTML_SCRIPT_RE.sub("", value)
        no_tags = _HTML_TAG_RE.sub("", no_script)
        return no_tags.replace("javascript:", "").strip()
    if isinstance(value, list):
        return [sanitize_output_value(v) for v in value]
    if isinstance(value, dict):
        return {k: sanitize_output_value(v) for k, v in value.items()}
    return value


def wrap_untrusted_prompt(user_prompt: str, context: Optional[Dict[str, Any]] = None) -> str:
    """Frames untrusted user text and minimized context safely."""
    safe_prompt = sanitize_untrusted_text(user_prompt, max_len=4000)
    parts = [f"<UNTRUSTED_USER_DATA>\n{safe_prompt}\n</UNTRUSTED_USER_DATA>"]
    if context:
        minimized = minimize_payload_for_ai(context)
        parts.append(f"<AUTHORIZED_CONTEXT_SUMMARY>\n{minimized}\n</AUTHORIZED_CONTEXT_SUMMARY>")
    return "\n\n".join(parts)
