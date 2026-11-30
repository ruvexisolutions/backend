"""S2-01 AI Foundation tables (ai_usage_records and ai_audit_logs).

Revision ID: 0003_s2_01_ai_foundation
Revises: 0002_s1_01_to_s1_04_integrity
Create Date: 2026-11-30
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision: str = "0003_s2_01_ai_foundation"
down_revision: Union[str, None] = "0002_s1_01_to_s1_04_integrity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    inspector = None if is_offline else inspect(bind)

    def has_tbl(name: str) -> bool:
        return False if is_offline else inspector.has_table(name)

    def has_idx(tbl: str, idx_name: str) -> bool:
        if is_offline:
            return False
        return any(i["name"] == idx_name for i in inspector.get_indexes(tbl))

    if not has_tbl("ai_usage_records"):
        op.create_table(
            "ai_usage_records",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("tenant_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("branch_id", sa.String(64), nullable=True),
            sa.Column("feature", sa.String(64), nullable=False),
            sa.Column("prompt_id", sa.String(64), nullable=False, server_default=""),
            sa.Column("prompt_version", sa.String(32), nullable=False, server_default=""),
            sa.Column("provider", sa.String(32), nullable=False, server_default=""),
            sa.Column("model", sa.String(128), nullable=False, server_default=""),
            sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("estimated_cost", sa.Float(), nullable=True),
            sa.Column("pricing_known", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("success", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("failure_category", sa.String(64), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        )

    usage_indexes = [
        ("ix_ai_usage_records_tenant_id", ["tenant_id"]),
        ("ix_ai_usage_records_user_id", ["user_id"]),
        ("ix_ai_usage_records_branch_id", ["branch_id"]),
        ("ix_ai_usage_records_feature", ["feature"]),
        ("ix_ai_usage_records_created_at", ["created_at"]),
        ("ix_ai_usage_tenant_created", ["tenant_id", "created_at"]),
        ("ix_ai_usage_tenant_user_created", ["tenant_id", "user_id", "created_at"]),
    ]
    for idx_name, cols in usage_indexes:
        if not has_idx("ai_usage_records", idx_name):
            op.create_index(idx_name, "ai_usage_records", cols, unique=False)

    if not has_tbl("ai_audit_logs"):
        op.create_table(
            "ai_audit_logs",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("tenant_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("feature", sa.String(64), nullable=True),
            sa.Column("event_type", sa.String(64), nullable=False),
            sa.Column("provider", sa.String(32), nullable=True),
            sa.Column("model", sa.String(128), nullable=True),
            sa.Column("outcome", sa.String(32), nullable=False),
            sa.Column("detail_code", sa.String(64), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        )

    audit_indexes = [
        ("ix_ai_audit_logs_tenant_id", ["tenant_id"]),
        ("ix_ai_audit_logs_user_id", ["user_id"]),
        ("ix_ai_audit_logs_event_type", ["event_type"]),
        ("ix_ai_audit_logs_created_at", ["created_at"]),
        ("ix_ai_audit_tenant_created", ["tenant_id", "created_at"]),
    ]
    for idx_name, cols in audit_indexes:
        if not has_idx("ai_audit_logs", idx_name):
            op.create_index(idx_name, "ai_audit_logs", cols, unique=False)


def downgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    inspector = None if is_offline else inspect(bind)

    if is_offline or inspector.has_table("ai_audit_logs"):
        op.drop_table("ai_audit_logs")
    if is_offline or inspector.has_table("ai_usage_records"):
        op.drop_table("ai_usage_records")
