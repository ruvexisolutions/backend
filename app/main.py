import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import inspect, text
from app.core.database import engine, Base, SessionLocal
from app.core.seed import seed_database
from app.api.v1.router import router as api_v1_router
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
                    conn.execute(text("ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('SALON_MANAGER', 'SALON_RECEPTIONIST', 'owner', 'manager', 'receptionist', 'admin', 'MASTER_ADMIN'))"))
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

        # Customers WhatsApp opt-in / service window columns
        if "customers" in tables:
            cust_cols = [c["name"] for c in inspector.get_columns("customers")]
            true_val = "TRUE" if is_postgres else "1"
            dt_type = "TIMESTAMPTZ" if is_postgres else "DATETIME"
            with engine.begin() as conn:
                for col_name, col_type in [
                    ("whatsapp_opt_in", f"BOOLEAN DEFAULT {true_val}"),
                    ("whatsapp_marketing_opt_in", f"BOOLEAN DEFAULT {true_val}"),
                    ("whatsapp_last_inbound_at", dt_type),
                ]:
                    if col_name not in cust_cols:
                        if is_postgres:
                            conn.execute(text(f"ALTER TABLE customers ADD COLUMN IF NOT EXISTS {col_name} {col_type}"))
                        else:
                            conn.execute(text(f"ALTER TABLE customers ADD COLUMN {col_name} {col_type}"))

        # Inventory per-salon SKU uniqueness migration
        if is_postgres and "inventory" in tables:
            try:
                with engine.begin() as conn:
                    conn.execute(text("ALTER TABLE inventory DROP CONSTRAINT IF EXISTS inventory_sku_key"))
                    conn.execute(text("DROP INDEX IF EXISTS ix_inventory_sku"))
                    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_inventory_sku ON inventory (sku)"))
                    conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_inventory_salon_sku_idx ON inventory (salon_id, sku)"))
            except Exception as e_inv:
                print(f"[Inventory SKU Migration Notice] {e_inv}")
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


def seed_outlookgood9_catalog_if_empty():
    """Seeds the 125 OLG_CATALOG services for outlookgood9@gmail.com if its salon currently has 0 services."""
    db = SessionLocal()
    try:
        from app.core.models import UserModel, SalonModel, ServiceModel
        from app.core.olg_catalog import OLG_CATALOG

        target_email = "outlookgood9@gmail.com"
        salon_ids = set()
        for u in db.query(UserModel).filter(UserModel.email.ilike(target_email)).all():
            if u.salon_id:
                salon_ids.add(u.salon_id)
        for s in db.query(SalonModel).filter(SalonModel.email.ilike(target_email)).all():
            salon_ids.add(s.id)

        for sid in salon_ids:
            existing_olg_count = db.query(ServiceModel).filter(
                ServiceModel.salon_id == sid,
                ServiceModel.id.like("srv_olg_%"),
            ).count()
            if existing_olg_count == 0:
                for item in OLG_CATALOG:
                    svc_id = f"{item['id']}_{sid[-6:]}"
                    if not db.query(ServiceModel).filter(ServiceModel.id == svc_id).first():
                        db.add(ServiceModel(
                            id=svc_id,
                            salon_id=sid,
                            category=item.get("category", "Hair"),
                            name=item["name"],
                            duration_minutes=int(item.get("duration_minutes") or 30),
                            buffer_minutes=int(item.get("buffer_minutes") or 5),
                            price=float(item.get("price") or 0.0),
                            description=item.get("description", ""),
                            is_online_bookable=bool(item.get("is_online_bookable", True)),
                            is_active=bool(item.get("is_active", True)),
                            popular=bool(item.get("popular", False)),
                        ))
                db.commit()
                print(f"[OLG Catalog Seed] Seeded {len(OLG_CATALOG)} services for {target_email} (salon {sid})")
    except Exception as e:
        db.rollback()
        print(f"[OLG Catalog Seed Notice] {e}")
    finally:
        db.close()


EXPECTED_ALEMBIC_HEAD = "0007_reconcile_legacy_schema"

_SCHEDULER_REQUIRED_TABLES = (
    "salons",
    "whatsapp_message_logs",
    "whatsapp_notification_preferences",
    "marketing_campaigns",
)


def _norm_type_family(type_obj_or_str) -> tuple[str, int | None]:
    raw = str(type_obj_or_str).strip().lower()
    if "bool" in raw:
        return ("boolean", None)
    if "int" in raw:
        return ("integer", None)
    if any(k in raw for k in ("float", "double", "real", "numeric", "decimal")):
        return ("float", None)
    if any(k in raw for k in ("datetime", "timestamp")):
        return ("datetime", None)
    if "text" in raw:
        return ("text", None)
    if "char" in raw or "string" in raw:
        length = None
        if "(" in raw and ")" in raw:
            try:
                length = int(raw.split("(", 1)[1].split(")", 1)[0].split(",")[0].strip())
            except ValueError:
                length = None
        return ("string", length)
    return (raw, None)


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


