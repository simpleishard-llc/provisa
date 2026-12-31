# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1f0a52-93be-4d0e-8a35-2f6b9d17e4c8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table joined for its key alone is not read (REQ-345, REQ-2404).

A hop of a graph pattern joins the table of each node it reaches::

    FROM papers p JOIN mv k ON p.id = k.paper_id JOIN venues v ON k.f = v.id

Where nothing of ``v`` is read but the key it is joined by, and its database holds ``k.f`` to a row
of ``venues`` by a foreign key (``core.source_indexes.TableValues.references``), the join keeps
every row, repeats none and gives no value ``k.f`` does not: the statement answers the same with
``k.f`` in place of ``v.id`` and the table unread.

It is decided on the statement as its source would be sent it, governed for its role already, and
so for each role by what that role's statement reads. A node is left out only where its relation is
every row of one table, its columns as they are stored: a row rule, a mask, a role's fakes, a
meta-role's members, a kept change or a version of the past each make another relation of it, which
is read. The table that holds the foreign key is always read, under its own rules.

Only a statement one database runs is rewritten: the foreign key says nothing of two copies of its
tables, or of two reads at two moments."""

# Requirements: REQ-345, REQ-2404, REQ-039

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlglot.expressions as exp

if TYPE_CHECKING:
    from provisa.core.source_indexes import Reference, Values

#: What a SELECT may hold for a relation of it to be left out: nothing else is known not to count,
#: lock or name its relations.
_SELECT_PARTS = {
    "with_", "expressions", "distinct", "from_", "joins", "where", "group", "having", "order",
    "limit", "offset", "windows",
}  # fmt: skip
_JOIN_PARTS = {"this", "on", "side", "kind"}
_JOIN_KINDS = {"", "INNER", "CROSS", "OUTER"}


@dataclass(frozen=True)
class _Read:
    """A relation that gives rows of one table, some of its columns as they are stored."""

    table: tuple[str, str]
    #: The stored column each of its bare columns is, by the name it gives it.
    columns: Mapping[str, str]
    #: Whether it is every row of the table, and gives nothing but bare columns.
    whole: bool


@dataclass(frozen=True)
class _Match:
    """A node's key found equal to a foreign key of another relation, its witness."""

    #: The witness's column that stands for each column of the node, by the names both give them.
    stands_for: Mapping[str, exp.Column]
    #: The conditions that say so.
    conditions: tuple[exp.Expr, ...]


def without_key_only_nodes(tree: exp.Expr, values: Values) -> exp.Expr:
    """``tree``, a governed read in the names its database gives its tables, with each table joined
    for its key alone left out where ``values``, what is known of that database's tables, says each
    row it would be joined to is there. In place."""
    if not isinstance(tree, exp.Query) or not any(told.references for told in values.values()):
        return tree
    if tree.find(exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Lock):
        return tree
    # The innermost first: a subquery that reads a node no more hides no name of the query around it.
    for query in reversed(list(tree.find_all(exp.Select, exp.Exists))):
        if isinstance(query, exp.Exists):
            _told_by_its_witness(query, values)
        else:
            while _one_left_out(query, values):
                pass
    return tree


def _held(node: exp.Expr) -> set[str]:
    """The parts ``node`` has."""
    return {part for part, value in node.args.items() if value}


def _name(identifier: exp.Expr | None) -> str | None:
    """The name PostgreSQL reads in ``identifier``; None for anything else."""
    if not isinstance(identifier, exp.Identifier):
        return None
    return identifier.name if identifier.args.get("quoted") else identifier.name.lower()


def _relation_name(relation: exp.Expr) -> str | None:
    """The one name columns of ``relation`` are read by; None where it has none, or others."""
    if relation.args.get("joins"):
        return None
    alias = relation.args.get("alias")
    if isinstance(alias, exp.TableAlias):
        return _name(alias.this)
    return _name(relation.this) if isinstance(relation, exp.Table) else None


def _relations(select: exp.Select) -> list[exp.Expr]:
    source = select.args.get("from_")
    if source is None:
        return []
    return [source.this, *(join.this for join in select.args.get("joins") or [])]


def _column(node: exp.Expr) -> tuple[str, str] | None:
    """The relation and the name of a qualified column; None for anything else."""
    if not isinstance(node, exp.Column) or _held(node) != {"this", "table"}:
        return None
    relation, name = _name(node.args["table"]), _name(node.this)
    return None if relation is None or name is None else (relation, name)


