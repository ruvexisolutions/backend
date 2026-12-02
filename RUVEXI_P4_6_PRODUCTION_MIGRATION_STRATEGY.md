# RUVEXI P4.6 — Production Migration Strategy

- **Recommended Strategy:** **Option C — Custom Additive Reconciliation + Verified `0001` Baseline** (followed by normal `alembic upgrade head` through `0006_prr02b_trial_backfill`).
- **Why Not Option A (Normal Upgrade Directly):** `alembic_version` is absent and the 24 core `0001` tables already exist, so running `0001` directly without checking/stamping would fail or conflict.
- **Why Not Blind `alembic stamp 0006`:** 13 tables (`0002` `refunds`/`wallet_transactions`, `0003` `ai_*`, `0004` `ai_receptionist_*`, `0005` `marketing_*`) are **missing** in production; stamping `0006` would falsely mark missing tables as present.
- **Safe Sequence (Requires Owner Approval + Backup):**
  1. Review Query 4/5/6 outputs to confirm `0001` column/constraint parity (reconcile any missing `0001` columns via additive `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`).
  2. Stamp `0001_baseline_schema` once `0001` parity is confirmed.
  3. Run `alembic upgrade head` (`0002` -> `0006_prr02b_trial_backfill`; note `0002` uses `has_col`/`has_tbl` idempotency guards!).
  4. Update `EXPECTED_ALEMBIC_HEAD` in `app/main.py:402` to `"0006_prr02b_trial_backfill"`.
