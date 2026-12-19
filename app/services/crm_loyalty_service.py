"""Shared CRM Membership & Loyalty Card services for Backend API routes."""

from datetime import datetime
from decimal import Decimal
import secrets
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.core.models import (
    CustomerMembershipModel,
    CustomerModel,
    LoyaltyConfigModel,
    LoyaltyTransactionModel,
)


DEFAULT_LOYALTY_CONFIG: Dict[str, Any] = {
    "isEnabled": True,
    "cardTitle": "Privilege Loyalty Card",
    "earnRatePercent": 5.0,
    "pointValueInr": 1.0,
    "minRedeemPoints": 100,
    "maxRedeemPercent": 50.0,
    "stampTarget": 10,
    "stampRewardTitle": "Complimentary Signature Service",
    "welcomeBonusPoints": 50,
}


def generate_loyalty_card_number() -> str:
    """Generates a human-readable unique Ruvexi loyalty card number (RVX-XXXX-XXXX)."""
    part1 = secrets.token_hex(2).upper()
    part2 = secrets.token_hex(2).upper()
    return f"RVX-{part1}-{part2}"


def ensure_customer_loyalty_card_number(
    db: Session,
    customer: CustomerModel,
    commit: bool = False,
) -> str:
    """Ensures a customer has a unique loyalty_card_number persisted."""
    existing = (customer.loyalty_card_number or "").strip()
    if existing:
        return existing

    for _ in range(10):
        candidate = generate_loyalty_card_number()
        clash = (
            db.query(CustomerModel.id)
            .filter(CustomerModel.loyalty_card_number == candidate)
            .first()
        )
        if not clash:
            customer.loyalty_card_number = candidate
            if commit:
                db.flush()
            return candidate
    for _ in range(10):
        fallback = f"RVX-{secrets.token_hex(6).upper()}"
        if not db.query(CustomerModel.id).filter(CustomerModel.loyalty_card_number == fallback).first():
            customer.loyalty_card_number = fallback
            if commit:
                db.flush()
            return fallback
    raise RuntimeError("Unable to generate a unique loyalty card number.")


def get_loyalty_config_row(db: Session, salon_id: str) -> Optional[LoyaltyConfigModel]:
    return (
        db.query(LoyaltyConfigModel)
        .filter(LoyaltyConfigModel.salon_id == salon_id)
        .first()
    )


def get_effective_loyalty_config(db: Session, salon_id: str) -> Dict[str, Any]:
    row = get_loyalty_config_row(db, salon_id)
    if row:
        return row.to_dict()
    return {"id": None, "salonId": salon_id, **DEFAULT_LOYALTY_CONFIG, "updatedAt": None}


def get_active_customer_membership(
    db: Session,
    salon_id: str,
    customer_id: str,
    now: Optional[datetime] = None,
) -> Optional[CustomerMembershipModel]:
    """Returns the customer's active non-expired membership, auto-expiring overdue rows."""
    if not customer_id or customer_id == "cst_walkin":
        return None
    cur_now = now or datetime.utcnow()
    rows = (
        db.query(CustomerMembershipModel)
        .filter(
            CustomerMembershipModel.salon_id == salon_id,
            CustomerMembershipModel.customer_id == customer_id,
            CustomerMembershipModel.status == "active",
        )
        .order_by(CustomerMembershipModel.created_at.desc())
        .all()
    )
    expired_any = False
    for row in rows:
        exp = row.expires_at
        if exp is not None and exp.tzinfo is not None:
            exp = exp.replace(tzinfo=None)
        if exp and exp < cur_now:
            row.status = "expired"
            expired_any = True
            continue
        return row
    if expired_any:
        cust = db.query(CustomerModel).filter(
            CustomerModel.id == customer_id,
            CustomerModel.salon_id == salon_id,
        ).first()
        if cust:
            cust.vip_tier = "Standard"
            cust.membership_plan_id = ""
            cust.membership_expires_at = None
    return None


def record_loyalty_transaction(
    db: Session,
    *,
    salon_id: str,
    branch_id: str,
    customer: CustomerModel,
    txn_type: str,
    points_delta: int = 0,
    stamps_delta: int = 0,
    description: str = "",
    invoice_id: Optional[str] = None,
    performed_by_user_id: Optional[str] = None,
    performed_by_name: str = "POS System",
) -> LoyaltyTransactionModel:
    """Writes an immutable loyalty ledger row after customer balance mutation."""
    entry = LoyaltyTransactionModel(
        salon_id=salon_id,
        branch_id=branch_id or "",
        customer_id=customer.id,
        invoice_id=invoice_id,
        txn_type=txn_type,
        points_delta=int(points_delta or 0),
        stamps_delta=int(stamps_delta or 0),
        balance_after=max(0, int(customer.loyalty_points or 0)),
        description=description[:255],
        performed_by_user_id=performed_by_user_id,
        performed_by_name=performed_by_name or "POS System",
        created_at=datetime.utcnow(),
    )
    db.add(entry)
    return entry


def calculate_salon_loyalty_earn_points(
    db: Session,
    salon_id: str,
    grand_total_dec: Decimal,
    default_rate: Decimal,
    points_multiplier: float = 1.0,
) -> int:
    """
    Computes loyalty points earned using salon config if customized, else fallback `default_rate`
    (preserving monkeypatched LOYALTY_EARN_RATE compatibility in existing tests).
    """
    if grand_total_dec <= Decimal("0.00"):
        return 0
    cfg = get_loyalty_config_row(db, salon_id)
    if cfg is not None:
        if not cfg.is_enabled:
            return 0
        rate_dec = Decimal(str(cfg.earn_rate_percent if cfg.earn_rate_percent is not None else 5.0)) / Decimal("100")
    else:
        rate_dec = default_rate
    mult_dec = Decimal(str(max(0.0, float(points_multiplier or 1.0))))
    return max(0, int(grand_total_dec * rate_dec * mult_dec))
