# Copyright (c) 2026 Kenneth Stott
# Canary: 3f9d2c71-8a4e-4b06-9e5d-c1a7b2e8f403
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DuckDB reads a live ClickHouse table over ClickHouse's HTTP interface (REQ-899).

DuckDB has no ClickHouse extension. It does have core ``httpfs`` + ``read_parquet``, and ClickHouse's
HTTP interface answers any ``SELECT ... FORMAT Parquet`` as a Parquet document. So each reference to
a ClickHouse-sourced table in an engine statement is replaced, at query time, by
``read_parquet('<http://host:port/?query=...>')`` whose ClickHouse query:

* projects only the columns the statement uses (all of them for ``*``, ``COLUMNS(..)``, a whole-row
  reference, a NATURAL join, which joins on every name both sides hold, or a list of other column
  names);
* carries every pushable literal predicate on that table — the top-level ``AND`` conjuncts of the
  table's own SELECT's WHERE and of its INNER/LEFT join's ON, classified by the same
  ``_literal_predicate_target`` REQ-1880 uses (equality, ``IN``, ``BETWEEN``, ranges), with bound
  ``$N`` parameters inlined from the statement's parameters. None is carried below an ASOF or
  POSITIONAL join or a sample, which pick their rows before the statement's conditions apply.

Governance: the rewrite runs on the governed engine statement (RLS/masking already applied) and
leaves every outer predicate in place — a pushed predicate is a copy, so the read can only narrow,
never widen, what the governed statement reads.

