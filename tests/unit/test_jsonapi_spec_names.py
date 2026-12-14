# Copyright (c) 2026 Kenneth Stott
# Canary: 0f8a01f6-10af-416d-a6cd-35d4cfa890c1
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1417: the JSON:API description names columns as the router takes and serves them, by their
physical names, under any GraphQL naming: a client that sends what the description declares is
answered, and the document it gets is the one declared. The links of the last and first page are
null, and a command's own JSON column is any JSON value (REQ-1924), both as declared.

Each request is the router's own answer; the engine's rows are given."""

# Requirements: REQ-1417, REQ-1924, REQ-257, REQ-1929

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any

import httpx
import pyarrow as pa
import pytest
from fastapi import FastAPI, Request
from jsonschema import Draft202012Validator

from provisa.api.data import action_exec
from provisa.api.jsonapi.generator import create_jsonapi_router
from provisa.api.jsonapi.spec import generate_jsonapi_openapi_spec
from provisa.api.rest.openapi_spec import generate_rest_openapi_spec
from provisa.compiler import naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from provisa.executor import json_encoders
from tests.role_state import RoleState
from tests.unit.test_action_governance import _Engine
from tests.helpers import stand_in_plan

pytestmark = [pytest.mark.anyio]

_ROLE = "clerk"
# Column -> (registered type, the value the engine answers, a value to filter by, as text).
_COLUMNS: dict[str, tuple[str, Any, str]] = {
    "line_no": ("integer", 1, "1"),
    "id": ("integer", 9, "9"),
    "unit_price": ("double", 2.5, "2.5"),
    "item_name": ("varchar", "bolt", "bolt"),
    "in_stock": ("boolean", True, "true"),
}
_ARROW = {
    "integer": pa.int64(),
    "double": pa.float64(),
    "varchar": pa.string(),
    "boolean": pa.bool_(),
}
_ROW = {name: value for name, (_, value, _) in _COLUMNS.items()}
_DOCUMENTS = [{"a": [1, None]}, [1, "x"], "text", 7, True, None]


def _command(name: str, kind: str, **returned: Any) -> dict[str, Any]:
    return {
        "name": name,
        "domain_id": "sales",
        "kind": kind,
        "visible_to": [_ROLE],
        "arguments": [],
        "returns": "",
        "impl_kind": "python",
        **returned,
    }


def _rows_of(**properties: str) -> dict[str, Any]:
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {name: {"type": kind} for name, kind in properties.items()},
        },
    }


_FUNCTIONS = [
    _command("list_items", "query", returns="public.order_items"),
    _command("restock", "mutation", returns="public.order_items"),
    # Declared as a JSON Schema alone.
    _command("by_schema", "query", return_schema=_rows_of(label="string", doc="object")),
    _command("by_schema_list", "query", return_schema=_rows_of(label="string", doc="array")),
    # Declared by its output columns, whose projection to a JSON Schema types json a string.
    _command(
        "by_columns",
        "query",
        output_columns=[
            {"name": "label", "type": "text"},
            {"name": "raw_doc", "type": "jsonb", "alias": "doc"},
        ],
        return_schema=_rows_of(label="string", doc="string"),
    ),
]
_WEBHOOKS = [
    {
        **_command("by_webhook", "query"),
        "inline_return_type": [
            {"name": "label", "type": "String"},
            {"name": "doc", "type": "JSON"},
        ],
    }
]
_JSON_COMMANDS = ["by_schema", "by_schema_list", "by_columns", "by_webhook"]


def _schema_input() -> SchemaInput:
    return SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "order_items",
                "columns": [
                    {"column_name": c, "visible_to": [_ROLE], "is_primary_key": c == "line_no"}
                    for c in _COLUMNS
                ],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        ],
        relationships=[],
        column_types={
            1: [
                ColumnMetadata(column_name=name, data_type=data_type, is_nullable=True)
                for name, (data_type, _, _) in _COLUMNS.items()
            ]
        },
        naming_rules=[],
        role={
            "id": _ROLE,
            "capabilities": ["full_results", "query_development", "command_execution"],
            "domain_access": ["*"],
        },
        domains=[{"id": "sales", "description": "Sales"}],
        source_types={"pg": "postgresql"},
        functions=_FUNCTIONS,
        webhooks=_WEBHOOKS,
    )


@pytest.fixture(params=["apollo_graphql", "snake"])
def state(request):
    naming.configure(gql=request.param, sql="snake")
    si = _schema_input()
    yield RoleState(
        schemas={_ROLE: generate_schema(si)},
        contexts={_ROLE: build_context(si)},
        rls_contexts={_ROLE: RLSContext.empty()},
        table_path_maps={_ROLE: build_table_path_map(si)},
        roles={_ROLE: si.role},
        role_chains={_ROLE: [_ROLE]},
        tracked_functions={f["name"]: f for f in _FUNCTIONS},
        tracked_webhooks={},
        tables=si.tables,
        schema_build_cache={"domains": si.domains},
        masking_rules={},
        source_types={"pg": "postgresql"},
        source_dialects={"pg": "postgres"},
        federation_engine=_Engine(),
    )
    naming.configure()


@pytest.fixture
def spec(state) -> dict[str, Any]:
    return generate_jsonapi_openapi_spec(state, _ROLE)


@pytest.fixture
def get(state, monkeypatch):
    """A GET of the JSON:API router.

    # unit: mock-justified — the engine and a command's implementation are the external
    # boundaries; the router, compiler, command governance and encoder, under test, run unmodified.
    """
    real = json_encoders.jsonapi
    answers = SimpleNamespace(rows=[dict(_ROW)])

    def encode(_batches, columns, *args, **kwargs):
        to_gql = state.contexts[_ROLE].physical_to_gql
        by_field = {to_gql[(1, c)]: c for c in _COLUMNS}
        physical = [by_field[c.field_name] for c in columns]
        batch = pa.record_batch(
            [pa.array([_ROW[c]], _ARROW[_COLUMNS[c][0]]) for c in physical],
            names=[f"c{i}" for i in range(len(physical))],
        )
        return real([batch], columns, *args, **kwargs)

    async def _govern(statement, role_id, **kwargs):
        return stand_in_plan()

    async def _execute(plan, state):
        return SimpleNamespace(redirect=None, cache_entry=None, rows=[[1]])

    async def _dispatch(fn, args, state, role_id):
        return [dict(r) for r in answers.rows]

    monkeypatch.setattr(json_encoders, "jsonapi", encode)
    monkeypatch.setattr(json_encoders, "result_batches", lambda _result: [])
    monkeypatch.setattr("provisa.pgwire._pipeline._govern_and_route_compiled", _govern)
    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", _execute)
    monkeypatch.setattr(action_exec, "dispatch_function", _dispatch)
    app = FastAPI()

    @app.middleware("http")
    async def _acting(request: Request, call_next):  # pyright: ignore[reportUnusedFunction]
        request.state.role = _ROLE
        return await call_next(request)

    app.include_router(create_jsonapi_router(state))

    async def send(path: str, **params: str) -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            return await client.get(
                f"/data/jsonapi{path}",
                params=params,
                headers={"accept": "application/vnd.api+json"},
            )

    send.answers = answers  # type: ignore[attr-defined]
    return send


def _parameters(spec: dict[str, Any], path: str) -> dict[str, dict[str, Any]]:
    return {p["name"]: p for p in spec["paths"][path]["get"]["parameters"]}


def _document_schema(spec: dict[str, Any], path: str, method: str = "get") -> dict[str, Any]:
    answer = spec["paths"][path][method]["responses"]["200"]
    return answer["content"]["application/vnd.api+json"]["schema"]


def _errors(schema: dict[str, Any], body: Any) -> list[str]:
    return [f"{e.json_path}: {e.message}" for e in Draft202012Validator(schema).iter_errors(body)]


def _filtered(parameters: dict[str, Any]) -> list[str]:
    return [m[1] for name in parameters if (m := re.fullmatch(r"filter\[(\w+)\]", name))]


_ITEMS = "/sales/order_items"


# --- a resource type's names -----------------------------------------------------------------------


async def test_every_declared_filter_is_taken(spec, get):
    declared = _filtered(_parameters(spec, _ITEMS))
    refused = {}
    for column in declared:
        # The value is the physical column's; a name that is none of them is sent all the same.
        _, _, text = _COLUMNS.get(column, ("", None, "1"))
        response = await get(_ITEMS, **{f"filter[{column}]": text})
        if response.status_code != 200:
            refused[column] = response.json()["errors"][0]["detail"]
    assert refused == {}
    assert declared == list(_COLUMNS)


async def test_the_declared_attributes_are_the_served_ones(spec, get):
    response = await get(_ITEMS)
    assert response.status_code == 200, response.text
    (resource,) = response.json()["data"]
    items = _document_schema(spec, _ITEMS)["properties"]["data"]["items"]
    # id is an attribute here: the resource's id is its line_no.
    assert set(items["properties"]["attributes"]["properties"]) == set(resource["attributes"])
    assert set(resource["attributes"]) == set(_COLUMNS)


async def test_the_examples_of_fields_and_sort_are_taken(spec, get):
    parameters = _parameters(spec, _ITEMS)
    for name in ("fields[order_items]", "sort"):
        response = await get(_ITEMS, **{name: parameters[name]["example"]})
        assert response.status_code == 200, response.text


# --- links -----------------------------------------------------------------------------------------


async def test_the_links_of_a_single_page_are_valid_as_declared(spec, get):
    body = (await get(_ITEMS)).json()
    assert (body["links"]["prev"], body["links"]["next"]) == (None, None)
    assert _errors(_document_schema(spec, _ITEMS), body) == []


@pytest.mark.parametrize("link", ["self", "first", "last"])
async def test_a_link_every_page_has_is_not_null(spec, link):
    assert _errors(_document_schema(spec, _ITEMS), {"links": {link: None}})


# --- a command's rows ------------------------------------------------------------------------------


async def test_a_command_takes_and_serves_the_declared_names(spec, get):
    path = "/sales/commands/list_items"
    declared = _filtered(_parameters(spec, path))
    assert declared == list(_COLUMNS)
    for column in declared:
        response = await get(path, **{f"filter[{column}]": _COLUMNS[column][2]})
        assert response.status_code == 200, (column, response.text)
        assert response.json() == {"meta": {"rows": [_ROW]}}


@pytest.mark.parametrize(("command", "method"), [("list_items", "get"), ("restock", "post")])
async def test_a_command_rows_are_declared_by_their_physical_names(spec, command, method):
    schema = _document_schema(spec, f"/sales/commands/{command}", method)
    rows = schema["properties"]["meta"]["properties"]["rows"]
    assert list(rows["items"]["properties"]) == list(_COLUMNS)


async def test_a_refused_command_filter_names_the_column_asked_for(get):
    response = await get("/sales/commands/list_items", **{"filter[unit_price]": "cheap"})
    assert response.status_code == 400
    assert "unit_price" in response.json()["errors"][0]["detail"]


# --- a command's JSON column -----------------------------------------------------------------------


@pytest.mark.parametrize("command", ["by_schema", "by_schema_list", "by_columns"])
@pytest.mark.parametrize("document", _DOCUMENTS)
async def test_a_command_json_column_is_served_as_declared(spec, get, command, document):
    path = f"/sales/commands/{command}"
    returned = "raw_doc" if command == "by_columns" else "doc"
    get.answers.rows = [{"label": "one", returned: document}]
    response = await get(path)
    assert response.status_code == 200, response.text
    assert _errors(_document_schema(spec, path), response.json()) == []


@pytest.mark.parametrize("command", _JSON_COMMANDS)
async def test_a_command_json_column_is_declared_any_json_value(state, spec, command):
    path = f"/sales/commands/{command}"
    jsonapi = _document_schema(spec, path)["properties"]["meta"]["properties"]["rows"]
    rest = generate_rest_openapi_spec(state, _ROLE)["paths"][path]["get"]["responses"]["200"]
    rest_rows = rest["content"]["application/json"]["schema"]["properties"]["data"]
    for rows in (jsonapi, rest_rows):
        for document in _DOCUMENTS:
            assert _errors(rows, [{"doc": document}]) == [], document
        # Its text column stays text.
        assert _errors(rows, [{"label": 7}])
