# Copyright (c) 2026 Kenneth Stott
# Canary: a3f8d1e2-6b4c-4f9a-8d2e-1c7b5a9f3e60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ClickHouse native landing terminals (REQ-1730/REQ-1633): the DDL/type-mapping/land helpers
``ClickHouseFederationRuntime.reconcile_replica``/``land_table`` are built on. ClickHouse had
neither terminal before this — REQ-1633's own audit flagged it as one of only two engines
(ClickHouse, MssqlWarehouseRuntime) implementing none of the three landing terminals at all.

``_CHBackend.command()`` (clickhouse_runtime.py) takes a bare SQL string, no bind parameters — every
value below is formatted as a SQL literal directly into the statement, unlike the DBAPI-parameterized
stores (Snowflake/BigQuery/Databricks) that hand a cursor a separate params tuple.
"""

from __future__ import annotations
from provisa.compiler.sql_literals import UnencodableLiteral

import datetime
import decimal
import json
import re
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp
from sqlglot.optimizer.scope import build_scope

from provisa.core.ir_types import to_ir
from provisa.federation.clickhouse_quoting import ch_ident
from provisa.federation.replica_decimals import Size, declared_size, resized, sizes_checked
from provisa.federation.sql_nodes import columns as column_nodes
from provisa.federation.sql_nodes import decimal_type, drop_table
from provisa.federation.sql_nodes import schema as schema_node
from provisa.federation.sql_nodes import table as table_node

if TYPE_CHECKING:
    from provisa.federation.clickhouse_runtime import _CHBackend

# (database, table) — ClickHouse is a flat namespace (module doc, clickhouse_runtime.py): there is
# no catalog/schema split, so a landed replica's physical address is just these two parts.
Parts = tuple[str, str]

# IR type -> ClickHouse column type. A landed replica carries the source's own values; integers and
# decimals map to a safe wide ClickHouse type. JSON lands as String (ClickHouse's own JSON type is
# still experimental as of 24.3, the pinned demo image) — never silently narrowed.
_IR_TO_CLICKHOUSE: dict[str, str] = {
    "smallint": "Nullable(Int16)",
    "integer": "Nullable(Int32)",
    "bigint": "Nullable(Int64)",
    "text": "Nullable(String)",
    "boolean": "Nullable(Bool)",
    "float": "Nullable(Float32)",
    "double": "Nullable(Float64)",
    "numeric": "Nullable(Decimal(38, 9))",
    "date": "Nullable(Date)",
    "timestamp": "Nullable(DateTime64(3))",
    "timestamptz": "Nullable(DateTime64(6, 'UTC'))",  # REQ-2050: an instant
    "time": "Nullable(String)",
    "uuid": "Nullable(UUID)",
    "bytea": "Nullable(String)",
    "json": "Nullable(String)",
}


def ddl_type(ir_type: str) -> str:
    """ClickHouse column type for a canonical IR type name — raises on an unknown type (never a
    silent widen), mirroring the store-DDL discipline of the other engines' own ``ddl_type``. A
    decimal keeps its declared size (REQ-826)."""
    size = declared_size(ir_type, "clickhouse")
    if size is not None:
        return _ch(decimal_type(*size))
    canonical = to_ir(ir_type)
    ch_type = _IR_TO_CLICKHOUSE.get(canonical)
    if ch_type is None:
        raise ValueError(
            f"no ClickHouse type mapping for IR type {ir_type!r} (canonical {canonical!r})"
        )
    return ch_type


def native_column(values: list[Any], ir_type: str) -> list[Any]:
    """A column of batch values as the native driver's column type takes them: a ``numeric``
    carried as text becomes a Decimal, a ``double`` carried as a Decimal (a source's decimal with
    no declared size, REQ-826) a float, a ``uuid`` carried as text a UUID; every other IR type
    already arrives as the Python value its ClickHouse column accepts."""
    canonical = to_ir(ir_type)
    if canonical == "numeric":
        return [None if v is None else decimal.Decimal(str(v)) for v in values]
    if canonical == "double":
        return [float(v) if isinstance(v, decimal.Decimal) else v for v in values]
    if canonical == "uuid":
        import uuid

        return [None if v is None else uuid.UUID(str(v)) for v in values]
    return values


_VALID_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def identifier(raw: str) -> str:
    """A database/table/column name ClickHouse accepts unquoted — hyphens fold to underscores;
    anything else outside the identifier alphabet is a caller error, never silently mangled."""
    name = raw.replace("-", "_")
    if not _VALID_IDENTIFIER.match(name):
        raise ValueError(f"invalid ClickHouse identifier: {raw!r}")
    return name


def qualified(parts: Parts) -> str:
    return ".".join(f'"{part}"' for part in parts)


def _ch(node: exp.Expr) -> str:
    """``node`` written for ClickHouse, where it is executed (REQ-913)."""
    return node.sql("clickhouse", normalize_functions=False)


def ensure_namespace(backend: "_CHBackend", database: str) -> None:
    backend.command(_ch(exp.Create(this=table_node(database), kind="DATABASE", exists=True)))


def existing_columns(backend: "_CHBackend", parts: Parts) -> list[str]:
    """The table's current column names in position order, ``[]`` if it does not exist (ClickHouse's
    own ``system.columns`` reports nothing for an absent table rather than erroring, unlike
    ``information_schema`` on some other engines)."""
    database, table = parts
    listing = (
        exp.select("name")
        .from_(exp.table_("columns", db="system"))
        .where(
            exp.and_(
                exp.column("database").eq(exp.Literal.string(database)),
                exp.column("table").eq(exp.Literal.string(table)),
            )
        )
        .order_by("position")
    )
    rows, _ = backend.query(_ch(listing))
    return [str(r[0]) for r in rows]


def existing_decimals(backend: "_CHBackend", parts: Parts) -> dict[str, Size | None]:
    """The size of each of the table's decimal columns, as ``system.columns`` prints its type."""
    from provisa.core.numeric_type import numeric_size_of

    database, table = parts
    listing = (
        exp.select("name", "type")
        .from_(exp.table_("columns", db="system"))
        .where(
            exp.and_(
                exp.column("database").eq(exp.Literal.string(database)),
                exp.column("table").eq(exp.Literal.string(table)),
                exp.column("type").like(exp.Literal.string("%Decimal%")),
            )
        )
    )
    rows, _ = backend.query(_ch(listing))
    return {str(name): numeric_size_of(str(kind)) for name, kind in rows}