Type mapping (ClickHouse's Parquet writer, verified against 24.3 and current): Nullable,
LowCardinality, DateTime64, Decimal(P<=38), Array/Map/Tuple of those export natively. UUID has no
Parquet mapping (ClickHouse raises), IPv4/Date/DateTime/Enum/FixedString export as raw integers or
bytes, Int128/UInt128/Int256/UInt256/Decimal(P>38) as bytes or a lossy DOUBLE — each is converted
in the ClickHouse projection (and cast back on the DuckDB side where DuckDB has the type). A type
with no verified mapping raises; nothing is guessed.

Not range-streamable: ClickHouse computes the result per request, so DuckDB must download the whole
document (``force_download``) before reading it — an unpredicated scan downloads the whole table.
There is no row cap. The request deadline bounds it instead: DuckDB's ``interrupt`` cannot abort an
in-flight download, so the remaining budget is sent as ClickHouse's own ``max_execution_time``
(one second past the Provisa deadline, so the Provisa deadline fires first and the request fails with
its TimeoutError when ClickHouse aborts the stream).

Leaf module: sqlglot, the compiler's predicate classifier and its governed-relation reader, and
ClickHouse's condition-cache setting only; the runtime owns every connection.
"""

# Requirements: REQ-899

from __future__ import annotations
from provisa.compiler.sql_literals import sql_literal

import datetime
import decimal
import math
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote, urlencode

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import relation_name, relations_around
from provisa.compiler.governed_relation import (
    ReadThrough,
    StatementReads,
    keep_read,
    relation_of,
)
from provisa.compiler.join_groups import put_in_place
from provisa.compiler.sql_rewrite import _literal_predicate_target, _split_and
from provisa.federation import clickhouse_condition_cache
from provisa.federation.duckdb_quoting import ident


# DuckDB's widest DECIMAL precision; a ClickHouse Decimal past it exports as a lossy DOUBLE.
_MAX_DECIMAL_PRECISION = 38


class ClickHouseScanError(ValueError):
    """A ClickHouse relation the engine statement reads cannot be expressed as a live HTTP read."""


@dataclass(frozen=True)
class ClickHouseRelation:
    """One registered ClickHouse table, as the DuckDB runtime exposes it."""

    base_url: str  # scheme://host:port — also the DuckDB http secret's SCOPE
    database: str
    table: str
    columns: tuple[tuple[str, str], ...]  # (name, ClickHouse type), table order
    # The settings its server's reads carry beside _READ_SETTINGS (clickhouse_condition_cache).
    settings: tuple[tuple[str, str], ...]


# ClickHouse settings every read carries: String exports as Parquet UTF8 (VARCHAR), not BLOB, on
# every server version.
_READ_SETTINGS = {"output_format_parquet_string_as_string": "1"}


def _ch(node: exp.Expr) -> str:
    """``node`` written for ClickHouse, which answers it over HTTP (REQ-913). ClickHouse's
    generator escapes a backslash and a quote in a string as ClickHouse reads them."""
    return node.sql("clickhouse", normalize_functions=False)


def _ch_column(name: str) -> exp.Column:
    return exp.column(name, quoted=True)


def _ch_call(name: str, *args: exp.Expr) -> exp.Anonymous:
    """The ClickHouse function ``name`` over ``args``, its name written as ClickHouse spells it."""
    return exp.Anonymous(this=name, expressions=list(args))


def secret_ddl(source_id: str, base_url: str, user: str, password: str) -> str:
    """The DuckDB http secret that authenticates every read under ``base_url`` — credentials ride
    in ClickHouse's X-ClickHouse-User/X-ClickHouse-Key headers, never in a URL."""

    def lit(v: str) -> str:
        return sql_literal(v, "duckdb")

    # REQ-913: writer, SQLGlot reads CREATE SECRET only as a command; name and values quoted here.
    return (
        f"CREATE OR REPLACE SECRET {ident('_ch_' + source_id)} (TYPE http, EXTRA_HTTP_HEADERS MAP "
        f"{{'X-ClickHouse-User': {lit(user)}, 'X-ClickHouse-Key': {lit(password)}}}, "
        f"SCOPE {lit(base_url + '/')})"
    )


def read_url(
    base_url: str,
    ch_sql: str,
    *,
    deadline_s: float | None,
    settings: tuple[tuple[str, str], ...],
) -> str:
    """The HTTP URL answering ``ch_sql`` as Parquet under ``settings``. A fresh query_id per read keeps every URL
    distinct: DuckDB's global external file cache keys on the URL, and ClickHouse's answer to the
    same query changes with the data (a reused URL served a stale cached footer — "Invalid data")."""
    params: dict[str, str] = {
        "query_id": f"provisa-duckdb-{uuid.uuid4().hex}",
        **_READ_SETTINGS,
        **dict(settings),
    }
    if deadline_s is not None:
        params["max_execution_time"] = str(max(1, math.ceil(deadline_s)) + 1)
    params["query"] = ch_sql
    return f"{base_url}/?{urlencode(params, quote_via=quote, safe='')}"


def columns_query(database: str, table: str) -> str:
    """ClickHouse query listing a table's (name, type) in table order, each row with what the
    server says of its condition cache: the setting's value (NULL: it has none), whether the user
    may not change it, and the server's version (clickhouse_condition_cache.to_send)."""
    query = (
        exp.select(
            "name",
            "type",
            exp.alias_(clickhouse_condition_cache.held("value").subquery(), "cache_value"),
            exp.alias_(clickhouse_condition_cache.held("readonly").subquery(), "cache_readonly"),
            exp.alias_(_ch_call("version"), "version"),
        )
        .from_(exp.table_("columns", db="system"))
        .where(
            exp.and_(
                exp.column("database").eq(exp.Literal.string(database)),
                exp.column("table").eq(exp.Literal.string(table)),
            )
        )
        .order_by(exp.column("position"))
    )
    query.set("format", exp.to_identifier("Parquet"))
    return _ch(query)


# -- type mapping ---------------------------------------------------------------------------------

_WRAPPER = re.compile(r"^(?:Nullable|LowCardinality)\((.*)\)$", re.S)
_NATIVE = frozenset(
    {
        "Int8",
        "Int16",
        "Int32",
        "Int64",
        "UInt8",
        "UInt16",
        "UInt32",
        "UInt64",
        "Float32",
        "Float64",
        "String",
        "Bool",
        "Date32",
        "DateTime64",
        "Decimal32",
        "Decimal64",
        "Decimal128",
    }
)
_TO_STRING = frozenset({"IPv4", "IPv6", "FixedString", "Enum8", "Enum16"})
# Inside a Map/Tuple a conversion cannot be spliced in per element; such a column raises.
_NEEDS_CONVERSION = re.compile(
    r"\b(?:UUID|IPv4|IPv6|FixedString|Enum8|Enum16|Date|DateTime|Int128|UInt128|Int256|UInt256|"
    r"Decimal256)\b|\bDecimal\(\s*(?:39|[4-7]\d)\b"
)


def _unwrap(ch_type: str) -> str:
    t = ch_type.strip()
    while (m := _WRAPPER.match(t)) is not None:
        t = m.group(1).strip()
    return t


def _decimal_precision(base: str) -> int | None:
    m = re.match(r"^Decimal\(\s*(\d+)", base)
    return int(m.group(1)) if m else None


def _export(
    expr: exp.Expr, ch_type: str, column: str, depth: int = 0
) -> tuple[exp.Expr, str | None]:
    """(ClickHouse projection expression, DuckDB cast type or None) exporting ``expr`` of
    ``ch_type`` so DuckDB reads the value, not its Parquet storage bytes."""
    base = _unwrap(ch_type)
    if base.startswith("Array(") and base.endswith(")"):
        var = exp.to_identifier(f"_v{depth}")
        element = exp.column(var.copy())
        inner, cast = _export(element, base[len("Array(") : -1], column, depth + 1)
        ch = (
            expr
            if inner is element
            else _ch_call("arrayMap", exp.Lambda(this=inner, expressions=[var]), expr)
        )
        return ch, (f"{cast}[]" if cast else None)
    if base.startswith(("Map(", "Tuple(", "Nested(")):
        if _NEEDS_CONVERSION.search(base):
            raise ClickHouseScanError(
                f"ClickHouse column {column!r} of type {ch_type} nests a type with no native "
                "Parquet mapping inside a Map/Tuple; it cannot be read live over HTTP"
            )
        return expr, None
    name = base.split("(", 1)[0].strip()
    if name == "UUID":
        return _ch_call("toString", expr), "UUID"
    if name in _TO_STRING:
        return _ch_call("toString", expr), None
    if name == "Date":
        return _ch_call("toDate32", expr), None
    if name == "DateTime":
        return _ch_call("toDateTime64", expr, exp.Literal.number(0)), None
    if name == "Int128":
        return _ch_call("toString", expr), "HUGEINT"
    if name == "UInt128":
        return _ch_call("toString", expr), "UHUGEINT"
    if name in ("Int256", "UInt256", "Decimal256"):
        return _ch_call("toString", expr), None  # wider than any DuckDB numeric: exact text
    if name == "Decimal":
        precision = _decimal_precision(base)
        if precision is not None and precision > _MAX_DECIMAL_PRECISION:
            return _ch_call("toString", expr), None  # ClickHouse would export a lossy DOUBLE
        return expr, None
    if name in _NATIVE:
        return expr, None
    raise ClickHouseScanError(
        f"ClickHouse column {column!r} has type {ch_type}, which has no verified Parquet mapping "
        "for a live HTTP read"
    )


# -- predicate pushdown ---------------------------------------------------------------------------

_NUMERIC = re.compile(r"^(?:U?Int\d+|Float\d+|Decimal\d*)$")
_STRINGISH = frozenset({"String", "FixedString", "Enum8", "Enum16", "IPv4", "IPv6"})
_DATE = frozenset({"Date", "Date32"})


class _Unset:
    """No plain constant: a column, an expression, or an unbound placeholder."""


_UNSET = _Unset()
# A bound parameter or literal's Python value (params arrive from the driver as these types).
_Value = str | int | float | decimal.Decimal | datetime.date | bool | None


def _param_value(node: exp.Expr, params: list | None) -> _Value | _Unset:
    """The bound value of a numbered ``$N`` placeholder, or ``_UNSET`` when it has none."""
    raw = node.this if isinstance(node, (exp.Placeholder, exp.Parameter)) else None
    if isinstance(raw, exp.Expr):
        raw = raw.name
    if raw is None or not str(raw).isdigit() or not params:
        return _UNSET
    index = int(str(raw)) - 1
    return params[index] if 0 <= index < len(params) else _UNSET


def _operand(node: exp.Expr, params: list | None) -> _Value | _Unset:
    """The Python value of a literal-side operand (``_UNSET`` if not a plain constant)."""
    if isinstance(node, (exp.Placeholder, exp.Parameter)):
        return _param_value(node, params)
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal) and node.this.is_number:
        return decimal.Decimal("-" + node.this.name)
    if isinstance(node, exp.Literal):
        return node.name if node.is_string else decimal.Decimal(node.name)
    return _UNSET


