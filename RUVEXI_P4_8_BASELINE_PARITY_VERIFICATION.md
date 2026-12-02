# RUVEXI P4.8 — Baseline Parity Verification Report

- **Table-Level Parity:** `24 / 24` `0001_baseline_schema` tables present in production (`31` total = `24` baseline + `7` legacy extra tables).
- **Object-Level Parity (Columns / Constraints / Indexes):** **INCOMPLETE / BLOCKED** — Full Query 4/5/6 production catalog rows were not pasted, and no PostgreSQL rehearsal DB is available to execute `0001` parity diff.
- **Baseline Decision:** Do **not** execute `alembic stamp 0001_baseline_schema` in production until Query 4/5/6 object-level parity is verified in PostgreSQL rehearsal.
