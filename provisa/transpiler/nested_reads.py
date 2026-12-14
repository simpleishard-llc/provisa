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

Without an index each parent would cost a scan of the target, so such a read stays grouped. Where
its parents are filtered or limited they are read once, first, and the read groups their keys'
rows alone::

    WITH _provisa_rows_t0 AS (SELECT "t0".* FROM zones AS "t0" WHERE ... LIMIT 10)
    SELECT ... FROM _provisa_rows_t0 AS "t0" LEFT JOIN (SELECT "t1"."zone" AS "_key0", ...
        WHERE "t1"."zone" IN (SELECT "t0"."id" FROM _provisa_rows_t0 AS "t0") GROUP BY ...) ...

The parents are the rows the statement itself reads, under their own rules, filter and limit, and
they are chosen once. Which columns are indexed is told beforehand (:func:`mark_indexes`, from
``core.source_indexes``); a table nothing is told of has none.

A name PostgreSQL's columns cannot carry (longer than 63 bytes, given twice, ``_r`` itself) keeps the
JSON object the compiler wrote, and so do the federation engine (``rows_as_objects``), whose
statements pg_duckdb may run, and a database that speaks PostgreSQL's protocol without being
PostgreSQL (``typed_transpile.direct_engine_kind``). A join of any other shape is left as it is."""

# Requirements: REQ-2404, REQ-2399, REQ-913

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

import sqlglot.expressions as exp

from provisa.compiler.sql_nodes import all_of, as_, col, ident, left_join, subquery, table_alias
from provisa.compiler.sql_selection import READ_FIRST, READ_KEY, READ_ROW, READ_ROWS, READ_VALUE

#: A list's rows, and the alias the whole row is read by.
_ROW = "_r"
#: PostgreSQL cuts a longer identifier short.
_NAME_BYTES = 63
#: Where a table of the statement holds its indexes' columns, each index's in order.
_INDEXES = "provisa_indexes"
#: What the parents a grouped read takes its keys from are named by, with their alias.
_PARENTS = "_provisa_rows_"

#: The columns of each index of a table, in order, by the table's (schema, name).
Indexes = Mapping[tuple[str, str], tuple[tuple[str, ...], ...]]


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


def mark_indexes(tree: exp.Expr, indexes: Indexes) -> exp.Expr:
    """``tree``, in the names its database gives its tables, with each table ``indexes`` tells of
    holding its indexes' columns, in place."""
    for table in tree.find_all(exp.Table):
        held = indexes.get((table.db, table.name))
        if held is not None:
            table.meta[_INDEXES] = held
    return tree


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


def _key_table(read: _Read) -> tuple[exp.Table, list[str]] | None:
    """The table ``read``'s keys are columns of, and their names there."""
    keys = [key for key, _ in read.keys if isinstance(key, exp.Column)]
    alias = keys[0].table if keys else ""
    if len(keys) != len(read.keys) or any(key.table != alias for key in keys):
        return None
    return _table_of(_relation(read.rows, alias), [key.name for key in keys])


def _by_index(read: _Read) -> bool:
    """Whether a parent's rows are found by an index: one that begins with the read's keys, and
    one for each read nested in it, which runs as often."""
    found = _key_table(read)
    if found is None:
        return False
    table, names = found
    if not any(
        set(index[: len(names)]) == set(names) and len(index) >= len(names)
        for index in table.meta.get(_INDEXES, ())
    ):
        return False
    nested = (_read_of(join) for join in read.rows.args.get("joins") or [])
    return all(_by_index(below) for below in nested if below is not None)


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
    select.set("with_", exp.With(expressions=[*(held.expressions if held else []), parents]))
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
    over the keys of the parents it has, where something narrows those.

    ``rows_as_objects`` (the federation engine, another product): a row is written by the
    compiler's JSON object, and a read of a table nothing was told of stays one pass over it, for
    it may be a foreign table."""
    seen: set[int] = set()
    for select in list(tree.find_all(exp.Select)):
        if id(select) not in seen:
            _restate(select, seen, rows_as_objects=rows_as_objects)
    return tree


def _restate(select: exp.Select, seen: set[int], *, rows_as_objects: bool) -> None:
    """The reads joined in ``select``, and those nested in them, in place."""
    seen.add(id(select))
    joins = select.args.get("joins") or []
    found = [(join, read) for join in joins if (read := _read_of(join)) is not None]
    if not found:
        return
    per_row = {join.this.alias for join, read in found if _by_index(read)}
    keyed = {
        join.this.alias
        for join, read in found
        if join.this.alias not in per_row and (not rows_as_objects or _told_of(read))
    }
    if per_row or keyed:
        alias = _source(select).alias
        parents = _parents_first(select, {join.this.alias for join, _ in found}, keyed=bool(keyed))
        for join, read in found:
            if parents is not None and join.this.alias in keyed:
                _of_parents(read, parents, alias)
    for _, read in found:
        _restate(read.rows, seen, rows_as_objects=rows_as_objects)
    if per_row:
        lateral = {
            id(join): _lateral(read, join.this.alias, as_objects=rows_as_objects)
            for join, read in found
            if join.this.alias in per_row
        }
        select.set("joins", [lateral.get(id(join), join) for join in joins])
        _without_keys(select, per_row)


def _told_of(read: _Read) -> bool:
    """Whether the indexes of the table ``read`` is keyed by were told, none being told too."""
    found = _key_table(read)
    return found is not None and _INDEXES in found[0].meta
