# Copyright (c) 2026 Kenneth Stott
# Canary: 871a10f3-d9bc-4b9e-abac-64e0b8ea1ecf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Reads of a column whose type at its source is no longer the one recorded, refused (REQ-2320),
and of one missing at its remote source (``missing_at_source``, REQ-1387).

``provisa.api.column_drift`` finds such a column and the build marks its row (``drifted_to``).
Every statement in physical names that reads one -- by its name, by a ``*`` or as part of a whole
row -- is refused by the column's name."""

# Requirements: REQ-2320, REQ-1387

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import (
    cte_in_scope,
    folded_identifier,
    relation_gives,
    relation_name,
    relation_named,
    relations_around,
    relations_starred,
)
from provisa.compiler.native_nested import reads_any, resolve_column, scope_of
from provisa.core.json_refusal import JsonColumnDrift

if TYPE_CHECKING:
    from provisa.compiler.native_subtype import RegisteredColumns

#: What a drifted column is refused with: its table, its name, its source's type as recorded and as
#: it is now -- None: the source no longer has the column (REQ-1387).
Drifted = tuple[str, str, str | None, str | None]
#: (schema, physical table) lowercased -> {column name as emitted SQL spells it, lowercased: ...}.
DriftedColumns = dict[tuple[str, str], dict[str, Drifted]]


def drifted(table_name: str, column: Mapping[str, Any]) -> Drifted | None:
    """What ``column``, a row of ``table_name``, is refused with; None where it has not drifted."""
    if column.get("missing_at_source"):
        return (table_name, column["column_name"], column["listed_type"], None)
    current = column.get("drifted_to")
    if current is None:
        return None
    return (table_name, column["column_name"], column["listed_type"], current)


def refuse_drifted_reads(
    tree: exp.Expr, columns: DriftedColumns, registered: RegisteredColumns
) -> None:
    """Refuse the statement ``tree`` (PostgreSQL dialect, physical table names) where it reads a
    drifted column, naming it. Governance writes a ``*`` and a whole row out as the columns they
    are; a view's definition is lowered as its administrator wrote it, so they are read here too.
    ``registered``: every column of each table, which tells a column from the row of a table of
    its name."""
    from provisa.compiler.sql_rewrite import _scope_tables

    if not reads_any(tree, columns):
        return
    for col in tree.find_all(exp.Column):
        scope = scope_of(col)
        if scope is None or isinstance(col.this, exp.Star) or col.arg_key == "except_":
            continue  # a star is read below, and what it leaves out is not read
        found = resolve_column(col, _scope_tables(scope), columns)
        if found is None and not col.table:
            found = _read_in_row(col, columns, registered)
        if found is not None:
            raise JsonColumnDrift(*found)
    for star, relation in _starred(tree):
        found = _read_by_star(star, _drifted_of(relation, columns))
        if found is not None:
            raise JsonColumnDrift(*found)


def _drifted_of(relation: exp.Expr, columns: DriftedColumns) -> Mapping[str, Drifted]:
    """The drifted columns of ``relation``: none of one that is no table, whose own query is read
    where it stands."""
    if not isinstance(relation, exp.Table) or cte_in_scope(relation) is not None:
        return {}
    return columns.get((relation.db.lower(), relation.name.lower()), {})


def _starred(tree: exp.Expr) -> Iterator[tuple[exp.Star, exp.Expr]]:
    """Each ``*`` and ``t.*`` of ``tree`` that stands for columns, with each relation it stands for.
    ``count(*)`` stands for none."""
    for star in tree.find_all(exp.Star):
        parent = star.parent
        if isinstance(parent, exp.Column):
            relation = relation_named(parent)
            if relation is not None:
                yield star, relation
        elif isinstance(parent, exp.Select) and star.arg_key == "expressions":
            for relation in relations_starred(parent):
                yield star, relation


def _read_by_star(star: exp.Star, drifted_columns: Mapping[str, Drifted]) -> Drifted | None:
    """The first of ``drifted_columns`` that ``star`` reads: not one it leaves out or gives another
    value for (``* EXCLUDE (c)``, ``* REPLACE (1 AS c)``), by any of the column's names."""
    said = [*(star.args.get("except_") or []), *(star.args.get("replace") or [])]
    names = {item.alias_or_name.lower() for item in said}
    unread = {found for name, found in drifted_columns.items() if name in names}
    return next((found for found in drifted_columns.values() if found not in unread), None)


def _names_an_output(col: exp.Column) -> bool:
    """Whether the unqualified ``col`` is a whole key of an ORDER BY, GROUP BY or DISTINCT ON that
    names an output of its SELECT, as PostgreSQL reads such a key: ``count(*) AS t .. ORDER BY t``."""
    key: exp.Expr = col
    while isinstance(key.parent, (exp.Paren, exp.Ordered, exp.Tuple)):
        key = key.parent
    clause = key.parent
    if not isinstance(clause, (exp.Order, exp.Group, exp.Distinct)):
        return False
    select = clause.parent
    name = folded_identifier(col.this)
    return isinstance(select, exp.Select) and any(
        isinstance(item, exp.Alias) and folded_identifier(item.args["alias"]) == name
        for item in select.expressions
    )


def _read_in_row(
    col: exp.Column, columns: DriftedColumns, registered: RegisteredColumns
) -> Drifted | None:
    """The drifted column the unqualified ``col`` reads as the row of a table (``to_jsonb(t)``), or
    as the field it takes of that row (``(t).c``). PostgreSQL reads a column of that name first;
    where nothing says whether there is one, it is taken for the row: refused, never nulls."""
    around = list(relations_around(col))
    row = next((r for r in around if relation_name(r) == folded_identifier(col.this)), None)
    of = {} if row is None else _drifted_of(row, columns)
    if not of or _names_an_output(col):
        return None

    def columns_of(table: exp.Table) -> frozenset[str] | None:
        return registered.get((table.db.lower(), table.name.lower()))

    if any(relation_gives(r, col, columns_of, any_case=True) for r in around):
        return None
    at: exp.Expr = col
    while isinstance(at.parent, exp.Paren):
        at = at.parent
    if isinstance(at.parent, exp.Dot) and at.arg_key == "this" and not at.parent.is_star:
        return of.get(at.parent.expression.name.lower())
    return next(iter(of.values()))


__all__ = ["Drifted", "DriftedColumns", "drifted", "refuse_drifted_reads"]
