# Copyright (c) 2026 Kenneth Stott
# Canary: d2e467cf-90a5-4ea4-b215-c7fe5c53c9a0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A registered table's computed columns as the compiler expands them (REQ-2378).

Each computed column is read as its expression over the table's own columns, a tree (REQ-913):
a computed column it names is expanded in it, so what governance projects reads the table's
columns alone. Governance projects it in the table's governed relation (compiler/stage2), each
input read as the role reads it, so every clause of the statement -- select list, filter, order,
grouping, join -- reads it by its name like any column of the relation."""

# Requirements: REQ-2378, REQ-913

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

import sqlglot.expressions as exp

from provisa.core.computed_columns import check, parsed


def expanded(
    table_name: str, computed: Sequence[Mapping[str, str]], columns: Sequence[str]
) -> list[tuple[str, exp.Expr]]:
    """Each of ``computed`` (``{name, expression}``, in their order) of table ``table_name`` as its
    expression over ``columns`` alone: every computed column it names expanded, parenthesised.
    Refused, by name, as a save refuses it (core.computed_columns.check)."""
    pairs = [(c["name"], c["expression"]) for c in computed]
    check(table_name, pairs, list(columns))
    trees = {name: parsed(table_name, name, expression) for name, expression in pairs}
    done: dict[str, exp.Expr] = {}

    def expand(name: str) -> exp.Expr:
        held = done.get(name)
        if held is not None:
            return held

        def put(node: exp.Expr) -> exp.Expr:
            if not isinstance(node, exp.Column):
                return node
            if node.name in trees:
                return exp.Paren(this=expand(node.name).copy())
            # A column of the table, by its name alone: the relation it is read from is the one
            # governance projects it in.
            return exp.column(node.name, quoted=True)

        done[name] = trees[name].copy().transform(put)
        return done[name]

    return [(name, expand(name)) for name, _ in pairs]


def inputs(expression: exp.Expr) -> list[str]:
    """The columns of the table ``expression`` (an expansion) reads, in the order it names them."""
    seen: list[str] = []
    for column in expression.find_all(exp.Column):
        if column.name not in seen:
            seen.append(column.name)
    return seen


def projected(expression: exp.Expr, value_of: Callable[[str], exp.Expr | None]) -> exp.Expr | None:
    """``expression`` (an expansion) with each column replaced by ``value_of`` it -- the value the
    role reads of it; None when ``value_of`` gives none for one of them (it is not served)."""
    values: dict[str, exp.Expr] = {}
    for name in inputs(expression):
        value = value_of(name)
        if value is None:
            return None
        values[name] = value

    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column):
            return values[node.name].copy()
        return node

    return expression.copy().transform(put)
