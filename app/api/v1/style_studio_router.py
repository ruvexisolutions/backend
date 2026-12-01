"""Public tenant-scoped API router for RUVEXI AI Style Studio."""

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.services.style_studio.config import StyleStudioSettings
from app.services.style_studio.schemas import (
    RecommendationRequest,
    RecommendationResponse,
    SessionCreateRequest,
    SessionCreateResponse,
    TryOnStatusResponse,
    TryOnSubmitRequest,
    TryOnSubmitResponse,
)
from app.services.style_studio.security import extract_trusted_client_ip
from app.services.style_studio.service import (
    create_style_studio_session,
    get_style_catalog,
    get_style_recommendations,
    get_virtual_tryon_status,
    submit_virtual_tryon,
)

style_studio_router = APIRouter(prefix="/api/v1/public/salons", tags=["AI Style Studio"])


def _trusted_ip(request: Request) -> str:
    return extract_trusted_client_ip(request, StyleStudioSettings.from_env())


@style_studio_router.get("/{salon_slug}/style-studio/catalog")
def get_public_style_studio_catalog(
    salon_slug: str,
    db: Session = Depends(get_db),
):
    return get_style_catalog(db, salon_slug)


@style_studio_router.post(
    "/{salon_slug}/style-studio/session",
    response_model=SessionCreateResponse,
)
def post_public_style_studio_session(
    salon_slug: str,
    payload: SessionCreateRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    return create_style_studio_session(db, salon_slug, payload, _trusted_ip(request))


@style_studio_router.post(
    "/{salon_slug}/style-studio/recommendations",
    response_model=RecommendationResponse,
)
def post_public_style_studio_recommendations(
    salon_slug: str,
    payload: RecommendationRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    return get_style_recommendations(db, salon_slug, payload, _trusted_ip(request))


@style_studio_router.post(
    "/{salon_slug}/style-studio/try-on",
    response_model=TryOnSubmitResponse,
)
async def post_public_style_studio_tryon(
    salon_slug: str,
    payload: TryOnSubmitRequest,
    request: Request,
    response: Response,
    x_style_studio_session: str = Header(default="", alias="X-Style-Studio-Session"),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    return await submit_virtual_tryon(db, salon_slug, payload, x_style_studio_session, _trusted_ip(request))


@style_studio_router.get(
    "/{salon_slug}/style-studio/try-on/{job_id}",
    response_model=TryOnStatusResponse,
)
async def get_public_style_studio_tryon_status(
    salon_slug: str,
    job_id: str,
    request: Request,
    response: Response,
    x_style_studio_session: str = Header(default="", alias="X-Style-Studio-Session"),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    return await get_virtual_tryon_status(db, salon_slug, job_id, x_style_studio_session, _trusted_ip(request))
