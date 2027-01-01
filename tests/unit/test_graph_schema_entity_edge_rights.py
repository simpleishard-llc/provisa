# Copyright (c) 2026 Kenneth Stott
# Canary: 4e7a2c91-6b3d-4f08-a5e2-9c1d7b3f0a64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 GOVERNANCE: an entity edge type is in a role's graph schema only where the role reads
what states its edges, as the entity map and the MCP tools list it (``_entity_edges.readable``)
and as its rows are withheld otherwise. A role reading both hubs and the domain's edge table but
not the junction table that states an edge type is listed no such type -- by /data/graph-schema,
Cypher's db.relationshipTypes over HTTP and as a compiled CALL, Bolt and SPARQL -- and a hop of
that type is refused as one the role has not. One stating table it reads is enough."""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.compiler.introspect import ColumnMetadata
from provisa.core import domain_policy

CUSTOMER, PET, EDGES, INQUIRIES, EMAILS = 1, 2, 3, 4, 5
DOMAIN = "store"

#: Each role and the stating columns it is not served: ``reader`` reads every one, ``nurse`` no
#: column of the inquiries table, ``clerk`` all of it but one stating column, ``mailer`` the
#: emails table alone.
_UNSERVED: dict[str, set[tuple[int, str]]] = {
    "reader": set(),
    "nurse": {(INQUIRIES, "user_id"), (INQUIRIES, "pet_id"), (INQUIRIES, "note")},
    "clerk": {(INQUIRIES, "pet_id")},
    "mailer": {(INQUIRIES, "user_id"), (INQUIRIES, "pet_id"), (INQUIRIES, "note")},
}
_ROLES = tuple(_UNSERVED)


def _table(tid: int, domain_id: str, name: str, columns: list[str], key: str) -> dict:
    return {
        "id": tid,
        "domain_id": domain_id,
        "source_id": "pg",
        "schema_name": "public",
        "table_name": name,
        "columns": [
            {
                "column_name": c,
                "visible_to": [r for r in _ROLES if (tid, c) not in _UNSERVED[r]],
                "native_filter_type": None,
                "is_primary_key": c == key,
            }
            for c in columns
        ],
        "write_ops": [],
        "write_returns_rows": True,
        "write_refused_forms": [],
    }


_TABLES = [
    _table(CUSTOMER, "entities", "customer", ["hub_key", "display_name"], "hub_key"),
    _table(PET, "entities", "pet", ["hub_key", "display_name"], "hub_key"),
    _table(EDGES, DOMAIN, "store_entity_edges", ["from_key", "to_key", "type", "score"], ""),
    _table(INQUIRIES, DOMAIN, "inquiries", ["id", "user_id", "pet_id", "note"], "id"),
    _table(EMAILS, DOMAIN, "emails", ["id", "sender_id", "about_pet_id"], "id"),
]


def _declaration(table_id: int, table_name: str, stated: list[str], edge_type: str) -> dict:
    return {
        "id": table_id,
        "domain_id": DOMAIN,
        "table_id": table_id,
        "table_name": table_name,
        "stated_columns": stated,
        "edge_type": edge_type,
        "from_entity": "customer",
        "to_entity": "pet",
        "origin": "relationship",
    }


#: ASKED_ABOUT is stated by the inquiries and by the emails; ENQUIRED by the inquiries alone.
_DECLARATIONS = [
    _declaration(INQUIRIES, "inquiries", ["user_id", "pet_id"], "ASKED_ABOUT"),
    _declaration(EMAILS, "emails", ["sender_id", "about_pet_id"], "ASKED_ABOUT"),
    _declaration(INQUIRIES, "inquiries", ["user_id", "pet_id"], "ENQUIRED"),
]


def _edge_relationships() -> list[dict]:
    """The hub-to-hub relationships the schema build adds for the declarations."""
    from provisa.entities.served import EDGES as EDGE_KIND
    from provisa.entities.served import HUB, edge_relationships

    return edge_relationships(
        [{"name": "customer"}, {"name": "pet"}],
        _DECLARATIONS,
        naming_rules=[],
        ids={(HUB, "customer"): CUSTOMER, (HUB, "pet"): PET, (EDGE_KIND, DOMAIN): EDGES},
    )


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
    types = {"hub_key": "varchar", "from_key": "varchar", "to_key": "varchar", "type": "varchar"}
    _build_and_register_schemas(
        roles=[
            {
                "id": role,
                "description": "Test role.",
                "capabilities": ["usage"],
                "domain_access": ["*"],
            }
            for role in _ROLES
        ],
        tables=_TABLES,
        relationships=_edge_relationships(),
        col_types_converted={
            t["id"]: [
                ColumnMetadata(
                    column_name=c["column_name"],
                    data_type=types.get(c["column_name"], "integer"),
                    is_nullable=False,
                )
                for c in t["columns"]
            ]
            for t in _TABLES
        },
        naming_rules=[],
        domains=[{"id": "entities"}, {"id": DOMAIN}],
        domain_prefix=False,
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
    from provisa.api.rest.cypher_router import graph_schema

    request = SimpleNamespace(state=SimpleNamespace(role=role))
    response = asyncio.run(graph_schema(request))  # type: ignore[arg-type]
    return json.loads(bytes(response.body))


def _hub_edges(role: str) -> set[str]:
    """The edge types /data/graph-schema lists from the customer hub to the pet hub."""
    body = _graph_schema(role)
    return {
        r["type"]
        for r in body["relationship_types"]
        if (r["source"], r["target"]) == ("Entities:Customer", "Entities:Pet")
    }


def _label_map(state: Any, role: str) -> Any:
    from provisa.api.rest.cypher_exec import _build_label_map

    return _build_label_map(state.contexts[role], role, state)


def _listed(state: Any, role: str) -> dict[str, set[str]]:
    """The relationship types each other place names to ``role``."""
    from provisa.api.rest.registered_call import _handle_procedure
    from provisa.bolt.session import _system_query
    from provisa.sparql_query.vocabulary import (
        build_vocabulary,
        column_types_of,
        grounding_from_refs,
    )

    lm = _label_map(state, role)
    http = json.loads(bytes(_handle_procedure("db.relationshiptypes", lm).body))
    compiled = lm.schema_procedure("db.relationshipTypes")
    assert compiled is not None
    _, bolt_rows = _system_query(
        "CALL db.relationshipTypes()", state.contexts[role], role, True, state
    ) or ([], [])
    [[bolt]] = bolt_rows
    vocabulary = build_vocabulary(
        lm,
        "https://provisa.test",
        column_types_of(lm, state.contexts[role]),
        grounding_from_refs(lm, {}, {}, set(), {}),
    )
    return {
        "http": {r["relationshipType"] for r in http["rows"]},
        "compiled": set(compiled[1]),
        "bolt": set(bolt["data"]),
        "sparql": {iri.rsplit("/", 1)[-1] for iri in vocabulary.edges},
    }


def test_a_role_reading_the_junction_is_listed_its_edge_types(state):
    assert _hub_edges("reader") == {"ASKED_ABOUT", "ENQUIRED"}
    for place, types in _listed(state, "reader").items():
        assert {"ASKED_ABOUT", "ENQUIRED"} <= types, place


def test_a_role_not_reading_the_junction_is_listed_no_type_it_alone_states(state):
    # The nurse reads both hubs and the edge table; ENQUIRED's only stating table is the inquiries.
    assert _hub_edges("nurse") == {"ASKED_ABOUT"}
    for place, types in _listed(state, "nurse").items():
        assert "ENQUIRED" not in types, place
        assert "ASKED_ABOUT" in types, place


def test_a_role_not_served_one_stating_column_is_listed_no_such_type(state):
    # The clerk reads the inquiries table but not its pet_id: it reads no edge the table states.
    assert _hub_edges("clerk") == {"ASKED_ABOUT"}
    for place, types in _listed(state, "clerk").items():
        assert "ENQUIRED" not in types, place


def test_one_stating_table_the_role_reads_keeps_the_type(state):
    # ASKED_ABOUT is stated by the inquiries and the emails; the mailer reads only the emails.
    assert "ASKED_ABOUT" in _hub_edges("mailer")


def test_a_hop_of_a_type_the_role_is_not_listed_is_refused(state):
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql
    from provisa.gql.translator_types import UnregisteredRelationshipType

    statement = (
        "MATCH (c:Entities:Customer)-[:ENQUIRED]->(p:Entities:Pet) RETURN c.hub_key, p.hub_key"
    )
    cypher_to_sql(
        parse_cypher(statement, _label_map(state, "reader")), _label_map(state, "reader"), {}
    )
    nurse = _label_map(state, "nurse")
    with pytest.raises(UnregisteredRelationshipType, match="no relationship type :ENQUIRED"):
        cypher_to_sql(parse_cypher(statement, nurse), nurse, {})


def test_the_graphql_field_of_such_a_type_is_left_out(state):
    # REQ-2426: as the field of any relationship whose junction the role cannot read.
    def fields(role: str) -> set[str]:
        return set(state.schemas[role].type_map["Customer"].fields)

    field = ("Customer", "storeEnquired")
    assert {"storeAskedAbout", "storeEnquired"} <= fields("reader")
    assert field not in state.contexts["reader"].left_out_fields
    assert "storeAskedAbout" in fields("nurse") and "storeEnquired" not in fields("nurse")
    assert field in state.contexts["nurse"].left_out_fields


def test_a_computed_stating_column_is_served_with_what_it_reads():
    # REQ-2378: a relationship may join on a computed column.
    from provisa.compiler.stated_edges import STATED_BY, junction_read

    calls = {
        **_table(6, DOMAIN, "calls", ["id", "caller"], "id"),
        "computed_columns": [{"name": "caller_key", "expression": "upper(caller)"}],
    }
    rel = {"via_table_id": EDGES, STATED_BY: [{"table_id": 6, "stated_columns": ["caller_key"]}]}

    def read(*served: str, table: dict = calls) -> bool:
        lookup = {
            EDGES: SimpleNamespace(visible_columns=[]),
            6: SimpleNamespace(visible_columns=[{"column_name": c} for c in served]),
        }
        return junction_read(rel, lookup, [table], "reader")

    assert read("id", "caller")
    assert not read("id")
    # Hidden from the role by a column rule (REQ-2278), whatever it reads.
    hidden = {**calls["computed_columns"][0], "visible_to": ["nurse"]}
    assert not read("id", "caller", table={**calls, "computed_columns": [hidden]})


def test_the_listing_follows_the_entity_maps_rule():
    """The per-role schema and the entity map (``_entity_edges.readable``) read one rule."""
    from provisa.api._entity_edges import readable
    from provisa.compiler.stated_edges import STATED_BY, junction_read

    for role in _ROLES:
        lookup = {
            t["id"]: SimpleNamespace(
                visible_columns=[c for c in t["columns"] if role in c["visible_to"]]
            )
            for t in _TABLES
        }
        reader = SimpleNamespace(
            column=lambda t, c, lookup=lookup: any(
                v["column_name"] == c for v in lookup[t].visible_columns
            )
        )
        drawn = {r["edge_type"] for r in readable(reader, _DECLARATIONS)}  # type: ignore[arg-type]
        served = {
            r["alias"] for r in _edge_relationships() if junction_read(r, lookup, _TABLES, role)
        }
        assert all(r[STATED_BY] for r in _edge_relationships())
        assert drawn == served, role