def _read_of(relation: exp.Expr) -> _Read | None:
    """What ``relation`` reads, where it is a governed read of one table (``compiler.stage2``)."""
    if not isinstance(relation, exp.Subquery) or _held(relation) != {"this", "alias"}:
        return None
    select, alias = relation.this, relation.args["alias"]
    if not isinstance(select, exp.Select) or alias.args.get("columns"):
        return None
    if not {"expressions", "from_"} <= _held(select) <= {"expressions", "from_", "where"}:
        return None
    table = select.args["from_"].this
    if not isinstance(table, exp.Table) or not _held(table) <= {"this", "db", "alias"}:
        return None
    schema, name = _name(table.args.get("db")), _name(table.this)
    if schema is None or name is None:
        return None
    columns: dict[str, str] = {}
    for given in select.expressions:
        read = _column(given.unalias())
        named = _name(
            given.args["alias"] if isinstance(given, exp.Alias) else given.args.get("this")
        )
        if read is not None and read[0] == _relation_name(table) and named is not None:
            columns[named] = read[1]
    all_bare = len(columns) == len(select.expressions)
    return _Read((schema, name), columns, all_bare and not select.args.get("where"))


def _reader(column: exp.Expr, relation: str) -> exp.Select | None:
    """The query whose relation of the name ``relation`` a column in ``column``'s place reads; None
    where that is not plain."""
    inside, node = column, column.parent
    # Within a relation of a query, that query's other relations are not read by name.
    beside = False
    while node is not None:
        if isinstance(node, exp.CTE) or (
            isinstance(node, (exp.From, exp.Join)) and node.this is inside
        ):
            beside = True
        elif isinstance(node, exp.Select):
            names = [_relation_name(r) for r in _relations(node)]
            if relation in names:
                return None if beside else node
            if None in names:
                return None  # a join of its own may hold a relation of that name
            beside = False
        inside, node = node, node.parent
    return None


def _names_an_output(column: exp.Column) -> bool:
    """Whether ``column`` may name an output it is only a part of, as PostgreSQL names
    ``CAST(v.id AS text)`` ``id``: a column that is the whole of one is given its name (``_put``)."""
    node: exp.Expr = column
    while node.parent is not None and not isinstance(node.parent, exp.Select):
        node = node.parent
    return node.arg_key == "expressions" and node is not column and not isinstance(node, exp.Alias)


def _reads_of(select: exp.Select, name: str, node: _Read) -> list[exp.Column] | None:
    """Each place in ``select`` that reads its relation ``name``, which is ``node``; None where one
    may read it in another way than by a column it is known to give."""
    if any(expression.is_star for expression in select.expressions):
        return None
    given = {given.alias_or_name for given in select.expressions}
    reads: list[exp.Column] = []
    for column in select.find_all(exp.Column):
        if not column.args.get("table"):
            by = column.parent
            if isinstance(by, exp.Ordered) and by.parent is select.args.get("order"):
                if _name(column.this) in given:
                    continue  # PostgreSQL orders by what the query gives by that name first
            # A column of the node's, or the node's whole row.
            if _name(column.this) in (None, name, *node.columns):
                return None
            continue
        if _name(column.args["table"]) != name:
            continue
        reader = _reader(column, name)
        if reader is None:
            return None
        if reader is not select:
            continue  # another relation of that name, of a query within
        read = _column(column)
        if read is None or read[1] not in node.columns or _names_an_output(column):
            return None
        reads.append(column)
    return reads


def _is_read_as(select: exp.Select, name: str, reads: Iterable[exp.Column]) -> bool:
    """Whether ``name``, written in each place of ``reads``, reads ``select``'s relation of it: a
    query within may have a relation of that name too."""
    return all(_reader(column, name) is select for column in reads)


def _conditions(condition: exp.Expr | None) -> list[exp.Expr]:
    """The conditions that must all hold for ``condition`` to."""
    if condition is None:
        return []
    if isinstance(condition, exp.Paren):
        return _conditions(condition.this)
    if isinstance(condition, exp.And):
        return [*_conditions(condition.this), *_conditions(condition.expression)]
    return [condition]


def _all_of(conditions: Iterable[exp.Expr]) -> exp.Expr | None:
    held = list(conditions)
    return exp.and_(*held, copy=False) if held else None


