"""Create customer_coupons table for Gift Wheel coupons linked to Customer CRM.

Revision ID: 0014_customer_coupons
Revises: 0013_hair_consultant_tables
Create Date: 2026-12-21 14:15:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0014_customer_coupons"
down_revision: Union[str, Sequence[str], None] = "0013_hair_consultant_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    dialect_name = "postgresql" if is_offline else bind.dialect.name
    inspector = None if is_offline else sa.inspect(bind)
    existing = set() if is_offline else set(inspector.get_table_names())

    if "customer_coupons" not in existing:
        op.create_table(
            "customer_coupons",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("customer_id", sa.String(64), sa.ForeignKey("customers.id", ondelete="SET NULL"), nullable=True),
            sa.Column("customer_phone", sa.String(32), nullable=False, server_default=""),
            sa.Column("customer_name", sa.String(128), nullable=False, server_default=""),
            sa.Column("code", sa.String(48), nullable=False),
            sa.Column("audience", sa.String(16), nullable=False, server_default="women"),
            sa.Column("slot_id", sa.String(64), nullable=False, server_default=""),
            sa.Column("title", sa.String(160), nullable=False),
            sa.Column("condition_text", sa.Text(), nullable=False, server_default=""),
            sa.Column("discount_percent", sa.Float(), nullable=False, server_default="0"),
            sa.Column("flat_discount", sa.Float(), nullable=False, server_default="0"),
            sa.Column("min_spend", sa.Float(), nullable=False, server_default="0"),
            sa.Column("min_services", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(24), nullable=False, server_default="active"),
            sa.Column("source", sa.String(32), nullable=False, server_default="gift_wheel"),
            sa.Column("claimed_at", sa.DateTime(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("redeemed_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("salon_id", "code", name="uq_customer_coupons_salon_code"),
        )
        op.create_index("ix_customer_coupons_salon_id", "customer_coupons", ["salon_id"])
        op.create_index("ix_customer_coupons_customer_id", "customer_coupons", ["customer_id"])
        op.create_index("ix_customer_coupons_customer_phone", "customer_coupons", ["customer_phone"])
        op.create_index("ix_customer_coupons_code", "customer_coupons", ["code"])
        op.create_index("ix_customer_coupons_salon_phone", "customer_coupons", ["salon_id", "customer_phone"])
        op.create_index("ix_customer_coupons_salon_customer", "customer_coupons", ["salon_id", "customer_id"])

    if dialect_name == "postgresql":
        op.execute(sa.text("ALTER TABLE customer_coupons ENABLE ROW LEVEL SECURITY"))


def downgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    inspector = None if is_offline else sa.inspect(bind)
    existing = set() if is_offline else set(inspector.get_table_names())
    if is_offline or "customer_coupons" in existing:
        op.drop_table("customer_coupons")
