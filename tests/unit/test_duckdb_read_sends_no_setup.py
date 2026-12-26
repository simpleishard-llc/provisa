# Copyright (c) 2026 Kenneth Stott
# Canary: 3d7c1e94-52ab-4f0e-8b6d-c19a7e40f258
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A read on the DuckDB engine sends its own statement and nothing else (REQ-2404): the schema its
tables stand in was made when they were attached or copied in, and the engine's settings when its
connection was opened. A read whose settings differ from the engine's (a session's TimeZone, a
ClickHouse table read over HTTP) sends those, on its own cursor."""

# Requirements: REQ-2404

from __future__ import annotations

import asyncio
import datetime
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import duckdb
import pyarrow as pa
import pytest
import sqlglot.expressions as exp

from provisa.core import request_deadline
from provisa.core.session_time_zone import StatementZone, bind_zone, reset_zone
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from tests.bound_statements import duck

_COLUMNS = [("id", "INTEGER"), ("amount", "INTEGER")]
_STORED = 'SELECT id, amount FROM "mat_store"."org_x"."mv_a"'


class _Heard:
    """The engine's connection, or a cursor of it, with every statement sent to it noted."""

    def __init__(self, con: Any, sent: list[str]) -> None:
        self._con, self._sent = con, sent

    def __getattr__(self, name: str) -> Any:
        return getattr(self._con, name)

    def cursor(self) -> _Heard:
        return _Heard(self._con.cursor(), self._sent)

    def execute(self, sql: str, *args: Any) -> Any:
        self._sent.append(sql)
        return self._con.execute(sql, *args)

    def sql(self, sql: str, **kwargs: Any) -> Any:
        self._sent.append(sql)
        return self._con.sql(sql, **kwargs)


def _run(rt: DuckDBFederationRuntime, sql: str) -> list[tuple]:
    return asyncio.run(rt.run(duck(sql))).rows


def _run_sync(rt: DuckDBFederationRuntime, sql: str) -> list[tuple]:
    return list(rt.run_sync(duck(sql)).rows)


def _run_arrow(rt: DuckDBFederationRuntime, sql: str) -> list[tuple]:
    return [tuple(row.values()) for row in rt.run_arrow(duck(sql)).to_pylist()]


def _run_arrow_stream(rt: DuckDBFederationRuntime, sql: str) -> list[tuple]:
    schema, batches = rt.run_arrow_stream(duck(sql))
    return [tuple(r.values()) for r in pa.Table.from_batches(batches, schema=schema).to_pylist()]


_Read = Callable[[DuckDBFederationRuntime, str], list[tuple]]
_READS = [_run, _run_sync, _run_arrow, _run_arrow_stream]
every_read = pytest.mark.parametrize("read", _READS, ids=lambda read: read.__name__[1:])


def _persist(rt: DuckDBFederationRuntime, amount: int) -> None:
    asyncio.run(
        rt.persist_mv_table(
            schema="org_x",
            table="mv_a",
            columns=_COLUMNS,
            rows=[{"id": 1, "amount": amount}],
            persist="replace",
        )
    )


@pytest.fixture
def store(tmp_path) -> str:
    return str(tmp_path / "mat.duckdb")


@pytest.fixture
def runtime(store) -> Iterator[DuckDBFederationRuntime]:
    rt = DuckDBFederationRuntime(materialize_dsn=f"duckdb:///{store}")
    rt.ensure_materialize_attached()
    _persist(rt, 10)
    yield rt
    rt.close()


def _heard(rt: DuckDBFederationRuntime) -> list[str]:
    sent: list[str] = []
    rt._con = _Heard(rt._con, sent)  # type: ignore[assignment]
    return sent


@every_read
def test_a_repeated_read_of_a_stored_table_sends_its_statement_alone(runtime, read: _Read):
    sent = _heard(runtime)
    assert read(runtime, _STORED) == [(1, 10)]
    sent.clear()
    assert read(runtime, _STORED) == [(1, 10)]
    assert len(sent) == 1, sent
    assert sent[0].startswith("SELECT")


@every_read
def test_the_first_read_sends_its_statement_alone_too(runtime, read: _Read):
    sent = _heard(runtime)
    assert read(runtime, "SELECT 1 AS a") == [(1,)]
    assert len(sent) == 1, sent


