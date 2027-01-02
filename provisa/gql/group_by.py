# Copyright (c) 2026 Kenneth Stott
# Canary: 8f4b2e1a-5c3d-4a9b-7e6f-2d1c8b5a3e7f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""GroupByMixin — implicit GROUP BY for aggregating RETURN/WITH clauses.

Mixed into _Translator; relies on _parse_expr and _has_aggregate.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlglot.expressions as exp

from provisa.compiler.walk_checks import is_key
from provisa.gql import node_keys
from provisa.gql.ir import ReturnClause, ReturnItem
from provisa.gql.expr_ast import CypherExpr, FunctionCall, MapLiteral, Variable, walk
from provisa.gql.label_map import NodeMapping

# Requirements: REQ-347


AGGREGATES = frozenset(
    {"count", "sum", "avg", "min", "max", "collect", "stdev", "stdevp", "percentilecont",
     "percentiledisc", "group_concat"}
)  # fmt: skip


def _has_aggregate(expr: CypherExpr) -> bool:
    """Whether ``expr`` calls an aggregate anywhere in it."""
    return any(
        isinstance(node, FunctionCall) and node.name.lower() in AGGREGATES for node in walk(expr)
    )


def _group_keys(expr: CypherExpr) -> list[CypherExpr]:
    """The keys an item that aggregates nothing groups by: a map literal groups by its values
    (the same groups as by the map, and each value is then a key an ORDER BY can read)."""
    if isinstance(expr, MapLiteral):
        return [key for _name, value in expr.entries for key in _group_keys(value)]
    return [expr]


def _columns_read(value: exp.Expression) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Each column ``value`` is built from, once; ``value`` itself where it reads rows of its own
    (a subquery), whose columns are not this statement's."""
    if value.find(exp.Subquery, exp.Select, exp.Lambda) is not None:
        return [value]
    return list(dict.fromkeys(c.copy() for c in value.find_all(exp.Column)))


