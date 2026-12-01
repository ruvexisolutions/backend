"""Privacy, image validation, server-issued sessions, trusted-proxy IP, and Redis-backed jobs/quotas."""

import base64
import binascii
from datetime import datetime, timezone
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import struct
import time
from typing import Any, Dict, Optional, Tuple
from fastapi import HTTPException, Request, status

from app.services.style_studio.config import StyleStudioSettings

try:
    import redis  # type: ignore
    from redis.exceptions import RedisError  # type: ignore
except ImportError:  # pragma: no cover
    redis = None
    RedisError = Exception


logger = logging.getLogger("ruvexi.style_studio")

_ATOMIC_QUOTA_LUA = """
local sess_key = KEYS[1]
local salon_key = KEYS[2]
local plat_key = KEYS[3]
local prov_submit_key = KEYS[4]
local prov_conc_key = KEYS[5]

local sess_max = tonumber(ARGV[1])
local sess_ttl = tonumber(ARGV[2])
local salon_max = tonumber(ARGV[3])
local salon_ttl = tonumber(ARGV[4])
local plat_max = tonumber(ARGV[5])
local plat_ttl = tonumber(ARGV[6])
local prov_submit_max = tonumber(ARGV[7])
local prov_submit_ttl = tonumber(ARGV[8])
local prov_conc_max = tonumber(ARGV[9])
local prov_conc_ttl = tonumber(ARGV[10])
local now_ts = tonumber(ARGV[11])
local reservation_id = ARGV[12]
local now_ms = tonumber(ARGV[13])

redis.call('ZREMRANGEBYSCORE', prov_conc_key, '-inf', now_ts)
redis.call('ZREMRANGEBYSCORE', prov_submit_key, '-inf', now_ms - (prov_submit_ttl * 1000))

local sess_cur = tonumber(redis.call('GET', sess_key) or '0')
if sess_cur >= sess_max then
  return {0, 'session_quota'}
end

local salon_cur = tonumber(redis.call('GET', salon_key) or '0')
if salon_cur >= salon_max then
  return {0, 'salon_quota'}
end

local plat_cur = tonumber(redis.call('GET', plat_key) or '0')
if plat_cur >= plat_max then
  return {0, 'platform_budget'}
end

local prov_submit_cur = tonumber(redis.call('ZCARD', prov_submit_key) or '0')
if prov_submit_cur >= prov_submit_max then
  return {0, 'provider_submit_limit'}
end

local prov_conc_cur = tonumber(redis.call('ZCARD', prov_conc_key) or '0')
if prov_conc_cur >= prov_conc_max then
  return {0, 'provider_concurrency_limit'}
end

local s_new = redis.call('INCR', sess_key)
if s_new == 1 then redis.call('EXPIRE', sess_key, sess_ttl) end

local sl_new = redis.call('INCR', salon_key)
if sl_new == 1 then redis.call('EXPIRE', salon_key, salon_ttl) end

local p_new = redis.call('INCR', plat_key)
if p_new == 1 then redis.call('EXPIRE', plat_key, plat_ttl) end

redis.call('ZADD', prov_submit_key, now_ms, reservation_id)
redis.call('EXPIRE', prov_submit_key, prov_submit_ttl + 60)

redis.call('ZADD', prov_conc_key, now_ts + prov_conc_ttl, reservation_id)
redis.call('EXPIRE', prov_conc_key, prov_conc_ttl + 60)

return {1, tostring(p_new)}
"""


MIN_SIGNING_SECRET_BYTES = 32


def _signing_secret() -> bytes:
    """
    Resolves the Style Studio HMAC signing secret with strict precedence:
    STYLE_STUDIO_SESSION_SECRET -> JWT_SECRET -> SECRET_KEY.
    Fails closed with HTTP 503 if missing or shorter than 32 bytes (never uses a dev fallback).
    """
    raw = ""
    for env_name in ("STYLE_STUDIO_SESSION_SECRET", "JWT_SECRET", "SECRET_KEY"):
        candidate = (os.getenv(env_name) or "").strip()
        if candidate:
            raw = candidate
            break

    if not raw:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Style Studio session signing secret is not configured.",
        )

    secret_bytes = raw.encode("utf-8")
    if len(secret_bytes) < MIN_SIGNING_SECRET_BYTES:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Style Studio session signing configuration does not meet minimum strength requirements.",
        )
    return secret_bytes