def create_ddl(
    parts: Parts, columns: list[tuple[str, str]], pk_columns: tuple[str, ...] = ()
) -> str:
    """MergeTree, ClickHouse's own general-purpose table engine (REQ-1730): ``ORDER BY`` is
    mandatory even with no declared primary key — ``tuple()`` (no sort order) is MergeTree's own
    documented way to say that, not a Provisa convention."""
    # A key column is not nullable: MergeTree refuses a nullable sorting key, and a declared
    # primary key has a value in every row.
    key = set(pk_columns)

    def _type(name: str, ir_type: str) -> str:
        declared = ddl_type(ir_type)
        if name in key and declared.startswith("Nullable(") and declared.endswith(")"):
            return declared[len("Nullable(") : -1]
        return declared

    cols = [
        exp.ColumnDef(
            this=exp.to_identifier(name, quoted=True),
            kind=exp.DataType.build(_type(name, ir_type), dialect="clickhouse"),
        )
        for name, ir_type in columns
    ]
    # The engine and its sort key are SQLGlot's ClickHouse table properties.
    order: exp.Expr = (
        exp.Tuple(expressions=column_nodes(pk_columns))
        if pk_columns
        else exp.Anonymous(this="tuple")
    )
    properties = exp.Properties(
        expressions=[
            exp.EngineProperty(this=exp.Anonymous(this="MergeTree")),
            exp.Order(expressions=[exp.Ordered(this=order)]),
        ]
    )
    target = exp.Schema(this=table_node(*parts), expressions=cols)
    return _ch(exp.Create(this=target, kind="TABLE", exists=True, properties=properties))


