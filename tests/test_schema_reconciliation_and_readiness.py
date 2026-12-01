"""Tests for production schema reconciliation migration (0007 V3) and startup/readiness hardening."""

import asyncio
import os
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, inspect, text

from app.core.database import Base
import app.core.models  # noqa: F401
from app.core.schema_audit import inspect_orm_vs_db
from app.main import EXPECTED_ALEMBIC_HEAD, app, check_schema_compatibility
from app.services.whatsapp.scheduler import WhatsAppScheduler


BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _alembic_cfg(db_url: str) -> Config:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url.replace("%", "%%"))
    return cfg


def _assert_isolated_test_postgres_url(pg_url: str) -> None:
    parsed = urlparse(pg_url.replace("postgresql+psycopg2://", "postgresql://"))
    host = (parsed.hostname or "").strip().lower()
    if host not in ("localhost", "127.0.0.1", "postgres", "::1") or "supabase" in pg_url.lower() or "railway" in pg_url.lower():
        raise RuntimeError(
            f"Refusing to run destructive PostgreSQL migration tests against non-isolated host '{host}'."
        )


def test_expected_alembic_head_matches_script_directory():
    cfg = _alembic_cfg("sqlite:///:memory:")
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert heads == [EXPECTED_ALEMBIC_HEAD]
    assert EXPECTED_ALEMBIC_HEAD == "0007_reconcile_legacy_schema"


def test_offline_mode_raises_explicit_diagnostic(tmp_path):
    db_file = tmp_path / "offline_check.db"
    cfg = _alembic_cfg(f"sqlite:///{db_file}")
    with pytest.raises(RuntimeError, match="requires live database introspection"):
        command.upgrade(cfg, "0006_prr02b_trial_backfill:head", sql=True)


def test_fresh_database_migration_and_full_orm_parity(tmp_path):
    db_file = tmp_path / "fresh_parity.db"
    db_url = f"sqlite:///{db_file}"
    cfg = _alembic_cfg(db_url)
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")

    eng = create_engine(db_url, connect_args={"check_same_thread": False})
    with patch("app.main.engine", eng):
        diag = check_schema_compatibility()
        assert diag["db_connected"] is True
        assert diag["schema_compatible"] is True
        assert diag["missing_tables"] == []
        assert diag["missing_columns"] == {}
        assert diag["type_mismatches"] == {}
        assert diag["nullability_mismatches"] == {}
        assert diag["default_mismatches"] == {}
        assert diag["primary_key_mismatches"] == {}
        assert diag["missing_foreign_keys"] == {}
        assert diag["foreign_key_mismatches"] == {}
        assert diag["missing_unique_constraints"] == {}
        assert diag["missing_indexes"] == {}
        assert diag["index_mismatches"] == {}
    eng.dispose()


def test_legacy_schema_reconciliation_preserves_data_and_is_idempotent(tmp_path):
    db_file = tmp_path / "legacy_prod_sim.db"
    db_url = f"sqlite:///{db_file}"
    cfg = _alembic_cfg(db_url)

    # Initialize pre-S1 baseline schema (0001) and drop alembic_version to simulate legacy DB
    command.upgrade(cfg, "0001_baseline_schema")
    eng = create_engine(db_url, connect_args={"check_same_thread": False})
    with eng.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
        conn.execute(text("INSERT INTO salons (id, name, slug, subscription_status) VALUES ('sln_leg_1', 'Legacy Salon', 'legacy-salon', 'active')"))
        conn.execute(text("INSERT INTO users (id, salon_id, name, email, role) VALUES ('usr_leg_1', 'sln_leg_1', 'Owner', 'owner@legacy.test', 'owner')"))
        conn.execute(text("INSERT INTO invoices (id, salon_id, invoice_number, customer_name, grand_total) VALUES ('inv_leg_1', 'sln_leg_1', 'INV-001', 'Walk-in', 500.0)"))
        conn.execute(text("INSERT INTO payments (id, salon_id, invoice_id, provider_ref_id, amount) VALUES ('pay_leg_1', 'sln_leg_1', 'inv_leg_1', 'ref_1', 500.0)"))

    command.upgrade(cfg, "head")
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

    with eng.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM invoices")).scalar() == 2
    eng.dispose()


