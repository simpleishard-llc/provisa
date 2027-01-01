# Copyright (c) 2026 Kenneth Stott
# Canary: 9c3e71a4-5b08-4d2f-a6e1-7f20d84b3c95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""COPY ... TO STDOUT declares its columns in the CopyOutResponse as PostgreSQL does (REQ-585,
REQ-883): the result's column count and each column's format, 0 for text and csv, 1 for binary.
psycopg sizes its row parser from that count, so a CopyOutResponse that declared none made
``copy.rows()`` raise IndexError.

A real psycopg connection and the bundled psql read the COPY from a small PostgreSQL-protocol
server on this machine, whose COPY is answered by the real CopyHandler. Planning, execution and
the audit write stand in: what is under test is what goes on the wire."""

# Requirements: REQ-585, REQ-883, REQ-2498

from __future__ import annotations

import datetime as dt
import socket
import socketserver
import struct
import subprocess
import threading
import types
from collections.abc import Iterator
from decimal import Decimal

import psycopg
import pyarrow as pa
import pytest

from provisa.executor.result import ArrowResult, QueryResult
from provisa.pgwire import copy_handler
from provisa.transpiler.router import Route

_ROWS = [(1, "ann"), (2, "bob\tcat"), (3, None)]
_TYPES = ["INTEGER", "VARCHAR"]
#: Columns the binary COPY once sent as their text: the engine's name of each type, its Arrow type
#: and PostgreSQL's.
_TYPED = [
    ("price", "DECIMAL(10,2)", pa.decimal128(10, 2), "numeric"),
    ("day", "DATE", pa.date32(), "date"),
    ("at", "TIMESTAMP", pa.timestamp("us"), "timestamp"),
    ("seen", "TIMESTAMP WITH TIME ZONE", pa.timestamp("us", "UTC"), "timestamptz"),
    ("small", "SMALLINT", pa.int16(), "int2"),
]
_TYPED_ROWS = [
    (
        Decimal("1234.50"),
        dt.date(2024, 3, 1),
        dt.datetime(2024, 3, 1, 12, 0, 0, 7),
        dt.datetime(2024, 3, 1, 12, tzinfo=dt.timezone.utc),
        7,
    ),
    (None,) * 5,
]
_SSL_REQUEST = 80877103
_GSSENC_REQUEST = 80877104


def _message(code: bytes, body: bytes = b"") -> bytes:
    return code + struct.pack("!i", len(body) + 4) + body


def _read_exact(rfile, size: int) -> bytes:
    data = rfile.read(size)
    if len(data) != size:
        raise ConnectionError("the client closed the connection")
    return data


class _PgServer:
    """Speaks just enough of the PostgreSQL protocol to log a client in and answer a simple-query
    COPY ... TO STDOUT through ``CopyHandler.handle``."""

    def __init__(self) -> None:
        server = self

        class _Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                server._startup(self.rfile, self.wfile)
                while True:
                    code = self.rfile.read(1)
                    if code in (b"", b"X"):
                        return
                    (length,) = struct.unpack("!i", _read_exact(self.rfile, 4))
                    body = _read_exact(self.rfile, length - 4)
                    if code != b"Q":
                        raise AssertionError(f"unexpected message {code!r}")
                    sql = body.rstrip(b"\x00").decode()
                    session = types.SimpleNamespace(
                        role_id="analyst",
                        user_id="u",
                        org_id=None,
                        zone=types.SimpleNamespace(current=None, statement_zone=lambda: None),
                        time_travel=lambda: None,
                    )
                    copier = copy_handler.CopyHandler(types.SimpleNamespace(wfile=self.wfile))
                    count = copier.handle(types.SimpleNamespace(session=session), sql)
                    self.wfile.write(
                        _message(b"C", f"COPY {count}".encode() + b"\x00") + _message(b"Z", b"I")
                    )
                    self.wfile.flush()

        class _Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = _Server(("127.0.0.1", 0), _Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @staticmethod
    def _startup(rfile, wfile) -> None:
        while True:
            (length,) = struct.unpack("!i", _read_exact(rfile, 4))
            body = _read_exact(rfile, length - 4)
            (code,) = struct.unpack("!i", body[:4])
            if code in (_SSL_REQUEST, _GSSENC_REQUEST):
                wfile.write(b"N")
                wfile.flush()
                continue
            break
        params = {
            "server_version": "17.0",
            "server_encoding": "UTF8",
            "client_encoding": "UTF8",
            "DateStyle": "ISO, MDY",
            # psycopg's timestamptz loader reads it, and ends the process where a server sends none.
            "TimeZone": "UTC",
            "integer_datetimes": "on",
            "standard_conforming_strings": "on",
        }
        out = _message(b"R", struct.pack("!i", 0))
        for name, value in params.items():
            out += _message(b"S", name.encode() + b"\x00" + value.encode() + b"\x00")
        out += _message(b"K", struct.pack("!ii", 1, 1)) + _message(b"Z", b"I")
        wfile.write(out)
        wfile.flush()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _stand_in_planning(monkeypatch, route: Route, rows: QueryResult, arrow: pa.Table) -> None:
    """The governed plan, its execution and its audit write stand in; the COPY's answer is
    ``rows`` from the pipeline (DIRECT) or ``arrow``, the same rows, from the engine (ENGINE)."""
    from provisa.api import app
    from provisa.audit import context
    from provisa.federation import execution_auth, query_residency
    from provisa.pgwire import _pipeline, server

    plan = types.SimpleNamespace(
        route=route,
        writes_tables=frozenset(),
        physical_sql="SELECT 1",
        row_count=0,
        result_shape=None,
        temp=None,
        session_hints=None,
    )
    monkeypatch.setattr(_pipeline, "plan_pgwire_sql", lambda *a, **k: plan)
    monkeypatch.setattr(context, "with_audit_identity", lambda user, surface, planned: planned)
    monkeypatch.setattr(server, "_run_with_org", lambda org, planned: planned)
    monkeypatch.setattr(copy_handler, "run_on_connection_loop", lambda planned, **_: planned)
    monkeypatch.setattr(copy_handler, "refuse_other_zone", lambda statement, zone: None)
    monkeypatch.setattr(copy_handler.CopyHandler, "_finalize_audit", lambda *a: None)
    monkeypatch.setattr(_pipeline, "streams_from_terminal", lambda p: True)
    monkeypatch.setattr(
        _pipeline,
        "_execute_plan",
        lambda p: rows,
    )
    engine = types.SimpleNamespace(
        execute_engine_arrow=lambda statement, authorization: arrow,
        execute_engine_sync=lambda statement, session_hints, authorization: ArrowResult(
            arrow, column_types=rows.column_types, to_rows=pa.Table.to_pylist
        ),
    )
    monkeypatch.setattr(
        app, "state", types.SimpleNamespace(federation_engine=engine), raising=False
    )
    monkeypatch.setattr(query_residency, "make_resident", lambda state, p: None)
    monkeypatch.setattr(execution_auth, "plan_authorization", lambda p: None)
    monkeypatch.setattr(_pipeline, "require_governed_plan", lambda p: None)
    monkeypatch.setattr(_pipeline, "engine_statement", lambda p, engine: "SELECT 1")


@pytest.fixture(params=[Route.DIRECT, Route.ENGINE], ids=["pipeline", "engine"])
def pg(request, monkeypatch) -> Iterator[_PgServer]:
    rows = QueryResult(rows=list(_ROWS), column_names=["id", "name"], column_types=_TYPES)
    arrow = pa.table(
        {
            "id": pa.array([r[0] for r in _ROWS], pa.int32()),
            "name": pa.array([r[1] for r in _ROWS], pa.string()),
        }
    )
    _stand_in_planning(monkeypatch, request.param, rows, arrow)
    served = _PgServer()
    yield served
    served.close()


@pytest.fixture(params=[Route.DIRECT, Route.ENGINE], ids=["pipeline", "engine"])
def typed_pg(request, monkeypatch) -> Iterator[_PgServer]:
    """The server, its COPY answering ``_TYPED_ROWS``."""
    names = [name for name, *_ in _TYPED]
    rows = QueryResult(
        rows=list(_TYPED_ROWS), column_names=names, column_types=[t for _, t, _, _ in _TYPED]
    )
    arrow = pa.table(
        {n: pa.array([r[i] for r in _TYPED_ROWS], a) for i, (n, _, a, _) in enumerate(_TYPED)}
    )
    _stand_in_planning(monkeypatch, request.param, rows, arrow)
    served = _PgServer()
    yield served
    served.close()


def _connect(pg: _PgServer) -> psycopg.Connection:
    return psycopg.connect(
        host="127.0.0.1",
        port=pg.port,
        user="u",
        dbname="provisa",
        sslmode="disable",
        autocommit=True,
    )


@pytest.mark.parametrize("fmt", ["text", "csv", "binary"])
def test_copy_out_response_declares_each_column_and_its_format(pg, fmt):
    """The CopyOutResponse, as read off the wire by a raw client: format, count, per-column format."""
    with socket.create_connection(("127.0.0.1", pg.port)) as conn:
        startup = struct.pack("!i", 196608) + b"user\x00u\x00database\x00provisa\x00\x00"
        conn.sendall(struct.pack("!i", len(startup) + 4) + startup)
        rfile = conn.makefile("rb")
        while _read_exact(rfile, 1) != b"Z":
            (length,) = struct.unpack("!i", _read_exact(rfile, 4))
            _read_exact(rfile, length - 4)
        _read_exact(rfile, 5)
        conn.sendall(
            _message(
                b"Q", f"COPY (SELECT id, name FROM t) TO STDOUT (FORMAT {fmt})".encode() + b"\x00"
            )
        )
        assert _read_exact(rfile, 1) == b"H"
        (length,) = struct.unpack("!i", _read_exact(rfile, 4))
        body = _read_exact(rfile, length - 4)
        # The rest of the answer is read, so the server is never left writing to a closed socket.
        while _read_exact(rfile, 1) != b"Z":
            (length,) = struct.unpack("!i", _read_exact(rfile, 4))
            _read_exact(rfile, length - 4)
        _read_exact(rfile, 5)
    expected = 1 if fmt == "binary" else 0
    assert body == struct.pack("!bhhh", expected, 2, expected, expected)


def test_psycopg_reads_text_rows(pg):
    with _connect(pg) as conn, conn.cursor() as cur:
        with cur.copy("COPY (SELECT id, name FROM t) TO STDOUT") as copy:
            rows = list(copy.rows())
    assert rows == [("1", "ann"), ("2", "bob\tcat"), ("3", None)]


def test_psycopg_reads_csv_rows(pg):
    with _connect(pg) as conn, conn.cursor() as cur:
        with cur.copy("COPY (SELECT id, name FROM t) TO STDOUT (FORMAT csv)") as copy:
            data = b"".join(bytes(block) for block in copy)
    assert data == b"1,ann\n2,bob\tcat\n3,\n"


def test_psycopg_reads_binary_rows(pg):
    with _connect(pg) as conn, conn.cursor() as cur:
        with cur.copy("COPY (SELECT id, name FROM t) TO STDOUT (FORMAT binary)") as copy:
            copy.set_types(["int4", "text"])
            rows = list(copy.rows())
    assert rows == list(_ROWS)


def test_psycopg_reads_each_type_from_its_binary_form(typed_pg):
    """numeric, dates and timestamps are read by the client's binary loaders (REQ-2498)."""
    with _connect(typed_pg) as conn, conn.cursor() as cur:
        with cur.copy("COPY (SELECT * FROM t) TO STDOUT (FORMAT binary)") as copy:
            copy.set_types([pg_type for *_, pg_type in _TYPED])
            rows = list(copy.rows())
    assert rows == _TYPED_ROWS


def test_psql_reads_the_copy(pg):
    """psql, the bundled one, prints the rows of a text COPY as they were sent."""
    from pixeltable_pgserver.postgres_server import POSTGRES_BIN_PATH

    done = subprocess.run(
        [
            str(POSTGRES_BIN_PATH / "psql"),
            f"host=127.0.0.1 port={pg.port} user=u dbname=provisa sslmode=disable gssencmode=disable",
            "-X",
            "-c",
            "COPY (SELECT id, name FROM t) TO STDOUT",
        ],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr.decode()
    assert done.stdout == b"1\tann\n2\tbob\\tcat\n3\t\\N\n"
