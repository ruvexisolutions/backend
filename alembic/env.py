"""Alembic environment configuration for RUVEXI backend."""

from logging.config import fileConfig
import os
import sys
from pathlib import Path

from alembic import context
from alembic.runtime.migration import MigrationContext
from sqlalchemy import engine_from_config, pool

# Ensure backend/ is on sys.path
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.database import Base, DATABASE_URL  # noqa: E402
from app.core.schema_audit import PreflightBlockedError, run_full_chain_preflight  # noqa: E402
import app.core.models  # noqa: E402, F401 — register all ORM models

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Allow overriding URL via -x db_url=... or ALEMBIC_DATABASE_URL / DATABASE_URL
x_args = context.get_x_argument(as_dictionary=True)
target_url = (
    x_args.get("db_url")
    or os.getenv("ALEMBIC_DATABASE_URL")
    or config.get_main_option("sqlalchemy.url")
    or DATABASE_URL
)
config.set_main_option("sqlalchemy.url", target_url.replace("%", "%%"))

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        is_sqlite = connection.dialect.name == "sqlite"
        cmd_opts = getattr(config, "cmd_opts", None)
        cmd_tuple = getattr(cmd_opts, "cmd", None) if cmd_opts is not None else None
        cmd_name = ""
        if isinstance(cmd_tuple, (tuple, list)) and cmd_tuple:
            cmd_name = getattr(cmd_tuple[0], "__name__", str(cmd_tuple[0]))
        elif isinstance(cmd_tuple, str):
            cmd_name = cmd_tuple

        if cmd_name != "downgrade" and os.getenv("SKIP_MIGRATION_PREFLIGHT", "").strip().lower() != "true":
            mig_ctx = MigrationContext.configure(connection)
            current_rev = mig_ctx.get_current_revision()
            report = run_full_chain_preflight(connection, target_metadata, current_rev)
            if connection.in_transaction():
                connection.rollback()
            if not report["ok"]:
                raise PreflightBlockedError(report)

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            render_as_batch=is_sqlite,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
