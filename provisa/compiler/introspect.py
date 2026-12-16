# Copyright (c) 2026 Kenneth Stott
# Canary: 9ef9a689-6ea8-4df9-b2ab-11de13bd8ff6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Query Trino INFORMATION_SCHEMA for registered table column metadata."""

# Requirements: REQ-008, REQ-018, REQ-393, REQ-413, REQ-421

import re
import time
from dataclasses import dataclass

from sqlglot import exp

from provisa.federation.trino_types import TrinoConnection, TrinoQueryError, TrinoUserError
from provisa.core.source_type_descriptor import types_with

_SAFE_IDENT = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

# REQ-923: a coordinator that is (re)starting reports SERVER_STARTING_UP for up to
# several minutes. Introspection during boot retries with backoff until the
# coordinator is query-ready rather than masking the transient state with {} or
# aborting. All other Trino errors (bad catalog, syntax) propagate immediately.
_STARTING_UP = "SERVER_STARTING_UP"


def _startup_timeout_secs() -> float:
    from provisa.core import settings_registry  # REQ-1913: the operator setting

    return settings_registry.value("engine.ready_timeout")


_STARTUP_BACKOFF_SECS = 2.0


def _validate_ident(value: str) -> str:
    if not _SAFE_IDENT.match(value):
        raise ValueError(f"Unsafe identifier: {value!r}")
    return value


def _information_schema(catalog: str, view: str, alias: str | None = None) -> exp.Table:
    """``<catalog>.information_schema.<view>`` as a table node, under ``alias`` when given."""
    table = exp.Table(
        this=exp.to_identifier(view),
        db=exp.to_identifier("information_schema"),
        catalog=exp.to_identifier(catalog),
    )
    if alias is not None:
        table.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))
    return table


def _names_the_table(schema: str, table: str, alias: str | None = None) -> list[exp.Expr]:
    """``table_schema = '<schema>'`` and ``table_name = '<table>'``, each under ``alias``."""
    return [
        exp.column("table_schema", table=alias).eq(exp.Literal.string(schema)),
        exp.column("table_name", table=alias).eq(exp.Literal.string(table)),
    ]


def _same(column: str, left: str, right: str) -> exp.Expr:
    """``<left>.<column> = <right>.<column>``."""
    return exp.column(column, table=left).eq(exp.column(column, table=right))


@dataclass(frozen=True)
class ColumnMetadata:
    column_name: str
    data_type: str
    is_nullable: bool
    # REQ-2171: the subtype the column was registered as; data_type is its base.
    subtype: str | None = None
    # REQ-1965, REQ-1961: the source's own type the column records as a hidden attribute (a native
    # array's, or a character column's: varchar(20) registered as text).
    native_type: str | None = None


def introspect_table_columns(  # REQ-008, REQ-393
    conn: TrinoConnection,
    catalog: str,
    schema: str,
    table: str,
) -> list[ColumnMetadata]:
    """Get column metadata for a single table from Trino INFORMATION_SCHEMA."""
    cat = _validate_ident(catalog)
    _validate_ident(schema)
    _validate_ident(table)
    read = (
        exp.select(exp.column("column_name"), exp.column("data_type"), exp.column("is_nullable"))
        .from_(_information_schema(cat, "columns"))
        .where(*_names_the_table(schema, table))
        .order_by(exp.column("ordinal_position"))
    )
    cur = conn.cursor()
    cur.execute(read.sql(dialect="trino"))
    return [
        ColumnMetadata(
            column_name=row[0],
            data_type=row[1].lower(),
            is_nullable=(row[2] == "YES"),
        )
        for row in cur.fetchall()
    ]


def introspect_tables(  # REQ-008, REQ-393, REQ-421
    conn: TrinoConnection | None,
    registered_tables: list[dict],
    sources: dict[str, dict],
) -> dict[int, list[ColumnMetadata]]:
    """Bulk-build column metadata for all registered tables.

    Column types are read from the authoritative ``table_columns`` store (captured at
    registration), NOT from a live catalog — so ``conn`` is unused and may be None on a
    native engine with no Trino. The parameter is kept for call-site symmetry.

    Args:
        conn: Trino connection, or None (unused — types come from the store).
        registered_tables: list of dicts from table_repo.list_all().
        sources: {source_id: source_dict} for catalog name lookup.

    Returns:
        {table_id: [ColumnMetadata]}.
    """
    import logging as _itlog
    import time as _ittime

    _intro_log = _itlog.getLogger("uvicorn.error")
    _intro_t0 = _ittime.perf_counter()
    _intro_synth_count = 0
    _intro_stored_count = 0
    _intro_total = len(registered_tables)
    _intro_log.warning("introspect_tables: %d registered tables", _intro_total)

    result: dict[int, list[ColumnMetadata]] = {}
    _GQL_TYPE_MAP = {
        "text": "varchar",
        "string": "varchar",
        "varchar": "varchar",
        "integer": "integer",
        "int": "integer",
        "float": "double",
        "number": "double",
        "double": "double",
        "boolean": "boolean",
        "json": "json",
        "jsonb": "json",
    }
    from_registration = types_with("columns_from_registration")
    for table in registered_tables:
        _src_type = sources.get(table["source_id"], {}).get("type", "")
        if _src_type in from_registration:
            # Synthesize ColumnMetadata from registered columns: no engine catalog describes a
            # table of this type (its type's ``columns_from_registration``, REQ-2251). A parameter
            # column is typed too, as a SQL table's is: its argument takes the registered type
            # (REQ-1986), so an integer parameter is an Int the schema checks, not a String the
            # remote refuses.
            result[table["id"]] = [
                ColumnMetadata(
                    column_name=c["column_name"],
                    data_type=_GQL_TYPE_MAP.get((c.get("data_type") or "text").lower(), "varchar"),
                    is_nullable=True,
                )
                for c in table.get("columns", [])
            ]
            _intro_synth_count += 1
            continue
        # SQL-catalog tables: column types are captured at registration time
        # (mapped to Trino types) and persisted in table_columns. That store is
        # authoritative — build from it; startup does NOT introspect Trino.
        result[table["id"]] = [
            ColumnMetadata(
                column_name=c["column_name"],
                data_type=(c["data_type"] or "varchar").lower(),
                is_nullable=not c.get("is_primary_key", False),
                subtype=c.get("subtype"),
                native_type=c.get("native_type"),
            )
            for c in table["columns"]
        ]
        _intro_stored_count += 1
    _intro_log.warning(
        "introspect_tables done: %d from stored types, %d synthesized, %d total in %.2fs",
        _intro_stored_count,
        _intro_synth_count,
        _intro_total,
        _ittime.perf_counter() - _intro_t0,
    )
    return result


