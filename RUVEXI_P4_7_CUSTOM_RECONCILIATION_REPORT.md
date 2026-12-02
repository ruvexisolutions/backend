# RUVEXI P4.7 — Custom Reconciliation & Migration Review Report

| Revision | Objects Created / Modified | Production Compatibility & Notes |
|---|---|---|
| `0002_s1_01_to_s1_04_integrity` | Creates `refunds`, `wallet_transactions`; alters `users`, `invitations`, `invoices`, `payments` | Uses `has_tbl`/`has_col` guards; `downgrade()` drops tables/columns destructively |
| `0003_s2_01_ai_foundation` | Creates `ai_usage_records`, `ai_audit_logs` | Clean additive; `downgrade()` drops both tables |
| `0004_s2_07_ai_receptionist` | Creates 4 `ai_receptionist_*` tables | Clean additive; `downgrade()` drops all 4 |
| `0005_s2_08_ai_marketing` | Creates 5 `marketing_*` tables | Clean additive; `downgrade()` drops all 5 |
| `0006_prr02b_trial_backfill` | Backfills `trial_ends_at = trial_started_at + 7d` or marks null-start `trial` rows `expired` | Leaves `active` paid salons untouched; review any legacy `trial` salons missing `trial_started_at` before running in production |
