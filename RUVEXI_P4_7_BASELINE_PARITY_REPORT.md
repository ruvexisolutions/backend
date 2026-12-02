# RUVEXI P4.7 — Baseline Parity Report (`0001_baseline_schema`)

- **Table-Level Parity:** `24 / 24` core `0001_baseline_schema` tables exist in production (`100%` at table-name level; `31` total production tables = `24` baseline + `7` legacy extra tables).
- **Column / Constraint / Index Parity:** `REQUIRES_MANUAL_REVIEW` — Full Query 4/5/6 per-column, per-constraint, and per-index production rows were not pasted in full; table-name presence alone does **not** authorize `alembic stamp 0001_baseline_schema` until Query 4/5/6 rows are diffed.
- **Extra Legacy Tables (`7`, preserve untouched):** `audit_logs`, `customer_formula_history`, `inventory_items`, `inventory_stock_ledger`, `service_categories`, `staff_clock_logs`, `system_migrations` (`fresh_launch_wipe_2026_11_28` operational wipe marker, not an Alembic revision).
