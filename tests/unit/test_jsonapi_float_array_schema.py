# Copyright (c) 2026 Kenneth Stott
# Canary: 85901982-7455-49e8-9258-ea94854eb680
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2171 (amended 2026-12-11): every JSON surface writes a finite float as its shortest JSON
number and NaN, Infinity and -Infinity as those strings. A float array's element is declared a
GraphQL String (for the specials), but the JSON:API body writes each finite element as a number,
so its OpenAPI description declares what the body holds: a number or one of the three specials.
A null value, of a nullable column or an array's element, is valid too, as in REST's description.
A command's rows declare their float arrays from the column types as a collection's do."""

# Requirements: REQ-2171, REQ-2398

from __future__ import annotations

from typing import Any

import pytest
from jsonschema import Draft202012Validator

from provisa.api.jsonapi.spec import generate_jsonapi_openapi_spec
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from tests.role_state import RoleState

_ROLE = {
    "id": "clerk",
    "capabilities": ["query_development", "command_execution"],
    "domain_access": ["*"],
}


def _array(name: str, native: str, element: str, depth: int = 1) -> dict[str, Any]:
    return {
        "column_name": name,
        "visible_to": ["clerk"],
        "native_type": native,
        "array_depth": depth,
        "element_type": element,
    }


_COLUMNS = [
    {"column_name": "id", "visible_to": ["clerk"]},
    {"column_name": "c_required", "visible_to": ["clerk"]},
    {"column_name": "c_int", "visible_to": ["clerk"]},
    {"column_name": "c_text", "visible_to": ["clerk"]},
    _array("c_float8_array", "double precision[]", "double"),
    _array("c_float4_array", "real[]", "float"),
    _array("c_grid", "double precision[][]", "double", depth=2),
    _array("c_text_array", "text[]", "text"),
    _array("c_numeric_array", "numeric(10,2)[]", "numeric(10,2)"),
]
_SCALARS = {"id": ("integer", False), "c_required": ("integer", False)} | {
    "c_int": ("integer", True),
    "c_text": ("text", True),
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


_SERIES = {
    "output_columns": [
        {"name": "label", "type": "text"},
        {"name": "samples", "type": "double[]"},
        {"name": "grid", "type": "float[][]"},
    ],
    "return_schema": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "label": {"type": "string"},
                "samples": {"type": "array"},
                "grid": {"type": "array"},
            },
        },
    },
}
_FUNCTIONS = [
    _command("read_types", "query", returns="public.types_fixture"),
    _command("write_types", "mutation", returns="public.types_fixture"),
    _command("read_series", "query", **_SERIES),
]


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    # The decimals' schemas below are their strings': the setting is on (REQ-2171).
    si = SchemaInput(
        exact_decimals=True,
        tables=[
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "conformance",
                "schema_name": "public",
                "table_name": "types_fixture",
                "columns": _COLUMNS,
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        ],
        relationships=[],
        column_types={
            1: [
                ColumnMetadata(column_name=name, data_type=data_type, is_nullable=is_nullable)
                for name, (data_type, is_nullable) in _SCALARS.items()
            ]
            + [
                ColumnMetadata(
                    column_name=c["column_name"],
                    data_type="json",
                    is_nullable=True,
                    native_type=c["native_type"],
                )
                for c in _COLUMNS[len(_SCALARS) :]
            ]
        },
        naming_rules=[],
        role=_ROLE,
        domains=[{"id": "conformance", "description": "Conformance"}],
        source_types={"pg": "postgresql"},
        functions=_FUNCTIONS,
    )
    state = RoleState(
        schemas={"clerk": generate_schema(si)},
        contexts={"clerk": build_context(si)},
        table_path_maps={"clerk": build_table_path_map(si)},
    )
    return generate_jsonapi_openapi_spec(state, "clerk")


def _answered(operation: dict[str, Any]) -> dict[str, Any]:
    return operation["responses"]["200"]["content"]["application/vnd.api+json"]["schema"]


@pytest.fixture(scope="module")
def document_schema(spec) -> dict[str, Any]:
    """The declared schema of a collection's 200 JSON:API document."""
    return _answered(spec["paths"]["/conformance/types_fixture"]["get"])


def _attribute(document_schema: dict[str, Any], name: str) -> str:
    attributes = document_schema["properties"]["data"]["items"]["properties"]["attributes"]
    (key,) = [k for k in attributes["properties"] if k.lower().replace("_", "") == name]
    return key


