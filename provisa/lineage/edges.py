# Copyright (c) 2026 Kenneth Stott
# Canary: 3006a5bb-3781-4c61-8688-e36a3f888aac
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The column lineage edges a model build writes (REQ-2129).

Each edge joins a column a view (or a statement command) reads to a column it produces, and names
that view (or command). They are folded from the same per-view sub-DAGs the federation graph is the
union of (provisa.lineage.merge.federation_subdags): a view's internal steps -- a CTE, a subquery --
are walked through, so the edge joins the view's input column to its output column and a chain of
views is never cut at a step that is not a registered relation.
"""

from __future__ import annotations

from dataclasses import dataclass

from provisa.lineage.graph import Edge, LineageGraph

VIEW = "view"
COMMAND = "command"


@dataclass(frozen=True)
class FoldedEdge:
    source_relation: str
    source_column: str
    target_relation: str
    target_column: str
    via: str  # the deriving view's relation, or the writing command's name
    via_kind: str  # VIEW or COMMAND
    # REQ-2174 (amended 2026-12-17, VIEWS IN GRAPHS): the output is this one input passed through
    # unchanged -- every step a bare column reference, and no other input, literal or call -- so
    # the view is not where the value originates.
    passthrough: bool = False


def _identity(edge: Edge) -> bool:
    """Whether ``edge`` carries its source unchanged: a bare column reference (or a step with no
    expression of its own, a relation's column read through)."""
    return all(op.kind == "identity" for op in edge.ops)


def fold(graph: LineageGraph, via: str, via_kind: str) -> set[FoldedEdge]:
    """Every (input column, output column) pair of one view's or command's graph: each output
    joined to each column it is computed from that nothing in the graph computes, marked as a
    pass-through when the output is that one column unchanged."""
    upstream: dict[str, list[Edge]] = {}
    for edge in graph.edges:
        upstream.setdefault(edge.target, []).append(edge)
    out: set[FoldedEdge] = set()
    for output in graph.outputs:
        target = graph.nodes[output]
        # Outputs are keyed <relation>.<column> before a graph is folded (qualify_outputs).
        assert target.relation is not None, output
        seen: set[str] = set()
        stack = list(upstream.get(output, []))
        unchanged = True
        computed = False  # a literal or a call read on the way: no input to name, a value made
        inputs: set[tuple[str, str]] = set()
        while stack:
            edge = stack.pop()
            unchanged = unchanged and _identity(edge)
            node_id = edge.source
            if node_id in seen:
                continue
            seen.add(node_id)
            above = upstream.get(node_id)
            if above:
                stack.extend(above)
                continue
            node = graph.nodes[node_id]
            # A literal or a function call reads no column: there is no input to name.
            if node.relation is None or node.kind == "command":
                computed = True
                continue
            inputs.add((node.relation, node.column))
        passthrough = unchanged and not computed and len(inputs) == 1
        for relation, column in inputs:
            out.add(
                FoldedEdge(
                    relation, column, target.relation, target.column, via, via_kind, passthrough
                )
            )
    return out


def folded_edges(
    view_graphs: list[tuple[str, LineageGraph]],
    command_graphs: list[tuple[str, LineageGraph]],
) -> set[FoldedEdge]:
    """The whole model's edges: every view's, then every statement command's write."""
    edges: set[FoldedEdge] = set()
    for relation, graph in view_graphs:
        edges |= fold(graph, relation, VIEW)
    for name, graph in command_graphs:
        edges |= fold(graph, name, COMMAND)
    return edges
