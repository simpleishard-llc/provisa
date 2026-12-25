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

import sqlglot.expressions as exp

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


class GroupByMixin:  # REQ-653
    """Mixin for _Translator: builds implicit GROUP BY for aggregating queries."""

    _all_rels_name: str

    def _parse_expr(self, expr: CypherExpr) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
        raise NotImplementedError

    def _edge_properties(self, var: str, table: str | None = None) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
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

    def _group_by_exprs_for_item(self, expr: CypherExpr) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The keys an item groups by: a node or an edge a union of every relationship carries is
        its value column, an edge's own properties beside it, as the WITH carries them."""
        is_union_value = getattr(self, "_is_union_value", None)
        if isinstance(expr, Variable) and is_union_value is not None and is_union_value(expr.name):
            var_table = getattr(self, "_var_table", {})
            held_in = (
                var_table[expr.name][0]
                if expr.name in getattr(self, "_cte_sources", set())
                else getattr(self, "_all_rels_var_alias", {}).get(expr.name, self._all_rels_name)
            )
            keys: list[exp.Expression] = [exp.column(expr.name, table=held_in)]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            if expr.name in getattr(self, "_all_rels_rel_vars", set()):
                keys.append(self._edge_properties(expr.name, held_in))
            return keys
        held = (
            getattr(self, "_var_table", {}).get(expr.name) if isinstance(expr, Variable) else None
        )
        if held is not None and isinstance(held[1], NodeMapping) and not self._is_term(expr):
            # A node's row: the columns the statement reads of it, each one the role may read.
            return [*self._row_columns(*held)]
        return [self._group_by_expr_for_item(expr)]

    def _build_group_by(self, return_clause: ReturnClause) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__  # REQ-347
        if return_clause.group_by is not None:
            # REQ-2135: the keys the statement names.
            return [self._parse_expr(key) for key in return_clause.group_by]
        items = return_clause.items
        if not any(_has_aggregate(item.expression) for item in items):
            return []
        return [
            group_key
            for item in items
            if not _has_aggregate(item.expression)
            for key in _group_keys(item.expression)
            for group_key in self._group_by_exprs_for_item(key)
        ]

    def _build_group_by_for_with(self, items: list[ReturnItem]) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__  # REQ-347
        if not any(_has_aggregate(item.expression) for item in items):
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
                    exp.column(c, table=held_in, quoted=True)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                    for c in split[item.alias or expr.name]
                )
                continue
            for key in _group_keys(expr):
                keys.extend(self._group_by_exprs_for_item(key))
        return keys

    def _is_term(self, expr: CypherExpr) -> bool:
        raise NotImplementedError

    def _row_columns(self, held_in: str, nm: NodeMapping) -> list[exp.Column]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        raise NotImplementedError

    def _carried_columns(self, items: list[ReturnItem]) -> dict[str, list[str]]:
        raise NotImplementedError
