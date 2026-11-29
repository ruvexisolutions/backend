"""S1-01 through S1-04 security & financial integrity schema migration.

Revision ID: 0002_s1_01_to_s1_04_integrity
Revises: 0001_baseline_schema
Create Date: 2026-11-30
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text

revision: str = "0002_s1_01_to_s1_04_integrity"
down_revision: Union[str, None] = "0001_baseline_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _col_names(inspector, table: str) -> set[str]:
    return {c["name"] for c in inspector.get_columns(table)}


def _index_names(inspector, table: str) -> set[str]:
    return {idx["name"] for idx in inspector.get_indexes(table)}


def _uq_names(inspector, table: str) -> set[str]:
    return {uq["name"] for uq in inspector.get_unique_constraints(table)}


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    inspector = None if is_offline else inspect(bind)

    def has_tbl(name: str) -> bool:
        return True if is_offline else inspector.has_table(name)

    def has_new_tbl(name: str) -> bool:
        return False if is_offline else inspector.has_table(name)

    def cols(name: str) -> set[str]:
        return set() if is_offline else _col_names(inspector, name)

    def idxs(name: str) -> set[str]:
        return set() if is_offline else _index_names(inspector, name)

    def uqs(name: str) -> set[str]:
        return set() if is_offline else _uq_names(inspector, name)

    # ── S1-01: users session revocation & active status ─────────────────────
    if has_tbl("users"):
        u_cols = cols("users")
        with op.batch_alter_table("users") as batch_op:
            if "is_active" not in u_cols:
                batch_op.add_column(sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")))
            if "token_version" not in u_cols:
                batch_op.add_column(sa.Column("token_version", sa.Integer(), nullable=False, server_default=sa.text("1")))
            if "sessions_revoked_at" not in u_cols:
                batch_op.add_column(sa.Column("sessions_revoked_at", sa.DateTime(), nullable=True))

    # ── S1-02: invitations revocation ───────────────────────────────────────
    if has_tbl("invitations"):
        inv_t_cols = cols("invitations")
        if "is_revoked" not in inv_t_cols:
            with op.batch_alter_table("invitations") as batch_op:
                batch_op.add_column(sa.Column("is_revoked", sa.Boolean(), nullable=False, server_default=sa.text("false")))

    # ── S1-04: invoices idempotency & loyalty tracking ──────────────────────
    if has_tbl("invoices"):
        inv_cols = cols("invoices")
        with op.batch_alter_table("invoices") as batch_op:
            if "idempotency_key" not in inv_cols:
                batch_op.add_column(sa.Column("idempotency_key", sa.String(128), nullable=True))
            if "points_earned" not in inv_cols:
                batch_op.add_column(sa.Column("points_earned", sa.Integer(), nullable=True))
            if "points_reversed" not in inv_cols:
                batch_op.add_column(sa.Column("points_reversed", sa.Integer(), nullable=True, server_default=sa.text("0")))

        if not is_offline:
            inspector = inspect(bind)
        inv_idxs = idxs("invoices")
        if "ix_invoices_idempotency_key" not in inv_idxs:
            op.create_index("ix_invoices_idempotency_key", "invoices", ["idempotency_key"], unique=False)

        if not is_offline:
            # Fail loudly without deleting data if duplicate non-null idempotency keys exist
            dup_inv = bind.execute(text(
                "SELECT salon_id, idempotency_key, COUNT(*) AS cnt "
                "FROM invoices WHERE idempotency_key IS NOT NULL "
                "GROUP BY salon_id, idempotency_key HAVING COUNT(*) > 1"
            )).fetchall()
            if dup_inv:
                raise RuntimeError(
                    f"Cannot apply uq_invoices_salon_idempotency: {len(dup_inv)} duplicate (salon_id, idempotency_key) groups found. Manual resolution required."
                )

        inv_uqs = uqs("invoices")
        if "uq_invoices_salon_idempotency" not in inv_uqs:
            with op.batch_alter_table("invoices") as batch_op:
                batch_op.create_unique_constraint("uq_invoices_salon_idempotency", ["salon_id", "idempotency_key"])

    # ── S1-04: payments provider_ref_id uniqueness ──────────────────────────
    if has_tbl("payments"):
        if not is_offline:
            dup_pay = bind.execute(text(
                "SELECT salon_id, provider_ref_id, COUNT(*) AS cnt "
                "FROM payments WHERE provider_ref_id IS NOT NULL "
                "GROUP BY salon_id, provider_ref_id HAVING COUNT(*) > 1"
            )).fetchall()
            if dup_pay:
                raise RuntimeError(
                    f"Cannot apply uq_payments_salon_ref: {len(dup_pay)} duplicate (salon_id, provider_ref_id) groups found. Manual resolution required."
                )

        pay_uqs = uqs("payments")
        if "uq_payments_salon_ref" not in pay_uqs:
            with op.batch_alter_table("payments") as batch_op:
                batch_op.create_unique_constraint("uq_payments_salon_ref", ["salon_id", "provider_ref_id"])

    # ── S1-04: wallet_transactions table ────────────────────────────────────
    if not has_new_tbl("wallet_transactions"):
        op.create_table(
            "wallet_transactions",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("customer_id", sa.String(64), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
            sa.Column("invoice_id", sa.String(64), nullable=True),
            sa.Column("txn_type", sa.String(32), nullable=False),
            sa.Column("amount", sa.Float(), nullable=False),
            sa.Column("balance_before", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("balance_after", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("idempotency_key", sa.String(128), nullable=True),
            sa.Column("performed_by_user_id", sa.String(64), nullable=True),
            sa.Column("performed_by_name", sa.String(128), server_default="System"),
            sa.Column("notes", sa.Text(), server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("salon_id", "idempotency_key", name="uq_wallet_txn_salon_idempotency"),
        )
        op.create_index("ix_wallet_transactions_salon_id", "wallet_transactions", ["salon_id"], unique=False)
        op.create_index("ix_wallet_transactions_customer_id", "wallet_transactions", ["customer_id"], unique=False)
        op.create_index("ix_wallet_transactions_invoice_id", "wallet_transactions", ["invoice_id"], unique=False)
        op.create_index("ix_wallet_transactions_idempotency_key", "wallet_transactions", ["idempotency_key"], unique=False)

    # ── S1-04: refunds table ────────────────────────────────────────────────
    if not has_new_tbl("refunds"):
        op.create_table(
            "refunds",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("invoice_id", sa.String(64), sa.ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False),
            sa.Column("amount", sa.Float(), nullable=False),
            sa.Column("reason", sa.Text(), server_default=""),
            sa.Column("restock_inventory", sa.Boolean(), server_default=sa.text("true")),
            sa.Column("restocked_items_json", sa.Text(), server_default="[]"),
            sa.Column("tender_breakdown_json", sa.Text(), server_default="{}"),
            sa.Column("idempotency_key", sa.String(128), nullable=True),
            sa.Column("performed_by_user_id", sa.String(64), nullable=True),
            sa.Column("performed_by_name", sa.String(128), server_default="Salon Manager"),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("salon_id", "idempotency_key", name="uq_refunds_salon_idempotency"),
        )
        op.create_index("ix_refunds_salon_id", "refunds", ["salon_id"], unique=False)
        op.create_index("ix_refunds_invoice_id", "refunds", ["invoice_id"], unique=False)
        op.create_index("ix_refunds_idempotency_key", "refunds", ["idempotency_key"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)

    # Never silently destroy financial history
    for tbl in ("wallet_transactions", "refunds"):
        if inspector.has_table(tbl):
            cnt = bind.execute(text(f"SELECT COUNT(*) FROM {tbl}")).scalar() or 0
            if cnt > 0:
                raise RuntimeError(
                    f"Refusing destructive downgrade: table '{tbl}' contains {cnt} financial records. Archive/export before downgrading."
                )

    if inspector.has_table("refunds"):
        op.drop_table("refunds")
    if inspector.has_table("wallet_transactions"):
        op.drop_table("wallet_transactions")

    if inspector.has_table("payments") and "uq_payments_salon_ref" in _uq_names(inspector, "payments"):
        with op.batch_alter_table("payments") as batch_op:
            batch_op.drop_constraint("uq_payments_salon_ref", type_="unique")

    if inspector.has_table("invoices"):
        if "uq_invoices_salon_idempotency" in _uq_names(inspector, "invoices"):
            with op.batch_alter_table("invoices") as batch_op:
                batch_op.drop_constraint("uq_invoices_salon_idempotency", type_="unique")
        if "ix_invoices_idempotency_key" in _index_names(inspector, "invoices"):
            op.drop_index("ix_invoices_idempotency_key", table_name="invoices")
        inv_cols = _col_names(inspector, "invoices")
        with op.batch_alter_table("invoices") as batch_op:
            for col in ("points_reversed", "points_earned", "idempotency_key"):
                if col in inv_cols:
                    batch_op.drop_column(col)

    if inspector.has_table("invitations") and "is_revoked" in _col_names(inspector, "invitations"):
        with op.batch_alter_table("invitations") as batch_op:
            batch_op.drop_column("is_revoked")

    if inspector.has_table("users"):
        u_cols = _col_names(inspector, "users")
        with op.batch_alter_table("users") as batch_op:
            for col in ("sessions_revoked_at", "token_version", "is_active"):
                if col in u_cols:
                    batch_op.drop_column(col)
