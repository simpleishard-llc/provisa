# Copyright (c) 2026 Kenneth Stott
# Canary: 5954d166-9311-4f11-83ec-fa8ca0a972f8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2171 (amended 2026-12-11): every JSON surface writes a float's NaN, Infinity and -Infinity
as those strings and a finite float as a JSON number, a command's rows as well as a table's. REST's
OpenAPI description types a command's row from its column types: the registered table's it returns,
or its declared output columns'. GraphQL types a float and money alike (Float), so it cannot say
which of them holds the specials."""

# Requirements: REQ-2171, REQ-1159, REQ-1961

from __future__ import annotations

import json
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from provisa.api.json_response import dumps
from provisa.api.rest.openapi_spec import generate_rest_openapi_spec
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from provisa.executor.result import QueryResult
from provisa.executor.serialize import result_records
from tests.role_state import RoleState

_ROLE = {
    "id": "clerk",
    "capabilities": ["query_development", "command_execution"],
    "domain_access": ["*"],
}
_NAN, _INF = float("nan"), float("inf")

# Column -> (registered type, nullable, subtype).
_COLUMNS: dict[str, tuple[str, bool, str | None]] = {
    "id": ("integer", False, None),
    "c_float8": ("double", True, None),
    "c_required": ("double", False, None),
    "c_numeric": ("numeric", True, None),
    "c_money": ("numeric", True, "money"),
}


def _command(name: str, kind: str, **returned: Any) -> dict[str, Any]:
    return {
        "name": name,
        "domain_id": "conformance",
        "kind": kind,
        "visible_to": ["clerk"],
        "arguments": [],
        "returns": "",
        **returned,
    }


def _rows_of(**properties: str) -> dict[str, Any]:
    """A JSON Schema of rows with ``properties``, each by its JSON type."""
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {name: {"type": kind} for name, kind in properties.items()},
        },
    }


_FUNCTIONS = [
    _command("read_types", "query", returns="public.types_fixture"),
    _command("write_types", "mutation", returns="public.types_fixture"),
    _command(
        "read_series",
        "query",
        output_columns=[
            {"name": "label", "type": "text"},
            {"name": "reading", "type": "float"},
            {"name": "ratio", "type": "numeric"},
            {"name": "price", "type": "money"},
            {"name": "samples", "type": "double[]"},
        ],
        return_schema=_rows_of(
            label="string", reading="number", ratio="number", price="number", samples="array"
        ),
    ),
    # No output columns: the return schema is the contract, its number a double.
    _command("read_level", "query", return_schema=_rows_of(level="number")),
]
_WEBHOOKS = [
    {
        "name": "ask_level",
        "domain_id": "conformance",
        "kind": "mutation",
        "visible_to": ["clerk"],
        "arguments": [],
        "inline_return_type": [{"name": "level", "type": "double"}],
    }
]


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    si = SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "conformance",
                "schema_name": "public",
                "table_name": "types_fixture",
                "columns": [{"column_name": c, "visible_to": ["clerk"]} for c in _COLUMNS],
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
        role=_ROLE,
        domains=[{"id": "conformance", "description": "Conformance"}],
        source_types={"pg": "postgresql"},
        functions=_FUNCTIONS,
        webhooks=_WEBHOOKS,
    )
    state = RoleState(
        schemas={"clerk": generate_schema(si)},
        contexts={"clerk": build_context(si)},
        table_path_maps={"clerk": build_table_path_map(si)},
    )
    return generate_rest_openapi_spec(state, "clerk")


def _answered(spec: dict[str, Any], method: str, command: str) -> dict[str, Any]:
    """The declared schema of a command's 200 body."""
    operation = spec["paths"][f"/conformance/commands/{command}"][method]
    return operation["responses"]["200"]["content"]["application/json"]["schema"]


def _valid(spec: dict[str, Any], method: str, command: str, name: str, value: Any) -> bool:
    """Whether the one-row body a command answers with ``value`` in its column ``name``, its rows
    read (``result_records``) and written (``dumps``) as the route's are, is valid against its
    declared schema."""
    schema = _answered(spec, method, command)
    columns = schema["properties"]["data"]["items"]["properties"]
    (key,) = [k for k in columns if k.lower().replace("_", "") == name]
    rows = result_records(QueryResult(rows=[(value,)], column_names=[key]))
    body = json.loads(dumps({"data": rows}))
    return Draft202012Validator(schema).is_valid(body)


_FLOATS = [
    ("get", "read_types", "cfloat8"),
    ("get", "read_types", "crequired"),
    ("get", "read_types", "cnumeric"),
    ("post", "write_types", "cfloat8"),
    ("get", "read_series", "reading"),
    ("get", "read_series", "ratio"),
    ("get", "read_level", "level"),
    ("post", "ask_level", "level"),
]


@pytest.mark.parametrize(("method", "command", "column"), _FLOATS)
def test_a_command_rows_float_is_valid_against_its_declared_schema(spec, method, command, column):
    for value in (_NAN, _INF, -_INF, 1.5):
        assert _valid(spec, method, command, column, value), value


@pytest.mark.parametrize(("method", "command", "column"), _FLOATS)
def test_a_command_rows_float_admits_no_other_text(spec, method, command, column):
    assert not _valid(spec, method, command, column, "1.5")
    assert not _valid(spec, method, command, column, "nan")


def test_a_command_rows_float_is_null_only_where_it_is_nullable(spec):
    assert _valid(spec, "get", "read_types", "cfloat8", None)
    assert _valid(spec, "get", "read_series", "reading", None)
    assert not _valid(spec, "get", "read_types", "crequired", None)


@pytest.mark.parametrize(
    ("command", "column"), [("read_types", "cmoney"), ("read_series", "price")]
)
def test_money_in_a_command_row_stays_a_number(spec, command, column):
    assert _valid(spec, "get", command, column, 1.5)
    assert not _valid(spec, "get", command, column, "NaN")


def test_a_command_rows_float_array_is_declared_from_its_column_type(spec):
    assert _valid(spec, "get", "read_series", "samples", [1.5, _NAN, None])
    assert _valid(spec, "get", "read_series", "samples", None)
    assert not _valid(spec, "get", "read_series", "samples", ["1.5"])


def test_a_command_rows_text_stays_a_string(spec):
    assert _valid(spec, "get", "read_series", "label", "NaN")
    assert not _valid(spec, "get", "read_series", "label", 1.5)
