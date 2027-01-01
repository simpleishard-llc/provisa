# Copyright (c) 2026 Kenneth Stott
# Canary: c2e7a9d4-1b6f-4e38-8a05-9f3d7b1c6e20
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""The DuckDB DIRECT driver reads through DuckDB's Arrow export, never its DB-API rows
(REQ-2194): a materialized read keeps the table, and both it and the stream hand a row consumer
the values DuckDB's own rows hold (duckdb_arrow.arrow_rows)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import time, timedelta, timezone

import duckdb
import pyarrow as pa
import pytest
from dateutil.relativedelta import relativedelta

from provisa.core.ir_types import infinity_of
from provisa.core.pg_error import END, MARK, PostgresError
from provisa.executor.drivers.duckdb_driver import DuckDBDriver
from provisa.executor.result import ArrowResult
from provisa.transpiler.bind_style import DOLLAR
from tests.bound_statements import authored, bound

_VALUES_SQL = (
    "SELECT '7d9f1c2e-1111-2222-3333-444455556666'::UUID AS u, MAP {'k': 1} AS m, "
    "170141183460469231731687303715884105727::HUGEINT AS h, '01:02:03+05'::TIMETZ AS t, "
    "INTERVAL '1 year 2 months' AS i, 'infinity'::DATE AS d"
)


def _check_values(row: tuple) -> None:
    u, m, h, t, i, d = row
    assert u == uuid.UUID("7d9f1c2e-1111-2222-3333-444455556666")
    assert m == {"k": 1}
    assert h == 2**127 - 1
    assert t == time(1, 2, 3, tzinfo=timezone(timedelta(hours=5)))
    assert i == relativedelta(years=1, months=2)
    assert infinity_of(d) == 1


@pytest.fixture
def driver():
    d = DuckDBDriver()
    asyncio.run(d.connect("", 0, ":memory:", "", ""))
    yield d
    asyncio.run(d.close())


def test_a_read_is_duckdbs_arrow_table_with_its_rows(driver):
    res = asyncio.run(driver.execute(authored("SELECT x, x * 2 AS y FROM range(3) t(x)", "duckdb")))
    assert isinstance(res, ArrowResult)
    assert isinstance(res.table, pa.Table)
    assert res.column_names == ["x", "y"]
    assert res.rows == [(0, 0), (1, 2), (2, 4)]


def test_a_read_holds_duckdbs_own_values(driver):
    [row] = asyncio.run(driver.execute(authored(_VALUES_SQL, "duckdb"))).rows
    _check_values(row)


def test_a_read_with_no_rows_keeps_its_columns(driver):
    res = asyncio.run(driver.execute(authored("SELECT 1 AS a, 'x' AS b WHERE false", "duckdb")))
    assert res.column_names == ["a", "b"] and res.rows == []


def test_a_read_binds_its_values(driver):
    statement = bound(
        "SELECT $1::INTEGER + 1 AS n, $2 AS s", [41, "x"], style=DOLLAR, dialect="duckdb"
    )
    res = asyncio.run(driver.execute(statement))
    assert res.rows == [(42, "x")]


def test_a_stream_holds_duckdbs_own_values(driver):
    async def run():
        stream = await driver.open_stream(authored(_VALUES_SQL, "duckdb"))
        rows = await stream.fetch(10)
        assert await stream.fetch(10) == []
        return stream.column_names, rows

    columns, [row] = asyncio.run(run())
    assert columns == ["u", "m", "h", "t", "i", "d"]
    _check_values(row)


def test_a_stream_reads_past_one_arrow_batch(driver):
    from provisa.executor.drivers.cursor_stream import FETCH_CHUNK_ROWS

    n = FETCH_CHUNK_ROWS * 2 + 7

    async def run():
        stream = await driver.open_stream(authored(f"SELECT range AS id FROM range({n})", "duckdb"))
        sizes, last = [], None
        while batch := await stream.fetch(30_000):
            sizes.append(len(batch))
            last = batch[-1]
        return sizes, last

    sizes, last = asyncio.run(run())
    assert sum(sizes) == n and all(s == 30_000 for s in sizes[:-1])
    assert last == (n - 1,)


@pytest.mark.parametrize(
    ("message", "told"),
    [
        ("integer out of range", "integer out of range"),
        ("value ' || range || ' is out of range", "numeric value out of range (SQLSTATE 22003)"),
    ],
    ids=["a constant of the statement", "a value of the row"],
)
def test_a_stream_raises_postgresqls_error_met_in_a_later_batch(driver, message, told):
    """DuckDB's reader meets the engine's error only as it produces the batch that holds it: it is
    raised as PostgreSQL's own error (duckdb_arrow.answered_batches), and the driver goes on. It is
    told as one met in the first batch is: in its words where the statement writes them whole, and
    by its condition where they hold a row's value (REQ-2087, REQ-2167, amended 2026-12-26)."""
    from provisa.executor.drivers.cursor_stream import FETCH_CHUNK_ROWS

    # Far enough that the first batches are read before it: DuckDB's threads run ahead of the
    # reader, so at 400,000 rows about one read in thirteen under load met it before the first.
    late = 2_000_000
    sql = (
        f"SELECT CASE WHEN range = {late} THEN error('{MARK} 22003: {message}{END}') "
        f"ELSE range END AS id FROM range({late + 1})"
    )

    async def run():
        stream = await driver.open_stream(authored(sql, "duckdb"))
        first = await stream.fetch(FETCH_CHUNK_ROWS)
        with pytest.raises(PostgresError) as raised:
            while await stream.fetch(FETCH_CHUNK_ROWS):
                pass
        await stream.close()
        return first, raised.value, await driver.execute(authored("SELECT 42 AS y", "duckdb"))

    first, error, after = asyncio.run(run())
    assert len(first) == FETCH_CHUNK_ROWS
    assert (error.sqlstate, str(error)) == ("22003", told)
    assert after.rows == [(42,)]


@pytest.mark.parametrize("database", ["memory", "file"])
def test_a_write_reports_how_many_rows_it_changed_and_one_with_returning_its_rows(
    tmp_path, database
):
    """DuckDB answers a write with a one-row ``Count`` result; the driver reports a role's write
    (one with its tree) as the count of rows changed, as every other driver does, and a write with
    RETURNING as its rows."""
    path = ":memory:" if database == "memory" else str(tmp_path / "shop.duckdb")
    if database == "file":
        duckdb.connect(path).close()
    d = DuckDBDriver()

    async def run():
        await d.connect("", 0, path, "", "")
        try:
            await d.execute(
                authored("CREATE TABLE orders AS SELECT range AS id FROM range(5)", "duckdb")
            )
            changed = await d.execute(
                bound("UPDATE orders SET id = id + 10 WHERE id < 3", style=DOLLAR, dialect="duckdb")
            )
            returned = await d.execute(
                bound(
                    "DELETE FROM orders WHERE id >= 10 RETURNING id", style=DOLLAR, dialect="duckdb"
                )
            )
            added = await d.execute(
                bound("INSERT INTO orders VALUES (1), (2)", style=DOLLAR, dialect="duckdb")
            )
            return changed, returned, added
        finally:
            await d.close()

    changed, returned, added = asyncio.run(run())
    assert (changed.rowcount, changed.rows, changed.column_names) == (3, [], [])
    assert returned.rowcount is None
    assert sorted(returned.rows) == [(10,), (11,), (12,)]
    assert (added.rowcount, added.rows) == (2, [])