def _render_value(value: _Value | _Unset, base: str) -> exp.Expr | None:
    """``value`` as a ClickHouse literal comparable to a column of base type ``base`` with the
    same outcome DuckDB's comparison has, or None when that equivalence is not guaranteed (the
    predicate then simply isn't pushed — the outer statement still applies it)."""
    name = base.split("(", 1)[0].strip()
    if isinstance(value, bool):
        return None
    if _NUMERIC.match(name) or name == "Decimal":
        if isinstance(value, int):
            if name.startswith("Float") and abs(value) > 2**53:
                return None
            return exp.Literal.number(str(value))
        if isinstance(value, float):
            value = decimal.Decimal(repr(value)) if math.isfinite(value) else None
        if not isinstance(value, decimal.Decimal) or not value.is_finite():
            return None
        if value == value.to_integral_value():
            return exp.Literal.number(str(int(value)))
        if name == "Float32":
            return None  # DuckDB and ClickHouse round a fractional literal differently at FLOAT
        text = format(value, "f")
        if name.startswith("Float"):
            return exp.Literal.number(text)
        scale = len(text.split(".", 1)[1])
        if scale > _MAX_DECIMAL_PRECISION:
            return None
        return _ch_call("toDecimal128", exp.Literal.string(text), exp.Literal.number(scale))
    if name in _STRINGISH:
        return exp.Literal.string(value) if isinstance(value, str) else None
    if name in _DATE:
        if isinstance(value, datetime.datetime):
            return None
        if isinstance(value, datetime.date):
            return exp.Literal.string(value.isoformat())
        return exp.Literal.string(value) if isinstance(value, str) else None
    return None  # DateTime/DateTime64 (time-zone semantics differ), UUID, Bool, nested: not pushed


