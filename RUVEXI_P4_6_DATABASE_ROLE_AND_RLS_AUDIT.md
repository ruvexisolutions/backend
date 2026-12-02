# RUVEXI P4.6 — Database Role & RLS Audit

- **Backend Database Connection (`app/core/database.py`):** Connects via `DATABASE_URL` (`postgres` / `postgres.<ref>` Supabase database owner role).
- **RLS Bypass Behavior:** On Supabase PostgreSQL, the `postgres` role has `rolbypassrls = true` (and `FORCE ROW LEVEL SECURITY` is **not** enabled on application tables in `COMPLETE_SUPABASE_ALL_IN_ONE.sql` or `scripts/uat_rls_policies.sql`). Therefore, FastAPI database queries **bypass PostgreSQL RLS** and rely on FastAPI's application-layer `get_current_user_and_salon` + SQLAlchemy `.filter(Model.salon_id == salon.id)`.
- **Direct Supabase Client Access:** Governed by RLS policies (`tenant_isolation_*` in `COMPLETE_SUPABASE_ALL_IN_ONE.sql` and `ruvexi_uat_*` in `scripts/uat_rls_policies.sql`). Note: live `pg_roles.rolbypassrls` on production could not be queried directly from this workspace (`ENOTFOUND` on local pooler DSN).
