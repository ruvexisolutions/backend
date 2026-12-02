# RUVEXI P4.7 — Backup & Rollback Plan

- **Backup Prerequisites (Owner Evidence Required Before Migration):** Latest Supabase backup timestamp, retention window, PITR status, and a verified restore drill in an isolated environment (backup restoration is **unverified** until a restore drill passes).
- **Application Rollback:** Netlify (`website`) and Railway (`backend`) support fast image/deploy rollback, **but code rollback does not reverse database migrations**.
- **Migration Rollback:** Revisions `0002`–`0005` `downgrade()` functions drop tables/columns destructively; prefer forward-fix SQL or PITR restore over running `alembic downgrade` in production.
