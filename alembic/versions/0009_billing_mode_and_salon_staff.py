"""Add billing_mode to salons/branches, assigned_staff_id to customers, and SALON_STAFF role support.

Revision ID: 0009_billing_mode_and_salon_staff
Revises: 0008_inventory_baseline_stock
Create Date: 2026-12-16 00:50:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0009_billing_mode_and_salon_staff"
down_revision: Union[str, Sequence[str], None] = "0008_inventory_baseline_stock"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    dialect_name = "postgresql" if is_offline else bind.dialect.name
    inspector = None if is_offline else sa.inspect(bind)
    tables = [] if is_offline else inspector.get_table_names()

    if is_offline or "salons" in tables:
        cols = [] if is_offline else [c["name"] for c in inspector.get_columns("salons")]
        if is_offline or "billing_mode" not in cols:
            if dialect_name == "postgresql":
                op.execute(sa.text("ALTER TABLE salons ADD COLUMN IF NOT EXISTS billing_mode VARCHAR(32) DEFAULT 'receptionist'"))
            else:
                op.execute(sa.text("ALTER TABLE salons ADD COLUMN billing_mode VARCHAR(32) DEFAULT 'receptionist'"))

    if is_offline or "branches" in tables:
        cols = [] if is_offline else [c["name"] for c in inspector.get_columns("branches")]
        if is_offline or "billing_mode" not in cols:
            if dialect_name == "postgresql":
                op.execute(sa.text("ALTER TABLE branches ADD COLUMN IF NOT EXISTS billing_mode VARCHAR(32)"))
            else:
                op.execute(sa.text("ALTER TABLE branches ADD COLUMN billing_mode VARCHAR(32)"))

    if is_offline or "customers" in tables:
        cols = [] if is_offline else [c["name"] for c in inspector.get_columns("customers")]
        if is_offline or "assigned_staff_id" not in cols:
            if dialect_name == "postgresql":
                op.execute(sa.text("ALTER TABLE customers ADD COLUMN IF NOT EXISTS assigned_staff_id VARCHAR(64) DEFAULT ''"))
            else:
                op.execute(sa.text("ALTER TABLE customers ADD COLUMN assigned_staff_id VARCHAR(64) DEFAULT ''"))

    if dialect_name == "postgresql" and (is_offline or "users" in tables):
        op.execute(sa.text("ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check"))
        op.execute(
            sa.text(
                "ALTER TABLE users ADD CONSTRAINT users_role_check CHECK "
                "(role IN ('SALON_MANAGER', 'SALON_RECEPTIONIST', 'SALON_STAFF', "
                "'owner', 'manager', 'receptionist', 'staff', 'stylist', 'admin', 'MASTER_ADMIN'))"
            )
        )


def downgrade() -> None:
    pass
