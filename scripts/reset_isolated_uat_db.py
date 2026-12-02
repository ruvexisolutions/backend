"""Developer-only clean-slate database reset utility for isolated UAT/dev databases.

NEVER exposed via HTTP/API. Unconditionally blocks production Supabase/Railway targets.
Preserves schema, constraints, indexes, and alembic_version migration history.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, List
from urllib.parse import urlparse

import sqlalchemy as sa
from sqlalchemy import create_engine, inspect, text

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.database import Base  # noqa: E402
import app.core.models  # noqa: F401, E402


DISPOSABLE_HOSTS = {"localhost", "127.0.0.1", "::1"}
FORBIDDEN_FRAGMENTS = (
    "supabase.co",
    "pooler.supabase.com",
    "jpkxwdwjrgerdqxjxesw",
    "api.ruvexisolutions.com",
    "rlwy.net",
    "railway.app",
)

# Tables intentionally preserved (migration history & system metadata)
PRESERVED_TABLES = {"alembic_version"}


def mask_db_url(db_url: str) -> str:
    if db_url.startswith("sqlite"):
        return db_url
    u = urlparse(db_url)
    host = u.hostname or ""
    port = f":{u.port}" if u.port else ""
    return f"{u.scheme}://***@{host}{port}{u.path}"


def verify_isolated_target(db_url: str, env_name: str) -> None:
    norm_env = (env_name or "").strip().lower()
    if norm_env not in {"development", "dev", "test", "uat-local"}:
        raise RuntimeError(
            f"Aborted: ENVIRONMENT={env_name!r} is not an allowed disposable environment (expected development/test)."
        )

    lower_url = (db_url or "").strip().lower()
    if not lower_url:
        raise RuntimeError("Aborted: database URL is empty.")

    for frag in FORBIDDEN_FRAGMENTS:
        if frag in lower_url:
            raise RuntimeError(
                f"SAFETY ABORT: Database URL contains forbidden production/remote host fragment {frag!r}."
            )

    if lower_url.startswith("sqlite:///"):
        return

    parsed = urlparse(db_url)
    host = (parsed.hostname or "").lower()
    if host not in DISPOSABLE_HOSTS:
        raise RuntimeError(
            f"SAFETY ABORT: Host {host!r} is not in the disposable local allowlist {sorted(DISPOSABLE_HOSTS)}."
        )


def collect_table_counts(conn: Any, table_names: List[str]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for tname in table_names:
        quoted = '"' + tname.replace('"', '""') + '"'
        counts[tname] = int(conn.execute(text(f"SELECT COUNT(*) FROM {quoted}")).scalar() or 0)
    return counts


def reset_isolated_database(
    db_url: str,
    env_name: str,
    confirm_token: str,
    backup_path: Path | None = None,
) -> Dict[str, Any]:
    """Safely deletes business records in reverse FK order while preserving schema and alembic_version."""
    verify_isolated_target(db_url, env_name)
    if confirm_token != "RESET ISOLATED UAT":
        raise RuntimeError("Aborted: explicit confirmation token 'RESET ISOLATED UAT' is required.")

    engine = create_engine(db_url)
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    # Reverse topological order from SQLAlchemy metadata so child rows are deleted before parents
    ordered_tables = [
        t.name for t in reversed(Base.metadata.sorted_tables)
        if t.name in existing_tables and t.name not in PRESERVED_TABLES
    ]

    with engine.begin() as conn:
        pre_counts = collect_table_counts(conn, ordered_tables)
        alembic_before = (
            conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            if "alembic_version" in existing_tables
            else []
        )

        if backup_path is not None:
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            backup_payload = {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "target": mask_db_url(db_url),
                "alembic_version": alembic_before,
                "pre_reset_counts": pre_counts,
            }
            backup_path.write_text(json.dumps(backup_payload, indent=2), encoding="utf-8")

        for tname in ordered_tables:
            quoted = '"' + tname.replace('"', '""') + '"'
            conn.execute(text(f"DELETE FROM {quoted}"))

        post_counts = collect_table_counts(conn, ordered_tables)
        alembic_after = (
            conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            if "alembic_version" in existing_tables
            else []
        )

    engine.dispose()
    return {
        "target": mask_db_url(db_url),
        "tables_reset": ordered_tables,
        "preserved_tables": sorted(PRESERVED_TABLES & existing_tables),
        "alembic_version_before": alembic_before,
        "alembic_version_after": alembic_after,
        "pre_counts": pre_counts,
        "post_counts": post_counts,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Safe clean-slate reset for isolated RUVEXI UAT database.")
    parser.add_argument("--db-url", default=os.getenv("DATABASE_URL", ""), help="Target isolated database URL")
    parser.add_argument("--env", default=os.getenv("ENVIRONMENT", ""), help="Explicit environment marker (development/test)")
    parser.add_argument("--confirm", default="", help="Must equal 'RESET ISOLATED UAT'")
    parser.add_argument("--backup", default="", help="Optional path for pre-reset count backup JSON")
    args = parser.parse_args()

    print(f"Target database: {mask_db_url(args.db_url)}")
    print(f"Environment: {args.env}")
    result = reset_isolated_database(
        db_url=args.db_url,
        env_name=args.env,
        confirm_token=args.confirm,
        backup_path=Path(args.backup) if args.backup else None,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
