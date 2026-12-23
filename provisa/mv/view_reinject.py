# Copyright (c) 2026 Kenneth Stott
# Canary: 56e34392-9ec2-42bf-951f-afba7638c049
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A governed statement answered from a fresh materialized view (REQ-849, REQ-882, REQ-1586).

The one place a materialized view is put back into a statement: the pipeline's optimize stage,
after governance, on the statement lowered to catalog-physical -- every surface's statement,
SQL and compiled alike. Having run after governance, the rewrite sees the role's row filters
and masks as part of the statement -- a mask as an expression (or a constant) in its column's
place. A join-pattern view keeps every column its tables had at its build, so a row filter or a
mask over a column of a table it covers is carried onto the view's column; one over a table it
does not cover stays against that table. A column added since the view's build is named on the
view, which the engine refuses: never answered from rows the role's filter did not judge. A
column is a covered table's only where the name it gives is that table's, in the nearest
statement around it that reads a relation by the name: a nested query's own read of the same
name is its own. An aggregate view answers only what ``mv.aggregate_catalog`` says it does.

Two kinds of view answer:

- A **join-pattern view** holds its left table's columns as they are and each other table's
  as ``"<table>__<column>"`` (``refresh.join_pattern_sql``). A statement whose FROM is the
  view's left table, joined to its right table on the view's columns with the view's join type
  (or through its junction, with its edge-type predicate), reads the view instead: fully, when
  those are its only joins, or partly, keeping its other joins against the view. An inner-join
  view also answers a statement rooted at its right table.
- An **aggregate view**: see ``mv.aggregate_catalog``.

A statement is rewritten only when every column it reads of a covered table is qualified by
that table's alias, and reads none of them through ``*``: anything else is left as it is.

A view is a copy, so it stands in for a statement only where its copy holds what the statement
reads exactly, as a replica must (REQ-826, ``mv.exactness``): a statement that reads a column of
a table it covers the engine does not hold exactly -- in its answer, a filter, a join, an
aggregate or an expression -- is left to its tables.

A view's own build is never answered by that view (``exclude``): its definition is what it
holds, so a build would read back what the view held before it, and an empty first build would
keep it empty.
"""

# Requirements: REQ-826, REQ-849, REQ-882, REQ-1586

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import relation_named
from provisa.mv.exactness import ColumnsHeld, Relation
from provisa.mv.warehouse_travel import reads_at_a_time

if TYPE_CHECKING:
    from provisa.compiler.sql_types import CompilationContext
    from provisa.mv.models import MVDefinition

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Reinjected:
    """A statement rewritten to read a view: its tree, the view, and how it matched."""

    tree: exp.Expr
    mv: MVDefinition
    match: str  # "full", "partial", "aggregate"
    # The view's columns it reads that hold a float column's values: it answers exactly only while
    # none holds NaN or an infinity (``mv.exactness.holds_special``).
    floats: frozenset[str] = frozenset()


def _relation(table: exp.Table) -> Relation:
    return (table.catalog.lower(), table.db.lower(), table.name.lower())


def _physical_of(ctx: CompilationContext) -> dict[tuple[str, str, str], Relation]:
    """Each registered table the context names, by its identity (source, schema, registered
    name), as its catalog-physical relation."""
    return {
        (m.source_id, m.schema_name, m.original_table_name or m.table_name): (
            m.catalog_name.lower(),
            m.schema_name.lower(),
            m.table_name.lower(),
        )
        for m in ctx.tables.values()
    }


@dataclass(frozen=True)
class _Join:
    node: exp.Join
    table: exp.Table
    alias: str
    kind: str  # "inner" or "left"
    on: tuple[tuple[str, str], tuple[str, str]] | None  # ((alias, column), (alias, column))


def _kind(join: exp.Join) -> str | None:
    side = (join.side or "").lower()
    kind = (join.kind or "").lower()
    if side == "left" and kind in ("", "outer"):
        return "left"
    if not side and kind in ("", "inner"):
        return "inner"
    return None  # right, full, cross, semi...


def _equi(on: exp.Expression | None) -> tuple[tuple[str, str], tuple[str, str]] | None:
    if not isinstance(on, exp.EQ):
        return None
    left, right = on.this, on.expression
    if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
        return None
    if not (left.table and right.table):
        return None
    return (left.table, left.name.lower()), (right.table, right.name.lower())


def _joins(select: exp.Select) -> list[_Join] | None:
    out: list[_Join] = []
    for join in select.args.get("joins") or []:
        table = join.this
        kind = _kind(join)
        if not isinstance(table, exp.Table) or kind is None or join.args.get("using"):
            return None
        out.append(_Join(join, table, table.alias_or_name, kind, _equi(join.args.get("on"))))
    return out


def _pair(on, a: str, a_col: str, b: str, b_col: str) -> bool:
    """Whether ``on`` equates ``a.a_col`` and ``b.b_col``, either way round."""
    if on is None:
        return False
    return {on[0], on[1]} == {(a, a_col), (b, b_col)}


def _has_type_predicate(select: exp.Select, alias: str, column: str, value: str) -> bool:
    """The statement keeps only the junction rows of the view's edge type."""
    where = select.args.get("where")
    if where is None:
        return False
    conjuncts = list(where.this.flatten()) if isinstance(where.this, exp.And) else [where.this]
    for c in conjuncts:
        if (
            isinstance(c, exp.EQ)
            and isinstance(c.this, exp.Column)
            and c.this.table == alias
            and c.this.name.lower() == column.lower()
            and isinstance(c.expression, exp.Literal)
            and c.expression.is_string
            and c.expression.this == value
        ):
            return True
    return False


