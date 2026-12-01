# RUVEXI Production Database Migration & Recovery Runbook

## 1. Purpose
Reconciles a legacy Supabase PostgreSQL database (initialized prior to Alembic) with the current SQLAlchemy ORM schema up to `0007_reconcile_legacy_schema` without dropping tables, deleting records, or overwriting business data.

## 2. Mandatory Pre-Migration Prerequisites
1. **Verified Recoverable Backup:** Create and verify a fresh Supabase backup / Point-in-Time Recovery (PITR) restore point or `pg_dump --format=custom --no-owner` snapshot before running any DDL.
2. **Supabase Pooler Host Verification:** Ensure the connection string uses the project's actual region (`ap-southeast-1`, e.g. `aws-0-ap-southeast-1.pooler.supabase.com:6543` or direct `db.<ref>.supabase.co:5432`) and valid production credentials. Do not use `ap-south-1` for `jpkxwdwjrgerdqxjxesw`.
3. **Read-Only Data Integrity Checks:** Run aggregate read-only checks against the target database:
   - Duplicate `(salon_id, idempotency_key)` in `invoices` (must be `0` before `uq_invoices_salon_idempotency` can be applied).
   - Duplicate `(salon_id, provider_ref_id)` in `payments` (must be `0` before `uq_payments_salon_ref` can be applied).
   - Orphaned foreign keys across `users`, `invitations`, `invoices`, `payments`, `customers`, `staff`, `services`.
   - `salons` trial breakdown (`subscription_status = 'trial'` with `trial_ends_at IS NULL` and `trial_started_at IS NULL` will be marked `expired` by `0006_prr02b_trial_backfill`).
4. **Deployment & 503 Readiness Window:** While production schema is incompatible, `/health/ready` and business routes in production mode return HTTP `503`. Schedule a brief maintenance window, run `alembic upgrade head` **before** or immediately with the backend rollout, and then restart/verify `/health/ready`.
5. **Explicit Project-Owner Approval:** Obtain sign-off on the backup verification, data-integrity counts, and maintenance window.

## 3. Migration Execution Commands
Run from the backend root against the target database (`ALEMBIC_DATABASE_URL` or `DATABASE_URL`):
```bash
alembic current
alembic heads
alembic upgrade head
alembic current
```
Expected final state: `0007_reconcile_legacy_schema (head)`.

## 4. Post-Migration Validation
1. Verify `GET /health/ready` returns HTTP `200` with:
   - `ready: true`
   - `database.schema_compatible: true`
   - `migration_status.status: "current"` (`current_revision: "0007_reconcile_legacy_schema"`)
   - `scheduler.ready: true`
2. Verify `GET /health` returns HTTP `200` with `status: "healthy"`.
3. Confirm existing `salons`, `users`, `invitations`, `customers`, `invoices`, and `payments` row counts match pre-migration counts.

## 5. Recovery & Manual Remediation
- **Duplicate financial keys:** If `0002` or `0007` raises `RuntimeError: Cannot apply uq_invoices_salon_idempotency` or `uq_payments_salon_ref`, no records are deleted. Inspect the duplicate group keys, manually reconcile/deduplicate with owner approval, and re-run `alembic upgrade head`.
- **Interrupted migration:** `0001`–`0007` check table/column/index existence before altering objects, so `alembic upgrade head` can be safely re-run after resolving the underlying blocker.
- **Rollback:** Restore from the verified pre-migration PostgreSQL backup/snapshot if schema rollback is required.
