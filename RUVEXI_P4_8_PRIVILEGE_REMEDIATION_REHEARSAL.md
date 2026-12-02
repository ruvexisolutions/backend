# RUVEXI P4.8 — Privilege Remediation Rehearsal Report

- **PostgreSQL Rehearsal Status:** **BLOCKED** (effective-role `REVOKE TRUNCATE` & `ALTER DEFAULT PRIVILEGES` verification requires PostgreSQL 17).
- **Change-Control Assessment (`RUVEXI_P4_7_PRIVILEGE_REMEDIATION_PREVIEW.sql`):**
  - Revokes `TRUNCATE` from `anon, authenticated` across all `public` tables and updates `ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE TRUNCATE ON TABLES FROM anon, authenticated`.
  - Preserves `service_role` and `supabase_admin` Supabase-managed privileges.
