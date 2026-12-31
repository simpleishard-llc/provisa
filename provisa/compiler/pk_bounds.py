# Copyright (c) 2026 Kenneth Stott
# Canary: 9b308840-389c-4b6f-b2bd-a73e08142493
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Resolve concrete primary-key bounds for row-materialized tables (REQ-1865).

A reference to such a table is read by the conditions of its own SELECT that decide which of its
rows are in the answer (``scope_predicates``): equalities, IN lists and ORs of equalities on its key
(``extract_key_bound``), or any filter over its own columns (``extract_filter_bound``). What a bound
leaves out is never fetched, so a condition that is not wholly read, or that rows in the answer need
not meet, is no bound. See docs/arch/row_level_materializer_design.md section 3.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

if TYPE_CHECKING:
    from collections.abc import Callable

    from provisa.core.models import Table


@dataclass(frozen=True)
class PkBound:
    """A row-materialized table this statement can serve from the row cache, and the concrete PK
    value(s) its predicate resolves to."""

    source_id: str
    schema_name: str
    table_name: str
    pk_columns: tuple[str, ...]
    # One tuple of literal values per matched row, in pk_columns order.
    values: tuple[tuple[Any, ...], ...]


def _flatten_and(
    expr: exp.Expr,
) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if isinstance(expr, exp.And):
        return _flatten_and(expr.left) + _flatten_and(expr.right)
    return [expr]


def _flatten_or(
    expr: exp.Expr,
) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if isinstance(expr, exp.Or):
        return _flatten_or(expr.left) + _flatten_or(expr.right)
    return [expr]


_OPERANDS = frozenset({"this", "expression"})

#: The nodes a row-level bound may be made of (maintainer, 2026-10-05), each with every argument
#: that is read of it. ``negate`` is IS NOT NULL and NOT LIKE, ``symmetric`` BETWEEN SYMMETRIC.
_BOUND_NODES: dict[type[exp.Expr], frozenset[str]] = {
    **{t: _OPERANDS for t in (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)},
    exp.And: _OPERANDS,
    exp.Or: _OPERANDS,
    exp.Not: frozenset({"this"}),
    exp.Paren: frozenset({"this"}),
    exp.In: frozenset({"this", "expressions"}),
    exp.Between: frozenset({"this", "low", "high", "symmetric"}),
    exp.Like: _OPERANDS | {"negate"},
    exp.Is: _OPERANDS | {"negate"},
    exp.Column: frozenset({"this", "table", "db", "catalog"}),
}


def _is_read_whole(node: exp.Expr) -> bool:
    """Whether every argument ``node`` was given is one read of it: one that is not may change
    what it says, so nothing is taken from such a node."""
    known = _BOUND_NODES.get(type(node))
    return known is not None and all(name in known for name, held in node.args.items() if held)


def _literal_value(e: exp.Expr, params: list[Any] | None = None) -> tuple[Any, bool]:
    """(value, resolved) -- resolved=False for anything not a concrete value (a subquery, a column
    reference, a function call): the caller must treat that predicate as unbounded, never guess a
    value.

    A bound PARAMETER (``$1``/``?``) resolves too, from ``params`` (1-indexed, matching the bind
    order SQLGlot's postgres dialect renders a placeholder in) -- e.g. a Bolt/Cypher-transport
    query never inlines its predicate as a literal (``customer_id = $1``, the actual value bound
    separately), unlike the SQL-transport benchmark's own literal-inlined text. Without this, EVERY
    Bolt-transport query against a row_materialize table resolved zero bounds and silently fell
    back to a full-table land on every call -- confirmed live: a trivial single-table `LIMIT 1`
    query with no WHERE at all was the ONLY case that ever should fall back; a bound `WHERE pk =
    $1` should not have, and previously always did. ``params=None`` (the default, when the caller
    has none to offer) preserves the exact old behavior: a parameter placeholder stays unresolved.
    Two placeholder shapes exist depending on how sqlglot parsed the surrounding query (see
    provisa.gql.translator._reconcile_params_with_placeholders's own docstring for why): a bare
    ``exp.Column`` whose identifier IS the literal text ``"$1"`` (the text/UNWIND parse path), or
    ``exp.Parameter(this=exp.Literal(this=1))`` (the AST/predicate parse path this module's own
    ``sqlglot.parse_one(..., read="postgres")`` call uses) -- both handled."""
    if isinstance(e, exp.Literal):
        if e.is_string:
            return e.this, True
        raw = e.this
        try:
            return int(raw), True
        except ValueError:
            return Decimal(raw), True  # as it is written: a float would round it
    if isinstance(e, exp.Boolean):
        return bool(e.this), True
    if isinstance(e, exp.Null):
        return None, True
    if params:
        idx: int | None = None
        if isinstance(e, exp.Parameter) and isinstance(e.this, exp.Literal):
            try:
                idx = int(e.this.this)
            except (TypeError, ValueError):
                idx = None
        elif isinstance(e, exp.Column) and not e.table:
            name = e.this.this if isinstance(e.this, exp.Identifier) else e.this
            if isinstance(name, str) and name.startswith("$") and name[1:].isdigit():
                idx = int(name[1:])
        if idx is not None and 1 <= idx <= len(params):
            return params[idx - 1], True
    return None, False


