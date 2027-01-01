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

from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

import sqlglot.expressions as exp
from sqlglot.errors import ParseError
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.schema import MappingSchema

from provisa.core.computed_columns import check, parsed
from provisa.transpiler.node_names import pg_type_name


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


def served_with(table: Mapping[str, Any], served: Collection[str]) -> set[str]:
    """The computed columns of ``table`` a role served the stored columns ``served`` is served:
    each whose expression reads those alone."""
    computed = table.get("computed_columns")
    if not computed:
        return set()
    stored = [c["column_name"] for c in table["columns"]]
    return {
        name
        for name, expression in expanded(table["table_name"], computed, stored)
        if set(inputs(expression)) <= set(served)
    }


def made_from(table_name: str, computed: Sequence[Mapping[str, Any]]) -> dict[str, set[str]]:
    """Each of ``computed`` of table ``table_name``, by name, with every other of them its value is
    computed from, at any depth."""
    named = {
        c["name"]: {
            column.name
            for column in parsed(table_name, c["name"], c["expression"]).find_all(exp.Column)
        }
        for c in computed
    }
    out: dict[str, set[str]] = {}
    for name in named:
        reached: set[str] = set()
        ahead = [name]
        while ahead:
            found = {n for n in named[ahead.pop()] if n in named} - reached
            reached |= found
            ahead += found
        out[name] = reached
    return out


def type_of(expression: exp.Expr, types: Mapping[str, str | None]) -> str | None:
    """The type of ``expression`` (an expansion), as PostgreSQL names it, from its inputs' types
    (``types``: each column of the table to its registered type); None where they do not tell it."""
    known: dict[str, Any] = {}
    for name in inputs(expression):
        registered = types[name]
        if registered is None:
            continue
        try:
            known[name] = exp.DataType.build(registered, dialect="postgres")
        except ParseError:
            continue  # a source's own type PostgreSQL has none of tells nothing here
    read = expression.copy().transform(
        lambda n: exp.column(n.name, table="t", quoted=True) if isinstance(n, exp.Column) else n
    )
    schema = MappingSchema(dialect="postgres", normalize=False)  # by exact name
    schema.add_table(
        exp.table_("t", quoted=True),
        known,
        dialect="postgres",
    )
    [value] = annotate_types(
        exp.select(read).from_(exp.table_("t", quoted=True)), schema=schema, dialect="postgres"
    ).selects
    kind = value.type
    if kind is None or kind.is_type(exp.DType.UNKNOWN, exp.DType.NULL):
        return None
    return pg_type_name(kind, sized=True)


def types_of(
    table_name: str, computed: Sequence[Mapping[str, str]], columns: Sequence[Mapping[str, Any]]
) -> dict[str, str | None]:
    """The type of each of ``computed``'s values (:func:`type_of`), by its name; ``columns``: the
    table's, each with ``column_name`` and ``data_type``."""
    if not computed:
        return {}
    types = {c["column_name"]: c["data_type"] for c in columns}
    return {
        name: type_of(tree, types) for name, tree in expanded(table_name, computed, list(types))
    }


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
