# Copyright (c) 2026 Kenneth Stott
# Canary: 2f9c47ab-6d05-4e31-8a72-c1b3e05d9f48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1417: JSON:API names columns and relationships physically — params and emitted keys alike.

The schema here is built under the apollo (camelCase) convention, so ``user_id`` is exposed as
``userId`` and the two namings are distinguishable. Every assertion below is that the *physical*
spelling is the one the surface accepts and the one it emits, and that the exposed spelling is
rejected rather than quietly ignored.

``?include=``'s dotted form is covered in tests/unit/test_nl_jsonapi_include_roundtrip.py.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler import naming as _naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from tests.role_state import with_surfaces
from tests.helpers import stand_in_plan

_HEADERS = {"accept": "application/vnd.api+json", "X-Provisa-Role": "org_admin"}

# One inquiries row joined to its pet, keyed as the *schema* exposes it (each compiled column's
# field), which is exactly what the handler has to translate back. The engine is stubbed: the
# Rust encoder is handed a batch of this row, one column per compiled column (``_batches``).
_GQL_ROW = {
    "id": 1,
    "userId": 7,
    "petId": 2,
    "pet": {"id": 2, "name": "Rex", "breedName": "Poodle"},
}


def _batches(columns, row: dict) -> list:
    """``row`` as the engine's one-row batch for ``columns``: each column the value at its
    (nested_in, field); a JSON column's value as its JSON text."""
    import json

    import pyarrow as pa

    def value(c):
        holder = row if c.nested_in is None else (row.get(c.nested_in) or {})
        v = holder.get(c.field_name)
        return json.dumps(v) if c.json and v is not None and not isinstance(v, str) else v

    return [pa.record_batch({f"c{i}": pa.array([value(c)]) for i, c in enumerate(columns)})]


def _engine_answers(monkeypatch, name: str, row: dict | None) -> None:
    """The JSON:API encoder ``name`` is handed ``row`` (no row for None) as the engine's batch."""
    from provisa.executor import json_encoders

    real = getattr(json_encoders, name)

    def encode(batches, columns, *args, **kwargs):
        return real([] if row is None else _batches(columns, row), columns, *args, **kwargs)

    monkeypatch.setattr(json_encoders, name, encode)


def _col(name: str, data_type: str = "varchar(100)") -> ColumnMetadata:
    return ColumnMetadata(column_name=name, data_type=data_type, is_nullable=True)


