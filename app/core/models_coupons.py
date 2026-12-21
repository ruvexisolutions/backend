"""SQLAlchemy model for Gift Wheel / Promotional Customer Coupons."""

import uuid
from datetime import datetime, timedelta
from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from .database import Base

COUPON_EXPIRY_DAYS = 15


class CustomerCouponModel(Base):
    """Stores customer-owned gift wheel coupons linked to CRM customers (15-day expiry)."""

    __tablename__ = "customer_coupons"
    __table_args__ = (
        UniqueConstraint("salon_id", "code", name="uq_customer_coupons_salon_code"),
        Index("ix_customer_coupons_salon_phone", "salon_id", "customer_phone"),
        Index("ix_customer_coupons_salon_customer", "salon_id", "customer_id"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"cpn_{uuid.uuid4().hex[:14]}")
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = Column(String(64), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True)
    customer_phone = Column(String(32), nullable=False, default="", index=True)
    customer_name = Column(String(128), nullable=False, default="")
    code = Column(String(48), nullable=False, index=True)
    audience = Column(String(16), nullable=False, default="women")  # men | women
    slot_id = Column(String(64), nullable=False, default="")
    title = Column(String(160), nullable=False)
    condition_text = Column(Text, nullable=False, default="")
    discount_percent = Column(Float, nullable=False, default=0.0)
    flat_discount = Column(Float, nullable=False, default=0.0)
    min_spend = Column(Float, nullable=False, default=0.0)
    min_services = Column(Integer, nullable=False, default=0)
    status = Column(String(24), nullable=False, default="active")  # active | redeemed | expired
    source = Column(String(32), nullable=False, default="gift_wheel")
    claimed_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.utcnow() + timedelta(days=COUPON_EXPIRY_DAYS),
    )
    redeemed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def effective_status(self, now: datetime | None = None) -> str:
        raw = (self.status or "active").strip().lower()
        if raw == "redeemed":
            return "redeemed"
        current = now or datetime.utcnow()
        if self.expires_at and current >= self.expires_at:
            return "expired"
        return "active"

    def days_left(self, now: datetime | None = None) -> int:
        if self.effective_status(now) != "active":
            return 0
        current = now or datetime.utcnow()
        remaining = (self.expires_at - current).total_seconds()
        if remaining <= 0:
            return 0
        return max(1, int((remaining + 86399) // 86400))

    def to_dict(self, now: datetime | None = None):
        current = now or datetime.utcnow()
        eff = self.effective_status(current)
        return {
            "id": self.id,
            "salonId": self.salon_id,
            "customerId": self.customer_id,
            "customerPhone": self.customer_phone,
            "customerName": self.customer_name,
            "code": self.code,
            "audience": self.audience,
            "slotId": self.slot_id,
            "title": self.title,
            "conditionText": self.condition_text,
            "discountPercent": float(self.discount_percent or 0.0),
            "flatDiscount": float(self.flat_discount or 0.0),
            "minSpend": float(self.min_spend or 0.0),
            "minServices": int(self.min_services or 0),
            "status": eff,
            "isExpired": eff == "expired",
            "daysLeft": self.days_left(current),
            "source": self.source,
            "claimedAt": self.claimed_at.isoformat() if self.claimed_at else None,
            "expiresAt": self.expires_at.isoformat() if self.expires_at else None,
            "redeemedAt": self.redeemed_at.isoformat() if self.redeemed_at else None,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }
