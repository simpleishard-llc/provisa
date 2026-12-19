# Copyright (c) 2026 Kenneth Stott
# Canary: 0e38ef1b-0be5-4e72-a67a-87dc8ab4db99
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1159: a value a SQL command's source returned is checked against its declared type as the
source returned it, not as JSON writes it: a Decimal and a float's NaN are written as text, which is
of no number type. Checked, it is written as its declared type is everywhere (REQ-1961, REQ-2171)."""

# Requirements: REQ-1159, REQ-1961, REQ-2171

from __future__ import annotations

import datetime
import json
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from provisa.api.json_response import dumps
from provisa.core.json_refusal import JsonValueRefused
from provisa.executor.declared_rows import engine_rows
from provisa.executor.function_dispatch import dispatch_function
from provisa.executor.result import QueryResult
from tests.helpers import stand_in_plan
from tests.bound_statements import handed

_NAN, _INF = float("nan"), float("inf")


def _state(value: Any, kind: str, contexts: dict | None = None) -> SimpleNamespace:
    """A state whose PostgreSQL source answers one row, ``value`` in column ``v`` typed ``kind``."""

    async def execute(_statements, *, read_only=False):
        del read_only
        return QueryResult(rows=[(value,)], column_names=["v"], column_types=[kind])

    driver = SimpleNamespace(execute_in_one_transaction=execute)
    return SimpleNamespace(
        udf_trace_sink=None,
        minted_sessions=None,
        source_types={"pg": "postgresql"},
        source_pools=handed(SimpleNamespace(has=lambda _s: True, get=lambda _s: driver)),
        contexts=contexts or {},
    )


def _command(**declared: Any) -> dict[str, Any]:
    return {
        "name": "read_v",
        "source_id": "pg",
        "kind": "query",
        "impl_kind": "source_query",
        "binding": {"sql": "SELECT v FROM t"},
        "arguments": [],
        "returns": "",
        **declared,
    }


async def _written(value: Any, kind: str, declared: str) -> Any:
    fn = _command(output_columns=[{"name": "v", "type": declared}])
    (row,) = await dispatch_function(fn, {}, _state(value, kind), "clerk")
    return json.loads(dumps(row))["v"]


@pytest.mark.usefixtures("exact_decimals")
@pytest.mark.parametrize(
    ("value", "kind", "declared", "written"),
    [
        (_NAN, "float8", "double", "NaN"),
        (-_INF, "float8", "double", "-Infinity"),
        (_NAN, "float4", "float", "NaN"),
        (1.5, "float8", "double", 1.5),
        (Decimal("0.5"), "numeric", "numeric", 0.5),
        (Decimal("NaN"), "numeric", "numeric", "NaN"),
        (Decimal("Infinity"), "numeric", "numeric", "Infinity"),
        (Decimal("-Infinity"), "numeric", "numeric", "-Infinity"),
        (_NAN, "float8", "numeric", "NaN"),
        (Decimal("12.50"), "numeric", "numeric(18,2)", "12.50"),
        (Decimal("NaN"), "numeric", "numeric(18,2)", "NaN"),
        (Decimal("12.50"), "money", "money", 12.5),
        (Decimal("12.50"), "numeric", "text", "12.50"),
        (datetime.date(2026, 12, 12), "date", "date", "2026-12-12"),
        (None, "numeric", "numeric", None),
    ],
)
async def test_a_value_of_its_declared_type_is_answered(value, kind, declared, written):
    answered = await _written(value, kind, declared)
    assert answered == written and type(answered) is type(written)


@pytest.mark.parametrize(
    ("value", "declared", "written"),
    [
        ("12.50", "numeric(18,2)", b'{"v":12.50}'),
        ("NaN", "numeric(18,2)", b'{"v":"NaN"}'),
        ("12.50", "text", b'{"v":"12.50"}'),
        ("0.5", "numeric", b'{"v":0.5}'),
    ],
)
async def test_with_exact_decimals_off_a_sized_numeric_is_the_number_of_its_digits(
    value, declared, written
):
    """REQ-2171, JSON FORM SETTINGS: the default. A column declared text stays text."""
    fn = _command(output_columns=[{"name": "v", "type": declared}])
    (row,) = await dispatch_function(fn, {}, _state(Decimal(value), "numeric"), "clerk")
    assert dumps(row) == written


@pytest.mark.parametrize(
    ("value", "kind", "declared"),
    [
        ("NaN", "text", "double"),
        ("1.5", "text", "numeric"),
        (_NAN, "float8", "text"),
        (_NAN, "float8", "integer"),
        (Decimal("1.5"), "numeric", "date"),
    ],
)
async def test_a_value_not_of_its_declared_type_is_still_refused(value, kind, declared):
    with pytest.raises(HTTPException) as refused:
        await _written(value, kind, declared)
    assert refused.value.status_code == 422


async def test_a_number_past_the_range_of_an_unsized_numeric_is_refused_not_made_infinite():
    with pytest.raises(JsonValueRefused, match="'v' holds .*past the range"):
        await _written(Decimal("1e400"), "numeric", "numeric")


# --- a command returning a registered table's rows ---------------------------------------------


def _context(data_type: str, *, money: bool = False) -> SimpleNamespace:
    table = SimpleNamespace(
        table_id=1, schema_name="public", table_name="t", original_table_name=""
    )
    return SimpleNamespace(
        tables={"t": table},
        aggregate_columns={1: [("v", data_type)]},
        where_values={1: {"v": SimpleNamespace(money=True)} if money else {}},
    )


@pytest.mark.usefixtures("exact_decimals")
@pytest.mark.parametrize(
    ("value", "data_type", "money", "written"),
    [
        (Decimal("0.5"), "numeric", False, 0.5),
        (Decimal("NaN"), "numeric", False, "NaN"),
        (Decimal("12.50"), "numeric(18,2)", False, "12.50"),
        (Decimal("12.50"), "numeric(21,4)", True, 12.5),
    ],
)
async def test_a_returned_tables_number_is_written_as_its_registered_type(
    value, data_type, money, written
):
    state = _state(value, "numeric", {"clerk": _context(data_type, money=money)})
    (row,) = await dispatch_function(_command(returns="public.t"), {}, state, "clerk")
    answered = json.loads(dumps(row))["v"]
    assert answered == written and type(answered) is type(written)


async def test_a_return_schemas_number_is_written_as_a_number():
    schema = {"type": "array", "items": {"type": "object", "properties": {"v": {"type": "number"}}}}
    fn = _command(return_schema=schema)
    (row,) = await dispatch_function(fn, {}, _state(Decimal("0.5"), "numeric"), "clerk")
    assert json.loads(dumps(row)) == {"v": 0.5}


# --- a relation argument's rows ----------------------------------------------------------------


async def test_a_relation_arguments_declared_numbers_are_checked_as_read(monkeypatch):
    from provisa.executor import function_dispatch
    from provisa.pgwire import _pipeline

    result = QueryResult(
        rows=[(Decimal("0.5"), Decimal("12.50"), _NAN)],
        column_names=["ratio", "amount", "reading"],
        column_types=["numeric", "numeric", "float8"],
    )

    async def govern(_sql, _role, *, relation_argument):
        assert relation_argument
        return stand_in_plan(limit_outcome=None)

    async def execute(_plan, _state):
        return result

    monkeypatch.setattr(_pipeline, "_govern_and_route", govern)
    monkeypatch.setattr(_pipeline, "_execute_plan", execute)
    columns = [
        {"name": "ratio", "type": "numeric"},
        {"name": "amount", "type": "numeric(18,2)"},
        {"name": "reading", "type": "double"},
    ]
    fn = _command(
        impl_kind="http",
        arguments=[{"name": "rel", "arg_kind": "result_set", "columns": columns}],
    )
    payload, _refs = await function_dispatch._prepare_args(
        fn, {"rel": "SELECT ratio, amount, reading FROM s.t"}, SimpleNamespace(), "clerk"
    )
    assert payload["rel"]["rows"] == [{"ratio": 0.5, "amount": "12.50", "reading": "NaN"}]


def test_a_float_columns_specials_go_back_to_an_engine_as_floats():
    types = {"reading": "double", "label": "text", "amount": "numeric(18,2)"}
    (row,) = engine_rows([{"reading": "-Infinity", "label": "NaN", "amount": "NaN"}], types)
    assert row == {"reading": -_INF, "label": "NaN", "amount": "NaN"}
