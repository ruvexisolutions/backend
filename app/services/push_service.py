"""Firebase Cloud Messaging (FCM HTTP v1) dispatch and persisted notification feed helpers."""

from __future__ import annotations

import base64
import json
import os
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.models import InventoryModel, UserModel
from app.core.models_notifications import (
    NotificationModel,
    UserDeviceTokenModel,
    UserNotificationPreferenceModel,
)

DEFAULT_NOTIFICATION_PREFS: Dict[str, bool] = {
    "new_booking": True,
    "low_stock": True,
    "geofence_exit": True,
    "ai_handoff": True,
    "invoice_created": False,  # Opt-in by default
    "shift_reminder": True,
}

_PREF_FIELD_BY_TYPE: Dict[str, str] = {
    "new_booking": "new_booking",
    "appointment_updated": "new_booking",
    "low_stock": "low_stock",
    "geofence_exit": "geofence_exit",
    "out_of_bounds": "geofence_exit",
    "ai_handoff": "ai_handoff",
    "invoice_created": "invoice_created",
    "shift_reminder": "shift_reminder",
}

_CHANNEL_BY_TYPE: Dict[str, str] = {
    "geofence_exit": "ruvexi_urgent",
    "out_of_bounds": "ruvexi_urgent",
    "ai_handoff": "ruvexi_urgent",
    "new_booking": "ruvexi_bookings",
    "appointment_updated": "ruvexi_bookings",
    "low_stock": "ruvexi_stock",
    "invoice_created": "ruvexi_general",
    "shift_reminder": "ruvexi_general",
}

_MANAGER_ROLES = {"SALON_MANAGER", "OWNER", "MANAGER", "ADMIN", "MASTER_ADMIN"}
_RECEP_ROLES = {"SALON_RECEPTIONIST", "RECEPTIONIST"}
_STAFF_ROLES = {"SALON_STAFF", "STAFF", "STYLIST"}

_firebase_lock = threading.Lock()
_firebase_app: Any = None
_firebase_init_attempted = False


def canonical_role(raw: Optional[str]) -> str:
    r = str(raw or "").strip().upper()
    if r in _MANAGER_ROLES:
        return "SALON_MANAGER"
    if r in _STAFF_ROLES:
        return "SALON_STAFF"
    if r in _RECEP_ROLES:
        return "SALON_RECEPTIONIST"
    return "SALON_RECEPTIONIST"


def _load_firebase_credentials_dict() -> Optional[Dict[str, Any]]:
    raw = os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        return None
    try:
        if raw.startswith("{"):
            parsed = json.loads(raw)
        else:
            decoded = base64.b64decode(raw).decode("utf-8")
            parsed = json.loads(decoded)
        return parsed if isinstance(parsed, dict) and parsed.get("project_id") else None
    except Exception as exc:
        print(f"[PushService] Invalid FIREBASE_SERVICE_ACCOUNT_JSON: {exc}")
        return None


def get_firebase_app() -> Any:
    """Lazily initializes Firebase Admin SDK from env vars; returns None if not configured."""
    global _firebase_app, _firebase_init_attempted
    with _firebase_lock:
        if _firebase_init_attempted:
            return _firebase_app
        _firebase_init_attempted = True
        creds_dict = _load_firebase_credentials_dict()
        if not creds_dict:
            return None
        try:
            import firebase_admin
            from firebase_admin import credentials

            if firebase_admin._apps:
                _firebase_app = firebase_admin.get_app()
            else:
                cred = credentials.Certificate(creds_dict)
                _firebase_app = firebase_admin.initialize_app(cred)
            return _firebase_app
        except Exception as exc:
            print(f"[PushService] Firebase Admin init skipped: {exc}")
            _firebase_app = None
            return None


def get_user_pref_map(db: Session, user_id: str) -> Dict[str, bool]:
    row = (
        db.query(UserNotificationPreferenceModel)
        .filter(UserNotificationPreferenceModel.user_id == user_id)
        .first()
    )
    if not row:
        return dict(DEFAULT_NOTIFICATION_PREFS)
    return {
        "new_booking": bool(row.new_booking),
        "low_stock": bool(row.low_stock),
        "geofence_exit": bool(row.geofence_exit),
        "ai_handoff": bool(row.ai_handoff),
        "invoice_created": bool(row.invoice_created),
        "shift_reminder": bool(row.shift_reminder),
    }