def _covered(
    select: exp.Select,
    root: exp.Table,
    joins: list[_Join],
    mv: MVDefinition,
    physical: dict[tuple[str, str, str], Relation],
) -> tuple[dict[str, str], list[int]] | None:
    """For a join-pattern view that answers ``select``: alias -> the table name its columns
    take the prefix of ("" for the view's left table, unprefixed), and the indexes of the joins
    it covers. None when it does not answer."""
    jp = mv.join_pattern
    assert jp is not None
    try:
        bound = dict(zip(mv.source_tables, mv.inputs, strict=True))
        rel = {
            name: physical[(i.source_id, i.schema_name, i.table_name)] for name, i in bound.items()
        }
    except (KeyError, ValueError):
        return None  # a table of the view this role's context does not name
    left, right = rel.get(jp.left_table), rel.get(jp.right_table)
    root_rel, root_alias = _relation(root), root.alias_or_name
    if jp.is_junction:
        via = rel.get(jp.via_table or "")
        if root_rel != left or via is None:
            return None
        for i, first in enumerate(joins):
            if _relation(first.table) != via or first.kind != jp.join_type:
                continue
            if not _pair(first.on, root_alias, jp.left_column.lower(), first.alias,
                         (jp.via_left_column or "").lower()):  # fmt: skip
                continue
            for j, second in enumerate(joins):
                if j == i or _relation(second.table) != right or second.kind != jp.join_type:
                    continue
                if not _pair(second.on, first.alias, (jp.via_right_column or "").lower(),
                             second.alias, jp.right_column.lower()):  # fmt: skip
                    continue
                if jp.via_type_column and not _has_type_predicate(
                    select, first.alias, jp.via_type_column, jp.via_type_value or ""
                ):
                    continue
                return (
                    {root_alias: "", first.alias: jp.via_table or "", second.alias: jp.right_table},
                    [i, j],
                )
        return None
    if root_rel == left:
        far, far_name, near_name = right, jp.right_table, ""
    elif root_rel == right and jp.join_type == "inner" and len(joins) == 1:
        # An inner join reads the same rows from either end; the view's columns keep their
        # names, so the root takes the right table's prefix and the join the left's none.
        far, far_name, near_name = left, "", jp.right_table
    else:
        return None
    for i, join in enumerate(joins):
        if _relation(join.table) != far or join.kind != jp.join_type:
            continue
        near_col = jp.left_column if near_name == "" else jp.right_column
        far_col = jp.right_column if near_name == "" else jp.left_column
        if _pair(join.on, root_alias, near_col.lower(), join.alias, far_col.lower()):
            return {root_alias: near_name, join.alias: far_name}, [i]
    return None


def _stored_name(prefix: str, column: str) -> str:
    """The view's name for ``column`` of a covered table (:func:`_covered`)."""
    return f"{prefix}__{column}" if prefix else column


def _read_exactly(
    select: exp.Select, root: exp.Table, joins: list[_Join], prefixes: dict[str, str],
    covered: list[int], held: Callable[[Relation], ColumnsHeld | None],
) -> frozenset[str] | None:  # fmt: skip
    """The view's columns holding the float columns ``select`` reads of the tables a view covers
    (:func:`_covered`), or None when it reads one the engine does not hold exactly: in its answer,
    its filters, its expressions, or the joins the view has already made."""
    tables: dict[int, tuple[str, ColumnsHeld]] = {}
    for table in (root, *(joins[i].table for i in covered)):
        columns = held(_relation(table))
        if columns is None:
            return None
        tables[id(table)] = (prefixes[table.alias_or_name], columns)
    floats: set[str] = set()
    for column in select.find_all(exp.Column):
        found = tables.get(id(relation_named(column)))
        if found is None:
            continue
        prefix, columns = found
        if column.name.lower() in columns.inexact:
            return None
        if column.name.lower() in columns.floats:
            floats.add(_stored_name(prefix, column.name))
    return frozenset(floats)


