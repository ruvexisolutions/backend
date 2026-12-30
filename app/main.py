import os
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import inspect, text
from app.core.config import get_app_env, validate_startup_config, verify_database_identity
from app.core.database import engine, Base, SessionLocal
from app.core.seed import seed_database
from app.api.v1.router import require_feature_access, router as api_v1_router
from app.api.v1.whatsapp_router import whatsapp_router
from app.services.whatsapp import whatsapp_scheduler

def ensure_schema_compatibility():
    """Idempotently ensures all recently added columns exist across SQLite/PostgreSQL tables."""
    try:
        inspector = inspect(engine)
        tables = inspector.get_table_names()
        is_postgres = "postgres" in engine.dialect.name.lower()

        # Users role check constraint & branch_id compatibility
        if "users" in tables:
            try:
                with engine.begin() as conn:
                    conn.execute(text("ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check"))
                    conn.execute(text("ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('SALON_MANAGER', 'SALON_RECEPTIONIST', 'SALON_STAFF', 'owner', 'manager', 'receptionist', 'staff', 'stylist', 'admin', 'MASTER_ADMIN'))"))
            except Exception as ex:
                print(f"[Users Check Constraint Migration] {ex}")
            
            user_cols = [c["name"] for c in inspector.get_columns("users")]
            if "branch_id" not in user_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS branch_id VARCHAR(64)"))
                    else:
                        conn.execute(text("ALTER TABLE users ADD COLUMN branch_id VARCHAR(64)"))
            if "is_active" not in user_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE"))
                    else:
                        conn.execute(text("ALTER TABLE users ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1"))
            if "token_version" not in user_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 1"))
                    else:
                        conn.execute(text("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 1"))
            if "sessions_revoked_at" not in user_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS sessions_revoked_at TIMESTAMP"))
                    else:
                        conn.execute(text("ALTER TABLE users ADD COLUMN sessions_revoked_at DATETIME"))

        # Invitations branch_id & is_revoked
        if "invitations" in tables:
            inv_t_cols = [c["name"] for c in inspector.get_columns("invitations")]
            if "branch_id" not in inv_t_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE invitations ADD COLUMN IF NOT EXISTS branch_id VARCHAR(64)"))
                    else:
                        conn.execute(text("ALTER TABLE invitations ADD COLUMN branch_id VARCHAR(64)"))
            if "is_revoked" not in inv_t_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE invitations ADD COLUMN IF NOT EXISTS is_revoked BOOLEAN NOT NULL DEFAULT FALSE"))
                    else:
                        conn.execute(text("ALTER TABLE invitations ADD COLUMN is_revoked BOOLEAN NOT NULL DEFAULT 0"))

        # Staff branch_id
        if "staff" in tables:
            staff_cols = [c["name"] for c in inspector.get_columns("staff")]
            if "branch_id" not in staff_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE staff ADD COLUMN IF NOT EXISTS branch_id VARCHAR(64)"))
                    else:
                        conn.execute(text("ALTER TABLE staff ADD COLUMN branch_id VARCHAR(64)"))

        # Branches code column
        if "branches" in tables:
            brn_cols = [c["name"] for c in inspector.get_columns("branches")]
            if "code" not in brn_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE branches ADD COLUMN IF NOT EXISTS code VARCHAR(32)"))
                    else:
                        conn.execute(text("ALTER TABLE branches ADD COLUMN code VARCHAR(32)"))

        # Branches per-branch UPI fields
        if "branches" in tables:
            brn_cols2 = [c["name"] for c in inspector.get_columns("branches")]
            for col_name, col_def in [
                ("upi_id", "VARCHAR(128)"),
                ("upi_payee_name", "VARCHAR(128)"),
                ("upi_enabled", "BOOLEAN DEFAULT FALSE"),
            ]:
                if col_name not in brn_cols2:
                    try:
                        with engine.begin() as conn:
                            if is_postgres:
                                conn.execute(text(f"ALTER TABLE branches ADD COLUMN IF NOT EXISTS {col_name} {col_def}"))
                            else:
                                conn.execute(text(f"ALTER TABLE branches ADD COLUMN {col_name} {col_def}"))
                    except Exception:
                        pass

        # Cash register shifts branch_id
        if "cash_register_shifts" in tables:
            crs_cols = [c["name"] for c in inspector.get_columns("cash_register_shifts")]
            if "branch_id" not in crs_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE cash_register_shifts ADD COLUMN IF NOT EXISTS branch_id VARCHAR(64)"))
                    else:
                        conn.execute(text("ALTER TABLE cash_register_shifts ADD COLUMN branch_id VARCHAR(64)"))

        # Salons table columns upgrade
        if "salons" in tables:
            salons_cols = [c["name"] for c in inspector.get_columns("salons")]
            bool_type = "BOOLEAN"
            false_val = "FALSE" if is_postgres else "0"
            true_val = "TRUE" if is_postgres else "1"
            dt_type = "TIMESTAMPTZ" if is_postgres else "DATETIME"
            
            salon_columns_to_add = [
                ("logo", "TEXT DEFAULT '/logo.png'"),
                ("logo_url", "TEXT DEFAULT '/logo.png'"),
                ("tagline", "VARCHAR(255) DEFAULT ''"),
                ("banner_preset", "VARCHAR(64) DEFAULT 'blurple-nitro'"),
                ("banner_url", "TEXT"),
                ("banner_gradient", "VARCHAR(255)"),
                ("accent_color", "VARCHAR(32) DEFAULT '#FACC15'"),
                ("upi_id", "VARCHAR(128)"),
                ("upi_payee_name", "VARCHAR(128)"),
                ("upi_enabled", f"{bool_type} DEFAULT {false_val}"),
                ("cash_enabled", f"{bool_type} DEFAULT {true_val}"),
                ("payment_instructions", "TEXT"),
                ("bank_account_name", "VARCHAR(128)"),
                ("bank_account_number", "VARCHAR(64)"),
                ("bank_ifsc", "VARCHAR(32)"),
                ("bank_name", "VARCHAR(128)"),
                ("trial_started_at", dt_type),
                ("trial_ends_at", dt_type),
                ("subscription_status", "VARCHAR(32) DEFAULT 'trial'"),
                ("subscription_plan", "VARCHAR(64) DEFAULT 'free_trial'"),
                ("whatsapp_phone_number_id", "VARCHAR(128)"),
                ("whatsapp_waba_id", "VARCHAR(128)"),
                ("whatsapp_access_token", "TEXT"),
                ("whatsapp_display_number", "VARCHAR(32)"),
                ("whatsapp_verified_name", "VARCHAR(128)"),
                ("whatsapp_quality_rating", "VARCHAR(32) DEFAULT 'GREEN'"),
                ("whatsapp_status", "VARCHAR(32) DEFAULT 'not_connected'"),
                ("whatsapp_webhook_verified", f"{bool_type} DEFAULT {false_val}"),
                ("whatsapp_last_tested_at", dt_type),
                ("whatsapp_error_message", "TEXT"),
                ("whatsapp_templates_status", "VARCHAR(64) DEFAULT 'APPROVED (3 Active)'"),
            ]
            with engine.begin() as conn:
                for col_name, col_def in salon_columns_to_add:
                    if col_name not in salons_cols:
                        try:
                            if is_postgres:
                                conn.execute(text(f"ALTER TABLE salons ADD COLUMN IF NOT EXISTS {col_name} {col_def}"))
                            else:
                                conn.execute(text(f"ALTER TABLE salons ADD COLUMN {col_name} {col_def}"))
                        except Exception as e_col:
                            print(f"[Salons Column {col_name} Migration Notice] {e_col}")

        # Invoices columns upgrade
        if "invoices" in tables:
            inv_cols = [c["name"] for c in inspector.get_columns("invoices")]
            dt_type = "TIMESTAMPTZ" if is_postgres else "DATETIME"
            invoice_columns = [
                ("upi_vpa_snapshot", "VARCHAR(128)"),
                ("upi_payee_name_snapshot", "VARCHAR(128)"),
                ("upi_uri_snapshot", "TEXT"),
                ("cash_tendered", "FLOAT DEFAULT 0.0"),
                ("change_returned", "FLOAT DEFAULT 0.0"),
                ("amount_received", "FLOAT DEFAULT 0.0"),
                ("change_given", "FLOAT DEFAULT 0.0"),
                ("verified_by_name", "VARCHAR(128)"),
                ("verified_by_user_id", "VARCHAR(64)"),
                ("payment_reference", "VARCHAR(128)"),
                ("paid_at", dt_type),
                ("refund_amount", "FLOAT DEFAULT 0.0"),
                ("refund_reason", "TEXT"),
                ("refunded_at", dt_type),
                ("points_redeemed", "INTEGER DEFAULT 0"),
                ("points_discount", "FLOAT DEFAULT 0.0"),
                ("tip_amount", "FLOAT DEFAULT 0.0"),
            ]
            with engine.begin() as conn:
                for col_name, col_def in invoice_columns:
                    if col_name not in inv_cols:
                        try:
                            if is_postgres:
                                conn.execute(text(f"ALTER TABLE invoices ADD COLUMN IF NOT EXISTS {col_name} {col_def}"))
                            else:
                                conn.execute(text(f"ALTER TABLE invoices ADD COLUMN {col_name} {col_def}"))
                        except Exception as e_col:
                            print(f"[Invoices Column {col_name} Migration Notice] {e_col}")

        # Appointments chair_number
        if "appointments" in tables:
            apt_cols = [c["name"] for c in inspector.get_columns("appointments")]
            if "chair_number" not in apt_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE appointments ADD COLUMN IF NOT EXISTS chair_number INTEGER DEFAULT 1"))
                    else:
                        conn.execute(text("ALTER TABLE appointments ADD COLUMN chair_number INTEGER DEFAULT 1"))

        # Customers wallet_balance & branch_id
        if "customers" in tables:
            cust_cols = [c["name"] for c in inspector.get_columns("customers")]
            if "wallet_balance" not in cust_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE customers ADD COLUMN IF NOT EXISTS wallet_balance FLOAT DEFAULT 0.0"))
                    else:
                        conn.execute(text("ALTER TABLE customers ADD COLUMN wallet_balance FLOAT DEFAULT 0.0"))
            if "branch_id" not in cust_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE customers ADD COLUMN IF NOT EXISTS branch_id VARCHAR(64) DEFAULT ''"))
                    else:
                        conn.execute(text("ALTER TABLE customers ADD COLUMN branch_id VARCHAR(64) DEFAULT ''"))

        # Invoices branch_id
        if "invoices" in tables:
            inv_cols = [c["name"] for c in inspector.get_columns("invoices")]
            if "branch_id" not in inv_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE invoices ADD COLUMN IF NOT EXISTS branch_id VARCHAR(64) DEFAULT ''"))
                    else:
                        conn.execute(text("ALTER TABLE invoices ADD COLUMN branch_id VARCHAR(64) DEFAULT ''"))

        # Customers loyalty_card_number, stamps & membership columns
        if "customers" in tables:
            c_cols2 = [c["name"] for c in inspector.get_columns("customers")]
            dt_type = "TIMESTAMP" if is_postgres else "DATETIME"
            with engine.begin() as conn:
                for col_name, col_type in [
                    ("loyalty_card_number", "VARCHAR(32)"),
                    ("loyalty_stamps", "INTEGER DEFAULT 0"),
                    ("loyalty_lifetime_points", "INTEGER DEFAULT 0"),
                    ("membership_plan_id", "VARCHAR(64) DEFAULT ''"),
                    ("membership_expires_at", dt_type),
                ]:
                    if col_name not in c_cols2:
                        if is_postgres:
                            conn.execute(text(f"ALTER TABLE customers ADD COLUMN IF NOT EXISTS {col_name} {col_type}"))
                        else:
                            conn.execute(text(f"ALTER TABLE customers ADD COLUMN {col_name} {col_type}"))

        # Staff payroll & salary columns
        if "staff" in tables:
            s_cols2 = [c["name"] for c in inspector.get_columns("staff")]
            with engine.begin() as conn:
                for col_name, col_type in [
                    ("base_salary", "FLOAT DEFAULT 0.0"),
                    ("salary_type", "VARCHAR(32) DEFAULT 'commission_only'"),
                    ("pay_cycle", "VARCHAR(32) DEFAULT 'monthly'"),
                    ("payout_upi", "VARCHAR(128) DEFAULT ''"),
                ]:
                    if col_name not in s_cols2:
                        if is_postgres:
                            conn.execute(text(f"ALTER TABLE staff ADD COLUMN IF NOT EXISTS {col_name} {col_type}"))
                        else:
                            conn.execute(text(f"ALTER TABLE staff ADD COLUMN {col_name} {col_type}"))

        # Invoices membership snapshot & bill-editing audit columns
        if "invoices" in tables:
            i_cols2 = [c["name"] for c in inspector.get_columns("invoices")]
            dt_type = "TIMESTAMP" if is_postgres else "DATETIME"
            with engine.begin() as conn:
                for col_name, col_type in [
                    ("membership_discount_percent", "FLOAT DEFAULT 0.0"),
                    ("membership_discount_amount", "FLOAT DEFAULT 0.0"),
                    ("membership_tier_snapshot", "VARCHAR(64) DEFAULT ''"),
                    ("edited_at", dt_type),
                    ("edited_by_user_id", "VARCHAR(64)"),
                    ("edited_by_name", "VARCHAR(128)"),
                    ("edit_history_json", "TEXT DEFAULT '[]'"),
                ]:
                    if col_name not in i_cols2:
                        if is_postgres:
                            conn.execute(text(f"ALTER TABLE invoices ADD COLUMN IF NOT EXISTS {col_name} {col_type}"))
                        else:
                            conn.execute(text(f"ALTER TABLE invoices ADD COLUMN {col_name} {col_type}"))

        # Expenses branch_id
        if "expenses" in tables:
            exp_cols = [c["name"] for c in inspector.get_columns("expenses")]
            if "branch_id" not in exp_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS branch_id VARCHAR(64) DEFAULT ''"))
                    else:
                        conn.execute(text("ALTER TABLE expenses ADD COLUMN branch_id VARCHAR(64) DEFAULT ''"))

        # Services consumable materials & image_url
        if "services" in tables:
            srv_cols = [c["name"] for c in inspector.get_columns("services")]
            cols_to_add = [
                ("material_used", "VARCHAR(256)"),
                ("material_item_id", "VARCHAR(64)"),
                ("material_quantity", "FLOAT DEFAULT 0.0"),
                ("material_unit", "VARCHAR(32) DEFAULT 'ml'"),
                ("image_url", "TEXT DEFAULT ''"),
                ("branch_prices_json", "TEXT DEFAULT '{}'"),
            ]
            with engine.begin() as conn:
                for col_name, col_type in cols_to_add:
                    if col_name not in srv_cols:
                        if is_postgres:
                            conn.execute(text(f"ALTER TABLE services ADD COLUMN IF NOT EXISTS {col_name} {col_type}"))
                        else:
                            conn.execute(text(f"ALTER TABLE services ADD COLUMN {col_name} {col_type}"))

        # Appointments services_json for multi-service / multi-stylist visit tracking
        if "appointments" in tables:
            apt_cols = [c["name"] for c in inspector.get_columns("appointments")]
            if "services_json" not in apt_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE appointments ADD COLUMN IF NOT EXISTS services_json TEXT DEFAULT '[]'"))
                    else:
                        conn.execute(text("ALTER TABLE appointments ADD COLUMN services_json TEXT DEFAULT '[]'"))

        # Feedbacks customer_phone
        if "feedbacks" in tables:
            fb_cols = [c["name"] for c in inspector.get_columns("feedbacks")]
            if "customer_phone" not in fb_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE feedbacks ADD COLUMN IF NOT EXISTS customer_phone VARCHAR(32) DEFAULT ''"))
                    else:
                        conn.execute(text("ALTER TABLE feedbacks ADD COLUMN customer_phone VARCHAR(32) DEFAULT ''"))

        # OTPs table email column & phone width upgrade
        if "otps" in tables:
            try:
                otp_cols = [c["name"] for c in inspector.get_columns("otps")]
                with engine.begin() as conn:
                    if "email" not in otp_cols:
                        if is_postgres:
                            conn.execute(text("ALTER TABLE otps ADD COLUMN IF NOT EXISTS email VARCHAR(128)"))
                        else:
                            conn.execute(text("ALTER TABLE otps ADD COLUMN email VARCHAR(128)"))
                    if is_postgres:
                        conn.execute(text("ALTER TABLE otps ALTER COLUMN phone DROP NOT NULL"))
                        conn.execute(text("ALTER TABLE otps ALTER COLUMN phone TYPE VARCHAR(128)"))
            except Exception as e_otps:
                print(f"[OTPs Schema Migration Notice] {e_otps}")

        # Salons logo/logo_url column type upgrade to TEXT for Postgres
        if is_postgres and "salons" in tables:
            try:
                with engine.begin() as conn:
                    conn.execute(text("ALTER TABLE salons ALTER COLUMN logo TYPE TEXT"))
                    conn.execute(text("ALTER TABLE salons ALTER COLUMN logo_url TYPE TEXT"))
            except Exception as e_logo:
                print(f"[Salons Logo Text Upgrade Notice] {e_logo}")

        # Customers WhatsApp opt-in / service window / assigned_staff_id columns
        if "customers" in tables:
            cust_cols = [c["name"] for c in inspector.get_columns("customers")]
            true_val = "TRUE" if is_postgres else "1"
            dt_type = "TIMESTAMPTZ" if is_postgres else "DATETIME"
            with engine.begin() as conn:
                for col_name, col_type in [
                    ("whatsapp_opt_in", f"BOOLEAN DEFAULT {true_val}"),
                    ("whatsapp_marketing_opt_in", f"BOOLEAN DEFAULT {true_val}"),
                    ("whatsapp_last_inbound_at", dt_type),
                    ("assigned_staff_id", "VARCHAR(64) DEFAULT ''"),
                ]:
                    if col_name not in cust_cols:
                        if is_postgres:
                            conn.execute(text(f"ALTER TABLE customers ADD COLUMN IF NOT EXISTS {col_name} {col_type}"))
                        else:
                            conn.execute(text(f"ALTER TABLE customers ADD COLUMN {col_name} {col_type}"))

        # Salons & branches billing_mode columns
        if "salons" in tables:
            salon_cols = [c["name"] for c in inspector.get_columns("salons")]
            if "billing_mode" not in salon_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE salons ADD COLUMN IF NOT EXISTS billing_mode VARCHAR(32) DEFAULT 'receptionist'"))
                    else:
                        conn.execute(text("ALTER TABLE salons ADD COLUMN billing_mode VARCHAR(32) DEFAULT 'receptionist'"))

        if "branches" in tables:
            branch_cols = [c["name"] for c in inspector.get_columns("branches")]
            if "billing_mode" not in branch_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE branches ADD COLUMN IF NOT EXISTS billing_mode VARCHAR(32)"))
                    else:
                        conn.execute(text("ALTER TABLE branches ADD COLUMN billing_mode VARCHAR(32)"))

        # Inventory baseline_stock column & per-salon SKU uniqueness migration
        if "inventory" in tables:
            inv_cols = [c["name"] for c in inspector.get_columns("inventory")]
            if "baseline_stock" not in inv_cols:
                with engine.begin() as conn:
                    if is_postgres:
                        conn.execute(text("ALTER TABLE inventory ADD COLUMN IF NOT EXISTS baseline_stock INTEGER"))
                    else:
                        conn.execute(text("ALTER TABLE inventory ADD COLUMN baseline_stock INTEGER"))
        if is_postgres and "inventory" in tables:
            try:
                with engine.begin() as conn:
                    conn.execute(text("ALTER TABLE inventory DROP CONSTRAINT IF EXISTS inventory_sku_key"))
                    conn.execute(text("DROP INDEX IF EXISTS ix_inventory_sku"))
                    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_inventory_sku ON inventory (sku)"))
                    conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_inventory_salon_sku_idx ON inventory (salon_id, sku)"))
            except Exception as e_inv:
                print(f"[Inventory SKU Migration Notice] {e_inv}")

        # Geofence & staff live presence columns
        dt_type_gf = "TIMESTAMP" if is_postgres else "DATETIME"
        true_gf = "TRUE" if is_postgres else "1"
        false_gf = "FALSE" if is_postgres else "0"
        if "salons" in tables:
            sl_gf_cols = [c["name"] for c in inspector.get_columns("salons")]
            with engine.begin() as conn:
                for col_name, col_type in [
                    ("latitude", "FLOAT"),
                    ("longitude", "FLOAT"),
                    ("geofence_radius_meters", "INTEGER DEFAULT 100"),
                    ("geofence_enabled", f"BOOLEAN DEFAULT {true_gf}"),
                    ("addons_json", "TEXT DEFAULT '[]'"),
                    ("feature_overrides_json", "TEXT DEFAULT '{}'"),
                ]:
                    if col_name not in sl_gf_cols:
                        conn.execute(text(f"ALTER TABLE salons ADD COLUMN {'IF NOT EXISTS ' if is_postgres else ''}{col_name} {col_type}"))
        if "branches" in tables:
            br_gf_cols = [c["name"] for c in inspector.get_columns("branches")]
            with engine.begin() as conn:
                for col_name, col_type in [
                    ("latitude", "FLOAT"),
                    ("longitude", "FLOAT"),
                    ("geofence_radius_meters", "INTEGER"),
                    ("geofence_enabled", "BOOLEAN"),
                ]:
                    if col_name not in br_gf_cols:
                        conn.execute(text(f"ALTER TABLE branches ADD COLUMN {'IF NOT EXISTS ' if is_postgres else ''}{col_name} {col_type}"))
        if "staff" in tables:
            st_gf_cols = [c["name"] for c in inspector.get_columns("staff")]
            with engine.begin() as conn:
                for col_name, col_type in [
                    ("clocked_out_at", "VARCHAR(64) DEFAULT ''"),
                    ("is_within_geofence", f"BOOLEAN DEFAULT {false_gf}"),
                    ("last_latitude", "FLOAT"),
                    ("last_longitude", "FLOAT"),
                    ("last_distance_meters", "FLOAT"),
                    ("last_seen_at", dt_type_gf),
                    ("left_geofence_at", dt_type_gf),
                ]:
                    if col_name not in st_gf_cols:
                        conn.execute(text(f"ALTER TABLE staff ADD COLUMN {'IF NOT EXISTS ' if is_postgres else ''}{col_name} {col_type}"))
    except Exception as e:
        print(f"[Schema Migration Notice] {e}")

