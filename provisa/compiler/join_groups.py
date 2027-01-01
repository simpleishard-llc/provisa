# Copyright (c) 2026 Kenneth Stott
# Canary: 2d550a65-4a45-4734-a80c-d78047cb9473
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Parenthesised join groups of a FROM -- ``(a JOIN b ON ..)`` -- written as the flat join they are.

The parser hangs a group's joins on its first item. The steps that read a SELECT's relations read
its FROM and joins, and ClickHouse has no such group: it reads one as ``(SELECT * FROM ..)``, whose
relations' own names nothing outside it can name."""

# Requirements: REQ-039, REQ-263

from __future__ import annotations

import functools
from collections.abc import Callable

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import (
    _own,
    folded_identifier,
    relation_name,
    relation_named,
    relations_given,
    relations_of,
)


def is_join_group(item: exp.Expr) -> bool:
    """Whether the FROM item ``item`` is parentheses about a join or about one relation, and not
    a derived table, however many parentheses that stands in."""
    if not isinstance(item, exp.Subquery):
        return False
    inner = item.this
    while isinstance(inner, exp.Subquery) and not (inner.args.get("alias") or _joins(inner)):
        inner = inner.this
    return not isinstance(inner, (exp.Select, exp.SetOperation, exp.Values))


def groups_flattened(tree: exp.Expr) -> None:  # REQ-039
    """Write, IN PLACE, each unaliased join group of ``tree`` as the flat join it is: the first
    item of a FROM or of another group, whose joins associate left to right; and one after a comma
    or on the right of an inner join, where that keeps its rows and what each name in it reads
    (:func:`_spliced`). Any other is left as it stands, and so is one with a condition that reads
    a name the group does not give (:func:`open_columns`), which a relation beside it could answer
    when flat, and one of a FROM that ClickHouse reads another way when flat
    (:func:`_misread_on_clickhouse`)."""
    for group in reversed(list(tree.find_all(exp.Subquery))):  # the inner of nested ones first
        if not _bare_group(group):
            continue
        holder, first = group.parent, group.this
        if _misread_on_clickhouse(group) or open_columns(group):
            continue
        if isinstance(holder, exp.Join) and holder.this is group:
            _spliced(holder, group)
        elif isinstance(holder, exp.From) and isinstance(holder.parent, exp.Select):
            select = holder.parent
            joins = [*_joins(first), *_joins(group), *_joins(select)]
            first.set("joins", None)
            group.replace(first)
            select.set("joins", joins)
        elif isinstance(first, exp.Lateral):
            continue  # its joins stand on the parentheses about it (put_in_place)
        elif isinstance(holder, (exp.From, exp.Subquery)) and holder.this is group:
            first.set("joins", [*_joins(first), *_joins(group)])
            group.replace(first)


def put_in_place(item: exp.Expr, relation: exp.Expr) -> None:  # REQ-039
    """Replace the FROM item ``item`` by ``relation``, which reads the same rows another way, with
    the joins written on ``item`` moved onto it. SQLGlot writes no joins after a VALUES or a
    LATERAL: they stand on a derived table that reads the VALUES, under its name, or on parentheses
    about the LATERAL."""
    relation, joins = _taking_joins(item, relation)
    item.replace(relation)
    if joins:
        relation.set("joins", joins)


def joins_kept(rewrite: Callable[[exp.Expr], exp.Expr]) -> Callable[[exp.Expr], exp.Expr]:
    """``rewrite``, a step of SQLGlot's ``transform``, with the joins written on a FROM item it
    replaces rewritten too and moved onto what it writes (:func:`put_in_place`): ``transform`` does
    not go into what a step put in a node's place."""

    @functools.wraps(rewrite)
    def kept(node: exp.Expr) -> exp.Expr:
        written = rewrite(node)
        if written is node or not isinstance(node, (exp.Table, exp.Lateral)) or not _joins(node):
            return written
        for join in _joins(node):  # where they stand: a step reads what is around a name
            join.transform(kept, copy=False)
        relation, joins = _taking_joins(node, written)
        relation.set("joins", joins)
        return relation

    return kept


