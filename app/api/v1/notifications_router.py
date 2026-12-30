"""Authenticated REST APIs for push device tokens, notification feed, and user preferences."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.v1.router import get_current_user_and_salon
from app.core.database import get_db
from app.core.models import SalonModel, UserModel
from app.core.models_notifications import (
    NotificationModel,
    UserDeviceTokenModel,
    UserNotificationPreferenceModel,
)
from app.services.push_service import (
    DEFAULT_NOTIFICATION_PREFS,
    canonical_role,
    get_user_pref_map,
)

notifications_router = APIRouter(prefix="/api/v1/notifications", tags=["Notifications"])


def _visible_to_user(row: NotificationModel, user: UserModel) -> bool:
    u_role = canonical_role(user.role)
    if row.target_user_id and row.target_user_id == user.id:
        return True
    roles = row.target_roles()
    if not roles or u_role not in roles:
        return False
    if row.branch_id and u_role != "SALON_MANAGER":
        u_branch = str(getattr(user, "branch_id", None) or "").strip()
        if u_branch and u_branch != row.branch_id:
            return False
    return True


@notifications_router.post("/devices")
def register_device_token(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    token = str(payload.get("token") or payload.get("fcmToken") or "").strip()
    if not token or len(token) < 20:
        raise HTTPException(status_code=400, detail="A valid FCM device token is required.")
    platform = str(payload.get("platform") or "android").strip().lower()[:16]
    if platform not in ("android", "ios", "web"):
        platform = "android"
    device_label = str(payload.get("deviceLabel") or "").strip()[:128]
    now = datetime.utcnow()

    existing = (
        db.query(UserDeviceTokenModel)
        .filter(UserDeviceTokenModel.fcm_token == token)
        .first()
    )
    if existing:
        existing.user_id = user.id
        existing.salon_id = salon.id
        existing.branch_id = getattr(user, "branch_id", None) or None
        existing.role = canonical_role(user.role)
        existing.platform = platform
        existing.device_label = device_label
        existing.is_active = True
        existing.last_seen_at = now
        existing.updated_at = now
        row = existing
    else:
        row = UserDeviceTokenModel(
            user_id=user.id,
            salon_id=salon.id,
            branch_id=getattr(user, "branch_id", None) or None,
            role=canonical_role(user.role),
            platform=platform,
            fcm_token=token,
            device_label=device_label,
            is_active=True,
            last_seen_at=now,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
    db.commit()
    return {"success": True, "id": row.id, "platform": row.platform}


@notifications_router.delete("/devices/{token}")
def unregister_device_token(
    token: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    clean = token.strip()
    row = (
        db.query(UserDeviceTokenModel)
        .filter(
            UserDeviceTokenModel.fcm_token == clean,
            UserDeviceTokenModel.salon_id == salon.id,
            UserDeviceTokenModel.user_id == user.id,
        )
        .first()
    )
    if row:
        row.is_active = False
        row.updated_at = datetime.utcnow()
        db.commit()
    return {"success": True}


@notifications_router.get("")
def list_notifications(
    limit: int = Query(default=40, ge=1, le=100),
    unread_only: bool = Query(default=False),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    query = (
        db.query(NotificationModel)
        .filter(NotificationModel.salon_id == salon.id)
        .order_by(NotificationModel.created_at.desc())
        .limit(250)
    )
    rows = [r for r in query.all() if _visible_to_user(r, user)]
    unread_count = sum(1 for r in rows if r.read_at is None)
    if unread_only:
        rows = [r for r in rows if r.read_at is None]
    return {
        "notifications": [r.to_dict() for r in rows[:limit]],
        "unreadCount": unread_count,
    }


@notifications_router.post("/{notification_id}/read")
def mark_notification_read(
    notification_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    row = (
        db.query(NotificationModel)
        .filter(
            NotificationModel.id == notification_id,
            NotificationModel.salon_id == salon.id,
        )
        .first()
    )
    if not row or not _visible_to_user(row, user):
        raise HTTPException(status_code=404, detail="Notification not found.")
    if row.read_at is None:
        row.read_at = datetime.utcnow()
        db.commit()
    return {"success": True, "notification": row.to_dict()}


@notifications_router.post("/read-all")
def mark_all_notifications_read(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    now = datetime.utcnow()
    rows = (
        db.query(NotificationModel)
        .filter(
            NotificationModel.salon_id == salon.id,
            NotificationModel.read_at == None,  # noqa: E711
        )
        .all()
    )
    updated = 0
    for row in rows:
        if _visible_to_user(row, user):
            row.read_at = now
            updated += 1
    if updated:
        db.commit()
    return {"success": True, "updated": updated}


@notifications_router.get("/preferences")
def get_notification_preferences(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, _ = context
    prefs = get_user_pref_map(db, user.id)
    return {
        "newBooking": prefs["new_booking"],
        "lowStock": prefs["low_stock"],
        "geofenceExit": prefs["geofence_exit"],
        "aiHandoff": prefs["ai_handoff"],
        "invoiceCreated": prefs["invoice_created"],
        "shiftReminder": prefs["shift_reminder"],
    }


@notifications_router.put("/preferences")
def update_notification_preferences(
    payload: Dict[str, Any] = Body(...),
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    row = (
        db.query(UserNotificationPreferenceModel)
        .filter(UserNotificationPreferenceModel.user_id == user.id)
        .first()
    )
    if not row:
        row = UserNotificationPreferenceModel(
            user_id=user.id,
            salon_id=salon.id,
            **DEFAULT_NOTIFICATION_PREFS,
        )
        db.add(row)

    mapping = {
        "newBooking": "new_booking",
        "lowStock": "low_stock",
        "geofenceExit": "geofence_exit",
        "aiHandoff": "ai_handoff",
        "invoiceCreated": "invoice_created",
        "shiftReminder": "shift_reminder",
    }
    for api_key, attr in mapping.items():
        if api_key in payload:
            setattr(row, attr, bool(payload[api_key]))
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return row.to_dict()