def run_one_time_fresh_launch_wipe():
    """Runs wipe_all_data() strictly once using a persistent system_migrations flag."""
    db = SessionLocal()
    try:
        from app.core.seed import wipe_all_data
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE IF NOT EXISTS system_migrations (key VARCHAR(128) PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"))
            existing = conn.execute(text("SELECT 1 FROM system_migrations WHERE key = 'fresh_launch_wipe_2026_11_28'")).fetchone()
        if not existing:
            counts = wipe_all_data(db)
            with engine.begin() as conn:
                conn.execute(text("INSERT INTO system_migrations (key) VALUES ('fresh_launch_wipe_2026_11_28')"))
            print(f"[Fresh Launch Wipe] Executed once cleanly: {counts}")
    except Exception as e:
        db.rollback()
        print(f"[Fresh Launch Wipe Notice] {e}")
    finally:
        db.close()


def _resolve_expected_alembic_head() -> str:
    """Resolve the authoritative Alembic head from alembic.ini/alembic/versions without duplicating hardcoded revisions."""
    try:
        from pathlib import Path
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        ini_path = Path(__file__).resolve().parents[1] / "alembic.ini"
        if ini_path.exists():
            cfg = Config(str(ini_path))
            cfg.set_main_option("script_location", str(ini_path.parent / "alembic"))
            heads = ScriptDirectory.from_config(cfg).get_heads()
            if heads:
                return heads[0]
    except Exception:
        pass
    return "0014_customer_coupons"


EXPECTED_ALEMBIC_HEAD = _resolve_expected_alembic_head()


def _is_production_env() -> bool:
    return (
        os.getenv("ENVIRONMENT", "").strip().lower() in ("production", "prod")
        or os.getenv("ENV", "").strip().lower() in ("production", "prod")
        or bool(os.getenv("RAILWAY_ENVIRONMENT"))
    )


def check_migration_status() -> dict:
    """Inspects alembic_version without modifying schema or running migrations."""
    try:
        inspector = inspect(engine)
        if not inspector.has_table("alembic_version"):
            return {
                "status": "uninitialized",
                "current_revision": None,
                "expected_revision": EXPECTED_ALEMBIC_HEAD,
            }
        with engine.connect() as conn:
            row = conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).fetchone()
            current = row[0] if row else None
        return {
            "status": "current" if current == EXPECTED_ALEMBIC_HEAD else "behind",
            "current_revision": current,
            "expected_revision": EXPECTED_ALEMBIC_HEAD,
        }
    except Exception as ex:
        return {
            "status": "unknown",
            "current_revision": None,
            "expected_revision": EXPECTED_ALEMBIC_HEAD,
            "error": str(ex),
        }