#: Each comparison a literal predicate is pushed as, and the one it is when its sides swap.
_FLIPPED: dict[type[exp.Binary], type[exp.Binary]] = {
    exp.EQ: exp.EQ,
    exp.GT: exp.LT,
    exp.GTE: exp.LTE,
    exp.LT: exp.GT,
    exp.LTE: exp.GTE,
}


def _pushable(
    conjunct: exp.Expr, column_expr: exp.Expr, base: str, params: list | None
) -> exp.Expr | None:
    """A classified literal conjunct over ``column_expr`` as a ClickHouse predicate, or None."""

    def val(node: exp.Expr | None) -> exp.Expr | None:
        return None if node is None else _render_value(_operand(node, params), base)

    for kind, flipped in _FLIPPED.items():
        if type(conjunct) is kind:
            assert isinstance(conjunct, exp.Binary)
            if isinstance(conjunct.left, exp.Column):
                rhs = val(conjunct.right)
                return None if rhs is None else kind(this=column_expr.copy(), expression=rhs)
            lhs = val(conjunct.left)
            return None if lhs is None else flipped(this=column_expr.copy(), expression=lhs)
    if isinstance(conjunct, exp.In):
        values = [val(e) for e in conjunct.args.get("expressions") or []]
        if not values or any(v is None for v in values):
            return None
        return exp.In(this=column_expr.copy(), expressions=[v for v in values if v is not None])
    if isinstance(conjunct, exp.Between):
        low, high = val(conjunct.args.get("low")), val(conjunct.args.get("high"))
        if low is None or high is None:
            return None
        return exp.Between(this=column_expr.copy(), low=low, high=high)
    return None


def _predicate_column_expr(name: str, ch_type: str) -> exp.Expr | None:
    """The ClickHouse expression a predicate on ``name`` compares — the SAME expression the
    projection exports for a to-string type (so DuckDB and ClickHouse compare identical values),
    the raw column otherwise; None for a type whose comparison is not pushed."""
    base = _unwrap(ch_type)
    kind = base.split("(", 1)[0].strip()
    if kind in ("IPv4", "IPv6", "FixedString", "Enum8", "Enum16"):
        return _ch_call("toString", _ch_column(name))
    if kind == "Decimal" and (_decimal_precision(base) or 0) > _MAX_DECIMAL_PRECISION:
        return None
    if kind in ("Int128", "UInt128", "Int256", "UInt256", "Decimal256"):
        return None
    return _ch_column(name)


