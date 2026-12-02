# RUVEXI P4.6 — Complete Production Schema Inventory

- **Production Tables Supplied:** `31` public tables (RLS enabled on all `31`; `11` policies across `10` tables; `alembic_version` absent; `system_migrations.key = fresh_launch_wipe_2026_11_28`).
- **Expected SQLAlchemy Models (`app/core/models.py`):** `37` tables, `602` columns, `57` foreign keys, `91` indexes.
- **24 Tables Present in Both (`MATCH` at table level):** `appointments`, `branches`, `cash_register_shifts`, `customers`, `expenses`, `feedbacks`, `followups`, `inventory`, `inventory_ledger`, `invitations`, `invoices`, `otps`, `payments`, `salons`, `services`, `staff`, `users`, `whatsapp_audit_logs`, `whatsapp_connections`, `whatsapp_message_logs`, `whatsapp_messages`, `whatsapp_notification_preferences`, `whatsapp_templates`, `whatsapp_webhook_events`.
- **13 Tables `MISSING_IN_PRODUCTION`:** `refunds`, `wallet_transactions`, `ai_audit_logs`, `ai_usage_records`, `ai_receptionist_action_audits`, `ai_receptionist_conversations`, `ai_receptionist_messages`, `ai_receptionist_settings`, `marketing_campaign_events`, `marketing_campaign_offers`, `marketing_campaign_recipients`, `marketing_campaigns`, `marketing_consent_records`.
- **7 Tables `EXTRA_IN_PRODUCTION`:** `audit_logs`, `customer_formula_history`, `inventory_items`, `inventory_stock_ledger`, `service_categories`, `staff_clock_logs`, `system_migrations`.
- *Note: Per-column, per-constraint, and per-index production rows from Queries 4–6 were not pasted in full in this session and are classified `REQUIRES_MANUAL_REVIEW` prior to stamping.*