def _pref_allows(db: Session, user_id: str, notification_type: str) -> bool:
    field = _PREF_FIELD_BY_TYPE.get(notification_type)
    if not field:
        return True
    prefs = get_user_pref_map(db, user_id)
    return bool(prefs.get(field, DEFAULT_NOTIFICATION_PREFS.get(field, True)))


def resolve_recipient_tokens(
    db: Session,
    *,
    salon_id: str,
    branch_id: Optional[str],
    target_roles: Iterable[str],
    target_user_id: Optional[str],
    notification_type: str,
    exclude_user_id: Optional[str] = None,
) -> List[UserDeviceTokenModel]:
    role_set = {canonical_role(r) for r in target_roles} if target_roles else set()
    query = db.query(UserDeviceTokenModel).filter(
        UserDeviceTokenModel.salon_id == salon_id,
        UserDeviceTokenModel.is_active == True,  # noqa: E712
    )
    tokens = query.all()
    if not tokens:
        return []

    users_by_id = {
        u.id: u
        for u in db.query(UserModel)
        .filter(UserModel.salon_id == salon_id, UserModel.is_active == True)  # noqa: E712
        .all()
    }
    pref_cache: Dict[str, bool] = {}
    selected: List[UserDeviceTokenModel] = []
    for tok in tokens:
        if exclude_user_id and tok.user_id == exclude_user_id:
            continue
        usr = users_by_id.get(tok.user_id)
        if not usr:
            continue
        u_role = canonical_role(usr.role or tok.role)
        matches_user = bool(target_user_id and tok.user_id == target_user_id)
        matches_role = bool(role_set and u_role in role_set)
        if not (matches_user or matches_role):
            continue
        # Branch isolation for non-manager recipients when event targets a specific branch
        if not matches_user and branch_id and u_role != "SALON_MANAGER":
            u_branch = str(getattr(usr, "branch_id", None) or tok.branch_id or "").strip()
            if u_branch and u_branch != branch_id:
                continue
        if tok.user_id not in pref_cache:
            pref_cache[tok.user_id] = _pref_allows(db, tok.user_id, notification_type)
        if pref_cache[tok.user_id]:
            selected.append(tok)
    return selected


def send_fcm_multicast(
    db: Session,
    *,
    tokens: List[UserDeviceTokenModel],
    title: str,
    body: str,
    notification_type: str,
    data: Optional[Dict[str, Any]] = None,
) -> Dict[str, int]:
    """Dispatches FCM HTTP v1 multicast in chunks of 500 and prunes invalid tokens."""
    if not tokens:
        return {"attempted": 0, "sent": 0, "failed": 0, "pruned": 0}
    app = get_firebase_app()
    if app is None:
        return {"attempted": len(tokens), "sent": 0, "failed": 0, "pruned": 0}

    from firebase_admin import exceptions as fb_exc
    from firebase_admin import messaging

    channel_id = _CHANNEL_BY_TYPE.get(notification_type, "ruvexi_general")
    str_data = {"type": str(notification_type), "channelId": channel_id}
    for k, v in (data or {}).items():
        if v is not None:
            str_data[str(k)] = str(v)

    sent = 0
    failed = 0
    pruned = 0

    for i in range(0, len(tokens), 500):
        chunk = tokens[i : i + 500]
        msg = messaging.MulticastMessage(
            notification=messaging.Notification(title=title, body=body),
            data=str_data,
            android=messaging.AndroidConfig(
                priority="high" if channel_id in ("ruvexi_urgent", "ruvexi_bookings") else "normal",
                notification=messaging.AndroidNotification(
                    channel_id=channel_id,
                    color="#36251D",
                    icon="ic_stat_ruvexi",
                ),
            ),
            tokens=[t.fcm_token for t in chunk],
        )
        try:
            response = messaging.send_each_for_multicast(msg, app=app)
            for idx, res in enumerate(response.responses):
                if res.success:
                    sent += 1
                else:
                    failed += 1
                    err = res.exception
                    is_dead = isinstance(
                        err,
                        (
                            messaging.UnregisteredError,
                            messaging.SenderIdMismatchError,
                            fb_exc.NotFoundError,
                            fb_exc.InvalidArgumentError,
                        ),
                    )
                    if is_dead:
                        chunk[idx].is_active = False
                        chunk[idx].updated_at = datetime.utcnow()
                        pruned += 1
        except Exception as exc:
            failed += len(chunk)
            print(f"[PushService] Multicast dispatch failed: {exc}")

    if pruned > 0:
        try:
            db.commit()
        except Exception:
            db.rollback()

    return {"attempted": len(tokens), "sent": sent, "failed": failed, "pruned": pruned}


