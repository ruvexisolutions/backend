# RUVEXI P4.8 — Migration Locking & Downtime Report

- **Execution Duration:** Cannot be measured without PostgreSQL rehearsal and production table row-count/size metrics.
- **Locking Assessment (`0002`–`0006`):**
  - `0002`: `ALTER TABLE users/invitations/invoices/payments` and `CREATE UNIQUE INDEX` / `ADD CONSTRAINT` acquire `ACCESS EXCLUSIVE` / `SHARE` locks briefly (safe in a maintenance window, requires checking for duplicate values on `payments(salon_id, ref)` and `invoices(salon_id, idempotency_key)` first).
  - `0003`–`0005`: Pure `CREATE TABLE` (`11` new tables) — zero lock contention on existing tables.
  - `0006`: `UPDATE salons` acquires row-level locks on matching `trial` rows only.
- **Downtime & Recovery:** Schedule a brief maintenance window; use forward-fix SQL or PITR restore (never `alembic downgrade` due to destructive `DROP TABLE`/`DROP COLUMN` in `0002`–`0005`).
