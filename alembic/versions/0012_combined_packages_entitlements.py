"""Add addons_json and feature_overrides_json columns on salons for combined packages.

Revision ID: 0012_combined_packages_entitlements
Revises: 0011_staff_geofence_and_presence
Create Date: 2026-12-21 03:05:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0012_combined_packages_entitlements"
down_revision: Union[str, Sequence[str], None] = "0011_staff_geofence_and_presence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_col_if_missing(dialect_name: str, is_offline: bool, existing_cols: list, table: str, col: str, col_def: str) -> None:
    if not is_offline and col in existing_cols:
        return
    if dialect_name == "postgresql":
        op.execute(sa.text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {col_def}"))
    else:
        op.execute(sa.text(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}"))


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    dialect_name = "postgresql" if is_offline else bind.dialect.name
    inspector = None if is_offline else sa.inspect(bind)
    tables = [] if is_offline else inspector.get_table_names()

    if is_offline or "salons" in tables:
        sl_cols = [] if is_offline else [c["name"] for c in inspector.get_columns("salons")]
        _add_col_if_missing(dialect_name, is_offline, sl_cols, "salons", "addons_json", "TEXT DEFAULT '[]'")
        _add_col_if_missing(dialect_name, is_offline, sl_cols, "salons", "feature_overrides_json", "TEXT DEFAULT '{}'")


def downgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    inspector = None if is_offline else sa.inspect(bind)
    tables = [] if is_offline else inspector.get_table_names()

    if is_offline or "salons" in tables:
        existing = [] if is_offline else [c["name"] for c in inspector.get_columns("salons")]
        to_drop = [c for c in ("feature_overrides_json", "addons_json") if is_offline or c in existing]
        if to_drop:
            with op.batch_alter_table("salons") as batch_op:
                for col in to_drop:
                    batch_op.drop_column(col)
