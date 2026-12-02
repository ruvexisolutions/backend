"""P4.7 Isolated Migration Dry-Run & Expected Alembic Head Verification Tests.

Classification: Local isolated SQLite substitute dry-run (not live PostgreSQL).
"""

from pathlib import Path
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.main import EXPECTED_ALEMBIC_HEAD


def _make_alembic_cfg(db_url: str) -> Config:
    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def test_expected_alembic_head_matches_script_directory():
    assert EXPECTED_ALEMBIC_HEAD == "0006_prr02b_trial_backfill"


def test_scenario_a_fresh_db_upgrade_to_head(tmp_path):
    db_path = tmp_path / "p4_7_fresh.db"
    db_url = f"sqlite:///{db_path}"
    cfg = _make_alembic_cfg(db_url)
    command.upgrade(cfg, "head")

    eng = create_engine(db_url)
    with eng.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert rev == "0006_prr02b_trial_backfill"
        tables = set(inspect(conn).get_table_names())
        for expected in (
            "salons",
            "users",
            "refunds",
            "wallet_transactions",
            "ai_audit_logs",
            "ai_usage_records",
            "ai_receptionist_settings",
            "marketing_campaigns",
        ):
            assert expected in tables
    eng.dispose()


def test_scenario_b_prod_like_substitute_stamp_0001_and_upgrade(tmp_path):
    """Simulate a 0001-equivalent database with legacy extra tables, stamp 0001, then upgrade 0002..0006."""
    db_path = tmp_path / "p4_7_prod_like.db"
    db_url = f"sqlite:///{db_path}"
    cfg = _make_alembic_cfg(db_url)

    # First run 0001 only to represent verified 0001 baseline tables, then drop alembic_version & add legacy tables
    command.upgrade(cfg, "0001_baseline_schema")
    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
        conn.execute(text("CREATE TABLE system_migrations (key VARCHAR(128) PRIMARY KEY)"))
        conn.execute(text("INSERT INTO system_migrations (key) VALUES ('fresh_launch_wipe_2026_11_28')"))
        conn.execute(text("CREATE TABLE inventory_items (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64))"))
        conn.execute(text("CREATE TABLE inventory_stock_ledger (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64))"))
        conn.execute(
            text(
                "INSERT INTO salons (id, name, slug, city, currency, subscription_status, trial_started_at) "
                "VALUES ('s_syn', 'Synthetic Salon', 'syn-salon', 'Mumbai', '₹', 'trial', '2026-12-01 00:00:00')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO salons (id, name, slug, city, currency, subscription_status) "
                "VALUES ('s_paid', 'Paid Salon', 'paid-salon', 'Delhi', '₹', 'active')"
            )
        )

    # Now stamp 0001_baseline_schema and upgrade 0002..0006
    command.stamp(cfg, "0001_baseline_schema")
    command.upgrade(cfg, "head")
    # Repeat upgrade head to confirm idempotency
    command.upgrade(cfg, "head")

    with eng.connect() as conn:
        rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert rev == "0006_prr02b_trial_backfill"
        tables = set(inspect(conn).get_table_names())
        # Legacy tables preserved
        assert "system_migrations" in tables
        assert "inventory_items" in tables
        assert "inventory_stock_ledger" in tables
        # Missing 0002..0005 tables created
        assert "refunds" in tables
        assert "wallet_transactions" in tables
        assert "ai_audit_logs" in tables
        assert "ai_receptionist_settings" in tables
        assert "marketing_campaigns" in tables
        # Synthetic salon trial_ends_at backfilled by 0006, active paid salon untouched
        trial_end = conn.execute(text("SELECT trial_ends_at FROM salons WHERE id = 's_syn'")).scalar()
        assert trial_end is not None
        paid_status = conn.execute(text("SELECT subscription_status FROM salons WHERE id = 's_paid'")).scalar()
        assert paid_status == "active"
    eng.dispose()
