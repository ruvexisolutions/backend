"""Dual-layer (Redis ephemeral + PostgreSQL durable) conversation storage for S2-07."""

import json
import os
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.models import (
    AIReceptionistConversationModel,
    AIReceptionistMessageModel,
)
from app.services.ai_receptionist.config import MAX_HISTORY_MESSAGES, SESSION_TTL_SECONDS

try:
    import redis  # type: ignore
    from redis.exceptions import RedisError  # type: ignore
except Exception:  # pragma: no cover
    redis = None
    RedisError = Exception


class InMemoryReceptionistSessionStore:
    """Single-worker ephemeral session cache for active receptionist turns."""

    def __init__(self, ttl_seconds: int = SESSION_TTL_SECONDS):
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._data: Dict[str, tuple[float, Dict[str, Any]]] = {}

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            item = self._data.get(key)
            if not item:
                return None
            exp, payload = item
            if exp < now:
                del self._data[key]
                return None
            return dict(payload)

    def set(self, key: str, payload: Dict[str, Any]) -> None:
        with self._lock:
            self._data[key] = (time.monotonic() + self._ttl, dict(payload))


class RedisReceptionistSessionStore:
    """Redis-backed shared ephemeral session cache for multi-worker deployments."""

    def __init__(self, redis_url: str, ttl_seconds: int = SESSION_TTL_SECONDS):
        if redis is None:
            raise HTTPException(status_code=503, detail="redis package is not installed.")
        self._ttl = ttl_seconds
        self._client = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=3.0,
            socket_timeout=3.0,
            retry_on_timeout=True,
            protocol=2,
            lib_name=None,
            lib_version=None,
        )

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        try:
            raw = self._client.get(f"rcp_sess:{key}")
            return json.loads(raw) if raw else None
        except RedisError:
            raise HTTPException(status_code=503, detail="Receptionist Redis session store unavailable.")

    def set(self, key: str, payload: Dict[str, Any]) -> None:
        try:
            self._client.set(f"rcp_sess:{key}", json.dumps(payload), ex=self._ttl)
        except RedisError:
            raise HTTPException(status_code=503, detail="Receptionist Redis session store unavailable.")


_SESSION_STORE_LOCK = threading.Lock()
_INMEM_SESSION_STORE = InMemoryReceptionistSessionStore()
_REDIS_SESSION_STORE: Optional[RedisReceptionistSessionStore] = None


def validate_receptionist_storage_runtime() -> None:
    redis_url = (os.getenv("REDIS_URL") or "").strip()
    if redis_url:
        return
    for env_key in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "WORKERS"):
        raw = (os.getenv(env_key) or "").strip()
        if raw.isdigit() and int(raw) > 1:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="REDIS_URL must be configured for multi-worker AI Receptionist.",
            )


def get_receptionist_session_store():
    global _REDIS_SESSION_STORE
    validate_receptionist_storage_runtime()
    redis_url = (os.getenv("REDIS_URL") or "").strip()
    if not redis_url:
        return _INMEM_SESSION_STORE
    with _SESSION_STORE_LOCK:
        if _REDIS_SESSION_STORE is None:
            _REDIS_SESSION_STORE = RedisReceptionistSessionStore(redis_url)
        return _REDIS_SESSION_STORE


def get_or_create_conversation(
    db: Session,
    *,
    salon_id: str,
    channel: str,
    channel_account_id: str,
    external_user_id: str,
    branch_id: Optional[str] = None,
    customer_id: Optional[str] = None,
    customer_name: Optional[str] = None,
    identity_verified: bool = False,
) -> AIReceptionistConversationModel:
    conv = (
        db.query(AIReceptionistConversationModel)
        .filter(
            AIReceptionistConversationModel.salon_id == salon_id,
            AIReceptionistConversationModel.channel == channel,
            AIReceptionistConversationModel.external_user_id == external_user_id,
            AIReceptionistConversationModel.control_mode != "closed",
        )
        .order_by(AIReceptionistConversationModel.updated_at.desc())
        .first()
    )
    if conv:
        if customer_id and not conv.customer_id:
            conv.customer_id = customer_id
        if customer_name and not conv.customer_name:
            conv.customer_name = customer_name
        if identity_verified and not conv.identity_verified:
            conv.identity_verified = True
        if branch_id and not conv.branch_id:
            conv.branch_id = branch_id
        db.flush()
        return conv

    conv = AIReceptionistConversationModel(
        salon_id=salon_id,
        branch_id=branch_id,
        channel=channel,
        channel_account_id=channel_account_id,
        external_user_id=external_user_id,
        customer_id=customer_id,
        customer_name=customer_name,
        identity_verified=identity_verified,
        state="COLLECTING_DETAILS",
        booking_draft_json="{}",
        control_mode="ai",
        unread_count=0,
    )
    db.add(conv)
    db.flush()
    return conv


def append_message(
    db: Session,
    *,
    conv: AIReceptionistConversationModel,
    sender_type: str,
    content: str,
    sender_id: Optional[str] = None,
    external_message_id: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Optional[AIReceptionistMessageModel]:
    """Appends a message idempotently. Returns None if external_message_id already exists for this salon."""
    if external_message_id:
        existing = (
            db.query(AIReceptionistMessageModel)
            .filter(
                AIReceptionistMessageModel.salon_id == conv.salon_id,
                AIReceptionistMessageModel.external_message_id == external_message_id,
            )
            .first()
        )
        if existing:
            return None

    now = datetime.utcnow()
    msg = AIReceptionistMessageModel(
        conversation_id=conv.id,
        salon_id=conv.salon_id,
        sender_type=sender_type,
        sender_id=sender_id,
        content=content,
        external_message_id=external_message_id,
        metadata_json=json.dumps(metadata or {}),
        created_at=now,
    )
    db.add(msg)
    conv.last_message_preview = (content or "")[:240]
    conv.last_message_at = now
    conv.updated_at = now
    if sender_type == "customer":
        conv.unread_count = (conv.unread_count or 0) + 1
    elif sender_type == "staff":
        conv.unread_count = 0
    db.flush()
    return msg


def list_recent_messages(db: Session, conversation_id: str, limit: int = MAX_HISTORY_MESSAGES) -> List[AIReceptionistMessageModel]:
    rows = (
        db.query(AIReceptionistMessageModel)
        .filter(AIReceptionistMessageModel.conversation_id == conversation_id)
        .order_by(AIReceptionistMessageModel.created_at.desc())
        .limit(limit)
        .all()
    )
    return list(reversed(rows))
