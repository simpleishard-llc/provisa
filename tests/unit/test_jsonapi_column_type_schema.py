# Copyright (c) 2026 Kenneth Stott
# Canary: 0c8f1f0e-5b0a-4a53-9d0b-6a1f7f0f2c94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2171: the JSON:API description declares a float, a bigint and a JSON column as the body
writes them, which is as REST's body writes them: a float is a number or one of the strings NaN,
Infinity and -Infinity (an unsized numeric too, REQ-1961), a bigint a JSON number with all its
digits (REQ-1867), a JSON column any JSON value (REQ-1924). The body here is the router's own, and
its resources are validated against the schema the description declares for them."""

# Requirements: REQ-2171, REQ-1867, REQ-1924, REQ-1961

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import httpx
import pyarrow as pa
import pytest
from jsonschema import Draft202012Validator

from provisa.api.json_response import dumps
from provisa.api.jsonapi.spec import generate_jsonapi_openapi_spec
from provisa.compiler import naming as _naming
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from provisa.executor.result import QueryResult
from provisa.executor.serialize import result_records
from tests.role_state import with_surfaces
from tests.helpers import stand_in_plan

_ROLE = "clerk"
_NAN, _INF = float("nan"), float("inf")
_BIG = 9007199254740993  # 2**53 + 1: no double holds it

# Column -> (registered type, nullable, subtype).
_COLUMNS: dict[str, tuple[str, bool, str | None]] = {
    "id": ("integer", False, None),
    "c_float8": ("double", True, None),
    "c_float4": ("float", True, None),
    "c_required": ("double", False, None),
    "c_numeric": ("numeric", True, None),
    "c_money": ("numeric", True, "money"),
    "c_big": ("bigint", True, None),
    "c_big_required": ("bigint", False, None),
    "c_json": ("json", True, None),
    "c_jsonb": ("jsonb", True, None),
}
_FLOATS = ["c_float8", "c_float4", "c_required", "c_numeric"]
_BIGINTS = ["c_big", "c_big_required"]
_JSONS = ["c_json", "c_jsonb"]
_ARROW = (
    dict.fromkeys(_COLUMNS, pa.float64())
    | dict.fromkeys(["id", *_BIGINTS], pa.int64())
    | dict.fromkeys(_JSONS, pa.string())
    | {"c_float4": pa.float32()}
)
# The engine's rows: a JSON column's value is its JSON text.
_FLOAT_VALUES = [_NAN, _INF, -_INF, 1.5]
_JSON_VALUES = [{"a": [1, None]}, [1, "x"], "text", 7]
_ROWS = [
    {"id": i}
    | dict.fromkeys(_FLOATS, number)
    | {"c_money": 1.5}
    | dict.fromkeys(_BIGINTS, _BIG)
    | dict.fromkeys(_JSONS, json.dumps(document))
    for i, (number, document) in enumerate(zip(_FLOAT_VALUES, _JSON_VALUES, strict=True))
]


def _command(name: str, kind: str, **returned: Any) -> dict[str, Any]:
    return {
        "name": name,
        "domain_id": "conformance",
        "kind": kind,
        "visible_to": [_ROLE],
        "arguments": [],
        "returns": "",
        **returned,
    }


_FUNCTIONS = [
    _command("read_types", "query", returns="public.types_fixture"),
    _command("write_types", "mutation", returns="public.types_fixture"),
    _command(
        "read_series",
        "query",
        output_columns=[
            {"name": "reading", "type": "double"},
            {"name": "price", "type": "money"},
            {"name": "total", "type": "bigint"},
        ],
        return_schema={
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "reading": {"type": "number"},
                    "price": {"type": "number"},
                    "total": {"type": "integer"},
                },
            },
        },
    ),
]


@pytest.fixture(scope="module")
def state():
    _naming.configure(gql="snake", sql="snake")  # an attribute is its column's name
    si = SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "conformance",
                "schema_name": "public",
                "table_name": "types_fixture",
                "columns": [
                    {"column_name": c, "visible_to": [_ROLE], "is_primary_key": c == "id"}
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
                ColumnMetadata(
                    column_name=name, data_type=data_type, is_nullable=nullable, subtype=subtype
                )
                for name, (data_type, nullable, subtype) in _COLUMNS.items()
            ]
        },
        naming_rules=[],
        role={
            "id": _ROLE,
            "capabilities": ["full_results", "query_development", "command_execution"],
            "domain_access": ["*"],
        },
        domains=[{"id": "conformance", "description": "Conformance"}],
        source_types={"pg": "postgresql"},
        functions=_FUNCTIONS,
    )
    state = MagicMock()
    state.compiled_query_cache = CompiledQueryCache()
    state.schemas = {_ROLE: generate_schema(si)}
    state.contexts = {_ROLE: build_context(si)}
    state.rls_contexts = {_ROLE: RLSContext.empty()}
    state.roles = {_ROLE: si.role}
    state.table_path_maps = {_ROLE: build_table_path_map(si)}
    with_surfaces(state)
    state.schema_build_cache = {"domains": si.domains}
    state.masking_rules = {}
    state.source_types = {"pg": "postgresql"}
    state.source_dialects = {"pg": "postgres"}
    yield state
    _naming.configure()


@pytest.fixture(scope="module")
def spec(state) -> dict[str, Any]:
    return generate_jsonapi_openapi_spec(state, _ROLE)


@pytest.fixture
def read(state, monkeypatch):
    """A read of the collection over the JSON:API router, the engine's answer ``_ROWS``.

    # unit: mock-justified — the engine is the external boundary; the router, compiler and the
    # Rust encoder, which are under test, run unmodified.
    """
    from fastapi import FastAPI

    from provisa.api.jsonapi.generator import create_jsonapi_router
    from provisa.auth.middleware import AuthMiddleware
    from provisa.executor import json_encoders

    written: dict[str, bytes] = {}
    real = json_encoders.jsonapi

    def encode(_batches, columns, *args, **kwargs):
        names = [c.field_name for c in columns]
        batch = pa.record_batch(
            [pa.array([r[n] for r in _ROWS], _ARROW[n]) for n in names],
            names=[f"c{i}" for i in range(len(names))],
        )
        written["rest"], _ = json_encoders.rest([batch], columns)
        return real([batch], columns, *args, **kwargs)

    async def _govern(statement, role_id, **kwargs):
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

    async def get(**params: str) -> tuple[httpx.Response, list[dict]]:
        """The response, and the rows REST's encoder writes of the same batch."""
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get(
                "/data/jsonapi/conformance/types_fixture",
                params=params,
                headers={"accept": "application/vnd.api+json", "X-Provisa-Role": _ROLE},
            )
        return response, json.loads(written["rest"])["data"] if written else []

    return get


