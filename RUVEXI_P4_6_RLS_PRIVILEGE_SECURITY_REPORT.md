# RUVEXI P4.6 — RLS & Privilege Security Report

- **Production RLS & Grant Facts:**
  - All `31` tables have `relrowsecurity = true`, but only `11` policies exist across `10` tables (leaving `21` RLS-enabled tables without policies for non-bypass roles).
  - `anon`, `authenticated`, and `service_role` hold effective `TRUNCATE` privileges on all `31` tables.
  - Table owner `postgres` and `service_role` bypass RLS; default privileges differ between `postgres` and `supabase_admin`.
  - `rls_auto_enable()` (`ensure_rls` event trigger) enables RLS on newly created `public` tables automatically, without creating policies.
- **Risk Assessment:**
  - `TRUNCATE` grants to `anon`/`authenticated` are overly permissive and should be revoked in a controlled hardening script (though RLS/PostgREST role permissions govern REST exposure).
  - FastAPI connects as `postgres` (bypasses RLS) and enforces tenant scope in `get_current_user_and_salon`.
- **Minimum Necessary Hardening (Do Not Execute Here):** Revoke `TRUNCATE` (and unnecessary write grants) from `anon`/`authenticated`, normalize `DEFAULT PRIVILEGES`, and add tenant policies for the remaining 21 tables before exposing any direct Supabase client queries.