# -- the rewrite ----------------------------------------------------------------------------------


def _own_select(tbl: exp.Table) -> exp.Select | None:
    parent = tbl.parent
    if isinstance(parent, (exp.From, exp.Join)) and isinstance(parent.parent, exp.Select):
        return parent.parent
    return None


def _is_write_target(tbl: exp.Table) -> bool:
    node: exp.Expr | None = tbl
    while node is not None and not isinstance(node, (exp.Insert, exp.Update, exp.Delete)):
        if isinstance(node, exp.Select):
            return False
        node = node.parent
    return node is not None


def _names_read_by(item: exp.Expr) -> list[exp.TableAlias]:
    """Each alias a statement may name the columns of the FROM item ``item`` by, besides the name
    of a table: its own alias, and that of each parenthesised join it stands in
    (``(a JOIN b ON ..) AS g``)."""
    out: list[exp.TableAlias] = []
    node: exp.Expr | None = item
    while isinstance(node, (exp.Table, exp.Subquery)):
        alias = node.args.get("alias")
        if isinstance(alias, exp.TableAlias):
            out.append(alias)
        node = node.parent
        while isinstance(node, exp.Join):
            # The item a join is written on stands beside it: that item's alias names only itself.
            holder = node.parent
            node = holder.parent if isinstance(holder, (exp.Table, exp.Subquery)) else holder
    return out


def _within(node: exp.Expr, ancestor: exp.Expr) -> bool:
    above = node.parent
    while above is not None and above is not ancestor:
        above = above.parent
    return above is not None


def _shown(column: exp.Column, name: str, scope: exp.Expr) -> exp.Expr | None:
    """The relation of ``scope`` or of a query nested in it that ``column`` reads by ``name``, the
    nearest first. DuckDB compares names in any letter case."""
    return next(
        (
            item
            for item in relations_around(column)
            if relation_name(item).lower() == name and _within(item, scope)
        ),
        None,
    )


def _columns_read(
    tree: exp.Expr, item: exp.Table | exp.Subquery, columns: list[str]
) -> set[str] | None:
    """Which of ``columns``, those the FROM item ``item`` holds, its own SELECT and the queries
    nested in it read, in lower case; None when they read them all. Nothing outside that SELECT
    names a column of ``item``. A name that may be read is counted as read."""
    select = item.parent_select
    scope = tree if select is None else select
    # A NATURAL join in the same FROM joins on every name both sides hold, and the names the
    # other side holds are not known here.
    joins = [j for j in scope.find_all(exp.Join) if j.parent_select is select]
    if any(j.method.upper() == "NATURAL" for j in joins):
        return None
    for star in scope.find_all(exp.Star, exp.Columns):
        if isinstance(star, exp.Star):
            narrow = isinstance(star.parent, (exp.Count, exp.Column))  # count(*); t.*, read below
        else:
            of = star.this
            narrow = isinstance(of, exp.Column) and isinstance(of.this, exp.Star)  # COLUMNS(t.*)
        if not narrow and star.parent_select is select:
            return None
    names = {item.alias_or_name.lower(), *(a.name.lower() for a in _names_read_by(item))}
    held = {name.lower() for name in columns}
    read = {ident.name.lower() for join in joins for ident in join.args.get("using") or []} & held

    def ours(column: exp.Column, name: str) -> bool:
        if name not in names:
            return False
        shown = _shown(column, name, scope)
        return shown is None or shown.parent_select is select

    for column in scope.find_all(exp.Column):
        if isinstance(item, exp.Subquery) and _within(column, item.this):
            continue
        # ``c``, ``t.c``, and a field of a struct column: ``c.f``, ``t.c.f``, ``s.t.c.f``.
        parts = [part.name.lower() for part in column.parts if not isinstance(part, exp.Star)]
        if isinstance(column.this, exp.Star) and isinstance(column.parent, exp.Count):
            continue  # count(t.*) counts rows, as count(*) does
        if isinstance(column.this, exp.Star) and ours(column, column.table.lower()):
            return None
        first = parts[0]
        if len(column.parts) == 1:
            if first in held:
                read.add(first)
            elif ours(column, first):
                return None  # DuckDB whole-row reference: SELECT t0 FROM ...
            continue
        if first in held:
            shown = _shown(column, first, scope)
            if shown is None or shown is item:
                read.add(first)
        read.update(
            part for before, part in zip(parts, parts[1:]) if part in held and ours(column, before)
        )
    return read