def test_readiness_and_scheduler_report_degraded_and_recover_after_migration(tmp_path, monkeypatch):
    db_file = tmp_path / "incompat.db"
    db_url = f"sqlite:///{db_file}"
    incompat_engine = create_engine(db_url, connect_args={"check_same_thread": False})
    with incompat_engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE salons (id VARCHAR(64) PRIMARY KEY NOT NULL, name VARCHAR(255) NOT NULL DEFAULT '', "
            "slug VARCHAR(128), subscription_status VARCHAR(32) DEFAULT 'trial', "
            "trial_started_at DATETIME, trial_ends_at DATETIME)"
        ))
        conn.execute(text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY NOT NULL, salon_id VARCHAR(64) NOT NULL REFERENCES salons(id) ON DELETE CASCADE)"))

    monkeypatch.setenv("ENVIRONMENT", "production")
    with patch("app.main.engine", incompat_engine), patch("app.core.database.engine", incompat_engine):
        diag = check_schema_compatibility()
        assert diag["db_connected"] is True
        assert diag["schema_compatible"] is False
        assert diag["migration_version_mismatch"] is True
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

        from sqlalchemy.orm import sessionmaker
        Sess = sessionmaker(bind=incompat_engine)
        s = Sess()
        try:
            sched = WhatsAppScheduler()
            res = asyncio.run(sched.dispatch_due_marketing_campaigns(s))
            assert res == 0
        finally:
            s.close()

    # Migration version mismatch alone must still fail closed in production
    command.upgrade(_alembic_cfg(db_url), "head")
    with incompat_engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = '0006_prr02b_trial_backfill'"))
    with patch("app.main.engine", incompat_engine), patch("app.core.database.engine", incompat_engine):
        with TestClient(app) as c:
            assert c.get("/health/ready").status_code == 503
            assert c.get("/api/v1/public/salons").status_code == 503

    # Restoring head recovers readiness (200)
    with incompat_engine.begin() as conn:
        conn.execute(text(f"UPDATE alembic_version SET version_num = '{EXPECTED_ALEMBIC_HEAD}'"))
    with patch("app.main.engine", incompat_engine), patch("app.core.database.engine", incompat_engine):
        with TestClient(app) as c:
            h_after = c.get("/health").json()
            assert h_after["status"] == "healthy", f"Unexpected degraded health: {h_after['database']}"
            assert c.get("/health/ready").status_code == 200
    incompat_engine.dispose()


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL not set — skipping live PostgreSQL V3 reconciliation suite",
)
def test_live_postgresql_v3_all_scenarios():
    """Exercises all V3 PostgreSQL scenarios against an isolated PostgreSQL 17 instance."""
    pg_url = os.environ["TEST_POSTGRES_URL"]
    _assert_isolated_test_postgres_url(pg_url)
    eng = create_engine(pg_url)
    cfg = _alembic_cfg(pg_url)

    def _reset_public():
        with eng.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))

    # 1. Fresh DB + repeated execution + full ORM parity
    _reset_public()
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")
    with patch("app.main.engine", eng):
        diag = check_schema_compatibility()
        assert diag["schema_compatible"] is True, f"Fresh PG parity failed: {diag}"
        assert diag["migration_version_mismatch"] is False

    # 2. Legacy DB with wrong ON DELETE, partial unique index, wrong index columns,
    # missing/incorrect server defaults, interrupted migration (0003 -> head), data preservation
    _reset_public()
    with eng.begin() as conn:
        conn.execute(text(
            "CREATE TABLE salons (id VARCHAR(64) PRIMARY KEY, name VARCHAR(255) NOT NULL, "
            "slug VARCHAR(32), subscription_status VARCHAR(32) DEFAULT 'active', "
            "trial_started_at TIMESTAMP, trial_ends_at TIMESTAMP)"
        ))
        conn.execute(text(
            "CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL REFERENCES salons(id), "
            "name VARCHAR(128), email VARCHAR(128), password_hash VARCHAR(255), role VARCHAR(32))"
        ))
        conn.execute(text(
            "CREATE TABLE invitations (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "email VARCHAR(128), role VARCHAR(32), token_hash VARCHAR(255))"
        ))
        conn.execute(text(
            "CREATE TABLE customers (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "name VARCHAR(128), phone VARCHAR(32))"
        ))
        conn.execute(text(
            "CREATE TABLE invoices (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "customer_name VARCHAR(128) NOT NULL, invoice_number VARCHAR(64), idempotency_key VARCHAR(128), grand_total DOUBLE PRECISION DEFAULT 0.0)"
        ))
        # Partial unique index must NOT satisfy full UniqueConstraint uq_invoices_salon_idempotency
        conn.execute(text(
            "CREATE UNIQUE INDEX uq_invoices_partial ON invoices (salon_id, idempotency_key) WHERE idempotency_key IS NOT NULL"
        ))
        # Existing index with expected name but WRONG columns
        conn.execute(text("CREATE INDEX ix_invoices_idempotency_key ON invoices (salon_id)"))
        conn.execute(text(
            "CREATE TABLE payments (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "invoice_id VARCHAR(64), provider_ref_id VARCHAR(128), amount DOUBLE PRECISION DEFAULT 0.0)"
        ))
        conn.execute(text("INSERT INTO salons (id, name, slug, subscription_status) VALUES ('sln_pg_1', 'PG Salon', 'pg-salon', 'active')"))
        conn.execute(text("INSERT INTO users (id, salon_id, name, email, role) VALUES ('usr_pg_1', 'sln_pg_1', 'PG Owner', 'pg@salon.test', 'owner')"))
        conn.execute(text("INSERT INTO invoices (id, salon_id, customer_name, invoice_number, idempotency_key, grand_total) VALUES ('inv_pg_1', 'sln_pg_1', 'PG Customer', 'PG-001', 'ik_1', 999.0)"))
        conn.execute(text("INSERT INTO payments (id, salon_id, invoice_id, provider_ref_id, amount) VALUES ('pay_pg_1', 'sln_pg_1', 'inv_pg_1', 'pg_ref_1', 999.0)"))

    with patch("app.main.engine", eng):
        pre_diag = check_schema_compatibility()
        assert pre_diag["schema_compatible"] is False
        assert "invoices" in pre_diag["missing_unique_constraints"]
        assert "invoices" in pre_diag["index_mismatches"]
        assert "users" in pre_diag["foreign_key_mismatches"]

    # Interrupted migration simulation: 0003 then resume to head
    command.upgrade(cfg, "0003_s2_01_ai_foundation")
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")

    with patch("app.main.engine", eng):
        post_diag = check_schema_compatibility()
        assert post_diag["schema_compatible"] is True, f"Reconciled PG parity failed: {post_diag}"
        assert post_diag["migration_version_mismatch"] is False

    with eng.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM salons")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM users")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM invoices")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM payments")).scalar() == 1
        assert conn.execute(text("SELECT grand_total FROM invoices WHERE id='inv_pg_1'")).scalar() == 999.0

    # 3. Wrong PK, NUMERIC vs FLOAT, TIMESTAMP vs TIMESTAMPTZ, and unsafe NOT NULL default -> preflight blocks before DDL
    _reset_public()
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE salons (id VARCHAR(64) PRIMARY KEY, name VARCHAR(255) NOT NULL, slug VARCHAR(128))"))
        conn.execute(text("CREATE TABLE customers (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, name VARCHAR(255))"))
        # Wrong PK (email instead of id) + NUMERIC instead of FLOAT + TIMESTAMPTZ instead of TIMESTAMP
        conn.execute(text(
            "CREATE TABLE invoices (id VARCHAR(64) NOT NULL, salon_id VARCHAR(64) NOT NULL, "
            "invoice_number VARCHAR(64) PRIMARY KEY, grand_total NUMERIC(10,2), paid_at TIMESTAMPTZ)"
        ))
        conn.execute(text("INSERT INTO salons (id, name, slug) VALUES ('s1', 'S1', 's1')"))
        conn.execute(text("INSERT INTO invoices (id, salon_id, invoice_number, grand_total) VALUES ('i1', 's1', 'INV-1', 100.50)"))

    with patch("app.main.engine", eng):
        bad_diag = check_schema_compatibility()
        assert bad_diag["primary_key_mismatches"]["invoices"]["live"] == ["invoice_number"]
        assert "grand_total" in bad_diag["type_mismatches"]["invoices"]
        assert "paid_at" in bad_diag["type_mismatches"]["invoices"]

    with pytest.raises(RuntimeError, match="preflight halted before DDL"):
        command.upgrade(cfg, "head")
    with eng.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM invoices")).scalar() == 1

    # 4. Composite PK & composite FK inspection parity
    md = sa.MetaData()
    sa.Table(
        "parent_comp",
        md,
        sa.Column("tenant_id", sa.String(32), primary_key=True),
        sa.Column("code", sa.String(32), primary_key=True),
    )
    sa.Table(
        "child_comp",
        md,
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("tenant_id", sa.String(32), nullable=False),
        sa.Column("code", sa.String(32), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id", "code"], ["parent_comp.tenant_id", "parent_comp.code"], ondelete="CASCADE"),
    )
    _reset_public()
    md.create_all(eng)
    comp_audit = inspect_orm_vs_db(eng, md)
    assert comp_audit["schema_compatible"] is True, f"Composite PK/FK parity failed: {comp_audit}"

    # 5. Missing/incorrect server_default detected and fixed by 0007
    _reset_public()
    command.upgrade(cfg, "head")
    with eng.begin() as conn:
        conn.execute(text("ALTER TABLE users ALTER COLUMN token_version SET DEFAULT 99"))
    with patch("app.main.engine", eng):
        def_diag = check_schema_compatibility()
        assert "token_version" in def_diag["default_mismatches"].get("users", {})
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    with eng.begin() as conn:
        # Re-run 0007 directly to verify default remediation
        import importlib.util
        from pathlib import Path
        spec_0007 = importlib.util.spec_from_file_location(
            "rev_0007_reconcile",
            Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0007_reconcile_legacy_schema.py",
        )
        mod_0007 = importlib.util.module_from_spec(spec_0007)
        assert spec_0007.loader is not None
        spec_0007.loader.exec_module(mod_0007)
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod_0007.upgrade()
    with patch("app.main.engine", eng):
        assert check_schema_compatibility()["default_mismatches"] == {}
    eng.dispose()



def test_v4_dependency_preflight_missing_columns_and_collect_all_blockers(tmp_path):
    """V4: Missing referenced columns produce precise blockers without SQL column errors and collect all blockers."""
    from app.core.database import Base
    from app.core.schema_audit import PreflightBlockedError, run_full_chain_preflight

    db_file = tmp_path / "v4_missing_cols.db"
    db_url = f"sqlite:///{db_file}"
    eng = create_engine(db_url)
    cfg = _alembic_cfg(db_url)

    # Populated legacy tables missing:
    # - salons.id (missing PK + missing FK parent column)
    # - users.salon_id (missing FK child column)
    # - invitations.token (missing unique index column + NOT NULL without default)
    # - invoices.idempotency_key (missing composite unique column)
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE salons (legacy_pk VARCHAR(64) PRIMARY KEY, name VARCHAR(255) NOT NULL)"))
        conn.execute(text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, name VARCHAR(255), email VARCHAR(255), password_hash VARCHAR(255), role VARCHAR(32))"))
        conn.execute(text("CREATE TABLE invitations (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64), email VARCHAR(255), role VARCHAR(32))"))
        conn.execute(text("CREATE TABLE invoices (id VARCHAR(64) PRIMARY KEY, invoice_number VARCHAR(64))"))
        conn.execute(text("INSERT INTO salons (legacy_pk, name) VALUES ('s1', 'Salon One')"))
        conn.execute(text("INSERT INTO users (id, name, email, role) VALUES ('u1', 'User One', 'u1@test.com', 'owner')"))
        conn.execute(text("INSERT INTO invitations (id, salon_id, email, role) VALUES ('inv1', 's1', 'i@test.com', 'staff')"))
        conn.execute(text("INSERT INTO invoices (id, invoice_number) VALUES ('in1', 'INV-1')"))

    report = run_full_chain_preflight(eng, Base.metadata, current_rev=None)
    assert report["ok"] is False
    joined = "\n".join(report["blockers"])
    assert "invitations.token" in joined
    assert "invoices.salon_id" in joined
    assert "users.salon_id" in joined
    assert "salons" in joined and "id" in joined

    # Full-chain preflight in alembic/env.py must block before 0001 and must NOT create alembic_version
    with pytest.raises(PreflightBlockedError):
        command.upgrade(cfg, "head")
    assert "alembic_version" not in sa.inspect(eng).get_table_names()
    eng.dispose()


def test_v4_full_chain_preflight_blocks_financial_duplicates_before_0001(tmp_path):
    """V4: Unversioned DB with duplicate financial keys is blocked before 0001 with zero DDL/alembic_version."""
    from app.core.schema_audit import PreflightBlockedError

    db_file = tmp_path / "v4_fin_dup.db"
    db_url = f"sqlite:///{db_file}"
    eng = create_engine(db_url)
    cfg = _alembic_cfg(db_url)

    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE salons (id VARCHAR(64) PRIMARY KEY, name VARCHAR(255) NOT NULL)"))
        conn.execute(text(
            "CREATE TABLE invoices (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "invoice_number VARCHAR(64), idempotency_key VARCHAR(128))"
        ))
        conn.execute(text("INSERT INTO salons (id, name) VALUES ('s1', 'Salon 1')"))
        conn.execute(text("INSERT INTO invoices (id, salon_id, invoice_number, idempotency_key) VALUES ('i1', 's1', 'N1', 'dup-key')"))
        conn.execute(text("INSERT INTO invoices (id, salon_id, invoice_number, idempotency_key) VALUES ('i2', 's1', 'N2', 'dup-key')"))

    with pytest.raises(PreflightBlockedError, match="idempotency_key"):
        command.upgrade(cfg, "head")
    assert "alembic_version" not in sa.inspect(eng).get_table_names()
    eng.dispose()


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL not set — skipping live PostgreSQL V4 reconciliation suite",
)
def test_live_postgresql_v4_all_scenarios():
    """Exercises all V4 PostgreSQL 17 scenarios: missing-col preflight, check-constraint pg_get_constraintdef, full-chain preflight."""
    from app.core.database import Base
    from app.core.schema_audit import PreflightBlockedError, inspect_orm_vs_db, run_full_chain_preflight

    pg_url = os.environ["TEST_POSTGRES_URL"]
    _assert_isolated_test_postgres_url(pg_url)
    eng = create_engine(pg_url)
    cfg = _alembic_cfg(pg_url)

    def _reset_public():
        with eng.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))

    # 1. Missing columns on populated tables (including invitations.token, users.role, FK child/parent, PK, composite unique)
    _reset_public()
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE salons (legacy_id VARCHAR(64) PRIMARY KEY, name VARCHAR(255) NOT NULL)"))
        conn.execute(text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, name VARCHAR(255), email VARCHAR(255), password_hash VARCHAR(255))"))
        conn.execute(text("CREATE TABLE invitations (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64), email VARCHAR(255), role VARCHAR(32))"))
        conn.execute(text("CREATE TABLE invoices (id VARCHAR(64) PRIMARY KEY, invoice_number VARCHAR(64))"))
        conn.execute(text("INSERT INTO salons (legacy_id, name) VALUES ('s1', 'S1')"))
        conn.execute(text("INSERT INTO users (id, name, email) VALUES ('u1', 'U1', 'u1@test.com')"))
        conn.execute(text("INSERT INTO invitations (id, salon_id, email, role) VALUES ('inv1', 's1', 'i@test.com', 'staff')"))
        conn.execute(text("INSERT INTO invoices (id, invoice_number) VALUES ('in1', 'INV-1')"))

    # Must NOT raise psycopg2.errors.UndefinedColumn; must collect all independent blockers
    report = run_full_chain_preflight(eng, Base.metadata, current_rev=None)
    assert report["ok"] is False
    joined = "\n".join(report["blockers"])
    warnings_joined = "\n".join(report["warnings"])
    assert "invitations.token" in joined
    assert "invoices.salon_id" in joined
    assert "users.salon_id" in joined
    assert "salons" in joined and "id" in joined
    assert "users_role_check" in warnings_joined or "users" in joined

    with pytest.raises(PreflightBlockedError):
        command.upgrade(cfg, "head")
    assert "alembic_version" not in sa.inspect(eng).get_table_names()

    # 2. Check-constraint inspection via pg_get_constraintdef()
    _reset_public()
    command.upgrade(cfg, "head")
    with patch("app.main.engine", eng):
        ok_diag = check_schema_compatibility()
        assert ok_diag["schema_compatible"] is True
        assert ok_diag["missing_check_constraints"] == {}
        assert ok_diag["check_constraint_mismatches"] == {}

    # 2a. Missing check constraint -> detected & /health/ready returns 503
    with eng.begin() as conn:
        conn.execute(text("ALTER TABLE users DROP CONSTRAINT users_role_check"))
    with patch("app.main.engine", eng):
        miss_diag = check_schema_compatibility()
        assert "users_role_check" in miss_diag["missing_check_constraints"].get("users", [])
        assert miss_diag["schema_compatible"] is False
        with TestClient(app) as c:
            assert c.get("/health/ready").status_code == 503

    # 2b. Incorrect definition on users_role_check -> detected, 503, and NEVER auto-dropped
    with eng.begin() as conn:
        conn.execute(text("ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('owner'))"))
    with patch("app.main.engine", eng):
        bad_ck = check_schema_compatibility()
        assert "users" in bad_ck["check_constraint_mismatches"]
        assert bad_ck["check_constraint_mismatches"]["users"][0]["reason"] == "definition_mismatch"
        assert bad_ck["schema_compatible"] is False
        with TestClient(app) as c:
            assert c.get("/health/ready").status_code == 503

    preflight_bad_ck = run_full_chain_preflight(eng, Base.metadata, current_rev="0006_prr02b_trial_backfill")
    assert preflight_bad_ck["ok"] is False
    assert any("never auto-drop" in b for b in preflight_bad_ck["blockers"])

    # 2c. Conflicting/unknown check constraint on users.role -> detected & NEVER auto-dropped
    with eng.begin() as conn:
        conn.execute(text("ALTER TABLE users DROP CONSTRAINT users_role_check"))
        conn.execute(text("ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('SALON_MANAGER', 'SALON_RECEPTIONIST', 'owner', 'manager', 'receptionist', 'admin', 'MASTER_ADMIN'))"))
        conn.execute(text("ALTER TABLE users ADD CONSTRAINT users_role_custom_check CHECK (role IN ('owner', 'admin'))"))
    with patch("app.main.engine", eng):
        conf_ck = check_schema_compatibility()
        assert "users" in conf_ck["check_constraint_mismatches"]
        assert any(m["reason"] == "conflicting_or_unknown_check_constraint" for m in conf_ck["check_constraint_mismatches"]["users"])
        assert conf_ck["schema_compatible"] is False

    # 2d. Existing rows rejected by expected check constraint -> blocked before DDL
    with eng.begin() as conn:
        conn.execute(text("ALTER TABLE users DROP CONSTRAINT users_role_custom_check"))
        conn.execute(text("ALTER TABLE users DROP CONSTRAINT users_role_check"))
        conn.execute(text("INSERT INTO salons (id, name, slug) VALUES ('s_ck', 'Check Salon', 'check-salon')"))
        conn.execute(text("INSERT INTO users (id, salon_id, name, email, role) VALUES ('u_bad_role', 's_ck', 'Bad', 'bad@test.com', 'legacy_superadmin')"))

    preflight_bad_row = run_full_chain_preflight(eng, Base.metadata, current_rev="0006_prr02b_trial_backfill")
    assert preflight_bad_row["ok"] is False
    assert any("violate check constraint 'users_role_check'" in b for b in preflight_bad_row["blockers"])
    eng.dispose()