def _document_schema(spec: dict[str, Any], path: str, method: str = "get") -> dict[str, Any]:
    answer = spec["paths"][path][method]["responses"]["200"]
    return answer["content"]["application/vnd.api+json"]["schema"]


def _errors(schema: dict[str, Any], body: Any) -> list[str]:
    return [f"{e.json_path}: {e.message}" for e in Draft202012Validator(schema).iter_errors(body)]


def _valid(spec: dict[str, Any], column: str, value: Any) -> bool:
    schema = _document_schema(spec, "/conformance/types_fixture")
    return not _errors(schema, {"data": [{"attributes": {column: value}}]})


# --- the served body ------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_served_resources_are_valid_against_their_declared_schema(spec, read):
    response, _ = await read()
    assert response.status_code == 200, response.text
    served = response.json()["data"]
    assert len(served) == len(_ROWS)
    declared = _document_schema(spec, "/conformance/types_fixture")["properties"]["data"]
    assert _errors(declared, served) == []


@pytest.mark.anyio
async def test_the_body_writes_each_column_as_rests_body_does(read):
    response, rest = await read()
    attributes = [r["attributes"] for r in response.json()["data"]]
    for column in _FLOATS:
        assert [a[column] for a in attributes] == ["NaN", "Infinity", "-Infinity", 1.5]
    for column in _BIGINTS:
        assert [a[column] for a in attributes] == [_BIG] * len(_ROWS)
    for column in _JSONS:
        assert [a[column] for a in attributes] == _JSON_VALUES
    for column in set(_COLUMNS) - {"id"}:
        assert [a[column] for a in attributes] == [r[column] for r in rest], column


# --- what the description admits ------------------------------------------------------------------


