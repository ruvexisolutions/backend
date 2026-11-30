"""S2-08 AI Automated Marketing Campaigns tables.

Revision ID: 0005_s2_08_ai_marketing_campaigns
Revises: 0004_s2_07_ai_receptionist
Create Date: 2026-12-01 04:05:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision: str = "0005_s2_08_ai_marketing_campaigns"
down_revision: Union[str, Sequence[str], None] = "0004_s2_07_ai_receptionist"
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

    if not has_tbl("marketing_campaign_offers"):
        op.create_table(
            "marketing_campaign_offers",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("salon_id", sa.String(length=64), nullable=False),
            sa.Column("branch_id", sa.String(length=64), nullable=True),
            sa.Column("name", sa.String(length=160), nullable=False),
            sa.Column("offer_type", sa.String(length=32), nullable=False),
            sa.Column("discount_value", sa.Float(), nullable=False),
            sa.Column("applicable_service_ids_json", sa.Text(), nullable=False),
            sa.Column("valid_from", sa.DateTime(), nullable=True),
            sa.Column("valid_until", sa.DateTime(), nullable=True),
            sa.Column("usage_limit", sa.Integer(), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("approved_by_user_id", sa.String(length=64), nullable=True),
            sa.Column("approved_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["approved_by_user_id"], ["users.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["salon_id"], ["salons.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    for idx_name, cols in [
        ("ix_marketing_campaign_offers_salon_id", ["salon_id"]),
        ("ix_marketing_campaign_offers_branch_id", ["branch_id"]),
        ("ix_mkt_offer_salon_active", ["salon_id", "is_active"]),
    ]:
        if not has_idx("marketing_campaign_offers", idx_name):
            op.create_index(idx_name, "marketing_campaign_offers", cols)

    if not has_tbl("marketing_consent_records"):
        op.create_table(
            "marketing_consent_records",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("salon_id", sa.String(length=64), nullable=False),
            sa.Column("customer_id", sa.String(length=64), nullable=False),
            sa.Column("channel", sa.String(length=24), nullable=False),
            sa.Column("consent_category", sa.String(length=48), nullable=False),
            sa.Column("consent_status", sa.String(length=24), nullable=False),
            sa.Column("consent_source", sa.String(length=64), nullable=False),
            sa.Column("consent_scope", sa.String(length=128), nullable=False),
            sa.Column("evidence_ref", sa.String(length=255), nullable=True),
            sa.Column("consented_at", sa.DateTime(), nullable=True),
            sa.Column("withdrawn_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["salon_id"], ["salons.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("salon_id", "customer_id", "channel", "consent_category", name="uq_mkt_consent_cust_ch_cat"),
        )
    for idx_name, cols in [
        ("ix_marketing_consent_records_salon_id", ["salon_id"]),
        ("ix_marketing_consent_records_customer_id", ["customer_id"]),
        ("ix_mkt_consent_salon_status", ["salon_id", "consent_status"]),
    ]:
        if not has_idx("marketing_consent_records", idx_name):
            op.create_index(idx_name, "marketing_consent_records", cols)

    if not has_tbl("marketing_campaigns"):
        op.create_table(
            "marketing_campaigns",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("salon_id", sa.String(length=64), nullable=False),
            sa.Column("branch_id", sa.String(length=64), nullable=True),
            sa.Column("created_by_user_id", sa.String(length=64), nullable=True),
            sa.Column("name", sa.String(length=200), nullable=False),
            sa.Column("category", sa.String(length=48), nullable=False),
            sa.Column("objective", sa.Text(), nullable=False),
            sa.Column("channel", sa.String(length=24), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("audience_filter_json", sa.Text(), nullable=False),
            sa.Column("audience_summary_json", sa.Text(), nullable=False),
            sa.Column("title", sa.String(length=200), nullable=False),
            sa.Column("message_body", sa.Text(), nullable=False),
            sa.Column("cta_text", sa.String(length=120), nullable=False),
            sa.Column("language", sa.String(length=32), nullable=False),
            sa.Column("template_id", sa.String(length=64), nullable=True),
            sa.Column("template_params_json", sa.Text(), nullable=False),
            sa.Column("offer_id", sa.String(length=64), nullable=True),
            sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("approval_hash", sa.String(length=128), nullable=True),
            sa.Column("approved_by_user_id", sa.String(length=64), nullable=True),
            sa.Column("approved_at", sa.DateTime(), nullable=True),
            sa.Column("scheduled_at", sa.DateTime(), nullable=True),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("completed_at", sa.DateTime(), nullable=True),
            sa.Column("quiet_hours_start", sa.Integer(), nullable=False, server_default=sa.text("21")),
            sa.Column("quiet_hours_end", sa.Integer(), nullable=False, server_default=sa.text("9")),
            sa.Column("daily_cap_per_customer", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("weekly_cap_per_customer", sa.Integer(), nullable=False, server_default=sa.text("2")),
            sa.Column("monthly_cap_per_customer", sa.Integer(), nullable=False, server_default=sa.text("4")),
            sa.Column("min_interval_days", sa.Integer(), nullable=False, server_default=sa.text("3")),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["approved_by_user_id"], ["users.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["offer_id"], ["marketing_campaign_offers.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["salon_id"], ["salons.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["template_id"], ["whatsapp_templates.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
    for idx_name, cols in [
        ("ix_marketing_campaigns_salon_id", ["salon_id"]),
        ("ix_marketing_campaigns_branch_id", ["branch_id"]),
        ("ix_mkt_camp_salon_status", ["salon_id", "status"]),
        ("ix_mkt_camp_sched_status", ["status", "scheduled_at"]),
    ]:
        if not has_idx("marketing_campaigns", idx_name):
            op.create_index(idx_name, "marketing_campaigns", cols)

    if not has_tbl("marketing_campaign_recipients"):
        op.create_table(
            "marketing_campaign_recipients",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("campaign_id", sa.String(length=64), nullable=False),
            sa.Column("salon_id", sa.String(length=64), nullable=False),
            sa.Column("branch_id", sa.String(length=64), nullable=True),
            sa.Column("customer_id", sa.String(length=64), nullable=False),
            sa.Column("idempotency_key", sa.String(length=180), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("suppression_reason", sa.String(length=128), nullable=True),
            sa.Column("whatsapp_log_id", sa.String(length=64), nullable=True),
            sa.Column("meta_message_id", sa.String(length=128), nullable=True),
            sa.Column("failure_reason", sa.Text(), nullable=True),
            sa.Column("sent_at", sa.DateTime(), nullable=True),
            sa.Column("delivered_at", sa.DateTime(), nullable=True),
            sa.Column("read_at", sa.DateTime(), nullable=True),
            sa.Column("conversion_invoice_id", sa.String(length=64), nullable=True),
            sa.Column("attributed_revenue", sa.Float(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["campaign_id"], ["marketing_campaigns.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["salon_id"], ["salons.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["whatsapp_log_id"], ["whatsapp_message_logs.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("campaign_id", "customer_id", name="uq_mkt_rcp_camp_cust"),
            sa.UniqueConstraint("idempotency_key"),
        )
    for idx_name, cols in [
        ("ix_marketing_campaign_recipients_campaign_id", ["campaign_id"]),
        ("ix_marketing_campaign_recipients_salon_id", ["salon_id"]),
        ("ix_marketing_campaign_recipients_branch_id", ["branch_id"]),
        ("ix_marketing_campaign_recipients_customer_id", ["customer_id"]),
        ("ix_mkt_rcp_salon_cust_sent", ["salon_id", "customer_id", "sent_at"]),
        ("ix_mkt_rcp_meta_msg", ["meta_message_id"]),
    ]:
        if not has_idx("marketing_campaign_recipients", idx_name):
            op.create_index(idx_name, "marketing_campaign_recipients", cols)

    if not has_tbl("marketing_campaign_events"):
        op.create_table(
            "marketing_campaign_events",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("salon_id", sa.String(length=64), nullable=False),
            sa.Column("campaign_id", sa.String(length=64), nullable=True),
            sa.Column("customer_id", sa.String(length=64), nullable=True),
            sa.Column("actor_user_id", sa.String(length=64), nullable=True),
            sa.Column("event_type", sa.String(length=64), nullable=False),
            sa.Column("details_json", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["campaign_id"], ["marketing_campaigns.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["salon_id"], ["salons.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    for idx_name, cols in [
        ("ix_marketing_campaign_events_salon_id", ["salon_id"]),
        ("ix_marketing_campaign_events_campaign_id", ["campaign_id"]),
        ("ix_marketing_campaign_events_customer_id", ["customer_id"]),
        ("ix_mkt_evt_salon_created", ["salon_id", "created_at"]),
    ]:
        if not has_idx("marketing_campaign_events", idx_name):
            op.create_index(idx_name, "marketing_campaign_events", cols)


def downgrade() -> None:
    op.drop_table("marketing_campaign_events")
    op.drop_table("marketing_campaign_recipients")
    op.drop_table("marketing_campaigns")
    op.drop_table("marketing_consent_records")
    op.drop_table("marketing_campaign_offers")