def _schema_input() -> SchemaInput:
    """inquiries -> pets, modeled on config/provisa-install.yaml's pet-store domain."""
    return SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "pet-store-sqlite",
                "domain_id": "pet-store",
                "schema_name": "main",
                "table_name": "inquiries",
                "enable_aggregates": True,
                "enable_group_by": True,
                "columns": [
                    {"column_name": "id", "visible_to": ["org_admin"]},
                    {"column_name": "user_id", "visible_to": ["org_admin"]},
                    {"column_name": "pet_id", "visible_to": ["org_admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
            {
                "id": 2,
                "source_id": "pet-store-sqlite",
                "domain_id": "pet-store",
                "schema_name": "main",
                "table_name": "pets",
                "enable_aggregates": True,
                "enable_group_by": True,
                "columns": [
                    {"column_name": "id", "visible_to": ["org_admin"]},
                    {"column_name": "name", "visible_to": ["org_admin"]},
                    {"column_name": "breed_name", "visible_to": ["org_admin"]},
                ],
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            },
        ],
        relationships=[
            {
                "id": "inquiries-to-pets",
                "alias": "HAS_PETS",
                "cardinality": "many-to-one",
                "source_table_id": 1,
                "source_column": "pet_id",
                "target_table_id": 2,
                "target_column": "id",
            }
        ],
        column_types={
            1: [_col("id", "integer"), _col("user_id", "integer"), _col("pet_id", "integer")],
            2: [_col("id", "integer"), _col("name"), _col("breed_name")],
        },
        naming_rules=[],
        role={"id": "org_admin", "capabilities": ["full_results"], "domain_access": ["*"]},
        domains=[{"id": "pet-store", "description": "Pet store"}],
    )


@pytest.fixture()
def client(monkeypatch):
    """The JSON:API router over a real apollo-convention schema and context.

    # unit: mock-justified — the engine and the row serializer are the external boundaries; the
    # generator's own naming translation, which is what is under test, runs unmodified.
    """
    from fastapi import FastAPI

    from provisa.api.jsonapi.generator import create_jsonapi_router
    from provisa.auth.middleware import AuthMiddleware

    _naming.configure(gql="apollo_graphql", sql="snake")
    si = _schema_input()
    schema = generate_schema(si)
    ctx = build_context(si)
    gql_table = next(f for f, meta in ctx.tables.items() if meta.table_name == "inquiries")

    state = MagicMock()
    state.compiled_query_cache = CompiledQueryCache()
    state.schemas = {"org_admin": schema}
    state.contexts = {"org_admin": ctx}
    state.rls_contexts = {"org_admin": RLSContext.empty()}
    state.roles = {"org_admin": si.role}
    state.table_path_maps = {
        "org_admin": {
            gql_table: {
                "domain_id": "pet-store",
                "table_name": "inquiries",
                "path_name": "inquiries",
                "write_ops": ["delete", "insert", "update"],
                "write_returns_rows": True,
                "write_refused_forms": [],
            }
        }
    }
    with_surfaces(state)  # the surface a request takes, from the parts set above
    state.masking_rules = {}
    state.source_types = {"pet-store-sqlite": "sqlite"}
    state.source_dialects = {"pet-store-sqlite": "sqlite"}

    async def _fake_govern(
        statement,
        role_id,
        *,
        state=None,
        deliver=None,
        buffered=False,
        cache_hint,
        serve_cached,
        sdl_joins,
    ):
        # JSON:API compiles a generated GraphQL document: its joins are the SDL's.
        assert sdl_joins is True
        assert serve_cached is True  # REQ-544: an opted-in read is served from the cache
        return stand_in_plan(sql=statement.text)

    async def _fake_execute(plan, state):
        result = MagicMock()
        result.redirect = None
        result.cache_entry = None  # not served from the response cache
        result.rows = [[1]] if "COUNT(*)" in plan.sql else [[]]
        return result

    monkeypatch.setattr("provisa.pgwire._pipeline._govern_and_route_compiled", _fake_govern)
    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", _fake_execute)
    _engine_answers(monkeypatch, "jsonapi", dict(_GQL_ROW))
    # The middleware reads the bound org's declared claim types from its runtime (REQ-2057); no
    # org runtime is built here, and none declares any.
    monkeypatch.setattr("provisa.auth.middleware._loaded_derived_roles", lambda: [])

    app = FastAPI()
    app.add_middleware(AuthMiddleware)
    app.include_router(create_jsonapi_router(state))
    yield httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    _naming.configure()


def test_the_schema_renames_the_multi_word_column():
    """The premise: under apollo, ``user_id`` is exposed as ``userId``. Without this the rest of
    the file would pass on a schema that never renamed anything."""
    _naming.configure(gql="apollo_graphql", sql="snake")
    try:
        ctx = build_context(_schema_input())
        assert ctx.exposed_to_physical[(1, "userId")] == "user_id"
    finally:
        _naming.configure()


@pytest.mark.anyio
async def test_sparse_fieldset_takes_the_physical_column(client):
    async with client as c:
        r = await c.get(
            "/data/jsonapi/pet-store/inquiries",
            params={"fields[inquiries]": "user_id"},
            headers=_HEADERS,
        )
    assert r.status_code == 200, r.text


@pytest.mark.anyio
async def test_sparse_fieldset_rejects_the_exposed_column(client):
    async with client as c:
        r = await c.get(
            "/data/jsonapi/pet-store/inquiries",
            params={"fields[inquiries]": "userId"},
            headers=_HEADERS,
        )
    assert r.status_code == 400
    err = r.json()["errors"][0]
    assert err["detail"] == "Unknown field 'userId'"
    assert err["source"]["parameter"] == "fields[inquiries]"


@pytest.mark.anyio
async def test_filter_takes_the_physical_column(client):
    async with client as c:
        r = await c.get(
            "/data/jsonapi/pet-store/inquiries",
            params={"filter[user_id]": "7"},
            headers=_HEADERS,
        )
    assert r.status_code == 200, r.text


@pytest.mark.anyio
async def test_filter_rejects_the_exposed_column(client):
    """A filter naming a column the surface does not expose is a 400 — never a dropped predicate,
    which would silently widen the result set."""
    async with client as c:
        r = await c.get(
            "/data/jsonapi/pet-store/inquiries",
            params={"filter[userId]": "7"},
            headers=_HEADERS,
        )
    assert r.status_code == 400
    assert "userId" in r.json()["errors"][0]["detail"]


@pytest.mark.anyio
async def test_sort_takes_the_physical_column(client):
    async with client as c:
        r = await c.get(
            "/data/jsonapi/pet-store/inquiries",
            params={"sort": "-user_id"},
            headers=_HEADERS,
        )
    assert r.status_code == 200, r.text


@pytest.mark.anyio
async def test_sort_rejects_the_exposed_column(client):
    async with client as c:
        r = await c.get(
            "/data/jsonapi/pet-store/inquiries",
            params={"sort": "-userId"},
            headers=_HEADERS,
        )
    assert r.status_code == 400
    assert "userId" in r.json()["errors"][0]["detail"]


@pytest.mark.anyio
async def test_attributes_come_back_physically_named(client):
    async with client as c:
        r = await c.get("/data/jsonapi/pet-store/inquiries", headers=_HEADERS)
    assert r.status_code == 200, r.text
    attrs = r.json()["data"][0]["attributes"]
    assert "user_id" in attrs
    assert "userId" not in attrs


@pytest.mark.anyio
async def test_included_resources_come_back_physically_named(client):
    """The sideloaded table's columns go through the *related* table's map, not the base table's."""
    async with client as c:
        r = await c.get(
            "/data/jsonapi/pet-store/inquiries",
            params={"include": "pet"},
            headers=_HEADERS,
        )
    assert r.status_code == 200, r.text
    body = r.json()
    included = body["included"][0]["attributes"]
    assert included["breed_name"] == "Poodle"
    assert "breedName" not in included
    # the relationship linkage resolves off the physically named FK column
    assert body["data"][0]["relationships"]["pet"]["data"]["id"] == "2"


@pytest.mark.anyio
async def test_group_by_keys_come_back_physically_named(client, monkeypatch):
    """``groupKey`` is keyed by the ``by:`` argument this handler synthesized, which went through
    the GQL convention — so it needs translating back exactly as ``nodes`` does."""

    # A group's row carries its nodes, a JSON column of its own row (aggregates._nodes_column).
    _engine_answers(
        monkeypatch,
        "jsonapi_group_by",
        {"groupKey": {"userId": 7}, "aggregate": {"count": 3}, "nodes": [dict(_GQL_ROW)]},
    )
    async with client as c:
        r = await c.get(
            "/data/jsonapi/pet-store/inquiries",
            params={"aggregate": "count", "groupBy": "user_id", "includeNodes": "true"},
            headers=_HEADERS,
        )
    assert r.status_code == 200, r.text
    attrs = r.json()["data"][0]["attributes"]
    assert attrs["groupKey"] == {"user_id": 7}
    assert "user_id" in attrs["nodes"][0]
    assert "userId" not in attrs["nodes"][0]


@pytest.mark.anyio
async def test_a_group_by_is_sorted_by_its_group_keys_only(client, monkeypatch):
    """REQ-2007: a group-by's sort orders by its group keys; a field it does not group by is
    refused, named physically, before anything runs."""
    _engine_answers(monkeypatch, "jsonapi_group_by", None)
    async with client as c:
        refused = await c.get(
            "/data/jsonapi/pet-store/inquiries",
            params={"aggregate": "count", "groupBy": "user_id", "sort": "pet_id"},
            headers=_HEADERS,
        )
        sorted_by_key = await c.get(
            "/data/jsonapi/pet-store/inquiries",
            params={"aggregate": "count", "groupBy": "user_id", "sort": "-user_id"},
            headers=_HEADERS,
        )
    assert refused.status_code == 400, refused.text
    error = refused.json()["errors"][0]
    assert error["source"] == {"parameter": "sort"}
    assert "'pet_id' is not one of the groupBy columns" in error["detail"]
    assert sorted_by_key.status_code == 200, sorted_by_key.text


def test_the_relationship_physical_name_comes_from_the_naming_authority():
    """The admin API answers what ?include= should name a relationship, so no client has to
    transliterate ``graphqlAlias``'s casing itself."""
    from provisa.api.admin.types import RelationshipType
    from provisa.api.jsonapi.naming import physical_rel_name

    rel = RelationshipType(
        id="r1",
        source_table_id=1,
        target_table_id=2,
        source_table_name="inquiries",
        source_domain_id="pet-store",
        target_table_name="pet_breeds",
        source_column="pet_breed_id",
        target_column="id",
        cardinality="many-to-one",
        materialize=False,
        refresh_interval=300,
        target_function_name=None,
        function_arg=None,
        relation_kind="related",
        relation_kind_confirmed=False,
        needs_review=False,
        graphql_alias="petBreed",
    )
    assert rel.physical_name() == physical_rel_name("petBreed") == "pet_breed"


@pytest.mark.anyio
async def test_include_rejects_the_exposed_relationship_name(client):
    async with client as c:
        r = await c.get(
            "/data/jsonapi/pet-store/inquiries",
            params={"include": "petDetails"},
            headers=_HEADERS,
        )
    assert r.status_code == 400
    err = r.json()["errors"][0]
    assert err["detail"] == "Unknown relationship 'petDetails'"
    assert err["source"]["parameter"] == "include"
