# Copyright (c) 2026 Kenneth Stott
# Canary: a4b1288d-1268-4fc2-867d-417bc6a76bc0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2171 (amended 2026-12-11): every JSON surface writes a float's NaN, Infinity and -Infinity
as those strings and a finite float as a JSON number. REST's OpenAPI description declares a float
or double column as what its body holds: a number or one of the three specials, and an unsized
numeric, served as floating point (REQ-1961), the same. Money stays a number."""

# Requirements: REQ-2171, REQ-1961

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from provisa.api.rest.openapi_spec import generate_rest_openapi_spec
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from provisa.compiler.sql_types import ColumnRef
from tests.role_state import RoleState
from tests.unit.json_encoder.rows import serialize_aggregate, serialize_rows

_ROLE = {"id": "clerk", "capabilities": ["query_development"], "domain_access": ["*"]}
_NAN, _INF = float("nan"), float("inf")

# Column -> (registered type, nullable, subtype). A column may keep its source's spelling.
_COLUMNS: dict[str, tuple[str, bool, str | None]] = {
    "id": ("integer", False, None),
    "c_float8": ("double", True, None),
    "c_float4": ("float", True, None),
    "c_native": ("double precision", True, None),
    "c_required": ("double", False, None),
    "c_money": ("numeric", True, "money"),
    "c_numeric": ("numeric", True, None),
    "c_sized": ("numeric(18,2)", True, None),
}
_FLOATS = ["cFloat8", "cFloat4", "cNative", "cRequired", "cNumeric"]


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
                "columns": [{"column_name": c, "visible_to": ["clerk"]} for c in _COLUMNS],
                "enable_aggregates": True,
                "enable_group_by": True,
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
    )
    state = RoleState(
        schemas={"clerk": generate_schema(si)},
        contexts={"clerk": build_context(si)},
        table_path_maps={"clerk": build_table_path_map(si)},
    )
    return generate_rest_openapi_spec(state, "clerk")


def _component(spec: dict[str, Any], suffix: str) -> dict[str, Any]:
    schemas = spec["components"]["schemas"]
    (name,) = [n for n in schemas if n.lower().endswith(suffix)]
    return schemas[name]


def _column(spec: dict[str, Any], name: str) -> dict[str, Any]:
    properties = _component(spec, "typesfixture")["properties"]
    (key,) = [k for k in properties if k.lower().replace("_", "") == name.lower()]
    return properties[key]


def _valid(schema: dict[str, Any], value: Any) -> bool:
    return Draft202012Validator(schema).is_valid(value)


@pytest.mark.parametrize("column", _FLOATS)
def test_a_float_columns_body_is_valid_against_its_declared_schema(spec, column):
    # The body as the encoder writes it, not a value the test spells.
    selected = [ColumnRef(None, column, column, None, data_type="double")]
    body = serialize_rows([(_NAN,), (_INF,), (-_INF,), (1.5,)], selected, "t")
    written = [row[column] for row in body["data"]["t"]]
    assert written == ["NaN", "Infinity", "-Infinity", 1.5]
    for value in written:
        assert _valid(_column(spec, column), value), value


@pytest.mark.parametrize("column", _FLOATS)
def test_a_float_columns_schema_admits_no_other_text(spec, column):
    assert not _valid(_column(spec, column), "1.5")
    assert not _valid(_column(spec, column), "nan")


def test_a_float_column_is_null_only_where_it_is_nullable(spec):
    assert _valid(_column(spec, "cFloat8"), None)
    assert not _valid(_column(spec, "cRequired"), None)


def test_money_stays_a_number(spec):
    assert _column(spec, "cMoney") == {"type": ["number", "null"], "format": "double"}


def test_a_sized_numeric_stays_the_string_of_its_digits(spec):
    assert _column(spec, "cSized") == {"type": ["string", "null"]}


@pytest.mark.parametrize("function", ["sum", "avg", "stddev", "variance", "min", "max"])
def test_an_aggregate_of_a_float_column_is_valid_against_its_declared_schema(spec, function):
    declared = _component(spec, "typesfixtureaggregateresult")
    functions = declared["properties"][function]["properties"]
    (key,) = [k for k in functions if k.lower().replace("_", "") == "cfloat8"]
    selected = [ColumnRef(None, key, key, f"aggregate.{function}", data_type="double")]
    body = serialize_aggregate([(_NAN,)], selected, "t")["data"]["t"]["aggregate"]
    assert body == {function: {key: "NaN"}}
    assert _valid(declared, body)
    assert _valid(declared, {function: {key: 1.5}})
    assert not _valid(declared, {function: {key: "1.5"}})


def test_the_sum_of_a_sized_numeric_is_declared_the_string_of_its_digits(spec):
    """REQ-1961 (amended 2026-12-11): the sum is exact, so its body is its digits, as the column's
    is; the body here is the encoder's."""
    declared = _component(spec, "typesfixtureaggregateresult")
    total = declared["properties"]["sum"]["properties"]
    (key,) = [k for k in total if k.lower().replace("_", "") == "csized"]
    # No data type: a SUM's is not known when it is compiled (aggregates._result_type).
    selected = [ColumnRef(None, key, key, "aggregate.sum", exact_decimals=True)]
    for value, written in ((Decimal("12.75"), "12.75"), (Decimal("NaN"), "NaN"), (None, None)):
        body = serialize_aggregate([(value,)], selected, "t")["data"]["t"]["aggregate"]
        assert body == {"sum": {key: written}}
        assert _valid(declared, body), body
    assert total[key] == _column(spec, "cSized") == {"type": ["string", "null"]}


