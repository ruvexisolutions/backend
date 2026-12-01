"""PRR-02B Legacy null trial_ends_at backfill migration.

Revision ID: 0006_prr02b_trial_backfill
Revises: 0005_s2_08_ai_marketing
Create Date: 2026-12-01 17:40:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0006_prr02b_trial_backfill"
down_revision: Union[str, Sequence[str], None] = "0005_s2_08_ai_marketing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    dialect_name = "postgresql" if is_offline else bind.dialect.name

    # 1. Backfill trial_ends_at = trial_started_at + 7 days for legacy trial rows with valid start
    if dialect_name == "postgresql":
        op.execute(
            sa.text(
                """
                UPDATE salons
                SET trial_ends_at = trial_started_at + INTERVAL '7 days'
                WHERE LOWER(COALESCE(subscription_status, '')) = 'trial'
                  AND trial_ends_at IS NULL
                  AND trial_started_at IS NOT NULL
                """
            )
        )
    else:
        op.execute(
            sa.text(
                """
                UPDATE salons
                SET trial_ends_at = datetime(trial_started_at, '+7 days')
                WHERE LOWER(COALESCE(subscription_status, '')) = 'trial'
                  AND trial_ends_at IS NULL
                  AND trial_started_at IS NOT NULL
                """
            )
        )

    # 2. Fail closed: legacy trial rows missing both trial_started_at and trial_ends_at are marked expired
    op.execute(
        sa.text(
            """
            UPDATE salons
            SET subscription_status = 'expired'
            WHERE LOWER(COALESCE(subscription_status, '')) = 'trial'
              AND trial_ends_at IS NULL
              AND trial_started_at IS NULL
            """
        )
    )


def downgrade() -> None:
    # Data backfill is non-destructive and preserved on downgrade.
    pass
