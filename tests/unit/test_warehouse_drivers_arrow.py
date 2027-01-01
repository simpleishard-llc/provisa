# Copyright (c) 2026 Kenneth Stott
# Canary: a438716c-0176-40c1-a634-88bf251c2cb4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2194: a warehouse driver whose client returns Arrow (Snowflake, Databricks, BigQuery)
reads a DIRECT result through that interface and hands the executor the Arrow table: no Python
row is built at the fetch, and the DIRECT terminal builds none to count the result. Rows are
built from the table only when a consumer that takes rows reads them."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pyarrow as pa
import pytest

from provisa.executor.result import ArrowResult, is_arrow
from tests.bound_statements import authored, bound

_TABLE = pa.table(
    {
        "ID": pa.array([1, 2], pa.int64()),
        "PRICE": pa.array([Decimal("1.50"), None], pa.decimal128(10, 2)),
    }
)


class _ArrowCursor:
    """A cursor whose row fetches fail the test: only its Arrow fetch may be called."""

    def __init__(self, table: pa.Table | None, *, result_format: str = "arrow") -> None:
        self._table = table
        self._query_result_format = result_format
        self.description = None if table is None else [(n,) for n in table.column_names]
        self.closed = False
        self.arrow_kwargs: dict = {}

    def execute(self, sql, params=None, **_kw) -> None:
        self.sql = sql

    def fetch_arrow_all(self, **kwargs):
        self.arrow_kwargs = kwargs
        return self._table

    def fetchall_arrow(self):
        return self._table

    def fetchall(self):
        raise AssertionError("rows fetched from a driver that has an Arrow interface")

    fetchmany = fetchall

    def cancel(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def _assert_arrow_unbuilt(result) -> None:
    assert isinstance(result, ArrowResult) and is_arrow(result)
    assert result._rows is None  # no Python row built yet
    assert result.table is _TABLE
    assert result.stats.row_count == 2


def _assert_rows(result) -> None:
    assert result.column_names == ["ID", "PRICE"]
    assert result.rows == [(1, Decimal("1.50")), (2, None)]


# -- Snowflake -----------------------------------------------------------------------------------


def test_snowflake_hands_the_executor_its_arrow_table():
    from provisa.executor.drivers.snowflake import SnowflakeDriver

    cursor = _ArrowCursor(_TABLE)
    driver = SnowflakeDriver()
    driver._conn = SimpleNamespace(cursor=lambda: cursor)
    result = asyncio.run(driver.execute(authored("SELECT id, price FROM t")))
    _assert_arrow_unbuilt(result)
    # An empty result still comes back as a table (the connector's default is None).
    assert cursor.arrow_kwargs == {"force_return_table": True}
    assert cursor.closed
    _assert_rows(result)


def test_snowflake_json_format_result_is_its_rows():
    """A SHOW or a DDL status comes back in Snowflake's JSON format, for which the connector has
    no Arrow interface: its rows are the result."""
    from provisa.executor.drivers.snowflake import SnowflakeDriver

    class _JsonCursor(_ArrowCursor):
        def fetchall(self):
            return [("Statement executed successfully.",)]

        def fetch_arrow_all(self, **kwargs):
            raise AssertionError("Arrow fetched from a JSON-format result")

    cursor = _JsonCursor(pa.table({"status": ["x"]}), result_format="json")
    driver = SnowflakeDriver()
    driver._conn = SimpleNamespace(cursor=lambda: cursor)
    result = asyncio.run(driver.execute(authored("CREATE SCHEMA s")))
    assert not is_arrow(result)
    assert result.column_names == ["status"]
    assert result.rows == [("Statement executed successfully.",)]


def test_snowflake_statement_without_result_has_no_columns():
    from provisa.executor.drivers.snowflake import SnowflakeDriver

    cursor = _ArrowCursor(None)
    driver = SnowflakeDriver()
    driver._conn = SimpleNamespace(cursor=lambda: cursor)
    result = asyncio.run(driver.execute(authored("USE WAREHOUSE w")))
    assert result.rows == [] and result.column_names == []


def test_snowflake_connects_with_scaled_numbers_as_decimal(monkeypatch):
    """A NUMBER with a scale arrives in Arrow as decimal128 (the row's exact Decimal), not as
    float64, the connector's default for its Arrow fetch."""
    pytest.importorskip("snowflake.connector")
    import snowflake.connector as sf

    from provisa.executor.drivers.snowflake import SnowflakeDriver

    seen: dict = {}
    monkeypatch.setattr(sf, "connect", lambda **kw: seen.update(kw) or object())
    driver = SnowflakeDriver()
    driver.configure({"account": "acct"})
    asyncio.run(driver.connect("", 443, "DB", "u", "p"))
    assert seen["arrow_number_to_decimal"] is True


# -- Databricks ----------------------------------------------------------------------------------


def test_databricks_hands_the_executor_its_arrow_table():
    from provisa.executor.drivers.databricks import DatabricksDriver

    cursor = _ArrowCursor(_TABLE)
    driver = DatabricksDriver()
    result = driver._run(
        SimpleNamespace(cursor=lambda: cursor), authored("SELECT id, price FROM t")
    )
    _assert_arrow_unbuilt(result)
    assert cursor.closed
    _assert_rows(result)


def test_databricks_direct_driver_sends_its_values_by_position():
    """REQ-913: a list in the order the ``?`` are written. Given values by name the connector
    rewrites each ``%(word)s`` of the statement, inside a string too."""
    from provisa.executor.drivers.databricks import DatabricksDriver

    sent: list[tuple] = []
    cursor = _ArrowCursor(_TABLE)
    cursor.execute = lambda *args: sent.append(args)
    driver = DatabricksDriver()
    sql = "SELECT id FROM t WHERE a = $2 AND b = $1 AND c <> '%(p1)s' AND d = $2"
    statement = bound(sql, [7, "x"], style=driver.bind_style, dialect="databricks")
    driver._run(SimpleNamespace(cursor=lambda: cursor), statement)
    assert sent == [
        ("SELECT id FROM t WHERE a = ? AND b = ? AND c <> '%(p1)s' AND d = ?", ["x", 7, "x"])
    ]


def test_databricks_statement_without_result_has_no_columns():
    from provisa.executor.drivers.databricks import DatabricksDriver

    cursor = _ArrowCursor(None)
    result = DatabricksDriver()._run(SimpleNamespace(cursor=lambda: cursor), authored("SET x = 1"))
    assert result.rows == [] and result.column_names == []


# -- BigQuery ------------------------------------------------------------------------------------


def test_bigquery_hands_the_executor_its_arrow_table():
    from provisa.executor.drivers.bigquery import BigQueryDriver

    def _result():
        raise AssertionError("rows fetched from a driver that has an Arrow interface")

    job = SimpleNamespace(to_arrow=lambda: _TABLE, result=_result)
    driver = BigQueryDriver()
    driver._client = SimpleNamespace(query=lambda sql, job_config=None: job)
    result = asyncio.run(driver.execute(authored("SELECT id, price FROM t")))
    _assert_arrow_unbuilt(result)
    _assert_rows(result)


@pytest.mark.parametrize("terminal", ["execute", "open_stream"])
def test_bigquery_sends_a_null_and_a_list_with_the_type_the_statement_gives_them(terminal: str):
    """REQ-913: the direct driver types a value that names no type as the engine does, by a dry
    run sent no value, and sends a list as an array."""
    from google.cloud import bigquery

    from provisa.executor.drivers.bigquery import BigQueryDriver
    from provisa.transpiler.bind_style import BIGQUERY, BoundStatement

    sent: list[tuple[bool, list[dict]]] = []

    def query(sql, job_config):
        del sql
        dry = bool(job_config.dry_run)
        sent.append((dry, [p.to_api_repr() for p in job_config.query_parameters]))
        if dry:
            return SimpleNamespace(
                undeclared_query_parameters=[
                    bigquery.ArrayQueryParameter("p1", "STRING", []),
                    bigquery.ScalarQueryParameter("p2", "DATE", None),
                    bigquery.ArrayQueryParameter("p3", "INT64", []),
                ]
            )
        result = SimpleNamespace(schema=[])
        return SimpleNamespace(to_arrow=lambda: _TABLE, result=lambda: result)

    driver = BigQueryDriver()
    driver._client = SimpleNamespace(query=query)
    statement = BoundStatement("SELECT @p1, @p2, @p3", (["a", None], None, []), BIGQUERY)

    async def run() -> None:
        read = await getattr(driver, terminal)(statement)
        if terminal == "open_stream":
            await read.fetch(1)

    asyncio.run(run())

    def listed(name: str, item: str, values: list) -> dict:
        return {
            "name": name,
            "parameterType": {"type": "ARRAY", "arrayType": {"type": item}},
            "parameterValue": {"arrayValues": [{"value": v} for v in values]},
        }

    null_date = {
        "name": "p2",
        "parameterType": {"type": "DATE"},
        "parameterValue": {"value": None},
    }
    assert sent[0] == (True, [])
    ((dry, values),) = sent[1:]
    assert not dry
    assert sorted(values, key=lambda p: p["name"]) == [
        listed("p1", "STRING", ["a", None]),
        null_date,
        listed("p3", "INT64", []),
    ]


# -- the DIRECT terminal -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_direct_terminal_counts_an_arrow_result_without_building_rows():
    from provisa.executor.direct import execute_direct

    def _no_rows(_table):
        raise AssertionError("the DIRECT terminal built rows to count the result")

    arrow = ArrowResult(_TABLE, to_rows=_no_rows)

    async def _execute(*_):
        return arrow

    pool = SimpleNamespace(execute=_execute, dialect_for=lambda _source_id: "bigquery")
    with patch("provisa.executor.direct._retry_budget", return_value=0.0):
        result = await execute_direct(pool, "src1", authored("SELECT id, price FROM t"))  # type: ignore[arg-type]
    assert result is arrow and result._rows is None