@pytest.mark.parametrize("call", ["introspect_columns", "sample"])
def test_a_look_at_an_attached_table_makes_its_schema_once(tmp_path, call):
    """The attach makes the schema; the look that follows it does not make it again."""
    path = tmp_path / "t.csv"
    path.write_text("id,name\n1,a\n")
    source = SimpleNamespace(
        id="files",
        type=SimpleNamespace(value="csv"),
        path=str(path),
        schema_name="main",
        table_name="t",
        federation_hints={},
        mapping={},
    )
    rt = DuckDBFederationRuntime()
    sent = _heard(rt)
    try:
        if call == "sample":
            read = lambda table: exp.select(exp.Star()).from_(table)  # noqa: E731
            assert rt.sample(source, read) == [(1, "a")]
        else:
            assert rt.introspect_columns(source) == {"id": "bigint", "name": "varchar"}
    finally:
        rt.close()
    assert sum(s.startswith("CREATE SCHEMA") for s in sent) == 1, sent


def test_every_read_has_the_values_arrow_has_no_type_for(runtime):
    """The lossless export, which each read's cursor was told and the engine now is."""
    sql = (
        "SELECT CAST('01:02:03+05' AS TIMETZ) AS t, "
        "CAST('00000000-0000-0000-0000-000000000007' AS UUID) AS u"
    )
    at = datetime.time(1, 2, 3, tzinfo=datetime.timezone(datetime.timedelta(hours=5)))
    for read in (_run, _run_sync):
        assert read(runtime, sql) == [(at, uuid.UUID(int=7))]
    exported = runtime.run_arrow(duck(sql))
    schema, batches = runtime.run_arrow_stream(duck(sql))
    assert exported.schema == schema
    assert exported.to_pylist() == pa.Table.from_batches(batches, schema=schema).to_pylist()
    # An Arrow client is given the time with its offset, not DuckDB's bare wall clock.
    assert "+05" in str(exported.to_pylist()[0]["t"])


@every_read
def test_a_sessions_time_zone_is_told_to_its_own_read_only(runtime, read: _Read):
    sql = "SELECT CAST(CAST('2024-01-01 00:00:00+00' AS TIMESTAMPTZ) AS TEXT) AS a"
    on_utc = read(runtime, sql)
    sent = _heard(runtime)
    token = bind_zone(StatementZone(shown="Asia/Tokyo", name="Asia/Tokyo"))
    try:
        in_tokyo = read(runtime, sql)
    finally:
        reset_zone(token)
    assert [s for s in sent if s.startswith("SET")] == ["SET SESSION TimeZone = 'Asia/Tokyo'"]
    assert in_tokyo != on_utc
    sent.clear()
    assert read(runtime, sql) == on_utc
    assert len(sent) == 1, sent


def test_a_schema_dropped_underneath_is_made_again_as_a_table_is_copied_in(runtime):
    assert _run_sync(runtime, _STORED) == [(1, 10)]
    runtime._on_instance('DROP SCHEMA "_mat_store_local" CASCADE')
    # The copy went with the schema, and the store has not changed since it was made.
    with pytest.raises(duckdb.CatalogException):
        _run_sync(runtime, _STORED)
    _persist(runtime, 20)
    assert _run_sync(runtime, _STORED) == [(1, 20)]


_OTHER_WORKER = """
import asyncio, sys
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
rt = DuckDBFederationRuntime(materialize_dsn="duckdb:///" + sys.argv[1])
rt.ensure_materialize_attached()
asyncio.run(rt.persist_mv_table(schema="org_x", table="mv_a",
    columns=[("id", "INTEGER"), ("amount", "INTEGER")],
    rows=[{"id": 1, "amount": 30}], persist="replace"))
rt.close()
"""


def test_a_second_workers_write_is_read(runtime, store):
    assert _run_sync(runtime, _STORED) == [(1, 10)]
    subprocess.run([sys.executable, "-c", _OTHER_WORKER, store], check=True, timeout=120)
    assert _run_sync(runtime, _STORED) == [(1, 30)]


def test_an_engine_opened_again_on_its_store_reads_it(runtime, store):
    assert _run_sync(runtime, _STORED) == [(1, 10)]
    runtime.close()
    again = DuckDBFederationRuntime(materialize_dsn=f"duckdb:///{store}")
    try:
        again.ensure_materialize_attached()
        sent = _heard(again)
        assert _run_sync(again, _STORED) == [(1, 10)]
        sent.clear()
        assert _run_sync(again, _STORED) == [(1, 10)]
        assert len(sent) == 1, sent
    finally:
        again.close()


def test_a_read_its_deadline_ends_leaves_the_next_one_whole(runtime):
    endless = (
        "SELECT count(*) AS n FROM range(3000000) AS a(i), range(3000000) AS b(j) "
        "WHERE a.i * b.j % 7 = 3"
    )
    with request_deadline.within(0.3), pytest.raises(TimeoutError):
        _run_arrow(runtime, endless)
    assert _run_arrow(runtime, _STORED) == [(1, 10)]
