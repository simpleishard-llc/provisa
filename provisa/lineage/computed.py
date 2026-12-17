# Copyright (c) 2026 Kenneth Stott
# Canary: 058ac13d-1cbb-403a-a767-e76a772d524e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A registered table's computed columns as lineage hops (REQ-2378, amended 2026-12-17).

Each computed column is a node on its table, with an edge from each column its expression reads:
a column of the same table, or the computed column it builds on. The edge carries the expression
as its transform, and its one op names it (``computed``), so the line between the physical
columns and the virtual one reads as the expression. A statement or the federation graph that
names a computed column reaches the physical columns through that hop, merged by node id."""

# Requirements: REQ-2378, REQ-913

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

import sqlglot.expressions as exp

from provisa.core.computed_columns import parsed
from provisa.lineage.graph import Edge, LineageGraph, Node, TransformOp
from provisa.lineage.merge import MergedGraph, merge_graphs

#: The operation on a computed column's edge; its name is the column's expression.
COMPUTED = "computed"


@dataclass(frozen=True)
class ComputedTable:
    """A registered table's computed columns, as lineage names them."""

    relation: str  # <domain>.<table>, the lineage node id prefix
    # Each column of the table by its stored name (the one an expression names), to the name its
    # lineage node carries (its SQL name: lineage.native.sql_column_name).
    columns: Mapping[str, str]
    computed: tuple[tuple[str, str], ...]  # (name, expression), in their order


def _reads(table: ComputedTable, name: str, expression: str) -> list[str]:
    """The node columns computed column ``name`` reads directly, in the order it names them."""
    computed = {c for c, _ in table.computed}
    tree = parsed(table.relation, name, expression)
    seen: list[str] = []
    for column in tree.find_all(exp.Column):
        read = column.name if column.name in computed else table.columns[column.name]
        if read not in seen:
            seen.append(read)
    return seen


def _hops(table: ComputedTable) -> dict[str, tuple[str, list[str]]]:
    """Each computed column of ``table`` to (its expression, the node columns it reads)."""
    return {name: (expr, _reads(table, name, expr)) for name, expr in table.computed}


def _add_hop(graph: LineageGraph, table: ComputedTable, name: str, expression: str, reads) -> None:
    target = f"{table.relation}.{name}"
    graph.add_node(Node(id=target, column=name, relation=table.relation, kind="derived"))
    op = (TransformOp(expression, COMPUTED),)
    for column in reads:
        source = f"{table.relation}.{column}"
        computed = column in {c for c, _ in table.computed}
        graph.add_node(
            Node(
                id=source,
                column=column,
                relation=table.relation,
                kind="derived" if computed else "source",
            )
        )
        graph.add_edge(Edge(source=source, target=target, transform=expression, ops=op))


def computed_graph(tables: Iterable[ComputedTable]) -> LineageGraph:
    """Every computed column of ``tables`` as its hop: the federation graph's share."""
    graph = LineageGraph()
    for table in tables:
        for name, (expression, reads) in _hops(table).items():
            _add_hop(graph, table, name, expression, reads)
    return graph


def with_computed_columns(merged: MergedGraph, tables: list[ComputedTable]) -> MergedGraph:
    """The federation graph ``merged`` with every computed column's hop stitched in. ``merged``
    is not changed: the federation build hands back its cached graph."""
    if not any(t.computed for t in tables):
        return merged
    return merge_graphs([merged.graph, computed_graph(tables)])


def with_computed_hops(graph: LineageGraph, tables: list[ComputedTable]) -> LineageGraph:
    """A statement's ``graph`` with the hop of each computed column it reads, and of each
    computed column those build on, so it traces through them to the physical columns."""
    hop = LineageGraph()
    for table in tables:
        hops = _hops(table)
        stack = [n for n in hops if f"{table.relation}.{n}" in graph.nodes]
        done: set[str] = set()
        while stack:
            name = stack.pop()
            if name in done:
                continue
            done.add(name)
            expression, reads = hops[name]
            _add_hop(hop, table, name, expression, reads)
            stack.extend(c for c in reads if c in hops)
    if not hop.nodes:
        return graph
    return merge_graphs([graph, hop]).graph


def _served(table: ComputedTable, readable: set[str]) -> set[str]:
    """The node ids of ``table``'s computed columns whose every input is in ``readable``."""
    hops = _hops(table)
    known: dict[str, bool] = {}

    def read(name: str) -> bool:
        if name not in known:
            known[name] = all(
                read(c) if c in hops else f"{table.relation}.{c}" in readable for c in hops[name][1]
            )
        return known[name]

    return {f"{table.relation}.{n}" for n in hops if read(n)}


def readable_computed(tables: Iterable[ComputedTable], readable: set[str]) -> set[str]:
    """The node ids of the computed columns of ``tables`` a caller reads: those every column they
    read (through the computed columns they build on) is in ``readable``. The compiler serves a
    computed column on the same rule (compiler.computed_expand.projected)."""
    out: set[str] = set()
    for table in tables:
        out |= _served(table, readable)
    return out
