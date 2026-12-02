# RUVEXI P4.8 — Trial Backfill Verification (`0006_prr02b_trial_backfill`)

- **PostgreSQL Rehearsal Status:** **BLOCKED** (no PostgreSQL 17 instance available).
- **Code & SQLite Substitute Findings (`0006_prr02b_trial_backfill.py`):**
  - PostgreSQL branch executes `SET trial_ends_at = trial_started_at + INTERVAL '7 days'` where `LOWER(COALESCE(subscription_status, '')) = 'trial' AND trial_ends_at IS NULL AND trial_started_at IS NOT NULL`.
  - Fails closed by setting `subscription_status = 'expired'` where `trial` rows have both `trial_ends_at IS NULL AND trial_started_at IS NULL`.
  - Leaves `active` paid salons untouched. Must be rehearsed on PostgreSQL 17 with synthetic `rehearsal_salon_trial`, `rehearsal_salon_paid`, and `rehearsal_salon_legacy` rows before production approval.
