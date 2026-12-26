# Copyright (c) 2026 Kenneth Stott
# Canary: 10aaa080-27c3-4e12-b3eb-9329ee13406f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a metric's panel links to (REQ-2259): the ids of the things the metric names, each narrowed
to what its reader is answered (REQ-1958). The browser follows these ids and never looks a name up.
"""

# Requirements: REQ-2259, REQ-1317, REQ-1319, REQ-1958

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from provisa.api.admin.types import (
    MetricDimensionType,
    MetricExpressionPartType,
    MetricViewType,
)
from provisa.compiler.metric_dimensions import columns_by_name, tables_by_name
from provisa.compiler.metric_expand import expression_references

if TYPE_CHECKING:
    from provisa.api.admin.catalog_scope import CatalogScope
    from provisa.api.admin.read_rights import DependentsReader


class MetricLinks:
    """The links of every metric in one answer, over the ``tables`` registry it is read with."""

    def __init__(
        self,
        scope: "CatalogScope",
        reader: "DependentsReader",
        tables: Sequence[Mapping[str, Any]],
        term_domains: Mapping[int, set[str]],
    ) -> None:
        self._scope = scope
        self._reader = reader
        self._tables = tables
        self._named = tables_by_name(tables)
        self._term_domains = term_domains
        self._holding = {t["domain_id"] for t in tables if scope.lists_table(t["id"])}

    def term_id(self, term_id: int | None) -> int | None:
        """The term's id, when the caller may read the term. One with no domains is unscoped
        (REQ-1591)."""
        if term_id is None or not self._reader.term(self._term_domains.get(term_id, set())):
            return None
        return term_id

    def fact_table_id(self, fact: str | None) -> int | None:
        table = None if fact is None else self._named.get(fact)
        if table is None or not self._scope.lists_table(table["id"]):
            return None
        return table["id"]

    def listed_domains(self, domains: Sequence[str]) -> list[str]:
        """Those of ``domains`` the caller is listed, by the domains list's own rule."""
        return [d for d in domains if self._scope.lists_domain(d, d in self._holding)]

    def expression_parts(self, name: str, expression: str) -> list[MetricExpressionPartType]:
        """The expression's text, whole and in order, cut where it names a table or a column the
        caller is answered."""
        parts: list[MetricExpressionPartType] = []
        at = 0
        for start, end, said_table, said_column in expression_references(name, expression):
            table = self._named.get(said_table)
            if table is None or not self._scope.lists_table(table["id"]):
                continue
            column = None
            if said_column is not None:
                column = columns_by_name(table).get(said_column.lower())
                if column is None or not self._scope.lists_column(table["id"], column):
                    continue
            if start > at:
                parts.append(MetricExpressionPartType(text=expression[at:start]))
            parts.append(
                MetricExpressionPartType(
                    text=expression[start:end], table_id=table["id"], column=column
                )
            )
            at = end
        if at < len(expression):
            parts.append(MetricExpressionPartType(text=expression[at:]))
        return parts

    def dimension_columns(self, dimensions: Sequence[str]) -> list[MetricDimensionType]:
        """``dimensions``, already narrowed to the caller (``served_dimensions``), each by its
        table and column: its last two parts, after a role-playing dimension's path."""
        out: list[MetricDimensionType] = []
        for name in dimensions:
            *path, table, column = name.split(".")
            out.append(
                MetricDimensionType(
                    name=name,
                    table_id=self._named[table]["id"],
                    table=table,
                    column=column,
                    path=path,
                )
            )
        return out

    def dependent_views(self, metric: str) -> list[MetricViewType]:
        """The views composed from ``metric`` (REQ-1318) that the caller is answered."""
        return [
            MetricViewType(table_id=t["id"], name=t["table_name"])
            for t in self._tables
            if t["view_metrics"]
            and metric in t["view_metrics"]["metrics"]
            and self._scope.lists_table(t["id"])
        ]