def _matched(
    conditions: Iterable[exp.Expr],
    names: tuple[str, str],
    reads: tuple[_Read, _Read],
    reference: Reference,
) -> _Match | None:
    """``conditions`` that hold the whole of the key ``reference`` names equal, between a node and
    its witness (``names``, ``reads``: the node's, then the witness's)."""
    node, witness = reads
    found: dict[tuple[str, str], tuple[exp.Column, exp.Expr]] = {}
    for condition in conditions:
        if not isinstance(condition, exp.EQ):
            continue
        for key, stand_in in (
            (condition.this, condition.expression),
            (condition.expression, condition.this),
        ):
            sides = _column(key), _column(stand_in)
            if sides[0] is None or sides[1] is None or (sides[0][0], sides[1][0]) != names:
                continue
            pair = witness.columns.get(sides[1][1]), node.columns.get(sides[0][1])
            if pair[0] is not None and pair[1] is not None and pair in reference.pairs:
                found.setdefault((pair[0], pair[1]), (stand_in, condition))
    if len(found) != len(reference.pairs):
        return None
    by_column = {key: stand_in.copy() for (_, key), (stand_in, _) in found.items()}
    return _Match(
        {name: by_column[key] for name, key in node.columns.items() if key in by_column},
        tuple(condition for _, condition in found.values()),
    )


def _references(witness: _Read | None, node: _Read, values: Values) -> list[Reference]:
    """The foreign keys by which each row of ``witness`` names a row of ``node``'s table."""
    told = None if witness is None else values.get(witness.table)
    return [] if told is None else [r for r in told.references if r.table == node.table]


def _put(reads: list[exp.Column], match: _Match) -> None:
    """The witness's column in each place of ``reads``, under the name the place gave out."""
    for column in reads:
        stand_in = match.stands_for[str(_name(column.this))]
        # A copy of the column itself: what was marked on it of the value's type holds for both.
        put: exp.Expr = column.copy()
        put.set("this", stand_in.this.copy())
        put.set("table", stand_in.args["table"].copy())
        if isinstance(column.parent, exp.Select) and column.arg_key == "expressions":
            put = exp.alias_(put, exp.to_identifier(str(_name(column.this)), quoted=True))
        column.replace(put)


def _told_by_its_witness(exists: exp.Exists, values: Values) -> None:
    """``EXISTS (SELECT 1 FROM venues v WHERE k.f = v.id)`` written ``k.f IS NOT NULL``: ``k`` has
    no row there where an outer join left it none. Of no other condition: one that is null finds
    no row, and in its place would make the answer null."""
    select = exists.this
    if not isinstance(select, exp.Select) or _held(select) != {"expressions", "from_", "where"}:
        return
    if len(select.expressions) != 1 or not isinstance(select.expressions[0], exp.Literal):
        return
    relation = select.args["from_"].this
    name, node = _relation_name(relation), _read_of(relation)
    if name is None or node is None or not node.whole:
        return
    conditions = _conditions(select.args["where"].this)
    around = {
        side[0]: found
        for condition in conditions
        if isinstance(condition, exp.EQ)
        for column in (condition.this, condition.expression)
        if (side := _column(column)) is not None and side[0] != name
        if (found := _reader(column, side[0])) is not None
    }
    for witness_name, query in around.items():
        relation = next(r for r in _relations(query) if _relation_name(r) == witness_name)
        witness = _read_of(relation)
        for reference in _references(witness, node, values):
            assert witness is not None  # it has a foreign key
            match = _matched(conditions, (name, witness_name), (node, witness), reference)
            if match is None or len(match.conditions) != len(conditions):
                continue
            stand_in = next(iter(match.stands_for.values())).copy()
            there = exp.Not(this=exp.Is(this=stand_in, expression=exp.null()))
            exists.replace(exp.paren(there, copy=False))
            return


