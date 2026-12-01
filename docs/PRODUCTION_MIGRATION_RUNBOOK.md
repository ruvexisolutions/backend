# RUVEXI Production Database Migration Runbook (V4)

> **Data-Preservation Policy:** Existing production business records must never be deleted, overwritten, or silently modified during schema reconciliation. `alembic stamp` is **not** a routine shortcut and must never be used to bypass `0001`–`0007` verification.

---

## Stage 1 — Read-Only Schema & Data Inspection

Before running any migration on an existing Supabase/PostgreSQL database:

1. Take a Supabase/PostgreSQL backup or point-in-time snapshot.
2. Run a read-only inspection against `DATABASE_URL`:
   ```bash
   python -c "from app.core.database import Base, engine; from app.core.schema_audit import inspect_orm_vs_db; import json; print(json.dumps(inspect_orm_vs_db(engine, Base.metadata), indent=2, default=str))"
   ```
3. Review all reported categories:
   - `missing_tables`, `missing_columns`
   - `type_mismatches`, `nullability_mismatches`, `default_mismatches`
   - `primary_key_mismatches`
   - `missing_foreign_keys`, `foreign_key_mismatches`
   - `missing_unique_constraints`, `missing_indexes`, `index_mismatches`
   - `missing_check_constraints`, `check_constraint_mismatches` (inspected via PostgreSQL `pg_get_constraintdef()`)

---

## Stage 2 — Full-Chain Preflight (Read-Only Gate Before `0001`)

`alembic/env.py` (`run_migrations_online()`) automatically executes `run_full_chain_preflight()` **before** opening a migration transaction or running `0001`–`0007`:

- When `alembic_version` is absent (unversioned legacy database), preflight validates the full `0001`–`0007` chain without creating `alembic_version`, without executing DDL, and without modifying any rows.
- Column existence is validated **before** running any duplicate, orphan, `IS NULL`, or check-constraint SQL, preventing `UndefinedColumn` crashes and collecting all independent blockers in one pass.
- Manual dry-run preflight command:
  ```bash
  python -c "from alembic.runtime.migration import MigrationContext; from app.core.database import Base, engine; from app.core.schema_audit import run_full_chain_preflight; import json; conn = engine.connect(); rev = MigrationContext.configure(conn).get_current_revision(); print(json.dumps(run_full_chain_preflight(conn, Base.metadata, rev), indent=2, default=str))"
  ```
- If `ok` is `false`, `alembic upgrade head` halts with `PreflightBlockedError` before any DDL executes. Resolve all listed blockers in Stage 6 before retrying.

---

## Stage 3 — Revisions `0001`–`0006` Execution

Once preflight passes (`ok: true`):

- `0001_baseline_schema`: Creates missing baseline tables.
- `0002_s1_01_to_s1_04_integrity`: Enforces `(salon_id, idempotency_key)` on `invoices` and `(salon_id, provider_ref_id)` on `payments`.
- `0003_s2_01_ai_foundation`, `0004_s2_07_ai_receptionist`, `0005_s2_08_ai_marketing_campaigns`: Provisions AI foundation, receptionist, and marketing tables.
- `0006_prr02b_trial_backfill`: Backfills trial dates/status on `salons` where null.

---

## Stage 4 — Revision `0007_reconcile_legacy_schema`

`0007` reconciles remaining legacy schema drift against SQLAlchemy `Base.metadata`:

- Safely adds missing nullable or explicitly defaulted columns.
- Widens `VARCHAR(N)` -> `VARCHAR(M)` (`M > N`) where safe.
- Reconciles missing/mismatched `server_default`s, foreign keys (`ON DELETE`), unique constraints, full vs partial unique indexes, and `users_role_check`.
- **Safety guarantee:** Unknown or more-restrictive check constraints are **never** automatically dropped.

Run the full chain:
```bash
alembic upgrade head
```

---

## Stage 5 — Readiness & Health Verification

1. Verify Alembic head:
   ```bash
   alembic current
   alembic heads
   ```
2. Verify `/health` and `/health/ready`:
   - `/health/ready` returns **HTTP 200** only when `db_connected`, `schema_compatible`, and `not migration_version_mismatch` are all `true`.
   - Any missing table/column, type/default/PK/FK/index/check-constraint mismatch, or Alembic version mismatch keeps `/health/ready` at **HTTP 503** (fail-closed for production business routes).

---

## Stage 6 — Recovery & Manual Remediation

If preflight halts (`PreflightBlockedError`), remediate the specific blocker without deleting valid business records:

- **Duplicate financial keys (`invoices` / `payments`):** Inspect duplicate `(salon_id, idempotency_key)` or `(salon_id, provider_ref_id)` rows and archive/deduplicate manually.
- **Orphaned foreign keys:** Re-link orphaned child rows to valid parent IDs or quarantine them before retrying.
- **Missing `NOT NULL` column on populated table without safe default:** Add the column as nullable or backfill explicit values via a controlled SQL script, then re-run preflight.
- **Check-constraint mismatch or unknown/conflicting check constraint:** Inspect `pg_get_constraintdef()` on the affected table and reconcile conflicting constraints/rows manually.
- **Never use `alembic stamp` as a routine shortcut:** Stamping skips schema verification and hides drift from `/health/ready` until runtime failures occur.
