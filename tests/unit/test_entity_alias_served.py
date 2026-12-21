# Copyright (c) 2026 Kenneth Stott
# Canary: be3b54d4-c9f6-41b6-a277-d6a4e15b2316
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: an entity view is registered under a stored name (``entity_<kind>__<slug>_<hash8>``)
and served under its model name, its alias, on every protocol: the stored name never reaches a
client. Each protocol's own builder is run over a model of one entity's hub and values table and
one domain's link and edge tables, as the entity views register them, and every name it serves is
checked: none is a stored name, none has a stored name's prefix or its 8-hex digest."""

# Requirements: REQ-2281

from __future__ import annotations

import json
import re

import pytest
from graphql import print_schema

from provisa.api.jsonapi.spec import generate_jsonapi_openapi_spec
from provisa.api.odata.csdl import metadata_document
from provisa.api.odata.model import entity_sets
from provisa.api.rest.openapi_spec import generate_rest_openapi_spec
from provisa.api.role_surface import RoleSurface
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from provisa.compiler.sql_rewrite import semantic_table_name
from provisa.compiler.sql_to_api import NoEquivalent, jsonapi_request, read_sql, rest_request
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.served import (
    EDGES,
    HUB,
    LINKS,
    VALUES,
    edge_table,
    hub_table,
    link_table,
    registered_type,
    relationships,
    values_table,
)
from provisa.gql.label_map import CypherLabelMap
from provisa.grpc.proto_gen import generate_proto
from provisa.sparql_query.vocabulary import Grounding, build_vocabulary, edge_iri
from tests.role_state import RoleState

_ROLE = {"id": "analyst", "capabilities": ["query_development"], "domain_access": ["*"]}
_VIEWS = (hub_table("pet"), values_table("pet"), link_table("petstore"), edge_table("petstore"))
_IDS = {(HUB, "pet"): 101, (VALUES, "pet"): 102, (LINKS, "petstore"): 103, (EDGES, "petstore"): 104}
#: A source table of the petstore domain, its name grounded to the pet entity: it reaches the hub
#: through the domain's link view, and the values table reaches the hub on hub_key.
_PETS = {
    "id": 7,
    "source_id": "pg",
    "domain_id": "petstore",
    "schema_name": "public",
    "table_name": "pets",
    "columns": [
        {"column_name": c, "visible_to": [_ROLE["id"]], "is_primary_key": c == "id"}
        for c in ("id", "name")
    ],
    "write_ops": [],
    "write_returns_rows": False,
    "write_refused_forms": [],
}
_GROUNDED = [
    {
        "entity": "pet",
        "table_id": 7,
        "table_name": "pets",
        "source_id": "pg",
        "schema_name": "public",
        "domain_id": "petstore",
        "column_name": "name",
        "data_type": "varchar",
        "role": "name",
        "key_space": None,
        "owned": False,
    }
]
_STORED = re.compile(r"entity_(hub|values|links|edges)__|_[0-9a-f]{8}(?![0-9a-z])", re.IGNORECASE)


def _row(table_id: int, view) -> dict:
    """``view`` as the registered row the entity views write (``entities.views._registration``)."""
    return {
        "id": table_id,
        "source_id": DERIVED_SOURCE_ID,
        "domain_id": view.domain_id,
        "schema_name": view.schema_name,
        "table_name": view.table_name,
        "alias": view.alias,
        "description": view.description,
        "view_sql": "SELECT 1",
        "columns": [
            {
                "column_name": name,
                "visible_to": [_ROLE["id"]],
                "is_primary_key": name == view.primary,
            }
            for name, _ in view.columns
        ],
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }


@pytest.fixture(scope="module")
def model():
    rows = [_row(i, view) for i, view in enumerate(_VIEWS, start=101)]
    column_types = {
        row["id"]: [
            ColumnMetadata(column_name=name, data_type=registered_type(kind), is_nullable=True)
            for name, kind in view.columns
        ]
        for row, view in zip(rows, _VIEWS)
    }
    column_types[7] = [
        ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
        ColumnMetadata(column_name="name", data_type="varchar", is_nullable=True),
    ]
    rels = relationships(
        [{"name": "pet", "term_id": 1}],
        _GROUNDED,
        registered=[],
        naming_rules=[],
        ids=_IDS,
        tables={7: _PETS},
    )
    # REQ-2281 (amended 2026-12-20, THE HUB REACHES ITS SOURCES): the hub reaches pets back.
    assert {(r["source_table_id"], r["target_table_id"]) for r in rels} == {
        (102, 101),
        (7, 101),
        (101, 7),
    }
    si = SchemaInput(
        tables=[*rows, _PETS],
        relationships=rels,
        column_types=column_types,
        source_types={"pg": "postgresql"},
        naming_rules=[],
        role=_ROLE,
        domains=[
            {"id": "entities", "description": "Entities"},
            {"id": "petstore", "description": "Pet store"},
        ],
    )
    schema = generate_schema(si)
    ctx = build_context(si)
    path_map = build_table_path_map(si)
    surface = RoleSurface(
        schema=schema, context=ctx, rls=RLSContext(rules={}), table_path_map=path_map
    )
    state = RoleState(
        schemas={_ROLE["id"]: schema},
        contexts={_ROLE["id"]: ctx},
        table_path_maps={_ROLE["id"]: path_map},
    )
    return si, schema, ctx, path_map, surface, state