def _valid(document_schema: dict[str, Any], name: str, value: Any) -> bool:
    """Whether a one-resource document whose attribute ``name`` is ``value`` is valid against the
    declared document schema."""
    body = {
        "data": [
            {
                "type": "types_fixture",
                "id": "1",
                "attributes": {_attribute(document_schema, name): value},
            }
        ]
    }
    return Draft202012Validator(document_schema).is_valid(body)


@pytest.mark.parametrize("column", ["cfloat8array", "cfloat4array"])
def test_a_float_arrays_body_is_valid_against_its_declared_schema(document_schema, column):
    # The conformance fixture's body: finite elements are JSON numbers (REQ-2171).
    assert _valid(document_schema, column, [1.5, 2.5])
    assert _valid(document_schema, column, [1.5, "NaN", "Infinity", "-Infinity", None])


@pytest.mark.parametrize("column", ["cfloat8array", "cfloat4array"])
def test_a_float_arrays_schema_admits_no_other_text(document_schema, column):
    assert not _valid(document_schema, column, ["1.5"])
    assert not _valid(document_schema, column, ["nan"])


def test_a_nested_float_arrays_elements_are_numbers_or_specials(document_schema):
    assert _valid(document_schema, "cgrid", [[1.5, "NaN"], [2.5, None]])
    assert not _valid(document_schema, "cgrid", [["1.5"]])


def test_text_and_decimal_arrays_stay_strings(document_schema):
    assert _valid(document_schema, "ctextarray", ["a"])
    assert not _valid(document_schema, "ctextarray", [1.5])
    # A decimal element is its exact digits, a string (REQ-1961).
    assert _valid(document_schema, "cnumericarray", ["1.50"])
    assert not _valid(document_schema, "cnumericarray", [1.5])


@pytest.mark.parametrize("column", ["cint", "ctext", "cfloat8array", "cgrid", "ctextarray"])
def test_a_nullable_attribute_may_be_null(document_schema, column):
    assert _valid(document_schema, column, None)


def test_a_required_attribute_is_never_null(document_schema):
    assert _valid(document_schema, "crequired", 1)
    assert not _valid(document_schema, "crequired", None)


@pytest.mark.parametrize("column", ["ctextarray", "cnumericarray"])
def test_an_arrays_element_may_be_null(document_schema, column):
    assert _valid(document_schema, column, ["1.50", None])


def test_a_filter_value_is_never_null(spec):
    parameters = spec["paths"]["/conformance/types_fixture"]["get"]["parameters"]
    (declared,) = [
        p["schema"] for p in parameters if p["name"].lower().replace("_", "") == "filter[cint]"
    ]
    assert declared == {"type": "integer"}


def _row_valid(spec: dict[str, Any], method: str, command: str, name: str, value: Any) -> bool:
    """Whether a command's one-row document whose column ``name`` is ``value`` is valid against
    its declared document schema."""
    schema = _answered(spec["paths"][f"/conformance/commands/{command}"][method])
    columns = schema["properties"]["meta"]["properties"]["rows"]["items"]["properties"]
    (key,) = [k for k in columns if k.lower().replace("_", "") == name]
    return Draft202012Validator(schema).is_valid({"meta": {"rows": [{key: value}]}})


@pytest.mark.parametrize(
    ("method", "command", "column"),
    [
        ("get", "read_types", "cfloat8array"),
        ("post", "write_types", "cfloat8array"),
        # A command with its own output columns: their types, which GraphQL does not carry.
        ("get", "read_series", "samples"),
    ],
)
def test_a_command_rows_float_array_is_declared_from_its_column_type(spec, method, command, column):
    assert _row_valid(spec, method, command, column, [1.5, "NaN", None])
    assert _row_valid(spec, method, command, column, None)
    assert not _row_valid(spec, method, command, column, ["1.5"])


@pytest.mark.parametrize(("command", "column"), [("read_types", "cgrid"), ("read_series", "grid")])
def test_a_command_rows_nested_float_array_is_declared_to_its_depth(spec, command, column):
    assert _row_valid(spec, "get", command, column, [[1.5, None], [2.5, "Infinity"]])
    assert not _row_valid(spec, "get", command, column, [1.5])


@pytest.mark.parametrize(
    ("command", "column"),
    [("read_types", "cint"), ("read_types", "ctextarray"), ("read_series", "label")],
)
def test_a_command_rows_nullable_column_may_be_null(spec, command, column):
    assert _row_valid(spec, "get", command, column, None)