@pytest.mark.parametrize("column", _FLOATS)
def test_a_float_attribute_admits_no_other_text(spec, column):
    assert _valid(spec, column, "NaN")
    assert not _valid(spec, column, "1.5")
    assert not _valid(spec, column, "nan")


def test_money_stays_a_number(spec):
    assert _valid(spec, "c_money", 1.5)
    assert not _valid(spec, "c_money", "NaN")


@pytest.mark.parametrize("column", _BIGINTS)
def test_a_bigint_attribute_is_an_integer_not_text(spec, column):
    assert _valid(spec, column, _BIG)
    assert not _valid(spec, column, str(_BIG))


@pytest.mark.parametrize("column", _JSONS)
def test_a_json_attribute_is_any_json_value(spec, column):
    for value in (*_JSON_VALUES, True, None):
        assert _valid(spec, column, value), value


@pytest.mark.parametrize(
    ("column", "admitted"),
    [("c_float8", True), ("c_big", True), ("c_required", False), ("c_big_required", False)],
)
def test_an_attribute_is_null_only_where_its_column_is_nullable(spec, column, admitted):
    assert _valid(spec, column, None) is admitted


# --- filters --------------------------------------------------------------------------------------


def _filter_schema(spec: dict[str, Any], name: str) -> dict[str, Any]:
    parameters = spec["paths"]["/conformance/types_fixture"]["get"]["parameters"]
    (declared,) = [p["schema"] for p in parameters if p["name"] == name]
    return declared


@pytest.mark.anyio
async def test_a_float_filter_takes_a_number_and_no_special(spec, read):
    # The filter is a GraphQL Float, which no special is: the body's schema is not the filter's.
    accepted, _ = await read(**{"filter[c_float8][gt]": "1.5"})
    refused, _ = await read(**{"filter[c_float8][gt]": "NaN"})
    assert (accepted.status_code, refused.status_code) == (200, 400)
    assert _filter_schema(spec, "filter[c_float8][gt]") == {"type": "number"}


@pytest.mark.anyio
async def test_a_bigint_filter_takes_an_integer(spec, read):
    accepted, _ = await read(**{"filter[c_big]": str(_BIG)})
    refused, _ = await read(**{"filter[c_big]": "ten"})
    assert (accepted.status_code, refused.status_code) == (200, 400)
    assert _filter_schema(spec, "filter[c_big]") == {"type": "integer", "format": "int64"}


# --- a command's rows -----------------------------------------------------------------------------


def _row_valid(spec: dict[str, Any], method: str, command: str, column: str, value: Any) -> bool:
    """Whether the one-row document a command answers with ``value`` in ``column``, its rows read
    (``result_records``) and written (``dumps``) as the route's are, is valid as declared."""
    schema = _document_schema(spec, f"/conformance/commands/{command}", method)
    rows = schema["properties"]["meta"]["properties"]["rows"]["items"]["properties"]
    assert column in rows
    records = result_records(QueryResult(rows=[(value,)], column_names=[column]))
    return not _errors(schema, json.loads(dumps({"meta": {"rows": records}})))


@pytest.mark.parametrize(
    ("method", "command", "number", "big"),
    [
        ("get", "read_types", "c_float8", "c_big"),
        ("post", "write_types", "c_float8", "c_big"),
        ("get", "read_series", "reading", "total"),
    ],
)
def test_a_command_rows_float_and_bigint_are_declared_as_served(spec, method, command, number, big):
    for value in (*_FLOAT_VALUES, None):
        assert _row_valid(spec, method, command, number, value), value
    assert not _row_valid(spec, method, command, number, "1.5")
    assert _row_valid(spec, method, command, big, _BIG)
    assert not _row_valid(spec, method, command, big, str(_BIG))


@pytest.mark.parametrize(("method", "command"), [("get", "read_types"), ("post", "write_types")])
def test_a_command_rows_json_column_is_any_json_value(spec, method, command):
    for value in _JSON_VALUES:
        assert _row_valid(spec, method, command, "c_json", value), value


def test_a_command_rows_money_stays_a_number(spec):
    assert _row_valid(spec, "get", "read_series", "price", 1.5)
    assert not _row_valid(spec, "get", "read_series", "price", "NaN")
