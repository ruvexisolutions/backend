# RUVEXI P4.2 — Supabase RLS & Multi-Tenant Security Report

## 1. Database Access Architecture
- FastAPI connects to PostgreSQL via `DATABASE_URL` (`postgres` / service role, which bypasses RLS unless `FORCE ROW LEVEL SECURITY` is applied) and enforces tenant isolation in `app/api/v1/router.py` (`get_current_user_and_salon`).
- Direct browser/Supabase client queries (if any) use Supabase JWTs (`anon` key) and are governed by Supabase PostgreSQL RLS.

## 2. UAT RLS Policy Script (`scripts/uat_rls_policies.sql`)
- Idempotently enables RLS on `salons` and all tenant-owned tables carrying `salon_id` (`users`, `customers`, `appointments`, `staff`, `services`, `inventory`, `invoices`, `follow_ups`, `feedbacks`, `wallet_transactions`, `refunds`, `ai_*`, `marketing_*`).
- Zero permissive `USING (true)` policies; enforces `salon_id = (auth.jwt() ->> 'salon_id')` and restricts destructive updates/deletes to `owner`, `SALON_MANAGER`, and `manager`.
- Intentionally avoids `FORCE ROW LEVEL SECURITY` so FastAPI's backend service connection continues working without breaking existing API flows.

## 3. Verified Backend Tenant & RBAC Enforcement (Local SQLite DB)
- Unauthenticated, invalid JWT, expired JWT, and revoked `token_version` requests return `401`.
- Salon A owner querying `/api/v1/customers?salon_id=salon_b` receives only Salon A data (`Beta Secret Client` excluded).
- Cross-tenant `PUT /api/v1/customers/cust_b_1` and `DELETE /api/v1/customers/cust_b_1` return `404`/`403`.
- Receptionist `PUT /api/v1/salon` returns `403`.
