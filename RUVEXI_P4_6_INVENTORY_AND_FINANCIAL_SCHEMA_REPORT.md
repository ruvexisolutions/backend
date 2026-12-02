# RUVEXI P4.6 — Inventory & Financial Schema Report

## A. Dual Inventory Architecture
- Production contains both `inventory` + `inventory_ledger` (actively used by `app/core/models.py` ORM) and `inventory_items` + `inventory_stock_ledger` (created by legacy `COMPLETE_SUPABASE_ALL_IN_ONE.sql:240`).
- **Recommendation:** Retain `inventory_items` and `inventory_stock_ledger` untouched during initial reconciliation; do not drop or merge without confirming zero legacy references.

## B. Financial Precision (`app/core/models.py`)
- `invoices` (`subtotal`, `discount_percent`, `discount_amount`, `tax_percent`, `cgst`, `sgst`, `tax_amount`, `grand_total`, `amount_received`, `change_given`, `refund_amount`, `points_discount`, `tip_amount`), `payments` (`amount`, `amount_received`, `change_given`), `cash_register_shifts` (`opening_float`, `cash_sales`, `upi_sales`, `card_sales`, `total_sales`, `expected_cash`, `counted_cash`, `cash_variance`), and `expenses` (`amount`) all use SQLAlchemy `FLOAT` (`double precision` in PostgreSQL).
- **Assessment:** Matches `FLOAT` in models; no immediate breaking mismatch, though future financial hardening can migrate to `NUMERIC(12,2)` in a dedicated maintenance migration.
