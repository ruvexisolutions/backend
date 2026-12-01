"""Reconcile legacy production schema with full ORM metadata (V3: preflight-before-DDL, strict semantics).

Revision ID: 0007_reconcile_legacy_schema
Revises: 0006_prr02b_trial_backfill
Create Date: 2026-12-02 03:45:00
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text

from app.core.database import Base
import app.core.models  # noqa: F401
from app.core.schema_audit import (
    USERS_ROLE_CHECK_SQL,
    _orm_expected_default,
    inspect_orm_vs_db,
    parse_type_semantics,
)


revision: str = "0007_reconcile_legacy_schema"
down_revision: Union[str, Sequence[str], None] = "0006_prr02b_trial_backfill"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _explicit_orm_scalar_default(col: sa.Column, dialect_name: str) -> Optional[Any]:
    """Returns an explicit static ORM default only when semantically defined on the column."""
    if col.server_default is not None:
        return col.server_default
    if col.default is not None and not callable(col.default.arg):
        val = col.default.arg
        if isinstance(col.type, sa.Boolean) and isinstance(val, bool):
            return sa.text("true" if val else "false") if dialect_name == "postgresql" else sa.text("1" if val else "0")
        if isinstance(col.type, (sa.Integer, sa.Float)) and isinstance(val, (int, float)):
            return sa.text(str(val))
        if isinstance(col.type, (sa.String, sa.Text)) and isinstance(val, str):
            escaped = val.replace("'", "''")
            return sa.text(f"'{escaped}'")
    return None


def _plan_reconciliation(bind: Any) -> Tuple[Dict[str, Any], List[str]]:
    """Phase 1 Preflight: inspects entire schema & data integrity before any DDL is executed."""
    dialect_name = bind.dialect.name
    is_pg = dialect_name == "postgresql"
    inspector = inspect(bind)
    audit = inspect_orm_vs_db(bind, Base.metadata)
    blockers: List[str] = []

    row_counts: Dict[str, int] = {}
    for table in Base.metadata.sorted_tables:
        if inspector.has_table(table.name):
            row_counts[table.name] = int(bind.execute(text(f'SELECT COUNT(*) FROM "{table.name}"')).scalar() or 0)

    # 1. Missing non-nullable columns without explicit ORM scalar defaults
    for tname, col_names in audit["missing_columns"].items():
        table = Base.metadata.tables[tname]
        rc = row_counts.get(tname, 0)
        for cname in col_names:
            col = table.columns[cname]
            if not col.nullable and _explicit_orm_scalar_default(col, dialect_name) is None and rc > 0:
                blockers.append(
                    f"Unsafe missing NOT NULL column {tname}.{cname}: no explicit static ORM default and {rc} existing rows."
                )

    live_cols_by_table: Dict[str, set] = {}
    for tname in inspector.get_table_names():
        live_cols_by_table[tname] = {c["name"] for c in inspector.get_columns(tname)}

    # 2. Primary key mismatches
    for tname, pk_diff in audit["primary_key_mismatches"].items():
        orm_pk = pk_diff["orm"]
        live_pk = pk_diff["live"]
        live_cols = live_cols_by_table.get(tname, set())
        missing_pk_cols = [c for c in orm_pk if c not in live_cols]
        if missing_pk_cols:
            blockers.append(
                f"Primary key column(s) missing on {tname}: {missing_pk_cols} (required for PK {orm_pk})."
            )
            continue
        if live_pk:
            blockers.append(f"Primary key mismatch on {tname}: live={live_pk}, expected={orm_pk}. Manual remediation required.")
        elif orm_pk:
            null_cond = " OR ".join(f'"{c}" IS NULL' for c in orm_pk)
            grp = ", ".join(f'"{c}"' for c in orm_pk)
            null_cnt = bind.execute(text(f'SELECT COUNT(*) FROM "{tname}" WHERE {null_cond}')).scalar() or 0
            dup_cnt = bind.execute(
                text(f'SELECT COUNT(*) FROM (SELECT {grp} FROM "{tname}" GROUP BY {grp} HAVING COUNT(*) > 1) p')
            ).scalar() or 0
            if null_cnt > 0 or dup_cnt > 0:
                blockers.append(f"Missing PK on {tname}({orm_pk}) has null={null_cnt}, duplicates={dup_cnt}.")

    # 3. Type mismatches (only safe VARCHAR(N)->VARCHAR(M) widening on PG is automatic)
    for tname, cols in audit["type_mismatches"].items():
        table = Base.metadata.tables[tname]
        for cname, tdiff in cols.items():
            orm_fam, orm_len = parse_type_semantics(table.columns[cname].type, is_pg)
            live_fam, live_len = parse_type_semantics(tdiff["live"], is_pg)
            safe_varchar_widen = (
                is_pg
                and orm_fam == "varchar"
                and live_fam == "varchar"
                and orm_len is not None
                and live_len is not None
                and orm_len > live_len
            )
            if not safe_varchar_widen:
                blockers.append(
                    f"Incompatible column type on {tname}.{cname}: live={tdiff['live']}, orm={tdiff['orm']}. Manual review required."
                )

    # 4. Nullability mismatches (disallow SET NOT NULL if NULL rows exist)
    for tname, cols in audit["nullability_mismatches"].items():
        for cname, ndiff in cols.items():
            if not ndiff["orm_nullable"] and ndiff["live_nullable"]:
                null_cnt = bind.execute(
                    text(f'SELECT COUNT(*) FROM "{tname}" WHERE "{cname}" IS NULL')
                ).scalar() or 0
                if null_cnt > 0:
                    blockers.append(
                        f"Nullability mismatch on {tname}.{cname}: ORM requires NOT NULL, but {null_cnt} NULL rows exist."
                    )

    # 5. Foreign keys (missing or mismatched ON DELETE): check column existence & orphans before any DDL
    for table in Base.metadata.sorted_tables:
        tname = table.name
        if not inspector.has_table(tname):
            continue
        live_cols = live_cols_by_table.get(tname, set())
        missing_fks = set(audit["missing_foreign_keys"].get(tname, []))
        mismatched_fks = {m["fk"] for m in audit["foreign_key_mismatches"].get(tname, [])}
        if not missing_fks and not mismatched_fks:
            continue
        for fkc in table.foreign_key_constraints:
            cols = [el.parent.name for el in fkc.elements]
            ref_tbl = fkc.referred_table.name
            ref_cols = [el.column.name for el in fkc.elements]
            sig_str = f"{','.join(cols)}->{ref_tbl}.{','.join(ref_cols)}"
            short_str = f"{','.join(cols)}->{ref_tbl}"
            if sig_str not in missing_fks and short_str not in mismatched_fks:
                continue
            missing_child_cols = [c for c in cols if c not in live_cols]
            if missing_child_cols:
                continue
            if not inspector.has_table(ref_tbl):
                continue
            ref_live_cols = live_cols_by_table.get(ref_tbl, set())
            missing_parent_cols = [rc for rc in ref_cols if rc not in ref_live_cols]
            if missing_parent_cols:
                blockers.append(
                    f"Missing FK parent column(s) on {ref_tbl}: {missing_parent_cols} referenced by {tname}({','.join(cols)})."
                )
                continue
            not_null = " AND ".join(f'c."{c}" IS NOT NULL' for c in cols)
            join_on = " AND ".join(f'c."{c}" = p."{rc}"' for c, rc in zip(cols, ref_cols))
            parent_null = f'p."{ref_cols[0]}" IS NULL'
            orphans = bind.execute(
                text(f'SELECT COUNT(*) FROM "{tname}" c LEFT JOIN "{ref_tbl}" p ON {join_on} WHERE {not_null} AND {parent_null}')
            ).scalar() or 0
            if orphans > 0:
                blockers.append(
                    f"Orphaned foreign keys on {tname}({','.join(cols)}) -> {ref_tbl}({','.join(ref_cols)}): {orphans} rows."
                )

    # 6. Unique constraints and unique indexes: check column existence & duplicates before DDL
    for table in Base.metadata.sorted_tables:
        tname = table.name
        if not inspector.has_table(tname):
            continue
        live_cols = live_cols_by_table.get(tname, set())
        missing_uqs = set(audit["missing_unique_constraints"].get(tname, []))
        for uq in table.constraints:
            if uq.__class__.__name__ != "UniqueConstraint":
                continue
            cols = [c.name for c in uq.columns]
            key_label = uq.name or ",".join(cols)
            if key_label not in missing_uqs:
                continue
            missing_uq_cols = [c for c in cols if c not in live_cols]
            if missing_uq_cols:
                continue
            where_clause = " AND ".join(f'"{c}" IS NOT NULL' for c in cols)
            group_clause = ", ".join(f'"{c}"' for c in cols)
            dups = bind.execute(
                text(
                    f'SELECT COUNT(*) FROM (SELECT {group_clause} FROM "{tname}" '
                    f'WHERE {where_clause} GROUP BY {group_clause} HAVING COUNT(*) > 1) d'
                )
            ).scalar() or 0
            if dups > 0:
                blockers.append(
                    f"Cannot apply unique constraint {key_label} on {tname}: {dups} duplicate groups found."
                )

        mismatched_idx_names = {m["name"] for m in audit["index_mismatches"].get(tname, [])}
        missing_idx_names = set(audit["missing_indexes"].get(tname, []))
        for idx in table.indexes:
            if not idx.name or (idx.name not in missing_idx_names and idx.name not in mismatched_idx_names):
                continue
            cols = [c.name for c in idx.columns]
            missing_idx_cols = [c for c in cols if c not in live_cols]
            if missing_idx_cols:
                continue
            if idx.unique:
                where_clause = " AND ".join(f'"{c}" IS NOT NULL' for c in cols)
                group_clause = ", ".join(f'"{c}"' for c in cols)
                dups = bind.execute(
                    text(
                        f'SELECT COUNT(*) FROM (SELECT {group_clause} FROM "{tname}" '
                        f'WHERE {where_clause} GROUP BY {group_clause} HAVING COUNT(*) > 1) d'
                    )
                ).scalar() or 0
                if dups > 0:
                    blockers.append(
                        f"Cannot apply unique index {idx.name} on {tname}: {dups} duplicate groups found."
                    )

    # 7. Check constraints (never auto-drop conflicting/unknown check constraints)
    if is_pg:
        if "users" in audit["missing_check_constraints"]:
            users_cols = live_cols_by_table.get("users", set())
            if "role" in users_cols:
                invalid_roles = bind.execute(
                    text(f'SELECT COUNT(*) FROM "users" WHERE "role" IS NOT NULL AND NOT ({USERS_ROLE_CHECK_SQL})')
                ).scalar() or 0
                if invalid_roles > 0:
                    blockers.append(
                        f"Cannot add users_role_check: {invalid_roles} users have roles outside allowed values."
                    )
        for tname, mismatches in audit.get("check_constraint_mismatches", {}).items():
            for mm in mismatches:
                blockers.append(
                    f"Check constraint conflict/mismatch on {tname}.{mm['name']} ({mm['reason']}): "
                    f"manual review required; preflight will not auto-drop check constraints."
                )

    return audit, blockers


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    if is_offline:
        raise RuntimeError(
            "0007_reconcile_legacy_schema requires live database introspection; "
            "offline --sql generation is not supported without live schema inspection."
        )

    bind = op.get_bind()
    dialect_name = bind.dialect.name
    is_pg = dialect_name == "postgresql"

    # Phase 1: Preflight planning BEFORE any DDL
    audit, blockers = _plan_reconciliation(bind)
    if blockers:
        raise RuntimeError(
            "Schema reconciliation preflight halted before DDL; manual remediation required (no records modified):\n- "
            + "\n- ".join(blockers)
        )

    inspector = inspect(bind)

    # Phase 2: Execute safe, forward-only, idempotent DDL
    # 2.1 Create missing ORM tables
    for table in Base.metadata.sorted_tables:
        if table.name in audit["missing_tables"] and not inspector.has_table(table.name):
            table.create(bind, checkfirst=True)

    inspector = inspect(bind)

    # 2.2 Add missing columns using ONLY explicit ORM defaults
    for tname, col_names in audit["missing_columns"].items():
        table = Base.metadata.tables[tname]
        live_cols = {c["name"] for c in inspector.get_columns(tname)}
        to_add = [table.columns[c] for c in col_names if c not in live_cols]
        if to_add:
            with op.batch_alter_table(tname) as batch_op:
                for col in to_add:
                    sdef = _explicit_orm_scalar_default(col, dialect_name)
                    batch_op.add_column(
                        sa.Column(
                            col.name,
                            col.type,
                            nullable=col.nullable,
                            server_default=sdef,
                        )
                    )

    # 2.3 Primary keys (missing only; wrong PKs were already blocked in preflight)
    for tname, pk_diff in audit["primary_key_mismatches"].items():
        if not pk_diff["live"] and pk_diff["orm"] and is_pg:
            op.create_primary_key(f"pk_{tname}", tname, pk_diff["orm"])

    # 2.4 Safe VARCHAR widening, nullability, and missing/incorrect server defaults (PostgreSQL)
    if is_pg:
        for tname, cols in audit["type_mismatches"].items():
            table = Base.metadata.tables[tname]
            for cname in cols:
                target_sql = table.columns[cname].type.compile(dialect=bind.dialect)
                op.execute(text(f'ALTER TABLE "{tname}" ALTER COLUMN "{cname}" TYPE {target_sql}'))

        for tname, cols in audit["nullability_mismatches"].items():
            for cname, ndiff in cols.items():
                if ndiff["orm_nullable"] and not ndiff["live_nullable"]:
                    op.execute(text(f'ALTER TABLE "{tname}" ALTER COLUMN "{cname}" DROP NOT NULL'))
                elif not ndiff["orm_nullable"] and ndiff["live_nullable"]:
                    op.execute(text(f'ALTER TABLE "{tname}" ALTER COLUMN "{cname}" SET NOT NULL'))

        for tname, cols in audit["default_mismatches"].items():
            table = Base.metadata.tables[tname]
            for cname in cols:
                col_obj = table.columns[cname]
                orm_def = _orm_expected_default(col_obj)
                if orm_def is not None:
                    raw_arg = str(col_obj.server_default.arg)
                    op.execute(text(f'ALTER TABLE "{tname}" ALTER COLUMN "{cname}" SET DEFAULT {raw_arg}'))
                else:
                    scalar_sql = _explicit_orm_scalar_default(col_obj, dialect_name)
                    if scalar_sql is not None:
                        op.execute(text(f'ALTER TABLE "{tname}" ALTER COLUMN "{cname}" SET DEFAULT {scalar_sql}'))

    # 2.5 Foreign keys (missing or mismatched ON DELETE)
    if is_pg:
        inspector = inspect(bind)
        for table in Base.metadata.sorted_tables:
            tname = table.name
            if not inspector.has_table(tname):
                continue
            live_fk_list = inspector.get_foreign_keys(tname)
            live_fk_names_by_sig = {
                (tuple(fk.get("constrained_columns") or []), fk.get("referred_table"), tuple(fk.get("referred_columns") or [])): fk.get("name")
                for fk in live_fk_list
            }
            missing_fks = set(audit["missing_foreign_keys"].get(tname, []))
            mismatched_fks = {m["fk"] for m in audit["foreign_key_mismatches"].get(tname, [])}
            for fkc in table.foreign_key_constraints:
                cols = [el.parent.name for el in fkc.elements]
                ref_tbl = fkc.referred_table.name
                ref_cols = [el.column.name for el in fkc.elements]
                sig = (tuple(cols), ref_tbl, tuple(ref_cols))
                sig_str = f"{','.join(cols)}->{ref_tbl}.{','.join(ref_cols)}"
                short_str = f"{','.join(cols)}->{ref_tbl}"
                if short_str in mismatched_fks and sig in live_fk_names_by_sig and live_fk_names_by_sig[sig]:
                    op.drop_constraint(live_fk_names_by_sig[sig], tname, type_="foreignkey")
                    fk_name = fkc.name or f"fk_{tname}_{'_'.join(cols)}_{ref_tbl}"
                    op.create_foreign_key(fk_name, tname, ref_tbl, cols, ref_cols, ondelete=fkc.ondelete)
                elif sig_str in missing_fks and sig not in live_fk_names_by_sig:
                    fk_name = fkc.name or f"fk_{tname}_{'_'.join(cols)}_{ref_tbl}"
                    op.create_foreign_key(fk_name, tname, ref_tbl, cols, ref_cols, ondelete=fkc.ondelete)

    # 2.6 Unique constraints and indexes (recreate mismatched indexes, add missing ones)
    for table in Base.metadata.sorted_tables:
        tname = table.name
        if not inspector.has_table(tname):
            continue
        missing_uqs = set(audit["missing_unique_constraints"].get(tname, []))
        for uq in table.constraints:
            if uq.__class__.__name__ != "UniqueConstraint":
                continue
            cols = [c.name for c in uq.columns]
            key_label = uq.name or ",".join(cols)
            if key_label in missing_uqs:
                cname = uq.name or f"uq_{tname}_{'_'.join(cols)}"
                with op.batch_alter_table(tname) as batch_op:
                    batch_op.create_unique_constraint(cname, cols)

        mismatched_idx_names = {m["name"] for m in audit["index_mismatches"].get(tname, [])}
        missing_idx_names = set(audit["missing_indexes"].get(tname, []))
        for idx in table.indexes:
            if not idx.name:
                continue
            cols = [c.name for c in idx.columns]
            if idx.name in mismatched_idx_names:
                op.drop_index(idx.name, table_name=tname)
                op.create_index(idx.name, tname, cols, unique=bool(idx.unique))
            elif idx.name in missing_idx_names:
                op.create_index(idx.name, tname, cols, unique=bool(idx.unique))

    # 2.7 Check constraints
    if is_pg and "users" in audit["missing_check_constraints"]:
        op.create_check_constraint("users_role_check", "users", USERS_ROLE_CHECK_SQL)


def downgrade() -> None:
    # Forward-only, data-preserving reconciliation migration.
    pass
