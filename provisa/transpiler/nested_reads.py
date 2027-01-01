# Copyright (c) 2026 Kenneth Stott
# Canary: 5f0c8a37-2d64-4e19-b7a1-93c6e84d0b52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship field's read as PostgreSQL runs it best (REQ-2404).

The compiler states each nested field as one grouped read of its target joined back by key
(``compiler.sql_selection.grouped_read``), which every engine reads. PostgreSQL reads the whole
target for one, so there a read whose key is indexed is stated per row of its parent::

    LEFT JOIN LATERAL (SELECT json_agg(_r) AS "_value" FROM (
        SELECT "t1"."id" AS "id", ... FROM trips AS "t1" WHERE "t1"."zone" = "t0"."id"
        ORDER BY "t1"."id" LIMIT 10) AS _r) AS "t1_read" ON TRUE

An index on the key reads a list's rows in their order and stops at its limit; a to-one is kept by
key (Memoize); a row is written under its columns' names, a third cheaper than json_build_object.
Siblings never multiply one another: each lateral answers one value. The rows, their order, their
limits, their filters and their masks are the grouped read's own, of which this is a restatement.

A short list (to-one, or a limit the request binds or the compiler writes, up to
``sql_selection.STATED_LIMIT``) whose key no index begins with is read per row too where it is
ordered by the columns a B-tree of its target begins with, all walked one way (REQ-2404, amended
2026-12-15): each parent walks that index in the list's order and stops at its limit, as a primary
key is walked for ``ORDER BY id LIMIT 1``, where the grouped read would sort the whole target.
Otherwise each parent would cost a scan of the target, so such a read stays grouped. Where
its parents are filtered or limited they are read once, first, and the read groups their keys'
rows alone::

    WITH _provisa_rows_t0 AS (SELECT "t0".* FROM zones AS "t0" WHERE ... LIMIT 10)
    SELECT ... FROM _provisa_rows_t0 AS "t0" LEFT JOIN (SELECT "t1"."zone" AS "_key0", ...
        WHERE "t1"."zone" IN (SELECT "t0"."id" FROM _provisa_rows_t0 AS "t0") GROUP BY ...) ...

The parents are the rows the statement itself reads, under their own rules, filter and limit, and
they are chosen once. Where a parent's value may equal two keys that differ (a double, two bigints
it rounds; ``TableIndexes.exact``), the read is grouped by the parents' values instead of its keys,
each row of every value it equals, and joined back by them: each parent is answered once. Which columns are indexed is told beforehand (:func:`mark_indexes`, from
``core.source_indexes``); a table nothing is told of has none.

A list walked in its order whose key an index also begins with is walked only for a parent with
more rows than its limit, counted by the key's index as each parent is read
(:func:`_walked_or_all`). PostgreSQL keeps one plan for every parent, made for the average key,
and a parent with fewer rows would walk the whole index; its rows are read by the key's index and
sorted instead.

A PostgreSQL source writes no JSON of such a read: it answers the text of the rows themselves, one
after another, and the compiled encoder writes their JSON, the same bytes
(``rust/encoders/json/src/rows.rs``)::

    SELECT ... COALESCE("t1_read"."_value", CAST('[]' AS TEXT)) ... LEFT JOIN LATERAL (
        SELECT '[' || string_agg(CAST(_r AS TEXT), '') || ']' AS "_value"
        FROM (SELECT "t1"."id" AS "_v0", ...) AS _r)

