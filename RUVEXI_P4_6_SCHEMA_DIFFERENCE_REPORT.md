# RUVEXI P4.6 — Schema Difference Report

1. **Missing Tables (`13`):** All tables introduced in Alembic revisions `0002` (`refunds`, `wallet_transactions`), `0003` (`ai_usage_records`, `ai_audit_logs`), `0004` (`ai_receptionist_*`), and `0005` (`marketing_*`) are missing from the 31 production tables.
2. **Extra Legacy Tables (`7`):** `audit_logs`, `customer_formula_history`, `inventory_items`, `inventory_stock_ledger`, `service_categories`, `staff_clock_logs`, `system_migrations` exist in production outside `app/core/models.py` (retain without dropping).
3. **Intentional Non-FK Columns (`MATCH` with ORM):** `appointments.customer_id`, `appointments.staff_id`, `appointments.service_id`, `appointments.branch_id`, `customers.branch_id`, `invoices.customer_id` have `FKs: []` in `app/core/models.py` (not schema drift).
4. **Column/Constraint/Index Level (`REQUIRES_MANUAL_REVIEW`):** Full Query 4/5/6 rows are required to verify `0002` column additions on `users`/`invitations`/`invoices`/`payments` (some may exist via `ensure_schema_compatibility()`).
