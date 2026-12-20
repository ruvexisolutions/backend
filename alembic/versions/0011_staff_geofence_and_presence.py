"""Add salon/branch geofence coordinates, staff live presence fields, and staff_location_logs table.

Revision ID: 0011_staff_geofence_and_presence
Revises: 0010_enterprise_billing_membership_loyalty_payroll
Create Date: 2026-12-19 22:55:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0011_staff_geofence_and_presence"
down_revision: Union[str, Sequence[str], None] = "0010_enterprise_billing_membership_loyalty_payroll"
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

    dt_type = "TIMESTAMP" if dialect_name == "postgresql" else "DATETIME"
    bool_true = "TRUE" if dialect_name == "postgresql" else "1"
    bool_false = "FALSE" if dialect_name == "postgresql" else "0"

    if is_offline or "salons" in tables:
        sl_cols = [] if is_offline else [c["name"] for c in inspector.get_columns("salons")]
        _add_col_if_missing(dialect_name, is_offline, sl_cols, "salons", "latitude", "FLOAT")
        _add_col_if_missing(dialect_name, is_offline, sl_cols, "salons", "longitude", "FLOAT")
        _add_col_if_missing(dialect_name, is_offline, sl_cols, "salons", "geofence_radius_meters", "INTEGER DEFAULT 100")
        _add_col_if_missing(dialect_name, is_offline, sl_cols, "salons", "geofence_enabled", f"BOOLEAN DEFAULT {bool_true}")

    if is_offline or "branches" in tables:
        br_cols = [] if is_offline else [c["name"] for c in inspector.get_columns("branches")]
        _add_col_if_missing(dialect_name, is_offline, br_cols, "branches", "latitude", "FLOAT")
        _add_col_if_missing(dialect_name, is_offline, br_cols, "branches", "longitude", "FLOAT")
        _add_col_if_missing(dialect_name, is_offline, br_cols, "branches", "geofence_radius_meters", "INTEGER")
        _add_col_if_missing(dialect_name, is_offline, br_cols, "branches", "geofence_enabled", "BOOLEAN")

    if is_offline or "staff" in tables:
        st_cols = [] if is_offline else [c["name"] for c in inspector.get_columns("staff")]
        _add_col_if_missing(dialect_name, is_offline, st_cols, "staff", "clocked_out_at", "VARCHAR(64) DEFAULT ''")
        _add_col_if_missing(dialect_name, is_offline, st_cols, "staff", "is_within_geofence", f"BOOLEAN DEFAULT {bool_false}")
        _add_col_if_missing(dialect_name, is_offline, st_cols, "staff", "last_latitude", "FLOAT")
        _add_col_if_missing(dialect_name, is_offline, st_cols, "staff", "last_longitude", "FLOAT")
        _add_col_if_missing(dialect_name, is_offline, st_cols, "staff", "last_distance_meters", "FLOAT")
        _add_col_if_missing(dialect_name, is_offline, st_cols, "staff", "last_seen_at", dt_type)
        _add_col_if_missing(dialect_name, is_offline, st_cols, "staff", "left_geofence_at", dt_type)

    if is_offline or "staff_location_logs" not in tables:
        op.create_table(
            "staff_location_logs",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("branch_id", sa.String(64), server_default=""),
            sa.Column("staff_id", sa.String(64), sa.ForeignKey("staff.id", ondelete="CASCADE"), nullable=False),
            sa.Column("staff_name", sa.String(128), nullable=False),
            sa.Column("event_type", sa.String(32), nullable=False),
            sa.Column("latitude", sa.Float, nullable=True),
            sa.Column("longitude", sa.Float, nullable=True),
            sa.Column("distance_meters", sa.Float, nullable=True),
            sa.Column("radius_meters", sa.Integer, nullable=True),
            sa.Column("accuracy_meters", sa.Float, nullable=True),
            sa.Column("created_at", sa.DateTime, nullable=False),
        )
        op.create_index("ix_stfloc_salon_created", "staff_location_logs", ["salon_id", "created_at"])


def downgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    inspector = None if is_offline else sa.inspect(bind)
    tables = [] if is_offline else inspector.get_table_names()

    if is_offline or "staff_location_logs" in tables:
        op.drop_table("staff_location_logs")

    for tbl, cols in (
        ("staff", ("left_geofence_at", "last_seen_at", "last_distance_meters", "last_longitude", "last_latitude", "is_within_geofence", "clocked_out_at")),
        ("branches", ("geofence_enabled", "geofence_radius_meters", "longitude", "latitude")),
        ("salons", ("geofence_enabled", "geofence_radius_meters", "longitude", "latitude")),
    ):
        if is_offline or tbl in tables:
            existing = [] if is_offline else [c["name"] for c in inspector.get_columns(tbl)]
            to_drop = [c for c in cols if is_offline or c in existing]
            if to_drop:
                with op.batch_alter_table(tbl) as batch_op:
                    for col in to_drop:
                        batch_op.drop_column(col)
