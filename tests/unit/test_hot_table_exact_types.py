# Copyright (c) 2026 Kenneth Stott
# Canary: 3e1b7c52-9a4d-4f06-b8e2-6d0c5f9a7e41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A hot table is not inlined onto an engine that cannot hold its column types exactly; it is read
direct instead (REQ-2171, amended 2026-12-13): a numeric with no declared size or over 38 digits,
money, interval, arrays and float specials."""

# Requirements: REQ-2171

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from provisa.api.data.materialization import _StatementHot
from provisa.cache.hot_tables import HotTableEntry
from provisa.cache.values_cte import (
    build_values_cte_sql,
    inexact_columns,
    unsized_numeric_columns,
    value_judged_columns,
)

TABLE_ID = 7


def _col(name: str, data_type: str, **extra: object) -> dict:
    return {"column_name": name, "data_type": data_type, **extra}


ID = _col("id", "integer")


@pytest.mark.parametrize(
    ("column", "rows"),
    [
        (_col("c_numeric", "numeric"), [{"c_numeric": 1}]),
        (_col("c_numeric", "decimal"), [{"c_numeric": None}]),
        (_col("c_wide", "numeric(60,30)"), [{"c_wide": 1}]),
        (_col("c_money", "numeric(21,4)", subtype="money"), [{"c_money": 1}]),
        (_col("c_interval", "interval"), [{"c_interval": None}]),
        (_col("c_int4_arr", "json", array_depth=1, element_type="integer"), [{"c_int4_arr": [1]}]),
        (_col("c_int4_arr", "integer[]"), [{"c_int4_arr": [1]}]),
        (_col("c_float8", "double"), [{"c_float8": float("nan")}]),
        (_col("c_float4", "float"), [{"c_float4": float("inf")}]),
        (_col("c_float8", "double precision"), [{"c_float8": float("-inf")}]),
    ],
    ids=lambda v: v["column_name"] + ":" + v["data_type"] if isinstance(v, dict) else "",
)
def test_a_type_duckdb_cannot_hold_exactly_is_named(column: dict, rows: list[dict]) -> None:
    assert inexact_columns([ID, column], rows, "duckdb") == [column["column_name"]]
    assert inexact_columns([ID, column], rows, "trino") == [column["column_name"]]


@pytest.mark.parametrize(
    ("column", "rows"),
    [
        (_col("c_numeric", "numeric(20,5)"), [{"c_numeric": 1}]),
        (_col("c_numeric", "numeric(38,0)"), [{"c_numeric": 1}]),
        (_col("c_float8", "double"), [{"c_float8": 0.1}, {"c_float8": None}]),
        (_col("c_text", "text"), [{"c_text": "x"}]),
        (_col("c_date", "date"), [{"c_date": None}]),
        (_col("c_doc", "json"), [{"c_doc": {"a": 1}}]),
    ],
)
def test_a_type_duckdb_holds_exactly_is_not_named(column: dict, rows: list[dict]) -> None:
    assert inexact_columns([ID, column], rows, "duckdb") == []


def test_a_postgresql_engine_holds_every_type_exactly() -> None:
    columns = [
        _col("c_numeric", "numeric"),
        _col("c_money", "numeric(21,4)", subtype="money"),
        _col("c_interval", "interval"),
        _col("c_arr", "integer[]"),
        _col("c_float8", "double"),
    ]
    rows = [{"c_float8": float("nan")}]
    assert inexact_columns(columns, rows, "postgres") == []


def test_a_numeric_that_declares_no_size_is_judged_by_its_type_and_named() -> None:
    columns = [
        _col("c_numeric", "numeric", path=None),
        _col("c_sized", "numeric(20,5)", path=None),
        _col("c_money", "numeric(21,4)", subtype="money", path=None),
        _col("c_unsized_money", "numeric", subtype="money", path=None),
        _col("c_arr", "numeric[]", path=None),
        _col("c_float8", "double", path=None),
    ]
    assert value_judged_columns(columns, "duckdb") == ["c_float8"]
    assert value_judged_columns(columns, "postgres") == []
    assert unsized_numeric_columns(columns, "duckdb") == ["c_numeric"]
    assert unsized_numeric_columns(columns, "postgres") == []


def _entry(column: dict, rows: list[dict], *, is_api: bool = False) -> HotTableEntry:
    return HotTableEntry(
        table_id=TABLE_ID,
        table_name="ty_number",
        catalog="bench",
        schema="public",
        pk_column="id",
        rows=rows,
        column_names=["id", column["column_name"]],
        column_types={"id": "integer", column["column_name"]: column["data_type"]},
        is_api=is_api,
    )


def _hot(entry: HotTableEntry, column: dict, engine_dialect: str) -> _StatementHot:
    manager = SimpleNamespace(entries_for=lambda ids: {entry.table_name: entry})
    state = SimpleNamespace(
        tables=[{"id": TABLE_ID, "table_name": entry.table_name, "columns": [ID, column]}],
        federation_engine=SimpleNamespace(engine=SimpleNamespace(dialect=engine_dialect)),
    )
    return _StatementHot(manager, state, [TABLE_ID])


NUMERIC = _col("c_numeric", "numeric")
WIDE = _col("c_numeric", "numeric(60,30)")
ROWS = [{"id": 1, "c_numeric": 1.2345678901234568e29}]


@pytest.mark.parametrize("engine_dialect", ["duckdb", "trino"])
@pytest.mark.parametrize("column", [NUMERIC, WIDE], ids=["unsized", "wide"])
def test_a_hot_table_the_engine_cannot_hold_is_read_direct(
    column: dict, engine_dialect: str
) -> None:
    assert _hot(_entry(column, ROWS), column, engine_dialect).entries == {}


@pytest.mark.parametrize("value", [Decimal("0.3"), 0.3])
def test_a_numeric_that_declares_no_size_is_inlined_as_a_double(value: object) -> None:
    entry = _entry(NUMERIC, [{"id": 1, "c_numeric": value}, {"id": 2, "c_numeric": None}])
    sql = build_values_cte_sql("SELECT c_numeric FROM ty_number", "ty_number", entry)
    assert "CAST(0.3 AS DOUBLE PRECISION)" in sql
    assert "CAST(NULL AS DOUBLE PRECISION)" in sql
    assert "NUMERIC" not in sql


@pytest.mark.parametrize("column", [NUMERIC, WIDE], ids=["unsized", "wide"])
def test_a_hot_table_is_inlined_onto_postgresql(column: dict) -> None:
    entry = _entry(column, ROWS)
    assert _hot(entry, column, "postgres").entries == {"ty_number": entry}


def test_a_hot_table_duckdb_holds_exactly_is_inlined() -> None:
    sized = _col("c_numeric", "numeric(20,5)")
    entry = _entry(sized, ROWS)
    assert _hot(entry, sized, "duckdb").entries == {"ty_number": entry}


@pytest.mark.parametrize("column", [NUMERIC, WIDE], ids=["unsized", "wide"])
def test_an_api_tables_rows_are_inlined_having_no_direct_read(column: dict) -> None:
    entry = _entry(column, ROWS, is_api=True)
    assert _hot(entry, column, "duckdb").entries == {"ty_number": entry}
