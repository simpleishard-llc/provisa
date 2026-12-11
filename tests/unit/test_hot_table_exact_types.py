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
direct instead (REQ-2171, amended 2026-12-11): unsized numeric, money, interval, arrays and float
specials."""

# Requirements: REQ-2171

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.api.data.materialization import _StatementHot
from provisa.cache.hot_tables import HotTableEntry
from provisa.cache.values_cte import inexact_columns

TABLE_ID = 7


def _col(name: str, data_type: str, **extra: object) -> dict:
    return {"column_name": name, "data_type": data_type, **extra}


ID = _col("id", "integer")


@pytest.mark.parametrize(
    ("column", "rows"),
    [
        (_col("c_numeric", "numeric"), [{"c_numeric": 1}]),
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
ROWS = [{"id": 1, "c_numeric": 1.2345678901234568e29}]


def test_a_hot_table_duckdb_cannot_hold_is_read_direct() -> None:
    assert _hot(_entry(NUMERIC, ROWS), NUMERIC, "duckdb").entries == {}


def test_a_hot_table_is_inlined_onto_postgresql() -> None:
    entry = _entry(NUMERIC, ROWS)
    assert _hot(entry, NUMERIC, "postgres").entries == {"ty_number": entry}


def test_a_hot_table_duckdb_holds_exactly_is_inlined() -> None:
    sized = _col("c_numeric", "numeric(20,5)")
    entry = _entry(sized, ROWS)
    assert _hot(entry, sized, "duckdb").entries == {"ty_number": entry}


def test_an_api_tables_rows_are_inlined_having_no_direct_read() -> None:
    entry = _entry(NUMERIC, ROWS, is_api=True)
    assert _hot(entry, NUMERIC, "duckdb").entries == {"ty_number": entry}