def _is_literal(key: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``key`` is written as a constant: 1, -1, 'x', true, null."""
    while isinstance(key, (exp.Paren, exp.Neg)):
        key = key.this
    return isinstance(key, (exp.Literal, exp.Boolean, exp.Null))


def _grouping(keys: list[exp.Expression]) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``keys`` as a GROUP BY names them, each once. A literal tells no two rows apart, and in a
    GROUP BY an engine reads a number as a position of the select list and PostgreSQL refuses any
    other: it is left out, and where nothing else is left the rows are one group, or none where
    there are no rows, by a constant that is an expression. A key read as its real value
    (walk_checks.as_key) is another key than the column read as the role's mask gives it."""
    told = [k for k in keys if not _is_literal(k)]
    once = {(k, isinstance(k, exp.Column) and is_key(k)): k for k in told}
    return list(once.values()) or [exp.cast(exp.Literal.number(1), "INT")]


class GroupByMixin:  # REQ-653
    """Mixin for _Translator: builds implicit GROUP BY for aggregating queries."""

    _all_rels_name: str
    _union_columns: dict[str, list[str]]

    def _parse_expr(self, expr: CypherExpr) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        raise NotImplementedError

    def _value_column(self, var: str, table: str | None = None) -> exp.Column:
        raise NotImplementedError

    def _edge_properties(self, var: str, table: str | None = None) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        raise NotImplementedError

    def _edge_type(self, var: str, table: str | None = None) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        raise NotImplementedError

    def _group_by_expr_for_item(self, expr: CypherExpr) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Match `_build_with_select_items`'s shape for a bare node/rel variable: the SELECT list
        expands it to `alias.*`, so GROUP BY must group by the same `alias.*`, not a bare column
        named after the Cypher variable — else the two column sets disagree at the engine."""
        var_table = getattr(self, "_var_table", {})
        unwound = getattr(self, "_unwind_aliases", set())
        # A value a WITH carries (``min(length(p)) AS len``) is in the var table with no mapping:
        # the SELECT list reads it as its column, so it is grouped by that column, never a star.
        if (
            isinstance(expr, Variable)
            and expr.name in var_table
            and (
                var_table[expr.name][1] is not None
                or expr.name in getattr(self, "_union_columns", {})
            )
            and not (var_table[expr.name][1] is None and var_table[expr.name][0] in unwound)
        ):
            return exp.Column(
                this=exp.Star(),
                table=exp.Identifier(this=expr.name),
            )
        return self._parse_expr(expr)

    def _group_by_exprs_for_item(
        self, expr: CypherExpr, carried: bool = False
    ) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The keys an item groups by: a node or an edge a union of every relationship carries is
        its value column, an edge's own properties beside it, as the WITH carries them.
        ``carried``: the item is a WITH's."""
        is_union_value = getattr(self, "_is_union_value", None)
        if isinstance(expr, Variable) and is_union_value is not None and is_union_value(expr.name):
            var_table = getattr(self, "_var_table", {})
            held_in = (
                var_table[expr.name][0]
                if expr.name in getattr(self, "_cte_sources", set())
                else getattr(self, "_all_rels_var_alias", {}).get(expr.name, self._all_rels_name)
            )
            keys: list[exp.Expression] = [self._value_column(expr.name, held_in)]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            if expr.name in getattr(self, "_all_rels_rel_vars", set()):
                keys.append(self._edge_properties(expr.name, held_in))
                keys.append(self._edge_type(expr.name, held_in))
            return keys
        if isinstance(expr, Variable) and not self._is_term(expr):
            of_graph = self._grouped_graph_value(expr.name, carried)
            if of_graph is not None:
                return of_graph
        held = (
            getattr(self, "_var_table", {}).get(expr.name) if isinstance(expr, Variable) else None
        )
        if held is not None and isinstance(held[1], NodeMapping) and not self._is_term(expr):
            # A node's row: the columns the statement reads of it, each one the role may read.
            return [*self._row_columns(*held)]
        if (
            isinstance(expr, Variable)
            and held is not None
            and held[1] is None
            and expr.name in self._union_columns
        ):
            return [*self._union_row_columns(expr.name)]
        return [self._group_by_expr_for_item(expr)]

    def _build_group_by(self, return_clause: ReturnClause) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__  # REQ-347
        if return_clause.group_by is not None:
            # REQ-2135: the keys the statement names.
            return [self._parse_expr(key) for key in return_clause.group_by]
        items = return_clause.items
        grouped = [i.expression for i in items if not _has_aggregate(i.expression)]
        if not grouped or len(grouped) == len(items):
            return []
        return _grouping(
            [
                group_key
                for expr in grouped
                for key in _group_keys(expr)
                for group_key in self._group_by_exprs_for_item(key)
            ]
        )

    def _build_group_by_for_with(self, items: list[ReturnItem]) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__  # REQ-347
        aggregated = sum(_has_aggregate(item.expression) for item in items)
        if aggregated in (0, len(items)):
            return []
        # A node the WITH carries beside another goes on as its columns (_carried_columns), not
        # its row: it groups by those same columns, as a star is no grouping key.
        split = self._carried_columns(items)
        var_table = getattr(self, "_var_table", {})
        keys: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        for item in items:
            expr = item.expression
            if _has_aggregate(expr):
                continue
            if isinstance(expr, Variable) and (item.alias or expr.name) in split:
                held_in = var_table[expr.name][0]
                keys.extend(
                    node_keys.held(held_in, var_table[expr.name][1], c)
                    for c in split[item.alias or expr.name]
                )
                continue
            walked = self._walked_columns(expr.name) if isinstance(expr, Variable) else None
            if walked is not None:
                keys.extend(walked)
                continue
            for key in _group_keys(expr):
                keys.extend(self._group_by_exprs_for_item(key, carried=True))
        return _grouping(keys)

    def _grouped_graph_value(self, name: str, carried: bool) -> list[exp.Expression] | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        raise NotImplementedError

    if TYPE_CHECKING:

        def _walked_columns(self, var: str) -> list[exp.Column] | None: ...  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _is_term(self, expr: CypherExpr) -> bool:
        raise NotImplementedError

    def _row_columns(self, held_in: str, nm: NodeMapping) -> list[exp.Column]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        raise NotImplementedError

    def _union_row_columns(self, name: str) -> list[exp.Column]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        raise NotImplementedError

    def _carried_columns(self, items: list[ReturnItem]) -> dict[str, list[str]]:
        raise NotImplementedError
