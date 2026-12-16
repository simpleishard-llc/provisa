# Copyright (c) 2026 Kenneth Stott
# Canary: 6a2d9f41-c8e7-4b35-9f10-7e4b2c5a8d93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration, issue #430: on the pg engine a ClickHouse Date column compared with a constant
``date + interval`` answers. PostgreSQL folds the sum to a timestamp that pg_clickhouse pushes as
the text '1995-01-01 00:00:00', which ClickHouse cannot read as a Date (TPC-H Q12, Q15, Q20); the
pg engine's lowering compares the column with the typed date instead. An embedded Postgres attached
to a real ClickHouse server, joined to a local table as TPC-H Q12 joins orders and lineitem."""

from __future__ import annotations

import datetime
import os
from types import SimpleNamespace

import psycopg2
import pytest

pytestmark = [pytest.mark.integration, pytest.mark.requires_clickhouse]

clickhouse_connect = pytest.importorskip("clickhouse_connect")

from provisa.compiler.naming import live_view_schema  # noqa: E402
from provisa.federation.pg_backend import PgBackend  # noqa: E402
from provisa.federation.pg_runtime import PgFederationRuntime  # noqa: E402
from provisa.transpiler.bind_style import DIALECT  # noqa: E402
from provisa.transpiler.transpile import Lowered  # noqa: E402
from tests.embedded_pg import start_local_postgres  # noqa: E402

_LINES = "itest_pg_date_bounds_lineitem"
_LOCAL = "itest_date_bounds_local"
_CATALOG = "ch_date_bounds_src"
_START = datetime.date(1993, 6, 1)
_DAYS = 1000


def _client():
    return clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ["CLICKHOUSE_PORT"]),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
    )


def _source() -> SimpleNamespace:
    return SimpleNamespace(
        id="ch-date-bounds-src",
        catalog=_CATALOG,
        type=SimpleNamespace(value="clickhouse"),
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ["CLICKHOUSE_PORT"]),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        database="default",
        federation_hints={},
        schema_name="default",
        table_name=_LINES,
    )


@pytest.fixture
def clickhouse():
    client = _client()
    client.command(f"DROP TABLE IF EXISTS {_LINES}")
    client.command(
        f"CREATE TABLE {_LINES} (l_orderkey Int32, l_receiptdate Date, l_shipdate Date) "
        "ENGINE = MergeTree ORDER BY l_orderkey"
    )
    rows = [
        [key, _START + datetime.timedelta(days=key), _START + datetime.timedelta(days=key - 3)]
        for key in range(_DAYS)
    ]
    client.insert(_LINES, rows, column_names=["l_orderkey", "l_receiptdate", "l_shipdate"])
    yield client
    client.command(f"DROP TABLE IF EXISTS {_LINES}")
    client.close()


@pytest.fixture
def engine(clickhouse):
    pg = start_local_postgres(fdws=True)
    conn = psycopg2.connect(pg.dsn())
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f"CREATE SCHEMA {_LOCAL}")
        cur.execute(f"CREATE TABLE {_LOCAL}.orders (o_orderkey int PRIMARY KEY)")
        cur.execute(f"INSERT INTO {_LOCAL}.orders SELECT generate_series(0, %s)", (_DAYS - 1,))
    conn.close()
    rt = PgFederationRuntime(engine_dsn=pg.dsn())
    rt.attach_source(_source())
    yield rt
    rt.close()
    pg.stop()


def _expected(low: datetime.date, high: datetime.date, column: int) -> int:
    """The rows whose date ``column`` (1 receipt, 2 ship) is in ``[low, high)``."""
    days = [
        _START + datetime.timedelta(days=key - (3 if column == 2 else 0)) for key in range(_DAYS)
    ]
    return sum(1 for day in days if low <= day < high)


@pytest.mark.parametrize(
    ("column", "bound", "low", "high"),
    [
        # TPC-H Q12's bound
        (
            "l_receiptdate",
            "interval '1' year",
            datetime.date(1994, 1, 1),
            datetime.date(1995, 1, 1),
        ),
        # TPC-H Q15's bound
        ("l_shipdate", "interval '3' month", datetime.date(1994, 1, 1), datetime.date(1994, 4, 1)),
    ],
)
def test_a_clickhouse_date_against_a_date_plus_an_interval_answers_on_the_pg_engine(
    engine, column, bound, low, high
):
    attached = live_view_schema(_CATALOG, "default").lower()
    sql = (
        f"SELECT count(*) FROM {_LOCAL}.orders o, {attached}.{_LINES} l "
        f"WHERE o.o_orderkey = l.l_orderkey AND l.{column} >= date '{low.isoformat()}' "
        f"AND l.{column} < date '{low.isoformat()}' + {bound}"
    )
    backend = PgBackend(SimpleNamespace(native_store="postgres", name="postgres"))
    tree = backend.lower_physical(sql, generated=False)
    statement = Lowered(tree, "postgres").bound(DIALECT, [])
    assert "INTERVAL" not in statement.text.upper()

    rows = engine.run_sync(statement).rows

    assert rows[0][0] == _expected(low, high, 1 if column == "l_receiptdate" else 2)
    assert rows[0][0] > 0
