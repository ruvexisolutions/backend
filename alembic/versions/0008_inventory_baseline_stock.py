"""Add inventory.baseline_stock for 30% low-stock alert tracking.

Revision ID: 0008_inventory_baseline_stock
Revises: 0007_appointment_services_json
Create Date: 2026-12-15 19:20:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0008_inventory_baseline_stock"
down_revision: Union[str, Sequence[str], None] = "0007_appointment_services_json"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    dialect_name = "postgresql" if is_offline else bind.dialect.name
    inspector = None if is_offline else sa.inspect(bind)

    if is_offline or "inventory" in inspector.get_table_names():
        existing_cols = [] if is_offline else [c["name"] for c in inspector.get_columns("inventory")]
        if is_offline or "baseline_stock" not in existing_cols:
            if dialect_name == "postgresql":
                op.execute(sa.text("ALTER TABLE inventory ADD COLUMN IF NOT EXISTS baseline_stock INTEGER"))
            else:
                op.execute(sa.text("ALTER TABLE inventory ADD COLUMN baseline_stock INTEGER"))


def downgrade() -> None:
    pass
