# Copyright (c) 2026 Kenneth Stott
# Canary: 12a1efbc-0908-43d7-96c4-a2744dacfca2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2378 (amended 2026-12-17, LINEAGE): a computed column is a lineage hop of its own.

Each computed column of a registered table is a node on its table, with an edge from each column
its expression reads (on the same table, or the computed column it builds on), the edge carrying
the expression. A statement reading a computed column traces through that hop to the physical
columns.
"""

# Requirements: REQ-2378

from __future__ import annotations

from provisa.api.admin.lineage_router import statement_graph
from provisa.lineage.computed import (
    COMPUTED,
    ComputedTable,
    computed_graph,
    readable_computed,
    with_computed_columns,
)
from provisa.lineage.graph import LineageGraph, Node, TransformOp
from provisa.lineage.merge import MergedGraph

FULL_NAME = "concat(first_name, ' ', last_name)"
GREETING = "'Hello ' || full_name"

PEOPLE = ComputedTable(
    relation="crm.people",
    columns={"id": "id", "first_name": "first_name", "last_name": "last_name"},
    computed=(("full_name", FULL_NAME),),
)


def _edges_into(graph: LineageGraph, target: str) -> dict[str, tuple[str, tuple]]:
    return {e.source: (e.transform, e.ops) for e in graph.edges if e.target == target}


def _upstream(graph: LineageGraph, start: str) -> set[str]:
    up: dict[str, list[str]] = {}
    for e in graph.edges:
        up.setdefault(e.target, []).append(e.source)
    seen: set[str] = set()
    stack = [start]
    while stack:
        for parent in up.get(stack.pop(), []):
            if parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return seen


def test_a_computed_column_is_a_node_on_its_table_with_an_edge_from_each_input():
    graph = computed_graph([PEOPLE])
    node = graph.nodes["crm.people.full_name"]
    assert (node.relation, node.column, node.kind) == ("crm.people", "full_name", "derived")
    hop = (TransformOp(FULL_NAME, COMPUTED),)
    assert _edges_into(graph, "crm.people.full_name") == {
        "crm.people.first_name": (FULL_NAME, hop),
        "crm.people.last_name": (FULL_NAME, hop),
    }
    for source in ("crm.people.first_name", "crm.people.last_name"):
        assert graph.nodes[source].kind == "source"
        assert graph.nodes[source].relation == "crm.people"
    # A column the expression does not read has no edge and no node.
    assert "crm.people.id" not in graph.nodes


def test_a_computed_column_built_on_another_reads_that_computed_column():
    table = ComputedTable(
        relation="crm.people",
        columns=PEOPLE.columns,
        computed=(("full_name", FULL_NAME), ("greeting", GREETING)),
    )
    graph = computed_graph([table])
    assert _edges_into(graph, "crm.people.greeting") == {
        "crm.people.full_name": (GREETING, (TransformOp(GREETING, COMPUTED),)),
    }
    assert _upstream(graph, "crm.people.greeting") == {
        "crm.people.full_name",
        "crm.people.first_name",
        "crm.people.last_name",
    }


def test_an_input_is_the_node_of_the_column_by_its_sql_name():
    table = ComputedTable(
        relation="crm.people",
        columns={"FirstName": "first_name", "LastName": "surname"},
        computed=(("full_name", 'concat("FirstName", \' \', "LastName")'),),
    )
    graph = computed_graph([table])
    assert set(_edges_into(graph, "crm.people.full_name")) == {
        "crm.people.first_name",
        "crm.people.surname",
    }


def test_a_statement_reading_a_computed_column_traces_through_the_hop():
    graph = statement_graph(
        "SELECT full_name FROM crm.people",
        {},
        relations=["crm.people"],
        computed=[PEOPLE],
    )
    assert graph.outputs == ["full_name"]
    assert _upstream(graph, "full_name") == {
        "crm.people.full_name",
        "crm.people.first_name",
        "crm.people.last_name",
    }
    assert graph.nodes["crm.people.full_name"].kind == "derived"
    hop = _edges_into(graph, "crm.people.full_name")
    assert {source: transform for source, (transform, _ops) in hop.items()} == {
        "crm.people.first_name": FULL_NAME,
        "crm.people.last_name": FULL_NAME,
    }


def test_a_statement_not_reading_a_computed_column_has_no_hop():
    graph = statement_graph(
        "SELECT first_name FROM crm.people",
        {},
        relations=["crm.people"],
        computed=[PEOPLE],
    )
    assert "crm.people.full_name" not in graph.nodes


def test_the_federation_graph_carries_each_computed_column():
    base = LineageGraph()
    base.add_node(Node("crm.people.id", "id", "crm.people", "source"))
    merged = with_computed_columns(MergedGraph(graph=base), [PEOPLE])
    assert set(merged.graph.nodes) == {
        "crm.people.id",
        "crm.people.full_name",
        "crm.people.first_name",
        "crm.people.last_name",
    }
    assert set(_edges_into(merged.graph, "crm.people.full_name")) == {
        "crm.people.first_name",
        "crm.people.last_name",
    }
    # The graph handed in is not changed (the federation graph is cached).
    assert set(base.nodes) == {"crm.people.id"}


def test_a_computed_column_is_read_where_every_column_it_reads_is():
    table = ComputedTable(
        relation="crm.people",
        columns=PEOPLE.columns,
        computed=(("full_name", FULL_NAME), ("greeting", GREETING)),
    )
    both = {"crm.people.first_name", "crm.people.last_name"}
    assert readable_computed([table], both) == {"crm.people.full_name", "crm.people.greeting"}
    assert readable_computed([table], {"crm.people.first_name"}) == set()
