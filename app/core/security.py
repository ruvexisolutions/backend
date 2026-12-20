import os
import secrets
import base64
import hashlib
import time
import threading
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional, Dict, Any
import bcrypt
from jose import jwt, JWTError
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_app_env

_APP_ENV = get_app_env()
_IS_PRODUCTION = _APP_ENV == "production" or bool(os.getenv("RAILWAY_ENVIRONMENT"))
SECRET_KEY = os.getenv("JWT_SECRET", "").strip()

if not SECRET_KEY:
    if _IS_PRODUCTION or _APP_ENV == "uat":
        raise RuntimeError(
            f"CRITICAL SECURITY ERROR: JWT_SECRET environment variable must be set in {_APP_ENV}!"
        )
    # Ephemeral per-process fallback for local development/test only (no static secret in source code)
    SECRET_KEY = secrets.token_urlsafe(48)

ALGORITHM = "HS256"
TOKEN_ISSUER = "ruvexi-api"
try:
    ACCESS_TOKEN_EXPIRE_DAYS = max(1, min(180, int(os.getenv("ACCESS_TOKEN_EXPIRE_DAYS", "30").strip())))
except ValueError:
    ACCESS_TOKEN_EXPIRE_DAYS = 30

# Temporary compatibility window for pre-S1-01 RUVEXI tokens that lack an `iss` claim.
# All pre-S1-01 tokens expire within the original 7-day window; sunset is 2026-12-07T00:00:00Z.
DEFAULT_LEGACY_NO_ISS_SUNSET_UTC = "2026-12-07T00:00:00Z"


def is_legacy_no_iss_allowed(now: Optional[datetime] = None) -> bool:
    """
    Returns True only when legacy missing-`iss` tokens are explicitly enabled
    and the configured UTC sunset timestamp has not passed. Fails closed.
    """
    if os.getenv("ALLOW_LEGACY_NO_ISS_TOKENS", "true").strip().lower() != "true":
        return False
    sunset_raw = os.getenv("LEGACY_NO_ISS_SUNSET_UTC", DEFAULT_LEGACY_NO_ISS_SUNSET_UTC).strip()
    if not sunset_raw:
        return False
    try:
        normalized = sunset_raw[:-1] if sunset_raw.endswith("Z") else sunset_raw
        sunset_dt = datetime.fromisoformat(normalized)
        if sunset_dt.tzinfo is not None:
            sunset_dt = sunset_dt.replace(tzinfo=None)
    except ValueError:
        return False
    current = now or datetime.utcnow()
    return current < sunset_dt

def hash_password(password: str) -> str:
    """Hashes a plaintext password using bcrypt with automatic salt."""
    if not password:
        return ""
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifies a plaintext password against the stored bcrypt hash."""
    if not plain_password or not hashed_password:
        return False
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            hashed_password.encode("utf-8")
        )
    except Exception:
        return False

def create_access_token(data: Dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
    """Encodes session claims into a signed JSON Web Token."""
    to_encode = data.copy()
    now = datetime.utcnow()
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(days=ACCESS_TOKEN_EXPIRE_DAYS)

    to_encode.update({"exp": expire, "iat": now, "iss": TOKEN_ISSUER})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


def decode_access_token(
    token: str,
    *,
    expected_purpose: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Strictly decodes and validates a RUVEXI-issued JWT using SECRET_KEY only.
    Enforces algorithm, signature, expiration, issuer, required 'sub', and purpose isolation.
    Never trusts unverified claims and never falls back to SUPABASE_JWT_SECRET.
    """
    if not token or not isinstance(token, str):
        return None

    try:
        header = jwt.get_unverified_header(token)
    except JWTError:
        return None

    if header.get("alg") != ALGORITHM:
        return None

    try:
        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM],
            options={"verify_aud": False, "require_exp": True},
        )
    except JWTError:
        return None

    if not isinstance(payload, dict):
        return None

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        return None

    iss = payload.get("iss")
    if iss is None:
        # Legacy tokens without `iss` are only allowed for standard access tokens during the sunset window.
        if expected_purpose is not None or not is_legacy_no_iss_allowed():
            return None
    elif iss != TOKEN_ISSUER:
        return None

    purpose = payload.get("purpose")
    if expected_purpose is not None:
        if purpose != expected_purpose:
            return None
    elif purpose == "password_reset":
        return None

    return payload


