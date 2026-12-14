# Copyright (c) 2026 Kenneth Stott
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
        await pools.add_driver("src", await source.driver(), source.dialect)
        state = SimpleNamespace(source_pools=pools, source_types={"src": "postgresql"})
        monkeypatch.setattr(copy_handler, "state", state)
        try:
            return await copy_handler._insert_rows("src", source.schema, table, columns, rows)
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


# -- the events of one ingest request (REQ-335) ----------------------------------------------------

_INGESTED = [{"column_name": "id"}, {"column_name": "region"}]


class _Ingest:
    def __init__(self, client: TestClient, source: Any) -> None:
        self.client = client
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
    yield _Ingest(TestClient(app, raise_server_exceptions=False), source)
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