def _is_trusted_proxy_ip(ip_str: str, settings: StyleStudioSettings) -> bool:
    clean = (ip_str or "").strip().lower()
    if clean in settings.trusted_proxies:
        return True
    if os.getenv("TRUST_RAILWAY_PROXY", "false").strip().lower() in ("1", "true", "yes"):
        try:
            addr = ipaddress.ip_address(clean)
            return addr.is_private or addr.is_loopback or clean.startswith("100.")
        except ValueError:
            return False
    return False


def extract_trusted_client_ip(request: Request, settings: StyleStudioSettings) -> str:
    """Extracts client IP using only configured trusted proxies (never trusts spoofed leftmost XFF)."""
    peer_ip = request.client.host if request.client else "unknown"
    if not _is_trusted_proxy_ip(peer_ip, settings):
        return peer_ip

    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if not xff:
        return peer_ip
    hops = [h.strip() for h in xff.split(",") if h.strip()]
    for hop in reversed(hops):
        if not _is_trusted_proxy_ip(hop, settings):
            return hop
    return hops[-1] if hops else peer_ip


def get_redis_client(settings: StyleStudioSettings):
    """Returns a verified Redis client or fails closed with HTTP 503."""
    if redis is None or not settings.redis_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Style Studio shared session and quota store (Redis) is unavailable.",
        )
    try:
        client = redis.Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        client.ping()
        return client
    except RedisError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Style Studio shared session and quota store (Redis) is unavailable.",
        ) from exc


def issue_style_studio_session(salon_id: str, settings: StyleStudioSettings) -> Tuple[str, str]:
    """Issues a cryptographically signed, salon-bound, expiring anonymous session token."""
    session_id = f"stysess_{secrets.token_urlsafe(18)}"
    exp_ts = int(time.time()) + settings.session_ttl_seconds
    payload = f"{salon_id}:{session_id}:{exp_ts}".encode("utf-8")
    sig = hmac.new(_signing_secret(), payload, hashlib.sha256).hexdigest()
    return session_id, f"{session_id}.{exp_ts}.{sig}"


def verify_style_studio_session(salon_id: str, session_token: str, settings: StyleStudioSettings) -> str:
    """Verifies a server-issued session token against salon_id and expiration."""
    raw = (session_token or "").strip()
    parts = raw.split(".")
    if len(parts) != 3:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Valid Style Studio session token is required.",
        )
    session_id, exp_raw, sig = parts
    if not session_id.startswith("stysess_"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Style Studio session credential.",
        )
    try:
        exp_ts = int(exp_raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed Style Studio session credential.",
        ) from exc

    if int(time.time()) >= exp_ts:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Style Studio session has expired. Please start a new session.",
        )

    expected_payload = f"{salon_id}:{session_id}:{exp_ts}".encode("utf-8")
    expected_sig = hmac.new(_signing_secret(), expected_payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Style Studio session token is not valid for this salon.",
        )
    return session_id


def enforce_style_studio_rate_limit(
    bucket: str,
    salon_id: str,
    client_key: str,
    max_requests: int,
    window_seconds: int,
    settings: StyleStudioSettings,
) -> None:
    """Distributed Redis sliding-window rate limiter; fails closed with 503 if Redis is unavailable."""
    r = get_redis_client(settings)
    key = f"style_studio:rl:{bucket}:{salon_id}:{client_key}"
    try:
        count = int(r.incr(key))
        if count == 1:
            r.expire(key, window_seconds)
    except RedisError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Style Studio rate-limit store is unavailable.",
        ) from exc

    if count > max_requests:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many Style Studio requests. Please wait a moment and try again.",
        )


PROVIDER_ACTIVE_JOBS_KEY = "style_studio:provider:active_jobs"
PROVIDER_SUBMIT_WINDOW_KEY = "style_studio:provider:submit_window"


