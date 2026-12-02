# RUVEXI P4.2 — Health & Readiness Endpoint Report

- **Endpoints:** `GET /health` and `GET /ready` in `app/main.py` (`_evaluate_health_payload`)
- **Fields Returned:** `status`, `service`, `version`, `environment`, `database_env`, `database_identity_verified`, `database_connected`, `migration_status`.
- **Fail-Closed Status Codes:**
  - Returns HTTP `200` when `SELECT 1` succeeds and (if `environment == "uat"`) `database_identity_verified == True`.
  - Returns HTTP `503` (`status: "unhealthy"`) when DB connectivity fails or UAT database identity is unverified.
- **Secret Hygiene:** Zero connection strings, passwords, hostnames, tokens, or raw exception traces are exposed in responses.
