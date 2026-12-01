"""Tests for production schema reconciliation migration (0007) and startup/readiness hardening."""

import asyncio
import os
from pathlib import Path
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, text

from app.core.database import Base
import app.core.models  # noqa: F401
from app.main import EXPECTED_ALEMBIC_HEAD, app, check_schema_compatibility
from app.services.whatsapp.scheduler import WhatsAppScheduler


BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _alembic_cfg(db_url: str) -> Config:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url.replace("%", "%%"))
    return cfg


def test_expected_alembic_head_matches_script_directory():
    cfg = _alembic_cfg("sqlite:///:memory:")
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert heads == [EXPECTED_ALEMBIC_HEAD]
    assert EXPECTED_ALEMBIC_HEAD == "0007_reconcile_legacy_schema"


def test_legacy_schema_reconciliation_preserves_data_and_is_idempotent(tmp_path):
    db_file = tmp_path / "legacy_prod_sim.db"
    db_url = f"sqlite:///{db_file}"
    eng = create_engine(db_url, connect_args={"check_same_thread": False})

    # Simulate legacy production schema initialized without Alembic:
    # - users missing is_active, token_version, sessions_revoked_at
    # - salons, invoices, payments populated with existing business records
    # - missing ai_usage_records, ai_audit_logs, marketing_* tables, alembic_version
    with eng.begin() as conn:
        conn.execute(text(
            "CREATE TABLE salons (id VARCHAR(64) PRIMARY KEY, name VARCHAR(255) NOT NULL, "
            "slug VARCHAR(128) NOT NULL, subscription_status VARCHAR(32) DEFAULT 'trial', "
            "trial_started_at DATETIME, trial_ends_at DATETIME)"
        ))
        conn.execute(text(
            "CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "name VARCHAR(255), email VARCHAR(255), password_hash VARCHAR(255), role VARCHAR(32))"
        ))
        conn.execute(text(
            "CREATE TABLE invitations (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "email VARCHAR(255), role VARCHAR(32), token_hash VARCHAR(255))"
        ))
        conn.execute(text(
            "CREATE TABLE customers (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "name VARCHAR(255), phone VARCHAR(32))"
        ))
        conn.execute(text(
            "CREATE TABLE invoices (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "invoice_number VARCHAR(64), grand_total FLOAT DEFAULT 0.0)"
        ))
        conn.execute(text(
            "CREATE TABLE payments (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "invoice_id VARCHAR(64), provider_ref_id VARCHAR(128), amount FLOAT DEFAULT 0.0)"
        ))
        conn.execute(text("INSERT INTO salons (id, name, slug, subscription_status) VALUES ('sln_leg_1', 'Legacy Salon', 'legacy-salon', 'active')"))
        conn.execute(text("INSERT INTO users (id, salon_id, name, email, role) VALUES ('usr_leg_1', 'sln_leg_1', 'Owner', 'owner@legacy.test', 'owner')"))
        conn.execute(text("INSERT INTO invoices (id, salon_id, invoice_number, grand_total) VALUES ('inv_leg_1', 'sln_leg_1', 'INV-001', 500.0)"))
        conn.execute(text("INSERT INTO payments (id, salon_id, invoice_id, provider_ref_id, amount) VALUES ('pay_leg_1', 'sln_leg_1', 'inv_leg_1', 'ref_1', 500.0)"))

    cfg = _alembic_cfg(db_url)
    command.upgrade(cfg, "head")
    # Re-running upgrade head must be a safe idempotent no-op
    command.upgrade(cfg, "head")

    insp = inspect(eng)
    for tbl in ("alembic_version", "users", "ai_usage_records", "ai_audit_logs", "marketing_campaigns", "marketing_campaign_offers"):
        assert insp.has_table(tbl), f"Missing table {tbl}"

    user_cols = {c["name"] for c in insp.get_columns("users")}
    assert {"is_active", "token_version", "sessions_revoked_at"}.issubset(user_cols)

    with eng.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == EXPECTED_ALEMBIC_HEAD
        assert conn.execute(text("SELECT name FROM salons WHERE id='sln_leg_1'")).scalar() == "Legacy Salon"
        assert conn.execute(text("SELECT email FROM users WHERE id='usr_leg_1'")).scalar() == "owner@legacy.test"
        assert conn.execute(text("SELECT is_active FROM users WHERE id='usr_leg_1'")).scalar() in (1, True)
        assert conn.execute(text("SELECT grand_total FROM invoices WHERE id='inv_leg_1'")).scalar() == 500.0
        assert conn.execute(text("SELECT provider_ref_id FROM payments WHERE id='pay_leg_1'")).scalar() == "ref_1"
    eng.dispose()


