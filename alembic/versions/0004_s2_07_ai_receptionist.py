"""S2-07 AI Receptionist tables (settings, conversations, messages, action audits).

Revision ID: 0004_s2_07_ai_receptionist
Revises: 0003_s2_01_ai_foundation
Create Date: 2026-12-01 02:15:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision: str = "0004_s2_07_ai_receptionist"
down_revision: Union[str, Sequence[str], None] = "0003_s2_01_ai_foundation"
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

    if not has_tbl("ai_receptionist_settings"):
        op.create_table(
            "ai_receptionist_settings",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("salon_id", sa.String(length=64), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("webchat_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("whatsapp_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("handoff_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("auto_create_customer", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("welcome_message", sa.Text(), nullable=False),
            sa.Column("booking_policies", sa.Text(), nullable=False),
            sa.Column("faq_json", sa.Text(), nullable=False),
            sa.Column("handoff_notification_channel", sa.String(length=32), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["salon_id"], ["salons.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("salon_id"),
        )
    if not has_idx("ai_receptionist_settings", "ix_ai_receptionist_settings_salon_id"):
        op.create_index("ix_ai_receptionist_settings_salon_id", "ai_receptionist_settings", ["salon_id"], unique=True)

    if not has_tbl("ai_receptionist_conversations"):
        op.create_table(
            "ai_receptionist_conversations",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("salon_id", sa.String(length=64), nullable=False),
            sa.Column("branch_id", sa.String(length=64), nullable=True),
            sa.Column("channel", sa.String(length=24), nullable=False),
            sa.Column("channel_account_id", sa.String(length=128), nullable=False),
            sa.Column("external_user_id", sa.String(length=128), nullable=False),
            sa.Column("customer_id", sa.String(length=64), nullable=True),
            sa.Column("customer_name", sa.String(length=255), nullable=True),
            sa.Column("identity_verified", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("verified_method", sa.String(length=32), nullable=True),
            sa.Column("verified_at", sa.DateTime(), nullable=True),
            sa.Column("verification_expires_at", sa.DateTime(), nullable=True),
            sa.Column("verified_phone", sa.String(length=32), nullable=True),
            sa.Column("state", sa.String(length=48), nullable=False),
            sa.Column("booking_draft_json", sa.Text(), nullable=False),
            sa.Column("control_mode", sa.String(length=16), nullable=False),
            sa.Column("handoff_reason", sa.String(length=255), nullable=True),
            sa.Column("assigned_staff_id", sa.String(length=64), nullable=True),
            sa.Column("handoff_at", sa.DateTime(), nullable=True),
            sa.Column("unread_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("last_message_preview", sa.String(length=255), nullable=False),
            sa.Column("last_message_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["assigned_staff_id"], ["users.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["salon_id"], ["salons.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    for idx_name, cols in [
        ("ix_ai_receptionist_conversations_salon_id", ["salon_id"]),
        ("ix_ai_receptionist_conversations_branch_id", ["branch_id"]),
        ("ix_ai_receptionist_conversations_channel", ["channel"]),
        ("ix_ai_receptionist_conversations_external_user_id", ["external_user_id"]),
        ("ix_ai_receptionist_conversations_customer_id", ["customer_id"]),
        ("ix_ai_receptionist_conversations_assigned_staff_id", ["assigned_staff_id"]),
        ("ix_rcp_conv_salon_updated", ["salon_id", "updated_at"]),
        ("ix_rcp_conv_salon_channel_ext", ["salon_id", "channel", "external_user_id"]),
    ]:
        if not has_idx("ai_receptionist_conversations", idx_name):
            op.create_index(idx_name, "ai_receptionist_conversations", cols)

    if not has_tbl("ai_receptionist_messages"):
        op.create_table(
            "ai_receptionist_messages",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("conversation_id", sa.String(length=64), nullable=False),
            sa.Column("salon_id", sa.String(length=64), nullable=False),
            sa.Column("sender_type", sa.String(length=16), nullable=False),
            sa.Column("sender_id", sa.String(length=64), nullable=True),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("external_message_id", sa.String(length=160), nullable=True),
            sa.Column("metadata_json", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["conversation_id"], ["ai_receptionist_conversations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["salon_id"], ["salons.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("salon_id", "external_message_id", name="uq_rcp_msg_salon_ext"),
        )
    for idx_name, cols in [
        ("ix_ai_receptionist_messages_conversation_id", ["conversation_id"]),
        ("ix_ai_receptionist_messages_salon_id", ["salon_id"]),
        ("ix_ai_receptionist_messages_external_message_id", ["external_message_id"]),
        ("ix_rcp_msg_conv_created", ["conversation_id", "created_at"]),
    ]:
        if not has_idx("ai_receptionist_messages", idx_name):
            op.create_index(idx_name, "ai_receptionist_messages", cols)

    if not has_tbl("ai_receptionist_action_audits"):
        op.create_table(
            "ai_receptionist_action_audits",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("salon_id", sa.String(length=64), nullable=False),
            sa.Column("conversation_id", sa.String(length=64), nullable=False),
            sa.Column("action_type", sa.String(length=48), nullable=False),
            sa.Column("idempotency_key", sa.String(length=160), nullable=False),
            sa.Column("actor_type", sa.String(length=16), nullable=False),
            sa.Column("actor_id", sa.String(length=64), nullable=True),
            sa.Column("target_appointment_id", sa.String(length=64), nullable=True),
            sa.Column("status", sa.String(length=24), nullable=False),
            sa.Column("details_json", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["conversation_id"], ["ai_receptionist_conversations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["salon_id"], ["salons.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("idempotency_key"),
        )
    for idx_name, cols in [
        ("ix_ai_receptionist_action_audits_salon_id", ["salon_id"]),
        ("ix_ai_receptionist_action_audits_conversation_id", ["conversation_id"]),
        ("ix_ai_receptionist_action_audits_target_appointment_id", ["target_appointment_id"]),
        ("ix_rcp_act_salon_created", ["salon_id", "created_at"]),
    ]:
        if not has_idx("ai_receptionist_action_audits", idx_name):
            op.create_index(idx_name, "ai_receptionist_action_audits", cols)


def downgrade() -> None:
    op.drop_table("ai_receptionist_action_audits")
    op.drop_table("ai_receptionist_messages")
    op.drop_table("ai_receptionist_conversations")
    op.drop_table("ai_receptionist_settings")
