# Copyright (c) 2026 Kenneth Stott
# Canary: 83f6da1e-ff90-4a63-80ef-9779ccd012ee
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The governing rule (REQ-2176): a CREATE naming exactly one model table and no free label is
the governed write; any other makes an ephemeral node carrying every label, anchored in the first
ephemeral table it names, else the first free label's, else the session's default. Model and
domain names resolve first; a domain alone is sealed."""

# Requirements: REQ-2176, REQ-661, REQ-572

from __future__ import annotations

import pytest

from provisa.cypher.parser import CypherParseError
from provisa.ephemeral import pattern
from provisa.ephemeral.classify import classify_create, resolve
from provisa.ephemeral.store import Graph
from provisa.gql.label_map import CypherLabelMap, JunctionMapping, NodeMapping, RelationshipMapping

pytestmark = pytest.mark.unit


def _node(type_name: str, table_label: str, domain: str | None) -> NodeMapping:
    return NodeMapping(
        label=f"{domain}:{table_label}" if domain else table_label,
        type_name=type_name,
        domain_label=domain,
        table_label=table_label,
        table_id=1,
        source_id="s",
        id_column="id",
        pk_columns=["id"],
        catalog_name="c",
        schema_name="s",
        table_name=table_label.lower(),
        properties={"id": "id"},
    )


def _model() -> CypherLabelMap:
    nodes = {
        "Sales_Orders": _node("Sales_Orders", "Orders", "Sales"),
        "Sales_Customers": _node("Sales_Customers", "Customers", "Sales"),
        "Person": _node("Person", "Person", None),
    }
    pair = (("integer", "integer"),)
    via = JunctionMapping("c", "s", "knows", "knows", ("from_id",), ("to_id",), pair, pair)
    knows = RelationshipMapping("KNOWS", "Person", "Person", "id", "id", "knows", via=via)
    return CypherLabelMap(
        nodes=nodes,
        relationships={"KNOWS": knows},
        domains={"Sales": ["Sales_Orders", "Sales_Customers"]},
        nodes_by_table={
            "Orders": ["Sales_Orders"],
            "Customers": ["Sales_Customers"],
            "Person": ["Person"],
        },
        aliases={"KNOWS": [knows]},
    )


@pytest.mark.parametrize(
    ("labels", "models", "free"),
    [
        (["Person"], ("Person",), ()),
        (["Orders"], ("Sales_Orders",), ()),
        (["Sales", "Orders"], ("Sales_Orders",), ()),
        (["Sales", "Orders", "Temp"], ("Sales_Orders",), ("Temp",)),
        (["Person", "Temp"], ("Person",), ("Temp",)),
        (["Person", "Orders"], ("Person", "Sales_Orders"), ()),
        (["Sales", "Orders", "Person"], ("Sales_Orders", "Person"), ()),
        (["Temp", "Scratch"], (), ("Temp", "Scratch")),
        ([], (), ()),
    ],
)
def test_a_label_resolves_as_the_models_before_the_sessions(labels, models, free):
    resolved = resolve(labels, _model())
    assert (resolved.models, resolved.free) == (models, free)


@pytest.mark.parametrize("labels", [["Sales"], ["Sales", "Temp"]])
def test_a_domain_is_sealed(labels):
    with pytest.raises(CypherParseError, match="domains are sealed"):
        resolve(labels, _model())


def _classify(statement: str, graph: Graph | None = None):
    create = pattern.create_of(statement)
    assert create is not None
    return classify_create(create.pattern, create.bound, _model(), graph or Graph())


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE (:Person {id: 1})",
        "CREATE (:Sales:Orders {id: 1})",
        "MATCH (a:Person), (b:Person) CREATE (a)-[:KNOWS]->(b)",
    ],
)
def test_one_exact_model_target_is_the_governed_write(statement):
    assert _classify(statement).governed


@pytest.mark.parametrize(
    ("statement", "anchors"),
    [
        ("CREATE (:Temp {k: 1})", ["Temp"]),
        ("CREATE (:Person:Temp)", ["Temp"]),
        ("CREATE (:Person:Orders)", [None]),
        ("CREATE (:Sales:Orders:Person:Temp)", ["Temp"]),
        ("CREATE ()", [None]),
        ("CREATE (:Temp)-[:LINK]->(:Scratch)", ["Temp", "Scratch"]),
        ("MATCH (a:Person), (b:Person) CREATE (a)-[:LIKES]->(b)", []),
        ("UNWIND [1, 2] AS i CREATE (:N {i: i})", ["N"]),
    ],
)
def test_anything_else_is_ephemeral(statement, anchors):
    kind = _classify(statement)
    assert not kind.governed
    assert [c.anchor for c in kind.created] == anchors


def test_an_existing_ephemeral_table_anchors_before_a_new_free_label():
    graph = Graph(anchors={"Scratch": "cypher__anchor__Scratch"})
    assert [c.anchor for c in _classify("CREATE (:Temp:Scratch)", graph).created] == ["Scratch"]


def test_a_node_carries_every_label_given():
    [created] = _classify("CREATE (:Person:Temp:Other)").created
    assert created.labels.written == ("Person", "Temp", "Other")


def test_a_node_naming_two_model_tables_carries_both():
    # No single model row can be both, so the node is the session's (REQ-2176).
    [created] = _classify("CREATE (:Person:Orders)").created
    assert created.labels.keys == ("Person", "Sales_Orders")


@pytest.mark.parametrize(
    ("statement", "match"),
    [
        ("MATCH (a:Person) CREATE (a:Temp)", "already declared"),
    ],
)
def test_what_has_no_one_reading_is_refused_by_name(statement, match):
    with pytest.raises(CypherParseError, match=match):
        _classify(statement)


@pytest.mark.parametrize(
    ("statement", "nodes", "rels"),
    [
        ("CREATE (:Person {id: 1}), (:Temp)", [True, False], []),
        (
            "MATCH (a:Person), (b:Person) CREATE (a)-[:KNOWS]->(b), (a)-[:LIKES]->(b)",
            [],
            [True, False],
        ),
        ("CREATE (c:Person {id: 42}), (n:Note), (c)-[:ABOUT]->(n)", [True, False], [False]),
        ("CREATE (a:Person {id: 1}), (b:Temp), (a)-[:KNOWS]->(b)", [True, False], [False]),
    ],
)
def test_a_mixed_create_splits_each_part_to_its_own_path(statement, nodes, rels):
    # A node naming one model table is a governed row; a relationship is governed only when it
    # is the model's between governed ends; everything else is the session's (REQ-2176).
    kind = _classify(statement)
    assert not kind.governed
    assert [c.governed for c in kind.created] == nodes
    assert list(kind.rels_governed) == rels


_TEMP = Graph(labels={"Temp", "Star"}, tag_types={"Star": {"Person"}})


@pytest.mark.parametrize(
    "lead",
    [
        "MATCH (x:Temp), (p:Person)",
        "MATCH (x:Person:Temp) MATCH (p:Person)",
        "MATCH (y:Temp), (p:Person) WITH y AS x, p",
        "MATCH (x:Temp), (p:Person) WITH *",
    ],
)
@pytest.mark.parametrize("made", ["(x)-[:KNOWS]->(p)", "(x)<-[:KNOWS]-(p)"])
def test_a_model_type_with_a_matched_node_of_the_sessions_at_an_end_is_the_sessions(lead, made):
    kind = _classify(f"{lead} CREATE {made}", _TEMP)
    assert (kind.governed, kind.rels_governed) == (False, (False,))


@pytest.mark.parametrize(
    "lead",
    [
        # A tag may be a model row's; a label nothing made is no node's.
        "MATCH (x:Star), (p:Person)",
        "MATCH (x:Other), (p:Person)",
        "MATCH (x:Temp|Person), (p:Person)",
        "MATCH (x), (p:Person)",
    ],
)
def test_a_matched_node_that_may_be_a_model_row_leaves_a_model_type_to_the_row(lead):
    # REQ-665 (amended 2026-12-29): the two tables decide it, so the statement does not where it
    # leaves an end's table open.
    kind = _classify(f"{lead} CREATE (x)-[:KNOWS]->(p)", _TEMP)
    assert (kind.governed, kind.rels_governed) == (False, (None,))


def test_a_name_bound_anew_is_the_table_it_is_bound_to():
    lead = "MATCH (x:Temp) WITH 1 AS one MATCH (x:Person), (p:Person)"
    assert _classify(f"{lead} CREATE (x)-[:KNOWS]->(p)", _TEMP).governed


@pytest.mark.parametrize("made", ["(p)-[:KNOWS]->(o)", "(o)-[:KNOWS]->(p)", "(o)-[:KNOWS]->(x)"])
@pytest.mark.parametrize("order", ["Orders", "Sales:Orders", "Sales"])
def test_a_model_type_between_other_tables_is_the_sessions(made, order):
    # KNOWS is the model's from Person to Person alone: an order at either end is enough.
    kind = _classify(f"MATCH (p:Person), (o:{order}), (x) CREATE {made}")
    assert (kind.governed, kind.rels_governed) == (False, (False,))


def test_a_create_of_governed_rows_and_model_relationships_alone_is_the_governed_write():
    kind = _classify("CREATE (a:Person {id: 1}), (b:Person {id: 2}), (a)-[:KNOWS]->(b)")
    assert kind.governed
