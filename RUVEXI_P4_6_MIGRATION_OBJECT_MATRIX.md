# RUVEXI P4.6 — Migration Object Matrix

| Revision ID | Parent | Expected Tables Created / Modified | Production Status |
|---|---|---|---|
| `0001_baseline_schema` | `None` | Core 24 tables (`salons`, `users`, `customers`, `appointments`, `invoices`, `payments`, `staff`, `services`, `inventory`, etc.) | **Present at table level** (column/constraint parity `REQUIRES_MANUAL_REVIEW` via Query 4/5) |
| `0002_s1_01_to_s1_04_integrity` | `0001_baseline_schema` | Creates `refunds`, `wallet_transactions`; alters `users`, `invitations`, `invoices`, `payments` | **MISSING_IN_PRODUCTION** (`refunds` & `wallet_transactions` absent) |
| `0003_s2_01_ai_foundation` | `0002_s1_01_to_s1_04_integrity` | Creates `ai_usage_records`, `ai_audit_logs` | **MISSING_IN_PRODUCTION** |
| `0004_s2_07_ai_receptionist` | `0003_s2_01_ai_foundation` | Creates 4 `ai_receptionist_*` tables | **MISSING_IN_PRODUCTION** |
| `0005_s2_08_ai_marketing` | `0004_s2_07_ai_receptionist` | Creates 5 `marketing_*` tables | **MISSING_IN_PRODUCTION** |
| `0006_prr02b_trial_backfill` | `0005_s2_08_ai_marketing` | Idempotent `UPDATE salons` trial backfill | **PENDING** |