def test_duplicate_financial_identifiers_fail_loudly_without_deleting_data(tmp_path):
    db_file = tmp_path / "dup_fin.db"
    db_url = f"sqlite:///{db_file}"
    eng = create_engine(db_url, connect_args={"check_same_thread": False})

    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE salons (id VARCHAR(64) PRIMARY KEY, name VARCHAR(255), slug VARCHAR(128))"))
        conn.execute(text(
            "CREATE TABLE invoices (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, idempotency_key VARCHAR(128))"
        ))
        conn.execute(text("INSERT INTO salons (id, name, slug) VALUES ('sln_1', 'S1', 's1')"))
        conn.execute(text("INSERT INTO invoices (id, salon_id, idempotency_key) VALUES ('inv_1', 'sln_1', 'dup_k')"))
        conn.execute(text("INSERT INTO invoices (id, salon_id, idempotency_key) VALUES ('inv_2', 'sln_1', 'dup_k')"))

    cfg = _alembic_cfg(db_url)
    with pytest.raises(RuntimeError, match="uq_invoices_salon_idempotency"):
        command.upgrade(cfg, "head")

    # Records remain untouched
    with eng.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM invoices")).scalar() == 2
    eng.dispose()


def test_readiness_and_scheduler_report_degraded_when_schema_incompatible(tmp_path, monkeypatch):
    db_file = tmp_path / "incompat.db"
    db_url = f"sqlite:///{db_file}"
    incompat_engine = create_engine(db_url, connect_args={"check_same_thread": False})
    with incompat_engine.begin() as conn:
        conn.execute(text("CREATE TABLE salons (id VARCHAR(64) PRIMARY KEY, slug VARCHAR(128))"))
        conn.execute(text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64))"))

    monkeypatch.setenv("ENVIRONMENT", "production")
    with patch("app.main.engine", incompat_engine), patch("app.core.database.engine", incompat_engine):
        diag = check_schema_compatibility()
        assert diag["db_connected"] is True
        assert diag["schema_compatible"] is False
        assert "marketing_campaigns" in diag["missing_tables"]
        assert "is_active" in diag["missing_columns"]["users"]

        with TestClient(app) as c:
            h = c.get("/health")
            assert h.status_code == 200
            assert h.json()["status"] == "degraded"
            assert h.json()["database"]["schema_compatible"] is False

            r = c.get("/health/ready")
            assert r.status_code == 503
            assert r.json()["ready"] is False

            biz = c.get("/api/v1/public/salons")
            assert biz.status_code == 503

        # Scheduler handles missing marketing_campaigns gracefully without crashing
        from sqlalchemy.orm import sessionmaker
        Sess = sessionmaker(bind=incompat_engine)
        s = Sess()
        try:
            sched = WhatsAppScheduler()
            res = asyncio.run(sched.dispatch_due_marketing_campaigns(s))
            assert res == 0
        finally:
            s.close()
    incompat_engine.dispose()


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL not set — skipping live PostgreSQL reconciliation test",
)
def test_live_postgresql_fresh_and_reconciliation_migration():
    pg_url = os.environ["TEST_POSTGRES_URL"]
    cfg = _alembic_cfg(pg_url)
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")
    eng = create_engine(pg_url)
    with eng.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == EXPECTED_ALEMBIC_HEAD
    eng.dispose()