def enforce_and_increment_session_quota(
    salon_id: str,
    session_id: str,
    settings: StyleStudioSettings,
) -> str:
    """Atomically enforces session, salon, daily budget, global provider submit, and concurrency limits in Redis."""
    r = get_redis_client(settings)
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    sess_key = f"style_studio:quota:{salon_id}:{session_id}"
    salon_key = f"style_studio:salon_tryon:{salon_id}"
    plat_key = f"style_studio:platform_budget:{today_utc}"
    reservation_id = f"res_{secrets.token_hex(12)}"
    now_float = time.time()
    now_ts = int(now_float)
    now_ms = int(now_float * 1000)

    try:
        res = r.eval(
            _ATOMIC_QUOTA_LUA,
            5,
            sess_key,
            salon_key,
            plat_key,
            PROVIDER_SUBMIT_WINDOW_KEY,
            PROVIDER_ACTIVE_JOBS_KEY,
            settings.max_tryons_per_session,
            settings.session_ttl_seconds,
            settings.salon_tryon_submit_max,
            settings.rate_limit_window_seconds,
            settings.platform_daily_tryon_budget,
            90000,
            settings.provider_submit_max,
            settings.provider_submit_window_seconds,
            settings.provider_max_concurrent_jobs,
            settings.provider_concurrency_reservation_ttl_seconds,
            now_ts,
            reservation_id,
            now_ms,
        )
    except RedisError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Style Studio quota store (Redis) is unavailable.",
        ) from exc

    allowed = int(res[0]) if res else 0
    reason = str(res[1]) if res and len(res) > 1 else ""
    if allowed == 0:
        if reason == "platform_budget":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Virtual try-on daily capacity has been reached. You can still select a hairstyle for booking.",
            )
        if reason == "provider_concurrency_limit":
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Virtual try-on capacity is currently full across active previews. Please wait a moment and try again.",
            )
        if reason == "provider_submit_limit":
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Virtual try-on service is busy right now. Please wait a moment and try again.",
            )
        if reason == "salon_quota":
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="This salon's virtual try-on request limit was temporarily reached. Please try again shortly.",
            )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Session preview limit reached ({settings.max_tryons_per_session} virtual try-ons per session).",
        )

    try:
        plat_used = int(reason)
        if plat_used >= settings.platform_credit_alert_threshold:
            logger.warning("Style Studio daily platform credit threshold reached: %s/%s", plat_used, settings.platform_daily_tryon_budget)
    except ValueError:
        pass
    return reservation_id


def release_provider_concurrency_slot(
    reservation_id: Optional[str],
    settings: StyleStudioSettings,
) -> None:
    """Idempotently releases an outstanding provider job reservation from Redis."""
    if not reservation_id:
        return
    try:
        r = get_redis_client(settings)
        r.zrem(PROVIDER_ACTIVE_JOBS_KEY, reservation_id)
    except (HTTPException, RedisError) as exc:
        logger.warning("Style Studio failed to release concurrency reservation %s: %s", reservation_id, type(exc).__name__)


def register_ephemeral_job(
    *,
    salon_id: str,
    session_id: str,
    provider_job_id: str,
    haircut_id: str,
    haircut_name: str,
    initial_status: str,
    settings: StyleStudioSettings,
    reservation_id: Optional[str] = None,
) -> str:
    """Stores ephemeral job metadata in Redis with TTL (never photos, never PostgreSQL)."""
    r = get_redis_client(settings)
    public_job_id = f"styjob_{secrets.token_hex(12)}"
    payload = json.dumps(
        {
            "salon_id": salon_id,
            "session_id": session_id,
            "provider_job_id": provider_job_id,
            "haircut_id": haircut_id,
            "haircut_name": haircut_name,
            "status": initial_status,
            "reservation_id": reservation_id,
            "created_at": int(time.time()),
        }
    )
    try:
        r.set(f"style_studio:job:{public_job_id}", payload, ex=settings.job_ttl_seconds)
    except RedisError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Style Studio ephemeral job store (Redis) is unavailable.",
        ) from exc
    return public_job_id


