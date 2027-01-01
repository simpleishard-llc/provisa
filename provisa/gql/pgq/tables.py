# Copyright (c) 2026 Kenneth Stott
# Canary: 7e2b9d40-16cf-4d3a-8a71-c05f94e62515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The tables and columns a property graph's declaration may name (REQ-2515): those of one model, a
role's or the whole, by the names SQL serves them under."""

# Requirements: REQ-2515

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp
from sqlglot.optimizer.annotate_types import annotate_types

from provisa.compiler.cte_utils import registered_spelling
from provisa.compiler.names_table import context_names
from provisa.compiler.ontology_classes import is_class_table_id
from provisa.gql.label_map import (
    NodeMapping,
    _build_node_mappings,  # pyright: ignore[reportPrivateUsage]  # a junction is no node of the model's graph, and may be one of a declared one
    _build_target_pk,  # pyright: ignore[reportPrivateUsage]
)
from provisa.gql.translator_union import _spelled  # pyright: ignore[reportPrivateUsage]
from provisa.transpiler.node_names import pg_type_name

if TYPE_CHECKING:
    from provisa.compiler.sql_types import CompilationContext


class ModelTables:
    """The tables of the model ``ctx`` that have rows of their own and a column it serves, each as
    the node the graph languages read it as. ``registry``: every registered table's row."""

    def __init__(self, ctx: CompilationContext, registry: Iterable[dict[str, Any]]) -> None:
        self.ctx = ctx
        nodes: dict[str, NodeMapping] = {}
        _build_node_mappings(ctx, _build_target_pk(ctx), nodes, {}, {}, list(registry))
        names = context_names(ctx)
        self._by_address = {
            names.sql_address(nm.table_id): nm
            for nm in nodes.values()
            if nm.properties and not nm.parameterized and not is_class_table_id(nm.table_id)
        }

    def address(self, table: exp.Table) -> list[tuple[str, str]]:
        """The SQL schema and name of each table ``table`` may mean: several only for a name
        written without its schema."""
        schema = table.args.get("db")
        return [
            (held, name)
            for held, name in self._by_address
            if registered_spelling(table.this, (name,)) is not None
            and (schema is None or registered_spelling(schema, (held,)) is not None)
        ]

    def at(self, address: tuple[str, str]) -> NodeMapping:
        return self._by_address[address]

    def find(self, table: exp.Table) -> NodeMapping | None:
        """The one table a stored declaration's ``table`` names."""
        found = self.address(table)
        return self._by_address[found[0]] if len(found) == 1 else None


def column_of(nm: NodeMapping, name: exp.Expr) -> str | None:
    """The SQL name of the column ``name`` of ``nm``; None where the model serves none."""
    return registered_spelling(name, set(nm.properties.values()))


def property_of(nm: NodeMapping, column: str) -> str:
    """The property the graph keeps the SQL column ``column`` of ``nm`` as."""
    return next(prop for prop, sql in nm.properties.items() if sql == column)


def stored(nm: NodeMapping, column: str) -> str:
    """The name the SQL column ``column`` of ``nm`` is stored under."""
    return nm.physical_properties[property_of(nm, column)]


def type_of(nm: NodeMapping, value: exp.Expr) -> str | None:
    """The type a property's ``value``, over SQL columns of ``nm``, has: its column's as registered,
    an expression's as its parts give it; None where they do not say."""
    types = dict(nm.property_types)
    if isinstance(value, exp.Column):
        return types.get(property_of(nm, value.name))

    def typed(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.Column):
            return node
        kind = types.get(property_of(nm, node.name))
        if kind is None:
            return node
        to = exp.DataType.build(_spelled(kind), dialect="postgres", udt=True)
        return exp.Cast(this=exp.null(), to=to)

    said = annotate_types(value.transform(typed), dialect="postgres").type
    if said is None or said.this in (exp.DataType.Type.UNKNOWN, exp.DataType.Type.NULL):
        return None
    if said.this == exp.DataType.Type.USERDEFINED and said.args.get("kind") is None:
        return None  # two types met, one of them the database's own: which one they are is not said
    return pg_type_name(said, sized=True)
