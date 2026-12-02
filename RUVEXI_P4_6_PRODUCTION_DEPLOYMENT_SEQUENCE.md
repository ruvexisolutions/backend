# RUVEXI P4.6 — Production Deployment Sequence

1. **Pre-Deployment Gate:** Obtain Supabase backup/PITR verification + full Query 4/5/6 column/constraint outputs.
2. **Backend Code Fix:** Update `EXPECTED_ALEMBIC_HEAD` in `app/main.py:402` to `"0006_prr02b_trial_backfill"` on `feature/p4-2-uat-backend-hardening`.
3. **Database Reconciliation (Maintenance Window):** Reconcile `0001` parity, stamp `0001_baseline_schema`, run `alembic upgrade head` -> `0006_prr02b_trial_backfill`, and revoke `TRUNCATE` from `anon`/`authenticated`.
4. **Backend Deployment:** Deploy `feature/p4-2-uat-backend-hardening` to Railway with `RUVEXI_ENV=production` and verify `GET /health` & `GET /ready` return `200` (`migration_status.status == "current"`).
5. **Website Deployment:** Deploy `feature/premium-ui-ux-transformation` to Netlify production and run read-only smoke verification.
6. **Rollback:** Netlify & Railway support instant code rollback; DB rollback requires PITR/backup restore (unverified until restore drill passes) or forward-fix SQL.