def reconcile_clickhouse_native(
    backend: "_CHBackend",
    *,
    parts: Parts,
    columns: list[tuple[str, str]],
    pk_columns: list[str] | None = None,
) -> str:
    """Converge the landed replica to ``columns`` (DDL only, no data). Returns
    ``created`` | ``kept`` | ``recreated``: an existing matching table survives a restart; a
    drifted one (column set/order changed, or a decimal held at another size, REQ-826) is recreated
    and its data re-lands on the next refresh.
    ClickHouse's MergeTree ``ORDER BY`` is set once at creation and cannot be altered in place, so
    a primary-key change also forces a recreate, same as the column-set check."""
    database, _ = parts
    ensure_namespace(backend, database)
    want = [name for name, _ in columns]
    have = existing_columns(backend, parts)
    if not have:
        backend.command(create_ddl(parts, columns, tuple(pk_columns or ())))
        return "created"
    if have == want and not (
        sizes_checked(columns) and resized(existing_decimals(backend, parts), columns, "clickhouse")
    ):
        return "kept"
    backend.command(_ch(drop_table(table_node(*parts))))
    backend.command(create_ddl(parts, columns, tuple(pk_columns or ())))
    return "recreated"


def _value_node(value: Any) -> exp.Expr:
    """A Python value as a ClickHouse literal node: ``_CHBackend.command`` takes no bind
    parameters, so every value is inlined as a literal. A NUL character has no literal and is
    refused (``sql_literals.UnencodableLiteral``)."""
    if value is None:
        return exp.null()
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, (int, float, decimal.Decimal)):
        return exp.Literal.number(str(value))
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        text = value.isoformat()
    elif isinstance(value, (dict, list)):
        text = json.dumps(value, default=str)
    else:
        text = str(value)
    if "\x00" in text:
        raise UnencodableLiteral(text, "clickhouse", "it holds a NUL character")
    return exp.Literal.string(text)


def system_rows(backend: "_CHBackend", listing: str, column: str, **match: str) -> list[Any]:
    """``SELECT column FROM system.listing WHERE key = 'value' AND ...``: rows of ClickHouse's
    own catalog, built as a tree and written for ClickHouse."""
    query = exp.select(column).from_(exp.table_(listing, db="system"))
    if match:
        query = query.where(
            exp.and_(*(exp.column(k).eq(exp.Literal.string(v)) for k, v in match.items()))
        )
    rows, _ = backend.query(_ch(query))
    return rows


def table_like_ddl(parts: Parts, like: Parts) -> str:
    """``CREATE TABLE "database"."table" AS "database"."like"``: an empty table of the columns,
    engine and partitioning of ``like``."""
    return _ch(exp.Create(this=table_node(*parts), kind="TABLE", expression=table_node(*like)))


def replace_partition_ddl(parts: Parts, value: str, source: Parts) -> str:
    """``ALTER TABLE "database"."table" REPLACE PARTITION 'value' FROM "database"."source"``: the
    partition's rows become ``source``'s in one step. ClickHouse from 26.11 refuses it when
    ``source`` holds none: that is :func:`drop_partition_ddl`."""
    replaced = exp.ReplacePartition(
        expression=exp.Partition(expressions=[exp.Literal.string(value)]),
        source=table_node(*source),
    )
    return _ch(exp.Alter(this=table_node(*parts), kind="TABLE", actions=[replaced]))


def drop_partition_ddl(parts: Parts, value: str) -> str:
    """``ALTER TABLE "database"."table" DROP PARTITION 'value'``: its rows removed in one step."""
    dropped = exp.DropPartition(
        expressions=[exp.Partition(expressions=[exp.Literal.string(value)])]
    )
    return _ch(exp.Alter(this=table_node(*parts), kind="TABLE", actions=[dropped]))


def exchange_tables_ddl(parts: Parts, other: Parts) -> str:
    """``EXCHANGE TABLES "a"."b" AND "a"."c"``: each table under the other's name, in one step."""
    # REQ-913: writer, SQLGlot reads EXCHANGE TABLES only as a command; names are ch_ident.
    return "EXCHANGE TABLES " + ch_ident(*parts) + " AND " + ch_ident(*other)


