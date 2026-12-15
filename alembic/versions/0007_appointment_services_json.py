"""Add appointments.services_json for multi-service multi-stylist visits.

Revision ID: 0007_appointment_services_json
Revises: 0006_prr02b_trial_backfill
Create Date: 2026-12-15 18:20:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0007_appointment_services_json"
down_revision: Union[str, Sequence[str], None] = "0006_prr02b_trial_backfill"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    dialect_name = "postgresql" if is_offline else bind.dialect.name
    inspector = None if is_offline else sa.inspect(bind)

    if is_offline or "appointments" in inspector.get_table_names():
        existing_cols = [] if is_offline else [c["name"] for c in inspector.get_columns("appointments")]
        if is_offline or "services_json" not in existing_cols:
            if dialect_name == "postgresql":
                op.execute(sa.text("ALTER TABLE appointments ADD COLUMN IF NOT EXISTS services_json TEXT DEFAULT '[]'"))
            else:
                op.execute(sa.text("ALTER TABLE appointments ADD COLUMN services_json TEXT DEFAULT '[]'"))


def downgrade() -> None:
    pass
