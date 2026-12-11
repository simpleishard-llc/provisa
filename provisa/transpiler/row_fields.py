# Copyright (c) 2026 Kenneth Stott
# Canary: 354ff8da-f990-4245-bdaa-d692334710b9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An anonymous row's field names on DuckDB (REQ-1908, REQ-2171, amended 2026-12-11).

PostgreSQL names the fields of an anonymous record -- ``ROW(...)``, a parenthesized list of
values, or either cast to ``record`` -- f1, f2, ..., and so a composite value is written on every
JSON surface as the object of those names (``to_json(ROW(1, 'a'))`` is ``{"f1":1,"f2":"a"}``).
DuckDB's row names them element1, element2 (and ``record`` is no DuckDB type), so each such row
is written as ``struct_pack(f1 := ..., ...)``: where a to-JSON call reads it, and where it is a
value the statement answers (its outermost select list, directly or within a row or an array).
A row the statement only compares or passes to a function is left as it is written.
"""

# Requirements: REQ-1908, REQ-2171

from __future__ import annotations

import sqlglot.expressions as exp

from provisa.transpiler.node_names import pg_type_name


def _row(node: exp.Expr, *, tuples: bool) -> exp.Expr | None:
    """The anonymous row ``node`` is (``ROW(...)``, a parenthesized list where ``tuples``, or
    either cast to record), as the node to replace; None for any other value."""
    inner = node.this if isinstance(node, exp.Cast) else node
    cast = isinstance(node, exp.Cast) and pg_type_name(node.to, sized=True) == "record"
    if isinstance(node, exp.Cast) and not cast:
        return None
    if isinstance(inner, exp.Anonymous) and inner.name.lower() == "row" and inner.expressions:
        return inner
    if (tuples or cast) and isinstance(inner, exp.Tuple) and inner.expressions:
        return inner
    return None


def named_row(value: exp.Expr, *, tuples: bool = False) -> None:
    """``value``, in place, with each anonymous row in it named as PostgreSQL names its fields:
    the row itself, each row within it and each row an array of it holds."""
    node = value.unnest()
    if isinstance(node, exp.Array):
        for item in node.expressions:
            named_row(item, tuples=True)
        return
    row = _row(node, tuples=tuples)
    if row is None:
        return
    for field in row.expressions:
        named_row(field, tuples=True)  # a row within names its fields too
    node.replace(
        exp.Anonymous(
            this="struct_pack",
            expressions=[
                exp.PropertyEQ(this=exp.to_identifier(f"f{i}"), expression=field)
                for i, field in enumerate(list(row.expressions), 1)
            ],
        )
    )


def _answered_selects(tree: exp.Expr) -> list[exp.Select]:
    """The selects whose lists are the statement's answer: the statement, or each branch of its
    set operation."""
    if isinstance(tree, exp.Select):
        return [tree]
    if isinstance(tree, exp.SetOperation):
        return [*_answered_selects(tree.this), *_answered_selects(tree.expression)]
    if isinstance(tree, exp.Subquery):
        return _answered_selects(tree.this)
    return []


def answered_rows_named(tree: exp.Expr) -> exp.Expr:
    """``tree``, in place, with each anonymous row its outermost select list answers named."""
    for select in _answered_selects(tree):
        for item in select.expressions:
            named_row(item.this if isinstance(item, exp.Alias) else item, tuples=True)
    return tree