def _run_alembic_upgrade_head() -> None:
    """Run Alembic migrations programmatically to head."""
    from alembic import command
    from alembic.config import Config

    ini_path = Path(__file__).resolve().parents[1] / "alembic.ini"
    cfg = Config(str(ini_path))
    cfg.set_main_option("script_location", str(ini_path.parent / "alembic"))
    command.upgrade(cfg, "head")


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_startup_config()
    is_sqlite = engine.dialect.name == "sqlite"
    is_prod = _is_production_env()
    allow_runtime_ddl = os.getenv("ALLOW_RUNTIME_SCHEMA_SYNC", "").strip().lower() == "true"
    skip_auto_migrate = os.getenv("SKIP_AUTO_MIGRATE", "").strip().lower() == "true"

    if is_sqlite and not is_prod:
        # Local SQLite dev/test convenience; production & PostgreSQL use Alembic migrations
        Base.metadata.create_all(bind=engine)
        ensure_schema_compatibility()
    elif allow_runtime_ddl and not is_prod:
        Base.metadata.create_all(bind=engine)
        ensure_schema_compatibility()
    else:
        mig = check_migration_status()
        if mig["status"] != "current":
            if not skip_auto_migrate:
                try:
                    print(
                        f"[Database Migration] Upgrading schema from {mig['current_revision']} "
                        f"to {mig['expected_revision']}..."
                    )
                    _run_alembic_upgrade_head()
                    mig = check_migration_status()
                    print(f"[Database Migration] Alembic state is now '{mig['status']}' (current={mig['current_revision']}).")
                except Exception as exc:
                    print(f"[Database Migration Error] Auto-upgrade failed: {exc}")
            if mig["status"] != "current":
                print(
                    f"[Database Migration Warning] Alembic state is '{mig['status']}' "
                    f"(current={mig['current_revision']}, expected={mig['expected_revision']}). "
                    f"Run 'alembic upgrade head' explicitly."
                )

    # Never call destructive wipe_all_data() or hardcoded account seeding during startup.

    from app.services.ai.config import AISettings
    ai_ok, ai_issues = AISettings.from_env().validate_config()
    if not ai_ok:
        print(f"[AI Config Notice] {'; '.join(ai_issues)}")

    whatsapp_scheduler.start()
    yield
    await whatsapp_scheduler.stop()

