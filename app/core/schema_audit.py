"""Shared read-only SQLAlchemy-vs-database schema inspection and reconciliation planner."""

from typing import Any, Dict, List, Optional, Tuple
import sqlalchemy as sa
from sqlalchemy import inspect, text


USERS_ROLE_CHECK_SQL = (
    "role IN ('SALON_MANAGER', 'SALON_RECEPTIONIST', 'owner', 'manager', 'receptionist', 'admin', 'MASTER_ADMIN')"
)


def parse_type_semantics(type_obj_or_str: Any, is_pg: bool) -> Tuple[str, Optional[int]]:
    """Normalizes column types while preserving semantically distinct PostgreSQL types."""
    raw = str(type_obj_or_str).strip().lower()
    if "bool" in raw:
        return ("boolean", None)
    if "bigint" in raw or "int8" in raw:
        return ("bigint", None)
    if "smallint" in raw or "int2" in raw:
        return ("smallint", None)
    if "int" in raw:
        return ("integer", None)
    if "numeric" in raw or "decimal" in raw:
        return ("numeric", None)
    if any(k in raw for k in ("float", "double", "real")):
        return ("float", None)
    if is_pg:
        if "timestamp with time zone" in raw or "timestamptz" in raw:
            return ("timestamptz", None)
        if "timestamp" in raw or "datetime" in raw:
            return ("timestamp", None)
    else:
        if "timestamp" in raw or "datetime" in raw:
            return ("datetime", None)
    if "jsonb" in raw:
        return ("jsonb", None)
    if "json" in raw:
        return ("json", None)
    if "text" in raw:
        return ("text", None)
    if "char" in raw or "string" in raw:
        length = None
        if "(" in raw and ")" in raw:
            try:
                length = int(raw.split("(", 1)[1].split(")", 1)[0].split(",")[0].strip())
            except ValueError:
                length = None
        return ("varchar", length)
    return (raw, None)


def _norm_default(val: Any) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    if "::" in s:
        s = s.split("::", 1)[0].strip()
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1].strip()
    low = s.lower()
    if low in ("true", "1") and low == "true":
        return "true"
    if low in ("false", "0") and low == "false":
        return "false"
    return low


def _orm_expected_default(col: sa.Column) -> Optional[str]:
    if col.server_default is not None and hasattr(col.server_default, "arg"):
        return _norm_default(col.server_default.arg)
    return None


def _get_pg_index_details(conn: Any, table_name: str) -> Dict[str, Dict[str, Any]]:
    """Queries pg_index to distinguish full unique indexes from partial unique indexes."""
    rows = conn.execute(
        text(
            """
            SELECT
                i.relname AS index_name,
                ix.indisunique AS is_unique,
                pg_get_expr(ix.indpred, ix.indrelid) AS predicate,
                ARRAY(
                    SELECT a.attname
                    FROM unnest(ix.indkey) WITH ORDINALITY AS k(attnum, ord)
                    JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
                    ORDER BY k.ord
                ) AS col_names
            FROM pg_class t
            JOIN pg_namespace n ON n.oid = t.relnamespace
            JOIN pg_index ix ON ix.indrelid = t.oid
            JOIN pg_class i ON i.oid = ix.indexrelid
            WHERE n.nspname = 'public'
              AND t.relname = :tname
              AND NOT ix.indisprimary
            """
        ),
        {"tname": table_name},
    ).fetchall()
    return {
        r[0]: {"unique": bool(r[1]), "predicate": r[2], "cols": list(r[3] or [])}
        for r in rows
    }


