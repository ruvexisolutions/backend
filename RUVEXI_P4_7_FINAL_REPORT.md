# RUVEXI P4.7 — Final Report

- **Final Verdict:** **B. CONDITIONALLY READY — SPECIFIC DISCREPANCIES REMAIN**
- **Completed in P4.7:**
  - Fixed `EXPECTED_ALEMBIC_HEAD` in `app/main.py` to resolve dynamically from Alembic `ScriptDirectory` (`"0006_prr02b_trial_backfill"`).
  - Verified Scenarios A & B in isolated SQLite dry-run (`tests/test_p4_7_migration_dry_run.py`).
  - Produced 4 non-executed SQL previews and 10 P4.7 reports without modifying production.
- **Remaining Discrepancies Before Production Execution:**
  1. Full Query 4/5/6 column/constraint/index rows needed to confirm `0001` object-level parity before stamping `0001_baseline_schema`.
  2. Live PostgreSQL clone dry-run + verified Supabase backup/PITR evidence required.