def check_schema_compatibility() -> dict:
    """Read-only verification of DB connectivity, full ORM metadata parity, and scheduler dependencies."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        inspector = inspect(engine)
        is_pg = engine.dialect.name == "postgresql"
        existing_tables = set(inspector.get_table_names())
        orm_tables = Base.metadata.sorted_tables

        missing_tables: list[str] = []
        missing_columns: dict[str, list[str]] = {}
        type_mismatches: dict[str, dict[str, dict[str, str]]] = {}
        nullability_mismatches: dict[str, dict[str, dict[str, bool]]] = {}
        default_mismatches: dict[str, list[str]] = {}
        missing_foreign_keys: dict[str, list[str]] = {}
        missing_unique_constraints: dict[str, list[str]] = {}
        missing_indexes: dict[str, list[str]] = {}
        missing_check_constraints: dict[str, list[str]] = {}

        for table in orm_tables:
            tname = table.name
            if tname not in existing_tables:
                missing_tables.append(tname)
                continue

            live_cols = {c["name"]: c for c in inspector.get_columns(tname)}
            for col in table.columns:
                if col.name not in live_cols:
                    missing_columns.setdefault(tname, []).append(col.name)
                    continue
                lc = live_cols[col.name]
                orm_fam, orm_len = _norm_type_family(col.type)
                live_fam, live_len = _norm_type_family(lc.get("type"))
                if orm_fam != live_fam or (orm_fam == "string" and orm_len and live_len and live_len < orm_len):
                    type_mismatches.setdefault(tname, {})[col.name] = {
                        "orm": str(col.type),
                        "live": str(lc.get("type")),
                    }
                if not (not is_pg and col.primary_key) and bool(col.nullable) != bool(lc.get("nullable")):
                    nullability_mismatches.setdefault(tname, {})[col.name] = {
                        "orm_nullable": bool(col.nullable),
                        "live_nullable": bool(lc.get("nullable")),
                    }
                if is_pg and col.server_default is not None and lc.get("default") is None:
                    default_mismatches.setdefault(tname, []).append(col.name)

            live_fks = {
                (tuple(fk.get("constrained_columns") or []), fk.get("referred_table"), tuple(fk.get("referred_columns") or []))
                for fk in inspector.get_foreign_keys(tname)
            }
            for fk in table.foreign_keys:
                sig = ((fk.parent.name,), fk.column.table.name, (fk.column.name,))
                if sig not in live_fks:
                    missing_foreign_keys.setdefault(tname, []).append(
                        f"{fk.parent.name}->{fk.column.table.name}.{fk.column.name}"
                    )

            live_uq_colsets = {
                tuple(sorted(uq.get("column_names") or [])) for uq in inspector.get_unique_constraints(tname)
            } | {
                tuple(sorted(ix.get("column_names") or [])) for ix in inspector.get_indexes(tname) if ix.get("unique")
            }
            for uq in table.constraints:
                if uq.__class__.__name__ != "UniqueConstraint":
                    continue
                cols = sorted(c.name for c in uq.columns)
                if tuple(cols) not in live_uq_colsets:
                    missing_unique_constraints.setdefault(tname, []).append(uq.name or ",".join(cols))

            live_idxs = {ix["name"] for ix in inspector.get_indexes(tname) if ix.get("name")}
            for idx in table.indexes:
                if idx.name and idx.name not in live_idxs:
                    missing_indexes.setdefault(tname, []).append(idx.name)

        if is_pg and "users" in existing_tables:
            live_checks = {ck.get("name") for ck in inspector.get_check_constraints("users")}
            if "users_role_check" not in live_checks:
                missing_check_constraints["users"] = ["users_role_check"]

        mig = check_migration_status()
        require_alembic = engine.dialect.name != "sqlite" or _is_production_env()
        migration_version_mismatch = (mig["status"] != "current") if require_alembic else False

        scheduler_missing = [t for t in _SCHEDULER_REQUIRED_TABLES if t not in existing_tables]
        schema_ok = not (
            missing_tables
            or missing_columns
            or type_mismatches
            or nullability_mismatches
            or missing_foreign_keys
            or missing_unique_constraints
            or missing_indexes
            or missing_check_constraints
        )
        return {
            "db_connected": True,
            "schema_compatible": schema_ok,
            "missing_tables": missing_tables,
            "missing_columns": missing_columns,
            "type_mismatches": type_mismatches,
            "nullability_mismatches": nullability_mismatches,
            "default_mismatches": default_mismatches,
            "missing_foreign_keys": missing_foreign_keys,
            "missing_unique_constraints": missing_unique_constraints,
            "missing_indexes": missing_indexes,
            "missing_check_constraints": missing_check_constraints,
            "migration_version_mismatch": migration_version_mismatch,
            "scheduler_ready": len(scheduler_missing) == 0,
            "scheduler_missing_tables": scheduler_missing,
        }
    except Exception as ex:
        return {
            "db_connected": False,
            "schema_compatible": False,
            "missing_tables": [t.name for t in Base.metadata.sorted_tables],
            "missing_columns": {},
            "type_mismatches": {},
            "nullability_mismatches": {},
            "default_mismatches": {},
            "missing_foreign_keys": {},
            "missing_unique_constraints": {},
            "missing_indexes": {},
            "missing_check_constraints": {},
            "migration_version_mismatch": True,
            "scheduler_ready": False,
            "scheduler_missing_tables": list(_SCHEDULER_REQUIRED_TABLES),
            "error": type(ex).__name__,
        }


@asynccontextmanager
async def lifespan(app: FastAPI):
    is_sqlite = engine.dialect.name == "sqlite"
    is_prod = _is_production_env()
    allow_runtime_ddl = os.getenv("ALLOW_RUNTIME_SCHEMA_SYNC", "").strip().lower() == "true"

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
            print(
                f"[Database Migration Warning] Alembic state is '{mig['status']}' "
                f"(current={mig['current_revision']}, expected={mig['expected_revision']}). "
                f"Run 'alembic upgrade head' explicitly."
            )

    schema_status = check_schema_compatibility()
    app.state.schema_compatible = schema_status["schema_compatible"]
    app.state.scheduler_ready = schema_status["scheduler_ready"]

    if schema_status["schema_compatible"]:
        # Never call destructive wipe_all_data() during normal application startup.
        seed_outlookgood9_catalog_if_empty()
    else:
        print(
            "[Database Schema Incompatible] Skipping optional catalog seed. "
            f"missing_tables={schema_status['missing_tables']}, "
            f"missing_columns={schema_status['missing_columns']}"
        )

    from app.services.ai.config import AISettings
    ai_ok, ai_issues = AISettings.from_env().validate_config()
    if not ai_ok:
        print(f"[AI Config Notice] {'; '.join(ai_issues)}")

    if schema_status["scheduler_ready"]:
        whatsapp_scheduler.start()
        yield
        await whatsapp_scheduler.stop()
    else:
        print(
            "[WhatsApp Scheduler Degraded] Required tables missing "
            f"({schema_status['scheduler_missing_tables']}); scheduler polling disabled until schema is migrated."
        )
        yield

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
    if (
        _is_production_env()
        and getattr(app.state, "schema_compatible", True) is False
        and request.url.path not in ("/health", "/health/ready", "/", "/docs", "/openapi.json")
    ):
        return JSONResponse(
            status_code=503,
            content={
                "detail": "Database schema migration required before serving business operations.",
            },
        )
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

# Include v1 endpoints
app.include_router(api_v1_router)
app.include_router(whatsapp_router)
app.include_router(ai_router)
app.include_router(insights_router)
app.include_router(customer_router)
app.include_router(appointment_router)
app.include_router(inventory_router)
app.include_router(assistant_router)
app.include_router(ai_receptionist_router)
app.include_router(ai_marketing_router)
app.include_router(style_studio_router)

@app.get("/health", tags=["Health"])
async def health_check():
    """Health check endpoint used by uptime monitors and container orchestration."""
    mig = check_migration_status()
    schema = check_schema_compatibility()
    return {
        "status": "healthy" if schema["schema_compatible"] else "degraded",
        "api_process": "ok",
        "service": "Ruvexi-api",
        "version": "1.0.0",
        "migration_status": mig,
        "database": {
            "connected": schema["db_connected"],
            "schema_compatible": schema["schema_compatible"],
            "missing_tables": schema["missing_tables"],
            "missing_columns": schema["missing_columns"],
            "type_mismatches": schema["type_mismatches"],
            "nullability_mismatches": schema["nullability_mismatches"],
            "missing_foreign_keys": schema["missing_foreign_keys"],
            "missing_unique_constraints": schema["missing_unique_constraints"],
            "missing_indexes": schema["missing_indexes"],
            "missing_check_constraints": schema["missing_check_constraints"],
            "migration_version_mismatch": schema["migration_version_mismatch"],
        },
        "scheduler": {
            "ready": schema["scheduler_ready"],
            "missing_tables": schema["scheduler_missing_tables"],
        },
    }


@app.get("/health/ready", tags=["Health"])
async def readiness_check():
    """Strict readiness probe: returns 503 if DB is unreachable or schema/migrations are incompatible."""
    mig = check_migration_status()
    schema = check_schema_compatibility()
    ready = bool(
        schema["db_connected"]
        and schema["schema_compatible"]
        and not schema["migration_version_mismatch"]
    )
    payload = {
        "ready": ready,
        "api_process": "ok",
        "database": {
            "connected": schema["db_connected"],
            "schema_compatible": schema["schema_compatible"],
            "missing_tables": schema["missing_tables"],
            "missing_columns": schema["missing_columns"],
            "type_mismatches": schema["type_mismatches"],
            "nullability_mismatches": schema["nullability_mismatches"],
            "missing_foreign_keys": schema["missing_foreign_keys"],
            "missing_unique_constraints": schema["missing_unique_constraints"],
            "missing_indexes": schema["missing_indexes"],
            "missing_check_constraints": schema["missing_check_constraints"],
            "migration_version_mismatch": schema["migration_version_mismatch"],
        },
        "migration_status": mig,
        "scheduler": {
            "ready": schema["scheduler_ready"],
            "missing_tables": schema["scheduler_missing_tables"],
        },
    }
    return JSONResponse(status_code=200 if ready else 503, content=payload)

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