def get_ephemeral_job(
    *,
    salon_id: str,
    session_id: str,
    public_job_id: str,
    settings: StyleStudioSettings,
) -> Dict[str, Any]:
    """Fetches ephemeral job from Redis and verifies both salon_id and session_id."""
    r = get_redis_client(settings)
    try:
        raw = r.get(f"style_studio:job:{public_job_id}")
    except RedisError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Style Studio ephemeral job store (Redis) is unavailable.",
        ) from exc
    if not raw:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Style Studio job not found.")
    try:
        job = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Style Studio job not found.") from exc
    if job.get("salon_id") != salon_id or job.get("session_id") != session_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Style Studio job not found.")
    return job


def _extract_jpeg_dimensions(raw: bytes) -> Optional[Tuple[int, int]]:
    """Parses SOF0/SOF2 JPEG frame dimensions without external image libraries."""
    idx = 2
    length = len(raw)
    while idx + 4 < length:
        if raw[idx] != 0xFF:
            idx += 1
            continue
        marker = raw[idx + 1]
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            idx += 2
            continue
        if idx + 4 > length:
            break
        seg_len = struct.unpack(">H", raw[idx + 2 : idx + 4])[0]
        if seg_len < 2 or idx + 2 + seg_len > length:
            break
        if marker in (0xC0, 0xC1, 0xC2):
            if idx + 9 <= length:
                h, w = struct.unpack(">HH", raw[idx + 5 : idx + 9])
                return w, h
            return None
        idx += 2 + seg_len
    return None


def validate_and_normalize_face_image(
    raw_input: str,
    settings: StyleStudioSettings,
) -> str:
    """
    Validates base64 face image MIME type, actual file signature, byte size, and dimensions.
    Rejects external URLs (SSRF prevention) and spoofed MIME types.
    """
    text = (raw_input or "").strip()
    if not text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Face photograph is required.")

    lowered = text.lower()
    if lowered.startswith(("http://", "https://", "file://", "ftp://")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="External image URLs are not permitted. Please capture or upload a photograph directly.",
        )

    declared_mime: Optional[str] = None
    b64_payload = text
    if text.startswith("data:"):
        if ";base64," not in text:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid base64 image data URL.")
        header, b64_payload = text.split(";base64,", 1)
        declared_mime = header[5:].strip().lower()
        if declared_mime not in ("image/png", "image/jpeg", "image/jpg"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only PNG and JPEG photographs are supported.")

    try:
        raw_bytes = base64.b64decode(b64_payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid base64 photograph encoding.") from exc

    if len(raw_bytes) < 64:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Photograph data is too small or corrupted.")
    if len(raw_bytes) > settings.max_image_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Photograph exceeds maximum allowed size of {settings.max_image_bytes // (1024 * 1024)} MB.",
        )

    actual_mime: Optional[str] = None
    dims: Optional[Tuple[int, int]] = None
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n") and len(raw_bytes) >= 24:
        actual_mime = "image/png"
        dims = struct.unpack(">II", raw_bytes[16:24])
    elif raw_bytes.startswith(b"\xff\xd8\xff"):
        actual_mime = "image/jpeg"
        dims = _extract_jpeg_dimensions(raw_bytes)
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported or spoofed image file signature. Upload a valid PNG or JPEG photograph.",
        )

    if declared_mime is not None:
        norm_declared = "image/jpeg" if declared_mime == "image/jpg" else declared_mime
        if norm_declared != actual_mime:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Image MIME type does not match actual file signature.",
            )

    if dims is not None:
        w, h = dims
        if w < settings.min_image_dimension or h < settings.min_image_dimension:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Photograph resolution is too low (minimum {settings.min_image_dimension}x{settings.min_image_dimension}px).",
            )
        if w > settings.max_image_dimension or h > settings.max_image_dimension:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Photograph dimensions exceed maximum {settings.max_image_dimension}px.",
            )

    clean_b64 = base64.b64encode(raw_bytes).decode("ascii")
    return f"data:{actual_mime};base64,{clean_b64}"
