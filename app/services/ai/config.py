"""Environment-driven configuration for the RUVEXI AI Foundation (S2-01)."""

from dataclasses import dataclass, field
import json
import os
from typing import Dict, Optional, Tuple


VALID_PROVIDERS = ("openai", "gemini")
VALID_FEATURES = (
    "business_insights",
    "customer_intelligence",
    "appointment_intelligence",
    "inventory_intelligence",
    "assistant",
)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float, min_val: float = 0.0, max_val: Optional[float] = None) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = float(raw.strip())
    except ValueError:
        return default
    if val < min_val:
        return min_val
    if max_val is not None and val > max_val:
        return max_val
    return val


def _env_int(name: str, default: int, min_val: int = 0, max_val: Optional[int] = None) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw.strip())
    except ValueError:
        return default
    if val < min_val:
        return min_val
    if max_val is not None and val > max_val:
        return max_val
    return val


def _env_json_dict(name: str) -> Dict[str, object]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


@dataclass(frozen=True)
class ModelPricing:
    """Configurable per-1k token pricing in USD. Never invented if unknown."""

    input_per_1k: float
    output_per_1k: float


@dataclass(frozen=True)
class AISettings:
    """Immutable server-side AI configuration loaded from environment variables."""

    ai_enabled: bool = False
    default_provider: str = "gemini"
    fallback_enabled: bool = False
    fallback_provider: Optional[str] = None

    openai_api_key: str = ""
    openai_model_default: str = "gpt-4o-mini"

    gemini_api_key: str = ""
    gemini_model_default: str = "gemini-2.0-flash"

    request_timeout_seconds: float = 20.0
    max_retries: int = 2
    max_output_tokens: int = 1000

    daily_global_budget: float = 5.0
    daily_tenant_budget: float = 1.0
    max_requests_per_user: int = 30
    max_requests_per_tenant: int = 200
    max_global_requests: int = 1000

    feature_providers: Dict[str, str] = field(default_factory=dict)
    feature_models: Dict[str, str] = field(default_factory=dict)
    pricing_table: Dict[str, ModelPricing] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "AISettings":
        """Loads AI settings from environment variables with fail-closed defaults."""
        default_provider = (os.getenv("AI_DEFAULT_PROVIDER") or "gemini").strip().lower()
        fallback_raw = (os.getenv("AI_FALLBACK_PROVIDER") or "").strip().lower()
        fallback_provider = fallback_raw if fallback_raw in VALID_PROVIDERS else None

        raw_fp = _env_json_dict("AI_FEATURE_PROVIDERS_JSON")
        feature_providers = {
            str(k).strip(): str(v).strip().lower()
            for k, v in raw_fp.items()
            if str(k).strip() in VALID_FEATURES and str(v).strip().lower() in VALID_PROVIDERS
        }

        raw_fm = _env_json_dict("AI_FEATURE_MODELS_JSON")
        feature_models = {
            str(k).strip(): str(v).strip()
            for k, v in raw_fm.items()
            if str(k).strip() in VALID_FEATURES and str(v).strip()
        }

        raw_pricing = _env_json_dict("AI_PRICING_JSON")
        pricing_table: Dict[str, ModelPricing] = {}
        for key, val in raw_pricing.items():
            if isinstance(val, dict):
                try:
                    inp = float(val.get("input_per_1k", -1))
                    out = float(val.get("output_per_1k", -1))
                    if inp >= 0 and out >= 0:
                        pricing_table[str(key).strip().lower()] = ModelPricing(
                            input_per_1k=inp,
                            output_per_1k=out,
                        )
                except (TypeError, ValueError):
                    continue

        openai_key = (os.getenv("OPENAI_API_KEY") or "").strip()
        gemini_key = (os.getenv("GEMINI_API_KEY") or "").strip()

        return cls(
            ai_enabled=_env_bool("AI_ENABLED", default=bool(openai_key or gemini_key)),
            default_provider=default_provider,
            fallback_enabled=_env_bool("AI_FALLBACK_ENABLED", default=bool(openai_key and gemini_key)),
            fallback_provider=fallback_provider,
            openai_api_key=openai_key,
            openai_model_default=(os.getenv("OPENAI_MODEL_DEFAULT") or "gpt-4o-mini").strip(),
            gemini_api_key=gemini_key,
            gemini_model_default=(os.getenv("GEMINI_MODEL_DEFAULT") or "gemini-2.0-flash").strip(),
            request_timeout_seconds=_env_float("AI_REQUEST_TIMEOUT_SECONDS", 20.0, min_val=1.0, max_val=120.0),
            max_retries=_env_int("AI_MAX_RETRIES", 2, min_val=0, max_val=5),
            max_output_tokens=_env_int("AI_MAX_OUTPUT_TOKENS", 1000, min_val=64, max_val=8192),
            daily_global_budget=_env_float("AI_DAILY_GLOBAL_BUDGET", 5.0, min_val=0.0),
            daily_tenant_budget=_env_float("AI_DAILY_TENANT_BUDGET", 1.0, min_val=0.0),
            max_requests_per_user=_env_int("AI_MAX_REQUESTS_PER_USER", 30, min_val=1),
            max_requests_per_tenant=_env_int("AI_MAX_REQUESTS_PER_TENANT", 200, min_val=1),
            max_global_requests=_env_int("AI_MAX_GLOBAL_REQUESTS", 1000, min_val=1),
            feature_providers=feature_providers,
            feature_models=feature_models,
            pricing_table=pricing_table,
        )

    def has_provider_key(self, provider: str) -> bool:
        if provider == "openai":
            return bool(self.openai_api_key)
        if provider == "gemini":
            return bool(self.gemini_api_key)
        return False

    def default_model_for(self, provider: str) -> str:
        if provider == "openai":
            return self.openai_model_default
        if provider == "gemini":
            return self.gemini_model_default
        return ""

    def validate_config(self) -> Tuple[bool, list[str]]:
        """Validates configuration without exposing any secret values."""
        issues: list[str] = []
        if self.default_provider not in VALID_PROVIDERS:
            issues.append(f"Unsupported AI_DEFAULT_PROVIDER: '{self.default_provider}'")
        if self.ai_enabled and not (self.openai_api_key or self.gemini_api_key):
            issues.append("AI_ENABLED is true but no provider API key is configured.")
        if self.ai_enabled and self.default_provider in VALID_PROVIDERS and not self.has_provider_key(self.default_provider):
            issues.append(f"Default provider '{self.default_provider}' is missing its API key.")
        return len(issues) == 0, issues

    def lookup_pricing(self, provider: str, model: str) -> Optional[ModelPricing]:
        return self.pricing_table.get(f"{provider}:{model}".lower())