def _matches_pk_column(
    col: exp.Expr, name: str, pk_columns: tuple[str, ...], sole_table: bool
) -> str | None:
    """The key column ``col`` is of the table read by ``name``. An unqualified one is the table's
    only when the table is the one relation its SELECT reads: a join could make it another's."""
    if not isinstance(col, exp.Column) or not _is_read_whole(col) or col.name not in pk_columns:
        return None
    return col.name if col.table == name or (sole_table and not col.table) else None


def _match_pk_eq(
    cond: exp.Expr, name: str, pk_columns: tuple[str, ...], sole_table: bool
) -> tuple[str | None, exp.Expr | None]:
    if not isinstance(cond, exp.EQ):
        return None, None
    left, right = cond.left, cond.right
    col = _matches_pk_column(left, name, pk_columns, sole_table)
    if col is not None:
        return col, right
    col = _matches_pk_column(right, name, pk_columns, sole_table)
    if col is not None:
        return col, left
    return None, None


def _match_pk_in(
    cond: exp.Expr, name: str, pk_columns: tuple[str, ...], sole_table: bool
) -> tuple[str | None, list[exp.Expr]]:
    if not isinstance(cond, exp.In):
        return None, []
    col = _matches_pk_column(cond.this, name, pk_columns, sole_table)
    if col is None:
        return None, []
    expressions = cond.args.get("expressions") or []
    return col, list(expressions)


def _of_an_unmatched_row(term: exp.Expr) -> bool | None:
    """What ``term``, a condition in the shapes a bound is taken from, says of the row an outer
    join answers where it matched none: NULL in every column. Only ``IS NULL`` is true of one."""
    if isinstance(term, exp.Paren):
        return _of_an_unmatched_row(term.this)
    if isinstance(term, exp.Not):
        inner = _of_an_unmatched_row(term.this)
        return None if inner is None else not inner
    if isinstance(term, (exp.And, exp.Or)):
        sides = (_of_an_unmatched_row(term.left), _of_an_unmatched_row(term.right))
        decides = isinstance(term, exp.Or)  # TRUE decides an OR, FALSE an AND
        if decides in sides:
            return decides
        return None if None in sides else not decides
    if isinstance(term, exp.Is):
        return not term.args.get("negate")  # IS NOT NULL
    return None


#: The kinds of join whose rows are pairs their ON holds of, or the left rows with or without one.
_JOIN_KINDS = frozenset({"", "INNER", "OUTER", "CROSS", "SEMI", "ANTI"})


def _is_plain(join: exp.Join) -> bool:
    """Whether what ``join`` answers is told by its side, its kind and its ON. An ASOF join is
    not: it takes the nearest row, so a condition on its rows changes which one that is."""
    method = (join.args.get("method") or "").upper()
    return method in ("", "NATURAL") and (join.kind or "").upper() in _JOIN_KINDS


def _is_group(item: exp.Expr) -> bool:
    """Whether ``item``, of a FROM or a JOIN, is itself a join: ``(a JOIN b ON ..)``, or the ``a``
    of ``x JOIN a JOIN b ON .. ON ..``."""
    if item.args.get("joins") or not isinstance(item, exp.Subquery):
        return bool(item.args.get("joins"))
    return isinstance(item.this, exp.Table) or _is_group(item.this)


