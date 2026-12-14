# Copyright (c) 2026 Kenneth Stott
# Canary: 5b2e9c47-1d3a-4f86-9e0b-7c4a2d81f635
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A registered table's computed columns (REQ-2378): each a scalar SQL (PostgreSQL) expression
over that row's own columns, which may name another computed column of the same table.

Checked when the table is saved, on the parsed tree (REQ-913): an aggregate, a window function, a
subquery, a column of another table, a name that is no column of the table, and a reference cycle
among the computed columns are each refused by name, with the part that offends."""

# Requirements: REQ-2378, REQ-913

from __future__ import annotations

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import ParseError

from provisa.core.domain_policy import refuse_reserved_names_of

_SCALAR = "a computed column is a scalar expression over the row's own columns"


def parsed(table_name: str, name: str, expression: str) -> exp.Expr:
    """The expression of computed column ``name`` as a tree; refused when it does not parse."""
    try:
        tree = sqlglot.parse_one(expression, read="postgres")
    except ParseError as exc:
        raise ValueError(
            f"table {table_name!r}: computed column {name!r} is not a SQL expression: {exc}"
        ) from exc
    if tree is None:
        raise ValueError(f"table {table_name!r}: computed column {name!r} has no expression")
    refuse_reserved_names_of(tree, "Computed column")  # REQ-266
    return tree


def _refuse(table_name: str, name: str, what: str) -> ValueError:
    return ValueError(f"table {table_name!r}: computed column {name!r} {what}; {_SCALAR}")


def _scalar_refusal(table_name: str, name: str, tree: exp.Expr) -> ValueError | None:
    query = tree if isinstance(tree, exp.Query) else tree.find(exp.Query, exp.Exists)
    if query is not None:
        return _refuse(table_name, name, f"holds a subquery: {query.sql(dialect='postgres')}")
    window = tree.find(exp.Window)
    if window is not None:
        return _refuse(
            table_name, name, f"uses a window function: {window.sql(dialect='postgres')}"
        )
    aggregate = tree.find(exp.AggFunc)
    if aggregate is not None:
        return _refuse(table_name, name, f"uses an aggregate: {aggregate.sql(dialect='postgres')}")
    return None


def _references(
    table_name: str, name: str, tree: exp.Expr, physical: set[str], computed: set[str]
) -> set[str]:
    """The computed columns ``tree`` names; refused for another table's column or an unknown
    name."""
    named: set[str] = set()
    unknown: list[str] = []
    for column in tree.find_all(exp.Column):
        if column.table and column.table != table_name:
            raise _refuse(
                table_name,
                name,
                f"references another table, {column.table}: {column.sql(dialect='postgres')}",
            )
        if column.name in computed:
            named.add(column.name)
        elif column.name not in physical:
            unknown.append(column.name)
    if unknown:
        raise ValueError(
            f"table {table_name!r}: computed column {name!r} names "
            f"{', '.join(sorted(set(unknown)))}, not columns of the table"
        )
    return named


def _cycle(edges: dict[str, set[str]]) -> list[str] | None:
    """A reference cycle among ``edges`` (each computed column to the computed columns it names),
    as the path that closes it, or None."""
    done: set[str] = set()

    def visit(node: str, path: list[str]) -> list[str] | None:
        if node in path:
            return path[path.index(node) :] + [node]
        if node in done:
            return None
        for nxt in sorted(edges[node]):
            found = visit(nxt, path + [node])
            if found is not None:
                return found
        done.add(node)
        return None

    for start in sorted(edges):
        found = visit(start, [])
        if found is not None:
            return found
    return None


def check(table_name: str, computed: list[tuple[str, str]], columns: list[str]) -> None:
    """Refuse, by name, computed columns ``computed`` ((name, expression) pairs) of table
    ``table_name`` that are not scalar expressions over its ``columns`` and each other, acyclic."""
    physical = set(columns)
    names = [name for name, _ in computed]
    for name in names:
        if name in physical:
            raise ValueError(
                f"table {table_name!r}: computed column {name!r} has the name of a column of the "
                "table"
            )
        if names.count(name) > 1:
            raise ValueError(f"table {table_name!r}: two computed columns are named {name!r}")
    edges: dict[str, set[str]] = {}
    for name, expression in computed:
        tree = parsed(table_name, name, expression)
        refusal = _scalar_refusal(table_name, name, tree)
        if refusal is not None:
            raise refusal
        edges[name] = _references(table_name, name, tree, physical, set(names))
    cycle = _cycle(edges)
    if cycle is not None:
        raise ValueError(
            f"table {table_name!r}: computed columns {' -> '.join(cycle)} form a reference cycle"
        )
