# RUVEXI P4.6 — Connection Pool Isolation Report

## 1. SQLAlchemy Pooling & Session Lifecycle (`app/core/database.py:39-54`)
- `engine = create_engine(DATABASE_URL, connect_args=connect_args, pool_pre_ping=True, echo=False)` (default SQLAlchemy `QueuePool` for PostgreSQL).
- `get_db()` yields a fresh request-scoped `SessionLocal()` (`autocommit=False, autoflush=False`) and guarantees `db.close()` in `finally:`, rolling back any uncommitted transaction before returning the DBAPI connection to the pool.
- Because FastAPI **never** executes `set_config('app.current_salon_id', ..., false)` (session-level GUC), there is **zero** session-level tenant context carryover between pooled or concurrent requests. (If session-level GUCs are ever introduced in the future, they must use transaction-local `set_config(..., true)` inside `BEGIN`/`COMMIT`.)

## 2. Local Verification (`tests/test_p4_6_tenant_context_isolation.py`)
| Test Case | Scope | Result |
|---|---|---|
| `test_connection_reuse_after_failed_request_isolates_tenants` | `QueuePool(pool_size=2)`: Salon A -> failed Salon B write -> Salon B read | **PASS** |
| `test_concurrent_salon_a_and_b_requests_never_leak` | `ThreadPoolExecutor(max_workers=8)`, 24 concurrent Salon A/B requests | **PASS** |
| `test_forged_jwt_claims_and_unauthorized_salon_switching_rejected` | Forged `salon_id` JWT claim, `?salon_id=salon_b`, `X-Salon-Id: salon_b`, bad `iss`/no `sub`/`alg=none`/bad sig | **PASS** |
