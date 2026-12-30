"""Create push notification tables (device tokens, feed rows, user preferences) with RLS.

Revision ID: 0015_push_notifications
Revises: 0014_customer_coupons
Create Date: 2026-12-31 03:45:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0015_push_notifications"
down_revision: Union[str, Sequence[str], None] = "0014_customer_coupons"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    dialect_name = "postgresql" if is_offline else bind.dialect.name
    inspector = None if is_offline else sa.inspect(bind)
    existing = set() if is_offline else set(inspector.get_table_names())

    if "user_device_tokens" not in existing:
        op.create_table(
            "user_device_tokens",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("branch_id", sa.String(64), nullable=True),
            sa.Column("role", sa.String(32), nullable=False, server_default="SALON_RECEPTIONIST"),
            sa.Column("platform", sa.String(16), nullable=False, server_default="android"),
            sa.Column("fcm_token", sa.String(512), nullable=False),
            sa.Column("device_label", sa.String(128), nullable=False, server_default=""),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("last_seen_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("fcm_token", name="uq_user_device_tokens_fcm_token"),
        )
        op.create_index("ix_user_device_tokens_user_id", "user_device_tokens", ["user_id"])
        op.create_index("ix_user_device_tokens_salon_id", "user_device_tokens", ["salon_id"])
        op.create_index("ix_user_device_tokens_branch_id", "user_device_tokens", ["branch_id"])
        op.create_index("ix_user_device_tokens_salon_active", "user_device_tokens", ["salon_id", "is_active"])
        op.create_index("ix_user_device_tokens_user_active", "user_device_tokens", ["user_id", "is_active"])

    if "notifications" not in existing:
        op.create_table(
            "notifications",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("branch_id", sa.String(64), nullable=True),
            sa.Column("target_user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
            sa.Column("target_roles_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("type", sa.String(48), nullable=False),
            sa.Column("title", sa.String(180), nullable=False),
            sa.Column("body", sa.Text(), nullable=False, server_default=""),
            sa.Column("data_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("dedupe_key", sa.String(160), nullable=True),
            sa.Column("read_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_notifications_salon_id", "notifications", ["salon_id"])
        op.create_index("ix_notifications_branch_id", "notifications", ["branch_id"])
        op.create_index("ix_notifications_target_user_id", "notifications", ["target_user_id"])
        op.create_index("ix_notifications_type", "notifications", ["type"])
        op.create_index("ix_notifications_salon_created", "notifications", ["salon_id", "created_at"])
        op.create_index("ix_notifications_salon_dedupe", "notifications", ["salon_id", "dedupe_key"])

    if "user_notification_preferences" not in existing:
        op.create_table(
            "user_notification_preferences",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("new_booking", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("low_stock", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("geofence_exit", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("ai_handoff", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("invoice_created", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("shift_reminder", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("user_id", name="uq_user_notification_prefs_user_id"),
        )
        op.create_index("ix_user_notification_preferences_user_id", "user_notification_preferences", ["user_id"])
        op.create_index("ix_user_notification_preferences_salon_id", "user_notification_preferences", ["salon_id"])

    if dialect_name == "postgresql":
        for tbl in ("user_device_tokens", "notifications", "user_notification_preferences"):
            op.execute(sa.text(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY"))


def downgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    inspector = None if is_offline else sa.inspect(bind)
    existing = set() if is_offline else set(inspector.get_table_names())
    for tbl in ("user_notification_preferences", "notifications", "user_device_tokens"):
        if is_offline or tbl in existing:
            op.drop_table(tbl)