def test_v41_trial_backfill_impact_classification(tmp_path):
    """V4.1: Read-only trial backfill impact report matches 0006 UPDATE predicates without modifying rows."""
    from app.core.database import Base
    from app.core.schema_audit import run_full_chain_preflight

    db_file = tmp_path / "v41_trial_impact.db"
    eng = create_engine(f"sqlite:///{db_file}")
    with eng.begin() as conn:
        conn.execute(text(
            "CREATE TABLE salons (id VARCHAR(64) PRIMARY KEY, name VARCHAR(255) NOT NULL, "
            "trial_started_at DATETIME, trial_ends_at DATETIME, subscription_status VARCHAR(32))"
        ))
        conn.execute(text("INSERT INTO salons VALUES ('s_end', 'End Backfill', '2026-11-01 00:00:00', NULL, 'trial')"))
        conn.execute(text("INSERT INTO salons VALUES ('s_exp', 'Would Expire', NULL, NULL, 'trial')"))
        conn.execute(text("INSERT INTO salons VALUES ('s_act', 'Active', NULL, NULL, 'active')"))

    report = run_full_chain_preflight(eng, Base.metadata, current_rev="0005_s2_08_ai_marketing")
    assert report["ok"] is True
    impact = report["info"]["salons_trial_backfill_impact"]
    assert impact["eligible_for_end_date_backfill"] == 1
    assert impact["would_mark_expired"] == 1
    assert impact["unclassified_due_to_missing_columns"] == 0

    with eng.connect() as conn:
        assert conn.execute(text("SELECT subscription_status FROM salons WHERE id='s_exp'")).scalar() == "trial"
        assert conn.execute(text("SELECT trial_ends_at FROM salons WHERE id='s_end'")).scalar() is None
    eng.dispose()


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL not set — skipping live PostgreSQL V4.1 dependency safety suite",
)
def test_live_postgresql_v41_dependency_safety():
    """V4.1: Live PostgreSQL 17 regression tests for Scenarios A through F."""
    from app.core.database import Base
    from app.core.schema_audit import PreflightBlockedError, inspect_orm_vs_db, run_full_chain_preflight

    pg_url = os.environ["TEST_POSTGRES_URL"]
    _assert_isolated_test_postgres_url(pg_url)
    eng = create_engine(pg_url)
    cfg = _alembic_cfg(pg_url)

    def _reset_public():
        with eng.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))

    # Scenario A: Missing payments.provider_ref_id on populated legacy payments table
    _reset_public()
    with eng.begin() as conn:
        conn.execute(text(
            "CREATE TABLE salons (id VARCHAR(64) PRIMARY KEY, name VARCHAR(255) NOT NULL, "
            "trial_started_at TIMESTAMP, trial_ends_at TIMESTAMP, subscription_status VARCHAR(32) DEFAULT 'trial')"
        ))
        conn.execute(text(
            "CREATE TABLE invoices (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "customer_name VARCHAR(128) NOT NULL, invoice_number VARCHAR(64), idempotency_key VARCHAR(128))"
        ))
        conn.execute(text(
            "CREATE TABLE payments (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "invoice_id VARCHAR(64), amount DOUBLE PRECISION DEFAULT 0.0)"
        ))
        conn.execute(text("INSERT INTO salons (id, name, subscription_status) VALUES ('s_a', 'Salon A', 'active')"))
        conn.execute(text("INSERT INTO invoices (id, salon_id, customer_name, invoice_number) VALUES ('i_a', 's_a', 'Cust A', 'INV-A')"))
        conn.execute(text("INSERT INTO payments (id, salon_id, invoice_id, amount) VALUES ('p_a', 's_a', 'i_a', 250.0)"))

    rep_a = run_full_chain_preflight(eng, Base.metadata, current_rev=None)
    assert rep_a["ok"] is False
    assert any("0002" in b and "payments.provider_ref_id" in b for b in rep_a["blockers"]), rep_a["blockers"]
    with pytest.raises(PreflightBlockedError, match="payments.provider_ref_id"):
        command.upgrade(cfg, "head")
    assert "alembic_version" not in sa.inspect(eng).get_table_names()
    with eng.connect() as conn:
        assert conn.execute(text("SELECT amount FROM payments WHERE id='p_a'")).scalar() == 250.0

    # Scenarios B, C, D: Missing salons.trial_started_at / trial_ends_at / subscription_status
    for missing_col, keep_cols in (
        ("trial_started_at", "trial_ends_at TIMESTAMP, subscription_status VARCHAR(32) DEFAULT 'trial'"),
        ("trial_ends_at", "trial_started_at TIMESTAMP, subscription_status VARCHAR(32) DEFAULT 'trial'"),
        ("subscription_status", "trial_started_at TIMESTAMP, trial_ends_at TIMESTAMP"),
    ):
        _reset_public()
        with eng.begin() as conn:
            conn.execute(text(f"CREATE TABLE salons (id VARCHAR(64) PRIMARY KEY, name VARCHAR(255) NOT NULL, {keep_cols})"))
            conn.execute(text("INSERT INTO salons (id, name) VALUES ('s_bcd', 'Salon BCD')"))

        rep_bcd = run_full_chain_preflight(eng, Base.metadata, current_rev=None)
        assert rep_bcd["ok"] is False
        assert any("0006" in b and f"salons.{missing_col}" in b for b in rep_bcd["blockers"]), rep_bcd["blockers"]
        impact = rep_bcd["info"]["salons_trial_backfill_impact"]
        assert missing_col in impact["missing_columns"]
        assert impact["unclassified_due_to_missing_columns"] == 1
        with pytest.raises(PreflightBlockedError, match=f"salons.{missing_col}"):
            command.upgrade(cfg, "head")
        assert "alembic_version" not in sa.inspect(eng).get_table_names()

    # Scenario E: Multiple simultaneous blockers collected in one pass
    _reset_public()
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE salons (id VARCHAR(64) PRIMARY KEY, name VARCHAR(255) NOT NULL)"))
        conn.execute(text("CREATE TABLE invoices (id VARCHAR(64) PRIMARY KEY, customer_name VARCHAR(128) NOT NULL)"))
        conn.execute(text("CREATE TABLE payments (id VARCHAR(64) PRIMARY KEY, invoice_id VARCHAR(64))"))
        conn.execute(text("INSERT INTO salons (id, name) VALUES ('s_e', 'Salon E')"))
        conn.execute(text("INSERT INTO invoices (id, customer_name) VALUES ('i_e', 'Cust E')"))
        conn.execute(text("INSERT INTO payments (id, invoice_id) VALUES ('p_e', 'i_e')"))

    rep_e = run_full_chain_preflight(eng, Base.metadata, current_rev=None)
    assert rep_e["ok"] is False
    joined_e = "\n".join(rep_e["blockers"])
    assert "payments.provider_ref_id" in joined_e
    assert "payments.salon_id" in joined_e
    assert "invoices.salon_id" in joined_e
    assert "salons.trial_started_at" in joined_e
    assert "salons.trial_ends_at" in joined_e
    assert "salons.subscription_status" in joined_e
    with pytest.raises(PreflightBlockedError):
        command.upgrade(cfg, "head")
    assert "alembic_version" not in sa.inspect(eng).get_table_names()

    # Scenario F: Existing valid production-like schema passes preflight, reconciles, preserves data, and is idempotent
    _reset_public()
    with eng.begin() as conn:
        conn.execute(text(
            "CREATE TABLE salons (id VARCHAR(64) PRIMARY KEY, name VARCHAR(255) NOT NULL, "
            "slug VARCHAR(128), trial_started_at TIMESTAMP, trial_ends_at TIMESTAMP, "
            "subscription_status VARCHAR(32) DEFAULT 'trial')"
        ))
        conn.execute(text(
            "CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL REFERENCES salons(id) ON DELETE CASCADE, "
            "name VARCHAR(128), email VARCHAR(128), password_hash VARCHAR(255), role VARCHAR(32))"
        ))
        conn.execute(text(
            "CREATE TABLE customers (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "name VARCHAR(128), phone VARCHAR(32))"
        ))
        conn.execute(text(
            "CREATE TABLE invoices (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "customer_name VARCHAR(128) NOT NULL, invoice_number VARCHAR(64), idempotency_key VARCHAR(128), grand_total DOUBLE PRECISION DEFAULT 0.0)"
        ))
        conn.execute(text(
            "CREATE TABLE payments (id VARCHAR(64) PRIMARY KEY, salon_id VARCHAR(64) NOT NULL, "
            "invoice_id VARCHAR(64), provider_ref_id VARCHAR(128), amount DOUBLE PRECISION DEFAULT 0.0)"
        ))
        conn.execute(text("INSERT INTO salons (id, name, slug, trial_started_at, trial_ends_at, subscription_status) VALUES ('s_f1', 'Salon F1', 'salon-f1', '2026-11-01 00:00:00', NULL, 'trial')"))
        conn.execute(text("INSERT INTO salons (id, name, slug, trial_started_at, trial_ends_at, subscription_status) VALUES ('s_f2', 'Salon F2', 'salon-f2', NULL, NULL, 'trial')"))
        conn.execute(text("INSERT INTO invoices (id, salon_id, customer_name, invoice_number, idempotency_key, grand_total) VALUES ('i_f1', 's_f1', 'Cust F', 'INV-F1', 'ik_f1', 750.0)"))
        conn.execute(text("INSERT INTO payments (id, salon_id, invoice_id, provider_ref_id, amount) VALUES ('p_f1', 's_f1', 'i_f1', 'ref_f1', 750.0)"))

    rep_f = run_full_chain_preflight(eng, Base.metadata, current_rev=None)
    assert rep_f["ok"] is True, rep_f["blockers"]
    impact_f = rep_f["info"]["salons_trial_backfill_impact"]
    assert impact_f["eligible_for_end_date_backfill"] == 1
    assert impact_f["would_mark_expired"] == 1
    assert impact_f["unclassified_due_to_missing_columns"] == 0

    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")

    diag_f = inspect_orm_vs_db(eng, Base.metadata)
    assert diag_f["schema_compatible"] is True, diag_f
    with eng.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == EXPECTED_ALEMBIC_HEAD
        assert conn.execute(text("SELECT grand_total FROM invoices WHERE id='i_f1'")).scalar() == 750.0
        assert conn.execute(text("SELECT provider_ref_id FROM payments WHERE id='p_f1'")).scalar() == "ref_f1"
        assert conn.execute(text("SELECT subscription_status FROM salons WHERE id='s_f2'")).scalar() == "expired"
        assert conn.execute(text("SELECT trial_ends_at FROM salons WHERE id='s_f1'")).scalar() is not None
    eng.dispose()