def inspect_orm_vs_db(bind: Any, metadata: sa.MetaData, expected_head: Optional[str] = None) -> Dict[str, Any]:
    """Full read-only comparison of live database against SQLAlchemy MetaData."""
    inspector = inspect(bind)
    is_pg = bind.dialect.name == "postgresql"
    existing_tables = set(inspector.get_table_names())

    missing_tables: List[str] = []
    missing_columns: Dict[str, List[str]] = {}
    type_mismatches: Dict[str, Dict[str, Dict[str, str]]] = {}
    nullability_mismatches: Dict[str, Dict[str, Dict[str, bool]]] = {}
    default_mismatches: Dict[str, Dict[str, Dict[str, Optional[str]]]] = {}
    primary_key_mismatches: Dict[str, Dict[str, List[str]]] = {}
    missing_foreign_keys: Dict[str, List[str]] = {}
    foreign_key_mismatches: Dict[str, List[Dict[str, Any]]] = {}
    missing_unique_constraints: Dict[str, List[str]] = {}
    missing_indexes: Dict[str, List[str]] = {}
    index_mismatches: Dict[str, List[Dict[str, Any]]] = {}
    missing_check_constraints: Dict[str, List[str]] = {}

    with bind.connect() if not hasattr(bind, "execute") else _noop_ctx(bind) as conn:
        for table in metadata.sorted_tables:
            tname = table.name
            if tname not in existing_tables:
                missing_tables.append(tname)
                continue

            # 1. Primary key exact column list
            orm_pk = [c.name for c in table.primary_key.columns]
            pk_info = inspector.get_pk_constraint(tname)
            live_pk = list(pk_info.get("constrained_columns") or []) if pk_info else []
            if orm_pk != live_pk:
                primary_key_mismatches[tname] = {"orm": orm_pk, "live": live_pk}

            # 2. Columns, types, nullability, server defaults
            live_cols = {c["name"]: c for c in inspector.get_columns(tname)}
            for col in table.columns:
                if col.name not in live_cols:
                    missing_columns.setdefault(tname, []).append(col.name)
                    continue
                lc = live_cols[col.name]
                orm_fam, orm_len = parse_type_semantics(col.type, is_pg)
                live_fam, live_len = parse_type_semantics(lc.get("type"), is_pg)
                if orm_fam != live_fam or (
                    orm_fam == "varchar" and orm_len is not None and live_len is not None and live_len != orm_len
                ):
                    type_mismatches.setdefault(tname, {})[col.name] = {
                        "orm": str(col.type),
                        "live": str(lc.get("type")),
                    }

                if not (not is_pg and col.primary_key) and bool(col.nullable) != bool(lc.get("nullable")):
                    nullability_mismatches.setdefault(tname, {})[col.name] = {
                        "orm_nullable": bool(col.nullable),
                        "live_nullable": bool(lc.get("nullable")),
                    }

                if is_pg:
                    orm_def = _orm_expected_default(col)
                    live_def = _norm_default(lc.get("default"))
                    if orm_def is not None and orm_def != live_def:
                        default_mismatches.setdefault(tname, {})[col.name] = {
                            "orm_default": orm_def,
                            "live_default": live_def,
                        }

            # 3. Foreign keys (including composite FKs and ON DELETE behavior)
            live_fk_list = inspector.get_foreign_keys(tname)
            live_fk_by_sig = {}
            for fk in live_fk_list:
                sig = (tuple(fk.get("constrained_columns") or []), fk.get("referred_table"), tuple(fk.get("referred_columns") or []))
                ondelete = (fk.get("options") or {}).get("ondelete")
                live_fk_by_sig[sig] = (ondelete or "").upper() or None

            for fkc in table.foreign_key_constraints:
                cols = tuple(el.parent.name for el in fkc.elements)
                ref_tbl = fkc.referred_table.name
                ref_cols = tuple(el.column.name for el in fkc.elements)
                orm_ondelete = (fkc.ondelete or "").upper() or None
                sig = (cols, ref_tbl, ref_cols)
                if sig not in live_fk_by_sig:
                    missing_foreign_keys.setdefault(tname, []).append(f"{','.join(cols)}->{ref_tbl}.{','.join(ref_cols)}")
                elif is_pg and orm_ondelete != live_fk_by_sig[sig]:
                    foreign_key_mismatches.setdefault(tname, []).append(
                        {"fk": f"{','.join(cols)}->{ref_tbl}", "orm_ondelete": orm_ondelete, "live_ondelete": live_fk_by_sig[sig]}
                    )

            # 4. Unique constraints & indexes (distinguish full vs partial unique indexes)
            pg_idx_details = _get_pg_index_details(conn, tname) if is_pg else {}
            live_uq_colsets = {
                tuple(sorted(uq.get("column_names") or [])) for uq in inspector.get_unique_constraints(tname)
            }
            if is_pg:
                for ix_info in pg_idx_details.values():
                    if ix_info["unique"] and ix_info["predicate"] is None:
                        live_uq_colsets.add(tuple(sorted(ix_info["cols"])))
            else:
                for ix in inspector.get_indexes(tname):
                    if ix.get("unique"):
                        live_uq_colsets.add(tuple(sorted(ix.get("column_names") or [])))

            for uq in table.constraints:
                if uq.__class__.__name__ != "UniqueConstraint":
                    continue
                cols = sorted(c.name for c in uq.columns)
                if tuple(cols) not in live_uq_colsets:
                    missing_unique_constraints.setdefault(tname, []).append(uq.name or ",".join(cols))

            live_idxs_by_name = {ix["name"]: ix for ix in inspector.get_indexes(tname) if ix.get("name")}
            for idx in table.indexes:
                if not idx.name:
                    continue
                orm_cols = [c.name for c in idx.columns]
                if idx.name not in live_idxs_by_name:
                    missing_indexes.setdefault(tname, []).append(idx.name)
                else:
                    if is_pg and idx.name in pg_idx_details:
                        det = pg_idx_details[idx.name]
                        if det["cols"] != orm_cols or det["unique"] != bool(idx.unique) or det["predicate"] is not None:
                            index_mismatches.setdefault(tname, []).append(
                                {
                                    "name": idx.name,
                                    "orm_cols": orm_cols,
                                    "live_cols": det["cols"],
                                    "orm_unique": bool(idx.unique),
                                    "live_unique": det["unique"],
                                    "live_predicate": det["predicate"],
                                }
                            )
                    else:
                        det = live_idxs_by_name[idx.name]
                        if list(det.get("column_names") or []) != orm_cols or bool(det.get("unique")) != bool(idx.unique):
                            index_mismatches.setdefault(tname, []).append(
                                {
                                    "name": idx.name,
                                    "orm_cols": orm_cols,
                                    "live_cols": list(det.get("column_names") or []),
                                    "orm_unique": bool(idx.unique),
                                    "live_unique": bool(det.get("unique")),
                                }
                            )

        if is_pg and "users" in existing_tables:
            live_checks = {ck.get("name") for ck in inspector.get_check_constraints("users")}
            if "users_role_check" not in live_checks:
                missing_check_constraints["users"] = ["users_role_check"]

    schema_ok = not (
        missing_tables
        or missing_columns
        or type_mismatches
        or nullability_mismatches
        or default_mismatches
        or primary_key_mismatches
        or missing_foreign_keys
        or foreign_key_mismatches
        or missing_unique_constraints
        or missing_indexes
        or index_mismatches
        or missing_check_constraints
    )

    return {
        "schema_compatible": schema_ok,
        "missing_tables": missing_tables,
        "missing_columns": missing_columns,
        "type_mismatches": type_mismatches,
        "nullability_mismatches": nullability_mismatches,
        "default_mismatches": default_mismatches,
        "primary_key_mismatches": primary_key_mismatches,
        "missing_foreign_keys": missing_foreign_keys,
        "foreign_key_mismatches": foreign_key_mismatches,
        "missing_unique_constraints": missing_unique_constraints,
        "missing_indexes": missing_indexes,
        "index_mismatches": index_mismatches,
        "missing_check_constraints": missing_check_constraints,
    }


class _noop_ctx:
    def __init__(self, obj: Any):
        self._obj = obj

    def __enter__(self) -> Any:
        return self._obj

    def __exit__(self, *_args: Any) -> None:
        return None