def _taking_joins(item: exp.Expr, relation: exp.Expr) -> tuple[exp.Expr, list[exp.Join]]:
    """The joins written on ``item``, taken off it, and ``relation`` as they can stand on it."""
    joins = _joins(item)
    item.set("joins", None)
    if joins and isinstance(relation, exp.Values):
        name = relation.args["alias"].this.copy()
        read = exp.select(exp.Star()).from_(relation)
        relation = exp.Subquery(this=read, alias=exp.TableAlias(this=name))
    elif joins and isinstance(relation, exp.Lateral):
        relation = exp.Subquery(this=relation)
    return relation, joins


def groups_left(tree: exp.Expr) -> list[exp.Subquery]:
    """Each join group that stands in a FROM or a join of ``tree`` and ClickHouse does not read as
    PostgreSQL does: one with no alias, and one of a FROM it reads another way
    (:func:`_misread_on_clickhouse`)."""
    return [
        group
        for group in tree.find_all(exp.Subquery)
        if isinstance(group.parent, (exp.From, exp.Join, exp.Subquery))
        and is_join_group(group)
        and (_bare_group(group) or _misread_on_clickhouse(group))
    ]


def groups_pair_every_row(tree: exp.Expr) -> None:  # REQ-2167
    """Write, IN PLACE, each CROSS JOIN after a RIGHT or FULL JOIN in a join group of ``tree`` as
    an inner join ``ON TRUE``. ClickHouse drops rows the first keeps where a CROSS JOIN follows it
    (``clickhouse_comma_joins`` writes those of a SELECT)."""
    for group in tree.find_all(exp.Subquery):
        kept = False
        for join in _joins(group.this) if is_join_group(group) else ():
            if kept and str(join.args.get("kind") or "").upper() == "CROSS":
                join.set("kind", None)
                join.set("on", exp.true())
            kept = kept or str(join.args.get("side") or "").upper() in ("RIGHT", "FULL")


def open_columns(group: exp.Subquery) -> list[exp.Column]:  # REQ-039, REQ-263
    """Each column in a condition of the join group ``group`` that no relation the condition joins
    is named by: a bare one, and one of a relation outside the group."""
    inner = group.this
    return [
        *_open_in(_own(inner), _joins(inner)),
        # Those on a joined group's parentheses are of ``x JOIN (a JOIN b) JOIN c ON .. ON ..``.
        *(_open_in(_own(group), _joins(group)) if isinstance(group.parent, exp.Join) else ()),
    ]


def _open_in(shown: list[exp.Expr], joins: list[exp.Join]) -> list[exp.Column]:
    """Each column in a condition of ``joins``, written after the relations ``shown``, that is
    qualified by none of the relations before its join or in it."""
    found: list[exp.Column] = []
    for join in joins:
        found += _open_in(_own(join.this), _joins(join.this))
        shown = [*shown, *relations_given(join.this)]
        on = join.args.get("on")
        if on is not None:
            found += [c for c in on.find_all(exp.Column) if not _answered(c, on, shown)]
    return found


def _answered(column: exp.Column, on: exp.Expr, shown: list[exp.Expr]) -> bool:
    """Whether ``column``, in the condition ``on``, is qualified by one of the relations ``shown``
    or by one that a query inside ``on`` shows it (:func:`_shown_inside`)."""
    qualifier, schema = column.args.get("table"), column.args.get("db")
    if qualifier is None:
        return False
    relations = [*shown, *_shown_inside(column, on)]
    name = folded_identifier(qualifier)
    if schema is None:
        return any(relation_name(item) == name for item in relations)
    return any(
        isinstance(item, exp.Table)
        and relation_name(item) == name
        and folded_identifier(item.this) == name
        and item.args.get("db") is not None
        and folded_identifier(item.args["db"]) == folded_identifier(schema)
        for item in relations
    )


