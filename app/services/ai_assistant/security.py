"""Authorization, tenant/branch scoping, and override rejection for S2-06 AI Assistant."""

from typing import Any, Dict, Optional
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.models import SalonModel, UserModel


def authorize_assistant_access(
    db: Session,
    user: UserModel,
    salon: SalonModel,
    requested_branch_id: Optional[str] = None,
) -> Optional[str]:
    """
    Enforces S2-06 RBAC:
    - Denies receptionists and non-manager roles (403).
    - Denies Master Admin from automatically querying individual salon intelligence (403).
    - Enforces branch-scoped manager restrictions via resolve_authorized_branch_id.
    """
    from app.api.v1.router import (
        is_manager_or_admin,
        is_master_admin_user,
        resolve_authorized_branch_id,
    )

    if not is_manager_or_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: RUVEXI AI Assistant is available only to salon owners and managers.",
        )

    if is_master_admin_user(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access restricted: Master Admin cannot query individual salon intelligence via the salon assistant.",
        )

    return resolve_authorized_branch_id(user, salon.id, requested_branch_id, db)


def reject_client_assistant_overrides(payload: Dict[str, Any]) -> None:
    """Rejects client attempts to override tenant, provider, model, or inject tool outputs."""
    forbidden_keys = (
        "provider",
        "model",
        "modelId",
        "providerOverride",
        "salonId",
        "salon_id",
        "toolOutputs",
        "tools",
    )
    for key in forbidden_keys:
        if key in payload and payload.get(key) not in (None, "", []):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Client-supplied '{key}' override is not permitted.",
            )
