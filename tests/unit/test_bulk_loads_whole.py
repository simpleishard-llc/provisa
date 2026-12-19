# Copyright (c) 2026 Kenneth Stott
# Canary: 276404e0-ac59-4427-a35d-fcb4c1f82bb6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A bulk load is written whole or not at all: COPY ... FROM STDIN into a source (REQ-586) and the
events of one ingest request (REQ-335). Against a PostgreSQL server of this session's own and real
SQLite and DuckDB files."""

# Requirements: REQ-335, REQ-586

from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace
from typing import Any

import duckdb
import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from provisa.executor.drivers.duckdb_driver import DuckDBDriver
from provisa.executor.drivers.postgresql import PostgreSQLDriver
from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver
from provisa.executor.pool import SourcePool
from provisa.pgwire import copy_handler
from tests.embedded_pg import DATABASE, PASSWORD, ROLE

_COLUMNS = ["id", "region"]
#: More rows than one batch of any driver holds, the last of them one no source takes: ``id`` is
#: an integer column.
_GOOD = [[str(n), f"r{n}"] for n in range(2500)]
_BAD = [*_GOOD, ["not a number", "x"]]


class _Pg:
    """A table of a PostgreSQL server."""

    schema = "public"
    dialect = "postgres"

    def __init__(self, port: int) -> None:
        self.dsn = f"host=127.0.0.1 port={port} dbname={DATABASE} user={ROLE} password={PASSWORD}"
        self.port = port
        self.sql("DROP TABLE IF EXISTS bulk_load CASCADE")
        self.sql("CREATE TABLE bulk_load (id int, region text)")

    def sql(self, text: str) -> list[tuple]:
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            cur = conn.execute(text)  # type: ignore[call-overload]
            return cur.fetchall() if cur.description else []

    def rows(self) -> list[tuple]:
        return self.sql("SELECT id, region FROM bulk_load ORDER BY id")

    async def driver(self) -> PostgreSQLDriver:
        drv = PostgreSQLDriver()
        await drv.connect("127.0.0.1", self.port, DATABASE, ROLE, PASSWORD, 1, 1)
        return drv


class _Sqlite:
    schema = "main"
    dialect = "sqlite"

    def __init__(self, path: str) -> None:
        self.path = path
        with sqlite3.connect(path) as conn:
            conn.execute(
                "CREATE TABLE bulk_load (id INTEGER NOT NULL, region TEXT, CHECK (typeof(id) = 'integer'))"
            )

    def rows(self) -> list[tuple]:
        with sqlite3.connect(self.path) as conn:
            return conn.execute("SELECT id, region FROM bulk_load ORDER BY id").fetchall()

    async def driver(self) -> SQLAlchemyDriver:
        drv = SQLAlchemyDriver("sqlite")
        await drv.connect("", 0, self.path, "", "")
        return drv


class _DuckDb:
    schema = "main"
    dialect = "duckdb"

    def __init__(self, path: str) -> None:
        self.path = path
        with duckdb.connect(path) as conn:
            conn.execute("CREATE TABLE bulk_load (id INTEGER, region VARCHAR)")

    def rows(self) -> list[tuple]:
        with duckdb.connect(self.path, read_only=True) as conn:
            return conn.execute("SELECT id, region FROM bulk_load ORDER BY id").fetchall()

    async def driver(self) -> DuckDBDriver:
        drv = DuckDBDriver()
        await drv.connect("", 0, self.path, "", "")
        return drv


@pytest.fixture(params=["postgresql", "sqlite", "duckdb"])
def source(request, tmp_path) -> Any:
    if request.param == "postgresql":
        return _Pg(request.getfixturevalue("embedded_postgres").port)
    if request.param == "sqlite":
        return _Sqlite(str(tmp_path / "bulk.sqlite"))
    return _DuckDb(str(tmp_path / "bulk.duckdb"))


@pytest.fixture
def pg(embedded_postgres) -> _Pg:
    return _Pg(embedded_postgres.port)


def _load(
    source: Any,
    rows: list[list],
    monkeypatch: Any,
    columns: list[str] = _COLUMNS,
    table="bulk_load",
) -> int:
    """The write of a COPY ... FROM STDIN of ``rows`` into the source's table."""

    async def _run() -> int:
        pools = SourcePool()
        await pools.add_driver("src", await source.driver(), source.dialect, made_at=0)
        state = SimpleNamespace(source_pools=pools, source_types={"src": "postgresql"})
        monkeypatch.setattr(copy_handler, "state", state)
        try:
            return await copy_handler._insert_rows("src", source.schema, table, columns, rows, None)
        finally:
            await pools.close_all()

    return asyncio.run(_run())


