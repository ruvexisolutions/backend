"""Bounded, TTL-expiring, tenant- and user-isolated conversation store for S2-06."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
import threading
import time
from typing import Dict, List, Optional
import uuid
from fastapi import HTTPException, status

from app.services.ai_assistant.config import (
    CONVERSATION_TTL_SECONDS,
    MAX_CONVERSATIONS_IN_STORE,
    MAX_HISTORY_MESSAGES,
)


def _configured_worker_count() -> int:
    for var in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "WORKERS"):
        raw = os.getenv(var, "").strip()
        if raw.isdigit() and int(raw) > 1:
            return int(raw)
    return 1


def validate_conversation_storage_runtime() -> None:
    """
    Prevent silent fallback to process-local conversation memory in multi-worker deployments.
    When worker count > 1 and REDIS_URL is unset, fail explicitly with HTTP 503.
    """
    redis_url = os.getenv("REDIS_URL", "").strip()
    workers = _configured_worker_count()
    if workers > 1 and not redis_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Configuration error: multi-worker AI Assistant deployment "
                f"(workers={workers}) requires REDIS_URL for shared conversation storage."
            ),
        )


@dataclass
class ConversationMessage:
    message_id: str
    role: str  # "user" or "assistant"
    content: str
    created_at: str
    used_tools: List[str] = field(default_factory=list)


@dataclass
class ConversationSession:
    conversation_id: str
    salon_id: str
    user_id: str
    branch_scope: Optional[str]
    created_at: str
    updated_at: str
    expires_at_mono: float
    messages: List[ConversationMessage] = field(default_factory=list)


class ConversationStore:
    """
    Thread-safe bounded conversation store partitioned by (salon_id, user_id).
    Note: Stores only sanitized user/assistant text turns — never raw tool payloads or PII.
    """

    def __init__(
        self,
        max_conversations: int = MAX_CONVERSATIONS_IN_STORE,
        ttl_seconds: int = CONVERSATION_TTL_SECONDS,
    ):
        self._lock = threading.Lock()
        self._sessions: Dict[str, ConversationSession] = {}
        self._max = max_conversations
        self._ttl = ttl_seconds

    def _now_iso(self) -> str:
        return datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z"

    def _evict_expired_locked(self, now_mono: float) -> None:
        expired = [cid for cid, s in self._sessions.items() if now_mono >= s.expires_at_mono]
        for cid in expired:
            self._sessions.pop(cid, None)

    def get_or_create(
        self,
        salon_id: str,
        user_id: str,
        branch_scope: Optional[str],
        conversation_id: Optional[str] = None,
    ) -> ConversationSession:
        validate_conversation_storage_runtime()
        now_mono = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now_mono)
            if conversation_id:
                existing = self._sessions.get(conversation_id)
                if existing is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Conversation not found or expired.",
                    )
                if existing.salon_id != salon_id or existing.user_id != user_id:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Access denied to this conversation.",
                    )
                # Lock branch scope so follow-up turns cannot escalate scope
                if existing.branch_scope is not None and branch_scope != existing.branch_scope:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Conversation branch scope cannot be escalated.",
                    )
                existing.expires_at_mono = now_mono + self._ttl
                return existing

            if len(self._sessions) >= self._max:
                oldest = next(iter(self._sessions))
                self._sessions.pop(oldest, None)

            cid = f"conv_{uuid.uuid4().hex[:12]}"
            now_iso = self._now_iso()
            session = ConversationSession(
                conversation_id=cid,
                salon_id=salon_id,
                user_id=user_id,
                branch_scope=branch_scope,
                created_at=now_iso,
                updated_at=now_iso,
                expires_at_mono=now_mono + self._ttl,
            )
            self._sessions[cid] = session
            return session

    def append_turn(
        self,
        session: ConversationSession,
        user_text: str,
        assistant_text: str,
        used_tools: List[str],
    ) -> str:
        msg_id = f"msg_{uuid.uuid4().hex[:12]}"
        now_iso = self._now_iso()
        with self._lock:
            session.messages.append(
                ConversationMessage(
                    message_id=f"msg_{uuid.uuid4().hex[:12]}",
                    role="user",
                    content=user_text,
                    created_at=now_iso,
                )
            )
            session.messages.append(
                ConversationMessage(
                    message_id=msg_id,
                    role="assistant",
                    content=assistant_text,
                    created_at=now_iso,
                    used_tools=list(used_tools),
                )
            )
            if len(session.messages) > MAX_HISTORY_MESSAGES:
                session.messages = session.messages[-MAX_HISTORY_MESSAGES:]
            session.updated_at = now_iso
            session.expires_at_mono = time.monotonic() + self._ttl
        return msg_id

    def list_for_user(self, salon_id: str, user_id: str) -> List[Dict[str, object]]:
        now_mono = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now_mono)
            return [
                {
                    "conversationId": s.conversation_id,
                    "branchScope": s.branch_scope,
                    "messageCount": len(s.messages),
                    "createdAt": s.created_at,
                    "updatedAt": s.updated_at,
                }
                for s in self._sessions.values()
                if s.salon_id == salon_id and s.user_id == user_id
            ]

    def get_for_user(self, salon_id: str, user_id: str, conversation_id: str) -> Dict[str, object]:
        now_mono = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now_mono)
            s = self._sessions.get(conversation_id)
            if s is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
            if s.salon_id != salon_id or s.user_id != user_id:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
            return {
                "conversationId": s.conversation_id,
                "branchScope": s.branch_scope,
                "createdAt": s.created_at,
                "updatedAt": s.updated_at,
                "messages": [
                    {
                        "messageId": m.message_id,
                        "role": m.role,
                        "content": m.content,
                        "usedTools": m.used_tools,
                        "createdAt": m.created_at,
                    }
                    for m in s.messages
                ],
            }

    def delete_for_user(self, salon_id: str, user_id: str, conversation_id: str) -> None:
        now_mono = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now_mono)
            s = self._sessions.get(conversation_id)
            if s is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
            if s.salon_id != salon_id or s.user_id != user_id:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
            self._sessions.pop(conversation_id, None)

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()


class RedisConversationStore:
    """
    Shared Redis-backed conversation store for multi-worker deployments.
    Partitions keys by conversation_id and (salon_id, user_id) with strict TTL.
    Never falls back to process-local memory on Redis failure.
    """

    def __init__(
        self,
        redis_url: str,
        ttl_seconds: int = CONVERSATION_TTL_SECONDS,
        socket_timeout: float = 3.0,
    ):
        import redis
        self._redis_mod = redis
        self._client = redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=socket_timeout,
            socket_timeout=socket_timeout,
            retry_on_timeout=True,
            protocol=2,
            lib_name=None,
            lib_version=None,
        )
        self._ttl = ttl_seconds

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass

    def _unavailable(self) -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Shared conversation storage (Redis) is temporarily unavailable.",
        )

    @staticmethod
    def _conv_key(conversation_id: str) -> str:
        return f"ruvexi:ai_assistant:conv:{conversation_id}"

    @staticmethod
    def _user_idx_key(salon_id: str, user_id: str) -> str:
        return f"ruvexi:ai_assistant:user:{salon_id}:{user_id}"

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z"

    def _serialize(self, s: ConversationSession) -> str:
        return json.dumps({
            "conversation_id": s.conversation_id,
            "salon_id": s.salon_id,
            "user_id": s.user_id,
            "branch_scope": s.branch_scope,
            "created_at": s.created_at,
            "updated_at": s.updated_at,
            "messages": [
                {
                    "message_id": m.message_id,
                    "role": m.role,
                    "content": m.content,
                    "created_at": m.created_at,
                    "used_tools": m.used_tools,
                }
                for m in s.messages
            ],
        })

    def _deserialize(self, raw: str) -> ConversationSession:
        d = json.loads(raw)
        return ConversationSession(
            conversation_id=d["conversation_id"],
            salon_id=d["salon_id"],
            user_id=d["user_id"],
            branch_scope=d.get("branch_scope"),
            created_at=d["created_at"],
            updated_at=d["updated_at"],
            expires_at_mono=time.monotonic() + self._ttl,
            messages=[
                ConversationMessage(
                    message_id=m["message_id"],
                    role=m["role"],
                    content=m["content"],
                    created_at=m["created_at"],
                    used_tools=m.get("used_tools", []),
                )
                for m in d.get("messages", [])
            ],
        )

    def get_or_create(
        self,
        salon_id: str,
        user_id: str,
        branch_scope: Optional[str],
        conversation_id: Optional[str] = None,
    ) -> ConversationSession:
        try:
            if conversation_id:
                raw = self._client.get(self._conv_key(conversation_id))
                if raw is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Conversation not found or expired.",
                    )
                existing = self._deserialize(raw)
                if existing.salon_id != salon_id or existing.user_id != user_id:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Access denied to this conversation.",
                    )
                if existing.branch_scope is not None and branch_scope != existing.branch_scope:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Conversation branch scope cannot be escalated.",
                    )
                self._client.expire(self._conv_key(conversation_id), self._ttl)
                return existing

            cid = f"conv_{uuid.uuid4().hex[:12]}"
            now_iso = self._now_iso()
            session = ConversationSession(
                conversation_id=cid,
                salon_id=salon_id,
                user_id=user_id,
                branch_scope=branch_scope,
                created_at=now_iso,
                updated_at=now_iso,
                expires_at_mono=time.monotonic() + self._ttl,
            )
            self._client.set(self._conv_key(cid), self._serialize(session), ex=self._ttl)
            idx_key = self._user_idx_key(salon_id, user_id)
            self._client.sadd(idx_key, cid)
            self._client.expire(idx_key, self._ttl)
            return session
        except self._redis_mod.RedisError:
            raise self._unavailable()

    def append_turn(
        self,
        session: ConversationSession,
        user_text: str,
        assistant_text: str,
        used_tools: List[str],
    ) -> str:
        msg_id = f"msg_{uuid.uuid4().hex[:12]}"
        now_iso = self._now_iso()
        session.messages.append(
            ConversationMessage(
                message_id=f"msg_{uuid.uuid4().hex[:12]}",
                role="user",
                content=user_text,
                created_at=now_iso,
            )
        )
        session.messages.append(
            ConversationMessage(
                message_id=msg_id,
                role="assistant",
                content=assistant_text,
                created_at=now_iso,
                used_tools=list(used_tools),
            )
        )
        if len(session.messages) > MAX_HISTORY_MESSAGES:
            session.messages = session.messages[-MAX_HISTORY_MESSAGES:]
        session.updated_at = now_iso
        try:
            self._client.set(
                self._conv_key(session.conversation_id), self._serialize(session), ex=self._ttl
            )
            self._client.expire(self._user_idx_key(session.salon_id, session.user_id), self._ttl)
        except self._redis_mod.RedisError:
            raise self._unavailable()
        return msg_id

    def list_for_user(self, salon_id: str, user_id: str) -> List[Dict[str, object]]:
        try:
            cids = self._client.smembers(self._user_idx_key(salon_id, user_id))
            out: List[Dict[str, object]] = []
            for cid in sorted(cids):
                raw = self._client.get(self._conv_key(cid))
                if raw is None:
                    continue
                s = self._deserialize(raw)
                if s.salon_id == salon_id and s.user_id == user_id:
                    out.append({
                        "conversationId": s.conversation_id,
                        "branchScope": s.branch_scope,
                        "messageCount": len(s.messages),
                        "createdAt": s.created_at,
                        "updatedAt": s.updated_at,
                    })
            return out
        except self._redis_mod.RedisError:
            raise self._unavailable()

    def get_for_user(self, salon_id: str, user_id: str, conversation_id: str) -> Dict[str, object]:
        try:
            raw = self._client.get(self._conv_key(conversation_id))
        except self._redis_mod.RedisError:
            raise self._unavailable()
        if raw is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
        s = self._deserialize(raw)
        if s.salon_id != salon_id or s.user_id != user_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
        return {
            "conversationId": s.conversation_id,
            "branchScope": s.branch_scope,
            "createdAt": s.created_at,
            "updatedAt": s.updated_at,
            "messages": [
                {
                    "messageId": m.message_id,
                    "role": m.role,
                    "content": m.content,
                    "usedTools": m.used_tools,
                    "createdAt": m.created_at,
                }
                for m in s.messages
            ],
        }

    def delete_for_user(self, salon_id: str, user_id: str, conversation_id: str) -> None:
        try:
            raw = self._client.get(self._conv_key(conversation_id))
        except self._redis_mod.RedisError:
            raise self._unavailable()
        if raw is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
        s = self._deserialize(raw)
        if s.salon_id != salon_id or s.user_id != user_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
        try:
            self._client.delete(self._conv_key(conversation_id))
            self._client.srem(self._user_idx_key(salon_id, user_id), conversation_id)
        except self._redis_mod.RedisError:
            raise self._unavailable()


conversation_store = ConversationStore()
_redis_store_cache: Dict[str, RedisConversationStore] = {}


def get_conversation_store():
    """
    Returns RedisConversationStore when REDIS_URL is configured; otherwise enforces
    single-worker runtime check before returning process-local ConversationStore.
    """
    redis_url = os.getenv("REDIS_URL", "").strip()
    if redis_url:
        if redis_url not in _redis_store_cache:
            _redis_store_cache[redis_url] = RedisConversationStore(redis_url)
        return _redis_store_cache[redis_url]
    validate_conversation_storage_runtime()
    return conversation_store