def _leaks(served: str) -> list[str]:
    """Each stored name, stored-name prefix or digest ``served`` holds."""
    found = [v.table_name for v in _VIEWS if v.table_name.lower() in served.lower()]
    return found + [m.group(0) for m in _STORED.finditer(served)]


def test_the_fixture_is_stored_under_names_the_guard_sees():
    # The guard's own premise: every view's stored name is one it would catch.
    for view in _VIEWS:
        assert _leaks(view.table_name), view.table_name
        assert not _leaks(view.alias), view.alias


def test_rest_openapi_serves_each_entity_view_under_its_alias(model):
    *_, state = model
    spec = generate_rest_openapi_spec(state, _ROLE["id"])
    assert set(spec["paths"]) >= {
        "/entities/pet",
        "/entities/pet__values",
        "/petstore/petstore_entity_links",
        "/petstore/petstore_entity_edges",
    }
    assert _leaks(json.dumps(spec)) == []


def test_rest_openapi_narrows_to_a_table_by_its_alias(model):
    *_, state = model
    spec = generate_rest_openapi_spec(state, _ROLE["id"], tables=["pet__values"])
    assert set(spec["paths"]) == {"/entities/pet__values"}


def test_jsonapi_serves_each_entity_view_under_its_alias(model):
    *_, state = model
    spec = generate_jsonapi_openapi_spec(state, _ROLE["id"])
    assert "/entities/pet__values" in spec["paths"]
    assert "/petstore/petstore_entity_edges" in spec["paths"]
    assert _leaks(json.dumps(spec)) == []


def test_sql_read_renders_rest_and_jsonapi_urls_under_the_alias(model):
    _, schema, ctx, path_map, _, _ = model
    read = read_sql("SELECT hub_key FROM entities.pet__values LIMIT 10", ctx, path_map)
    assert not isinstance(read, NoEquivalent)
    assert read.table_name == "pet__values"
    assert _leaks(rest_request(read, schema, ctx)) == []
    assert _leaks(jsonapi_request(read, schema, ctx)) == []


def test_graphql_grpc_odata_sql_and_cypher_serve_no_stored_name(model):
    si, schema, ctx, _, surface, _ = model
    assert _leaks(print_schema(schema)) == []
    assert _leaks(generate_proto(si)) == []
    assert _leaks(" ".join(s.name for s in entity_sets(surface))) == []
    assert _leaks(metadata_document(entity_sets(surface))) == []
    sql = [
        semantic_table_name(m)
        for key, m in ctx.tables.items()
        if key == m.field_name and m.table_id in _IDS.values()
    ]
    assert sorted(sql) == sorted(v.alias for v in _VIEWS)
    labels = CypherLabelMap.from_schema(ctx, domain_access=["*"])
    assert _leaks(" ".join(n.label for n in labels.nodes.values())) == []
    assert _leaks(" ".join(labels.relationships)) == []
    # SPARQL's IRIs are built from each node's model name (REQ-1385).
    assert _leaks(" ".join(n.model_name for n in labels.nodes.values())) == []


def test_a_rest_read_is_routed_by_the_alias_and_not_the_stored_name(model):
    from fastapi import HTTPException

    from provisa.api.rest.generator import rest_read_graphql

    surface = model[4]
    kwargs = dict(limit=5, offset=None, fields=None, as_of=None, as_recorded=None)
    read = rest_read_graphql(surface, "entities", "pet__values", {}, **kwargs)
    assert read.table == "petValues"
    with pytest.raises(HTTPException) as refused:
        rest_read_graphql(surface, "entities", values_table("pet").table_name, {}, **kwargs)
    assert refused.value.status_code == 404


