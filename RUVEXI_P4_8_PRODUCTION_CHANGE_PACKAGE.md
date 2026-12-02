# RUVEXI P4.8 — Dependency-Ordered Production Change Package (Unapproved / Unexecuted)

1. **`RUVEXI_P4_7_BASELINE_PREVIEW.sql`:** Precondition: Query 4/5/6 `0001` parity confirmed + backup verified. Creates `alembic_version` and stamps `0001_baseline_schema` (Owner approval required).
2. **`RUVEXI_P4_7_RECONCILIATION_PREVIEW.sql`:** Precondition: `0001` stamped. Runs `alembic upgrade head` (`0002`–`0006_prr02b_trial_backfill`), creating 13 missing tables and preserving 7 legacy tables (Owner approval required).
3. **`RUVEXI_P4_7_PRIVILEGE_REMEDIATION_PREVIEW.sql`:** Revokes `TRUNCATE` from `anon, authenticated` on all `public` tables + `postgres` default privileges (Owner approval required).
4. **`RUVEXI_P4_7_RLS_REMEDIATION_PREVIEW.sql`:** Adds tenant policies for RLS-enabled tables lacking policies without `FORCE ROW LEVEL SECURITY` (Owner approval required).
5. **Backend & Website Deployment:** Deploy `feature/p4-2-uat-backend-hardening` (`EXPECTED_ALEMBIC_HEAD == 0006_prr02b_trial_backfill`) then `feature/premium-ui-ux-transformation`.
