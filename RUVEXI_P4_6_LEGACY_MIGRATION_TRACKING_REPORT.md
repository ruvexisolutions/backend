# RUVEXI P4.6 — Legacy Migration Tracking Report

- **Legacy Marker Observed:** `system_migrations.key = fresh_launch_wipe_2026_11_28`; `alembic_version` is absent (`current_revision: null`).
- **Interpretation:** Production was initialized via SQL scripts (`COMPLETE_SUPABASE_ALL_IN_ONE.sql`) and `Base.metadata.create_all()` / `ensure_schema_compatibility()` rather than Alembic. `fresh_launch_wipe_2026_11_28` is an operational reset/wipe marker, **not** an Alembic schema revision.
- **`EXPECTED_ALEMBIC_HEAD` Bug:** `app/main.py:402` still sets `EXPECTED_ALEMBIC_HEAD = "0003_s2_01_ai_foundation"` instead of `"0006_prr02b_trial_backfill"`. Updating the constant alone does not migrate the database; `alembic_version` and the 13 missing tables (`0002`–`0005`) must be reconciled first.
