# Copyright (c) 2026 Kenneth Stott
# Canary: d84b1f60-7e2c-49a3-b5d8-13c6a0f9e274
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281: an entity's rows of a link table replaced in one step on real stores: a reader on a
connection of its own, reading all the while, is served the rows before or the rows after, never
none and never some. PostgreSQL (the store of the PostgreSQL and Trino engines, and of a DuckDB
engine over it) takes one transaction, ClickHouse one ``REPLACE PARTITION``."""

# Requirements: REQ-2281

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterator
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlglot import exp

from provisa.core.database import create_engine_from_url
from provisa.entities.sql_tree import create_table
from provisa.federation.placed_rows import PlacedRows, commit_in_store, rows_replaced_by

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

SCHEMA = "placed_rows_on_stores"
COLUMNS = (("entity", "TEXT"), ("name", "TEXT"))
ROWS = 2000
ROUNDS = 25


def _placed(stage: str) -> PlacedRows:
    rows = exp.select("entity", "name").from_(exp.table_(stage, db=SCHEMA, quoted=True))
    return PlacedRows(exp.table_("links", db=SCHEMA, quoted=True), COLUMNS, "entity", "party", rows)


class _Reader(threading.Thread):
    """Every state ``read`` is served until stopped."""

    def __init__(self, read: Callable[[], tuple]) -> None:
        super().__init__(daemon=True)
        self._read, self._ended = read, threading.Event()
        self.seen: list[tuple] = []
        self.failed: BaseException | None = None

    def run(self) -> None:
        try:
            while not self._ended.is_set():
                self.seen.append(self._read())
        except BaseException as exc:  # reported by ``stop`` on the test's own thread
            self.failed = exc

    def stop(self) -> None:
        self._ended.set()
        self.join(60)
        if self.failed is not None:
            raise self.failed


#: What a reader is served of the entity: its rows, and of how many builds they are.
STATE = (
    f"SELECT count(*), count(DISTINCT substring(name, 1, 1)) FROM {SCHEMA}.links "
    "WHERE entity = 'party'"
)


@pytest.fixture
def postgres() -> Iterator[SimpleNamespace]:
    dsn = f"postgresql://provisa:provisa@localhost:{os.environ['PG_PORT']}/provisa"
    engine = create_engine_from_url(dsn).execution_options(isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.exec_driver_sql(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        conn.exec_driver_sql(f"CREATE SCHEMA {SCHEMA}")
        for table in ("links", "stage_a", "stage_b"):
            conn.exec_driver_sql(f"CREATE TABLE {SCHEMA}.{table} (entity TEXT, name TEXT)")
        for table, tag in (("links", "a"), ("stage_a", "a"), ("stage_b", "b")):
            conn.exec_driver_sql(
                f"INSERT INTO {SCHEMA}.{table} SELECT 'party', '{tag}' || i "
                f"FROM generate_series(1, {ROWS}) i"
            )
        conn.exec_driver_sql(f"INSERT INTO {SCHEMA}.links VALUES ('site', 'kept')")
    yield SimpleNamespace(dsn=dsn, engine=engine)
    with engine.connect() as conn:
        conn.exec_driver_sql(f"DROP SCHEMA {SCHEMA} CASCADE")
    engine.dispose()


async def test_a_postgresql_reader_is_served_the_rows_before_or_after(postgres):
    def one(sql: str) -> tuple:
        with postgres.engine.connect() as conn:
            return tuple(conn.exec_driver_sql(sql).one())

    reader = _Reader(lambda: one(STATE))
    reader.start()
    for n in range(ROUNDS):
        commit_in_store(postgres.dsn, [_placed("stage_b" if n % 2 == 0 else "stage_a")])
    reader.stop()
    assert set(reader.seen) == {(ROWS, 1)}
    with pytest.raises(sa.exc.ProgrammingError, match="no_such_stage"):
        commit_in_store(postgres.dsn, [_placed("no_such_stage")])
    assert one(STATE) == (ROWS, 1)
    assert one(f"SELECT name FROM {SCHEMA}.links WHERE entity = 'site'") == ("kept",)


@pytest.fixture
def clickhouse(monkeypatch) -> Iterator[SimpleNamespace]:
    """The ClickHouse engine on a server, its links created as an entity's link table is."""
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
    from provisa.federation.engine import build_clickhouse_engine
    from provisa.federation.runtime import EngineRuntime

    def server() -> ClickHouseFederationRuntime:
        return ClickHouseFederationRuntime.server(
            host=os.environ["CLICKHOUSE_HOST"],
            port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
            username=os.environ.get("CLICKHOUSE_USER", "default"),
            password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        )

    store, reader = server(), server()
    engine = build_clickhouse_engine()
    monkeypatch.setattr(engine.backend, "_runtime_for", lambda state: store)
    monkeypatch.setattr(engine.backend, "_store_runtime", lambda: store)
    state = SimpleNamespace(view_sql_map={}, active_org_id="acme", source_types={})
    runtime = EngineRuntime(engine, state)
    state.federation_engine = runtime
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    command = store._backend.command
    command(f"DROP DATABASE IF EXISTS {SCHEMA}")
    command(f"CREATE DATABASE {SCHEMA}")
    for table in ("links", "stage_a", "stage_b"):
        create = create_table(exp.table_(table, db=SCHEMA, quoted=True), COLUMNS)
        if table == "links":
            create = rows_replaced_by(create, "entity")
        command(runtime.render(runtime.engine_physical(create)))
    for table, tag in (("links", "a"), ("stage_a", "a"), ("stage_b", "b")):
        command(
            f"INSERT INTO {SCHEMA}.{table} SELECT 'party', concat('{tag}', toString(number)) "
            f"FROM numbers({ROWS})"
        )
    command(f"INSERT INTO {SCHEMA}.links VALUES ('site', 'kept')")
    yield SimpleNamespace(runtime=runtime, one=lambda sql: tuple(reader._backend.query(sql)[0][0]))
    command(f"DROP DATABASE {SCHEMA}")
    reader.close()
    store.close()


@pytest.mark.requires_clickhouse
async def test_a_clickhouse_reader_is_served_the_rows_before_or_after(clickhouse):
    reader = _Reader(lambda: clickhouse.one(STATE))
    reader.start()
    for n in range(ROUNDS):
        placed = [_placed("stage_b" if n % 2 == 0 else "stage_a")]
        await clickhouse.runtime.place_rows(placed, reason="test")
    reader.stop()
    assert set(reader.seen) == {(ROWS, 1)}
    with pytest.raises(Exception, match="no_such_stage"):
        await clickhouse.runtime.place_rows([_placed("no_such_stage")], reason="test")
    assert clickhouse.one(STATE) == (ROWS, 1)
    assert clickhouse.one(f"SELECT name FROM {SCHEMA}.links WHERE entity = 'site'") == ("kept",)
