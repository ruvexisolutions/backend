# RUVEXI P4.2 — Backend UAT Runbook

1. **Provision UAT Supabase & Railway Service (Owner Action):** Create a separate Supabase UAT project and Railway UAT service; copy `.env.uat.example` values into Railway UAT variables (`RUVEXI_ENV=uat`, `UAT_EXPECTED_SUPABASE_REF`, `DATABASE_URL`, `SUPABASE_*`, `JWT_SECRET`, kill switches `false`).
2. **Apply Migrations:** `python -m alembic upgrade head` against UAT `DATABASE_URL` (expect head `0006_prr02b_trial_backfill`).
3. **Apply UAT RLS SQL:** Execute `scripts/uat_rls_policies.sql` in the UAT Supabase SQL Editor.
4. **Seed Synthetic UAT Fixtures:** Export `UAT_OWNER_PASSWORD`, `UAT_MANAGER_PASSWORD`, `UAT_RECEPTIONIST_PASSWORD` and run `python scripts/uat_seed.py`.
5. **Verify Health & Identity:** `curl -sf https://<uat-api>/health` must return HTTP `200` with `"environment": "uat"`, `"database_env": "uat"`, `"database_identity_verified": true`.
6. **Run P4 Website + Backend Integration:** Execute `npm run test:uat && npm run test:uat:browser` from the website repo.
7. **Ownership-Scoped Cleanup:** Run `python scripts/uat_cleanup.py --run-id <id> --salon-id <salon_id>` (dry-run) followed by `--execute`.
