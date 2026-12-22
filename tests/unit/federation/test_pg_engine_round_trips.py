# Copyright (c) 2026 Kenneth Stott
# Canary: 1672b17f-2a44-46ec-bb9d-0a526ef0abcf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How many times the PostgreSQL engine's read waits on the engine (REQ-1895, REQ-1217). A read
whose own LIMIT keeps it within one batch is one query, and the wipe that gives its connection
back clean one more; any other read streams through a server-side cursor and asks for no batch
after a short one. Counted on the wire: every query message the runtime's connections send to a
real PostgreSQL, through a relay that reads the frontend's messages."""

# Requirements: REQ-1895, REQ-1217

from __future__ import annotations

import socket
import struct
import threading
from collections.abc import Iterator

import psycopg2.extensions
import pytest

import provisa.federation.pg_runtime as pg_runtime
from provisa.federation.pg_runtime import PgFederationRuntime
from tests.bound_statements import pg

pytestmark = pytest.mark.unit

#: The startup-phase requests that carry no message type byte, and are answered before the
#: startup message itself (SSLRequest, GSSENCRequest).
_UNTYPED = {80877103, 80877104}


class _Relay:
    """A TCP relay in front of ``port`` that counts the frontend's query messages: each simple
    query (``Q``) and each extended-protocol ``Sync`` (``S``) is one wait on the server."""

    def __init__(self, port: int) -> None:
        self._upstream = port
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self._lock = threading.Lock()
        self.queries: list[bytes] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            server = socket.create_connection(("127.0.0.1", self._upstream))
            threading.Thread(target=self._frontend, args=(client, server), daemon=True).start()
            threading.Thread(target=self._pump, args=(server, client), daemon=True).start()

    @staticmethod
    def _pump(source: socket.socket, sink: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                sink.sendall(data)
        except OSError:
            pass
        finally:
            sink.close()

    def _frontend(self, client: socket.socket, server: socket.socket) -> None:
        held = b""
        started = False
        try:
            while data := client.recv(65536):
                held += data
                while True:
                    if not started:
                        if len(held) < 8:
                            break
                        (length, code) = struct.unpack("!II", held[:8])
                        if len(held) < length:
                            break
                        held = held[length:]
                        started = code not in _UNTYPED
                        continue
                    if len(held) < 5:
                        break
                    kind = held[:1]
                    (length,) = struct.unpack("!I", held[1:5])
                    if len(held) < 1 + length:
                        break
                    body, held = held[5 : 1 + length], held[1 + length :]
                    if kind == b"Q":
                        with self._lock:
                            self.queries.append(body.rstrip(b"\0"))
                    elif kind == b"S":
                        with self._lock:
                            self.queries.append(b"<sync>")
                # Counted before it is sent: the server answers only what it was sent, so the
                # runtime cannot have its answer, and a test count, before the message is here.
                server.sendall(data)
        except OSError:
            pass
        finally:
            server.close()

    def counted(self) -> list[bytes]:
        with self._lock:
            taken, self.queries = self.queries, []
        return taken

    def close(self) -> None:
        self._listener.close()


@pytest.fixture
def relayed(embedded_postgres) -> Iterator[tuple[PgFederationRuntime, _Relay]]:
    relay = _Relay(embedded_postgres.port)
    dsn = psycopg2.extensions.make_dsn(
        embedded_postgres.dsn(), host="127.0.0.1", port=relay.port, sslmode="disable",
        gssencmode="disable",
    )  # fmt: skip
    runtime = PgFederationRuntime(engine_dsn=dsn)
    try:
        yield runtime, relay
    finally:
        runtime.close()
        relay.close()


_ROWS = "SELECT g AS n FROM generate_series(1, 5) AS g ORDER BY g"


def _read(runtime: PgFederationRuntime, sql: str, values: tuple = ()) -> list[tuple]:
    stream = runtime.run_sync(pg(sql, values))
    try:
        return list(stream.rows)
    finally:
        stream.close()


def _warm(runtime: PgFederationRuntime, relay: _Relay) -> None:
    """One read first: the pool's connection is open and the result's type names are known."""
    _read(runtime, _ROWS)
    relay.counted()


@pytest.mark.parametrize(
    ("sql", "values"),
    [(f"{_ROWS} LIMIT 1", ()), (f"{_ROWS} LIMIT $1", (1,))],
    ids=["literal", "bound"],
)
def test_a_read_its_limit_keeps_within_a_batch_is_one_query_and_the_wipe(
    relayed, sql: str, values: tuple
) -> None:
    runtime, relay = relayed
    _warm(runtime, relay)
    assert _read(runtime, sql, values) == [(1,)]
    sent = relay.counted()
    assert len(sent) == 2, sent
    assert sent[1].startswith(b"CLOSE ALL")  # the wipe


def test_a_read_with_no_limit_streams_and_asks_for_no_batch_after_a_short_one(relayed) -> None:
    runtime, relay = relayed
    _warm(runtime, relay)
    assert _read(runtime, _ROWS) == [(n,) for n in range(1, 6)]
    sent = relay.counted()
    fetches = [q for q in sent if q.startswith(b"FETCH")]
    assert len(fetches) == 1, sent
    assert not any(q.startswith(b"CLOSE ") and not q.startswith(b"CLOSE ALL") for q in sent), sent
    assert len(sent) == 5, sent  # BEGIN, DECLARE, FETCH, COMMIT, the wipe


@pytest.mark.parametrize("limit", [None, 7], ids=["no-limit", "limit-past-a-batch"])
def test_a_read_longer_than_a_batch_streams_every_row(relayed, monkeypatch, limit) -> None:
    runtime, relay = relayed
    monkeypatch.setattr(pg_runtime, "_STREAM_BATCH_ROWS", 2)
    _warm(runtime, relay)
    sql = "SELECT g AS n FROM generate_series(1, 9) AS g ORDER BY g"
    if limit is not None:
        sql += f" LIMIT {limit}"
    assert _read(runtime, sql) == [(n,) for n in range(1, (limit or 9) + 1)]
    fetches = [q for q in relay.counted() if q.startswith(b"FETCH")]
    assert len(fetches) == (limit or 9) // 2 + 1


def test_a_bounded_read_reports_its_columns_with_no_row(relayed) -> None:
    runtime, relay = relayed
    _warm(runtime, relay)
    stream = runtime.run_sync(pg("SELECT 'a'::char(1) AS c, 2::int8 AS n LIMIT 0"))
    try:
        assert stream.column_names == ["c", "n"]
        assert stream.column_types == ["bpchar", "int8"]
        assert stream.column_type_oids == [1042, 20]
        assert list(stream.rows) == []
    finally:
        stream.close()
    assert len(relay.counted()) == 2


def test_a_bounded_read_leaves_its_connection_as_the_pool_keeps_it(relayed) -> None:
    runtime, relay = relayed
    _warm(runtime, relay)
    _read(runtime, f"{_ROWS} LIMIT 1")
    con = runtime._read_pool.getconn()
    try:
        assert con.autocommit is False
        assert con.get_transaction_status() == psycopg2.extensions.TRANSACTION_STATUS_IDLE
    finally:
        runtime._read_pool.putconn(con)


def test_a_bounded_read_is_told_the_sessions_zone_and_its_connection_goes_back_without_it(
    relayed,
) -> None:
    from provisa.core.session_time_zone import StatementZone, bind_zone, reset_zone

    runtime, relay = relayed
    _warm(runtime, relay)
    zone = "SELECT current_setting('TimeZone') AS z LIMIT 1"
    (own,) = _read(runtime, zone)[0]
    token = bind_zone(StatementZone("Asia/Tokyo", posix="JST-9"))
    try:
        assert _read(runtime, zone) == [("JST-9",)]
    finally:
        reset_zone(token)
    assert len(relay.counted()) == 2 + 3  # the first read, and the zone, the read, the wipe
    assert _read(runtime, zone) == [(own,)]
