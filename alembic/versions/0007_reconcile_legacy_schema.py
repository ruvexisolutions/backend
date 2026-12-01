"""Reconcile legacy production schema with current ORM metadata (forward-only, idempotent).

Revision ID: 0007_reconcile_legacy_schema
Revises: 0006_prr02b_trial_backfill
Create Date: 2026-12-02 03:21:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text

from app.core.database import Base
import app.core.models  # noqa: F401


revision: str = "0007_reconcile_legacy_schema"
down_revision: Union[str, Sequence[str], None] = "0006_prr02b_trial_backfill"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _safe_column_copy(col: sa.Column, dialect_name: str) -> sa.Column:
    """Builds a safe ADD COLUMN definition that never fails on populated legacy tables."""
    col_type = col.type
    server_default = col.server_default

    if server_default is None and not col.nullable:
        if isinstance(col_type, sa.Boolean):
            default_val = False
            if col.default is not None and isinstance(col.default.arg, bool):
                default_val = col.default.arg
            if dialect_name == "postgresql":
                server_default = sa.text("true" if default_val else "false")
            else:
                server_default = sa.text("1" if default_val else "0")
        elif isinstance(col_type, sa.Integer):
            default_val = col.default.arg if (col.default is not None and isinstance(col.default.arg, int)) else 0
            server_default = sa.text(str(default_val))
        elif isinstance(col_type, sa.Float):
            default_val = col.default.arg if (col.default is not None and isinstance(col.default.arg, (int, float))) else 0.0
            server_default = sa.text(str(default_val))
        elif isinstance(col_type, sa.DateTime):
            server_default = sa.text("CURRENT_TIMESTAMP")
        elif isinstance(col_type, (sa.String, sa.Text)):
            default_val = col.default.arg if (col.default is not None and isinstance(col.default.arg, str)) else ""
            escaped = default_val.replace("'", "''")
            server_default = sa.text(f"'{escaped}'")

    return sa.Column(
        col.name,
        col_type,
        nullable=True if (not col.nullable and server_default is None) else col.nullable,
        server_default=server_default,
    )


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    if is_offline:
        return

    dialect_name = bind.dialect.name
    inspector = inspect(bind)

    # 1. Create any missing ORM tables without touching existing populated tables
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            table.create(bind, checkfirst=True)

    # Refresh inspector after creating missing tables
    inspector = inspect(bind)

    # 2. Add any missing ORM columns to existing tables with safe non-destructive defaults
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        existing_cols = {c["name"] for c in inspector.get_columns(table.name)}
        missing_cols = [col for col in table.columns if col.name not in existing_cols]
        if missing_cols:
            with op.batch_alter_table(table.name) as batch_op:
                for col in missing_cols:
                    batch_op.add_column(_safe_column_copy(col, dialect_name))

    # Refresh inspector after adding missing columns
    inspector = inspect(bind)

    # 3. Ensure non-unique ORM indexes exist
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        existing_idxs = {idx["name"] for idx in inspector.get_indexes(table.name)}
        for idx in table.indexes:
            if idx.unique or not idx.name or idx.name in existing_idxs:
                continue
            col_names = [c.name for c in idx.columns]
            op.create_index(idx.name, table.name, col_names, unique=False)

    # 4. Safely enforce critical financial unique constraints (fail loudly if duplicates exist)
    if inspector.has_table("invoices"):
        inv_uqs = {uq["name"] for uq in inspector.get_unique_constraints("invoices")}
        if "uq_invoices_salon_idempotency" not in inv_uqs:
            dup_inv = bind.execute(
                text(
                    "SELECT salon_id, idempotency_key, COUNT(*) AS cnt "
                    "FROM invoices WHERE idempotency_key IS NOT NULL "
                    "GROUP BY salon_id, idempotency_key HAVING COUNT(*) > 1"
                )
            ).fetchall()
            if dup_inv:
                raise RuntimeError(
                    f"Cannot apply uq_invoices_salon_idempotency: {len(dup_inv)} duplicate "
                    f"(salon_id, idempotency_key) groups found. Manual resolution required."
                )
            with op.batch_alter_table("invoices") as batch_op:
                batch_op.create_unique_constraint("uq_invoices_salon_idempotency", ["salon_id", "idempotency_key"])

    if inspector.has_table("payments"):
        pay_uqs = {uq["name"] for uq in inspector.get_unique_constraints("payments")}
        if "uq_payments_salon_ref" not in pay_uqs:
            dup_pay = bind.execute(
                text(
                    "SELECT salon_id, provider_ref_id, COUNT(*) AS cnt "
                    "FROM payments WHERE provider_ref_id IS NOT NULL "
                    "GROUP BY salon_id, provider_ref_id HAVING COUNT(*) > 1"
                )
            ).fetchall()
            if dup_pay:
                raise RuntimeError(
                    f"Cannot apply uq_payments_salon_ref: {len(dup_pay)} duplicate "
                    f"(salon_id, provider_ref_id) groups found. Manual resolution required."
                )
            with op.batch_alter_table("payments") as batch_op:
                batch_op.create_unique_constraint("uq_payments_salon_ref", ["salon_id", "provider_ref_id"])


def downgrade() -> None:
    # Forward-only, data-preserving reconciliation migration.
    pass
