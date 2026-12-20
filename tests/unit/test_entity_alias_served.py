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
    edge_table,
    hub_table,
    link_table,
    registered_type,
    values_table,
)
from provisa.gql.label_map import CypherLabelMap
from provisa.grpc.proto_gen import generate_proto
from tests.role_state import RoleState

_ROLE = {"id": "analyst", "capabilities": ["query_development"], "domain_access": ["*"]}
_VIEWS = (hub_table("pet"), values_table("pet"), link_table("petstore"), edge_table("petstore"))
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
    si = SchemaInput(
        tables=rows,
        relationships=[],
        column_types={
            row["id"]: [
                ColumnMetadata(column_name=name, data_type=registered_type(kind), is_nullable=True)
                for name, kind in view.columns
            ]
            for row, view in zip(rows, _VIEWS)
        },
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
    graphql = [*schema.query_type.fields, *schema.type_map]
    assert _leaks(" ".join(graphql)) == []
    assert _leaks(generate_proto(si)) == []
    assert _leaks(" ".join(s.name for s in entity_sets(surface))) == []
    assert _leaks(metadata_document(entity_sets(surface))) == []
    sql = [semantic_table_name(m) for key, m in ctx.tables.items() if key == m.field_name]
    assert sorted(sql) == sorted(v.alias for v in _VIEWS)
    labels = CypherLabelMap.from_schema(ctx, domain_access=["*"])
    assert _leaks(" ".join(n.label for n in labels.nodes.values())) == []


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