def _named_by_position(node: exp.Expr | None) -> bool:
    """Whether a parenthesised join that ``node``, the parent of a FROM item, is of or stands in
    goes by a column list, ``(a JOIN b ON ..) AS g(x, y)``."""
    while isinstance(node, exp.Join):
        # The item a join is written on stands beside it: that item's list names only its own.
        holder = node.parent
        node = holder.parent if isinstance(holder, (exp.Table, exp.Subquery)) else holder
    return isinstance(node, exp.Subquery) and any(
        alias.args.get("columns") for alias in _names_read_by(node)
    )


def _needed_columns(tree: exp.Expr, tbl: exp.Table, rel: ClickHouseRelation) -> list[str]:
    every = [name for name, _ in rel.columns]
    if _named_by_position(tbl.parent):
        return every
    listed = tbl.alias_column_names  # AS t(a, b): the first columns, by position
    read = _columns_read(tree, tbl, [*listed, *every[len(listed) :]])
    if read is None:
        return every
    needed = every[: len(listed)] + [n for n in every[len(listed) :] if n.lower() in read]
    return needed or every[:1]  # e.g. count(*): Parquet needs at least one column


def _read_through(tbl: exp.Table) -> ReadThrough | None:
    """The governed relation that reads ``tbl``, where the names and rows of the statement around
    it are the table's own: None when a level of it goes by a column list, which names its columns
    by position, or is sampled, or when it stands in a join that goes by such a list."""
    through = relation_of(tbl)
    if through is None or _named_by_position(through.relation.parent):
        return None
    node: exp.Expr | None = tbl
    while node is not through.relation:
        assert node is not None  # ``tbl`` stands in the relation that reads it
        node = node.parent
        if isinstance(node, (exp.Subquery, exp.Select)) and (
            node.args.get("sample") or node.alias_column_names
        ):
            return None
    return through


def _reads_a_field_of_a_level(relation: exp.Subquery) -> bool:
    """Whether a level of the governed relation ``relation`` reads a struct column of the level
    below by a field of it (``meta.k``), which :func:`keep_read` does not count as a read."""
    held = {
        output.alias_or_name.lower()
        for level in relation.this.find_all(exp.Subquery)
        if isinstance(level.this, exp.Select)
        for output in level.this.expressions
    }
    return any(
        part.name.lower() in held and _shown(column, part.name.lower(), relation) is None
        for column in relation.this.find_all(exp.Column)
        for part in column.parts[:-1]
    )


def _keep_read_outputs(tree: exp.Expr, through: ReadThrough) -> None:
    """Drop, IN PLACE, the outputs of the governed relation ``through`` that ``tree`` does not
    read, as :func:`_columns_read` finds them."""
    relation = through.relation
    if _reads_a_field_of_a_level(relation):
        return
    read = _columns_read(tree, relation, list(through.columns))
    reads = StatementReads(relation.this)  # keep_read sets the relation's own reads aside
    reads.using = {}
    reads.method_joins = 1 if read is None else 0
    for name in read or ():
        reads.columns[("", name)] = reads.columns.get(("", name), 0) + 1
    keep_read(tree, relation, through.alias, reads)


def _picks_rows_first(select: exp.Select) -> bool:
    """Whether ``select`` picks rows by what else its FROM holds before its conditions apply: an
    ASOF join takes the nearest row, a POSITIONAL one the row at the same place, a sample some."""
    return bool(select.args.get("sample")) or any(
        join.method.upper() in ("ASOF", "POSITIONAL") and join.parent_select is select
        for join in select.find_all(exp.Join)
    )