# -- COPY ... FROM STDIN (REQ-586) -----------------------------------------------------------------


def test_a_copy_that_fails_leaves_no_row_behind(source, monkeypatch):
    with pytest.raises(Exception):
        _load(source, _BAD, monkeypatch)
    assert len(source.rows()) == 0


def test_a_copy_writes_every_row(source, monkeypatch):
    rows = [*_GOOD, ["9000", None], ["9001"], ["9002", "a\tb\\c\nd"], ["9003", ""]]
    assert _load(source, rows, monkeypatch) == len(rows)
    assert source.rows()[-4:] == [(9000, None), (9001, None), (9002, "a\tb\\c\nd"), (9003, "")]
    assert len(source.rows()) == len(rows)


def test_postgresql_is_written_by_its_own_copy(pg, monkeypatch):
    written = _copied(monkeypatch)
    _load(pg, _GOOD, monkeypatch)
    assert written == [len(_GOOD)]


@pytest.fixture
def _cut(pg):
    """Tables a COPY would write otherwise than an INSERT does, or not at all."""
    pg.sql("CREATE VIEW bulk_view AS SELECT id, region FROM bulk_load")
    pg.sql("CREATE TABLE bulk_copied (id int, region text)")
    pg.sql("DROP TABLE IF EXISTS bulk_ruled, bulk_secured, bulk_numbered CASCADE")
    pg.sql("CREATE TABLE bulk_ruled (id int, region text)")
    pg.sql(
        "CREATE RULE elsewhere AS ON INSERT TO bulk_ruled "
        "DO ALSO INSERT INTO bulk_copied VALUES (NEW.id, NEW.region)"
    )
    pg.sql("CREATE TABLE bulk_secured (id int, region text)")
    pg.sql("ALTER TABLE bulk_secured ENABLE ROW LEVEL SECURITY")
    pg.sql("CREATE TABLE bulk_numbered (id int GENERATED ALWAYS AS IDENTITY, region text)")
    yield pg
    pg.sql("DROP TABLE bulk_copied, bulk_ruled, bulk_secured, bulk_numbered CASCADE")


def _copied(monkeypatch) -> list[int]:
    """The rows each COPY the driver runs is given, as it runs them."""
    from provisa.executor.drivers import postgresql

    real, written = postgresql._Held.copy_in, []

    def _copy_in(held, copy, rows):
        written.append(len(rows))
        real(held, copy, rows)

    monkeypatch.setattr(postgresql._Held, "copy_in", _copy_in)
    return written


@pytest.mark.parametrize(
    ("table", "holds"),
    [("bulk_view", "bulk_load"), ("bulk_ruled", "bulk_copied"), ("bulk_secured", "bulk_secured")],
)
def test_a_table_a_copy_does_not_write_as_an_insert_does_takes_inserts(
    _cut, table, holds, monkeypatch
):
    written = _copied(monkeypatch)
    with pytest.raises(Exception, match="not a number"):
        _load(_cut, _BAD, monkeypatch, table=table)
    assert _cut.sql(f"SELECT count(*) FROM {holds}") == [(0,)]
    _load(_cut, _GOOD, monkeypatch, table=table)
    assert _cut.sql(f"SELECT count(*) FROM {holds}") == [(len(_GOOD),)]
    assert written == []