@pytest.fixture
def jsonapi_client(model, monkeypatch):
    """The real JSON:API router over the fixture: routing, the GraphQL it lowers to, the compiler
    and the Rust encoder run unmodified; the pipeline stands in, answering two hub rows."""
    import httpx
    import pyarrow as pa
    from fastapi import FastAPI
    from unittest.mock import MagicMock

    from provisa.api.jsonapi.generator import create_jsonapi_router
    from provisa.auth.middleware import AuthMiddleware
    from provisa.compiler.compiled_query_cache import CompiledQueryCache
    from provisa.executor import json_encoders
    from tests.helpers import stand_in_plan
    from tests.role_state import with_surfaces

    si, schema, ctx, path_map, _, _ = model
    state = MagicMock()
    state.compiled_query_cache = CompiledQueryCache()
    state.schemas = {_ROLE["id"]: schema}
    state.contexts = {_ROLE["id"]: ctx}
    state.rls_contexts = {_ROLE["id"]: RLSContext.empty()}
    state.roles = {_ROLE["id"]: si.role}
    state.table_path_maps = {_ROLE["id"]: path_map}
    with_surfaces(state)
    state.masking_rules = {}
    state.source_types = {"pg": "postgresql"}
    state.source_dialects = {"pg": "postgres"}
    real = json_encoders.jsonapi

    def encode(batches, columns, *args, **kwargs):
        # A relationship the statement builds as one JSON value (REQ-1867) is answered as JSON:
        # each hub row's one related row.
        batch = pa.record_batch(
            {
                f"c{i}": pa.array(
                    [
                        json.dumps([{"id": f"{c.field_name}-{n}"}])
                        if c.json
                        else f"{c.field_name}-{n}"
                        for n in (1, 2)
                    ]
                )
                for i, c in enumerate(columns)
            }
        )
        return real([batch], columns, *args, **kwargs)

    async def _govern(
        sql, role_id, exec_params=None, state=None, deliver=None, buffered=False, **_
    ):
        return stand_in_plan()

    async def _execute(plan, state):
        result = MagicMock()
        result.redirect = None
        result.cache_entry = None
        return result

    monkeypatch.setattr(json_encoders, "jsonapi", encode)
    monkeypatch.setattr("provisa.pgwire._pipeline._govern_and_route_compiled", _govern)
    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", _execute)
    monkeypatch.setattr("provisa.auth.middleware._loaded_derived_roles", lambda: [])
    app = FastAPI()
    app.add_middleware(AuthMiddleware)
    app.include_router(create_jsonapi_router(state))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.anyio
async def test_a_jsonapi_document_types_and_links_its_resources_by_the_alias(jsonapi_client):
    headers = {"X-Provisa-Role": _ROLE["id"]}
    async with jsonapi_client as client:
        served = await client.get("/data/jsonapi/entities/pet", headers=headers)
        stored = await client.get(
            f"/data/jsonapi/entities/{hub_table('pet').table_name}", headers=headers
        )
    assert served.status_code == 200, served.text
    body = served.json()
    assert {r["type"] for r in body["data"]} == {"pet"}
    assert _leaks(served.text) == []
    assert stored.status_code == 404, stored.text


def test_the_hub_reaches_its_source_table_on_every_protocol(model):
    """REQ-2281 (amended 2026-12-20, THE HUB REACHES ITS SOURCES): the pet hub follows a field to
    the pet store's pets, named for the table, on GraphQL, Cypher, SPARQL and REST."""
    _, schema, ctx, _, _, state = model
    hub = next(m for m in ctx.tables.values() if m.table_id == 101)
    pets = next(m for m in ctx.tables.values() if m.table_id == 7)
    # GraphQL: a list of the pets rows on the hub's type.
    field = schema.type_map[hub.type_name].fields["pets"]
    # Optional, as every relationship is (REQ-2426): a list, itself nullable.
    assert str(field.type) == f"[{pets.type_name}!]"
    # Cypher: HAS_PET from the hub to pets, through the link table; IS_PET still runs back.
    labels = CypherLabelMap.from_schema(ctx, domain_access=["*"])
    (walk,) = [r for k, r in labels.relationships.items() if k.startswith("HAS_PET::")]
    assert (walk.source_label, walk.target_label, walk.many) == (
        hub.type_name,
        pets.type_name,
        True,
    )
    assert walk.via is not None
    assert [k for k in labels.relationships if k.startswith("IS_PET::")] == [
        f"IS_PET::{pets.type_name}→{hub.type_name}"
    ]
    # SPARQL: the edge predicate from the hub's class to pets'.
    vocabulary = build_vocabulary(labels, "http://graph.test", {}, Grounding())
    [edge] = vocabulary.edges[edge_iri("http://graph.test", "HAS_PET")]
    assert (edge.source, edge.target) == (hub.type_name, pets.type_name)
    # REST: the hub's row carries the pets rows as a list.
    rest = generate_rest_openapi_spec(state, _ROLE["id"])
    assert rest["components"]["schemas"][hub.type_name]["properties"]["pets"]["type"] == "array"


@pytest.mark.anyio
async def test_a_jsonapi_read_of_the_hub_includes_its_source_rows(jsonapi_client):
    # REQ-2281 (amended 2026-12-20): ?include=pets follows the hub's relationship to pets.
    headers = {"X-Provisa-Role": _ROLE["id"]}
    async with jsonapi_client as client:
        served = await client.get("/data/jsonapi/entities/pet?include=pets", headers=headers)
    assert served.status_code == 200, served.text
    body = served.json()
    assert {r["type"] for r in body["data"]} == {"pet"}
    assert all("pets" in r["relationships"] for r in body["data"]), body
    assert {r["type"] for r in body["included"]} == {"pets"}