def create_and_dispatch_notification(
    *,
    salon_id: str,
    notification_type: str,
    title: str,
    body: str,
    target_roles: Optional[List[str]] = None,
    target_user_id: Optional[str] = None,
    branch_id: Optional[str] = None,
    data: Optional[Dict[str, Any]] = None,
    dedupe_key: Optional[str] = None,
    dedupe_window_minutes: int = 0,
    exclude_user_id: Optional[str] = None,
    db: Optional[Session] = None,
) -> Optional[NotificationModel]:
    """Persists a notification row (respecting dedupe window) and sends FCM pushes."""
    owns_db = db is None
    session = db if db is not None else SessionLocal()
    try:
        if dedupe_key and dedupe_window_minutes > 0:
            cutoff = datetime.utcnow() - timedelta(minutes=dedupe_window_minutes)
            existing = (
                session.query(NotificationModel)
                .filter(
                    NotificationModel.salon_id == salon_id,
                    NotificationModel.dedupe_key == dedupe_key,
                    NotificationModel.created_at >= cutoff,
                )
                .first()
            )
            if existing:
                return None

        roles = [canonical_role(r) for r in (target_roles or [])]
        payload_data = dict(data or {})
        payload_data.setdefault("type", notification_type)
        row = NotificationModel(
            salon_id=salon_id,
            branch_id=branch_id or None,
            target_user_id=target_user_id or None,
            target_roles_json=json.dumps(roles),
            type=notification_type,
            title=title[:180],
            body=body,
            data_json=json.dumps(payload_data),
            dedupe_key=dedupe_key,
            created_at=datetime.utcnow(),
        )
        session.add(row)
        session.commit()
        session.refresh(row)

        payload_data["notificationId"] = row.id
        tokens = resolve_recipient_tokens(
            session,
            salon_id=salon_id,
            branch_id=branch_id,
            target_roles=roles,
            target_user_id=target_user_id,
            notification_type=notification_type,
            exclude_user_id=exclude_user_id,
        )
        send_fcm_multicast(
            session,
            tokens=tokens,
            title=title,
            body=body,
            notification_type=notification_type,
            data=payload_data,
        )
        return row
    except Exception as exc:
        print(f"[PushService] Notification dispatch error ({notification_type}): {exc}")
        try:
            session.rollback()
        except Exception:
            pass
        return None
    finally:
        if owns_db:
            session.close()


def stock_percentage_for_item(item: InventoryModel, stock_value: int) -> int:
    baseline = int(item.baseline_stock or 0)
    if baseline <= 0:
        min_thr = int(item.min_threshold or 0)
        baseline = min_thr * 4 if min_thr > 0 else max(stock_value, 1)
    if baseline <= 0:
        return 100
    return max(0, min(100, int(round((max(0, stock_value) / float(baseline)) * 100.0))))


def queue_low_stock_alert_if_crossed(
    *,
    salon_id: str,
    item_id: str,
    item_name: str,
    prev_pct: int,
    new_pct: int,
    new_stock: int,
    unit: str,
    branch_id: Optional[str] = None,
    background_tasks: Any = None,
) -> bool:
    """Queues a <30% low-stock alert strictly on transition from >=30% to <30%."""
    if not (prev_pct >= 30 and new_pct < 30):
        return False
    kwargs = dict(
        salon_id=salon_id,
        branch_id=branch_id,
        notification_type="low_stock",
        title=f"{item_name} is running out of stock",
        body=f"{new_pct}% left ({new_stock} {unit}). Reorder soon.",
        target_roles=["SALON_MANAGER", "SALON_RECEPTIONIST"],
        data={"itemId": item_id, "route": "inventory", "stockPercent": str(new_pct)},
        dedupe_key=f"low_stock:{item_id}",
        dedupe_window_minutes=24 * 60,
    )
    if background_tasks is not None:
        background_tasks.add_task(create_and_dispatch_notification, **kwargs)
    else:
        create_and_dispatch_notification(**kwargs)
    return True
