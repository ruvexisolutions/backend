# RUVEXI P4.7 — Production RLS Remediation Report

- **Current State:** All `31` public tables have `relrowsecurity = true` (reinforced by `rls_auto_enable()` / `ensure_rls`), but only `11` policies exist across `10` tables (`21` tables lack policies for non-bypass roles).
- **Backend Role:** FastAPI connects as `postgres` (`rolbypassrls = true`), so FastAPI relies on `get_current_user_and_salon` + SQLAlchemy `.filter(Model.salon_id == salon.id)` rather than RLS.
- **Proposed Remediation (`RUVEXI_P4_7_RLS_REMEDIATION_PREVIEW.sql`):** Add `salon_id = public.get_current_tenant_id()` policies for the remaining tenant tables without enabling `FORCE ROW LEVEL SECURITY` (and harden `get_current_tenant_id()` with `NULLIF(..., '')` in a separate review). Not executed in P4.7.