def test_a_column_postgresql_numbers_itself_is_refused_a_value_and_left_to_it(_cut, monkeypatch):
    with pytest.raises(Exception, match="cannot insert a non-DEFAULT value"):
        _load(_cut, [["7", "a"]], monkeypatch, table="bulk_numbered")
    _load(_cut, [["a"], ["b"]], monkeypatch, columns=["region"], table="bulk_numbered")
    assert _cut.sql("SELECT id, region FROM bulk_numbered ORDER BY id") == [(1, "a"), (2, "b")]


def test_a_connection_whose_load_failed_writes_the_next_one(pg):
    async def _run() -> None:
        pools = SourcePool()
        await pools.add_driver("src", await pg.driver(), "postgres", made_at=0)  # one connection
        try:
            with pytest.raises(Exception, match="not a number"):
                await pools.now("a test").load("src", "public", "bulk_load", _COLUMNS, _BAD)
            await pools.now("a test").load("src", "public", "bulk_load", _COLUMNS, _GOOD)
        finally:
            await pools.close_all()

    asyncio.run(_run())
    assert len(pg.rows()) == len(_GOOD)


# -- a source that cannot roll back (REQ-586) ------------------------------------------------------


class _Refused(Exception):
    sqlstate = "23505"


def _through_its_server(rows: list[list], refused_from: int) -> tuple[list[int], BaseException]:
    """A load through a source's own pgwire server that refuses its statement ``refused_from``:
    the count of values of each statement it took, and the load's error."""
    from provisa.executor.drivers.pgwire_server import PgwireServerDriver

    taken: list[int] = []

    class _Server(PgwireServerDriver):
        async def execute(self, statement):
            if len(taken) == refused_from:
                raise _Refused("duplicate key")
            taken.append(len(statement.values))

    async def _run() -> None:
        pools = SourcePool()
        await pools.add_driver("sf", _Server(), "postgres", made_at=0)
        await pools.now("a test").load("sf", "sf_sales", "Account", _COLUMNS, rows)

    with pytest.raises(Exception) as failed:
        asyncio.run(_run())
    return taken, failed.value


def test_a_load_a_source_cannot_roll_back_says_rows_may_remain():
    from provisa.executor.drivers.row_load import RowsMayRemain
    from provisa.pgwire.server import _sqlstate_of

    taken, failed = _through_its_server(_GOOD, refused_from=2)
    assert taken == [400, 400]  # 200 rows to a statement, the server's own batch
    assert isinstance(failed, RowsMayRemain)
    assert "duplicate key" in str(failed)
    assert "rows written before the failure may remain" in str(failed)
    assert _sqlstate_of(failed) == "23505"  # the source's own


def test_the_client_is_told_that_rows_may_remain():
    from provisa.pgwire.server import ProvisaHandler

    _, failed = _through_its_server(_GOOD, refused_from=1)
    sent: list[tuple] = []
    handler = ProvisaHandler.__new__(ProvisaHandler)
    handler._deadline = None
    handler._send_pg_error = lambda *said: sent.append(said)  # type: ignore[method-assign]
    handler.send_error(failed, None)
    ((_severity, sqlstate, said, *_),) = sent
    assert sqlstate == "23505"
    assert said.startswith("duplicate key")
    assert "may remain" in said


# -- MySQL and MariaDB through the Rust driver (REQ-586, REQ-2415) ---------------------------------


