# RUVEXI P4.7 — Production SQL Preview Report

Four non-executed SQL preview files were generated for owner review:
1. `RUVEXI_P4_7_BASELINE_PREVIEW.sql` — Verified `0001_baseline_schema` stamp precondition (never stamp `0006` directly).
2. `RUVEXI_P4_7_RECONCILIATION_PREVIEW.sql` — `0002`–`0006` upgrade sequence preserving all 7 legacy tables.
3. `RUVEXI_P4_7_PRIVILEGE_REMEDIATION_PREVIEW.sql` — Revoke `TRUNCATE` from `anon, authenticated` + default privilege hardening.
4. `RUVEXI_P4_7_RLS_REMEDIATION_PREVIEW.sql` — Add tenant policies for RLS-enabled tables lacking policies.