def _one_left_out(select: exp.Select, values: Values) -> bool:
    """Leaves one key-only node out of ``select``; whether there was one."""
    joins: list[exp.Join] = select.args.get("joins") or []
    group = select.args.get("group")
    if (
        not joins
        or not _held(select) <= _SELECT_PARTS
        # A total's row holds no key, by whichever of two names for it the row is a total of.
        or (
            group is not None
            and (
                not _held(group) <= {"expressions"}
                or group.find(exp.GroupingSets, exp.Cube, exp.Rollup) is not None
            )
        )
        or any(
            not _held(join) <= _JOIN_PARTS
            or join.side.upper() not in ("", "LEFT")
            or join.kind.upper() not in _JOIN_KINDS
            for join in joins
        )
    ):
        return False
    relations = _relations(select)
    names = [_relation_name(relation) for relation in relations]
    if None in names or len(set(names)) != len(names):
        return False
    reads = [_read_of(relation) for relation in relations]
    for at, node in enumerate(reads):
        if node is None or not node.whole:
            continue
        name = str(names[at])
        # Asked first of what is known, then of the statement.
        by = [
            (place, witness, reference)
            for place, witness in enumerate(reads)
            if place != at
            for reference in _references(witness, node, values)
        ]
        read = _reads_of(select, name, node) if by else None
        if read is None:
            continue
        for place, witness, reference in by:
            assert witness is not None  # it has a foreign key
            match = _joined_by(
                select, (at, place), (name, str(names[place])), (node, witness), reference
            )
            if (
                match is not None
                and all(_name(c.this) in match.stands_for for c in read)
                and _is_read_as(select, str(names[place]), read)
            ):
                _leave_out(select, at, place, read, match)
                return True
    return False


def _is_outer(select: exp.Select, place: int) -> bool:
    return place > 0 and select.args["joins"][place - 1].side.upper() == "LEFT"


def _joined_by(
    select: exp.Select,
    places: tuple[int, int],
    names: tuple[str, str],
    reads: tuple[_Read, _Read],
    reference: Reference,
) -> _Match | None:
    """How the node in the first of ``places`` is joined to the witness in the second by the key
    ``reference`` names, so that it can be left out; None where it is not."""
    at, place = places
    joins: list[exp.Join] = select.args["joins"]
    if _is_outer(select, at):
        # Each row before it is kept once, whatever the witness: where that has no row, neither has
        # the node. Any other condition would decide which of them have one.
        if place > at:
            return None
        conditions = _conditions(joins[at - 1].args.get("on"))
        match = _matched(conditions, names, reads, reference)
        return match if match and len(match.conditions) == len(conditions) else None
    if _is_outer(select, place):
        return None
    # A witness joined after the node takes its place: past no outer join, whose condition would
    # then keep other rows.
    if any(_is_outer(select, between) for between in range(at + 1, place)):
        return None
    where = select.args.get("where")
    held = [
        *_conditions(where.this if where else None),
        *(c for i, j in enumerate(joins, 1) if not _is_outer(select, i)
          for c in _conditions(j.args.get("on"))),
    ]  # fmt: skip
    return _matched(held, names, reads, reference)


def _leave_out(
    select: exp.Select, at: int, place: int, reads: list[exp.Column], match: _Match
) -> None:
    joins: list[exp.Join] = select.args["joins"]
    if _is_outer(select, at):
        joined = joins[at - 1]
        _put([c for c in reads if not _within(c, joined)], match)
        select.set("joins", [j for j in joins if j is not joined])
        return
    said = match.conditions

    def left(condition: exp.Expr | None) -> list[exp.Expr]:
        return [c for c in _conditions(condition) if not any(c is s for s in said)]

    where = select.args.get("where")
    wheres = left(where.this if where else None)
    ons = [left(j.args.get("on")) for j in joins]
    _put([c for c in reads if not any(_within(c, s) for s in said)], match)
    gone = place
    if place < at:
        # What else it was joined by reads the relations before it.
        gone = at
    elif at == 0:
        select.args["from_"].set("this", joins[place - 1].this)
    else:
        joins[at - 1].set("this", joins[place - 1].this)
    wheres += ons[gone - 1]
    kept = []
    for i, join in enumerate(joins):
        if i == gone - 1:
            continue
        if not _is_outer(select, i + 1) and join.args.get("on") is not None:
            join.set("on", _all_of(ons[i]) or exp.true())
        kept.append(join)
    select.set("joins", kept)
    held = _all_of(wheres)
    select.set("where", exp.Where(this=held) if held is not None else None)


def _within(node: exp.Expr | None, held: exp.Expr) -> bool:
    """Whether ``node`` is ``held`` or in it."""
    while node is not None:
        if node is held:
            return True
        node = node.parent
    return False


__all__ = ["without_key_only_nodes"]
