# RUVEXI P4.6 — Tenant Context Implementation Audit

## 1. Search Inventory Across Backend Repository
| Symbol / Pattern | Locations Found | Usage Details |
|---|---|---|
| `get_current_tenant_id()` | `COMPLETE_SUPABASE_ALL_IN_ONE.sql` (lines 548, 564–608) | **0 occurrences in Python (`app/**/*.py`)**; SQL RLS helper using `COALESCE(current_setting('request.jwt.claims', true)::jsonb->>'salon_id', current_setting('app.current_salon_id', true))` |
| `app.current_salon_id` | `COMPLETE_SUPABASE_ALL_IN_ONE.sql:553` | **0 occurrences in Python**; FastAPI never sets `app.current_salon_id` via `set_config()` |
| `request.jwt.claims` | `COMPLETE_SUPABASE_ALL_IN_ONE.sql:552` | Used only by Supabase PostgREST RLS evaluation, not FastAPI |
| `set_config()` / `current_setting()` | `COMPLETE_SUPABASE_ALL_IN_ONE.sql:552-553` | **0 `set_config()` calls** anywhere in backend Python or SQL |

## 2. FastAPI Authentication & Membership Resolution (`app/api/v1/router.py:317-412`, `app/core/security.py:90-185`)
- **JWT Validation:** `decode_access_token` enforces `alg=HS256`, signature (`SECRET_KEY`), `exp`, `iss` (`ruvexi-api`), non-empty `sub`, and `purpose` isolation. `decode_supabase_token` uses a separate trust path (`SUPABASE_JWT_SECRET` + `expected_issuer`).
- **Membership & Tenant Resolution (`get_auth_context` / `get_current_user_and_salon`):**
  1. Looks up `UserModel.id == sub` in DB (`is_active != False`, non-empty `user.salon_id`).
  2. Enforces `token_version` (`tv`) or `sessions_revoked_at` (`iat`) revocation.
  3. Resolves `SalonModel.id == user.salon_id` from DB — never trusting client-supplied `salon_id` query params, headers, or unverified JWT `salon_id` claims.
- **SQL Risk Note in `COMPLETE_SUPABASE_ALL_IN_ONE.sql:552`:** `current_setting('request.jwt.claims', true)::jsonb` would raise `invalid input syntax for type json` if `request.jwt.claims` were ever set to empty string `''` (`NULLIF(..., '')` recommended if `get_current_tenant_id()` is updated in the future).