app = FastAPI(
    title="Ruvexi Solutions Platform API",
    description="Multi-tenant Salon & Spa Management SaaS Backend API (FastAPI Modular Monolith)",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS configuration
allowed_origins_env = os.getenv("ALLOWED_ORIGINS", "")
allowed_origins = [o.strip() for o in allowed_origins_env.split(",") if o.strip()]
if not allowed_origins:
    allowed_origins = [
        "https://ruvexisolutions.com",
        "https://www.ruvexisolutions.com",
        "https://ruvexi.netlify.app",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://website-production-ruvexi.up.railway.app",
        "https://ruvexi.up.railway.app",
    ]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_origin_regex=r"^https://.*\.(ruvexisolutions\.com|ruvexi\.io|netlify\.app|up\.railway\.app)$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    return response

from app.api.v1.ai_router import ai_router
from app.api.v1.insights_router import insights_router
from app.api.v1.customer_router import customer_router
from app.api.v1.appointment_router import appointment_router
from app.api.v1.inventory_router import inventory_router
from app.api.v1.assistant_router import assistant_router
from app.api.v1.ai_receptionist_router import ai_receptionist_router
from app.api.v1.ai_marketing_router import ai_marketing_router
from app.api.v1.style_studio_router import style_studio_router
from app.api.v1.consultant_router import consultant_router
from app.api.v1.coupons_router import coupons_router
from app.api.v1.notifications_router import notifications_router
from app.api.v1.membership_router import membership_router
from app.api.v1.loyalty_router import loyalty_router
from app.api.v1.payroll_router import payroll_router

# Include v1 endpoints
app.include_router(api_v1_router)
app.include_router(whatsapp_router)
app.include_router(ai_router)
app.include_router(insights_router, dependencies=[Depends(require_feature_access("ai_suite"))])
app.include_router(customer_router, dependencies=[Depends(require_feature_access("ai_suite"))])
app.include_router(appointment_router, dependencies=[Depends(require_feature_access("ai_suite"))])
app.include_router(inventory_router, dependencies=[Depends(require_feature_access("ai_suite"))])
app.include_router(assistant_router, dependencies=[Depends(require_feature_access("ai_suite"))])
app.include_router(ai_receptionist_router)
app.include_router(ai_marketing_router, dependencies=[Depends(require_feature_access("ai_suite"))])
app.include_router(style_studio_router)
app.include_router(consultant_router)
app.include_router(coupons_router)
app.include_router(notifications_router)
app.include_router(membership_router, dependencies=[Depends(require_feature_access("memberships_loyalty"))])
app.include_router(loyalty_router)
app.include_router(payroll_router, dependencies=[Depends(require_feature_access("payroll_commissions"))])

def _evaluate_health_payload() -> tuple[int, dict]:
    """Evaluate lightweight environment, DB identity, and connectivity status without exposing secrets."""
    app_env = get_app_env()
    identity = verify_database_identity(app_env=app_env)
    db_connected = False
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db_connected = True
    except Exception:
        db_connected = False

    is_healthy = db_connected and (app_env != "uat" or identity.verified)
    status_code = 200 if is_healthy else 503
    payload = {
        "status": "healthy" if is_healthy else "unhealthy",
        "service": "Ruvexi-api",
        "version": "1.0.0",
        "environment": app_env,
        "database_env": identity.database_env,
        "database_identity_verified": identity.verified,
        "database_connected": db_connected,
        "migration_status": check_migration_status(),
    }
    return status_code, payload


@app.get("/health", tags=["Health"])
async def health_check():
    """Health check endpoint used by uptime monitors and UAT environment identity gates."""
    status_code, payload = _evaluate_health_payload()
    return JSONResponse(status_code=status_code, content=payload)


@app.get("/ready", tags=["Health"])
async def readiness_check():
    """Readiness check verifying DB connectivity and UAT database isolation."""
    status_code, payload = _evaluate_health_payload()
    return JSONResponse(status_code=status_code, content=payload)

@app.get("/", tags=["Root"])
async def root():
    return {
        "message": "Welcome to Ruvexi Solutions API - The Operating System for Modern Salons & Spas",
        "docs_url": "/docs",
        "version": "1.0.0",
        "endpoints": {
            "bootstrap": "/api/v1/bootstrap",
            "customers": "/api/v1/customers",
            "appointments": "/api/v1/appointments",
            "pos_invoices": "/api/v1/invoices",
            "staff": "/api/v1/staff",
            "inventory": "/api/v1/inventory",
            "services": "/api/v1/services",
            "retention": "/api/v1/followups",
        }
    }
