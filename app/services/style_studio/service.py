"""Application service layer for RUVEXI AI Style Studio."""

from typing import Any, Dict
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.api.v1.router import _utc_now, is_salon_operationally_entitled
from app.core.entitlements import enforce_feature_or_403
from app.core.models import SalonModel
from app.services.style_studio.config import StyleStudioSettings, TRYITON_PRIVACY_DISCLOSURE
from app.services.style_studio.face_style_catalog import (
    HAIRSTYLE_CATALOG,
    STYLE_CATEGORIES,
    get_supported_haircut,
)
from app.services.style_studio.provider_base import StyleTryOnProvider, TryOnProviderError
from app.services.style_studio.providers.gemini_adapter import GeminiStyleAdapter
from app.services.style_studio.providers.tryiton_adapter import TryItOnAdapter
from app.services.style_studio.recommendation_engine import generate_recommendations
from app.services.style_studio.schemas import (
    RecommendationRequest,
    RecommendationResponse,
    SessionCreateRequest,
    SessionCreateResponse,
    TryOnStatusResponse,
    TryOnSubmitRequest,
    TryOnSubmitResponse,
)
from app.services.style_studio.security import (
    enforce_and_increment_session_quota,
    enforce_style_studio_rate_limit,
    get_ephemeral_job,
    issue_style_studio_session,
    register_ephemeral_job,
    release_provider_concurrency_slot,
    validate_and_normalize_face_image,
    verify_style_studio_session,
)

PREVIEW_DISCLAIMER = (
    "AI-generated preview is illustrative only and is not a guarantee of the exact final salon result."
)


def _resolve_entitled_salon(db: Session, salon_slug: str) -> SalonModel:
    slug_clean = (salon_slug or "").strip().lower()
    salon = db.query(SalonModel).filter(
        (SalonModel.slug.ilike(slug_clean)) | (SalonModel.id == salon_slug)
    ).first()
    if not salon:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Salon not found.")
    if (salon.subscription_status or "").strip().lower() == "suspended":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This salon is not currently accepting online bookings.",
        )
    if not is_salon_operationally_entitled(salon, now=_utc_now()):
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="AI Style Studio is unavailable because this salon's 7-day trial or subscription has expired.",
        )
    enforce_feature_or_403(salon, "style_studio", now=_utc_now())
    return salon


def _require_style_studio_enabled(settings: StyleStudioSettings) -> None:
    if not settings.enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI Style Studio is currently disabled.",
        )


def _get_provider(settings: StyleStudioSettings) -> StyleTryOnProvider:
    if settings.provider == "tryiton":
        return TryItOnAdapter(settings)
    if settings.provider == "gemini":
        return GeminiStyleAdapter(settings)
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Configured Style Studio provider is unavailable.",
    )


def get_style_catalog(db: Session, salon_slug: str) -> Dict[str, Any]:
    _resolve_entitled_salon(db, salon_slug)
    settings = StyleStudioSettings.from_env()
    _require_style_studio_enabled(settings)
    return {
        **settings.to_public_status(),
        "categories": STYLE_CATEGORIES,
        "styles": [
            {
                "id": item["id"],
                "name": item["name"],
                "category": item["category"],
                "length": item["length"],
                "styles": item["styles"],
                "maintenance": item["maintenance"],
                "bestFaceShapes": item["best_face_shapes"],
                "description": item["description"],
                "suggestedColors": item["suggested_colors"],
                "tryOnSupported": True,
            }
            for item in HAIRSTYLE_CATALOG
        ],
    }


def create_style_studio_session(
    db: Session,
    salon_slug: str,
    req: SessionCreateRequest,
    client_ip: str,
) -> SessionCreateResponse:
    salon = _resolve_entitled_salon(db, salon_slug)
    settings = StyleStudioSettings.from_env()
    _require_style_studio_enabled(settings)
    if not req.consent_accepted:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Explicit adult photo-processing consent is required to start a Style Studio session.",
        )
    enforce_style_studio_rate_limit(
        "session",
        salon.id,
        client_ip,
        settings.rate_limit_max_requests,
        settings.rate_limit_window_seconds,
        settings,
    )
    _, signed_token = issue_style_studio_session(salon.id, settings)
    return SessionCreateResponse(
        session_token=signed_token,
        expires_in_seconds=settings.session_ttl_seconds,
        max_tryons_per_session=settings.max_tryons_per_session,
        retention_notice=TRYITON_PRIVACY_DISCLOSURE,
    )