class _Lent:
    """A lent connection of the Rust MySQL driver, to a table that refuses ``not a number``:
    ``kept``, a table whose engine cannot roll back, says so in a warning on ROLLBACK."""

    no_backslash_escapes = False
    thread_id = 7

    def __init__(self, mode: str, kept: bool) -> None:
        self.mode = mode
        self.kept = kept
        self.sent: list[bytes] = []

    def query(self, sql: bytes) -> Any:  # noqa: ANN401 — a RawResult's stand-in, or None
        from provisa._encoders import mysqlexec

        self.sent.append(sql)
        if sql == b"SELECT @@SESSION.sql_mode":
            return SimpleNamespace(rows=lambda: [(self.mode,)])
        if sql == b"SHOW WARNINGS":
            said = [
                ("Warning", 1196, "Some non-transactional changed tables couldn't be rolled back")
            ]
            return SimpleNamespace(rows=lambda: said if self.kept else [])
        if sql.startswith(b"INSERT") and b"not a number" in sql:
            raise mysqlexec.MySQLError(
                "server", 1366, "Incorrect integer value: 'not a number' for column `id`", "22007"
            )
        return None

    def kill(self) -> None:
        raise AssertionError("no deadline was set")

    def give_back(self) -> None:
        self.given_back = True

    def discard(self) -> None:
        raise AssertionError("a refused statement leaves the connection fit for use")


def _rust_load(mode: str, *, kept: bool = False) -> tuple[_Lent, BaseException]:
    from provisa.executor.drivers.mysql_rust import MySQLRustDriver

    lent = _Lent(mode, kept)
    driver = MySQLRustDriver()
    driver._pool = SimpleNamespace(lend=lambda _wait_s: lent)

    async def _run() -> None:
        pools = SourcePool()
        await pools.add_driver("my", driver, "mysql", made_at=0)
        await pools.now("a test").load("my", "provisa", "bulk_load", _COLUMNS, _BAD)

    with pytest.raises(Exception) as failed:
        asyncio.run(_run())
    return lent, failed.value


def _inserts(lent: _Lent) -> list[bytes]:
    return [sql for sql in lent.sent if sql.startswith(b"INSERT")]


def test_a_rust_mysql_load_is_one_transaction_rolled_back_on_the_sources_refusal():
    import pymysql.err

    from provisa.executor.drivers.row_load import RowsMayRemain

    lent, failed = _rust_load("STRICT_TRANS_TABLES")
    assert type(failed) is pymysql.err.DataError and not isinstance(failed, RowsMayRemain)
    assert failed.args == (1366, "Incorrect integer value: 'not a number' for column `id`")
    rest = [sql for sql in lent.sent if not sql.startswith(b"INSERT")]
    assert rest == [
        b"SELECT @@SESSION.sql_mode",
        b"SET SESSION sql_mode = 'STRICT_TRANS_TABLES,STRICT_ALL_TABLES'",
        b"START TRANSACTION",
        b"ROLLBACK",
        b"SHOW WARNINGS",
        b"SET SESSION sql_mode = 'STRICT_TRANS_TABLES'",
    ]
    assert len(_inserts(lent)) < len(_BAD)  # many rows to a statement
    assert lent.given_back


def test_a_rust_mysql_load_into_a_table_that_cannot_roll_back_says_rows_may_remain():
    from provisa.executor.drivers.row_load import RowsMayRemain

    _, failed = _rust_load("STRICT_TRANS_TABLES", kept=True)
    assert isinstance(failed, RowsMayRemain)
    assert "Incorrect integer value" in str(failed) and "may remain" in str(failed)


def test_a_rust_mysql_load_in_a_session_with_no_strict_mode_writes_a_row_to_a_statement():
    lent, _ = _rust_load("")
    assert len(_inserts(lent)) == len(_BAD)
    assert b"SET SESSION sql_mode = ''" == lent.sent[-1]


# -- what one statement holds ----------------------------------------------------------------------


def test_a_batch_is_cut_at_each_limit_and_a_row_is_never_split():
    from provisa.executor.drivers.row_load import BatchLimits, RowLoad

    def _cut_at(loaded: list[list], /, **limits: int) -> list[int]:
        load = RowLoad("s", "t", _COLUMNS, loaded, lower=None, style=None)  # type: ignore[arg-type]
        return [len(batch) for batch in load.batches(BatchLimits(**limits))]

    rows = [["1", "ab"]] * 5
    assert _cut_at(rows) == [5]
    assert _cut_at(rows, rows=2) == [2, 2, 1]
    assert _cut_at(rows, values=6) == [3, 2]
    assert _cut_at(rows, values=1) == [1] * 5
    assert _cut_at(rows, characters=22) == [2, 2, 1]  # 11 to a row: 3 characters and 4 a value
    assert _cut_at([["1", "x" * 100], *rows[:1]], characters=22) == [1, 1]
    assert _cut_at([]) == []


