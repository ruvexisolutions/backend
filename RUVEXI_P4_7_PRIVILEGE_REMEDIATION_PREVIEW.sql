-- =============================================================================
-- RUVEXI P4.7 — Privilege & TRUNCATE Remediation Preview (DO NOT EXECUTE HERE)
-- Purpose: Remove unnecessary TRUNCATE privileges from API roles (`anon`,
--          `authenticated`) across public tables without breaking FastAPI (`postgres`)
--          or Supabase-managed `service_role`.
-- =============================================================================

BEGIN;

DO $$
DECLARE
  r RECORD;
BEGIN
  FOR r IN
    SELECT tablename
    FROM pg_tables
    WHERE schemaname = 'public'
  LOOP
    EXECUTE format('REVOKE TRUNCATE ON TABLE public.%I FROM anon, authenticated', r.tablename);
  END LOOP;
END $$;

-- Prevent future tables created by postgres from granting TRUNCATE to anon/authenticated
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
  REVOKE TRUNCATE ON TABLES FROM anon, authenticated;

COMMIT;
