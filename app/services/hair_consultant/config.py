"""Configuration for AI Personal Hairstyle Consultant (all secrets from env)."""

from dataclasses import dataclass
import os
from typing import Dict, Any


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


class ConsultantServiceError(Exception):
    """Typed boundary error raised by storage or AI engines (never fakes output)."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ConsultantSettings:
    gemini_api_key: str = ""
    analysis_model: str = "gemini-2.5-flash"
    image_model: str = "gemini-2.5-flash-image"
    tryon_provider: str = "gemini"
    tryiton_api_key: str = ""
    tryiton_base_url: str = "https://tryiton.now/api/v1"
    supabase_url: str = ""
    supabase_service_role_key: str = ""
    storage_bucket: str = "hairstyle-consultant-private"
    signed_url_ttl_seconds: int = 900
    default_retention_days: int = 30
    request_timeout_seconds: int = 45
    max_photo_bytes: int = 6 * 1024 * 1024
    min_photo_dimension: int = 320
    max_photo_dimension: int = 4096

    @classmethod
    def from_env(cls) -> "ConsultantSettings":
        gemini_key = (os.getenv("GEMINI_API_KEY") or "").strip()
        tryiton_key = (os.getenv("TRYITON_API_KEY") or "").strip()
        supa_url = (os.getenv("SUPABASE_URL") or os.getenv("NEXT_PUBLIC_SUPABASE_URL") or "").strip().rstrip("/")
        supa_key = (
            os.getenv("SUPABASE_SERVICE_ROLE_KEY")
            or os.getenv("SUPABASE_SECRET_KEY")
            or ""
        ).strip()
        provider = (os.getenv("CONSULTANT_TRYON_PROVIDER") or ("gemini" if gemini_key else ("tryiton" if tryiton_key else "gemini"))).strip().lower()
        return cls(
            gemini_api_key=gemini_key,
            analysis_model=(os.getenv("CONSULTANT_ANALYSIS_MODEL") or "gemini-2.5-flash").strip(),
            image_model=(os.getenv("CONSULTANT_IMAGE_MODEL") or os.getenv("GEMINI_STYLE_STUDIO_MODEL") or "gemini-2.5-flash-image").strip(),
            tryon_provider=provider,
            tryiton_api_key=tryiton_key,
            tryiton_base_url=(os.getenv("TRYITON_BASE_URL") or "https://tryiton.now/api/v1").strip().rstrip("/"),
            supabase_url=supa_url,
            supabase_service_role_key=supa_key,
            storage_bucket=(os.getenv("CONSULTANT_STORAGE_BUCKET") or "hairstyle-consultant-private").strip(),
            signed_url_ttl_seconds=_env_int("CONSULTANT_SIGNED_URL_TTL_SECONDS", 900, 60),
            default_retention_days=_env_int("CONSULTANT_DEFAULT_RETENTION_DAYS", 30, 1),
            request_timeout_seconds=_env_int("CONSULTANT_REQUEST_TIMEOUT_SECONDS", 45, 10),
            max_photo_bytes=_env_int("CONSULTANT_MAX_PHOTO_BYTES", 6 * 1024 * 1024, 65536),
            min_photo_dimension=_env_int("CONSULTANT_MIN_PHOTO_DIMENSION", 320, 128),
            max_photo_dimension=_env_int("CONSULTANT_MAX_PHOTO_DIMENSION", 4096, 512),
        )

    @property
    def storage_configured(self) -> bool:
        return bool(self.supabase_url and self.supabase_service_role_key and self.storage_bucket)

    @property
    def analysis_configured(self) -> bool:
        return bool(self.gemini_api_key)

    @property
    def tryon_configured(self) -> bool:
        if self.tryon_provider == "tryiton":
            return bool(self.tryiton_api_key)
        return bool(self.gemini_api_key)

    def to_status_dict(self, catalogue_count: int = 0) -> Dict[str, Any]:
        return {
            "analysisConfigured": self.analysis_configured,
            "analysisProvider": "gemini",
            "analysisModel": self.analysis_model,
            "tryonConfigured": self.tryon_configured,
            "tryonProvider": self.tryon_provider,
            "tryonModel": self.image_model if self.tryon_provider == "gemini" else "tryiton-v1",
            "storageConfigured": self.storage_configured,
            "storageBucket": self.storage_bucket,
            "signedUrlTtlSeconds": self.signed_url_ttl_seconds,
            "defaultRetentionDays": self.default_retention_days,
            "maxPhotoBytes": self.max_photo_bytes,
            "minPhotoDimension": self.min_photo_dimension,
            "catalogueCount": catalogue_count,
        }
