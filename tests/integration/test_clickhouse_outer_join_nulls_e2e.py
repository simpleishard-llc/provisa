# Copyright (c) 2026 Kenneth Stott
# Canary: 2c9e5b07-4a13-4f8d-8e61-d05f7ab3c924
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ClickHouse answers NULL for the side of an outer join that has no matching row, as PostgreSQL
does (its own default is 0 or an empty string): the engine over HTTP, over native TCP and embedded
(chdb), and a ClickHouse source. And the engine writes over native TCP on a server."""

# Requirements: REQ-912, REQ-986, REQ-2281

from __future__ import annotations

import datetime
import os
from collections.abc import Iterator
from contextlib import closing
from types import SimpleNamespace
from urllib.parse import quote

import clickhouse_connect
import pytest
from sqlglot import parse_one

from provisa.core.session_time_zone import StatementZone, bind_zone, reset_zone
from provisa.executor.drivers.clickhouse import ClickHouseDriver
from provisa.federation.clickhouse_runtime import TYPED_PARAMETERS, ClickHouseFederationRuntime
from provisa.federation.execution_auth import run_as_system
from provisa.transpiler.bind_style import BindStyle, BoundStatement
from tests.bound_statements import bound, ch_authored

pytestmark = [pytest.mark.integration, pytest.mark.requires_clickhouse_26]

_HOST = os.environ.get("CLICKHOUSE_HOST", "localhost")
_USER = os.environ.get("CLICKHOUSE_USER", "default")
DB = "outer_join_nulls"

_SEED = (
    f"DROP DATABASE IF EXISTS {DB}",
    f"CREATE DATABASE {DB}",
    f"CREATE TABLE {DB}.l (k Int32, name String) ENGINE = MergeTree ORDER BY k",
    f"CREATE TABLE {DB}.r (k Int32, n Int32, s String, d Date, u UUID) "
    "ENGINE = MergeTree ORDER BY k",
    f"INSERT INTO {DB}.l VALUES (1, 'one'), (2, 'two')",
    f"INSERT INTO {DB}.r VALUES (1, 10, 'ten', '2026-01-02', '{'1' * 8}-1111-1111-1111-{'1' * 12}'),"
    f" (3, 30, 'thirty', '2026-01-03', '{'3' * 8}-3333-3333-3333-{'3' * 12}')",
    # A view of the source's owner, made under ClickHouse's own default.
    f"CREATE VIEW {DB}.own_view AS SELECT l.k AS k, r.n AS n FROM {DB}.l AS l "
    f"LEFT JOIN {DB}.r AS r ON l.k = r.k",
)

_DAY1, _DAY3 = datetime.date(2026, 1, 2), datetime.date(2026, 1, 3)
_ONE, _THREE = (1, "one", 1, 10, "ten", _DAY1), (None, None, 3, 30, "thirty", _DAY3)
_TWO = (2, "two", None, None, None, None)

#: Each outer join of the two tables, and PostgreSQL's answer.
_JOINED = {
    side: (
        f"SELECT l.k AS lk, l.name, r.k AS rk, r.n, r.s, r.d FROM {DB}.l AS l "
        f"{side} JOIN {DB}.r AS r ON l.k = r.k ORDER BY COALESCE(l.k, r.k)",
        rows,
    )
    for side, rows in (
        ("LEFT", [_ONE, _TWO]),
        ("RIGHT", [_ONE, _THREE]),
        ("FULL", [_ONE, _TWO, _THREE]),
    )
}
#: The rows of the left table that no row of the right one matches.
_JOINED["anti"] = (
    f"SELECT l.k FROM {DB}.l AS l LEFT JOIN {DB}.r AS r ON l.k = r.k WHERE r.k IS NULL",
    [(2,)],
)
_RIGHT = {name: rows for name, (_, rows) in _JOINED.items()}


def _password() -> str:
    return os.environ.get("CLICKHOUSE_PASSWORD", "")


def _port() -> int:
    return int(os.environ["CLICKHOUSE_26_PORT"])


def _url(scheme: str) -> str:
    if scheme == "chdb":
        return "chdb://"
    port = _port() if scheme == "clickhouse" else int(os.environ["CLICKHOUSE_26_NATIVE_PORT"])
    return f"{scheme}://{quote(_USER, safe='')}:{quote(_password(), safe='')}@{_HOST}:{port}"


def _asked(sql: str, style: BindStyle = TYPED_PARAMETERS) -> BoundStatement:
    return bound(sql, style=style, dialect="clickhouse")


@pytest.mark.parametrize("scheme", ["clickhouse", "clickhouse+native", "chdb"])
def test_the_engine_answers_null_for_a_row_with_no_match(scheme):
    with closing(ClickHouseFederationRuntime.from_url(_url(scheme))) as runtime:
        backend = runtime._backend
        for statement in _SEED:
            backend.command(statement)
        # The rows read, which native TCP has and run_sync's Arrow read is not.
        answers = {
            name: [tuple(row) for row in backend.query(*runtime._driven(_asked(sql)))[0]]
            for name, (sql, _) in _JOINED.items()
        }
        if scheme != "clickhouse+native":  # which has no Arrow
            streamed = {
                name: [tuple(row) for row in runtime.run_sync(_asked(sql)).rows]
                for name, (sql, _) in _JOINED.items()
            }
            assert streamed == _RIGHT
        # What a statement writes of such a row is NULL too.
        backend.command(
            f"CREATE TABLE {DB}.kept (k Int32, n Nullable(Int32)) ENGINE = MergeTree ORDER BY k"
        )
        written = _asked(
            f"INSERT INTO {DB}.kept (k, n) "
            f"SELECT l.k, r.n FROM {DB}.l AS l LEFT JOIN {DB}.r AS r ON l.k = r.k"
        )
        backend.write(*runtime._driven(written))
        kept = backend.query(f"SELECT k, n FROM {DB}.kept ORDER BY k")[0]
        backend.command(f"DROP DATABASE {DB}")
    assert answers == _RIGHT
    assert kept == [(1, 10), (2, None)]


@pytest.fixture
def seeded() -> Iterator[None]:
    client = clickhouse_connect.get_client(
        host=_HOST, port=_port(), username=_USER, password=_password()
    )
    with closing(client):
        for statement in _SEED:
            client.command(statement)
        yield
        client.command(f"DROP DATABASE {DB}")


async def _each_read(driver: ClickHouseDriver, sql: str) -> dict[str, list[tuple]]:
    """The rows of ``sql`` by each read of a source."""
    statement = _asked(sql, ClickHouseDriver.bind_style)

    def of(table) -> list[tuple]:
        return [tuple(row.values()) for row in table.to_pylist()]

    stream = await driver.open_stream(statement)
    fetched: list[tuple] = []
    try:
        while (batch := await stream.fetch_arrow()) is not None:
            fetched += of(batch)
    finally:
        await stream.close()
    return {
        "execute": [tuple(row) for row in (await driver.execute(statement)).rows],
        "execute_arrow": of(await driver.execute_arrow(statement)),
        "iter_arrow_batches": [
            row for batch in driver.iter_arrow_batches(statement) for row in of(batch)
        ],
        "open_stream": fetched,
    }


@pytest.mark.asyncio
async def test_a_source_answers_null_for_a_row_with_no_match(seeded):
    driver = ClickHouseDriver()
    await driver.connect(_HOST, _port(), "default", _USER, _password())
    try:
        for name, (sql, rows) in _JOINED.items():
            answers = await _each_read(driver, sql)
            assert answers == dict.fromkeys(answers, rows), name
        # A UUID is read by the type DESCRIBE gives its column.
        uuids = (
            await driver.execute(
                _asked(
                    f"SELECT r.u FROM {DB}.l AS l LEFT JOIN {DB}.r AS r ON l.k = r.k ORDER BY l.k",
                    ClickHouseDriver.bind_style,
                )
            )
        ).rows
        assert [None if row[0] is None else str(row[0]) for row in uuids] == [
            f"{'1' * 8}-1111-1111-1111-{'1' * 12}",
            None,
        ]
        # The owner's view was made without the setting: ClickHouse refuses it under it (Code 80).
        view = await _each_read(driver, f"SELECT k, n FROM {DB}.own_view ORDER BY k")
        assert view == dict.fromkeys(view, [(1, 10), (2, 0)])
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_a_write_to_a_source_keeps_null_for_a_row_with_no_match(seeded):
    driver = ClickHouseDriver()
    await driver.connect(_HOST, _port(), "default", _USER, _password())

    async def run(sql: str) -> list[tuple]:
        answer = await driver.execute(_asked(sql, ClickHouseDriver.bind_style))
        return [tuple(row) for row in answer.rows]

    client = clickhouse_connect.get_client(
        host=_HOST, port=_port(), username=_USER, password=_password()
    )
    with closing(client):
        client.command(
            f"CREATE TABLE {DB}.kept (k Int32, n Nullable(Int32)) ENGINE = MergeTree ORDER BY k"
        )
    try:
        await run(
            f"INSERT INTO {DB}.kept (k, n) "
            f"SELECT l.k, r.n FROM {DB}.l AS l LEFT JOIN {DB}.r AS r ON l.k = r.k"
        )
        assert await run(f"SELECT k, n FROM {DB}.kept ORDER BY k") == [(1, 10), (2, None)]
    finally:
        await driver.close()


@pytest.fixture
def native(monkeypatch, bind_org) -> Iterator[SimpleNamespace]:
    """The engine ``clickhouse-server`` selects, on a real server over native TCP."""
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.federation.engine import build_engine
    from provisa.federation.runtime import EngineRuntime

    bind_org("clickhouse_native_writes")
    connection = ClickHouseFederationRuntime.from_url(_url("clickhouse+native"))
    engine = build_engine("clickhouse-server")
    monkeypatch.setattr(engine.backend, "_runtime_for", lambda state: connection)
    monkeypatch.setattr(engine.backend, "_store_runtime", lambda: connection)
    state = SimpleNamespace(
        view_sql_map={}, active_org_id="clickhouse_native_writes", source_types={}
    )
    runtime = EngineRuntime(engine, state)
    state.federation_engine = runtime
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    command = connection._backend.command
    replicas = runtime.replica_address(
        source_id=DERIVED_SOURCE_ID, schema_name="x", table_name="x"
    ).schema
    for database in (DB, replicas):
        command(f'DROP DATABASE IF EXISTS "{database}"')
        command(f'CREATE DATABASE "{database}"')

    async def run(sql: str, values: tuple = ()):
        physical = runtime.engine_physical(parse_one(sql, read="postgres"))
        return await run_as_system(runtime, physical, "test", values)

    yield SimpleNamespace(
        command=command,
        replicas=replicas,
        rows=lambda sql: connection._backend.query(sql)[0],
        run=run,
        write=connection.run_arrow,
    )
    for database in (DB, replicas):
        command(f'DROP DATABASE IF EXISTS "{database}"')
    connection.close()


@pytest.mark.asyncio
async def test_an_insert_over_native_tcp_writes_its_rows(native):
    native.command(f"CREATE TABLE {DB}.t (k Int32, v String) ENGINE = MergeTree ORDER BY k")
    written = await native.run(f"INSERT INTO {DB}.t (k, v) VALUES (1, 'a'), (2, 'b')")
    assert (written.rows, list(written.column_names)) == ([], [])
    await native.run(f"INSERT INTO {DB}.t (k, v) SELECT k + 2, v FROM {DB}.t")
    await native.run(f"INSERT INTO {DB}.t (k, v) VALUES ($1, $2)", (5, "it's"))
    assert native.rows(f"SELECT k, v FROM {DB}.t ORDER BY k") == [
        (1, "a"),
        (2, "b"),
        (3, "a"),
        (4, "b"),
        (5, "it's"),
    ]


@pytest.mark.asyncio
async def test_a_long_insert_over_native_tcp_writes_its_row(native):
    """Longer than the 256 KiB the server parses unless told otherwise."""
    native.command(f"CREATE TABLE {DB}.t (k Int32, v String) ENGINE = MergeTree ORDER BY k")
    await native.run(f"INSERT INTO {DB}.t (k, v) SELECT 1, '{'x' * 300_000}'")
    assert native.rows(f"SELECT k, length(v) FROM {DB}.t") == [(1, 300_000)]


def test_a_write_over_native_tcp_runs_in_the_requests_zone(native):
    native.command(f"CREATE TABLE {DB}.t (k Int32, zone String) ENGINE = MergeTree ORDER BY k")
    token = bind_zone(StatementZone("Asia/Tokyo", name="Asia/Tokyo"))
    try:
        # ClickHouse's own timezone(), in a statement of its own SQL.
        native.write(ch_authored(f"INSERT INTO {DB}.t (k, zone) SELECT 1, timezone()"))
    finally:
        reset_zone(token)
    assert native.rows(f"SELECT k, zone FROM {DB}.t") == [(1, "Asia/Tokyo")]


@pytest.mark.asyncio
async def test_an_update_and_a_delete_over_native_tcp_leave_their_rows(native):
    """An UPDATE of a table in a replicas schema is its rows written again beside it, and a joined
    one leaves a row with no match as it is."""
    table, staged = f'"{native.replicas}".hub', f'"{native.replicas}".staged'
    native.command(
        f"CREATE TABLE {table} (k Int32, v Nullable(String)) ENGINE = MergeTree ORDER BY k"
    )
    native.command(f"CREATE TABLE {staged} (k Int32, v String) ENGINE = MergeTree ORDER BY k")
    await native.run(f"INSERT INTO {table} (k, v) VALUES (1, 'a'), (2, 'b'), (3, 'c')")
    await native.run(f"INSERT INTO {staged} (k, v) VALUES (2, 'new')")
    await native.run(f"UPDATE {table} SET v = $1 WHERE k = 1", ("set",))
    await native.run(f"UPDATE {table} SET v = s.v FROM {staged} AS s WHERE hub.k = s.k")
    assert native.rows(f"SELECT k, v FROM {table} ORDER BY k") == [
        (1, "set"),
        (2, "new"),
        (3, "c"),
    ]
    await native.run(f"DELETE FROM {table} WHERE k = 3")
    assert native.rows(f"SELECT k, v FROM {table} ORDER BY k") == [(1, "set"), (2, "new")]