def introspect_column_types(  # REQ-636
    conn: TrinoConnection,
    catalog: str,
    schema: str,
    table: str,
) -> dict[str, str]:
    """Return {column_name: trino_data_type} from INFORMATION_SCHEMA.COLUMNS.

    Trino normalizes each source's column types into its own type system here — unlike
    constraints, which Trino does not model. Used so config tables inherit types from
    the source and YAML need not restate `data_type`. Returns {} if the catalog exposes
    no columns for the table (e.g. the openapi connector, whose columns come from the
    spec, not a Trino catalog).
    """
    cat = _validate_ident(catalog)
    read = (
        exp.select(exp.column("column_name"), exp.column("data_type"))
        .from_(_information_schema(cat, "columns"))
        .where(*_names_the_table(schema, table))
    )
    rows = _fetch_with_startup_retry(conn, read.sql(dialect="trino"))
    return {row[0]: row[1] for row in rows}


def _fetch_with_startup_retry(conn: TrinoConnection, sql: str) -> list:
    """Execute sql, retrying only while the coordinator reports SERVER_STARTING_UP.

    REQ-923: transient boot state is retried with backoff up to the ready timeout;
    every other Trino error propagates so real failures are never masked.
    """
    deadline = time.monotonic() + _startup_timeout_secs()
    while True:
        cur = conn.cursor()
        try:
            cur.execute(sql)
            return cur.fetchall()
        except TrinoQueryError as e:
            if getattr(e, "error_name", None) != _STARTING_UP or time.monotonic() >= deadline:
                raise
            time.sleep(_STARTUP_BACKOFF_SECS)


def introspect_pk_columns(  # REQ-393, REQ-394
    conn: TrinoConnection,
    catalog: str,
    schema: str,
    table: str,
) -> set[str]:
    """Return set of column names that are part of the PRIMARY KEY constraint.

    Queries TABLE_CONSTRAINTS + KEY_COLUMN_USAGE from INFORMATION_SCHEMA.
    Returns empty set if the connector does not expose constraint metadata.
    """
    cat = _validate_ident(catalog)
    read = (
        exp.select(exp.column("column_name", table="kcu"))
        .from_(_information_schema(cat, "table_constraints", "tc"))
        .join(
            _information_schema(cat, "key_column_usage", "kcu"),
            on=exp.and_(
                _same("constraint_name", "tc", "kcu"),
                _same("table_schema", "tc", "kcu"),
                _same("table_name", "tc", "kcu"),
            ),
        )
        .where(
            exp.and_(
                *_names_the_table(schema, table, "tc"),
                exp.column("constraint_type", table="tc").eq(exp.Literal.string("PRIMARY KEY")),
            )
        )
    )
    cur = conn.cursor()
    try:
        cur.execute(read.sql(dialect="trino"))
        return {row[0] for row in cur.fetchall()}
    except TrinoUserError:
        return set()


def introspect_fk_candidates(  # REQ-018, REQ-413, REQ-415
    conn: TrinoConnection,
    catalog: str,
    schema: str,
    table: str,
) -> list[dict]:
    """Surface FK candidates from TABLE_CONSTRAINTS + KEY_COLUMN_USAGE (REQ-018).

    Returns list of {constraint_name, column_name, referenced_table, referenced_column}.
    Not all Trino connectors expose this; returns empty list if not supported.
    """
    cat = _validate_ident(catalog)
    read = (
        exp.select(
            exp.column("constraint_name", table="tc"),
            exp.column("column_name", table="kcu"),
            exp.alias_(exp.column("table_name", table="ccu"), "referenced_table"),
            exp.alias_(exp.column("column_name", table="ccu"), "referenced_column"),
        )
        .from_(_information_schema(cat, "table_constraints", "tc"))
        .join(
            _information_schema(cat, "key_column_usage", "kcu"),
            on=_same("constraint_name", "tc", "kcu"),
        )
        .join(
            _information_schema(cat, "constraint_column_usage", "ccu"),
            on=_same("constraint_name", "tc", "ccu"),
        )
        .where(
            exp.and_(
                *_names_the_table(schema, table, "tc"),
                exp.column("constraint_type", table="tc").eq(exp.Literal.string("FOREIGN KEY")),
            )
        )
    )
    cur = conn.cursor()
    try:
        cur.execute(read.sql(dialect="trino"))
        return [
            {
                "constraint_name": row[0],
                "column_name": row[1],
                "referenced_table": row[2],
                "referenced_column": row[3],
            }
            for row in cur.fetchall()
        ]
    except TrinoUserError:
        # Some connectors don't expose constraint metadata — return empty
        return []