def _rewrite_join(
    select: exp.Select, root: exp.Table, joins: list[_Join], prefixes: dict[str, str],
    covered: list[int], stored: exp.Table,
) -> exp.Select | None:  # fmt: skip
    """``select`` reading the view at ``stored`` (under the root's alias) for the covered
    tables, or None when a column of one is read unqualified or through ``*``."""
    for star in select.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count):
            return None  # the view's columns are named apart from its tables'
    for column in select.find_all(exp.Column):
        if not column.table and len(joins) > 0:
            return None  # which table it reads is not said
    # Each selected column keeps the name it is read back by, whatever the view calls it.
    select.set(
        "expressions",
        [
            exp.alias_(e, e.name, quoted=True)
            if isinstance(e, exp.Column) and e.table in prefixes
            else e
            for e in select.expressions
        ],
    )
    tables = {id(t): prefixes[t.alias_or_name] for t in (root, *(joins[i].table for i in covered))}
    read = [(c, p) for c in select.find_all(exp.Column)
            if (p := tables.get(id(relation_named(c)))) is not None]  # fmt: skip
    alias = root.alias_or_name
    for column, prefix in read:
        on_view = exp.column(_stored_name(prefix, column.name), table=alias, quoted=True)
        column.replace(on_view)
        if relation_named(on_view) is not root:
            # A nested query reads a relation of its own by the name the view is read by: the
            # view's column cannot be named there.
            return None
    for i in sorted(covered, reverse=True):
        joins[i].node.pop()
    view = stored
    view.set("alias", exp.TableAlias(this=exp.to_identifier(alias, quoted=True)))
    root.replace(view)
    return select


def _within(node: exp.Expression, ancestors: list[exp.Expression]) -> bool:
    parent = node.parent
    while parent is not None:
        if any(parent is a for a in ancestors):
            return True
        parent = parent.parent
    return False


def _matched(join: exp.Join, rt) -> exp.Column | None:
    """The column of a LEFT-joined relation its ON equates with the other side, as its table's
    column: never NULL on a row the join matched, NULL on one it extends. None for any other ON."""
    on = _equi(join.args.get("on"))
    if on is None:
        return None
    mine = [name for alias, name in on if alias == rt.alias]
    if len(mine) != 1:
        return None
    physical = rt.column(mine[0])
    return None if physical is None else exp.column(physical, table=rt.under, quoted=True)


def _fold(select: exp.Select) -> exp.Select | None:  # REQ-039
    """``select`` with each governed relation it reads in its FROM and JOINs read as its table: a
    reference to a column of one, where its nearest statement reads the relation by that name,
    is the value the relation exposes (the column, or its mask),
    and the relation's row rule is ANDed into the WHERE (into the ON of a LEFT JOIN, which it
    restricts before the join). The governance the relation applied is then in the statement,
    where a view's columns can carry it (the module docstring). ``select`` itself when it reads
    no governed relation; None when it cannot be read so: a column it reads is not one the
    relation exposes, unqualified beside a join, or masked on the outer side of a LEFT JOIN, where
    a mask would give a value to the row the join extends with NULLs; or a JOIN is written on an
    item it reads."""
    from provisa.compiler.governed_relation import SOURCE_NAME, read_through

    tree = select.copy()
    source = tree.args.get("from_")
    items: list[tuple[exp.Expression, exp.Join | None]] = (
        [(source.this, None)] if source is not None else []
    )
    items += [(j.this, j) for j in tree.args.get("joins") or []]
    if any(item.args.get("joins") for item, _join in items):
        return None  # a JOIN written on an item (``a JOIN b JOIN c ON .. ON ..``) is no item here
    # Each table stands under a name of governance's own, as in its relation (SOURCE_NAME).
    found = [
        (rt, join)
        for i, (item, join) in enumerate(items)
        if (rt := read_through(item, under=f"{SOURCE_NAME}_{i}")) is not None
    ]
    if not found:
        return select
    if len({rt.alias for rt, _join in found}) != len(found):
        return None
    by_relation = {id(rt.relation): (rt, join) for rt, join in found}
    bodies: list[exp.Expression] = [rt.relation for rt, _join in found]
    joined = len(items) > 1
    # Read before the columns of each ON are replaced below.
    keys = {
        rt.alias: _matched(join, rt)
        for rt, join in found
        if join is not None and _kind(join) == "left"
    }
    for column in list(tree.find_all(exp.Column)):
        if isinstance(column.this, exp.Star) or _within(column, bodies):
            continue
        if column.table:
            named = relation_named(column)
            if named is None:
                return None  # it names no relation of the statement
            hit = by_relation.get(id(named))
        elif joined or column.find_ancestor(exp.Select) is not tree:
            return None  # which relation it reads is not said
        else:
            hit = found[0]
        if hit is None:
            continue
        rt, join = hit
        value = rt.columns.get(column.name)
        if value is None:
            value = next(
                (v for k, v in rt.columns.items() if k.lower() == column.name.lower()), None
            )
        if value is None:
            return None
        if join is not None and _kind(join) == "left" and not isinstance(value, exp.Column):
            key = keys[rt.alias]
            if key is None:
                return None
            # A row the join extends with NULLs reads NULL, as the relation's would.
            value = exp.Case(
                ifs=[exp.If(this=exp.Is(this=key, expression=exp.Null()), true=exp.Null())],
                default=value.copy(),
            )
        if column.parent is tree and column.arg_key == "expressions":
            column.replace(exp.alias_(value.copy(), column.name, quoted=True))
        elif isinstance(value, exp.Column):
            column.replace(value.copy())
        else:
            column.replace(exp.Paren(this=value.copy()))
    for rt, join in found:
        rt.relation.replace(rt.standing())
        rule = exp.and_(*rt.predicates) if rt.predicates else None
        if rule is None:
            continue
        if join is not None and _kind(join) == "left":
            on = join.args.get("on")
            join.set("on", rule if on is None else exp.and_(on, rule))
        else:
            tree.where(rule, copy=False)
    return tree


