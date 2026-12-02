# RUVEXI P4.7 — TRUNCATE & Default Privilege Remediation Report

- **Finding:** `anon`, `authenticated`, and `service_role` hold effective `TRUNCATE` privileges on all `31` public tables, and `DEFAULT PRIVILEGES` differ between `postgres` and `supabase_admin`.
- **Risk:** `anon`/`authenticated` should never hold `TRUNCATE` privileges on tenant tables; future Alembic-created tables owned by `postgres` could inherit permissive defaults if not restricted.
- **Proposed Remediation (`RUVEXI_P4_7_PRIVILEGE_REMEDIATION_PREVIEW.sql`):** Revoke `TRUNCATE` from `anon, authenticated` on all `public` tables and update `ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE TRUNCATE ON TABLES FROM anon, authenticated;` (preserving `service_role` and `supabase_admin` Supabase-managed defaults). Not executed in P4.7.
