"""S2-01 AI Foundation API Router (/api/v1/ai/*)."""

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.v1.router import get_current_user_and_salon, is_manager_or_admin, resolve_authorized_branch_id
from app.core.database import get_db
from app.core.entitlements import enforce_feature_or_403
from app.core.models import SalonModel, UserModel
from app.services.ai.config import AISettings
from app.services.ai.registry import AIProviderRegistry
from app.services.ai.schemas import AIFeature
from app.services.ai.usage import get_tenant_usage_records, get_tenant_usage_summary

ai_router = APIRouter(prefix="/api/v1/ai", tags=["AI"])


@ai_router.get("/health")
def get_ai_health(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
):
    """Authenticated AI provider availability check. Never exposes API keys or stack traces."""
    _user, _salon = context
    settings = AISettings.from_env()
    registry = AIProviderRegistry(settings)
    return registry.health_summary()


@ai_router.get("/usage")
def list_ai_usage(
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    feature: Optional[AIFeature] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    """Returns tenant-scoped AI usage records for authorized salon managers/owners."""
    user, salon = context
    enforce_feature_or_403(salon, "ai_suite", user=user)
    if not is_manager_or_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: AI usage reports are available only to salon managers/owners.",
        )
    authorized_branch = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    records = get_tenant_usage_records(
        db=db,
        tenant_id=salon.id,
        branch_id=authorized_branch,
        feature=feature.value if feature else None,
        limit=limit,
    )
    return {"tenantId": salon.id, "branchId": authorized_branch, "records": records}


@ai_router.get("/usage/summary")
def get_ai_usage_summary(
    branch_id: Optional[str] = Query(default=None, alias="branchId"),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    """Returns tenant-scoped AI usage and cost summary for authorized salon managers/owners."""
    user, salon = context
    enforce_feature_or_403(salon, "ai_suite", user=user)
    if not is_manager_or_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: AI usage summaries are available only to salon managers/owners.",
        )
    authorized_branch = resolve_authorized_branch_id(user, salon.id, branch_id, db)
    return get_tenant_usage_summary(db=db, tenant_id=salon.id, branch_id=authorized_branch)