def _select_of(node: exp.Expr) -> exp.Select | None:
    """The SELECT ``node`` stands in."""
    return node.find_ancestor(exp.Select)


def scope_predicates(item: exp.Table | exp.Subquery) -> list[exp.Expr]:
    """The conditions that decide which rows of ``item``, a reference in the FROM or a JOIN of a
    SELECT, that SELECT reads: each top-level AND term of its WHERE and of its joins' ON that a row
    must meet to be in the answer, and whose failing rows change nothing else in it (REQ-1915).
    Empty when no SELECT encloses it.

    An ON is no such condition of a side its join keeps whole: ``o LEFT JOIN c ON .. AND o.id = 1``
    answers every row of ``o``. Where a join may answer ``item`` with a row it matched none for, a
    term true of that row (``o.id IS NULL``) is none either: with the rows it leaves out not here,
    more rows would match none. An item of a join in parentheses is taken for one so answered, and
    the ON of the joins beside it there are not read."""
    select = _select_of(item)
    if select is None:
        return []
    if not all(_is_plain(j) for j in select.find_all(exp.Join) if _select_of(j) is select):
        return []
    held: exp.Expr = item
    while not isinstance(held.parent, (exp.From, exp.Join)) or held.parent.parent is not select:
        if held.parent is None or held.parent is select:
            return []
        held = held.parent
    grouped = held is not item or _is_group(item)
    here = isinstance(held.parent, exp.From)  # read by the joins gone through so far
    unmatched = here and grouped  # and may be answered with a row it matched none for
    terms: list[exp.Expr] = []

    def take(condition: exp.Expr) -> None:
        terms.extend(
            t for t in _flatten_and(condition) if not (unmatched and _of_an_unmatched_row(t))
        )

    for join in select.args.get("joins") or []:
        side = (join.side or "").upper()
        on = join.args.get("on")
        if join is held.parent:
            unmatched = grouped
            if on is not None and side in ("", "LEFT"):
                take(on)
            here, unmatched = True, unmatched or side in ("LEFT", "FULL")
        elif here:
            if on is not None and side in ("", "RIGHT") and (join.kind or "").upper() != "ANTI":
                take(on)
            unmatched = unmatched or side in ("RIGHT", "FULL")
    where = select.args.get("where")
    if where is not None:
        take(where.this)
    return terms


def reads_alone(item: exp.Table | exp.Subquery) -> bool:
    """Whether ``item`` is the one relation its SELECT reads, so that an unqualified column there
    is its own."""
    select = _select_of(item)
    if select is None or select.args.get("joins") or select.args.get("laterals"):
        return False
    source = select.args.get("from_")
    return source is not None and source.this is item and not _is_group(item)


def pushes_key_down(join: exp.Join, statement: exp.Expr) -> bool:
    """Whether the rows ``join`` reads of its item are those its ON names (REQ-1865), where the
    join keys are asked of ``statement``'s own joins (``query_residency.pushdown_row_materialize``):
    it is one of them, none of them is in parentheses, and it does not keep its item's side whole,
    as a RIGHT or a FULL join does."""
    if not isinstance(statement, exp.Select) or join.parent is not statement:
        return False
    source = statement.args.get("from_")
    items = [j.this for j in statement.args.get("joins") or []]
    if source is None or any(_is_group(i) for i in (source.this, *items)):
        return False
    return _is_plain(join) and (join.side or "").upper() in ("", "LEFT")


#: A date and time as PostgreSQL and Python both read it, to the microsecond a key is held to.
_DATE_AND_TIME = re.compile(
    r"\d{4}-\d\d-\d\d([ T]\d\d:\d\d(:\d\d(\.\d{1,6})?)?)?([+-]\d\d(:?\d\d)?|Z)?"
)


def _whole_number(value: Any) -> int | None:
    number = _decimal(value)
    return int(number) if number is not None and number == number.to_integral_value() else None


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, str)):
        return None
    number = Decimal(str(value).strip())
    return number if number.is_finite() else None