def _shown_inside(column: exp.Column, on: exp.Expr) -> list[exp.Expr]:  # REQ-039
    """The relations PostgreSQL lets ``column`` read of the queries inside the condition ``on`` that
    it stands in. An item of a FROM reads none of the items beside it, unless it is LATERAL or a
    function: then those before it. An ON reads those its own join joins, none before a comma or
    after its join. A CTE's body reads none of its statement's FROM."""
    found: list[exp.Expr] = []
    lateral = False
    within: exp.Expr = column
    below: exp.Expr = column
    while below is not on:
        node = below.parent
        assert node is not None  # ``column`` stands in ``on``
        if isinstance(below, exp.Join):
            found += _shown_to_a_join(node, below, within is below.this, lateral)
        elif isinstance(node, exp.Select) and not isinstance(below, (exp.With, exp.From)):
            found += relations_of(node)
        if isinstance(node, exp.Select):
            lateral = False  # a derived table around the query is not LATERAL for it
        elif isinstance(node, (exp.Lateral, exp.Unnest)) or _is_a_function(node):
            lateral = True
        within, below = below, node
    return found


def _shown_to_a_join(
    holder: exp.Expr, join: exp.Join, in_its_item: bool, lateral: bool
) -> list[exp.Expr]:
    """What :func:`_shown_inside` gives of the FROM ``holder`` holds ``join`` of, to a name in the
    item ``join`` joins or in its condition."""
    if in_its_item and not lateral:
        return []
    select = isinstance(holder, exp.Select)
    shown = relations_given(holder.args["from_"].this) if select else _own(holder)
    for each in _joins(holder):
        if each is join and in_its_item:
            break
        if _comma(each) and not in_its_item:
            shown = []
        shown = [*shown, *relations_given(each.this)]
        if each is join:
            break
    return shown


def _is_a_function(item: exp.Expr) -> bool:
    """Whether the FROM item ``item`` is a function's rows, not a table's."""
    return isinstance(item, exp.Table) and not isinstance(item.this, exp.Identifier)


def _misread_on_clickhouse(group: exp.Subquery) -> bool:
    """Whether ClickHouse reads the FROM ``group`` stands in another way than PostgreSQL does."""
    return _by_shared_names(group) or _reads_around(group) or _goes_by_a_tables_name(group)


def _goes_by_a_tables_name(group: exp.Subquery) -> bool:
    """Whether a name read in ``group`` or in the statement it stands in is that of a table read
    there under an alias, and stands for another relation: one beside the table
    (``s.trips q, s.zones trips``) or one of the statement around. ClickHouse reads ``trips.id`` as
    that table's."""
    first, joins = _from_of(group)
    around = [*_own(first), *(r for join in joins for r in relations_given(join.this))]
    scopes = [(group.find_ancestor(exp.Select), around), (group, relations_given(group.this))]
    for scope, relations in scopes:
        read = [(relation_name(item).lower(), _table_name(item)) for item in relations]
        hidden = {table for name, table in read if table is not None and name != table}
        if hidden & {name for name, table in read if name != table}:
            return True
        if (
            hidden
            and scope is not None
            and any(
                column.table.lower() in hidden and not _named_within(column, scope)
                for column in scope.find_all(exp.Column)
            )
        ):
            return True
    return False


def _named_within(column: exp.Column, scope: exp.Expr) -> bool:
    """Whether the relation ``column`` names stands in ``scope``."""
    named: exp.Expr | None = relation_named(column)
    while named is not None and named is not scope:
        named = named.parent
    return named is not None


def _table_name(item: exp.Expr) -> str | None:
    """The name of the table the relation ``item`` is, or None where it is no table."""
    named = isinstance(item, exp.Table) and isinstance(item.this, exp.Identifier)
    return item.name.lower() if named else None


def _reads_around(group: exp.Subquery) -> bool:
    """Whether a condition of the FROM ``group`` stands in reads, by name, a relation its join does
    not show it, or, after a comma, a bare name. ClickHouse shows a join what stands before the
    comma too, and a table by its own name beside its alias, where PostgreSQL reads the row
    around the statement."""
    first, joins = _from_of(group)
    shown, comma = _own(first), False
    for join in joins:
        if _comma(join):
            shown, comma = [], True
        if any(column.table or comma for column in _open_in(shown, [join])):
            return True
        shown = [*shown, *relations_given(join.this)]
    return False


