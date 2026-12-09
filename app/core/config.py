"""Centralized environment configuration, database identity verification, and UAT kill switches."""

from dataclasses import dataclass, asdict
import os
import re
from typing import Optional
from urllib.parse import urlparse

VALID_ENVIRONMENTS = ("development", "test", "uat", "production")
PROD_SUPABASE_REF = "jpkxwdwjrgerdqxjxesw"
PROD_API_MARKERS = ("api.ruvexisolutions.com",)

_ENV_ALIASES = {
    "dev": "development",
    "development": "development",
    "local": "development",
    "test": "test",
    "testing": "test",
    "uat": "uat",
    "staging": "uat",
    "prod": "production",
    "production": "production",
}


@dataclass(frozen=True)
class DatabaseIdentityResult:
    verified: bool
    database_env: str
    project_ref_matched: bool
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


def get_app_env() -> str:
    """Resolve and validate the authoritative application environment from RUVEXI_ENV / ENVIRONMENT."""
    raw = (os.getenv("RUVEXI_ENV") or os.getenv("ENVIRONMENT") or "").strip().lower()
    if not raw:
        if os.getenv("RAILWAY_ENVIRONMENT"):
            return "production"
        return "development"
    normalized = _ENV_ALIASES.get(raw)
    if not normalized or normalized not in VALID_ENVIRONMENTS:
        raise RuntimeError(
            f"Invalid RUVEXI_ENV/ENVIRONMENT '{raw}'. Expected one of: {', '.join(VALID_ENVIRONMENTS)}."
        )
    return normalized


def is_uat_env() -> bool:
    return get_app_env() == "uat"


def is_production_env() -> bool:
    return get_app_env() == "production"


def extract_supabase_ref_from_url(url: str) -> Optional[str]:
    if not url:
        return None
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    m = re.match(r"^([a-z0-9]{10,40})\.supabase\.co$", host)
    return m.group(1) if m else None


def extract_supabase_ref_from_db_url(database_url: str) -> Optional[str]:
    if not database_url:
        return None
    normalized = database_url.replace("postgresql+psycopg2://", "postgresql://", 1)
    parsed = urlparse(normalized)
    host = (parsed.hostname or "").lower()
    user = (parsed.username or "").lower()

    direct = re.match(r"^db\.([a-z0-9]{10,40})\.supabase\.co$", host)
    if direct:
        return direct.group(1)
    if "." in user and ("supabase.com" in host or "supabase.co" in host):
        prefix, ref = user.split(".", 1)
        if prefix == "postgres" and re.match(r"^[a-z0-9]{10,40}$", ref):
            return ref
    return None


