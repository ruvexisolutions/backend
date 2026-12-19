"""Add membership plans, customer memberships, loyalty card config/ledger, invoice edit audit, and staff payroll/attendance.

Revision ID: 0010_enterprise_billing_membership_loyalty_payroll
Revises: 0009_billing_mode_and_salon_staff
Create Date: 2026-12-18 17:20:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0010_enterprise_billing_membership_loyalty_payroll"
down_revision: Union[str, Sequence[str], None] = "0009_billing_mode_and_salon_staff"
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

    # 1. Extend customers
    if is_offline or "customers" in tables:
        c_cols = [] if is_offline else [c["name"] for c in inspector.get_columns("customers")]
        _add_col_if_missing(dialect_name, is_offline, c_cols, "customers", "loyalty_card_number", "VARCHAR(32)")
        _add_col_if_missing(dialect_name, is_offline, c_cols, "customers", "loyalty_stamps", "INTEGER DEFAULT 0")
        _add_col_if_missing(dialect_name, is_offline, c_cols, "customers", "loyalty_lifetime_points", "INTEGER DEFAULT 0")
        _add_col_if_missing(dialect_name, is_offline, c_cols, "customers", "membership_plan_id", "VARCHAR(64) DEFAULT ''")
        _add_col_if_missing(dialect_name, is_offline, c_cols, "customers", "membership_expires_at", dt_type)
        if dialect_name in ("postgresql", "sqlite"):
            op.execute(sa.text("CREATE UNIQUE INDEX IF NOT EXISTS ix_customers_loyalty_card_number ON customers (loyalty_card_number)"))

    # 2. Extend staff
    if is_offline or "staff" in tables:
        s_cols = [] if is_offline else [c["name"] for c in inspector.get_columns("staff")]
        _add_col_if_missing(dialect_name, is_offline, s_cols, "staff", "base_salary", "FLOAT DEFAULT 0.0")
        _add_col_if_missing(dialect_name, is_offline, s_cols, "staff", "salary_type", "VARCHAR(32) DEFAULT 'commission_only'")
        _add_col_if_missing(dialect_name, is_offline, s_cols, "staff", "pay_cycle", "VARCHAR(32) DEFAULT 'monthly'")
        _add_col_if_missing(dialect_name, is_offline, s_cols, "staff", "payout_upi", "VARCHAR(128) DEFAULT ''")

    # 3. Extend invoices
    if is_offline or "invoices" in tables:
        i_cols = [] if is_offline else [c["name"] for c in inspector.get_columns("invoices")]
        _add_col_if_missing(dialect_name, is_offline, i_cols, "invoices", "membership_discount_percent", "FLOAT DEFAULT 0.0")
        _add_col_if_missing(dialect_name, is_offline, i_cols, "invoices", "membership_discount_amount", "FLOAT DEFAULT 0.0")
        _add_col_if_missing(dialect_name, is_offline, i_cols, "invoices", "membership_tier_snapshot", "VARCHAR(64) DEFAULT ''")
        _add_col_if_missing(dialect_name, is_offline, i_cols, "invoices", "edited_at", dt_type)
        _add_col_if_missing(dialect_name, is_offline, i_cols, "invoices", "edited_by_user_id", "VARCHAR(64)")
        _add_col_if_missing(dialect_name, is_offline, i_cols, "invoices", "edited_by_name", "VARCHAR(128)")
        _add_col_if_missing(dialect_name, is_offline, i_cols, "invoices", "edit_history_json", "TEXT DEFAULT '[]'")

    # 4. New tables
    if is_offline or "membership_plans" not in tables:
        op.create_table(
            "membership_plans",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("branch_id", sa.String(64), server_default=""),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("tier_code", sa.String(64), nullable=False, server_default="Gold Member"),
            sa.Column("description", sa.Text, server_default=""),
            sa.Column("price", sa.Float, nullable=False, server_default="0.0"),
            sa.Column("duration_days", sa.Integer, nullable=False, server_default="365"),
            sa.Column("discount_percent", sa.Float, nullable=False, server_default="10.0"),
            sa.Column("points_multiplier", sa.Float, nullable=False, server_default="1.0"),
            sa.Column("perks_json", sa.Text, server_default="[]"),
            sa.Column("all_branches", sa.Boolean, nullable=False, server_default=sa.text(bool_true)),
            sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text(bool_true)),
            sa.Column("created_at", sa.DateTime, nullable=False),
        )
        op.create_index("ix_membership_plans_salon_id", "membership_plans", ["salon_id"])

    if is_offline or "customer_memberships" not in tables:
        op.create_table(
            "customer_memberships",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("branch_id", sa.String(64), server_default=""),
            sa.Column("customer_id", sa.String(64), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
            sa.Column("plan_id", sa.String(64), sa.ForeignKey("membership_plans.id", ondelete="SET NULL"), nullable=True),
            sa.Column("plan_name", sa.String(128), nullable=False),
            sa.Column("tier_code", sa.String(64), nullable=False, server_default="Gold Member"),
            sa.Column("discount_percent", sa.Float, nullable=False, server_default="10.0"),
            sa.Column("points_multiplier", sa.Float, nullable=False, server_default="1.0"),
            sa.Column("status", sa.String(32), nullable=False, server_default="active"),
            sa.Column("starts_at", sa.DateTime, nullable=False),
            sa.Column("expires_at", sa.DateTime, nullable=True),
            sa.Column("amount_paid", sa.Float, nullable=False, server_default="0.0"),
            sa.Column("payment_method", sa.String(32), server_default="UPI"),
            sa.Column("invoice_id", sa.String(64), nullable=True),
            sa.Column("notes", sa.Text, server_default=""),
            sa.Column("created_by_user_id", sa.String(64), nullable=True),
            sa.Column("created_by_name", sa.String(128), nullable=True),
            sa.Column("created_at", sa.DateTime, nullable=False),
        )
        op.create_index("ix_cmem_salon_cust", "customer_memberships", ["salon_id", "customer_id"])

    if is_offline or "loyalty_configs" not in tables:
        op.create_table(
            "loyalty_configs",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, unique=True),
            sa.Column("is_enabled", sa.Boolean, nullable=False, server_default=sa.text(bool_true)),
            sa.Column("card_title", sa.String(128), nullable=False, server_default="Privilege Loyalty Card"),
            sa.Column("earn_rate_percent", sa.Float, nullable=False, server_default="5.0"),
            sa.Column("point_value_inr", sa.Float, nullable=False, server_default="1.0"),
            sa.Column("min_redeem_points", sa.Integer, nullable=False, server_default="100"),
            sa.Column("max_redeem_percent", sa.Float, nullable=False, server_default="50.0"),
            sa.Column("stamp_target", sa.Integer, nullable=False, server_default="10"),
            sa.Column("stamp_reward_title", sa.String(160), nullable=False, server_default="Complimentary Signature Service"),
            sa.Column("welcome_bonus_points", sa.Integer, nullable=False, server_default="50"),
            sa.Column("updated_at", sa.DateTime, nullable=False),
        )
        op.create_index("ix_loyalty_configs_salon_id", "loyalty_configs", ["salon_id"], unique=True)

    if is_offline or "loyalty_transactions" not in tables:
        op.create_table(
            "loyalty_transactions",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("branch_id", sa.String(64), server_default=""),
            sa.Column("customer_id", sa.String(64), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
            sa.Column("invoice_id", sa.String(64), nullable=True),
            sa.Column("txn_type", sa.String(32), nullable=False),
            sa.Column("points_delta", sa.Integer, nullable=False, server_default="0"),
            sa.Column("stamps_delta", sa.Integer, nullable=False, server_default="0"),
            sa.Column("balance_after", sa.Integer, nullable=False, server_default="0"),
            sa.Column("description", sa.String(255), server_default=""),
            sa.Column("performed_by_user_id", sa.String(64), nullable=True),
            sa.Column("performed_by_name", sa.String(128), server_default="POS System"),
            sa.Column("created_at", sa.DateTime, nullable=False),
        )
        op.create_index("ix_ltx_salon_cust_created", "loyalty_transactions", ["salon_id", "customer_id", "created_at"])

    if is_offline or "staff_attendance_logs" not in tables:
        op.create_table(
            "staff_attendance_logs",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("branch_id", sa.String(64), server_default=""),
            sa.Column("staff_id", sa.String(64), sa.ForeignKey("staff.id", ondelete="CASCADE"), nullable=False),
            sa.Column("staff_name", sa.String(128), nullable=False),
            sa.Column("work_date", sa.String(16), nullable=False),
            sa.Column("status", sa.String(24), nullable=False, server_default="present"),
            sa.Column("clock_in_at", sa.String(32), server_default=""),
            sa.Column("clock_out_at", sa.String(32), server_default=""),
            sa.Column("hours_worked", sa.Float, server_default="0.0"),
            sa.Column("notes", sa.Text, server_default=""),
            sa.Column("marked_by_user_id", sa.String(64), nullable=True),
            sa.Column("created_at", sa.DateTime, nullable=False),
            sa.UniqueConstraint("salon_id", "staff_id", "work_date", name="uq_staff_attendance_day"),
        )
        op.create_index("ix_att_salon_date", "staff_attendance_logs", ["salon_id", "work_date"])

    if is_offline or "staff_payouts" not in tables:
        op.create_table(
            "staff_payouts",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("branch_id", sa.String(64), server_default=""),
            sa.Column("staff_id", sa.String(64), sa.ForeignKey("staff.id", ondelete="CASCADE"), nullable=False),
            sa.Column("staff_name", sa.String(128), nullable=False),
            sa.Column("period_month", sa.String(16), nullable=False),
            sa.Column("period_start", sa.String(16), nullable=False),
            sa.Column("period_end", sa.String(16), nullable=False),
            sa.Column("days_worked", sa.Float, server_default="0.0"),
            sa.Column("base_salary_amount", sa.Float, server_default="0.0"),
            sa.Column("sales_revenue", sa.Float, server_default="0.0"),
            sa.Column("commission_rate", sa.Float, server_default="0.0"),
            sa.Column("commission_amount", sa.Float, server_default="0.0"),
            sa.Column("tips_amount", sa.Float, server_default="0.0"),
            sa.Column("bonus_amount", sa.Float, server_default="0.0"),
            sa.Column("deduction_amount", sa.Float, server_default="0.0"),
            sa.Column("advance_amount", sa.Float, server_default="0.0"),
            sa.Column("net_payable", sa.Float, server_default="0.0"),
            sa.Column("paid_amount", sa.Float, server_default="0.0"),
            sa.Column("status", sa.String(24), nullable=False, server_default="paid"),
            sa.Column("payment_method", sa.String(32), server_default="Bank Transfer"),
            sa.Column("payment_reference", sa.String(128), server_default=""),
            sa.Column("paid_at", sa.DateTime, nullable=True),
            sa.Column("expense_id", sa.String(64), nullable=True),
            sa.Column("notes", sa.Text, server_default=""),
            sa.Column("created_by_user_id", sa.String(64), nullable=True),
            sa.Column("created_by_name", sa.String(128), server_default="Salon Manager"),
            sa.Column("created_at", sa.DateTime, nullable=False),
        )
        op.create_index("ix_payr_salon_month", "staff_payouts", ["salon_id", "period_month"])


def downgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    inspector = None if is_offline else sa.inspect(bind)
    tables = [] if is_offline else inspector.get_table_names()

    for tbl in (
        "staff_payouts",
        "staff_attendance_logs",
        "loyalty_transactions",
        "loyalty_configs",
        "customer_memberships",
        "membership_plans",
    ):
        if is_offline or tbl in tables:
            op.drop_table(tbl)

    if is_offline or "invoices" in tables:
        inv_cols = [] if is_offline else [c["name"] for c in inspector.get_columns("invoices")]
        drop_inv = [
            col for col in (
                "edit_history_json",
                "edited_by_name",
                "edited_by_user_id",
                "edited_at",
                "membership_tier_snapshot",
                "membership_discount_amount",
                "membership_discount_percent",
            )
            if is_offline or col in inv_cols
        ]
        if drop_inv:
            with op.batch_alter_table("invoices") as batch_op:
                for col in drop_inv:
                    batch_op.drop_column(col)

    if is_offline or "staff" in tables:
        st_cols = [] if is_offline else [c["name"] for c in inspector.get_columns("staff")]
        drop_st = [
            col for col in ("payout_upi", "pay_cycle", "salary_type", "base_salary")
            if is_offline or col in st_cols
        ]
        if drop_st:
            with op.batch_alter_table("staff") as batch_op:
                for col in drop_st:
                    batch_op.drop_column(col)

    if is_offline or "customers" in tables:
        if not is_offline:
            op.execute(sa.text("DROP INDEX IF EXISTS ix_customers_loyalty_card_number"))
        c_cols = [] if is_offline else [c["name"] for c in inspector.get_columns("customers")]
        drop_c = [
            col for col in (
                "membership_expires_at",
                "membership_plan_id",
                "loyalty_lifetime_points",
                "loyalty_stamps",
                "loyalty_card_number",
            )
            if is_offline or col in c_cols
        ]
        if drop_c:
            with op.batch_alter_table("customers") as batch_op:
                for col in drop_c:
                    batch_op.drop_column(col)
