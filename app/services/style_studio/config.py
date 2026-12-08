"""Configuration and fail-closed settings for RUVEXI AI Style Studio."""

from dataclasses import dataclass
import os
from typing import Any, Dict, List, Tuple


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


def _env_tuple(name: str, default: Tuple[str, ...]) -> Tuple[str, ...]:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    items = tuple(p.strip().lower() for p in raw.split(",") if p.strip())
    return items or default


VALID_STYLE_STUDIO_PROVIDERS = ("tryiton", "gemini")

TRYITON_PRIVACY_DISCLOSURE = (
    "1) Face-shape analysis runs locally on your device using facial proportions only; RUVEXI never uploads "
    "your photo merely to estimate face shape. "
    "2) Only when you explicitly request a virtual try-on is your photograph sent to RUVEXI's server and "
    "forwarded to TryItOn (and its underlying AI model provider) for hairstyle generation. "
    "3) TryItOn holds input photos temporarily in its processing queue and removes them upon job completion; "
    "generated preview images are retained on TryItOn's CDN (cdn.tryiton.now) for approximately 72 hours, "
    "while job metadata (IDs, status, timestamps) is retained under TryItOn's account terms. "
    "4) RUVEXI does not store your selfie or generated preview images in its database or permanent storage."
)


@dataclass(frozen=True)
class StyleStudioSettings:
    """Server-side configuration for AI Style Studio (fail-closed by default)."""

    enabled: bool = False
    provider: str = "tryiton"
    tryiton_api_key: str = ""
    tryiton_base_url: str = "https://tryiton.now/api/v1"
    gemini_api_key: str = ""
    gemini_image_model: str = "gemini-2.5-flash-image"
    redis_url: str = ""
    max_tryons_per_session: int = 3
    session_ttl_seconds: int = 3600
    job_ttl_seconds: int = 3600
    request_timeout_seconds: int = 25
    max_image_bytes: int = 4 * 1024 * 1024
    min_image_dimension: int = 200
    max_image_dimension: int = 4096
    rate_limit_max_requests: int = 20
    rate_limit_window_seconds: int = 60
    salon_tryon_submit_max: int = 20
    provider_submit_max: int = 8
    provider_submit_window_seconds: int = 60
    provider_max_concurrent_jobs: int = 3
    provider_concurrency_reservation_ttl_seconds: int = 360
    platform_daily_tryon_budget: int = 500
    platform_credit_alert_threshold: int = 400
    trusted_proxies: Tuple[str, ...] = ("127.0.0.1", "::1")
    allowed_result_hosts: Tuple[str, ...] = ("cdn.tryiton.now", "tryiton.now")

    @classmethod
    def from_env(cls) -> "StyleStudioSettings":
        redis_url = (
            os.getenv("STYLE_STUDIO_REDIS_URL")
            or os.getenv("REDIS_URL")
            or os.getenv("TEST_REDIS_URL")
            or ""
        ).strip()
        tryiton_key = (os.getenv("TRYITON_API_KEY") or "").strip()
        gemini_key = (os.getenv("GEMINI_API_KEY") or "").strip()
        default_provider = "tryiton" if tryiton_key else ("gemini" if gemini_key else "tryiton")
        return cls(
            enabled=_env_bool("STYLE_STUDIO_ENABLED", default=bool(tryiton_key or gemini_key)),
            provider=(os.getenv("STYLE_STUDIO_PROVIDER") or default_provider).strip().lower(),
            tryiton_api_key=tryiton_key,
            tryiton_base_url=(os.getenv("TRYITON_BASE_URL") or "https://tryiton.now/api/v1").strip().rstrip("/"),
            gemini_api_key=gemini_key,
            gemini_image_model=(os.getenv("GEMINI_STYLE_STUDIO_MODEL") or "gemini-2.5-flash-image").strip(),
            redis_url=redis_url,
            max_tryons_per_session=_env_int("STYLE_STUDIO_MAX_TRYONS_PER_SESSION", default=3, minimum=1),
            session_ttl_seconds=_env_int("STYLE_STUDIO_SESSION_TTL_SECONDS", default=3600, minimum=60),
            job_ttl_seconds=_env_int("STYLE_STUDIO_JOB_TTL_SECONDS", default=3600, minimum=60),
            request_timeout_seconds=_env_int("STYLE_STUDIO_REQUEST_TIMEOUT_SECONDS", default=25, minimum=5),
            max_image_bytes=_env_int("STYLE_STUDIO_MAX_IMAGE_BYTES", default=4 * 1024 * 1024, minimum=65536),
            min_image_dimension=_env_int("STYLE_STUDIO_MIN_IMAGE_DIMENSION", default=200, minimum=64),
            max_image_dimension=_env_int("STYLE_STUDIO_MAX_IMAGE_DIMENSION", default=4096, minimum=512),
            rate_limit_max_requests=_env_int("STYLE_STUDIO_RATE_LIMIT_MAX", default=20, minimum=1),
            rate_limit_window_seconds=_env_int("STYLE_STUDIO_RATE_LIMIT_WINDOW_SECONDS", default=60, minimum=10),
            salon_tryon_submit_max=_env_int("STYLE_STUDIO_SALON_TRYON_MAX", default=20, minimum=1),
            provider_submit_max=_env_int("STYLE_STUDIO_PROVIDER_SUBMIT_MAX", default=8, minimum=1),
            provider_submit_window_seconds=_env_int(
                "STYLE_STUDIO_PROVIDER_SUBMIT_WINDOW_SECONDS", default=60, minimum=10
            ),
            provider_max_concurrent_jobs=_env_int(
                "STYLE_STUDIO_PROVIDER_MAX_CONCURRENT_JOBS", default=3, minimum=1
            ),
            provider_concurrency_reservation_ttl_seconds=_env_int(
                "STYLE_STUDIO_PROVIDER_CONCURRENCY_TTL_SECONDS", default=360, minimum=60
            ),
            platform_daily_tryon_budget=_env_int("STYLE_STUDIO_PLATFORM_DAILY_CREDITS_LIMIT", default=500, minimum=1),
            platform_credit_alert_threshold=_env_int("STYLE_STUDIO_PLATFORM_ALERT_CREDITS_THRESHOLD", default=400, minimum=1),
            trusted_proxies=_env_tuple("STYLE_STUDIO_TRUSTED_PROXIES", ("127.0.0.1", "::1")),
            allowed_result_hosts=_env_tuple("STYLE_STUDIO_ALLOWED_RESULT_HOSTS", ("cdn.tryiton.now", "tryiton.now")),
        )

    def validate(self) -> List[str]:
        issues: List[str] = []
        if self.provider not in VALID_STYLE_STUDIO_PROVIDERS:
            issues.append(f"Unsupported STYLE_STUDIO_PROVIDER: {self.provider}")
        if self.enabled and self.provider == "tryiton" and not self.tryiton_api_key:
            issues.append("STYLE_STUDIO_ENABLED is true but TRYITON_API_KEY is not configured.")
        if self.enabled and self.provider == "gemini" and not self.gemini_api_key:
            issues.append("STYLE_STUDIO_ENABLED is true with provider=gemini but GEMINI_API_KEY is not configured.")
        return issues

    @property
    def is_tryon_available(self) -> bool:
        has_provider_key = (
            (self.provider == "tryiton" and bool(self.tryiton_api_key))
            or (self.provider == "gemini" and bool(self.gemini_api_key))
        )
        return bool(
            self.enabled
            and has_provider_key
            and self.redis_url
            and not self.validate()
        )

    def to_public_status(self) -> Dict[str, Any]:
        """Returns safe public capability metadata without ever exposing secrets."""
        return {
            "enabled": self.enabled,
            "tryOnAvailable": self.is_tryon_available,
            "provider": self.provider if self.enabled else None,
            "maxTryonsPerSession": self.max_tryons_per_session,
            "maxImageBytes": self.max_image_bytes,
            "providerRetentionDisclosure": TRYITON_PRIVACY_DISCLOSURE,
        }
