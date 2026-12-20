# Copyright (c) 2026 Kenneth Stott
# Canary: c2a89e7f-1ed6-495a-b6d8-4ce130e9587c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1929: a JSON:API link is read from its relationship's join column, never from a column that
happens to be named ``<relationship>_id``; and a relationship never hides a column asked for by
name in ``fields[<type>]``."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from provisa.compiler import naming as _naming
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from tests.role_state import with_surfaces
from tests.helpers import stand_in_plan

_ROLE = "org_admin"
_COLUMNS = {
    1: ("employees", ["employee_id", "name", "manager_id", "site_code"]),
    2: ("sites", ["code", "city"]),
}
_ROWS = [
    {"employee_id": 1, "name": "Ada", "manager_id": None, "site_code": "LON"},
    {"employee_id": 2, "name": "Bob", "manager_id": 1, "site_code": "PAR"},
]


def _table(table_id: int, name: str, columns: list[str]) -> dict:
    return {
        "id": table_id,
        "source_id": "hr-pg",
        "domain_id": "hr",
        "schema_name": "public",
        "table_name": name,
        "columns": [
            {"column_name": c, "visible_to": [_ROLE], "is_primary_key": c == columns[0]}
            for c in columns
        ],
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }


def _relationship(rel_id: str, cardinality: str, source, target, **more) -> dict:
    return {
        "id": rel_id,
        "cardinality": cardinality,
        "source_table_id": source[0],
        "source_column": source[1],
        "target_table_id": target[0],
        "target_column": target[1],
        **more,
    }


def _schema_input() -> SchemaInput:
    """employees, keyed by employee_id: ``employee`` is the row's manager (joined on manager_id),
    ``report`` the rows it manages, ``site`` joined on site_code."""
    return SchemaInput(
        tables=[_table(tid, name, columns) for tid, (name, columns) in _COLUMNS.items()],
        relationships=[
            _relationship("manager", "many-to-one", (1, "manager_id"), (1, "employee_id")),
            _relationship(
                "reports",
                "one-to-many",
                (1, "employee_id"),
                (1, "manager_id"),
                graphql_alias="reports",
            ),
            _relationship("site", "many-to-one", (1, "site_code"), (2, "code")),
        ],
        column_types={
            tid: [
                ColumnMetadata(
                    column_name=c,
                    data_type="integer" if c.endswith("_id") else "varchar",
                    is_nullable=True,
                )
                for c in columns
            ]
            for tid, (_, columns) in _COLUMNS.items()
        },
        naming_rules=[],
        role={"id": _ROLE, "capabilities": ["full_results"], "domain_access": ["*"]},
        domains=[{"id": "hr", "description": "HR"}],
    )


@pytest.fixture(params=["apollo_graphql", "snake"])
def client(request, monkeypatch):
    """The JSON:API router over the schema and context, the Rust encoder real.

    # unit: mock-justified — the engine is the external boundary; the router, compiler and the
    # Rust encoder, which are under test, run unmodified.
    """
    import pyarrow as pa
    from fastapi import FastAPI

    from provisa.api.jsonapi.generator import create_jsonapi_router
    from provisa.auth.middleware import AuthMiddleware
    from provisa.executor import json_encoders

    _naming.configure(gql=request.param, sql="snake")
    si = _schema_input()
    ctx = build_context(si)
    real = json_encoders.jsonapi

    def encode(_batches, columns, *args, **kwargs):
        # the engine's answer: each selected column, by the physical name behind its field
        def physical(c):
            return ctx.exposed_to_physical.get((1, c.field_name), c.field_name)

        batch = pa.record_batch(
            {f"c{i}": pa.array([r[physical(c)] for r in _ROWS]) for i, c in enumerate(columns)}
        )
        return real([batch], columns, *args, **kwargs)

    monkeypatch.setattr(json_encoders, "jsonapi", encode)

    state = MagicMock()
    state.compiled_query_cache = CompiledQueryCache()
    state.schemas = {_ROLE: generate_schema(si)}
    state.contexts = {_ROLE: ctx}
    state.rls_contexts = {_ROLE: RLSContext.empty()}
    state.roles = {_ROLE: si.role}
    state.table_path_maps = {
        _ROLE: {
            gql: {
                "domain_id": "hr",
                "table_name": meta.table_name,
                "path_name": meta.path_name,
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
            for gql, meta in ctx.tables.items()
        }
    }
    with_surfaces(state)
    state.masking_rules = {}
    state.source_types = {"hr-pg": "postgresql"}
    state.source_dialects = {"hr-pg": "postgres"}

    async def _govern(statement, role_id, **kwargs):
        return stand_in_plan()

    async def _execute(plan, state):
        result = MagicMock()
        result.redirect = None
        result.cache_entry = None
        return result

    monkeypatch.setattr("provisa.pgwire._pipeline._govern_and_route_compiled", _govern)
    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", _execute)
    monkeypatch.setattr("provisa.auth.middleware._loaded_derived_roles", lambda: [])

    app = FastAPI()
    app.add_middleware(AuthMiddleware)
    app.include_router(create_jsonapi_router(state))
    yield httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    _naming.configure()


async def _employees(client: httpx.AsyncClient, **params: str) -> list[dict]:
    async with client as c:
        r = await c.get(
            "/data/jsonapi/hr/employees",
            params=params,
            headers={"accept": "application/vnd.api+json", "X-Provisa-Role": _ROLE},
        )
    assert r.status_code == 200, r.text
    return r.json()["data"]


@pytest.mark.anyio
async def test_a_self_relationship_links_the_row_its_join_column_names(client):
    """Each employee links its manager, not itself, though its key is named employee_id."""
    ada, bob = await _employees(client)
    assert (ada["id"], bob["id"]) == ("1", "2")
    assert ada["relationships"]["employee"] == {"data": None}
    assert bob["relationships"]["employee"] == {"data": {"type": "employee", "id": "1"}}


@pytest.mark.anyio
async def test_a_join_column_of_any_name_is_its_relationships_link(client):
    _, bob = await _employees(client)
    assert bob["relationships"]["site"] == {"data": {"type": "site", "id": "PAR"}}


@pytest.mark.anyio
async def test_a_to_many_is_not_linked_by_its_parents_key(client):
    """``reports`` is joined on employee_id, which names the employee itself, not its reports."""
    _, bob = await _employees(client)
    assert set(bob["relationships"]) == {"employee", "site"}
    assert bob["attributes"] == {"employee_id": 2, "name": "Bob"}


@pytest.mark.anyio
async def test_a_join_column_asked_for_by_name_is_an_attribute_and_the_link(client):
    """fields[employees]=name,manager_id: the column asked for is never hidden by employee."""
    _, bob = await _employees(client, **{"fields[employees]": "name,manager_id"})
    assert bob["attributes"] == {"employee_id": 2, "name": "Bob", "manager_id": 1}
    assert bob["relationships"] == {"employee": {"data": {"type": "employee", "id": "1"}}}


@pytest.mark.anyio
async def test_a_fieldset_without_the_join_column_carries_no_link(client):
    _, bob = await _employees(client, **{"fields[employees]": "name"})
    assert bob["attributes"] == {"employee_id": 2, "name": "Bob"}
    assert "relationships" not in bob
