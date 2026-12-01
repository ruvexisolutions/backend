"""Shared read-only SQLAlchemy-vs-database schema inspection and reconciliation planner."""

import re
from typing import Any, Dict, List, Optional, Set, Tuple
import sqlalchemy as sa
from sqlalchemy import inspect, text


USERS_ROLE_CHECK_SQL = (
    "role IN ('SALON_MANAGER', 'SALON_RECEPTIONIST', 'owner', 'manager', 'receptionist', 'admin', 'MASTER_ADMIN')"
)

ALEMBIC_REVISION_CHAIN = [
    "0001_baseline_schema",
    "0002_s1_01_to_s1_04_integrity",
    "0003_s2_01_ai_foundation",
    "0004_s2_07_ai_receptionist",
    "0005_s2_08_ai_marketing",
    "0006_prr02b_trial_backfill",
    "0007_reconcile_legacy_schema",
]


def _strip_outer_parens(expr: str) -> str:
    s = expr.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        balanced = True
        for i, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i < len(s) - 1:
                    balanced = False
                    break
        if balanced and depth == 0:
            s = s[1:-1].strip()
        else:
            break
    return s


def normalize_check_expr(expr: str) -> str:
    """Normalizes PostgreSQL pg_get_constraintdef() and SQLAlchemy check SQL for comparison."""
    s = (expr or "").strip()
    if s.upper().startswith("CHECK"):
        s = s[5:].strip()
    s = _strip_outer_parens(s)
    # Remove PostgreSQL type casts like ::character varying, ::text, ::text[], etc.
    s = re.sub(r"::(?:character varying|varchar|text|integer|bigint|smallint|numeric|boolean|int4|int8)(?:\[\])?", "", s, flags=re.IGNORECASE)
    # Strip redundant parens around bare identifiers e.g. (role) = ANY -> role = ANY
    s = re.sub(r"\(([a-zA-Z_][a-zA-Z0-9_]*)\)", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()

    # Canonicalize "<col> = ANY (ARRAY['a', 'b'])" or "<col> IN ('a', 'b')"
    any_match = re.match(
        r"^([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*ANY\s*\(\s*\(?\s*ARRAY\s*\[(.*)\]\s*\)?\s*\)$",
        s,
        flags=re.IGNORECASE,
    )
    in_match = re.match(
        r"^([a-zA-Z_][a-zA-Z0-9_]*)\s+IN\s*\((.*)\)$",
        s,
        flags=re.IGNORECASE,
    )
    if any_match or in_match:
        m = any_match or in_match
        col = m.group(1).lower()
        items_raw = m.group(2)
        items = sorted(re.findall(r"'[^']*'", items_raw))
        if items:
            return f"{col} in ({','.join(items)})"
    return s.lower()


def _get_pg_check_constraints(conn: Any, table_name: str) -> Dict[str, str]:
    rows = conn.execute(
        text(
            """
            SELECT con.conname AS constraint_name,
                   pg_get_constraintdef(con.oid, true) AS definition
            FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE con.contype = 'c'
              AND n.nspname = current_schema()
              AND c.relname = :table_name
            """
        ),
        {"table_name": table_name},
    ).mappings().all()
    return {str(r["constraint_name"]): str(r["definition"]) for r in rows}


def _expected_check_constraints_for_table(table: sa.Table) -> Dict[str, Tuple[str, Set[str]]]:
    expected: Dict[str, Tuple[str, Set[str]]] = {}
    for ck in table.constraints:
        if isinstance(ck, sa.CheckConstraint) and ck.name:
            sql_txt = str(ck.sqltext)
            cols = {c.name for c in getattr(ck, "columns", [])}
            if not cols:
                cols = {c.name for c in table.columns if re.search(rf"\b{re.escape(c.name)}\b", sql_txt)}
            expected[ck.name] = (sql_txt, cols)
    if table.name == "users":
        expected["users_role_check"] = (USERS_ROLE_CHECK_SQL, {"role"})
    return expected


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
        has_tz = bool(getattr(type_obj_or_str, "timezone", False))
        if has_tz or "timestamp with time zone" in raw or "timestamptz" in raw or "timezone=true" in raw:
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
    if isinstance(val, bool):
        return "true" if val else "false"
    s = str(val).strip()
    if "::" in s:
        s = s.split("::", 1)[0].strip()
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1].strip()
    if len(s) >= 2 and s.startswith("'") and s.endswith("'"):
        s = s[1:-1]
    low = s.lower()
    if low == "true":
        return "true"
    if low == "false":
        return "false"
    try:
        num = float(low)
        if num.is_integer():
            return str(int(num))
        return str(num)
    except ValueError:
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
    check_constraint_mismatches: Dict[str, List[Dict[str, Any]]] = {}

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
                    elif (
                        orm_def is None
                        and live_def is not None
                        and col.default is not None
                        and getattr(col.default, "is_scalar", False)
                        and not callable(col.default.arg)
                    ):
                        scalar_def = _norm_default(col.default.arg)
                        if scalar_def is not None and scalar_def != live_def:
                            default_mismatches.setdefault(tname, {})[col.name] = {
                                "orm_default": scalar_def,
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

            # 7. Check constraints (PostgreSQL pg_get_constraintdef inspection)
            if is_pg:
                expected_checks = _expected_check_constraints_for_table(table)
                live_pg_checks = _get_pg_check_constraints(conn, tname)
                expected_cols_union: Set[str] = set()
                for ck_name, (expected_sql, ck_cols) in expected_checks.items():
                    expected_cols_union |= ck_cols
                    if ck_name not in live_pg_checks:
                        missing_check_constraints.setdefault(tname, []).append(ck_name)
                    else:
                        actual_sql = live_pg_checks[ck_name]
                        if normalize_check_expr(actual_sql) != normalize_check_expr(expected_sql):
                            check_constraint_mismatches.setdefault(tname, []).append(
                                {
                                    "name": ck_name,
                                    "expected": expected_sql,
                                    "actual": actual_sql,
                                    "reason": "definition_mismatch",
                                }
                            )
                # Detect unknown/conflicting check constraints on constrained columns (never auto-dropped)
                for live_name, live_sql in live_pg_checks.items():
                    if live_name in expected_checks:
                        continue
                    for exp_name, (expected_sql, ck_cols) in expected_checks.items():
                        if any(re.search(rf"\b{re.escape(c)}\b", live_sql) for c in ck_cols):
                            if normalize_check_expr(live_sql) != normalize_check_expr(expected_sql):
                                check_constraint_mismatches.setdefault(tname, []).append(
                                    {
                                        "name": live_name,
                                        "expected_for": exp_name,
                                        "expected": expected_sql,
                                        "actual": live_sql,
                                        "reason": "conflicting_or_unknown_check_constraint",
                                    }
                                )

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
        or check_constraint_mismatches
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
        "check_constraint_mismatches": check_constraint_mismatches,
    }


