"""Security, tenant isolation, session token signing, rate limits, and PII minimization for S2-07."""

import hashlib
import hmac
import html
import os
import secrets
from typing import Any, Dict, Optional
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.models import AIReceptionistConversationModel, UserModel
from app.core.security import check_rate_limit
from app.services.ai.security import sanitize_untrusted_text, minimize_payload_for_ai
from app.services.ai_receptionist.config import (
    CONVERSATION_RATE_LIMIT_MAX,
    CONVERSATION_RATE_LIMIT_WINDOW_SEC,
    MAX_MESSAGE_LENGTH,
    TENANT_RATE_LIMIT_MAX,
    TENANT_RATE_LIMIT_WINDOW_SEC,
)


class SyntheticCustomerActor:
    """Bounded non-privileged actor for customer-facing AIOrchestrator calls."""

    is_customer_actor = True

    def __init__(self, salon_id: str, branch_id: Optional[str] = None):
        self.id = f"rcp_actor_{salon_id}"
        self.salon_id = salon_id
        self.branch_id = branch_id
        self.role = "CUSTOMER_RECEPTIONIST"


def _signing_secret() -> bytes:
    secret = os.getenv("SECRET_KEY", "ruvexi-dev-secret-key-change-in-prod")
    return secret.encode("utf-8")


def generate_webchat_session_token(conversation_id: str, salon_id: str) -> tuple[str, str]:
    """Returns (raw_token, token_hash) bound to (conversation_id, salon_id)."""
    nonce = secrets.token_urlsafe(24)
    raw = f"{conversation_id}.{nonce}"
    sig = hmac.new(_signing_secret(), f"{salon_id}:{raw}".encode("utf-8"), hashlib.sha256).hexdigest()
    full_token = f"{raw}.{sig}"
    token_hash = hashlib.sha256(full_token.encode("utf-8")).hexdigest()
    return full_token, token_hash


def verify_webchat_session_token(token: str, conversation_id: str, salon_id: str, expected_hash: str) -> bool:
    if not token or not expected_hash:
        return False
    parts = token.split(".")
    if len(parts) != 3:
        return False
    cid, _nonce, sig = parts
    if not hmac.compare_digest(cid, conversation_id):
        return False
    expected_sig = hmac.new(_signing_secret(), f"{salon_id}:{parts[0]}.{parts[1]}".encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return False
    actual_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return hmac.compare_digest(actual_hash, expected_hash)


def sanitize_customer_input(text: str) -> str:
    cleaned = sanitize_untrusted_text(text or "", max_len=MAX_MESSAGE_LENGTH)
    cleaned = html.escape(cleaned, quote=False)
    if not cleaned:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Message cannot be empty.")
    return cleaned


def enforce_receptionist_rate_limits(salon_id: str, conversation_id: str) -> None:
    if not check_rate_limit("rcp_tenant", salon_id, TENANT_RATE_LIMIT_MAX, TENANT_RATE_LIMIT_WINDOW_SEC):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Salon receptionist rate limit exceeded.")
    if not check_rate_limit("rcp_conv", f"{salon_id}:{conversation_id}", CONVERSATION_RATE_LIMIT_MAX, CONVERSATION_RATE_LIMIT_WINDOW_SEC):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Conversation rate limit exceeded.")


def minimize_context_for_ai(context: Dict[str, Any]) -> Dict[str, Any]:
    """Strip PII/secrets before passing context to AIOrchestrator."""
    return minimize_payload_for_ai(context)


def assert_staff_conversation_access(
    user: UserModel,
    salon_id: str,
    conv: AIReceptionistConversationModel,
    db: Session,
) -> None:
    """Enforces tenant + branch authorization for staff inbox operations."""
    from app.api.v1.router import assert_record_branch_access, is_manager_or_admin

    if conv.salon_id != salon_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-tenant conversation access denied.")

    if conv.branch_id:
        assert_record_branch_access(user, salon_id, conv.branch_id, db)
    elif not is_manager_or_admin(user):
        # Receptionist locked to a branch cannot view unassigned salon-wide conversations
        from app.api.v1.router import resolve_user_branch_id
        if resolve_user_branch_id(user, salon_id, db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Branch-scoped staff cannot access unassigned conversations.")