# -- the events of one ingest request (REQ-335) ----------------------------------------------------

_INGESTED = [{"column_name": "id"}, {"column_name": "region"}]


class _Ingest:
    def __init__(self, client: TestClient, source: Any, engine: Any) -> None:
        self.client = client
        self.engine = engine
        self.rows = source.rows

    def post(self, body: Any) -> Any:
        return self.client.post("/data/ingest/src/bulk_load", json=body)


@pytest.fixture(params=["postgresql", "sqlite"])
def ingest(request, tmp_path, monkeypatch):
    from provisa.api.app import state
    from provisa.ingest.router import router

    source: Any
    if request.param == "postgresql":
        source = _Pg(request.getfixturevalue("embedded_postgres").port)
        source.sql(
            "ALTER TABLE bulk_load ADD _received_at timestamptz, ADD _updated_at timestamptz"
        )
        engine = create_engine(
            f"postgresql+psycopg://{ROLE}:{PASSWORD}@127.0.0.1:{source.port}/{DATABASE}"
        )
    else:
        source = _Sqlite(str(tmp_path / "ingest.sqlite"))
        with sqlite3.connect(source.path) as conn:
            conn.execute("ALTER TABLE bulk_load ADD COLUMN _received_at TEXT")
            conn.execute("ALTER TABLE bulk_load ADD COLUMN _updated_at TEXT")
        engine = create_engine(f"sqlite:///{source.path}")
    monkeypatch.setattr(state, "ingest_tables", {"src": {"bulk_load": _INGESTED}}, raising=False)
    monkeypatch.setattr(state, "ingest_engines", {"src": engine}, raising=False)
    app = FastAPI()
    app.include_router(router)
    yield _Ingest(TestClient(app, raise_server_exceptions=False), source, engine)
    engine.dispose()


def _events(count: int) -> list[dict]:
    return [{"id": n, "region": f"r{n}"} for n in range(count)]


def test_a_post_that_cannot_be_saved_whole_saves_none_of_it(ingest):
    answer = ingest.post([*_events(1500), {"id": "not a number", "region": "x"}])
    assert answer.status_code >= 400
    assert len(ingest.rows()) == 0


def test_a_post_with_an_item_that_is_no_object_fails_naming_its_position(ingest):
    answer = ingest.post([{"id": 1, "region": "a"}, {"id": 2, "region": "b"}, "three"])
    assert answer.status_code == 400
    assert "item 3" in answer.json()["detail"]
    assert len(ingest.rows()) == 0


def test_a_post_of_one_value_that_is_no_object_fails(ingest):
    assert ingest.post("three").status_code == 400
    assert len(ingest.rows()) == 0


def test_a_post_saves_every_event(ingest):
    answer = ingest.post(_events(2500))
    assert (answer.status_code, answer.json()) == (202, {"status": "accepted", "inserted": "2500"})
    assert ingest.rows() == [(n, f"r{n}") for n in range(2500)]


def test_a_subscription_gives_every_event_of_a_post_longer_than_its_page(ingest):
    """The events of one post carry one time: the page a poll reads ends with it, not inside it."""
    from datetime import datetime, timezone

    from provisa.ingest.provider import IngestPollingProvider

    assert ingest.post(_events(250)).status_code == 202
    since = datetime(2000, 1, 1, tzinfo=timezone.utc)
    page = asyncio.run(IngestPollingProvider(ingest.engine)._poll("bulk_load", since))
    assert [row["id"] for row in page] == list(range(250))