Their text and no array of them: an array holds every row until the last is read, in four times the
memory, and its text quotes each row again. A row with a read nested in it is followed by that
read's own text, not holding it: held, its quotes would be doubled at every level. What each value
of a row is named and is, the statement's tree says once, beside its text (:func:`row_shapes`). A
column of a type the encoder reads goes as it is, its type told beforehand (:func:`mark_values`);
any other value as ``to_json`` of it, which is what PostgreSQL's JSON of a row writes of it. A read
whose value the statement does more with than answer it (a list inside an aggregate's ``nodes``)
stays JSON, as does one of a table nothing is told of.

A to-one whose key names one row of its table is joined as it is, with no lateral, where the
parent's column is compared with that key exactly (``TableValues.compares``): two bigint keys may
equal one double, and the parent would be answered twice.

A name PostgreSQL's columns cannot carry (longer than 63 bytes, given twice, ``_r`` itself) keeps the
JSON object the compiler wrote, and so do the federation engine (``rows_as_objects``), whose
statements pg_duckdb may run, and a database that speaks PostgreSQL's protocol without being
PostgreSQL (``typed_transpile.direct_engine_kind``). A join of any other shape is left as it is.

DuckDB and SQLite read every nested field grouped, over the keys of the parents alone where those are
filtered or limited (:func:`of_kept_parents`): the parents are paged first, and JSON is built for
their children only."""

# Requirements: REQ-2404, REQ-2399, REQ-913

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import one_with
from provisa.compiler.sql_nodes import all_of, as_, col, ident, left_join, subquery, table_alias
from provisa.compiler.sql_selection import (
    READ_FIRST,
    READ_KEY,
    READ_ROW,
    READ_ROWS,
    READ_VALUE,
    STATED_LIMIT,
)

if TYPE_CHECKING:
    from provisa.core.source_indexes import (
        ColumnType,
        Indexes,
        TableIndexes,
        Values,
    )

#: A list's rows, and the alias the whole row is read by.
_ROW = "_r"
#: PostgreSQL cuts a longer identifier short.
_NAME_BYTES = 63
#: Where a table of the statement holds its indexes' columns, each index's in order.
_INDEXES = "provisa_indexes"
#: Where a join this module states holds that it is of a to-one's table and what is read of it.
_PLAIN = "provisa_plain_read"
#: What the parents a grouped read takes its keys from are named by, with their alias.
_PARENTS = "_provisa_rows_"

#: Where a table of the statement holds what is told of its values.
_VALUES = "provisa_values"
#: Where the statement's root holds the shape of each column that answers rows.
_SHAPES = "provisa_row_shapes"
#: The text of a list of no rows.
_NO_ROWS = "[]"
#: What follows a row for a read nested in it that has none.
_NO_ROW = "-"

#: Greenplum answers a read stated per row of its parent without some of the parents' rows
#: (verified live, tests/integration/test_nested_values_on_pg_wire_databases.py): there each read
#: stays the grouped one.
GROUPED_ONLY = frozenset({"greenplum"})
#: The dialects, PostgreSQL's aside, whose engine computes a ``MATERIALIZED`` CTE once however often
#: it is read. Parents chosen by a limit are read twice, for the answer and for the keys of the
#: children: an engine that computed them each time (Trino, ClickHouse, BigQuery, MariaDB, which
#: ``mysql`` names too) could choose others where the order ties or a row was written between, and
#: answer a parent without its children. There the read stays grouped over the whole target.
COMPUTES_ONCE = frozenset({"duckdb", "sqlite"})
#: The engines of PostgreSQL's dialect whose nested reads are written with json_build_object, its
#: JSON verified live: none parses PostgreSQL 16's JSON_OBJECT('k': v).
BUILDS_WITH_CALLS = frozenset({"cockroachdb", "greenplum", "opengauss", "yugabytedb"})


@dataclass
class _Read:
    """What a grouped read states: the select its rows are read by, its keys with the parent's
    value each equals, the object of a row, and which of the rows it keeps, in what order."""

    rows: exp.Select
    keys: list[tuple[exp.Expr, exp.Expr]]
    value: exp.Expr
    to_one: bool
    order: list[exp.Expr] = field(default_factory=list)
    distinct: list[exp.Expr] = field(default_factory=list)
    limits: list[exp.Expr] = field(default_factory=list)
    offset: exp.Expr | None = None
    conditions: list[exp.Expr] = field(default_factory=list)

    @property
    def chooses(self) -> bool:
        """Whether a nested read is worth reading for the kept rows alone."""
        return bool(self.to_one or self.distinct or self.limits or self.offset is not None)


def _source(select: exp.Select) -> exp.Expr:
    return (select.args.get("from_") or select.args["from"]).this


def _conjuncts(node: exp.Expr | None) -> list[exp.Expr]:
    if node is None:
        return []
    node = node.unnest()
    if isinstance(node, exp.And):
        return [*_conjuncts(node.this), *_conjuncts(node.expression)]
    return [node]


def _named(select: exp.Select) -> dict[str, exp.Expr]:
    return {p.alias_or_name: p.unalias() for p in select.expressions}


def _joined_keys(join: exp.Join) -> list[tuple[str, exp.Expr]] | None:
    """Each (key name, the parent's value it equals) of a read's LEFT JOIN; None for another."""
    if str(join.side).upper() != "LEFT" or not isinstance(join.this, exp.Subquery):
        return None
    alias = join.this.alias
    if not alias.endswith("_read") or not isinstance(join.this.this, exp.Select):
        return None
    pairs = []
    for conjunct in _conjuncts(join.args.get("on")):
        left = conjunct.this if isinstance(conjunct, exp.EQ) else None
        if not (
            isinstance(left, exp.Column) and left.table == alias and left.name.startswith(READ_KEY)
        ):
            return None
        pairs.append((left.name, conjunct.expression))
    return pairs or None


def _is_number(node: exp.Expr, value: str) -> bool:
    return isinstance(node, exp.Literal) and not node.is_string and node.this == value


def _keep(read: _Read, conjunct: exp.Expr, keys: dict[str, exp.Expr]) -> bool:
    """``conjunct``, a condition over a read's numbered rows, taken into ``read``; False for one it
    has no place for."""
    columns = list(conjunct.find_all(exp.Column))
    if columns and all(c.name in keys for c in columns):
        # A literal of the parent's key carried to the read (sql_rewrite).
        read.conditions.append(
            conjunct.transform(
                lambda n: keys[n.name].copy() if isinstance(n, exp.Column) else n, copy=True
            )
        )
        return True
    if not isinstance(conjunct, (exp.EQ, exp.LTE, exp.GT)):
        return False
    place, bound = conjunct.this.unnest(), conjunct.expression
    if isinstance(place, exp.Sub):
        read.offset, place = place.expression, place.this
    if not isinstance(place, exp.Column):
        return False
    if isinstance(conjunct, exp.GT) and place.name == READ_ROW:
        read.offset = bound
    elif isinstance(conjunct, exp.LTE) and place.name == READ_ROW:
        read.limits.append(bound)
    elif isinstance(conjunct, exp.EQ) and place.name == READ_ROW and _is_number(bound, "1"):
        read.to_one = True
    else:
        return place.name == READ_FIRST and isinstance(conjunct, exp.EQ) and _is_number(bound, "1")
    return True


def _ranking(node: exp.Expr | None) -> list[exp.Expr]:
    order = node.args.get("order") if isinstance(node, exp.Window) else None
    return [] if order is None else order.expressions


def _read_of(join: exp.Join) -> _Read | None:
    """The grouped read ``join`` brings, or None for a join of any other shape."""
    joined = _joined_keys(join)
    if joined is None:
        return None
    select = join.this.this
    source = _source(select)
    numbered = isinstance(source, exp.Subquery) and source.alias == READ_ROWS
    rows = source.this if numbered else select
    if not isinstance(rows, exp.Select):
        return None
    named = _named(rows)
    if READ_VALUE not in named or any(name not in named for name, _ in joined):
        return None
    keys = [(named[name], outer) for name, outer in joined]
    value = named[READ_VALUE]
    if not numbered:
        if not isinstance(value, exp.JSONArrayAgg) or not isinstance(value.this, exp.JSONObject):
            return None
        return _Read(rows, keys, value.this, to_one=False)
    if not isinstance(value, exp.JSONObject):
        return None
    read = _Read(rows, keys, value, to_one=False)
    where = select.args.get("where")
    inner = {name: node for name, node in named.items() if name.startswith(READ_KEY)}
    for conjunct in _conjuncts(where.this if where is not None else None):
        if not _keep(read, conjunct, inner):
            return None
    read.order = _ranking(named.get(READ_ROW))
    first = named.get(READ_FIRST)
    if isinstance(first, exp.Window):
        read.distinct = first.args["partition_by"][len(inner) :]
        read.order = max(read.order, _ranking(first), key=len)
    return read


def _row_values(value: exp.JSONObject) -> list[exp.Expr] | None:
    """The object's members as columns of their names; None where a name is none PostgreSQL's
    columns carry."""
    names, values = [], []
    for pair in value.expressions:
        if not isinstance(pair, exp.JSONKeyValue) or not isinstance(pair.this, exp.Literal):
            return None
        names.append(pair.this.this)
        values.append(pair.expression)
    if not names or _ROW in names or "" in names or len(set(names)) != len(names):
        return None
    if any(len(name.encode()) > _NAME_BYTES for name in names):
        return None
    return [as_(value.copy(), name) for name, value in zip(names, values)]


@dataclass
class _Member:
    """A member of a read's object: its name, its value as the compiler wrote it, how the encoder
    reads it, the JSON of one every row has alike, and the read nested there, if one is."""

    pair: exp.JSONKeyValue
    kind: str
    constant: str | None
    read: str | None

    @property
    def name(self) -> str:
        return self.pair.this.this


@dataclass
class _Packed:
    """What a row of a read that answers rows holds: its own values, and those of the reads nested
    in it, which follow it. Within it, each level would double the quotes of the one below."""

    values: list[exp.Expr]
    nested: list[exp.Expr]

    def carried(self) -> list[exp.Expr]:
        """What is selected of each row: its values, or the one text of it and what follows it."""
        return [self.row()] if self.nested else self.values

    def row(self) -> exp.Expr:
        """The text of a row, and of the reads that follow it."""
        row = _text_of(exp.Anonymous(this="ROW", expressions=self.values))
        for read in self.nested:
            none = exp.Coalesce(this=read, expressions=[exp.Literal.string(_NO_ROW)])
            row = exp.DPipe(this=row, expression=none)
        return row


def _listed(row: exp.Expr, order: list[exp.Expr] | None = None) -> exp.Expr:
    """The text of the list of each ``row``, a row's text, in ``order``."""
    apart: exp.Expr = exp.Literal.string("")
    if order is not None:
        apart = exp.Order(this=apart, expressions=order)
    rows = exp.Anonymous(this="string_agg", expressions=[row, apart])
    opened = exp.DPipe(this=exp.Literal.string("["), expression=rows)
    return exp.DPipe(this=opened, expression=exp.Literal.string("]"))


@dataclass
class _Rows:
    """A read answered as rows."""

    members: list[_Member]

    def packed(
        self, below: Mapping[str, tuple[Any, ...]]
    ) -> tuple[tuple[tuple[str, str, Any], ...], _Packed]:
        """What the encoder is told of each member, and what a row holds. ``below``: the shapes of
        the reads nested in this one that answer rows too."""
        said: list[tuple[str, str, Any]] = []
        values: list[exp.Expr] = []
        nested: list[exp.Expr] = []
        for member in self.members:
            value, kind = member.pair.expression, member.kind
            if member.read is not None and member.read in below:
                said.append((member.name, "rows", below[member.read]))
                nested.append(value.copy())
                continue
            said.append((member.name, "json" if kind == _TO_JSON else kind, member.constant))
            if kind == "digits":
                values.append(value.unnest().this.copy())
            elif kind == _TO_JSON:
                values.append(exp.Anonymous(this="to_json", expressions=[value.copy()]))
            elif kind != "constant":
                values.append(value.copy())
        return tuple(said), _Packed(values, nested)


#: A member PostgreSQL writes the JSON of.
_TO_JSON = "to_json"
#: A text whose JSON is itself in quotes.
_PLAIN_TEXT = re.compile(r"[A-Za-z0-9_ .:-]*", re.ASCII)


def _is_text(to: exp.Expr) -> bool:
    return (
        isinstance(to, exp.DataType)
        and to.this in (exp.DataType.Type.TEXT, exp.DataType.Type.VARCHAR)
        and not to.expressions
    )


def _member(value: exp.Expr, read: _Read) -> tuple[str, str | None] | None:
    """What a row of ``read`` holds for the member ``value``, and the JSON of one every row has
    alike: how the encoder reads it (``source_indexes.KINDS``), the ``digits`` of a number the
    answer writes as a string, or ``_TO_JSON``. None for a value of no type of its own."""
    value = value.unnest()
    if isinstance(value, (exp.Parameter, exp.Placeholder)):
        return None
    if isinstance(value, exp.Null):
        return "constant", "null"
    cast = type(value) is exp.Cast and _is_text(value.args["to"])
    held = value.this if cast else value
    if isinstance(held, exp.Literal) and held.is_string:
        if not _PLAIN_TEXT.fullmatch(held.this):
            return ("text", None) if cast else None
        return "constant", f'"{held.this}"'
    told = _kind_of(held, read) if isinstance(held, exp.Column) else None
    if cast:
        return ("digits" if told == "number" else "text"), None
    return told or _TO_JSON, None


def _kind_of(column: exp.Column, read: _Read) -> str | None:
    """How the encoder reads the table's column ``column`` is, where it reads its text."""
    found = _table_of(_relation(read.rows, column.table), [column.name])
    if found is None:
        return None
    table, (name,) = found
    told = table.meta.get(_VALUES)
    return None if told is None else told.kinds.get(name)


def _as_rows(read: _Read) -> _Rows | None:
    """``read`` answered as its rows; None where nothing is told of its table's values, or a row
    would hold none."""
    found = _table_of(_source(read.rows), [])
    if found is None or _VALUES not in found[0].meta:
        return None
    members = []
    for pair in read.value.expressions:
        if not isinstance(pair, exp.JSONKeyValue) or not isinstance(pair.this, exp.Literal):
            return None
        member = _member(pair.expression, read)
        if member is None:
            return None
        members.append(_Member(pair, *member, _read_in(pair.expression)))
    return _Rows(members) if any(m.kind != "constant" for m in members) else None


def _read_in(value: exp.Expr) -> str | None:
    """The read whose value ``value`` is: as it is, with an empty list for none, or where its
    parent joined. None for any other expression."""
    value = value.unnest()
    if isinstance(value, exp.Column):
        return value.table if value.name == READ_VALUE else None
    if isinstance(value, exp.Coalesce):
        return _read_in(value.this) if _is_empty_list(value.expressions) else None
    if isinstance(value, exp.Case) and value.this is None and value.args.get("default") is None:
        (*others, only) = value.args["ifs"]
        return None if others else _read_in(only.args["true"])
    return None


def _is_empty_list(values: list[exp.Expr]) -> bool:
    (*others, only) = values
    return (
        not others
        and isinstance(only, exp.Cast)
        and isinstance(only.this, exp.Literal)
        and only.this.this == "[]"
    )


def _none_as_rows(value: exp.Expr) -> None:
    """The empty list ``value`` (:func:`_read_in`) answers for no rows, as rows, in place."""
    for node in value.find_all(exp.Coalesce):
        if _is_empty_list(node.expressions):
            node.set("expressions", [_text_of(exp.Literal.string(_NO_ROWS))])


def _text_of(rows: exp.Expr) -> exp.Expr:
    """``rows``, a row or the list of none, as PostgreSQL's text of it."""
    return exp.Cast(this=rows, to=exp.DataType(this=exp.DataType.Type.TEXT))


def _grouped_rows(select: exp.Select, read: _Read, packed: _Packed) -> None:
    """The grouped read ``select`` answering its rows, in place. Where it chooses among numbered
    rows, those hold the columns the values are read of and no value made of them."""
    if select is not read.rows:
        held: dict[str, str] = {}
        columns: list[exp.Expr] = []

        def carried(node: exp.Expr) -> exp.Expr:
            said = node.sql()
            if said not in held:
                held[said] = f"_c{len(held)}"
                columns.append(as_(node.copy(), held[said]))
            return col(held[said], READ_ROWS)

        def read_of(values: list[exp.Expr]) -> list[exp.Expr]:
            return [
                carried(value)
                if value.find(exp.Query) is not None
                else value.transform(lambda n: carried(n) if isinstance(n, exp.Column) else n)
                for value in values
            ]

        packed = _Packed(read_of(packed.values), read_of(packed.nested))
        kept = [p for p in read.rows.expressions if p.alias_or_name != READ_VALUE]
        read.rows.set("expressions", [*kept, *columns])
    row = packed.row()
    answered = next(p for p in select.expressions if p.alias_or_name == READ_VALUE)
    listed = answered.unalias()
    if isinstance(listed, exp.JSONArrayAgg):
        order = listed.this.expressions if isinstance(listed.this, exp.Order) else None
        answer = _listed(row, order)
    else:
        answer = row
    answered.replace(as_(answer, READ_VALUE))


def _by_unique(read: _Read, select: exp.Select) -> bool:
    """Whether a row of ``select``, the parent of the to-one ``read``, names one row of its table:
    by a unique key, each column of it compared as its index compares it."""
    found = _key_table(read) if read.to_one else None
    told = None if found is None else found[0].meta.get(_VALUES)
    if found is None or told is None or not told.unique:
        return False
    exact = {
        name
        for name, (_, outer) in zip(found[1], read.keys, strict=True)
        if name in told.compares and told.compares[name] == _compared_as(outer, select)
    }
    return any(set(key) <= exact for key in told.unique)


def _compared_as(outer: exp.Expr, select: exp.Select) -> str | None:
    """How ``outer``, a value of ``select``'s row, compares (``TableValues.compares``); None where
    it is no table's column, or nothing is told of it."""
    if not isinstance(outer, exp.Column):
        return None
    found = _table_of(_relation(select, outer.table), [outer.name])
    told = None if found is None else found[0].meta.get(_VALUES)
    return None if found is None or told is None else told.compares.get(found[1][0])


def _joined(read: _Read, taken: set[str]) -> list[exp.Join] | None:
    """The table of the to-one ``read`` joined by its key, and the reads nested in it after; None
    where it reads beside another table, or under an alias of ``taken``."""
    joins = [j.copy() for j in read.rows.args.get("joins") or []]
    named = {_source(read.rows).alias_or_name, *(j.this.alias_or_name for j in joins)}
    if named & taken or not all(
        isinstance(j.this, exp.Lateral) or _joined_keys(j) is not None or _is_plain(j)
        for j in joins
    ):
        return None
    return [left_join(_source(read.rows).copy(), all_of(_conditions(read))), *joins]


def _is_plain(join: exp.Join) -> bool:
    return bool(join.meta.get(_PLAIN))


def _is_nested(join: exp.Join) -> bool:
    """Whether ``join`` brings a read nested in a read's rows, not a table beside them."""
    return isinstance(join.this, exp.Lateral) or _joined_keys(join) is not None or _is_plain(join)


def _conditions(read: _Read) -> list[exp.Expr]:
    """What a row of ``read`` is of a parent by: the keys equal, and the read's own filter."""
    where: list[exp.Expr] = [
        exp.EQ(this=key.copy(), expression=outer.copy()) for key, outer in read.keys
    ]
    own = read.rows.args.get("where")
    if own is not None:
        where.append(
            own.this.copy() if isinstance(own.this, exp.Paren) else exp.Paren(this=own.this.copy())
        )
    return where + read.conditions


def _order_carried(order: list[exp.Expr], target: str) -> tuple[list[exp.Expr], list[exp.Expr]]:
    """What ``order`` reads of a table beside ``target`` (REQ-202: a related object's field), as
    columns the chosen rows carry, and ``order`` over those rows, read under ``target``."""
    columns: list[exp.Expr] = []
    over: list[exp.Expr] = []
    for term in order:
        term = term.copy()
        if any(c.table not in ("", target) for c in term.find_all(exp.Column)):
            name = f"_o{len(columns)}"
            columns.append(as_(term.this.copy(), name))
            term.set("this", col(name, target))
        over.append(term)
    return columns, over


def _lateral(
    read: _Read,
    alias: str,
    *,
    as_objects: bool,
    packed: _Packed | None = None,
    counted: bool = False,
) -> exp.Join:
    """``read`` stated per row of its parent; ``packed`` what its rows hold, where it answers
    rows; ``counted``: its rows are walked in its order only where the parent has more than it
    keeps (:func:`_walked_unless_few`)."""
    rows = read.rows
    source = _source(rows)
    joins = [j.copy() for j in rows.args.get("joins") or []]
    nested = [j for j in joins if _is_nested(j)]
    beside = [j for j in joins if not any(j is n for n in nested)]
    where = _conditions(read)

    def ordered(select: exp.Select) -> exp.Select:
        if read.order:
            select.set("order", exp.Order(expressions=[o.copy() for o in read.order]))
        return select

    def chosen(select: exp.Select) -> exp.Select:
        """The read's rows, kept as it keeps them, in its order."""
        select.set("from_", exp.From(this=source.copy()))
        select.set("joins", beside or None)
        select.set("where", exp.Where(this=all_of(where)))
        if read.distinct:
            on = exp.Tuple(expressions=[d.copy() for d in read.distinct])
            select.set("distinct", exp.Distinct(on=on))
        ordered(select)
        limits = [exp.Literal.number(1)] if read.to_one else [n.copy() for n in read.limits]
        if limits:
            least = (
                limits[0] if len(limits) == 1 else exp.Least(this=limits[0], expressions=limits[1:])
            )
            select.set("limit", exp.Limit(expression=least))
        if read.offset is not None:
            select.set("offset", exp.Offset(expression=read.offset.copy()))
        return select

    columns = None if as_objects else _row_values(read.value)  # pyright: ignore[reportArgumentType]
    if packed is not None:
        values = [as_(value, f"_v{i}") for i, value in enumerate(packed.carried())]
    else:
        values = columns if columns is not None else [as_(read.value.copy(), READ_VALUE)]
    # A sort carries what is selected beside it, so the rows are chosen before a value is made.
    if not (nested and read.chooses) and not (read.order and not read.to_one and read.chooses):
        held = chosen(exp.Select(expressions=values))
        held.set("joins", [*beside, *nested] or None)
    else:
        # ... and before the reads nested in them run.
        target = source.alias_or_name
        star = exp.Column(this=exp.Star(), table=ident(target))
        carried, over = _order_carried(read.order, target)
        kept: exp.Query = chosen(exp.Select(expressions=[star, *carried]))
        if counted:
            kept = _walked_or_all(kept, read)
        held = exp.Select(
            expressions=values, from_=exp.From(this=subquery(kept, target)), joins=nested or None
        )
        if nested and over:
            held.set("order", exp.Order(expressions=over))
    whole_row = exp.Column(this=exp.to_identifier(_ROW))
    row: exp.Expr = col(READ_VALUE, _ROW) if columns is None else whole_row
    if packed is not None:
        of = col("_v0", _ROW) if packed.nested else _text_of(whole_row)
        answer: exp.Expr = of if read.to_one else _listed(of)
    elif not read.to_one:
        answer = exp.Anonymous(this="json_agg", expressions=[row])
    elif columns is None:
        answer = row
    else:
        answer = exp.Anonymous(this="row_to_json", expressions=[row])
    whole = exp.Select(
        expressions=[as_(answer, READ_VALUE)],
        from_=exp.From(
            this=exp.Subquery(this=held, alias=exp.TableAlias(this=exp.to_identifier(_ROW)))
        ),
    )
    lateral = exp.Lateral(
        this=exp.Subquery(this=whole), view=False, outer=False, alias=table_alias(alias)
    )
    return left_join(lateral, exp.true())


def mark_indexes(tree: exp.Expr, indexes: Indexes) -> exp.Expr:
    """``tree``, in the names its database gives its tables, with each table ``indexes`` tells of
    holding its indexes' columns, in place."""
    for table in tree.find_all(exp.Table):
        held = indexes.get((table.db, table.name))
        if held is not None:
            table.meta[_INDEXES] = held
    return tree


def mark_values(tree: exp.Expr, values: Values) -> exp.Expr:
    """``tree``, in the names its database gives its tables, with each table ``values`` tells of
    holding it, in place."""
    for table in tree.find_all(exp.Table):
        held = values.get((table.db, table.name))
        if held is not None:
            table.meta[_VALUES] = held
    return tree


def row_shapes(tree: exp.Expr | None) -> Mapping[int, tuple[Any, ...]]:
    """The shape of each column of the statement ``tree`` that answers rows, by the column's place:
    what ``provisa._encoders.json.RowsShape`` is made of."""
    return {} if tree is None else tree.meta_get(_SHAPES) or {}


def _relation(select: exp.Select, alias: str) -> exp.Expr | None:
    """The relation ``select`` reads by ``alias``."""
    read = [_source(select), *(j.this for j in select.args.get("joins") or [])]
    return next((r for r in read if r.alias_or_name == alias), None)


def _table_of(relation: exp.Expr | None, names: list[str]) -> tuple[exp.Table, list[str]] | None:
    """The table ``relation`` reads the columns ``names`` of, and their names there: itself, or
    the one beneath a governed relation that only filters and masks it. None where a name is no
    column of one table (a masked key) or the rows are not the table's own."""
    while True:
        if isinstance(relation, exp.Table):
            return relation, names
        select = relation.this if isinstance(relation, exp.Subquery) else None
        if not isinstance(select, exp.Select) or any(
            select.args.get(part)
            for part in ("joins", "group", "having", "distinct", "limit", "offset", "qualify")
        ):
            return None
        relation = _source(select)
        held = _named(select)
        if len(select.expressions) != 1 or not select.is_star:
            columns = [held.get(name) for name in names]
            if not all(
                isinstance(c, exp.Column) and c.table in ("", relation.alias_or_name)
                for c in columns
            ):
                return None
            names = [c.name for c in columns if c is not None]


def _columns_table(read: _Read, columns: list[exp.Expr]) -> tuple[exp.Table, list[str]] | None:
    """The table ``columns``, columns of one relation ``read`` reads, are of, and their names
    there."""
    held = [c for c in columns if isinstance(c, exp.Column)]
    alias = held[0].table if held else ""
    if len(held) != len(columns) or any(c.table != alias for c in held):
        return None
    return _table_of(_relation(read.rows, alias), [c.name for c in held])


def _key_table(read: _Read) -> tuple[exp.Table, list[str]] | None:
    """The table ``read``'s keys are columns of, and their names there."""
    return _columns_table(read, [key for key, _ in read.keys])


def _column_type(outer: exp.Column, select: exp.Select) -> ColumnType | None:
    """The type of ``outer``, a column of ``select``'s row, by the table it is read from; None
    where it is no table's column, or nothing is told of the table."""
    while True:
        relation = (
            _relation(select, outer.table)
            if outer.table or select.args.get("joins")
            else _source(select)
        )
        if isinstance(relation, exp.Table):
            held = relation.meta.get(_INDEXES, ())
            return None if isinstance(held, tuple) else held.types.get(outer.name)
        below = relation.this if isinstance(relation, exp.Subquery) else None
        if not isinstance(below, exp.Select):
            return None
        column = _named(below).get(outer.name)
        if column is None and below.is_star and not below.args.get("joins"):
            column = exp.column(outer.name, quoted=True)
        if not isinstance(column, exp.Column):
            return None
        outer, select = column, below


def _index_columns(table: exp.Table) -> list[tuple[str, ...]]:
    """The names of the columns of each index ``table`` is told to hold, in the index's order."""
    held = table.meta.get(_INDEXES, ())
    if isinstance(held, tuple):
        return list(held)
    return [tuple(c.name for c in index) for index in held.indexes]


def _by_key(read: _Read, select: exp.Select) -> bool:
    """Whether an index begins with the read's keys and is looked up by the values of its parents,
    rows of ``select``: it finds a parent's rows."""
    found = _key_table(read)
    if found is None:
        return False
    table, names = found
    if not any(
        set(index[: len(names)]) == set(names) and len(index) >= len(names)
        for index in _index_columns(table)
    ):
        return False
    held = table.meta.get(_INDEXES, ())
    return isinstance(held, tuple) or not _looked_up_by_none(held, names, read, select)


def _by_index(read: _Read, select: exp.Select) -> bool:
    """Whether the rows of a parent, a row of ``select``, are found by an index, and those of each
    read nested in it, which runs as often: one that begins with the read's keys, or, for a short
    read, one walked in its order (REQ-2404, amended 2026-12-15). Walked in that order, PostgreSQL
    stops at the parent's last row kept; without either index each parent would scan the whole
    table."""
    return (_by_key(read, select) or _walked_in_order(read)) and _below_by_index(read)


def _walked_in_order(read: _Read) -> bool:
    """Whether a parent's rows of ``read`` are found by walking an index of the table its keys are
    of in the read's order, to its limit (REQ-2404, amended 2026-12-15): the order is of the
    columns an index begins with, each kept in it under the column's own collation, all read
    forward or all backward. Only a short list is walked: one cut by no more than a role's row
    limit would walk the whole index for each parent (:func:`_short`)."""
    if not read.order or read.distinct or not _short(read):
        return False
    found = _key_table(read)
    if found is None:
        return False
    table = found[0]
    terms = []
    for term in read.order:
        column = term.this if isinstance(term, exp.Ordered) else None
        if not isinstance(column, exp.Column):
            return False
        found = _table_of(_relation(read.rows, column.table), [column.name])
        if found is None or found[0] is not table:
            return False
        desc = bool(term.args.get("desc"))
        # Unstated, PostgreSQL puts nulls last ascending and first descending.
        nulls_first = term.args.get("nulls_first")
        terms.append((found[1][0], (desc, desc if nulls_first is None else bool(nulls_first))))
    return any(_in_order(index, terms) for index in _kept_orders(table.meta.get(_INDEXES, ())))


def _short(read: _Read) -> bool:
    """Whether a parent keeps few of its rows: it is to-one, or one of its limits is the
    request's own, bound (a paged or filtered list's), or a number of at most the bound the
    compiler writes one up to (``sql_selection.STATED_LIMIT``). A list held by the role's row cap
    alone is not."""
    return read.to_one or any(
        isinstance(limit, (exp.Parameter, exp.Placeholder))
        or (
            isinstance(limit, exp.Literal)
            and not limit.is_string
            and limit.this.isdigit()
            and int(limit.this) <= STATED_LIMIT
        )
        for limit in read.limits
    )


#: The table a parent's rows are counted in, and the read that says whether it has many, by name.
_COUNTED = "_provisa_counted"
_MANY = "_many"
_HAS_MANY = "_provisa_has_many"
#: How many more rows than its limit a parent may have and still have them all read and sorted: a
#: parent with a few more than the limit would still walk most of the table.
_MORE_SORTED = 100


def _walked_unless_few(read: _Read, select: exp.Select) -> bool:
    """Whether a list walked in its order (:func:`_walked_in_order`) whose key a B-tree also
    begins with is walked only for a parent with more rows than the list keeps (REQ-2404).

    PostgreSQL plans a list by the average key, and keeps one plan for every parent of a prepared
    statement: walking the order's index, it expects to stop at the limit soon, and for a parent
    with fewer rows than the limit it reads the whole table. Its rows are all the list keeps, read
    by the key's index and sorted. That is done for the one parent ``select`` picks by its key
    (:func:`_one_parent`), where a list is ordered by a key of its table, so the sort and the walk
    put its rows in one order. An index that begins with the key and then the order's columns
    already walks a parent's own rows; a list with an offset, or beside another table, is left as
    it is."""
    if (
        read.to_one
        or read.offset is not None
        or read.distinct
        or not read.limits
        or len(read.keys) != 1
        or any(not _is_nested(j) for j in read.rows.args.get("joins") or [])
    ):
        return False
    key, outer = read.keys[0]
    if not (
        isinstance(key, exp.Column)
        and isinstance(outer, exp.Column)
        and key.table == _source(read.rows).alias_or_name
    ):
        return False
    if not (_by_key(read, select) and _walked_in_order(read)):
        return False
    found = _key_table(read)
    ordered = _columns_table(read, [term.this for term in read.order])
    if found is None or ordered is None:
        return False
    table, (name,) = found
    told = table.meta.get(_VALUES)
    if told is None or not any(set(unique) <= set(ordered[1]) for unique in told.unique):
        return False
    kept = _kept_orders(table.meta.get(_INDEXES, ()))
    if not any(index and index[0][0] == name and index[0][1] is not None for index in kept):
        return False  # The count reads the key's index in its order: a B-tree's.
    walked = (name, *ordered[1])
    return not any(index[: len(walked)] == walked for index in _index_columns(table))


def _walked_or_all(kept: exp.Select, read: _Read) -> exp.Query:
    """``kept``, a parent's rows of ``read`` walked in its order to its limit, read so only where
    the parent has more rows than the limit and ``_MORE_SORTED``; otherwise every row the parent
    has, by the key's index, sorted and cut to the limit (:func:`_walked_unless_few`). Which it
    is, PostgreSQL finds as the parent is read, by counting the key's index entries past that
    many: the plan it keeps holds both reads and runs one. Each keeps the first rows in the read's
    order.

    The count reads the table's own index entries, under no rule of the rows: either read answers
    the same rows, so it chooses only how they are found. It reads them in the key's order from
    the parent's value on, and asks whether the entry past that many is still the parent's: of
    the keys from a value on, PostgreSQL expects many, so it walks the index and stops there,
    whether or not the table's pages are known to be visible. Asked for the parent's key alone, it
    may take the key for a rare one and gather all its entries first. The parent's rows are read whole
    before they are sorted (``OFFSET 0``): read under the order and its limit, PostgreSQL could
    walk the order's index again. The count is made once, beside both reads (``OFFSET 0`` again:
    merged into each, it would be made twice)."""
    (_, outer), *_ = read.keys
    found = _key_table(read)
    assert found is not None, "a read counted by its key reads its key's table"
    table, (name,) = found
    target = _source(read.rows).alias_or_name
    limit = kept.args["limit"].expression
    probe = table.copy()
    probe.set("alias", table_alias(_COUNTED))
    key = col(name, _COUNTED)
    past = exp.Add(this=limit.copy(), expression=exp.Literal.number(_MORE_SORTED))
    # The key past that many entries of the index, from the parent's value on.
    further = exp.Select(
        expressions=[key.copy()],
        from_=exp.From(this=probe),
        where=exp.Where(this=exp.GTE(this=key.copy(), expression=outer.copy())),
        order=exp.Order(expressions=[exp.Ordered(this=key.copy(), nulls_first=False)]),
        offset=exp.Offset(expression=past),
        limit=exp.Limit(expression=exp.Literal.number(1)),
    )
    many = exp.Exists(
        this=exp.Select(
            expressions=[exp.Literal.number(1)],
            from_=exp.From(this=subquery(further, _COUNTED)),
            where=exp.Where(this=exp.EQ(this=key.copy(), expression=outer.copy())),
        )
    )

    def when(select: exp.Select, condition: exp.Expr) -> exp.Select:
        held = select.args["where"].this
        select.set("where", exp.Where(this=all_of([held, condition])))
        return select

    counted = exp.Select(
        expressions=[as_(many, _MANY)], offset=exp.Offset(expression=exp.Literal.number(0))
    )
    is_many = col(_MANY, _HAS_MANY)
    walked = when(kept.copy(), is_many)
    whole = when(kept.copy(), exp.Not(this=is_many.copy()))
    whole.set("order", None)
    whole.set("limit", None)
    whole.set("offset", exp.Offset(expression=exp.Literal.number(0)))
    every = exp.Select(
        expressions=[exp.Column(this=exp.Star(), table=ident(target))],
        from_=exp.From(this=subquery(whole, target)),
        order=kept.args["order"].copy(),
        limit=kept.args["limit"].copy(),
    )
    either = exp.Union(
        this=exp.Subquery(this=walked), expression=exp.Subquery(this=every), distinct=False
    )
    lateral = exp.Lateral(
        this=exp.Subquery(this=either), view=False, outer=False, alias=table_alias(target)
    )
    return exp.Select(
        expressions=[exp.Column(this=exp.Star(), table=ident(target))],
        from_=exp.From(this=subquery(counted, _HAS_MANY)),
        joins=[exp.Join(this=lateral)],
    )


#: The order a B-tree of a column's own operator class keeps it in: ascending, nulls last.
_ASCENDING = (False, False)


def _kept_orders(
    held: TableIndexes | tuple[tuple[str, ...], ...],
) -> list[list[tuple[str, tuple[bool, bool] | None]]]:
    """The columns of each index ``held`` tells of, each with the order it keeps the column in
    under the column's own collation; None where it keeps none an ORDER BY of the column reads. A
    copy of Provisa's own is told by its indexes' columns alone: each is a B-tree built in its
    columns' own order and collation (``replica_target.PostgresIndexer``)."""
    if isinstance(held, tuple):
        return [[(name, _ASCENDING) for name in index] for index in held]
    return [
        [
            (
                c.name,
                c.order
                if (own := held.types.get(c.name)) and c.collation == own.collation
                else None,
            )
            for c in index
        ]
        for index in held.indexes
    ]


def _in_order(
    index: list[tuple[str, tuple[bool, bool] | None]], terms: list[tuple[str, tuple[bool, bool]]]
) -> bool:
    """Whether ``index`` begins with the columns of ``terms``, each kept in its order or each in
    the reverse of it."""
    if len(index) < len(terms):
        return False
    ways = set()
    for (column, kept), (name, order) in zip(index, terms, strict=False):
        if column != name or kept is None:
            return False
        if order == kept:
            ways.add(True)
        elif order == (not kept[0], not kept[1]):
            ways.add(False)
        else:
            return False
    return len(ways) == 1


def _looked_up_by_none(
    held: TableIndexes, names: list[str], read: _Read, select: exp.Select
) -> bool:
    """Whether the types of the parent's columns are such that PostgreSQL looks them up in none of
    the table's indexes: a numeric in one of bigints, a double. Not where a type is not known."""
    keys = _typed_keys(names, read, select)
    return keys is not None and not held.finds(keys)


def _typed_keys(
    names: list[str], read: _Read, select: exp.Select
) -> list[tuple[str, ColumnType]] | None:
    """Each key of ``read`` named in its table, with the type of the parent's column it equals;
    None where a type is not known."""
    keys = []
    for name, (_, outer) in zip(names, read.keys, strict=True):
        typed = _column_type(outer, select) if isinstance(outer, exp.Column) else None
        if typed is None:
            return None
        keys.append((name, typed))
    return keys


def _compared_inexactly(read: _Read, select: exp.Select) -> bool:
    """Whether a value of the parents of ``read``, rows of ``select``, may equal two of its keys
    that differ, as a double equals every bigint it rounds to (``TableIndexes.exact``): grouped by
    its key, the read would answer such a parent once for each. Not where a type is not known, nor
    where the parent's columns are of two relations."""
    found = _key_table(read)
    held = None if found is None else found[0].meta.get(_INDEXES, ())
    if found is None or isinstance(held, tuple) or held is None:
        return False
    if len({outer.table for _, outer in read.keys if isinstance(outer, exp.Column)}) != 1:
        return False
    keys = _typed_keys(found[1], read, select)
    return keys is not None and not held.exact(keys)


#: The alias of the parents' values a read matched once is grouped by.
_VALUES_OF_PARENTS = "_provisa_parent_keys"


def _matched_once(read: _Read, select: exp.Select) -> None:
    """``read``, a grouped one, grouped by the values of its parents, rows of ``select``, and not
    by its own keys, in place: each of its rows is of each value it equals, as PostgreSQL compares
    them, and each parent's value is one group, joined back by its own type. A parent is answered
    once, with every row it equals, as it would be read per row."""
    outer = [value for _, value in read.keys]
    (alias,) = {value.table for value in outer if isinstance(value, exp.Column)}
    relation = _relation(select, alias)
    assert relation is not None, alias  # the parent's column is of a relation it reads
    names = [f"{READ_KEY}{i}" for i in range(len(outer))]
    values = exp.Select(
        expressions=[as_(v.copy(), name) for v, name in zip(outer, names, strict=True)],
        from_=exp.From(this=relation.copy()),
        distinct=exp.Distinct(),
    )
    by = {key.sql(): col(name, _VALUES_OF_PARENTS) for (key, _), name in zip(read.keys, names)}
    on = [exp.EQ(this=key.copy(), expression=by[key.sql()].copy()) for key, _ in read.keys]

    def by_parents(node: exp.Expr) -> exp.Expr:
        held = by.get(node.sql())
        return node if held is None else held.copy()

    rows = read.rows
    for place in rows.expressions:
        if place.alias.startswith(READ_KEY):
            place.set("this", by_parents(place.this))
        for window in _of_own(place, rows, exp.Window):
            numbered = window.args.get("partition_by") or []
            window.set("partition_by", [by_parents(part) for part in numbered])
    group = rows.args.get("group")
    if group is not None:
        group.set("expressions", [by_parents(part) for part in group.expressions])
    joined = exp.Join(this=subquery(values, _VALUES_OF_PARENTS), on=all_of(on))
    rows.set("joins", [*(rows.args.get("joins") or []), joined])
    read.keys = [(col(name, _VALUES_OF_PARENTS), v) for name, v in zip(names, outer)]


def _below_by_index(read: _Read) -> bool:
    """Whether each read nested in ``read`` finds its parent's rows by an index (:func:`_by_index`)."""
    nested = (_read_of(join) for join in read.rows.args.get("joins") or [])
    return all(_by_index(below, read.rows) for below in nested if below is not None)


def _one_parent(select: exp.Select, reads: int) -> bool:
    """Whether ``select``, whose joins are ``reads`` reads alone, has one row at most: its filter
    equals each column of a key that names one row of its table (``TableValues.unique``) to one
    value. A limit is bound, and may be another the next time the statement runs. A read of that row stated per row runs once: without an
    index, one pass over its table filtered by the key, where the grouped read would probe a hash
    of the parents' keys with every row (REQ-2404)."""
    if reads != len(select.args.get("joins") or []) or any(
        select.args.get(part) for part in ("group", "having", "distinct", "windows", "qualify")
    ):
        return False
    source = _source(select)
    alias = source.alias_or_name
    where = select.args.get("where")
    equal = []
    for conjunct in _conjuncts(where.this if where is not None else None):
        if not isinstance(conjunct, exp.EQ):
            continue
        for column, value in (
            (conjunct.this, conjunct.expression),
            (conjunct.expression, conjunct.this),
        ):
            column, value = column.unnest(), value.unnest()
            if (
                isinstance(column, exp.Column)
                and column.table == alias
                and isinstance(value, (exp.Parameter, exp.Placeholder, exp.Literal))
            ):
                equal.append(column.name)
    found = _table_of(source, equal) if equal else None
    if found is None:
        return False
    table, names = found
    told = table.meta.get(_VALUES)
    return told is not None and any(set(key) <= set(names) for key in told.unique)


def _of_own(node: exp.Expr, select: exp.Select, kinds: type[exp.Expr]) -> Iterable[exp.Expr]:
    """The nodes of ``kinds`` in ``node`` that ``select`` itself holds, none of a query in it."""
    return (n for n in node.find_all(kinds) if n.find_ancestor(exp.Select) is select)


def _ordered_rows(select: exp.Select, reads: set[str]) -> bool:
    """Whether the order and the limit of ``select`` are of its source's rows, so they choose the
    same before the reads join them."""
    if any(select.args.get(part) for part in ("group", "having", "distinct", "windows", "qualify")):
        return False
    if any(
        True
        for value in select.expressions
        for _ in (*_of_own(value, select, exp.AggFunc), *_of_own(value, select, exp.Window))
    ):
        return False  # The limit is of the one row the aggregates answer, not of those they read.
    if len(reads) != len(select.args.get("joins") or []):
        return False
    order = select.args.get("order")
    alias = _source(select).alias
    return order is None or all(
        (named := [*o.find_all(exp.Column)]) and all(c.table == alias for c in named)
        for o in order.expressions
    )


def _filters_source(select: exp.Select, reads: set[str]) -> bool:
    """Whether the filter of ``select``, if any, is of its source's columns alone."""
    where = select.args.get("where")
    joins = select.args.get("joins") or []
    if where is None:
        return True
    if any(str(j.side).upper() != "LEFT" for j in joins):
        return False
    own = {_source(select).alias} | ({""} if len(reads) == len(joins) else set())
    beside = {j.this.alias_or_name for j in joins}
    return all(c.table in own for c in _of_own(where, select, exp.Column)) and not any(  # pyright: ignore[reportAttributeAccessIssue]
        c.table in beside for c in where.find_all(exp.Column)
    )


def _parents_first(select: exp.Select, reads: set[str], *, keyed: bool) -> str | None:
    """The rows of ``select``'s source filtered, ordered and limited before a read runs: a sort
    above the joins would run every read of every row first. ``keyed``: a grouped read takes its
    keys from them, so they are read once, under the name answered; None where nothing narrows
    them, or not their own columns alone."""
    alias = _source(select).alias
    if not alias or not _filters_source(select, reads):
        return None
    ordered = [part for part in ("order", "limit", "offset") if select.args.get(part)]
    if not _ordered_rows(select, reads) or (keyed and ordered == ["order"]):
        ordered = []
    moved = [*(["where"] if select.args.get("where") else []), *ordered]
    if not (moved if keyed else ordered):
        return None
    star = exp.Column(this=exp.Star(), table=ident(alias))
    base = exp.Select(expressions=[star], from_=exp.From(this=_source(select).copy()))
    for part in moved:
        base.set(part, select.args[part].copy())
        # The limit stays said of the whole, which it cuts no further (a read joined brings one
        # row): the most rows an answer can have is read of its end (drivers.postgresql.row_bound).
        if part in ("where", "offset"):
            select.set(part, None)
    if not keyed:
        select.set("from_", exp.From(this=subquery(base, alias)))
        return None
    name = f"{_PARENTS}{alias}"
    # Read twice, so PostgreSQL computes it once: its rows are the answer's and the keys' alike.
    parents = exp.CTE(this=base, alias=exp.TableAlias(this=ident(name)))
    held = select.args.get("with_")
    select.set("with_", one_with([*(held.expressions if held else []), parents], held))
    select.set("from_", exp.From(this=exp.Table(this=ident(name), alias=table_alias(alias))))
    return name


def _of_parents(read: _Read, parents: str, alias: str) -> None:
    """``read``, a grouped one, narrowed to the keys of ``parents``, in place: the rows of any
    other key join none of them."""
    outer = [value for _, value in read.keys]
    if any(c.table != alias for value in outer for c in value.find_all(exp.Column)):
        return
    source = exp.Table(this=ident(parents), alias=table_alias(alias))
    keys = exp.Select(expressions=[v.copy() for v in outer], from_=exp.From(this=source))
    inner = [key.copy() for key, _ in read.keys]
    named = inner[0] if len(inner) == 1 else exp.Tuple(expressions=inner)
    kept: list[exp.Expr] = [exp.In(this=named, query=exp.Subquery(this=keys))]
    own = read.rows.args.get("where")
    if own is not None:
        kept.insert(0, exp.Paren(this=own.this.unnest().copy()))
    read.rows.set("where", exp.Where(this=all_of(kept)))


def _without_keys(select: exp.Select, reads: set[str]) -> None:
    """``select`` carrying no join key of ``reads``, which read per row have none. The source a
    role's row limit numbers the rows of carries every column of what it joins
    (``compiler.list_cap``: a list beside another aggregate), and nothing reads a key from it."""
    select.set(
        "expressions",
        [
            p
            for p in select.expressions
            if not (
                isinstance(p.unalias(), exp.Column)
                and p.unalias().table in reads
                and p.unalias().name.startswith(READ_KEY)
            )
        ],
    )


def per_parent_row(tree: exp.Expr, *, rows_as_objects: bool) -> exp.Expr:
    """``tree`` with each grouped read joined in it stated as its indexes have it read best
    (:func:`mark_indexes`), in place: per row of its parent where its key is indexed, else grouped
    over the keys of the parents it has, where something narrows those. One of a table whose values
    are told of (:func:`mark_values`) answers its rows, where the statement answers what it reads.

    ``rows_as_objects`` (the federation engine, another product): a row is written by the
    compiler's JSON object, and a read of a table nothing was told of stays one pass over it, for
    it may be a foreign table."""
    seen: set[int] = set()
    answer = None if rows_as_objects else _answering(tree)
    if answer is not None:
        places = list(answer.expressions)
        read_at = [_read_in(place.unalias()) for place in places]
        shapes = _restate(answer, seen, rows_as_objects=rows_as_objects, places=places)
        said = {i: shapes[read] for i, read in enumerate(read_at) if read in shapes}
        if said:
            tree.meta[_SHAPES] = said
    for select in list(tree.find_all(exp.Select)):
        if id(select) not in seen:
            _restate(select, seen, rows_as_objects=rows_as_objects)
    return tree


def _answering(tree: exp.Expr) -> exp.Select | None:
    """The select whose columns ``tree`` answers, in their order: itself, or the one beneath those
    that only bound it. None where a column's place is not known."""
    select = tree
    while isinstance(select, exp.Select) and select.is_star:
        source = _source(select)
        if (
            len(select.expressions) != 1
            or select.args.get("joins")
            or not isinstance(source, exp.Subquery)
        ):
            return None
        select = source.this
    if not isinstance(select, exp.Select) or select.args.get("group"):
        return None
    return None if select.args.get("distinct") else select


def _answered(
    select: exp.Select, found: list[tuple[exp.Join, _Read]], read_at: list[str | None]
) -> dict[str, _Rows]:
    """The reads joined in ``select`` that answer rows, by alias: each is read once, at one of the
    places ``read_at`` names the reads of."""
    read_by = [c.table for c in select.find_all(exp.Column) if c.name == READ_VALUE]
    answered = {}
    for join, read in found:
        alias = join.this.alias
        if read_at.count(alias) == 1 == read_by.count(alias):
            rows = _as_rows(read)
            if rows is not None:
                answered[alias] = rows
    return answered


def _restate(
    select: exp.Select,
    seen: set[int],
    *,
    rows_as_objects: bool,
    places: list[exp.Expr] | None = None,
) -> dict[str, tuple[Any, ...]]:
    """The reads joined in ``select``, and those nested in them, in place. ``places``: the values
    of ``select`` whose reader takes rows; answers the shape of each read that gives them, by its
    alias."""
    seen.add(id(select))
    joins = select.args.get("joins") or []
    found = [(join, read) for join in joins if (read := _read_of(join)) is not None]
    if not found:
        return {}
    one = _one_parent(select, len(found))
    per_row = {
        join.this.alias
        for join, read in found
        if _by_index(read, select) or (one and _below_by_index(read))
    }
    counted = {
        join.this.alias
        for join, read in found
        if not rows_as_objects
        and one
        and join.this.alias in per_row
        and _walked_unless_few(read, select)
    }
    keyed = {
        join.this.alias
        for join, read in found
        if join.this.alias not in per_row and (not rows_as_objects or _told_of(read))
    }
    # Before the sources below are changed: a column's type is read through them.
    once = {
        join.this.alias
        for join, read in found
        if join.this.alias in keyed and _compared_inexactly(read, select)
    }
    read_at = [_read_in(place.unalias()) for place in places or []]
    answered = _answered(select, found, read_at)
    unique = (
        {join.this.alias for join, read in found if _by_unique(read, select)}
        & per_row
        & {*answered}
    )
    if per_row or keyed:
        alias = _source(select).alias
        parents = _parents_first(select, {join.this.alias for join, _ in found}, keyed=bool(keyed))
        for join, read in found:
            if join.this.alias in once:
                _matched_once(read, select)
            elif parents is not None and join.this.alias in keyed:
                _of_parents(read, parents, alias)
    shapes: dict[str, tuple[Any, ...]] = {}
    packed: dict[str, _Packed] = {}
    for join, read in found:
        alias = join.this.alias
        rows = answered.get(alias)
        within = None if rows is None else [m.pair.expression for m in rows.members]
        below = _restate(read.rows, seen, rows_as_objects=rows_as_objects, places=within)
        if rows is None:
            continue
        said, packed[alias] = rows.packed(below)
        # PostgreSQL spaces the JSON of an object it builds, and not that of a row.
        spaced = alias not in per_row or _row_values(read.value) is None  # pyright: ignore[reportArgumentType]
        shapes[alias] = (read.to_one, spaced, said)
    for place, read in zip(places or [], read_at, strict=True):
        if read in shapes:
            _none_as_rows(place)
    stated: list[exp.Join] = []
    reads = {join.this.alias: read for join, read in found}
    taken = {_source(select).alias_or_name, *(j.this.alias_or_name for j in joins)}
    for join in joins:
        alias = join.this.alias_or_name
        if alias in per_row:
            read = reads[alias]
            plain = _joined(read, taken) if alias in unique else None
            if plain is not None:
                for held in plain:
                    held.meta[_PLAIN] = True
                    taken.add(held.this.alias_or_name)
                stated += plain
                _read_where_joined(select, alias, read, packed[alias])
                continue
            join = _lateral(
                read,
                alias,
                as_objects=rows_as_objects,
                packed=packed.get(alias),
                counted=alias in counted,
            )
        elif alias in shapes:
            _grouped_rows(join.this.this, reads[alias], packed[alias])
        stated.append(join)
    select.set("joins", stated)
    if per_row:
        _without_keys(select, per_row)
    return shapes


def _read_where_joined(select: exp.Select, alias: str, read: _Read, packed: _Packed) -> None:
    """The value of the to-one ``alias``, whose table ``select`` joins itself, in place: its row
    where one joined."""
    (column,) = (
        c for c in select.find_all(exp.Column) if c.table == alias and c.name == READ_VALUE
    )
    joined = exp.Not(this=exp.Is(this=read.keys[0][0].copy(), expression=exp.null()))
    value: exp.Expr = exp.Case(ifs=[exp.If(this=joined, true=packed.row())])
    column.replace(as_(value, READ_VALUE) if column.parent is select else value)


def _told_of(read: _Read) -> bool:
    """Whether the indexes of the table ``read`` is keyed by were told, none being told too."""
    found = _key_table(read)
    return found is not None and _INDEXES in found[0].meta


def of_kept_parents(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each grouped read joined in it narrowed to the keys of the parents it has, in
    place, where a filter or a limit narrows those: for a dialect of ``COMPUTES_ONCE``. The parents
    are the statement's own rows under their rules, chosen once; a read of any other key's rows
    joined none of them."""
    for select in list(tree.find_all(exp.Select)):  # a parent before the reads nested in it
        joins = select.args.get("joins") or []
        reads = {j.this.alias: read for j in joins if (read := _read_of(j)) is not None}
        if not reads:
            continue
        alias = _source(select).alias
        parents = _parents_first(select, {*reads}, keyed=True)
        if parents is None:
            continue
        for cte in select.args["with_"].expressions:
            if cte.alias == parents:
                cte.set("materialized", True)
        for read in reads.values():
            _of_parents(read, parents, alias)
    return tree