def get_style_recommendations(
    db: Session,
    salon_slug: str,
    req: RecommendationRequest,
    client_ip: str,
) -> RecommendationResponse:
    salon = _resolve_entitled_salon(db, salon_slug)
    settings = StyleStudioSettings.from_env()
    _require_style_studio_enabled(settings)
    enforce_style_studio_rate_limit(
        "recommend",
        salon.id,
        client_ip,
        settings.rate_limit_max_requests,
        settings.rate_limit_window_seconds,
        settings,
    )
    return generate_recommendations(req, tryon_available=settings.is_tryon_available)


async def submit_virtual_tryon(
    db: Session,
    salon_slug: str,
    req: TryOnSubmitRequest,
    session_token_header: str,
    client_ip: str,
) -> TryOnSubmitResponse:
    salon = _resolve_entitled_salon(db, salon_slug)
    settings = StyleStudioSettings.from_env()
    _require_style_studio_enabled(settings)

    if not req.consent_accepted:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Explicit photo-processing consent is required before virtual try-on.",
        )
    if settings.validate():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Virtual try-on provider is not configured.",
        )

    token = (session_token_header or req.session_token or "").strip()
    session_id = verify_style_studio_session(salon.id, token, settings)

    haircut = get_supported_haircut(req.haircut_id)
    if not haircut:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported hairstyle identifier.",
        )

    enforce_style_studio_rate_limit(
        "tryon_ip",
        salon.id,
        client_ip,
        settings.rate_limit_max_requests,
        settings.rate_limit_window_seconds,
        settings,
    )
    clean_data_url = validate_and_normalize_face_image(req.face_image_base64, settings)
    reservation_id = enforce_and_increment_session_quota(salon.id, session_id, settings)

    provider = _get_provider(settings)
    try:
        res = await provider.submit_hairstyle_tryon(
            face_image_data_url=clean_data_url,
            haircut_id=haircut["id"],
            hair_color=req.hair_color,
            output_format=req.output_format,
        )
        public_job_id = register_ephemeral_job(
            salon_id=salon.id,
            session_id=session_id,
            provider_job_id=res.provider_job_id,
            haircut_id=haircut["id"],
            haircut_name=haircut["name"],
            initial_status=res.status,
            settings=settings,
            reservation_id=reservation_id,
        )
    except TryOnProviderError as exc:
        if exc.definitive_rejection:
            release_provider_concurrency_slot(reservation_id, settings)
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        raise HTTPException(
            status_code=exc.status_code,
            detail="Virtual try-on submission status is uncertain because the provider response could not be confirmed. Please wait briefly before starting another preview or continue booking.",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Virtual try-on submission status could not be recorded. Please wait briefly before starting another preview or continue booking.",
        ) from exc

    if res.status in ("completed", "failed"):
        release_provider_concurrency_slot(reservation_id, settings)

    return TryOnSubmitResponse(
        job_id=public_job_id,
        status=res.status,  # type: ignore[arg-type]
        haircut_id=haircut["id"],
        haircut_name=haircut["name"],
        hair_color=req.hair_color,
        disclaimer=PREVIEW_DISCLAIMER,
        retention_notice=TRYITON_PRIVACY_DISCLOSURE,
    )


async def get_virtual_tryon_status(
    db: Session,
    salon_slug: str,
    job_id: str,
    session_token_header: str,
    client_ip: str,
) -> TryOnStatusResponse:
    salon = _resolve_entitled_salon(db, salon_slug)
    settings = StyleStudioSettings.from_env()
    _require_style_studio_enabled(settings)
    if settings.validate():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Virtual try-on provider is not configured.",
        )

    session_id = verify_style_studio_session(salon.id, session_token_header, settings)
    enforce_style_studio_rate_limit(
        "tryon_poll",
        salon.id,
        f"{client_ip}:{session_id}",
        settings.rate_limit_max_requests * 3,
        settings.rate_limit_window_seconds,
        settings,
    )
    job = get_ephemeral_job(
        salon_id=salon.id,
        session_id=session_id,
        public_job_id=job_id,
        settings=settings,
    )

    provider = _get_provider(settings)
    try:
        status_res = await provider.get_job_status(provider_job_id=str(job["provider_job_id"]))
    except TryOnProviderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    if status_res.status in ("completed", "failed"):
        release_provider_concurrency_slot(job.get("reservation_id"), settings)

    return TryOnStatusResponse(
        job_id=job_id,
        status=status_res.status,  # type: ignore[arg-type]
        haircut_id=str(job.get("haircut_id") or ""),
        haircut_name=str(job.get("haircut_name") or ""),
        result_image_url=status_res.result_image_url,
        error_message=status_res.error_message,
        disclaimer=PREVIEW_DISCLAIMER,
    )