def _double(value: Any) -> float | None:
    number = _decimal(value)
    return None if number is None else float(number)


def _instant(value: Any) -> datetime | None:
    """``value`` as a date and time, zoned or not as it was given."""
    if isinstance(value, str):
        if _DATE_AND_TIME.fullmatch(value.strip()) is None:
            return None
        return datetime.fromisoformat(value.strip())
    if isinstance(value, date) and not isinstance(value, datetime):
        return datetime(value.year, value.month, value.day)
    return value if isinstance(value, datetime) else None


def _timestamp(value: Any) -> datetime | None:
    at = _instant(value)
    return at if at is not None and at.tzinfo is None else None


def _timestamptz(value: Any) -> datetime | None:
    # One that names no zone is in the session's, which is not known here.
    at = _instant(value)
    return at if at is not None and at.tzinfo is not None else None


def _day(value: Any) -> date | None:
    # A time beside the day is not dropped: beside a date column, only midnight equals one.
    at = _timestamp(value)
    return at.date() if at is not None and at == datetime(at.year, at.month, at.day) else None


def _uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, str):
        return uuid.UUID(value.strip())
    return value if isinstance(value, uuid.UUID) else None


#: A key column's IR type -> its value as the source holds it. A type not here (a single-precision
#: number, a time, bytes) is compared by the source alone, through the filter.
_KEY_VALUES: dict[str, Callable[[Any], Any]] = {
    **dict.fromkeys(("smallint", "integer", "bigint"), _whole_number),
    "numeric": _decimal,
    "double": _double,
    "text": lambda value: value if isinstance(value, str) else None,
    "boolean": lambda value: value if isinstance(value, bool) else None,
    "uuid": _uuid,
    "date": _day,
    "timestamp": _timestamp,
    "timestamptz": _timestamptz,
}


def key_value(value: Any, data_type: str | None) -> Any | None:
    """``value``, not NULL, as a value of a key column registered as ``data_type``, or None when
    it is none of that type (REQ-1865): a row of the replica is found, and one gone from the source
    dropped, by comparing keys, and ``'42'`` is not ``42`` there though PostgreSQL reads it so.

    None too of a type whose own rule compares it: ``to_ir`` reads a type it does not know as
    text, and a uniqueidentifier, a citext or an inet is not equal as its text is."""
    from provisa.compiler.sql_types import is_integer_type, is_text_type
    from provisa.core.ir_types import SUBTYPES, to_ir

    if data_type is None or data_type.strip().lower() in SUBTYPES:
        return None
    if re.match(r"(bp|n)?char(acter)?\b(?!\s+varying)", data_type.strip().lower()):
        return None  # compared by the source without the spaces it holds the value with
    held_as = "bigint" if is_integer_type(data_type) else to_ir(data_type)
    if held_as == "text" and not is_text_type(data_type):
        return None
    read = _KEY_VALUES.get(held_as)
    try:
        return None if read is None else read(value)
    except (ValueError, InvalidOperation):
        return None  # text that spells no value of the type


def _key_values(exprs: list[exp.Expr], column: Any, params: list[Any] | None) -> set[Any] | None:
    """The values of the key ``column`` that ``exprs``, what a condition compares it with, name,
    or None when any of them is not read, or is no value of the column's type: the condition then
    holds of rows it does not say. NULL is equal to no key, so it names none."""
    values: set[Any] = set()
    for expr in exprs:
        value, read = _literal_value(expr, params)
        if not read:
            return None
        if value is None:
            continue
        key = key_value(value, column.data_type)
        if key is None:
            return None
        values.add(key)
    return values


def _key_condition(
    cond: exp.Expr, name: str, keys: dict[str, Any], params: list[Any] | None, sole_table: bool
) -> tuple[str, set[Any]] | None:
    """The key column ``cond`` bounds and the values it names: ``key = value``, ``key IN (..)``,
    or an OR made only of equalities on one key column. None for anything else -- an OR with any
    other branch holds of rows whatever their key."""
    if not _is_read_whole(cond):
        return None
    columns = tuple(keys)
    if isinstance(cond, exp.Or):
        found = [_match_pk_eq(c, name, columns, sole_table) for c in _flatten_or(cond)]
    else:
        found = [_match_pk_eq(cond, name, columns, sole_table)]
    column = found[0][0]
    exprs = [value for _column, value in found if value is not None]
    if column is None:
        column, exprs = _match_pk_in(cond, name, columns, sole_table)
    elif any(other != column for other, _value in found):
        return None
    if column is None or not exprs:
        return None
    values = _key_values(exprs, keys[column], params)
    return None if values is None else (column, values)


