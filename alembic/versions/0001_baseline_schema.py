"""Baseline pre-S1-01..S1-04 schema for RUVEXI.

Revision ID: 0001_baseline_schema
Revises:
Create Date: 2026-11-30
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

from app.core.database import Base
import app.core.models  # noqa: F401

revision: str = "0001_baseline_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Tables whose columns/constraints were modified in S1-01..S1-04 or introduced in later revisions
_S1_MODIFIED_TABLES = {
    "users",
    "invitations",
    "invoices",
    "payments",
    "wallet_transactions",
    "refunds",
    "ai_usage_records",
    "ai_audit_logs",
}


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    inspector = None if is_offline else inspect(bind)

    def has_tbl(name: str) -> bool:
        return False if is_offline else inspector.has_table(name)

    # 1. Create unmodified baseline tables that do not depend on _S1_MODIFIED_TABLES first
    deferred_tables = []
    deferred_names = set()
    for table in Base.metadata.sorted_tables:
        if table.name in _S1_MODIFIED_TABLES:
            continue
        fk_targets = {fk.column.table.name for fk in table.foreign_keys}
        if fk_targets & (_S1_MODIFIED_TABLES | deferred_names):
            deferred_tables.append(table)
            deferred_names.add(table.name)
            continue
        table.create(bind, checkfirst=not is_offline)

    # 2. Baseline users (pre-S1-01: without is_active, token_version, sessions_revoked_at)
    if not has_tbl("users"):
        op.create_table(
            "users",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("branch_id", sa.String(64), nullable=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("email", sa.String(128), nullable=False),
            sa.Column("phone", sa.String(32), server_default=""),
            sa.Column("password_hash", sa.String(256), server_default=""),
            sa.Column("role", sa.String(32), server_default="SALON_MANAGER"),
            sa.Column("avatar", sa.String(512), server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_users_email", "users", ["email"], unique=True)

    # 3. Baseline invitations (pre-S1-02: without is_revoked)
    if not has_tbl("invitations"):
        op.create_table(
            "invitations",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("branch_id", sa.String(64), nullable=True),
            sa.Column("email", sa.String(128), nullable=False),
            sa.Column("name", sa.String(128), server_default="Receptionist"),
            sa.Column("role", sa.String(32), server_default="SALON_RECEPTIONIST"),
            sa.Column("token", sa.String(128), nullable=False),
            sa.Column("is_accepted", sa.Boolean(), server_default=sa.text("false")),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_invitations_email", "invitations", ["email"], unique=False)
        op.create_index("ix_invitations_token", "invitations", ["token"], unique=True)

    # 4. Baseline invoices (pre-S1-04: without idempotency_key, points_earned, points_reversed, uq_invoices_salon_idempotency)
    if not has_tbl("invoices"):
        op.create_table(
            "invoices",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("branch_id", sa.String(64), server_default=""),
            sa.Column("invoice_number", sa.String(64), nullable=False),
            sa.Column("customer_id", sa.String(64), server_default="cst_walkin"),
            sa.Column("customer_name", sa.String(128), nullable=False),
            sa.Column("customer_phone", sa.String(32), server_default=""),
            sa.Column("staff_id", sa.String(64), server_default=""),
            sa.Column("staff_name", sa.String(128), server_default=""),
            sa.Column("items_json", sa.Text(), server_default="[]"),
            sa.Column("subtotal", sa.Float(), server_default="0.0"),
            sa.Column("discount_percent", sa.Float(), server_default="0.0"),
            sa.Column("discount_amount", sa.Float(), server_default="0.0"),
            sa.Column("tax_percent", sa.Float(), server_default="0.0"),
            sa.Column("cgst", sa.Float(), server_default="0.0"),
            sa.Column("sgst", sa.Float(), server_default="0.0"),
            sa.Column("tax_amount", sa.Float(), server_default="0.0"),
            sa.Column("grand_total", sa.Float(), server_default="0.0"),
            sa.Column("payment_method", sa.String(32), server_default="UPI"),
            sa.Column("payment_breakdown_json", sa.Text(), server_default="{}"),
            sa.Column("status", sa.String(32), server_default="paid"),
            sa.Column("amount_received", sa.Float(), server_default="0.0"),
            sa.Column("change_given", sa.Float(), server_default="0.0"),
            sa.Column("verified_by_name", sa.String(128), nullable=True),
            sa.Column("verified_by_user_id", sa.String(64), nullable=True),
            sa.Column("payment_reference", sa.String(128), nullable=True),
            sa.Column("paid_at", sa.DateTime(), nullable=True),
            sa.Column("refund_amount", sa.Float(), server_default="0.0"),
            sa.Column("refund_reason", sa.Text(), nullable=True),
            sa.Column("refunded_at", sa.DateTime(), nullable=True),
            sa.Column("points_redeemed", sa.Integer(), server_default="0"),
            sa.Column("points_discount", sa.Float(), server_default="0.0"),
            sa.Column("tip_amount", sa.Float(), server_default="0.0"),
            sa.Column("notes", sa.Text(), server_default=""),
            sa.Column("date", sa.String(64), server_default=""),
            sa.Column("created_at", sa.String(64), server_default=""),
        )
        op.create_index("ix_invoices_invoice_number", "invoices", ["invoice_number"], unique=True)

    # 5. Baseline payments (pre-S1-04: without uq_payments_salon_ref)
    if not has_tbl("payments"):
        op.create_table(
            "payments",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("invoice_id", sa.String(64), sa.ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False),
            sa.Column("amount", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("currency", sa.String(10), server_default="INR"),
            sa.Column("method", sa.String(32), nullable=False, server_default="CASH"),
            sa.Column("status", sa.String(32), server_default="pending"),
            sa.Column("provider_ref_id", sa.String(255), nullable=True),
            sa.Column("verification_method", sa.String(64), server_default="manual_receptionist_verification"),
            sa.Column("verified_by_user_id", sa.String(64), nullable=True),
            sa.Column("verified_by_name", sa.String(128), nullable=True),
            sa.Column("amount_received", sa.Float(), server_default="0.0"),
            sa.Column("change_given", sa.Float(), server_default="0.0"),
            sa.Column("upi_vpa_snapshot", sa.String(128), nullable=True),
            sa.Column("upi_payee_name_snapshot", sa.String(128), nullable=True),
            sa.Column("upi_uri_snapshot", sa.Text(), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("audit_metadata_json", sa.Text(), server_default="{}"),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_payments_salon_id", "payments", ["salon_id"], unique=False)
        op.create_index("ix_payments_invoice_id", "payments", ["invoice_id"], unique=False)

    # 6. Create remaining unmodified tables that depend on baseline users/invoices/payments
    for table in deferred_tables:
        table.create(bind, checkfirst=not is_offline)


def downgrade() -> None:
    raise RuntimeError("Refusing destructive baseline schema downgrade.")
