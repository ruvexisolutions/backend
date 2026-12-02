-- =============================================================================
-- RUVEXI P4.7 — Production Baseline Preview (DO NOT EXECUTE BLINDLY)
-- Preconditions:
--   1. Verified Supabase backup / PITR snapshot exists.
--   2. Query 4/5/6 column, constraint, and index parity for 0001_baseline_schema
--      has been confirmed (or reconciled via RUVEXI_P4_7_RECONCILIATION_PREVIEW.sql).
-- =============================================================================

-- Step 1: Create Alembic tracking table if absent and stamp ONLY 0001_baseline_schema
-- (Execute via CLI after parity verification: `python -m alembic stamp 0001_baseline_schema`)
CREATE TABLE IF NOT EXISTS public.alembic_version (
    version_num VARCHAR(32) NOT NULL,
    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);

-- Stamp 0001_baseline_schema ONLY after 0001 parity is verified (never stamp 0006 directly!):
-- INSERT INTO public.alembic_version (version_num) VALUES ('0001_baseline_schema');
