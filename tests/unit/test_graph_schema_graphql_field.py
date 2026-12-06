# Copyright (c) 2026 Kenneth Stott
# Canary: 7b3e9d15-4c28-4a6f-91e0-c5d2a8f6b437
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2128: /data/graph-schema names each table's root query field in the acting role's GraphQL
schema, so a client (the data product graph reads the meta domain) queries a table by the field
the compiler gave it instead of re-deriving the name. A domain-prefixed model gets the prefixed
field; the meta domain's views are listed with theirs."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from provisa.compiler.introspect import ColumnMetadata
from provisa.core import domain_policy
from tests.unit.join_side_trees import side

ORDERS, PRODUCTS = 1, 2


def _table(tid: int, domain_id: str, name: str) -> dict:
    return {
        "id": tid,
        "domain_id": domain_id,
        "source_id": "pg",
        "schema_name": "public",
        "table_name": name,
        "columns": [{"column_name": "id", "visible_to": ["r"], "native_filter_type": None}],
        "write_ops": [],
        "write_returns_rows": True,
        "write_refused_forms": [],
    }


@pytest.fixture
def state(monkeypatch):
    import provisa.api.app as appmod
    from provisa.api.app_loaders import _build_and_register_schemas

    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    state = appmod.state
    for name in ("roles", "schemas", "contexts", "rls_contexts", "table_path_maps", "proto_files"):
        monkeypatch.setattr(state, name, {}, raising=False)
    monkeypatch.setattr(state, "graphql_remote_sources", {}, raising=False)
    monkeypatch.setattr(state, "source_types", {"pg": "postgresql"}, raising=False)
    monkeypatch.setattr(state, "source_catalogs", {"pg": "pg"}, raising=False)
    _build_and_register_schemas(
        roles=[
            {
                "id": "r",
                "description": "Test role.",
                "capabilities": ["usage"],
                "domain_access": ["*", "meta", "ontology", "ops"],
            }
        ],
        tables=[_table(ORDERS, "sales", "orders"), _table(PRODUCTS, "meta", "data_products")],
        relationships=[],
        col_types_converted={
            tid: [ColumnMetadata(column_name="id", data_type="integer", is_nullable=False)]
            for tid in (ORDERS, PRODUCTS)
        },
        naming_rules=[],
        domains=[{"id": "sales"}, {"id": "meta"}],
        domain_prefix=True,
        kafka_physical={},
        tracked_functions=[],
        tracked_webhooks=[],
        gql_object_cols={},
        rls_rules=[],
        metrics=[],
        withdrawn_tables=[],
        withdrawn_relationships=[],
    )
    return state


def _graph_schema(role: str) -> dict:
    import json

    from provisa.api.rest.cypher_router import graph_schema

    request = SimpleNamespace(state=SimpleNamespace(role=role))
    response = asyncio.run(graph_schema(request))  # type: ignore[arg-type]
    return json.loads(bytes(response.body))


def _root_fields(role: str) -> dict[str, dict]:
    return {r["table_name"]: r for r in _graph_schema(role)["root_fields"]}


def test_each_table_names_the_root_field_the_role_queries_it_by(state):
    roots = _root_fields("r")
    field_of = {info["table_id"]: field for field, info in state.table_path_maps["r"].items()}
    # Exactly the role's own root field -- domain-prefixed as this model names them (the prefix
    # is the domain's alias, "s__orders", which is why a client must not derive it).
    assert roots["orders"]["graphql_field"] == field_of[ORDERS]
    assert roots["orders"]["graphql_field"].endswith("__orders")
    # The meta domain's view is listed with its field too.
    assert roots["data_products"]["domain_id"] == "meta"
    assert roots["data_products"]["graphql_field"] == field_of[PRODUCTS]
    assert "__" in roots["data_products"]["graphql_field"]
    # Both are node labels here, unlike a junction (next test).
    assert "Orders" in {n["table_label"] for n in _graph_schema("r")["node_labels"]}