def _by_shared_names(group: exp.Subquery) -> bool:
    """Whether the FROM ``group`` stands in holds a NATURAL JOIN after a comma, which ClickHouse
    joins by the names of what stands before the comma too."""
    _, joins = _from_of(group)
    comma = False
    for join in joins:
        comma = comma or _comma(join)
        if comma and join.method == "NATURAL":
            return True
    return False


def _from_of(group: exp.Subquery) -> tuple[exp.Expr, list[exp.Join]]:
    """The first item of the FROM ``group`` stands in, and the joins written after it. A DELETE's
    USING is a list of items, each its own: the one that holds ``group``, and the joins on it."""
    item: exp.Expr = group
    while True:
        holder = item.parent
        if isinstance(holder, (exp.Join, exp.From)):  # a Join of a SELECT, or one on an item
            holder = holder.parent
        if isinstance(holder, (exp.Select, exp.Update)):
            first = holder.args["from_"].this
            return first, [*_joins(first), *_joins(holder)]
        if not isinstance(holder, (exp.Table, exp.Subquery)):
            return item, _joins(item)
        item = holder


def _comma(join: exp.Join) -> bool:
    return not any(join.args.get(k) for k in ("on", "using", "kind", "side", "method"))


def _joins(item: exp.Expr) -> list[exp.Join]:
    return item.args.get("joins") or []


def _bare_group(item: exp.Subquery) -> bool:
    return is_join_group(item) and not {k for k, v in item.args.items() if v} - {"this", "joins"}


def _plain(join: exp.Join) -> bool:
    """Whether ``join`` is an inner or cross join, by an ON at most."""
    if {k for k, v in join.args.items() if v} - {"this", "on", "kind"}:
        return False
    return str(join.args.get("kind") or "").upper() in ("", "INNER", "CROSS")


def _spliced(outer: exp.Join, group: exp.Subquery) -> None:
    """``x JOIN (a JOIN b ON p) ON q`` as ``x JOIN a ON q JOIN b ON p`` where ``q`` reads nothing
    of ``b``, else as ``x CROSS JOIN a JOIN b ON p AND q``; and ``x, (a JOIN b ON p)`` as
    ``x, a JOIN b ON p``, for a comma binds looser than the joins after it and a CROSS JOIN does
    not. In place. Left as it stands where one of the joins is not a plain inner one, or where
    ``x`` could answer a name of the group's: one both sides go by, or one a LATERAL or a function
    in the group reads."""
    first, inner = group.this, [*_joins(group.this), *_joins(group)]
    holder = outer.parent
    if not inner:  # parentheses about one relation
        group.replace(first)
        return
    if holder is None or outer not in _joins(holder):
        return
    at = next(i for i, join in enumerate(_joins(holder)) if join is outer)
    from_ = holder.args.get("from_") if isinstance(holder, exp.Select) else None
    before = [from_.this] if from_ is not None else [holder]
    around = {
        relation_name(item).lower()
        for given in [*before, *(j.this for i, j in enumerate(_joins(holder)) if i != at)]
        for item in relations_given(given)
    }
    given = [first, *(join.this for join in inner)]
    relations = [item for one in given for item in relations_given(one)]
    joined = {relation_name(item).lower() for join in inner for item in relations_given(join.this)}
    if (
        not all(_plain(join) for join in [outer, *inner])
        or any(not isinstance(item, (exp.Table, exp.Subquery)) for item in relations)
        or any(
            isinstance(i, exp.Table) and not isinstance(i.this, exp.Identifier) for i in relations
        )
        or around & {relation_name(item).lower() for item in relations}
    ):
        return
    on = outer.args.get("on")
    early = on is None or all(
        c.table and c.table.lower() not in joined for c in on.find_all(exp.Column)
    )
    first.set("joins", None)
    outer.set("this", first)
    if on is not None and not early:
        outer.set("on", None)
        outer.set("kind", "CROSS")
        last = inner[-1]
        own = last.args.get("on")
        last.set("kind", None)
        last.set("on", on if own is None else exp.and_(own, on, copy=False))
    joins = _joins(holder)
    holder.set("joins", [*joins[: at + 1], *inner, *joins[at + 1 :]])
