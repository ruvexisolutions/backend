"""Reconcile legacy production schema with full ORM metadata (V2: types, nullability, defaults, FKs, uniques, indexes, checks).

Revision ID: 0007_reconcile_legacy_schema
Revises: 0006_prr02b_trial_backfill
Create Date: 2026-12-02 03:30:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text

from app.core.database import Base
import app.core.models  # noqa: F401


revision: str = "0007_reconcile_legacy_schema"
down_revision: Union[str, Sequence[str], None] = "0006_prr02b_trial_backfill"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_USERS_ROLE_CHECK_SQL = (
    "role IN ('SALON_MANAGER', 'SALON_RECEPTIONIST', 'owner', 'manager', 'receptionist', 'admin', 'MASTER_ADMIN')"
)


def _norm_type_family(type_obj_or_str) -> tuple[str, int | None]:
    raw = str(type_obj_or_str).strip().lower()
    if "bool" in raw:
        return ("boolean", None)
    if "int" in raw:
        return ("integer", None)
    if any(k in raw for k in ("float", "double", "real", "numeric", "decimal")):
        return ("float", None)
    if any(k in raw for k in ("datetime", "timestamp")):
        return ("datetime", None)
    if "text" in raw:
        return ("text", None)
    if "char" in raw or "string" in raw:
        length = None
        if "(" in raw and ")" in raw:
            try:
                length = int(raw.split("(", 1)[1].split(")", 1)[0].split(",")[0].strip())
            except ValueError:
                length = None
        return ("string", length)
    return (raw, None)


def _safe_server_default(col: sa.Column, dialect_name: str):
    if col.server_default is not None:
        return col.server_default
    if col.nullable:
        return None
    col_type = col.type
    if isinstance(col_type, sa.Boolean):
        default_val = col.default.arg if (col.default is not None and isinstance(col.default.arg, bool)) else False
        if dialect_name == "postgresql":
            return sa.text("true" if default_val else "false")
        return sa.text("1" if default_val else "0")
    if isinstance(col_type, sa.Integer):
        default_val = col.default.arg if (col.default is not None and isinstance(col.default.arg, int)) else 0
        return sa.text(str(default_val))
    if isinstance(col_type, sa.Float):
        default_val = col.default.arg if (col.default is not None and isinstance(col.default.arg, (int, float))) else 0.0
        return sa.text(str(default_val))
    if isinstance(col_type, sa.DateTime):
        return sa.text("CURRENT_TIMESTAMP")
    if isinstance(col_type, (sa.String, sa.Text)):
        default_val = col.default.arg if (col.default is not None and isinstance(col.default.arg, str)) else ""
        escaped = default_val.replace("'", "''")
        return sa.text(f"'{escaped}'")
    return None


def _safe_column_copy(col: sa.Column, dialect_name: str) -> sa.Column:
    server_default = _safe_server_default(col, dialect_name)
    return sa.Column(
        col.name,
        col.type,
        nullable=True if (not col.nullable and server_default is None) else col.nullable,
        server_default=server_default,
    )


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    if is_offline:
        return

    dialect_name = bind.dialect.name
    is_pg = dialect_name == "postgresql"
    inspector = inspect(bind)
    remediation_issues: list[str] = []

    # 1. Create any missing ORM tables without touching existing populated tables
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            table.create(bind, checkfirst=True)

    inspector = inspect(bind)

    # 2. Reconcile columns: missing columns, compatible type widening, nullability, defaults
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        live_cols = {c["name"]: c for c in inspector.get_columns(table.name)}

        # 2a. Add missing columns
        missing_cols = [col for col in table.columns if col.name not in live_cols]
        if missing_cols:
            with op.batch_alter_table(table.name) as batch_op:
                for col in missing_cols:
                    batch_op.add_column(_safe_column_copy(col, dialect_name))
            inspector = inspect(bind)
            live_cols = {c["name"]: c for c in inspector.get_columns(table.name)}

        # 2b. Check primary key integrity
        pk_info = inspector.get_pk_constraint(table.name)
        orm_pk_cols = [c.name for c in table.primary_key.columns]
        if orm_pk_cols and not (pk_info and pk_info.get("constrained_columns")):
            pk_col = orm_pk_cols[0]
            null_pk = bind.execute(text(f'SELECT COUNT(*) FROM "{table.name}" WHERE "{pk_col}" IS NULL')).scalar() or 0
            dup_pk = bind.execute(
                text(f'SELECT COUNT(*) FROM (SELECT "{pk_col}" FROM "{table.name}" GROUP BY "{pk_col}" HAVING COUNT(*) > 1) s')
            ).scalar() or 0
            if null_pk > 0 or dup_pk > 0:
                remediation_issues.append(
                    f"Primary key missing on {table.name}({pk_col}) and table has null={null_pk}, duplicates={dup_pk}."
                )
            elif is_pg:
                op.create_primary_key(f"pk_{table.name}", table.name, orm_pk_cols)

        # 2c. Reconcile existing column types, nullability, and server defaults
        for col in table.columns:
            if col.name not in live_cols:
                continue
            lc = live_cols[col.name]
            orm_fam, orm_len = _norm_type_family(col.type)
            live_fam, live_len = _norm_type_family(lc.get("type"))

            if orm_fam != live_fam or (orm_fam == "string" and orm_len and live_len and orm_len > live_len):
                # Allow safe string widening or integer->float widening in PostgreSQL; otherwise check/fail loudly
                safe_widen = (
                    (orm_fam == "string" and live_fam == "string" and orm_len and live_len and orm_len > live_len)
                    or (orm_fam == "text" and live_fam == "string")
                    or (orm_fam == "float" and live_fam == "integer")
                )
                if is_pg and safe_widen:
                    target_sql = col.type.compile(dialect=bind.dialect)
                    op.execute(text(f'ALTER TABLE "{table.name}" ALTER COLUMN "{col.name}" TYPE {target_sql}'))
                elif orm_fam != live_fam:
                    remediation_issues.append(
                        f"Column type mismatch on {table.name}.{col.name}: live={lc.get('type')}, orm={col.type}. Manual cast/remediation required."
                    )

            # Nullability reconciliation
            live_nullable = bool(lc.get("nullable"))
            if bool(col.nullable) != live_nullable:
                if col.nullable and not live_nullable:
                    if is_pg:
                        op.execute(text(f'ALTER TABLE "{table.name}" ALTER COLUMN "{col.name}" DROP NOT NULL'))
                elif not col.nullable and live_nullable:
                    null_cnt = bind.execute(
                        text(f'SELECT COUNT(*) FROM "{table.name}" WHERE "{col.name}" IS NULL')
                    ).scalar() or 0
                    if null_cnt > 0:
                        remediation_issues.append(
                            f"Nullability mismatch on {table.name}.{col.name}: ORM requires NOT NULL, but {null_cnt} NULL rows exist."
                        )
                    elif is_pg:
                        op.execute(text(f'ALTER TABLE "{table.name}" ALTER COLUMN "{col.name}" SET NOT NULL'))

            # Missing server default
            if is_pg and col.server_default is not None and lc.get("default") is None:
                default_sql = str(col.server_default.arg) if hasattr(col.server_default, "arg") else None
                if default_sql:
                    op.execute(text(f'ALTER TABLE "{table.name}" ALTER COLUMN "{col.name}" SET DEFAULT {default_sql}'))

    inspector = inspect(bind)

    # 3. Reconcile foreign keys (verify zero orphans before adding)
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        live_fks = {
            (tuple(fk.get("constrained_columns") or []), fk.get("referred_table"), tuple(fk.get("referred_columns") or []))
            for fk in inspector.get_foreign_keys(table.name)
        }
        for fk in table.foreign_keys:
            sig = ((fk.parent.name,), fk.column.table.name, (fk.column.name,))
            if sig in live_fks:
                continue
            orphans = bind.execute(
                text(
                    f'SELECT COUNT(*) FROM "{table.name}" c '
                    f'LEFT JOIN "{fk.column.table.name}" p ON c."{fk.parent.name}" = p."{fk.column.name}" '
                    f'WHERE c."{fk.parent.name}" IS NOT NULL AND p."{fk.column.name}" IS NULL'
                )
            ).scalar() or 0
            if orphans > 0:
                remediation_issues.append(
                    f"Cannot add FK {table.name}.{fk.parent.name} -> {fk.column.table.name}.{fk.column.name}: {orphans} orphaned rows exist."
                )
            elif is_pg:
                fk_name = fk.name or f"fk_{table.name}_{fk.parent.name}_{fk.column.table.name}"
                op.create_foreign_key(
                    fk_name,
                    table.name,
                    fk.column.table.name,
                    [fk.parent.name],
                    [fk.column.name],
                    ondelete=fk.ondelete,
                )

    inspector = inspect(bind)

    # 4. Reconcile unique constraints and unique/non-unique indexes (verify zero duplicates first)
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        live_uqs = {uq["name"] for uq in inspector.get_unique_constraints(table.name) if uq.get("name")}
        live_uq_colsets = {
            tuple(sorted(uq.get("column_names") or [])) for uq in inspector.get_unique_constraints(table.name)
        } | {
            tuple(sorted(ix.get("column_names") or [])) for ix in inspector.get_indexes(table.name) if ix.get("unique")
        }

        for uq in table.constraints:
            if uq.__class__.__name__ != "UniqueConstraint":
                continue
            cols = [c.name for c in uq.columns]
            if (uq.name and uq.name in live_uqs) or tuple(sorted(cols)) in live_uq_colsets:
                continue
            where_clause = " AND ".join(f'"{c}" IS NOT NULL' for c in cols)
            group_clause = ", ".join(f'"{c}"' for c in cols)
            dups = bind.execute(
                text(
                    f'SELECT COUNT(*) FROM (SELECT {group_clause} FROM "{table.name}" '
                    f'WHERE {where_clause} GROUP BY {group_clause} HAVING COUNT(*) > 1) d'
                )
            ).scalar() or 0
            if dups > 0:
                remediation_issues.append(
                    f"Cannot apply unique constraint {uq.name or cols} on {table.name}: {dups} duplicate groups found."
                )
            else:
                cname = uq.name or f"uq_{table.name}_{'_'.join(cols)}"
                with op.batch_alter_table(table.name) as batch_op:
                    batch_op.create_unique_constraint(cname, cols)

        inspector = inspect(bind)
        existing_idxs = {idx["name"] for idx in inspector.get_indexes(table.name)}
        for idx in table.indexes:
            if not idx.name or idx.name in existing_idxs:
                continue
            cols = [c.name for c in idx.columns]
            if idx.unique:
                where_clause = " AND ".join(f'"{c}" IS NOT NULL' for c in cols)
                group_clause = ", ".join(f'"{c}"' for c in cols)
                dups = bind.execute(
                    text(
                        f'SELECT COUNT(*) FROM (SELECT {group_clause} FROM "{table.name}" '
                        f'WHERE {where_clause} GROUP BY {group_clause} HAVING COUNT(*) > 1) d'
                    )
                ).scalar() or 0
                if dups > 0:
                    remediation_issues.append(
                        f"Cannot apply unique index {idx.name} on {table.name}: {dups} duplicate groups found."
                    )
                    continue
            op.create_index(idx.name, table.name, cols, unique=bool(idx.unique))

    # 5. Reconcile users_role_check constraint safely on PostgreSQL
    if is_pg and inspector.has_table("users"):
        live_checks = {ck.get("name") for ck in inspector.get_check_constraints("users")}
        if "users_role_check" not in live_checks:
            invalid_roles = bind.execute(
                text(f'SELECT COUNT(*) FROM "users" WHERE "role" IS NOT NULL AND NOT ({_USERS_ROLE_CHECK_SQL})')
            ).scalar() or 0
            if invalid_roles > 0:
                remediation_issues.append(
                    f"Cannot add users_role_check: {invalid_roles} users have legacy roles outside allowed values."
                )
            else:
                op.create_check_constraint("users_role_check", "users", _USERS_ROLE_CHECK_SQL)

    if remediation_issues:
        raise RuntimeError(
            "Schema reconciliation halted; manual data remediation required (no records deleted):\n- "
            + "\n- ".join(remediation_issues)
        )


def downgrade() -> None:
    # Forward-only, data-preserving reconciliation migration.
    pass