def test_a_table_that_is_no_node_label_still_names_its_root_field(state, monkeypatch):
    # A junction a relationship traverses (glossary_term_edges under the term relationships) is
    # dropped from the node labels; its root field is still the role's to query it by.
    from provisa.api.rest import cypher_router

    built = cypher_router._build_label_map

    def without_orders(ctx, role_id, st):
        label_map = built(ctx, role_id, st)
        for label in [k for k, n in label_map.nodes.items() if n.table_id == ORDERS]:
            del label_map.nodes[label]
        return label_map

    monkeypatch.setattr(cypher_router, "_build_label_map", without_orders)
    body = _graph_schema("r")
    assert "Orders" not in {n["table_label"] for n in body["node_labels"]}
    field_of = {info["table_id"]: field for field, info in state.table_path_maps["r"].items()}
    assert _root_fields("r")["orders"]["graphql_field"] == field_of[ORDERS]


def test_the_path_map_carries_each_tables_id(state):
    by_id = {info["table_id"]: field for field, info in state.table_path_maps["r"].items()}
    assert set(by_id) == {ORDERS, PRODUCTS}


def test_each_label_says_whether_its_domain_is_a_system_domain(state):
    # REQ-2135: a drop's path never passes through a system domain's labels unless an end is of
    # that domain; the explorer reads which domains those are here, from the server's own list.
    from provisa.security.rights import SYSTEM_DOMAINS

    labels = {n["table_label"]: n for n in _graph_schema("r")["node_labels"]}
    assert "meta" in SYSTEM_DOMAINS
    assert labels["DataProducts"]["domain_id"] == "meta"
    assert labels["DataProducts"]["system_domain"] is True
    assert labels["Orders"]["domain_id"] == "sales"
    assert labels["Orders"]["system_domain"] is False


def test_each_relationship_says_whether_it_links_from_a_constant(state, monkeypatch):
    # REQ-2135: a link from a constant (HAS_TABLE) is no step of a variable-length walk; the
    # explorer leaves it out of the paths between two nodes, so the schema says which it is.
    from provisa.api.rest import cypher_router
    from provisa.gql.label_map import RelationshipMapping

    built = cypher_router._build_label_map
    labels: dict[int, str] = {}

    def with_links(ctx, role_id, st):
        label_map = built(ctx, role_id, st)
        for key, n in label_map.nodes.items():
            labels[n.table_id] = key
        common = {"source_label": labels[ORDERS], "target_label": labels[PRODUCTS]}
        label_map.relationships["HAS_TABLE"] = RelationshipMapping(
            rel_type="HAS_TABLE",
            join_source_column="__table_id__",
            join_target_column="table_query_name",
            field_name="_meta",
            source_expr=side("('sales', 'orders')"),
            target_expr=side('({alias}."domain_id", {alias}."table_query_name")'),
            **common,
        )
        label_map.relationships["LISTED_IN"] = RelationshipMapping(
            rel_type="LISTED_IN",
            join_source_column="id",
            join_target_column="id",
            field_name="listed",
            **common,
        )
        return label_map

    monkeypatch.setattr(cypher_router, "_build_label_map", with_links)
    types = {r["type"]: r for r in _graph_schema("r")["relationship_types"]}
    assert types["HAS_TABLE"]["constant_source"] is True
    assert types["LISTED_IN"]["constant_source"] is False


def _graph_schema_within(role: str, domains: list[str] | None) -> dict:
    import json

    from provisa.api.rest.cypher_router import graph_schema

    request = SimpleNamespace(state=SimpleNamespace(role=role))
    response = asyncio.run(graph_schema(request, domains=domains))  # type: ignore[arg-type]
    return json.loads(bytes(response.body))


def test_a_selection_lists_only_its_labels_and_the_system_domains(state):
    # REQ-2376: a schema listing is a wildcard, narrowed to the domain filter's selection; the
    # system domains (meta here) are always listed.
    body = _graph_schema_within("r", ["crm"])
    assert {n["domain_id"] for n in body["node_labels"]} == {"meta"}
    assert {r["table_name"] for r in body["root_fields"]} == {"data_products"}
    assert {c["domain_id"] for c in body["commands"]} <= {"meta", "ontology", "ops"}


def test_no_selection_lists_every_label(state):
    body = _graph_schema_within("r", None)
    assert {n["domain_id"] for n in body["node_labels"]} == {"sales", "meta"}
    assert {r["table_name"] for r in body["root_fields"]} == {"orders", "data_products"}
