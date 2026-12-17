# Copyright (c) 2026 Kenneth Stott
# Canary: 8b0f6d0e-5c3a-4f57-9a1e-2f7c41d8e6b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An ORDER BY key that is never null, written as the column alone (REQ-2404).

A dialect with no ``NULLS FIRST``/``NULLS LAST`` (SQL Server's and MySQL's families) keeps
PostgreSQL's place for nulls by a key of its own before the column's::

    ORDER BY CASE WHEN [id] IS NULL THEN 1 ELSE 0 END, [id]

No index is in that order, so a limited read sorts the whole table. Where the key is a column its
source says cannot be null (:func:`mark_required`, from ``core.source_indexes``), it is ordered by
alone. That holds only where no null can reach it on the way: the column is followed by name
through derived tables and CTEs to its table, and an outer join that fills its relation, a ROLLUP,
an expression (a mask among them) or a name that is not one column's keeps the null's key."""

# Requirements: REQ-2404

from __future__ import annotations

from collections.abc import Mapping

import sqlglot.expressions as exp
from sqlglot.dialects.dialect import Dialect

#: The columns of each table that its source never holds a null in, by the table's (schema, name).
Required = Mapping[tuple[str, str], frozenset[str]]

#: What :func:`mark_required` leaves on a table.
_REQUIRED = "required_columns"


def writes_null_key(dialect: str) -> bool:
    """Whether ``dialect`` has no words for the place of nulls, so it is written as a key."""
    return Dialect.get_or_raise(dialect).generator_class.NULL_ORDERING_SUPPORTED is None


def mark_required(tree: exp.Expr, required: Required) -> exp.Expr:
    """``tree``, in the names its database gives its tables, with each table ``required`` tells of
    holding the columns it never holds a null in, in place."""
    for table in tree.find_all(exp.Table):
        held = None if table.catalog else required.get((table.db, table.name))
        if held is not None:
            table.meta[_REQUIRED] = held
    return tree


def plain_keys(tree: exp.Expr, target_dialect: str) -> exp.Expr:
    """``tree`` with each ORDER BY key that is never null ordered as ``target_dialect`` itself
    orders nulls, so no key is written for them, in place."""
    if not writes_null_key(target_dialect):
        return tree
    # Told of no table, a statement has no such key.
    if not any(table.meta.get(_REQUIRED) for table in tree.find_all(exp.Table)):
        return tree
    for ordered in tree.find_all(exp.Ordered):
        if _never_null_key(ordered):
            # Every dialect with no words for it takes a null as the smallest value.
            ordered.set("nulls_first", not ordered.args.get("desc"))
    return tree


def _never_null_key(ordered: exp.Ordered) -> bool:
    key = ordered.this
    select = ordered.find_ancestor(exp.Query)
    if not isinstance(key, exp.Column) or not isinstance(select, exp.Select):
        return False
    of_select = ordered.parent is select.args.get("order")
    if of_select and not key.table:
        # A bare name in a SELECT's own ORDER BY is its output's first (PostgreSQL's rule).
        named = _outputs(select, key.name)
        if named:
            return (
                len(named) == 1
                and not select.is_star  # whose own column of that name would be a second
                and _never_null(named[0].unalias(), select)
            )
    return _never_null(key, select)


def _outputs(select: exp.Select, name: str) -> list[exp.Expr]:
    """The outputs of ``select`` that ``name`` may name, in whatever case."""
    return [
        e for e in select.expressions if not e.is_star and e.alias_or_name.lower() == name.lower()
    ]


def _never_null(value: exp.Expr, select: exp.Select) -> bool:
    """Whether ``value``, read in ``select``, is a column no null reaches."""
    if not isinstance(value, exp.Column) or value.is_star:
        return False
    group = select.args.get("group")
    if group is not None and (
        any(group.args.get(part) for part in ("rollup", "cube", "grouping_sets", "totals"))
        or group.find(exp.Rollup, exp.Cube, exp.GroupingSets) is not None
    ):
        return False
    relation = _unfilled(select, value.table)
    return relation is not None and _held_in(relation, value.name)


def _unfilled(select: exp.Select, alias: str) -> exp.Expr | None:
    """The one relation ``select`` reads by ``alias`` (its only one, where that is empty), unless
    an outer join fills its columns with nulls."""
    source = select.args.get("from_")
    if source is None or select.args.get("laterals"):
        return None
    read = [(source.this, False)]
    for join in select.args.get("joins") or []:
        side = join.side.upper()
        if side in ("RIGHT", "FULL"):
            read = [(relation, True) for relation, _ in read]
        read.append((join.this, side in ("LEFT", "FULL")))
    if alias:
        read = [
            (relation, filled)
            for relation, filled in read
            if relation.alias_or_name.lower() == alias.lower()
        ]
    if len(read) != 1 or read[0][1]:
        return None
    return read[0][0]


def _held_in(relation: exp.Expr, name: str) -> bool:
    """Whether the column ``name`` of ``relation`` is never null."""
    alias = relation.args.get("alias")
    if relation.args.get("joins") or relation.args.get("pivots"):
        return False
    if isinstance(alias, exp.TableAlias) and alias.columns:
        return False  # its columns are named anew
    if isinstance(relation, exp.Subquery):
        return _answered(relation.this, name)
    if not isinstance(relation, exp.Table):
        return False
    if not relation.db:
        cte = _cte_of(relation)
        if cte is not None:
            return not cte.args["alias"].columns and _answered(cte.this, name)
    return name in relation.meta.get(_REQUIRED, ())


def _cte_of(table: exp.Table) -> exp.CTE | None:
    """The CTE ``table`` names, the nearest of the statements it is in: one named before the CTE
    ``table`` is in itself, never that one."""
    scope, within = table.parent, None
    while scope is not None:
        with_ = scope.args.get("with_")
        for cte in with_.expressions if with_ is not None else ():
            if cte is within:
                break
            if cte.alias.lower() == table.name.lower():
                return cte
        if isinstance(scope, exp.CTE):
            within = scope
        scope = scope.parent
    return None


def _answered(query: exp.Expr, name: str) -> bool:
    """Whether the column ``name`` that ``query`` answers is never null."""
    if not isinstance(query, exp.Select):
        return False
    named = _outputs(query, name)
    stars = [e for e in query.expressions if e.is_star]
    if not stars:
        return len(named) == 1 and _never_null(named[0].unalias(), query)
    if named or len(query.expressions) != 1:
        return False  # one of several outputs of that name
    return _never_null(exp.column(name, table=stars[0].args.get("table")), query)