def updated_rows(update: exp.Expr, columns: list[str], into: Parts) -> exp.Expr:
    """``INSERT INTO into (columns) SELECT ... FROM table``: every row of the table ``update``
    (an ``UPDATE table SET name = value, ... [FROM other] [WHERE held]``) names, as it leaves it --
    each column it sets its new value where ``held`` is true, every other value as it is. A joined
    update's ``other`` is joined to the table on ``held`` and kept beside each row it matches; the
    table's own columns are then named by the table, as ``other`` may hold columns of the same
    names."""
    values = {item.this.name: item.expression for item in update.expressions}
    unknown = sorted(set(values) - set(columns))
    if unknown:
        raise ValueError(f"table {update.this.name!r} has no column {unknown[0]!r} to set")
    where = update.args.get("where")
    joined = update.args.get("from_")
    if joined is not None and where is None:
        raise ValueError(f"the joined update of table {update.this.name!r} has no join condition")
    table = update.this

    def own(name: str) -> exp.Column:
        if joined is None:
            return exp.column(name, quoted=True)
        return exp.column(name, table=table.name, db=table.db or None, quoted=True)

    def left(name: str) -> exp.Expr:
        kept = own(name)
        if name not in values:
            return kept
        value = values[name].copy()
        return value if where is None else exp.Case().when(where.this.copy(), value).else_(kept)

    rows = exp.select(*(left(name) for name in columns)).from_(table.copy())
    if joined is not None and where is not None:
        rows = rows.join(joined.this.copy(), on=where.this.copy(), join_type="LEFT")
    return exp.Insert(this=schema_node(table_node(*into), columns), expression=rows)


def deletes_by_its_own_row(delete: exp.Delete) -> bool:
    """Whether a subquery of ``delete``'s condition names a column of the table deleted from: a
    condition ClickHouse reads for no DELETE (UNKNOWN_IDENTIFIER)."""
    where, table = delete.args.get("where"), delete.this
    if where is None:
        return False
    for query in where.find_all(exp.Query):
        scope = build_scope(query)
        if scope is not None and any(
            c.table == table.name and c.db in ("", table.db) for c in scope.external_columns
        ):
            return True
    return False


def kept_rows(delete: exp.Expr, columns: list[str], into: Parts) -> exp.Expr:
    """``INSERT INTO into (columns) SELECT ... FROM table WHERE ...``: the rows of the table
    ``delete`` (a ``DELETE FROM table WHERE held``) names that it leaves: those where ``held`` is
    false or NULL."""
    held = exp.Coalesce(this=delete.args["where"].this.copy(), expressions=[exp.false()])
    kept = exp.select(*column_nodes(columns)).from_(delete.this.copy()).where(exp.not_(held))
    return exp.Insert(this=schema_node(table_node(*into), columns), expression=kept)


def drop_table_ddl(parts: Parts) -> str:
    """``DROP TABLE IF EXISTS "database"."table"``, written for ClickHouse."""
    return _ch(drop_table(table_node(*parts)))


def land_clickhouse_native(
    backend: "_CHBackend",
    *,
    parts: Parts,
    columns: list[tuple[str, str]],
    rows: list[dict],
    shape: str,
) -> str:
    """Land ``rows`` into the replica at ``parts``: REPLACE truncates then inserts (a full refresh
    of the CONTENTS, never of the table — its DDL is the reconcile's), APPEND only inserts. CDC is
    not a landing shape this store implements: refusing loudly here beats a replica that silently
    drifts from its source (same discipline as Snowflake's/BigQuery's own ``land_*_native``)."""
    if shape == "cdc":
        raise NotImplementedError(
            "ClickHouse native landing has no CDC shape; use replace or append"
        )
    if shape not in ("replace", "append"):
        raise ValueError(f"unknown landing shape {shape!r}")
    fq = qualified(parts)
    target = table_node(*parts)
    if shape == "replace":
        backend.command(_ch(exp.TruncateTable(expressions=[target.copy()])))
    if rows:
        names = [name for name, _ in columns]
        values = exp.Values(
            expressions=[
                exp.Tuple(expressions=[_value_node(r.get(n)) for n in names]) for r in rows
            ]
        )
        backend.command(_ch(exp.Insert(this=schema_node(target, names), expression=values)))
    return fq