def extract_key_bound(
    table: "Table",
    name: str,
    predicates: list[exp.Expr],
    params: list[Any] | None = None,
    *,
    sole_table: bool,
) -> PkBound | None:
    """The key values one reference to a row-level ``table``, read by ``name``, is read by: those
    ``predicates`` (``scope_predicates``) name, each a literal or a bound parameter. None when
    they name none.

    ``params`` (REQ-1865 amendment) is the statement's own bind-parameter values, in bind order --
    a Bolt/Cypher-transport statement's predicate is NEVER inlined as a literal (``customer_id =
    $1``, the value bound out-of-band), unlike the SQL-transport's own literal-inlined text."""
    keys = {c.name: c for c in table.columns if c.is_primary_key}
    named: dict[str, set[Any]] = {key: set() for key in keys}
    for pred in predicates:
        for cond in _flatten_and(pred):
            found = _key_condition(cond, name, keys, params, sole_table)
            if found is not None:
                named[found[0]] |= found[1]
    if len(keys) == 1:
        values = tuple((v,) for column in named.values() for v in column)
    elif keys and all(len(column) == 1 for column in named.values()):
        values = (tuple(next(iter(column)) for column in named.values()),)
    else:
        # A composite key is one point: values listed for each column do not say which pair up.
        values = ()
    if not values:
        return None
    return PkBound(
        source_id=table.source_id,
        schema_name=table.schema_name,
        table_name=table.table_name,
        pk_columns=tuple(keys),
        values=values,
    )


def extract_pk_bounds(
    ast: exp.Expr,
    row_materialized_tables: dict[str, "Table"],
    params: list[Any] | None = None,
) -> list[PkBound]:
    """The key bound of every row-materialized table ``ast`` reads by its key: the values each of
    its references is read by (``extract_key_bound``), together. A table any reference reads
    otherwise is absent from the result -- never an error (most statements don't touch a
    row-materialized table at all).

    ``row_materialized_tables`` maps bare table_name -> the registered ``Table`` (row_materialize
    already validated True with >=1 is_primary_key column, per ``Table._validate_row_materialize``)."""
    bounds: list[PkBound] = []
    for table_name, table in row_materialized_tables.items():
        refs = [ref for ref in ast.find_all(exp.Table) if ref.name == table_name]
        found = [
            extract_key_bound(
                table, r.alias_or_name, scope_predicates(r), params, sole_table=reads_alone(r)
            )
            for r in refs
        ]
        read = [bound for bound in found if bound is not None]
        if read and len(read) == len(refs):
            values = dict.fromkeys(v for bound in read for v in bound.values)
            bounds.append(replace(read[0], values=tuple(values)))
    return bounds


# -- REQ-1915: a row-level table read by any filter -------------------------------------------------


@dataclass(frozen=True)
class FilterBound:
    """A row-level table this statement reads through a filter that is not a key: the rows the
    filter selects are fetched from the source, written into the row-level replica and recorded
    with the filter, which is served from the replica until its TTL passes (REQ-1915).

    ``where`` is the filter as a tree over the table's own (unqualified) column names, every
    bound parameter inlined as a literal: the form it is pushed to the source and applied to the
    replica by (REQ-913). ``predicate`` is its PostgreSQL text, the one canonical form the filter
    is recorded and compared by."""

    source_id: str
    schema_name: str
    table_name: str
    pk_columns: tuple[str, ...]
    where: exp.Expr

    @property
    def predicate(self) -> str:
        return self.where.sql(dialect="postgres")


def _filter_value(e: exp.Expr, params: list[Any] | None) -> exp.Expr | None:
    """``e`` as a literal the filter can carry: a literal as written, or a bound parameter
    resolved from ``params``. None for anything else (a column, a function, a subquery)."""
    if isinstance(e, (exp.Literal, exp.Boolean, exp.Null)):
        return e.copy()
    if isinstance(e, exp.Neg) and isinstance(e.this, exp.Literal):
        return e.copy()
    value, ok = _literal_value(e, params)
    return exp.convert(value) if ok else None


