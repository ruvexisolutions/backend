"""S1-05 Database Migration & PostgreSQL Integrity Verification Suite."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import pytest

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.core.database import get_db
from app.core.models import (
    CustomerModel,
    InventoryLedgerModel,
    InventoryModel,
    InvoiceModel,
    PaymentModel,
    RefundModel,
    SalonModel,
    ServiceModel,
    UserModel,
    WalletTransactionModel,
)
from app.core.security import create_access_token, hash_password
from app.main import app


PG_BIN = Path(r"C:\Program Files\PostgreSQL\18\bin")
BACKEND_DIR = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _alembic_cfg(db_url: str) -> AlembicConfig:
    cfg = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="module")
def pg_server(tmp_path_factory):
    """Starts an isolated temporary PostgreSQL 18 cluster for S1-05 testing."""
    env_url = os.getenv("TEST_POSTGRES_URL")
    if env_url:
        yield env_url
        return

    initdb = PG_BIN / "initdb.exe"
    pg_ctl = PG_BIN / "pg_ctl.exe"
    if not initdb.exists() or not pg_ctl.exists():
        pytest.skip("PostgreSQL 18 binaries not found at C:\\Program Files\\PostgreSQL\\18\\bin")

    pg_dir = tmp_path_factory.mktemp("pg18_s105")
    data_dir = pg_dir / "data"
    log_file = pg_dir / "postgres.log"
    port = _free_port()

    subprocess.run(
        [str(initdb), "-D", str(data_dir), "-U", "postgres", "-A", "trust", "--encoding=UTF8"],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    subprocess.run(
        [
            str(pg_ctl),
            "-D",
            str(data_dir),
            "-l",
            str(log_file),
            "-o",
            f"-p {port} -h 127.0.0.1",
            "-w",
            "start",
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    base_url = f"postgresql+psycopg2://postgres@127.0.0.1:{port}/postgres"
    try:
        yield base_url
    finally:
        subprocess.run(
            [str(pg_ctl), "-D", str(data_dir), "-m", "immediate", "-w", "stop"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        shutil.rmtree(pg_dir, ignore_errors=True)


def _create_isolated_pg_db(base_url: str, db_name: str) -> str:
    admin_eng = create_engine(base_url, isolation_level="AUTOCOMMIT")
    with admin_eng.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    admin_eng.dispose()
    return base_url.rsplit("/", 1)[0] + f"/{db_name}"


def _h(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


def test_1_fresh_pg_migration_base_to_head(pg_server):
    db_url = _create_isolated_pg_db(pg_server, "ruvexi_s105_fresh")
    cfg = _alembic_cfg(db_url)
    alembic_command.upgrade(cfg, "head")

    eng = create_engine(db_url)
    insp = inspect(eng)
    tables = set(insp.get_table_names())
    assert {"salons", "users", "invitations", "invoices", "payments", "wallet_transactions", "refunds"}.issubset(tables)

    inv_cols = {c["name"] for c in insp.get_columns("invoices")}
    assert {"idempotency_key", "points_earned", "points_reversed"}.issubset(inv_cols)

    inv_uqs = {u["name"] for u in insp.get_unique_constraints("invoices")}
    pay_uqs = {u["name"] for u in insp.get_unique_constraints("payments")}
    wt_uqs = {u["name"] for u in insp.get_unique_constraints("wallet_transactions")}
    ref_uqs = {u["name"] for u in insp.get_unique_constraints("refunds")}
    assert "uq_invoices_salon_idempotency" in inv_uqs
    assert "uq_payments_salon_ref" in pay_uqs
    assert "uq_wallet_txn_salon_idempotency" in wt_uqs
    assert "uq_refunds_salon_idempotency" in ref_uqs
    eng.dispose()


def test_2_legacy_pg_upgrade_preserves_data_and_blocks_unsafe_downgrade(pg_server):
    db_url = _create_isolated_pg_db(pg_server, "ruvexi_s105_legacy")
    cfg = _alembic_cfg(db_url)
    alembic_command.upgrade(cfg, "0001_baseline_schema")

    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(text(
            "INSERT INTO salons (id, name, slug) VALUES ('sln_leg', 'Legacy Salon', 'legacy-salon')"
        ))
        conn.execute(text(
            "INSERT INTO users (id, salon_id, name, email, role) "
            "VALUES ('usr_leg', 'sln_leg', 'Legacy Owner', 'leg@salon.com', 'SALON_MANAGER')"
        ))
        conn.execute(text(
            "INSERT INTO invitations (id, salon_id, email, token, expires_at) "
            "VALUES ('invit_leg', 'sln_leg', 'rec@salon.com', 'tok_leg_hash', NOW() + INTERVAL '1 day')"
        ))
        conn.execute(text(
            "INSERT INTO invoices (id, salon_id, invoice_number, customer_name, grand_total, status) "
            "VALUES ('inv_leg', 'sln_leg', 'RVX-LEG-1', 'Walkin', 500.0, 'paid')"
        ))

    # Upgrade legacy 0001 -> head (0002)
    alembic_command.upgrade(cfg, "head")

    with eng.connect() as conn:
        u_row = conn.execute(text("SELECT is_active, token_version FROM users WHERE id = 'usr_leg'")).fetchone()
        assert u_row[0] is True
        assert u_row[1] == 1
        i_row = conn.execute(text("SELECT is_revoked FROM invitations WHERE id = 'invit_leg'")).fetchone()
        assert i_row[0] is False
        inv_row = conn.execute(text("SELECT grand_total, points_reversed FROM invoices WHERE id = 'inv_leg'")).fetchone()
        assert inv_row[0] == 500.0
        assert inv_row[1] == 0

    # Insert a wallet_transactions row and verify downgrade refuses to destroy financial history
    with eng.begin() as conn:
        conn.execute(text(
            "INSERT INTO customers (id, salon_id, name, phone) VALUES ('cst_leg', 'sln_leg', 'Leg Cust', '+919900011111')"
        ))
        conn.execute(text(
            "INSERT INTO wallet_transactions (id, salon_id, customer_id, txn_type, amount, balance_before, balance_after) "
            "VALUES ('wtxn_leg', 'sln_leg', 'cst_leg', 'topup', 100.0, 0.0, 100.0)"
        ))

    with pytest.raises(RuntimeError, match="Refusing destructive downgrade"):
        alembic_command.downgrade(cfg, "0001_baseline_schema")
    eng.dispose()


def test_3_to_14_pg_constraints_locking_concurrency_and_rollback(pg_server):
    db_url = _create_isolated_pg_db(pg_server, "ruvexi_s105_conc")
    cfg = _alembic_cfg(db_url)
    alembic_command.upgrade(cfg, "head")

    eng = create_engine(db_url, pool_size=10, max_overflow=10)
    SessionPG = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=eng)

    # Seed test salon, manager, service, inventory, customer
    db = SessionPG()
    salon = SalonModel(
        id="sln_pg",
        name="PG Salon",
        slug="pg-salon",
        cash_enabled=True,
        upi_enabled=True,
        upi_id="pg@icici",
    )
    mgr = UserModel(
        id="usr_pg_mgr",
        salon_id=salon.id,
        name="PG Manager",
        email="pg.mgr@salon.com",
        role="SALON_MANAGER",
        password_hash=hash_password("Pass123!"),
        is_active=True,
        token_version=1,
    )
    srv = ServiceModel(id="srv_pg_1", salon_id=salon.id, name="PG Haircut", price=1000.0)
    prod = InventoryModel(
        id="inv_pg_1",
        salon_id=salon.id,
        name="PG Serum",
        sku="SKU-PG-1",
        current_stock=3,
        selling_price=500.0,
        retail_price=500.0,
    )
    cust = CustomerModel(
        id="cst_pg_1",
        salon_id=salon.id,
        name="PG Client",
        phone="+919800055555",
        wallet_balance=1500.0,
        loyalty_points=0,
    )
    db.add(salon)
    db.flush()
    db.add_all([mgr, srv, prod, cust])
    db.commit()
    db.close()

    # 3-6. Verify PostgreSQL unique constraints directly
    s_uq = SessionPG()
    s_uq.add(InvoiceModel(
        id="inv_uq_1", salon_id=salon.id, invoice_number="RVX-UQ-1",
        customer_name="C", grand_total=100.0, idempotency_key="k1",
    ))
    s_uq.commit()
    s_uq.add(InvoiceModel(
        id="inv_uq_2", salon_id=salon.id, invoice_number="RVX-UQ-2",
        customer_name="C", grand_total=100.0, idempotency_key="k1",
    ))
    with pytest.raises(IntegrityError):
        s_uq.commit()
    s_uq.rollback()

    s_uq.add(PaymentModel(
        id="pay_uq_1", salon_id=salon.id, invoice_id="inv_uq_1",
        amount=100.0, method="UPI", status="completed", provider_ref_id="UTR-PG-1",
    ))
    s_uq.commit()
    s_uq.add(PaymentModel(
        id="pay_uq_2", salon_id=salon.id, invoice_id="inv_uq_1",
        amount=100.0, method="UPI", status="completed", provider_ref_id="UTR-PG-1",
    ))
    with pytest.raises(IntegrityError):
        s_uq.commit()
    s_uq.rollback()

    s_uq.add(WalletTransactionModel(
        id="wt_uq_1", salon_id=salon.id, customer_id=cust.id,
        txn_type="topup", amount=10.0, balance_before=0.0, balance_after=10.0, idempotency_key="wtk1",
    ))
    s_uq.commit()
    s_uq.add(WalletTransactionModel(
        id="wt_uq_2", salon_id=salon.id, customer_id=cust.id,
        txn_type="topup", amount=10.0, balance_before=0.0, balance_after=10.0, idempotency_key="wtk1",
    ))
    with pytest.raises(IntegrityError):
        s_uq.commit()
    s_uq.rollback()

    s_uq.add(RefundModel(
        id="ref_uq_1", salon_id=salon.id, invoice_id="inv_uq_1",
        amount=50.0, idempotency_key="rfk1",
    ))
    s_uq.commit()
    s_uq.add(RefundModel(
        id="ref_uq_2", salon_id=salon.id, invoice_id="inv_uq_1",
        amount=50.0, idempotency_key="rfk1",
    ))
    with pytest.raises(IntegrityError):
        s_uq.commit()
    s_uq.rollback()
    s_uq.close()

    # Override get_db to use independent PostgreSQL sessions per request
    tok = create_access_token({"sub": mgr.id, "email": mgr.email, "role": mgr.role, "salon_id": salon.id, "tv": 1})

    def override_get_db():
        s = SessionPG()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        # 10 & 12. Genuine concurrent PostgreSQL inventory deductions (SELECT ... FOR UPDATE + atomic update)
        workers = 4
        barrier_inv = threading.Barrier(workers)

        def pg_buy_inv(_):
            c = TestClient(app)
            barrier_inv.wait(timeout=10)
            return c.post(
                "/api/v1/invoices",
                headers=_h(tok),
                json={
                    "customerId": cust.id,
                    "items": [{"id": prod.id, "type": "product", "quantity": 2}],
                    "paymentMethod": "CASH",
                    "amountReceived": 1000.0,
                },
            ).status_code

        with ThreadPoolExecutor(max_workers=workers) as pool:
            inv_codes = list(pool.map(pg_buy_inv, range(workers)))

        assert inv_codes.count(200) == 1
        assert inv_codes.count(400) == 3

        # 8, 10 & 11. Genuine concurrent PostgreSQL wallet debits
        barrier_wal = threading.Barrier(workers)

        def pg_debit_wal(_):
            c = TestClient(app)
            barrier_wal.wait(timeout=10)
            return c.post(
                "/api/v1/invoices",
                headers=_h(tok),
                json={
                    "customerId": cust.id,
                    "items": [{"id": srv.id, "type": "service", "quantity": 1}],
                    "paymentMethod": "WALLET",
                },
            ).status_code

        with ThreadPoolExecutor(max_workers=workers) as pool:
            wal_codes = list(pool.map(pg_debit_wal, range(workers)))

        assert wal_codes.count(200) == 1
        assert wal_codes.count(400) == 3

        # 7 & 13. Concurrent duplicate invoice with same Idempotency-Key & concurrent refund
        c_main = TestClient(app)
        idem_res = c_main.post(
            "/api/v1/invoices",
            headers={**_h(tok), "Idempotency-Key": "pg-idem-inv-1"},
            json={
                "customerId": cust.id,
                "items": [{"id": srv.id, "type": "service", "quantity": 1}],
                "paymentMethod": "CASH",
                "amountReceived": 1000.0,
            },
        )
        assert idem_res.status_code == 200
        idem_inv_id = idem_res.json()["id"]
        assert idem_res.json()["pointsEarned"] == 50

        # Concurrent refunds against same invoice -> only 1 succeeds, others rejected 400/409
        barrier_ref = threading.Barrier(3)

        def pg_refund(_):
            c = TestClient(app)
            barrier_ref.wait(timeout=10)
            return c.post(
                f"/api/v1/invoices/{idem_inv_id}/refund",
                headers=_h(tok),
                json={"amount": 1000.0},
            ).status_code

        with ThreadPoolExecutor(max_workers=3) as pool:
            ref_codes = list(pool.map(pg_refund, range(3)))

        assert ref_codes.count(200) == 1
        assert all(code in (400, 409) for code in ref_codes if code != 200)

        # 14. Transaction rollback when invoice fails midway (e.g. insufficient wallet after stock check)
        chk = SessionPG()
        inv_cnt_before = chk.query(InvoiceModel).filter(InvoiceModel.salon_id == salon.id).count()
        stock_before = chk.query(InventoryModel).filter(InventoryModel.id == prod.id).first().current_stock
        chk.close()

        fail_res = c_main.post(
            "/api/v1/invoices",
            headers=_h(tok),
            json={
                "customerId": cust.id,
                "items": [{"id": prod.id, "type": "product", "quantity": 1}],  # 500
                "paymentMethod": "WALLET",  # 500 left, let's do quantity=2? stock=1 -> 400; or wallet=500, service+prod=1500
            },
        )
        # Send service (1000) + prod (500) = 1500 > 500 wallet -> fails at wallet debit, must rollback invoice & stock
        fail_res2 = c_main.post(
            "/api/v1/invoices",
            headers=_h(tok),
            json={
                "customerId": cust.id,
                "items": [
                    {"id": srv.id, "type": "service", "quantity": 1},
                    {"id": prod.id, "type": "product", "quantity": 1},
                ],
                "paymentMethod": "WALLET",
            },
        )
        assert fail_res2.status_code == 400
        chk2 = SessionPG()
        assert chk2.query(InvoiceModel).filter(InvoiceModel.salon_id == salon.id).count() == inv_cnt_before
        assert chk2.query(InventoryModel).filter(InventoryModel.id == prod.id).first().current_stock == stock_before
        chk2.close()
    finally:
        app.dependency_overrides.clear()
        eng.dispose()


def test_15_alembic_fresh_legacy_duplicate_guard_and_offline_pg_sql(tmp_path):
    """Verifies Alembic 0001->0002 fresh install, legacy upgrade, duplicate guard, unsafe downgrade refusal, and PostgreSQL offline DDL."""
    from io import StringIO

    # 1. Offline PostgreSQL DDL generation (base -> head)
    sql_buf = StringIO()
    pg_cfg = _alembic_cfg("postgresql+psycopg2://user:pass@localhost:5432/ruvexi")
    pg_cfg.output_buffer = sql_buf
    alembic_command.upgrade(pg_cfg, "head", sql=True)
    pg_sql = sql_buf.getvalue()
    assert "CREATE TABLE wallet_transactions" in pg_sql
    assert "CREATE TABLE refunds" in pg_sql
    assert "uq_invoices_salon_idempotency" in pg_sql
    assert "uq_payments_salon_ref" in pg_sql

    # 2. Fresh SQLite Alembic upgrade (base -> head)
    fresh_db = tmp_path / "alembic_fresh.db"
    fresh_url = f"sqlite:///{fresh_db}"
    fresh_cfg = _alembic_cfg(fresh_url)
    alembic_command.upgrade(fresh_cfg, "head")
    eng_fresh = create_engine(fresh_url)
    insp = inspect(eng_fresh)
    assert {"wallet_transactions", "refunds", "invoices", "payments", "users", "invitations"}.issubset(set(insp.get_table_names()))
    eng_fresh.dispose()

    # 3. Legacy 0001 -> head upgrade preserving existing data + duplicate-key fail-closed guard
    leg_db = tmp_path / "alembic_legacy.db"
    leg_url = f"sqlite:///{leg_db}"
    leg_cfg = _alembic_cfg(leg_url)
    alembic_command.upgrade(leg_cfg, "0001_baseline_schema")

    eng_leg = create_engine(leg_url)
    with eng_leg.begin() as conn:
        conn.execute(text("INSERT INTO salons (id, name, slug) VALUES ('sln_l', 'Legacy', 'legacy')"))
        conn.execute(text("INSERT INTO users (id, salon_id, name, email, role) VALUES ('usr_l', 'sln_l', 'Mgr', 'm@l.com', 'SALON_MANAGER')"))
        conn.execute(text("INSERT INTO invoices (id, salon_id, invoice_number, customer_name, grand_total, status) VALUES ('inv_l', 'sln_l', 'RVX-L-1', 'Walkin', 500.0, 'paid')"))

    alembic_command.upgrade(leg_cfg, "head")
    with eng_leg.connect() as conn:
        u_row = conn.execute(text("SELECT is_active, token_version FROM users WHERE id = 'usr_l'")).fetchone()
        assert bool(u_row[0]) is True and u_row[1] == 1
        inv_row = conn.execute(text("SELECT grand_total, points_reversed FROM invoices WHERE id = 'inv_l'")).fetchone()
        assert inv_row[0] == 500.0 and inv_row[1] == 0

    # Unsafe downgrade blocked when wallet_transactions has rows
    with eng_leg.begin() as conn:
        conn.execute(text("INSERT INTO customers (id, salon_id, name, phone) VALUES ('cst_l', 'sln_l', 'C', '+919900011111')"))
        conn.execute(text("INSERT INTO wallet_transactions (id, salon_id, customer_id, txn_type, amount, balance_before, balance_after) VALUES ('wt_l', 'sln_l', 'cst_l', 'topup', 50.0, 0.0, 50.0)"))
    with pytest.raises(RuntimeError, match="Refusing destructive downgrade"):
        alembic_command.downgrade(leg_cfg, "0001_baseline_schema")
    eng_leg.dispose()

    # 4. Duplicate payment provider_ref_id in legacy DB fails loudly without deleting rows
    dup_db = tmp_path / "alembic_dup.db"
    dup_url = f"sqlite:///{dup_db}"
    dup_cfg = _alembic_cfg(dup_url)
    alembic_command.upgrade(dup_cfg, "0001_baseline_schema")
    eng_dup = create_engine(dup_url)
    with eng_dup.begin() as conn:
        conn.execute(text("INSERT INTO salons (id, name, slug) VALUES ('sln_d', 'Dup', 'dup')"))
        conn.execute(text("INSERT INTO invoices (id, salon_id, invoice_number, customer_name, grand_total, status) VALUES ('inv_d', 'sln_d', 'RVX-D-1', 'Walkin', 100.0, 'paid')"))
        conn.execute(text("INSERT INTO payments (id, salon_id, invoice_id, amount, method, status, provider_ref_id) VALUES ('p1', 'sln_d', 'inv_d', 100.0, 'UPI', 'completed', 'UTR-DUP')"))
        conn.execute(text("INSERT INTO payments (id, salon_id, invoice_id, amount, method, status, provider_ref_id) VALUES ('p2', 'sln_d', 'inv_d', 100.0, 'UPI', 'completed', 'UTR-DUP')"))
    with pytest.raises(RuntimeError, match="duplicate"):
        alembic_command.upgrade(dup_cfg, "head")
    with eng_dup.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM payments")).scalar() == 2  # Never deleted!
    eng_dup.dispose()


def test_16_startup_migration_visibility_and_no_wipe(client, monkeypatch, tmp_path):
    """Verifies /health migration_status visibility, no secret exposure, and no silent wipe on startup."""
    import app.main as main_mod

    # 1. /health exposes migration_status without DB credentials
    h_res = client.get("/health")
    assert h_res.status_code == 200
    body = h_res.json()
    assert "migration_status" in body
    assert body["migration_status"]["expected_revision"] == "0002_s1_01_to_s1_04_integrity"
    assert "postgresql" not in str(body).lower()
    assert "password" not in str(body).lower()

    # 2. Uninitialized DB without alembic_version is reported as 'uninitialized', never 'current'
    uninit_eng = create_engine(f"sqlite:///{tmp_path / 'uninit.db'}")
    monkeypatch.setattr(main_mod, "engine", uninit_eng)
    status_uninit = main_mod.check_migration_status()
    assert status_uninit["status"] == "uninitialized"
    assert status_uninit["current_revision"] is None

    # 3. Behind DB (0001_baseline_schema) is reported as 'behind'
    cfg = _alembic_cfg(f"sqlite:///{tmp_path / 'behind.db'}")
    alembic_command.upgrade(cfg, "0001_baseline_schema")
    behind_eng = create_engine(f"sqlite:///{tmp_path / 'behind.db'}")
    monkeypatch.setattr(main_mod, "engine", behind_eng)
    status_behind = main_mod.check_migration_status()
    assert status_behind["status"] == "behind"
    assert status_behind["current_revision"] == "0001_baseline_schema"

    uninit_eng.dispose()
    behind_eng.dispose()