def _candidate_conjuncts(tbl: exp.Expr, select: exp.Select | None) -> list[exp.Expr]:
    """Top-level AND conjuncts that filter this table's rows wherever they appear: its SELECT's
    WHERE (every classified predicate is null-rejecting, so even a null-supplying side is safe), an
    INNER join's ON anywhere in the SELECT, and its own LEFT join's ON (it is the null-supplying
    side there, so ON narrows only its own rows). None where fewer rows of the table would change
    which of them the SELECT picks (:func:`_picks_rows_first`)."""
    if select is None or _picks_rows_first(select):
        return []
    out: list[exp.Expr] = []
    where = select.args.get("where")
    if where is not None:
        out.extend(_split_and(where.this))
    for join in select.args.get("joins") or []:
        on = join.args.get("on")
        if on is None:
            continue
        side = (join.side or "").upper()
        kind = (join.kind or "").upper()
        inner = not side and kind in ("", "INNER")
        own_left = side == "LEFT" and kind in ("", "OUTER") and join.this is tbl
        if inner or own_left:
            out.extend(_split_and(on))
    single = not (select.args.get("joins") or [])
    if single:  # a single-table SELECT may leave its columns unqualified
        qualified = []
        for c in out:
            c = c.copy()
            for col in c.find_all(exp.Column):
                if not col.table:
                    col.set("table", exp.to_identifier(tbl.alias_or_name))
            qualified.append(c)
        out = qualified
    return out


def _governed_conjuncts(through: ReadThrough) -> list[exp.Expr]:
    """The conjuncts that filter the rows of the table a governed relation reads (REQ-039),
    over the table under the relation's alias: those of the SELECT that reads the relation, each
    column read as the table column the relation serves as it is (a masked or computed one reads
    as NULL, so no predicate on it is pushed). The relation's own row rule is its table's own
    SELECT's WHERE, taken there."""
    item = through.relation
    holder = item.parent
    outer = holder.parent if isinstance(holder, (exp.From, exp.Join)) else None
    if not isinstance(outer, exp.Select):
        return []
    sole = not (outer.args.get("joins") or [])
    return [through.over_table(c, sole=sole) for c in _candidate_conjuncts(item, outer)]


def _pushed_predicates(
    tbl: exp.Table, through: ReadThrough | None, rel: ClickHouseRelation, params: list | None
) -> list[exp.Expr]:
    if tbl.alias_column_names:
        return []  # AS t(a, b): a predicate names the columns otherwise than ClickHouse does
    if tbl.args.get("sample"):
        return []  # the sample is of the table's rows, not of those a predicate keeps
    alias = tbl.alias_or_name.lower()
    types = {name.lower(): (name, t) for name, t in rel.columns}
    pushed: list[exp.Expr] = []
    conjuncts = _candidate_conjuncts(tbl, _own_select(tbl))
    if through is not None:
        conjuncts += _governed_conjuncts(through)
    for conjunct in conjuncts:
        target = _literal_predicate_target(conjunct, allow_params=True)
        if target is None or target[0].lower() != alias or target[1].lower() not in types:
            continue
        name, ch_type = types[target[1].lower()]
        column_expr = _predicate_column_expr(name, ch_type)
        if column_expr is None:
            continue
        predicate = _pushable(conjunct, column_expr, _unwrap(ch_type), params)
        if predicate is not None and predicate not in pushed:
            pushed.append(predicate)
    return pushed


def clickhouse_query(
    rel: ClickHouseRelation, columns: list[str], predicates: list[exp.Expr], *, describe: bool
) -> tuple[str, list[tuple[str, str | None]]]:
    """(ClickHouse SELECT ... FORMAT Parquet, [(column, DuckDB cast or None)]), the query
    written for ClickHouse's HTTP interface."""
    types = dict(rel.columns)
    exprs: list[exp.Expr] = []
    casts: list[tuple[str, str | None]] = []
    for name in columns:
        column = _ch_column(name)
        ch_expr, cast = _export(column, types[name], name)
        exprs.append(ch_expr if ch_expr is column else exp.alias_(ch_expr, name, quoted=True))
        casts.append((name, cast))
    query = exp.select(*exprs).from_(exp.table_(rel.table, db=rel.database, quoted=True))
    if predicates:
        query = query.where(exp.and_(*predicates))
    if describe:
        query = query.limit(0)
    query.set("format", exp.to_identifier("Parquet"))
    return _ch(query), casts