class PreflightBlockedError(RuntimeError):
    """Raised when read-only preflight detects blockers before any DDL executes."""

    def __init__(self, report: Dict[str, Any]):
        self.report = report
        blockers = report.get("blockers", [])
        msg = "Migration preflight halted before DDL:\n- " + "\n- ".join(blockers)
        super().__init__(msg)


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _safe_has_default_or_backfill(table_name: str, col: sa.Column) -> bool:
    if col.default is not None or col.server_default is not None:
        return True
    # Known explicit safe defaults in 0007 for specific legacy columns
    if (table_name, col.name) in {
        ("users", "token_version"),
        ("salons", "subscription_status"),
        ("salons", "subscription_plan"),
    }:
        return True
    return False


def run_full_chain_preflight(
    bind: Any,
    metadata: sa.MetaData,
    current_rev: Optional[str],
    target_rev: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Purely read-only preflight covering pending revisions (0001..0007).
    Validates column existence BEFORE running any column-dependent SQL so
    missing columns produce precise blockers instead of UndefinedColumn errors.
    Collects all independent blockers across all tables before returning/raising.
    """
    inspector = inspect(bind)
    is_pg = bind.dialect.name == "postgresql"
    existing_tables = set(inspector.get_table_names())

    blockers: List[str] = []
    warnings: List[str] = []
    info: Dict[str, Any] = {
        "current_rev": current_rev,
        "target_rev": target_rev or ALEMBIC_REVISION_CHAIN[-1],
        "existing_table_count": len(existing_tables),
    }

    # Completely empty database (no tables yet): fresh 0001..0007 chain is safe.
    if not existing_tables:
        return {"ok": True, "blockers": blockers, "warnings": warnings, "info": info}

    # Determine pending revisions
    if current_rev is None:
        pending = list(ALEMBIC_REVISION_CHAIN)
    elif current_rev in ALEMBIC_REVISION_CHAIN:
        idx = ALEMBIC_REVISION_CHAIN.index(current_rev)
        pending = ALEMBIC_REVISION_CHAIN[idx + 1 :]
    else:
        pending = ["0007_reconcile_legacy_schema"]

    info["pending_revisions"] = pending

    # Precompute live columns & row counts once per existing ORM table
    live_cols_by_table: Dict[str, Dict[str, Dict[str, Any]]] = {}
    row_counts: Dict[str, int] = {}

    with bind.connect() if not hasattr(bind, "execute") else _noop_ctx(bind) as conn:
        for tname in existing_tables:
            live_cols_by_table[tname] = {c["name"]: c for c in inspector.get_columns(tname)}

        for table in metadata.sorted_tables:
            tname = table.name
            if tname in existing_tables:
                row_counts[tname] = int(
                    conn.execute(text(f"SELECT COUNT(*) FROM {_quote_ident(tname)}")).scalar() or 0
                )

        # Stage 0002 assumptions: explicit dependency validation & financial duplicate keys
        if "0002_s1_01_to_s1_04_integrity" in pending:
            # Parent FK targets for new tables created in 0002 (wallet_transactions, refunds)
            for parent_tbl in ("salons", "customers", "invoices"):
                if parent_tbl in existing_tables and "id" not in live_cols_by_table[parent_tbl]:
                    blockers.append(
                        f"0002_s1_01_to_s1_04_integrity preflight: existing table '{parent_tbl}' is missing required FK target column '{parent_tbl}.id' before 0002 table creation."
                    )

            if "invoices" in existing_tables:
                inv_cols = live_cols_by_table["invoices"]
                if "salon_id" not in inv_cols:
                    blockers.append(
                        "0002_s1_01_to_s1_04_integrity preflight: existing table 'invoices' is missing required column 'invoices.salon_id' "
                        "before financial duplicate-key check and uq_invoices_salon_idempotency (0002 does not add salon_id; manual remediation required before DDL)."
                    )
                if "idempotency_key" not in inv_cols:
                    info["invoices_idempotency_key_added_by_0002"] = True
                elif "salon_id" in inv_cols:
                    dups = int(
                        conn.execute(
                            text(
                                'SELECT COUNT(*) FROM ('
                                'SELECT "salon_id", "idempotency_key" FROM "invoices" '
                                'WHERE "idempotency_key" IS NOT NULL '
                                'GROUP BY "salon_id", "idempotency_key" HAVING COUNT(*) > 1'
                                ') d'
                            )
                        ).scalar()
                        or 0
                    )
                    if dups > 0:
                        blockers.append(
                            f"0002 preflight: {dups} duplicate (salon_id, idempotency_key) group(s) in invoices"
                        )

            if "payments" in existing_tables:
                pay_cols = live_cols_by_table["payments"]
                missing_pay_cols = [c for c in ("salon_id", "provider_ref_id") if c not in pay_cols]
                for mcol in missing_pay_cols:
                    blockers.append(
                        f"0002_s1_01_to_s1_04_integrity preflight: existing table 'payments' is missing required column 'payments.{mcol}' "
                        f"before financial duplicate-key check and uq_payments_salon_ref (0002 does not add {mcol} and executes before 0007; manual remediation required before DDL)."
                    )
                if not missing_pay_cols:
                    dups = int(
                        conn.execute(
                            text(
                                'SELECT COUNT(*) FROM ('
                                'SELECT "salon_id", "provider_ref_id" FROM "payments" '
                                'WHERE "provider_ref_id" IS NOT NULL '
                                'GROUP BY "salon_id", "provider_ref_id" HAVING COUNT(*) > 1'
                                ') d'
                            )
                        ).scalar()
                        or 0
                    )
                    if dups > 0:
                        blockers.append(
                            f"0002 preflight: {dups} duplicate (salon_id, provider_ref_id) group(s) in payments"
                        )

        # Stage 0004 & 0005 assumptions: FK target columns on existing parent tables
        if "0004_s2_07_ai_receptionist" in pending:
            for parent_tbl in ("salons", "users", "customers"):
                if parent_tbl in existing_tables and "id" not in live_cols_by_table[parent_tbl]:
                    blockers.append(
                        f"0004_s2_07_ai_receptionist preflight: existing table '{parent_tbl}' is missing required FK target column '{parent_tbl}.id'."
                    )
        if "0005_s2_08_ai_marketing" in pending:
            for parent_tbl in ("salons", "users", "customers", "whatsapp_templates", "whatsapp_message_logs"):
                if parent_tbl in existing_tables and "id" not in live_cols_by_table[parent_tbl]:
                    blockers.append(
                        f"0005_s2_08_ai_marketing preflight: existing table '{parent_tbl}' is missing required FK target column '{parent_tbl}.id'."
                    )

        # Stage 0006 assumptions: explicit required columns & exact read-only trial backfill impact
        if "0006_prr02b_trial_backfill" in pending and "salons" in existing_tables:
            salon_cols = live_cols_by_table["salons"]
            required_0006 = ("trial_started_at", "trial_ends_at", "subscription_status")
            missing_0006 = [c for c in required_0006 if c not in salon_cols]
            if missing_0006:
                for mcol in missing_0006:
                    blockers.append(
                        f"0006_prr02b_trial_backfill preflight: existing table 'salons' is missing required column 'salons.{mcol}' "
                        f"needed by 0006 trial backfill UPDATEs (0006 executes before 0007_reconcile_legacy_schema; manual remediation required before DDL)."
                    )
                info["salons_trial_backfill_impact"] = {
                    "eligible_for_end_date_backfill": None,
                    "would_mark_expired": None,
                    "unclassified_due_to_missing_columns": row_counts.get("salons", 0),
                    "missing_columns": missing_0006,
                }
            else:
                eligible_end_date = int(
                    conn.execute(
                        text(
                            "SELECT COUNT(*) FROM \"salons\" "
                            "WHERE LOWER(COALESCE(\"subscription_status\", '')) = 'trial' "
                            "AND \"trial_ends_at\" IS NULL AND \"trial_started_at\" IS NOT NULL"
                        )
                    ).scalar()
                    or 0
                )
                would_expire = int(
                    conn.execute(
                        text(
                            "SELECT COUNT(*) FROM \"salons\" "
                            "WHERE LOWER(COALESCE(\"subscription_status\", '')) = 'trial' "
                            "AND \"trial_ends_at\" IS NULL AND \"trial_started_at\" IS NULL"
                        )
                    ).scalar()
                    or 0
                )
                info["salons_trial_backfill_impact"] = {
                    "eligible_for_end_date_backfill": eligible_end_date,
                    "would_mark_expired": would_expire,
                    "unclassified_due_to_missing_columns": 0,
                    "missing_columns": [],
                }

        # Run ORM vs DB structural audit (never raises UndefinedColumn)
        audit = inspect_orm_vs_db(conn, metadata)
        info["audit"] = audit

        # Dependency-safe checks across all existing ORM tables
        for table in metadata.sorted_tables:
            tname = table.name
            if tname not in existing_tables:
                continue
            live_cols = live_cols_by_table[tname]
            rcount = row_counts.get(tname, 0)

            # A. Missing columns on populated tables without safe default/backfill
            for col in table.columns:
                if col.name not in live_cols:
                    if rcount > 0 and not col.nullable and not _safe_has_default_or_backfill(tname, col):
                        blockers.append(
                            f"{tname}.{col.name}: missing NOT NULL column on populated table ({rcount} rows) without safe default"
                        )

            # B. Primary key column existence & row safety
            pk_cols = [c.name for c in table.primary_key.columns]
            missing_pk_cols = [c for c in pk_cols if c not in live_cols]
            if missing_pk_cols:
                blockers.append(
                    f"{tname}: primary key column(s) missing in DB: {missing_pk_cols}"
                )
            elif tname in audit["primary_key_mismatches"]:
                live_pk = audit["primary_key_mismatches"][tname].get("live") or []
                if live_pk:
                    blockers.append(
                        f"{tname}: primary key mismatch (live={live_pk}, expected={pk_cols})"
                    )
                elif pk_cols and rcount > 0:
                    q_pk = ", ".join(_quote_ident(c) for c in pk_cols)
                    null_cond = " OR ".join(f"{_quote_ident(c)} IS NULL" for c in pk_cols)
                    pk_nulls = int(
                        conn.execute(text(f"SELECT COUNT(*) FROM {_quote_ident(tname)} WHERE {null_cond}")).scalar() or 0
                    )
                    if pk_nulls > 0:
                        blockers.append(f"{tname}: {pk_nulls} row(s) have NULL in primary key column(s) {pk_cols}")
                    pk_dups = int(
                        conn.execute(
                            text(
                                f"SELECT COUNT(*) FROM (SELECT {q_pk} FROM {_quote_ident(tname)} "
                                f"GROUP BY {q_pk} HAVING COUNT(*) > 1) d"
                            )
                        ).scalar()
                        or 0
                    )
                    if pk_dups > 0:
                        blockers.append(f"{tname}: {pk_dups} duplicate primary key group(s) on {pk_cols}")

            # C. Existing column NULLability violations (only for columns that exist in DB)
            for col_name in audit["nullability_mismatches"].get(tname, {}):
                if col_name not in live_cols:
                    continue
                col_obj = table.columns[col_name]
                if not col_obj.nullable and rcount > 0:
                    null_cnt = int(
                        conn.execute(
                            text(
                                f"SELECT COUNT(*) FROM {_quote_ident(tname)} "
                                f"WHERE {_quote_ident(col_name)} IS NULL"
                            )
                        ).scalar()
                        or 0
                    )
                    if null_cnt > 0:
                        blockers.append(
                            f"{tname}.{col_name}: {null_cnt} NULL value(s) block NOT NULL enforcement"
                        )

            # D. Foreign key column existence & orphan checks
            missing_fks = set(audit["missing_foreign_keys"].get(tname, []))
            mismatch_fks = {m["name"] for m in audit["foreign_key_mismatches"].get(tname, []) if m.get("name")}
            for fk in table.foreign_keys:
                fk_name = fk.constraint.name or f"fk_{tname}_{fk.parent.name}"
                child_col = fk.parent.name
                parent_table = fk.column.table.name
                parent_col = fk.column.name
                if child_col not in live_cols:
                    # Unsafe NOT NULL missing column on populated table is already flagged in section A;
                    # here we skip orphan SQL so missing columns never trigger UndefinedColumn.
                    warnings.append(
                        f"{tname}.{child_col}: skipped FK orphan check (column not yet present)"
                    )
                    continue
                if parent_table in existing_tables and parent_col not in live_cols_by_table.get(parent_table, {}):
                    blockers.append(
                        f"{tname}.{child_col}: missing FK parent column {parent_table}.{parent_col} required for '{fk_name}'"
                    )
                    continue
                if (fk_name in missing_fks or fk_name in mismatch_fks) and parent_table in existing_tables:
                    orphans = int(
                        conn.execute(
                            text(
                                f"SELECT COUNT(*) FROM {_quote_ident(tname)} c "
                                f"WHERE c.{_quote_ident(child_col)} IS NOT NULL "
                                f"AND NOT EXISTS (SELECT 1 FROM {_quote_ident(parent_table)} p "
                                f"WHERE p.{_quote_ident(parent_col)} = c.{_quote_ident(child_col)})"
                            )
                        ).scalar()
                        or 0
                    )
                    if orphans > 0:
                        blockers.append(
                            f"{tname}.{child_col}: {orphans} orphan row(s) referencing missing {parent_table}.{parent_col}"
                        )

            # E. Unique constraints & unique indexes column existence & duplicate checks
            missing_ucs = set(audit["missing_unique_constraints"].get(tname, []))
            for uc in table.constraints:
                if not isinstance(uc, sa.UniqueConstraint) or not uc.name:
                    continue
                uc_cols = [c.name for c in uc.columns]
                missing_uc_cols = [c for c in uc_cols if c not in live_cols]
                if missing_uc_cols:
                    # Unsafe NOT NULL missing columns are flagged in section A;
                    # skip duplicate SQL so missing columns never trigger UndefinedColumn.
                    warnings.append(
                        f"{tname}: skipped unique constraint '{uc.name}' duplicate check (missing {missing_uc_cols})"
                    )
                    continue
                if uc.name in missing_ucs and uc_cols and rcount > 0:
                    q_cols = ", ".join(_quote_ident(c) for c in uc_cols)
                    not_null = " AND ".join(f"{_quote_ident(c)} IS NOT NULL" for c in uc_cols)
                    dups = int(
                        conn.execute(
                            text(
                                f"SELECT COUNT(*) FROM (SELECT {q_cols} FROM {_quote_ident(tname)} "
                                f"WHERE {not_null} GROUP BY {q_cols} HAVING COUNT(*) > 1) d"
                            )
                        ).scalar()
                        or 0
                    )
                    if dups > 0:
                        blockers.append(
                            f"{tname}: {dups} duplicate group(s) on unique constraint '{uc.name}' ({uc_cols})"
                        )

            missing_idxs = set(audit["missing_indexes"].get(tname, []))
            mismatch_idxs = {m["name"] for m in audit["index_mismatches"].get(tname, []) if m.get("name")}
            for idx in table.indexes:
                if not idx.name:
                    continue
                idx_cols = [c.name for c in idx.columns]
                missing_idx_cols = [c for c in idx_cols if c not in live_cols]
                if missing_idx_cols:
                    warnings.append(
                        f"{tname}: skipped index '{idx.name}' duplicate check (missing {missing_idx_cols})"
                    )
                    continue
                if idx.unique and (idx.name in missing_idxs or idx.name in mismatch_idxs) and idx_cols and rcount > 0:
                    q_cols = ", ".join(_quote_ident(c) for c in idx_cols)
                    not_null = " AND ".join(f"{_quote_ident(c)} IS NOT NULL" for c in idx_cols)
                    dups = int(
                        conn.execute(
                            text(
                                f"SELECT COUNT(*) FROM (SELECT {q_cols} FROM {_quote_ident(tname)} "
                                f"WHERE {not_null} GROUP BY {q_cols} HAVING COUNT(*) > 1) d"
                            )
                        ).scalar()
                        or 0
                    )
                    if dups > 0:
                        blockers.append(
                            f"{tname}: {dups} duplicate group(s) on unique index '{idx.name}' ({idx_cols})"
                        )

            # F. Check constraints (PostgreSQL): missing cols, data rejection, conflicting defs
            if is_pg:
                expected_checks = _expected_check_constraints_for_table(table)
                for ck_name, (expected_sql, ck_cols) in expected_checks.items():
                    missing_ck_cols = sorted(c for c in ck_cols if c not in live_cols)
                    if missing_ck_cols:
                        warnings.append(
                            f"{tname}: skipped check constraint '{ck_name}' row validation (missing {missing_ck_cols})"
                        )
                        continue
                    # If constraint is missing or mismatched, verify existing rows satisfy expected_sql
                    if (
                        ck_name in audit["missing_check_constraints"].get(tname, [])
                        or any(m.get("name") == ck_name for m in audit["check_constraint_mismatches"].get(tname, []))
                    ):
                        if rcount > 0:
                            bad_rows = int(
                                conn.execute(
                                    text(
                                        f"SELECT COUNT(*) FROM {_quote_ident(tname)} "
                                        f"WHERE NOT ({expected_sql})"
                                    )
                                ).scalar()
                                or 0
                            )
                            if bad_rows > 0:
                                blockers.append(
                                    f"{tname}: {bad_rows} row(s) violate check constraint '{ck_name}' ({expected_sql})"
                                )
                for mismatch in audit["check_constraint_mismatches"].get(tname, []):
                    blockers.append(
                        f"{tname}: check constraint '{mismatch['name']}' {mismatch['reason']} "
                        f"(actual={mismatch['actual']}, expected={mismatch['expected']}); manual review required (never auto-dropped)"
                    )

    return {
        "ok": len(blockers) == 0,
        "blockers": blockers,
        "warnings": warnings,
        "info": info,
    }


class _noop_ctx:
    def __init__(self, obj: Any):
        self._obj = obj

    def __enter__(self) -> Any:
        return self._obj

    def __exit__(self, *_args: Any) -> None:
        return None
