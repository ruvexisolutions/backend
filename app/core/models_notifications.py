"""SQLAlchemy models for push notification device tokens, feed rows, and preferences."""

import json
import uuid
from datetime import datetime
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)

from .database import Base


class UserDeviceTokenModel(Base):
    """Stores FCM device registration tokens bound to an authenticated user & tenant."""

    __tablename__ = "user_device_tokens"
    __table_args__ = (
        UniqueConstraint("fcm_token", name="uq_user_device_tokens_fcm_token"),
        Index("ix_user_device_tokens_salon_active", "salon_id", "is_active"),
        Index("ix_user_device_tokens_user_active", "user_id", "is_active"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"dvt_{uuid.uuid4().hex[:14]}")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), nullable=True, index=True)
    role = Column(String(32), nullable=False, default="SALON_RECEPTIONIST")
    platform = Column(String(16), nullable=False, default="android")  # android | web | ios
    fcm_token = Column(String(512), nullable=False)
    device_label = Column(String(128), nullable=False, default="")
    is_active = Column(Boolean, nullable=False, default=True)
    last_seen_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class NotificationModel(Base):
    """Stores persisted salon notifications for in-app feed, unread count, and push history."""

    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_salon_created", "salon_id", "created_at"),
        Index("ix_notifications_salon_dedupe", "salon_id", "dedupe_key"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"ntf_{uuid.uuid4().hex[:14]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    branch_id = Column(String(64), nullable=True, index=True)
    target_user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    target_roles_json = Column(Text, nullable=False, default="[]")
    type = Column(String(48), nullable=False, index=True)
    title = Column(String(180), nullable=False)
    body = Column(Text, nullable=False, default="")
    data_json = Column(Text, nullable=False, default="{}")
    dedupe_key = Column(String(160), nullable=True)
    read_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def target_roles(self) -> list[str]:
        try:
            raw = json.loads(self.target_roles_json or "[]")
            return [str(r).strip().upper() for r in raw] if isinstance(raw, list) else []
        except Exception:
            return []

    def data_payload(self) -> dict:
        try:
            raw = json.loads(self.data_json or "{}")
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "branchId": self.branch_id,
            "targetUserId": self.target_user_id,
            "targetRoles": self.target_roles(),
            "type": self.type,
            "title": self.title,
            "body": self.body,
            "data": self.data_payload(),
            "isRead": self.read_at is not None,
            "readAt": self.read_at.isoformat() if self.read_at else None,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class UserNotificationPreferenceModel(Base):
    """Per-user push notification toggles."""

    __tablename__ = "user_notification_preferences"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_user_notification_prefs_user_id"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"npr_{uuid.uuid4().hex[:14]}")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    new_booking = Column(Boolean, nullable=False, default=True)
    low_stock = Column(Boolean, nullable=False, default=True)
    geofence_exit = Column(Boolean, nullable=False, default=True)
    ai_handoff = Column(Boolean, nullable=False, default=True)
    invoice_created = Column(Boolean, nullable=False, default=False)
    shift_reminder = Column(Boolean, nullable=False, default=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self) -> dict:
        return {
            "newBooking": bool(self.new_booking),
            "lowStock": bool(self.low_stock),
            "geofenceExit": bool(self.geofence_exit),
            "aiHandoff": bool(self.ai_handoff),
            "invoiceCreated": bool(self.invoice_created),
            "shiftReminder": bool(self.shift_reminder),
        }
