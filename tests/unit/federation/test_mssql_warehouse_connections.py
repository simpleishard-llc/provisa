# Copyright (c) 2026 Kenneth Stott
# Canary: dad5cdee-8137-4798-94c7-6e01f54fb3ca
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Fabric/Synapse runtime runs each statement on a connection of its own (REQ-913, REQ-1905):
an ODBC connection serves one statement at a time, and a served query was refused whenever another
was in flight (integration run 52975288646). The fake server below refuses as the driver does."""

# Requirements: REQ-913, REQ-1905

from __future__ import annotations

import gc
from types import SimpleNamespace
from typing import Any

import pyodbc
import pytest

from provisa.federation import mssql_warehouse_runtime as mwr
from provisa.federation.mssql_warehouse_backend import SynapseBackend


class _Server:
    def __init__(self) -> None:
        self.connections: list[_Conn] = []
        self.refuse = ""

    def connect(self) -> "_Conn":
        self.connections.append(_Conn(self))
        return self.connections[-1]


class _Conn:
    def __init__(self, server: _Server) -> None:
        self.server = server
        self.autocommit = False
        self.closed = False
        self.reading: _Cursor | None = None
        self.uncommitted: list[str] = []
        self.ran: list[str] = []

    def cursor(self) -> "_Cursor":
        return _Cursor(self)

    def commit(self) -> None:
        self.uncommitted.clear()

    def rollback(self) -> None:
        self.uncommitted.clear()

    def close(self) -> None:
        self.closed = True


class _Cursor:
    description = [("id",)]

    def __init__(self, conn: _Conn) -> None:
        self.conn = conn
        self.rows = [(1,), (2,), (3,)]

    def execute(self, sql: str, params: Any = None) -> "_Cursor":
        del params
        if self.conn.reading is not None:
            raise pyodbc.Error(
                "HY000", "[HY000] Connection is busy with results for another command (0)"
            )
        if self.conn.server.refuse and self.conn.server.refuse in sql:
            raise pyodbc.ProgrammingError("42000", "[42000] not supported (15868)")
        self.conn.ran.append(sql)
        if not self.conn.autocommit:
            self.conn.uncommitted.append(sql)
        if sql.startswith("SELECT"):
            self.conn.reading = self
        return self

    def _done(self) -> None:
        if self.conn.reading is self:
            self.conn.reading = None

    def fetchmany(self, size: int) -> list[tuple[int]]:
        chunk, self.rows = self.rows[:size], self.rows[size:]
        if not chunk:
            self._done()
        return chunk

    def fetchall(self) -> list[tuple[int]]:
        self._done()
        return []

    def cancel(self) -> None:
        self._done()

    def close(self) -> None:
        self._done()


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _Server:
    made = _Server()
    monkeypatch.setattr(mwr.MssqlWarehouseRuntime, "_connect", lambda _self: made.connect())
    monkeypatch.setattr(mwr, "_ARROW_CHUNK_ROWS", 1)
    return made


@pytest.fixture
def runtime(server: _Server) -> mwr.MssqlWarehouseRuntime:  # noqa: ARG001 -- its _connect
    return mwr.MssqlWarehouseRuntime(server="s", database="d", engine_name="synapse")


def _checked_out(runtime: mwr.MssqlWarehouseRuntime) -> int:
    return int(runtime._pool.counts()["checked_out"])


def _ids(batches: Any) -> list[int]:
    return [i for batch in batches for i in batch.column(0).to_pylist()]


def test_a_statement_is_answered_while_another_is_read(server, runtime) -> None:
    _schema, first = runtime.run_arrow_stream("SELECT id FROM a")
    assert runtime.run_arrow("SELECT id FROM b").column(0).to_pylist() == [1, 2, 3]
    assert _ids(first) == [1, 2, 3]
    assert _checked_out(runtime) == 0
    assert all(c.autocommit for c in server.connections[1:])


def test_a_read_to_its_end_gives_its_connection_to_the_next(server, runtime) -> None:
    runtime.run_arrow("SELECT id FROM a")
    runtime.run_arrow("SELECT id FROM b")
    assert len(server.connections) == 2  # the landings' own, and one the two reads shared


@pytest.mark.parametrize("begun", [True, False], ids=["part-read", "never-begun"])
def test_a_read_left_before_its_end_closes_its_connection(server, runtime, begun: bool) -> None:
    _schema, batches = runtime.run_arrow_stream("SELECT id FROM a")
    if begun:
        next(batches)
    batches.close()
    del batches
    gc.collect()
    assert _checked_out(runtime) == 0
    assert server.connections[1].closed


def test_a_refused_statement_keeps_no_connection(server, runtime) -> None:
    server.refuse = "nowhere"
    with pytest.raises(pyodbc.ProgrammingError):
        runtime.run_arrow("SELECT id FROM nowhere")
    assert _checked_out(runtime) == 0


def _parquet() -> SimpleNamespace:
    return SimpleNamespace(
        id="p",
        type=SimpleNamespace(value="parquet"),
        path="https://a.dfs.core.windows.net/fs/orders.parquet",
        schema_name="ext",
        table_name="orders",
        federation_hints={},
    )


def test_an_attached_view_is_committed_for_every_connection(server, runtime) -> None:
    """Created in an open transaction on the landings' connection, it was seen by no other, and
    any rollback there dropped it."""
    _schema, batches = runtime.run_arrow_stream("SELECT id FROM a")
    runtime.attach_source(_parquet())
    made = [c for c in server.connections if any("CREATE OR ALTER VIEW" in s for s in c.ran)]
    assert [c.autocommit for c in made] == [True]
    assert _ids(batches) == [1, 2, 3]


def test_a_refused_landing_leaves_no_transaction_open(server, runtime) -> None:
    """Synapse's serverless pool refuses CREATE TABLE, after the schema was made."""
    server.refuse = "CREATE TABLE"
    with pytest.raises(pyodbc.ProgrammingError):
        runtime._land("r", "t", [("id", "integer")], [{"id": 1}], False)
    store = server.connections[0]
    assert store.ran and store.uncommitted == []


def test_a_cache_session_has_a_connection_of_its_own(server, runtime, monkeypatch) -> None:
    backend = SynapseBackend.__new__(SynapseBackend)
    monkeypatch.setattr(backend, "_runtime_for", lambda _state: runtime, raising=False)
    monkeypatch.setattr(backend, "mv_store_broker", lambda _state: None, raising=False)
    _schema, batches = runtime.run_arrow_stream("SELECT id FROM a")
    with backend.isolated_sync(None) as session:
        session.execute("INSERT INTO cached VALUES (1)")
    wrote = [c for c in server.connections if "INSERT INTO cached VALUES (1)" in c.ran]
    assert [c.autocommit for c in wrote] == [True]
    assert _ids(batches) == [1, 2, 3]
    assert _checked_out(runtime) == 0


def test_closing_the_runtime_closes_every_connection(server, runtime) -> None:
    runtime.run_arrow("SELECT id FROM a")
    runtime.close()
    assert [c.closed for c in server.connections] == [True, True]
