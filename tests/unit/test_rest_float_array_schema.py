# Copyright (c) 2026 Kenneth Stott
# Canary: 31ac5a44-4851-4361-a165-c017499a057e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2171 (amended 2026-12-11): every JSON surface writes a finite float as its shortest JSON
number and NaN, Infinity and -Infinity as those strings. A float array's element is declared a
GraphQL String (for the specials), but REST's body writes each finite element as a number, so
its OpenAPI description declares what the body holds: a number or one of the three specials."""

# Requirements: REQ-2171

from __future__ import annotations

from typing import Any

import pytest
from jsonschema import Draft202012Validator

from provisa.api.rest.openapi_spec import generate_rest_openapi_spec
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from tests.role_state import RoleState

_ROLE = {"id": "clerk", "capabilities": ["query_development"], "domain_access": ["*"]}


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
    _array("c_float8_array", "double precision[]", "double"),
    _array("c_float4_array", "real[]", "float"),
    _array("c_grid", "double precision[][]", "double", depth=2),
    _array("c_text_array", "text[]", "text"),
    _array("c_numeric_array", "numeric(10,2)[]", "numeric(10,2)"),
]


@pytest.fixture(scope="module")
def row_schema() -> dict[str, Any]:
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
            1: [ColumnMetadata(column_name="id", data_type="integer", is_nullable=False)]
            + [
                ColumnMetadata(
                    column_name=c["column_name"],
                    data_type="json",
                    is_nullable=True,
                    native_type=c["native_type"],
                )
                for c in _COLUMNS[1:]
            ]
        },
        naming_rules=[],
        role=_ROLE,
        domains=[{"id": "conformance", "description": "Conformance"}],
        source_types={"pg": "postgresql"},
    )
    state = RoleState(
        schemas={"clerk": generate_schema(si)},
        contexts={"clerk": build_context(si)},
        table_path_maps={"clerk": build_table_path_map(si)},
    )
    spec = generate_rest_openapi_spec(state, "clerk")
    (name,) = [n for n in spec["components"]["schemas"] if n.lower().endswith("typesfixture")]
    return spec["components"]["schemas"][name]


def _valid(schema: dict[str, Any], value: Any) -> bool:
    return Draft202012Validator(schema).is_valid(value)


def _column(row_schema: dict[str, Any], name: str) -> dict[str, Any]:
    (key,) = [k for k in row_schema["properties"] if k.lower().replace("_", "") == name]
    return row_schema["properties"][key]


@pytest.mark.parametrize("column", ["cfloat8array", "cfloat4array"])
def test_a_float_arrays_body_is_valid_against_its_declared_schema(row_schema, column):
    schema = _column(row_schema, column)
    # The conformance fixture's body: finite elements are JSON numbers (REQ-2171).
    assert _valid(schema, [1.5, 2.5])
    assert _valid(schema, [1.5, "NaN", "Infinity", "-Infinity", None])
    assert _valid(schema, None)


@pytest.mark.parametrize("column", ["cfloat8array", "cfloat4array"])
def test_a_float_arrays_schema_admits_no_other_text(row_schema, column):
    schema = _column(row_schema, column)
    assert not _valid(schema, ["1.5"])
    assert not _valid(schema, ["nan"])


def test_a_nested_float_arrays_elements_are_numbers_or_specials(row_schema):
    schema = _column(row_schema, "cgrid")
    assert _valid(schema, [[1.5, "NaN"], [2.5, None]])
    assert not _valid(schema, [["1.5"]])


def test_text_and_decimal_arrays_stay_strings(row_schema):
    assert _valid(_column(row_schema, "ctextarray"), ["a", None])
    assert not _valid(_column(row_schema, "ctextarray"), [1.5])
    # A decimal element is its exact digits, a string (REQ-1961).
    assert _valid(_column(row_schema, "cnumericarray"), ["1.50"])
    assert not _valid(_column(row_schema, "cnumericarray"), [1.5])