@pytest.mark.parametrize(
    ("function", "column"),
    [
        *((function, "cnumeric") for function in ("sum", "avg", "stddev", "variance")),
        *((function, "csized") for function in ("avg", "stddev", "variance")),
    ],
)
def test_an_aggregate_over_a_numerics_nan_is_valid_against_its_declared_schema(
    spec, function, column
):
    declared = _component(spec, "typesfixtureaggregateresult")
    columns = declared["properties"][function]["properties"]
    (key,) = [k for k in columns if k.lower().replace("_", "") == column]
    assert _valid(declared, {function: {key: "NaN"}})
    assert _valid(declared, {function: {key: None}})
    assert not _valid(declared, {function: {key: "nan"}})


def test_an_aggregate_of_money_stays_a_number(spec):
    total = _component(spec, "typesfixtureaggregateresult")["properties"]["sum"]["properties"]
    (key,) = [k for k in total if k.lower().replace("_", "") == "cmoney"]
    assert total[key] == {"type": ["number", "null"], "format": "double"}


@pytest.mark.parametrize("function", ["sum", "avg", "stddev", "variance", "min", "max"])
def test_an_aggregate_over_zero_rows_is_valid_against_its_declared_schema(spec, function):
    # Over zero rows every function but count is SQL NULL, of a column that is never null as well.
    declared = _component(spec, "typesfixtureaggregateresult")
    columns = list(declared["properties"][function]["properties"])
    assert {"id", "crequired"} <= {c.lower().replace("_", "") for c in columns}
    selected = [ColumnRef(None, c, c, f"aggregate.{function}", data_type="double") for c in columns]
    body = serialize_aggregate([(None,) * len(columns)], selected, "t")["data"]["t"]["aggregate"]
    assert body == {function: dict.fromkeys(columns)}
    errors = [e.message for e in Draft202012Validator(declared).iter_errors(body)]
    assert errors == []


def test_a_count_is_never_null(spec):
    declared = _component(spec, "typesfixtureaggregateresult")
    assert _valid(declared, {"count": 0})
    assert not _valid(declared, {"count": None})


def test_the_minimum_of_a_nullable_column_admits_null_once(spec):
    least = _component(spec, "typesfixtureaggregateresult")["properties"]["min"]["properties"]
    by_name = {k.lower().replace("_", ""): v for k, v in least.items()}
    assert by_name["cmoney"] == {"type": ["number", "null"], "format": "double"}
    assert by_name["cfloat8"]["anyOf"].count({"type": "null"}) == 1