def reinject(
    statement: exp.Expr,
    fresh_mvs: list[MVDefinition],
    ctx: CompilationContext,
    *,
    held: Callable[[Relation], ColumnsHeld | None],
    exclude: str | None = None,
) -> Reinjected | None:  # REQ-849, REQ-882, REQ-913
    """``statement`` -- a governed read lowered to catalog-physical, read and never changed --
    rewritten to read the fresh view that answers it, as a new tree, or None. A join-pattern view
    that covers every join wins over one that covers fewer; among partial ones, the widest; then
    an aggregate view. ``held`` is how the engine holds each table's columns (``mv.exactness``): a
    view answers only a statement that reads none it does not hold exactly. ``exclude`` is the
    view ``statement`` is the build of, which answers none of it."""
    from provisa.mv.aggregate_catalog import rewrite_aggregate_query, shape_of

    # A stale view answers nothing, nor a view its own build.
    fresh_mvs = [mv for mv in fresh_mvs if mv.is_fresh and mv.id != exclude]
    if not fresh_mvs:
        return None
    if not isinstance(statement, exp.Select):
        return None
    if reads_at_a_time(statement):
        return None  # REQ-372, REQ-844: a view's rows are of now, not of the time it reads
    # The rewrite below changes the statement it reads: a copy, so a statement no view answers
    # is the caller's as it was.
    tree = statement.copy()
    # REQ-039: every registered table stands in the governed statement as its governed relation.
    folded = _fold(tree)
    if folded is None:
        return None
    tree = folded
    root = tree.args.get("from_")
    root = root.this if root is not None else None
    if not isinstance(root, exp.Table) or not root.catalog:
        return None
    joins = _joins(tree)
    if joins is None:
        return None
    if joins:
        physical = _physical_of(ctx)
        best: tuple[MVDefinition, dict[str, str], list[int], frozenset[str]] | None = None
        for mv in fresh_mvs:
            if mv.join_pattern is None:
                continue
            found = _covered(tree, root, joins, mv, physical)
            if found is not None and (best is None or len(found[1]) > len(best[2])):
                floats = _read_exactly(tree, root, joins, *found, held)
                if floats is None:
                    continue
                best = (mv, *found, floats)
                if len(found[1]) == len(joins):
                    break
        if best is None:
            return None
        mv, prefixes, covered, floats = best
        rewritten = _rewrite_join(tree, root, joins, prefixes, covered, mv.stored_table())
        if rewritten is None:
            return None
        match = "full" if len(covered) == len(joins) else "partial"
        log.info("view %s answers a statement (%s join match)", mv.id, match)
        return Reinjected(rewritten, mv, match, floats)
    hit = rewrite_aggregate_query(tree, _relation(root), fresh_mvs)
    if hit is None:
        return None
    columns = held(_relation(root))
    read = {c.name.lower() for c in tree.find_all(exp.Column)}
    if columns is None or read & columns.inexact:
        return None
    shape = shape_of(hit[1])
    assert shape is not None  # a view with none answers nothing
    return Reinjected(hit[0], hit[1], "aggregate", shape.holding(frozenset(read & columns.floats)))
