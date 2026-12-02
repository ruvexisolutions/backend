# RUVEXI P4.8 — RLS & Event Trigger Rehearsal Report

- **PostgreSQL Rehearsal Status:** **BLOCKED** (requires PostgreSQL 17 to execute `public.get_current_tenant_id()`, `public.rls_auto_enable()`, and `CREATE EVENT TRIGGER ensure_rls`).
- **Architecture Review Findings:**
  - `rls_auto_enable()` automatically enables RLS on newly created `public` tables during `alembic upgrade head` (`0002`–`0005`), without creating policies.
  - Because `rls_auto_enable()` catches errors and logs rather than failing DDL, any missing policy leaves the new table unreadable to non-bypass `authenticated`/`anon` roles until `RUVEXI_P4_7_RLS_REMEDIATION_PREVIEW.sql` is applied, while FastAPI (`postgres` owner role) bypasses RLS and continues operating.