def _replacement(
    url: str,
    casts: list[tuple[str, str | None]],
    alias: exp.TableAlias,
    sample: exp.TableSample | None,
) -> exp.Expr:
    """The DuckDB relation reading ``url``'s Parquet under ``alias``, sampled as ``sample`` says:
    the scan itself, or a subquery casting each column DuckDB reads as text back to its type."""
    scan = exp.Table(this=exp.ReadParquet(expressions=[exp.Literal.string(url)]))
    if not any(cast for _, cast in casts):
        scan.set("alias", alias)
        scan.set("sample", sample)
        return scan
    cols = [
        exp.alias_(
            exp.cast(exp.column(n, quoted=True), exp.DataType.build(cast, dialect="duckdb")),
            n,
            quoted=True,
        )
        if cast
        else exp.column(n, quoted=True)
        for n, cast in casts
    ]
    return exp.Subquery(this=exp.select(*cols).from_(scan), alias=alias, sample=sample)


def _hits(
    tree: exp.Expr, relations: Mapping[tuple[str, str, str], ClickHouseRelation]
) -> list[tuple[exp.Table, ClickHouseRelation]]:
    """Each table node of ``tree`` naming a registered ClickHouse relation, with it."""
    if not relations:
        return []
    return [
        (tbl, relations[key])
        for tbl in list(tree.find_all(exp.Table))
        if (key := (tbl.catalog.lower(), tbl.db.lower(), tbl.name.lower())) in relations
    ]


def reads_relation(
    tree: exp.Expr, relations: Mapping[tuple[str, str, str], ClickHouseRelation]
) -> bool:
    """Whether ``tree`` (DuckDB dialect) reads a registered ClickHouse relation, which
    :func:`rewrite` replaces by its live HTTP read."""
    return bool(_hits(tree, relations))


def rewrite(
    tree: exp.Expr,
    params: list | None,
    relations: Mapping[tuple[str, str, str], ClickHouseRelation],
    *,
    deadline_s: float | None,
    describe: bool = False,
) -> bool:
    """``tree`` (DuckDB dialect, changed in place) with every registered ClickHouse relation
    replaced by its live HTTP read; whether it named any. ``relations`` is keyed by the
    lowercased (catalog, schema, table) physical name. ``params`` are the statement's bound
    values, ``$1`` first. ``describe`` reads only the shape (``LIMIT 0``)."""
    hits = _hits(tree, relations)
    if not hits:
        return False
    for tbl, rel in hits:
        if _is_write_target(tbl):
            raise ClickHouseScanError(
                f"{rel.database}.{rel.table} is read live over ClickHouse's HTTP interface; the "
                "DuckDB engine does not write to it"
            )
    # Plan every read against the unmodified tree, then substitute.
    planned = []
    for tbl, rel in hits:
        through = _read_through(tbl)
        if through is not None:
            _keep_read_outputs(tree, through)
        columns = _needed_columns(tree, tbl, rel)
        predicates = _pushed_predicates(tbl, through, rel, params)
        ch_sql, casts = clickhouse_query(rel, columns, predicates, describe=describe)
        url = read_url(rel.base_url, ch_sql, deadline_s=deadline_s, settings=rel.settings)
        planned.append((tbl, url, casts))
    for tbl, url, casts in planned:
        alias = exp.TableAlias(
            this=exp.to_identifier(tbl.alias_or_name, quoted=True),
            columns=[exp.to_identifier(name, quoted=True) for name in tbl.alias_column_names],
        )
        if not tbl.alias:
            # An unaliased reference may qualify columns with its catalog/schema; the replacement
            # is aliased by the bare table name, so those qualifiers go.
            for col in tree.find_all(exp.Column):
                if col.table.lower() == tbl.name.lower() and (
                    col.args.get("db") or col.args.get("catalog")
                ):
                    col.set("db", None)
                    col.set("catalog", None)
        put_in_place(tbl, _replacement(url, casts, alias, tbl.args.get("sample")))
    return True
