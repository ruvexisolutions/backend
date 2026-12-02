# RUVEXI P4.7 — Inventory, Financial & Relationship Compatibility Report

- **Dual Inventory:** `inventory` + `inventory_ledger` are actively mapped in `app/core/models.py`; `inventory_items` + `inventory_stock_ledger` are legacy SQL tables (`COMPLETE_SUPABASE_ALL_IN_ONE.sql`). Both are preserved untouched.
- **Financial Precision:** `invoices`, `payments`, `cash_register_shifts`, and `expenses` monetary columns use SQLAlchemy `FLOAT` (`double precision`), matching current backend calculations.
- **Unconstrained Foreign-Key Columns:** `appointments.customer_id`, `appointments.staff_id`, `appointments.service_id`, `appointments.branch_id`, `customers.branch_id`, and `invoices.customer_id` intentionally omit DB FKs in `app/core/models.py` to support walk-ins/nullable references.