def verify_database_identity(
    database_url: Optional[str] = None,
    supabase_url: Optional[str] = None,
    expected_uat_ref: Optional[str] = None,
    app_env: Optional[str] = None,
) -> DatabaseIdentityResult:
    """
    Independently verify that the configured database target matches the active environment
    without relying on substring heuristics like 'uat' in a hostname or exposing credentials.
    """
    env = app_env or get_app_env()
    db_url = (database_url if database_url is not None else os.getenv("DATABASE_URL", "")).strip()
    supa_url = (supabase_url if supabase_url is not None else os.getenv("SUPABASE_URL", "")).strip()
    exp_ref = (
        expected_uat_ref
        if expected_uat_ref is not None
        else os.getenv("UAT_EXPECTED_SUPABASE_REF", "")
    ).strip()

    if env != "uat":
        if not db_url or db_url.startswith("sqlite"):
            return DatabaseIdentityResult(
                verified=True,
                database_env=env,
                project_ref_matched=False,
                reason="Non-UAT local/test database active",
            )
        return DatabaseIdentityResult(
            verified=True,
            database_env=env,
            project_ref_matched=True,
            reason="Non-UAT database configured",
        )

    # UAT mode: fail closed on missing/sqlite/production targets
    if not db_url:
        return DatabaseIdentityResult(False, "unverified", False, "DATABASE_URL is not configured for UAT")
    if db_url.startswith("sqlite"):
        return DatabaseIdentityResult(False, "unverified", False, "SQLite fallback is prohibited in UAT mode")
    if PROD_SUPABASE_REF in db_url.lower() or PROD_SUPABASE_REF in supa_url.lower():
        return DatabaseIdentityResult(False, "production", False, "Production Supabase reference detected in UAT mode")
    if not exp_ref or exp_ref.lower() == PROD_SUPABASE_REF:
        return DatabaseIdentityResult(False, "unverified", False, "UAT_EXPECTED_SUPABASE_REF is missing or invalid")

    supa_ref = extract_supabase_ref_from_url(supa_url)
    db_ref = extract_supabase_ref_from_db_url(db_url)
    allow_custom_pg = os.getenv("UAT_ALLOW_CUSTOM_POSTGRES_HOST", "").strip().lower() == "true"

    if supa_ref != exp_ref:
        return DatabaseIdentityResult(
            False,
            "unverified",
            False,
            "SUPABASE_URL project reference does not match UAT_EXPECTED_SUPABASE_REF",
        )

    if db_ref is not None:
        if db_ref != exp_ref:
            return DatabaseIdentityResult(
                False,
                "unverified",
                False,
                "DATABASE_URL project reference does not match UAT_EXPECTED_SUPABASE_REF",
            )
        return DatabaseIdentityResult(True, "uat", True, "Supabase URL and PostgreSQL project ref verified")

    if allow_custom_pg:
        return DatabaseIdentityResult(True, "uat", True, "Custom non-production PostgreSQL host verified")

    return DatabaseIdentityResult(
        False,
        "unverified",
        False,
        "DATABASE_URL does not carry a verifiable Supabase project reference",
    )


def validate_startup_config() -> DatabaseIdentityResult:
    """Fail closed during UAT startup if environment or database identity cannot be verified."""
    env = get_app_env()
    identity = verify_database_identity(app_env=env)
    if env == "uat":
        if not identity.verified:
            raise RuntimeError(f"UAT_STARTUP_BLOCKED: {identity.reason}")
        if not os.getenv("JWT_SECRET", "").strip():
            raise RuntimeError("UAT_STARTUP_BLOCKED: JWT_SECRET must be explicitly configured in UAT mode.")
        if os.getenv("RAZORPAY_LIVE_MODE", "").strip().lower() == "true" or os.getenv("RAZORPAY_KEY_ID", "").strip().startswith("rzp_live_"):
            raise RuntimeError("UAT_STARTUP_BLOCKED: Live Razorpay credentials/mode are prohibited in UAT.")
    return identity


# External integration kill switches (shared across HTTP routes & background workers)

def is_whatsapp_delivery_disabled() -> bool:
    if is_uat_env():
        return os.getenv("UAT_ALLOW_WHATSAPP_LIVE", "").strip().lower() != "true"
    return False


def is_email_delivery_disabled() -> bool:
    if is_uat_env():
        return os.getenv("UAT_ALLOW_EMAIL_LIVE", "").strip().lower() != "true"
    return False


def is_razorpay_live_rejected() -> bool:
    if is_uat_env():
        key_id = os.getenv("RAZORPAY_KEY_ID", "").strip()
        live_flag = os.getenv("RAZORPAY_LIVE_MODE", "").strip().lower() == "true"
        return live_flag or key_id.startswith("rzp_live_")
    return False


def is_background_worker_delivery_allowed() -> bool:
    if is_uat_env():
        return os.getenv("UAT_ALLOW_WORKER_DELIVERY", "").strip().lower() == "true"
    return True


def is_subscription_gating_enabled() -> bool:
    """
    Controls whether 7-day trial expiry (402) and paid-plan locks (403) are enforced.
    Defaults to False (bypassed) until billing enforcement is explicitly turned on.
    """
    raw = (os.getenv("ENFORCE_SUBSCRIPTION_GATING") or "false").strip().lower()
    return raw in ("1", "true", "yes", "on")
