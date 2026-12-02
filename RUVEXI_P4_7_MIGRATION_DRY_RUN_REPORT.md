# RUVEXI P4.7 — Isolated Migration Dry-Run Report

- **Dry-Run Environment:** Isolated local SQLite substitute (`tests/test_p4_7_migration_dry_run.py`) — **not** production and **not** live PostgreSQL (limitation documented).
- **Scenarios Verified:**
  1. `test_expected_alembic_head_matches_script_directory`: Confirms `EXPECTED_ALEMBIC_HEAD` in `app/main.py` dynamically resolves to `"0006_prr02b_trial_backfill"`.
  2. `test_scenario_a_fresh_db_upgrade_to_head`: Clean DB upgrades `0001` -> `0006_prr02b_trial_backfill` cleanly.
  3. `test_scenario_b_prod_like_substitute_stamp_0001_and_upgrade`: Production-like DB (`0001` tables + `system_migrations`, `inventory_items`, `inventory_stock_ledger`, synthetic `trial` + `active` salons, no `alembic_version`) stamped at `0001_baseline_schema`, upgraded `0002` -> `0006` (and repeated `upgrade head` idempotently). Preserved all legacy tables, created all `13` missing tables (`refunds`, `wallet_transactions`, `ai_*`, `marketing_*`), backfilled `s_syn.trial_ends_at`, and left `s_paid` untouched.
