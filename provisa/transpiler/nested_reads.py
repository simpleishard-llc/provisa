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
target for one, so there each is stated per row of its parent::

    LEFT JOIN LATERAL (SELECT json_agg(_r) AS "_value" FROM (
        SELECT "t1"."id" AS "id", ... FROM trips AS "t1" WHERE "t1"."zone" = "t0"."id"
        ORDER BY "t1"."id" LIMIT 10) AS _r) AS "t1_read" ON TRUE

An index on the key reads a list's rows in their order and stops at its limit; a to-one is kept by
key (Memoize); a row is written under its columns' names, a third cheaper than json_build_object.
Siblings never multiply one another: each lateral answers one value. The rows, their order, their
limits, their filters and their masks are the grouped read's own, of which this is a restatement.

A name PostgreSQL's columns cannot carry (longer than 63 bytes, given twice, ``_r`` itself) keeps the
JSON object the compiler wrote, and so do the federation engine (``rows_as_objects``), whose
statements pg_duckdb may run, and a database that speaks PostgreSQL's protocol without being
PostgreSQL (``typed_transpile.direct_engine_kind``). A join of any other shape is left as it is."""

# Requirements: REQ-2404, REQ-2399, REQ-913

from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot.expressions as exp

from provisa.compiler.sql_nodes import all_of, as_, col, ident, left_join, subquery, table_alias
from provisa.compiler.sql_selection import READ_FIRST, READ_KEY, READ_ROW, READ_ROWS, READ_VALUE

#: A list's rows, and the alias the whole row is read by.
_ROW = "_r"
#: PostgreSQL cuts a longer identifier short.
_NAME_BYTES = 63


#: Greenplum answers a read stated per row of its parent without some of the parents' rows
#: (verified live, tests/integration/test_nested_values_on_pg_wire_databases.py): there each read
#: stays the grouped one.
GROUPED_ONLY = frozenset({"greenplum"})
#: The engines of PostgreSQL's dialect whose nested reads are written with json_build_object, its
#: JSON verified live: none parses PostgreSQL 16's JSON_OBJECT('k': v). Not openGauss, which parses
#: the calls and writes several types otherwise than the top level reads them.
BUILDS_WITH_CALLS = frozenset({"cockroachdb", "greenplum", "yugabytedb"})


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


def _lateral(read: _Read, alias: str, *, as_objects: bool) -> exp.Join:
    """``read`` stated per row of its parent."""
    rows = read.rows
    source = _source(rows)
    joins = [j.copy() for j in rows.args.get("joins") or []]
    nested = [j for j in joins if isinstance(j.this, exp.Lateral) or _joined_keys(j) is not None]
    beside = [j for j in joins if not any(j is n for n in nested)]
    where: list[exp.Expr] = [
        exp.EQ(this=key.copy(), expression=outer.copy()) for key, outer in read.keys
    ]
    own = rows.args.get("where")
    if own is not None:
        where.append(
            own.this.copy() if isinstance(own.this, exp.Paren) else exp.Paren(this=own.this.copy())
        )
    where += read.conditions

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
    values = columns if columns is not None else [as_(read.value.copy(), READ_VALUE)]
    if not nested or not read.chooses:
        held = chosen(exp.Select(expressions=values))
        held.set("joins", [*beside, *nested] or None)
    else:
        # The rows are chosen before the reads nested in them run.
        target = source.alias_or_name
        star = exp.Column(this=exp.Star(), table=ident(target))
        kept = chosen(exp.Select(expressions=[star]))
        held = exp.Select(
            expressions=values, from_=exp.From(this=subquery(kept, target)), joins=nested
        )
        ordered(held)
    row: exp.Expr = (
        col(READ_VALUE, _ROW) if columns is None else exp.Column(this=exp.to_identifier(_ROW))
    )
    if not read.to_one:
        answer: exp.Expr = exp.Anonymous(this="json_agg", expressions=[row])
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


def _roots_first(select: exp.Select, reads: set[str]) -> None:
    """The statement's own rows filtered, ordered and limited before a read runs for each: a sort
    above the joins would run every read of every row first."""
    if not any(select.args.get(part) for part in ("order", "limit", "offset")):
        return
    if any(select.args.get(part) for part in ("group", "having", "distinct", "windows", "qualify")):
        return
    if any(a.find_ancestor(exp.Select) is select for a in select.find_all(exp.AggFunc)):
        return  # The limit is of the one row the aggregates answer, not of the rows they read.
    if len(reads) != len(select.args.get("joins") or []):
        return
    root = _source(select)
    alias = root.alias
    own = [select.args[part] for part in ("where", "order") if select.args.get(part)]
    if not alias or any(
        c.table != alias and c.find_ancestor(exp.Select) is select
        for part in own
        for c in part.find_all(exp.Column)
    ):
        return
    if any(c.table in reads for part in own for c in part.find_all(exp.Column)):
        return
    star = exp.Column(this=exp.Star(), table=ident(alias))
    base = exp.Select(expressions=[star], from_=exp.From(this=root.copy()))
    for part in ("where", "order", "limit", "offset"):
        if select.args.get(part):
            base.set(part, select.args[part].copy())
            # The limit stays said of the whole, which it cuts no further (a read joined brings one
            # row): the most rows an answer can have is read of its end (drivers.postgresql.row_bound).
            if part in ("where", "offset"):
                select.set(part, None)
    select.set("from_", exp.From(this=subquery(base, alias)))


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
    """``tree`` with each grouped read joined in it stated per row of its parent, in place.

    ``rows_as_objects`` (the federation engine, another product): a row is written by the compiler's JSON object,
    and only a list that chooses its rows by an order, an offset or a distinct_on is restated; any
    other stays one pass over a target that may be a foreign table."""
    selects = list(tree.find_all(exp.Select))
    for select in sorted(selects, key=lambda s: -s.depth):
        joins = select.args.get("joins")
        if not joins:
            continue
        restated: list[exp.Expr] = []
        reads: set[str] = set()
        for join in joins:
            read = _read_of(join)
            if read is None or (
                rows_as_objects and not (read.order or read.distinct or read.offset is not None)
            ):
                restated.append(join)
                continue
            reads.add(join.this.alias)
            restated.append(_lateral(read, join.this.alias, as_objects=rows_as_objects))
        if not reads:
            continue
        select.set("joins", restated)
        _without_keys(select, reads)
        if select is tree:
            _roots_first(select, reads)
    return tree