def decode_supabase_token(token: str) -> Optional[Dict[str, Any]]:
    """
    Separate trust path for Supabase-issued JWTs.
    Active only when SUPABASE_JWT_SECRET and the exact Supabase issuer are configured.
    Enforces HS256, signature, exp, exact issuer, audience, and non-empty 'sub'.
    Rejects any token carrying RUVEXI-specific 'purpose' or 'iss' claims.
    """
    supabase_secret = os.getenv("SUPABASE_JWT_SECRET", "").strip()
    if not supabase_secret or not token or not isinstance(token, str):
        return None

    explicit_issuer = os.getenv("SUPABASE_JWT_ISSUER", "").strip()
    supabase_url = (
        os.getenv("SUPABASE_URL", "").strip()
        or os.getenv("NEXT_PUBLIC_SUPABASE_URL", "").strip()
    )
    expected_issuer = explicit_issuer or (f"{supabase_url.rstrip('/')}/auth/v1" if supabase_url else "")
    if not expected_issuer:
        return None

    expected_audience = os.getenv("SUPABASE_JWT_AUDIENCE", "authenticated").strip() or "authenticated"

    try:
        header = jwt.get_unverified_header(token)
    except JWTError:
        return None

    if header.get("alg") != ALGORITHM:
        return None

    try:
        payload = jwt.decode(
            token,
            supabase_secret,
            algorithms=[ALGORITHM],
            audience=expected_audience,
            issuer=expected_issuer,
            options={"verify_aud": True, "verify_iss": True, "require_exp": True},
        )
    except JWTError:
        return None

    if not isinstance(payload, dict):
        return None

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        return None

    if payload.get("purpose") is not None or payload.get("iss") == TOKEN_ISSUER:
        return None

    return payload


def _get_fernet() -> Fernet:
    raw_secret = os.getenv("WHATSAPP_ENCRYPTION_KEY") or SECRET_KEY
    digest = hashlib.sha256(raw_secret.encode("utf-8")).digest()
    key = base64.urlsafe_b64encode(digest)
    return Fernet(key)


def encrypt_secret(plaintext: Optional[str]) -> Optional[str]:
    """Encrypts sensitive integration secrets (e.g. Meta access tokens) at rest using Fernet."""
    if not plaintext:
        return plaintext
    if plaintext.startswith("enc::"):
        return plaintext
    token_bytes = _get_fernet().encrypt(plaintext.encode("utf-8"))
    return f"enc::{token_bytes.decode('utf-8')}"


def decrypt_secret(stored_value: Optional[str]) -> Optional[str]:
    """Decrypts secrets stored with encrypt_secret; passes through legacy plaintext values cleanly."""
    if not stored_value:
        return stored_value
    if not stored_value.startswith("enc::"):
        return stored_value
    try:
        raw_ciphertext = stored_value[5:].encode("utf-8")
        return _get_fernet().decrypt(raw_ciphertext).decode("utf-8")
    except (InvalidToken, Exception):
        return ""


def hash_invitation_token(raw_token: str) -> str:
    """Returns a deterministic SHA-256 hex digest for storing/looking up invitation tokens."""
    return hashlib.sha256((raw_token or "").strip().encode("utf-8")).hexdigest()


_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_BUCKETS: Dict[str, list[float]] = defaultdict(list)


def check_rate_limit(bucket: str, key: str, max_requests: int, window_seconds: int) -> bool:
    """
    Thread-safe in-memory sliding-window rate limiter with stale-bucket eviction.
    Returns True if the request is allowed, False if the limit is exceeded.
    """
    now = time.monotonic()
    cutoff = now - window_seconds
    composite = f"{bucket}:{key}"
    with _RATE_LIMIT_LOCK:
        # Periodically evict stale keys to avoid unbounded memory growth
        if len(_RATE_LIMIT_BUCKETS) > 1024:
            stale_keys = [
                k for k, vals in _RATE_LIMIT_BUCKETS.items()
                if not vals or vals[-1] <= cutoff
            ]
            for sk in stale_keys:
                _RATE_LIMIT_BUCKETS.pop(sk, None)
        timestamps = [ts for ts in _RATE_LIMIT_BUCKETS.get(composite, []) if ts > cutoff]
        if len(timestamps) >= max_requests:
            _RATE_LIMIT_BUCKETS[composite] = timestamps
            return False
        timestamps.append(now)
        _RATE_LIMIT_BUCKETS[composite] = timestamps
        return True


def reset_rate_limits() -> None:
    """Clears in-memory rate-limit state (intended for isolated tests)."""
    with _RATE_LIMIT_LOCK:
        _RATE_LIMIT_BUCKETS.clear()