def _filter_column(
    e: exp.Expr, name: str, columns: frozenset[str], sole_table: bool
) -> exp.Expr | None:
    """``e`` as one of the table's own columns, unqualified, or None when it is not one: a
    qualified column must name the table as it is read; an unqualified one is the table's only
    when the table is the one relation its SELECT reads (a join could make it another's)."""
    if not isinstance(e, exp.Column) or not _is_read_whole(e) or e.name not in columns:
        return None
    if e.table != name and (e.table or not sole_table):
        return None
    return exp.column(e.name, quoted=True)


def _filter_term(
    cond: exp.Expr,
    name: str,
    columns: frozenset[str],
    sole_table: bool,
    params: list[Any] | None,
) -> exp.Expr | None:
    """``cond`` rewritten as a filter over the table's own columns, or None when any part of it
    is not in the accepted set (= <> < <= > >= IN BETWEEN LIKE, IS [NOT] NULL, AND/OR/NOT of
    those), reads another relation, or names a value that is not a literal or bound parameter."""

    def column(e: exp.Expr) -> exp.Expr | None:
        return _filter_column(e, name, columns, sole_table)

    def value(e: exp.Expr) -> exp.Expr | None:
        return _filter_value(e, params)

    def operands(e: exp.Expr) -> dict[str, Any]:
        """``e``'s operands as the filter carries them, None for one it cannot."""
        if isinstance(e, (exp.And, exp.Or)):
            return {"this": term(e.this), "expression": term(e.expression)}
        if isinstance(e, (exp.Not, exp.Paren)):
            return {"this": term(e.this)}
        if isinstance(e, exp.In):
            values = [value(v) for v in e.expressions]
            whole = values and all(v is not None for v in values)
            return {"this": column(e.this), "expressions": values if whole else None}
        if isinstance(e, exp.Between):
            low, high = value(e.args["low"]), value(e.args["high"])
            return {"this": column(e.this), "low": low, "high": high}
        if isinstance(e, exp.Is):
            null = e.expression.copy() if isinstance(e.expression, exp.Null) else None
            return {"this": column(e.this), "expression": null}
        if isinstance(e, exp.Like) or column(e.this) is not None:
            return {"this": column(e.this), "expression": value(e.expression)}
        return {"this": value(e.this), "expression": column(e.expression)}

    def term(e: exp.Expr) -> exp.Expr | None:
        if isinstance(e, exp.Column) or not _is_read_whole(e):
            return None
        read = operands(e)
        if any(operand is None for operand in read.values()):
            return None
        return type(e)(**{**e.args, **read})  # with every flag it was given

    return term(cond)


def extract_filter_bound(
    table: "Table",
    name: str,
    predicates: list[exp.Expr],
    params: list[Any] | None = None,
    *,
    sole_table: bool,
) -> FilterBound | None:
    """The filter one reference to a row-level ``table``, read by ``name``, is read through
    (REQ-1915): every term of ``predicates`` (``scope_predicates``) that reads only this table's own
    columns, with literals and bound parameters, in the accepted predicate set — ANDed, in
    canonical PostgreSQL. None when no term qualifies: the reference is not filtered.

    A term that does not qualify (it reads another relation, or uses an operator outside the set)
    is left to the statement; the filter fetched is then wider than the statement needs, never
    narrower, and the statement's own WHERE still applies to what the replica returns."""
    columns = frozenset(c.name for c in table.columns)
    terms: list[exp.Expr] = []
    for pred in predicates:
        for cond in _flatten_and(pred):
            rewritten = _filter_term(cond, name, columns, sole_table, params)
            if rewritten is not None:
                terms.append(rewritten)
    if not terms:
        return None
    combined = terms[0] if len(terms) == 1 else exp.and_(*terms)
    return FilterBound(
        source_id=table.source_id,
        schema_name=table.schema_name,
        table_name=table.table_name,
        pk_columns=tuple(c.name for c in table.columns if c.is_primary_key),
        where=combined,
    )
