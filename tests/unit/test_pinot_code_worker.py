# Copyright (c) 2026 Kenneth Stott
# Canary: 6a2f9c18-3e57-4b0d-8c41-d5e7a90b2f63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Pinot source read by Provisa's Rust worker (REQ-2491), against a real HTTP server on an
ephemeral loopback port speaking the broker's SQL API: the compiled statement POSTed to
/query/sql, its rows typed as the call's schema types them, and a failed query raised.

PARITY (REQ-2491 (5)): each case is read twice, through the worker and through
:func:`provisa.pinot.fetch.fetch_rows`, the Python client the source was read with before it ran in
Rust. Both send the broker the same request and answer the same rows, value for value, once the
Python client's raw JSON values are typed as their registered columns are when landed (DuckDB's
casts), or raise the same error."""

# Requirements: REQ-2491, REQ-2267

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import duckdb
import pytest

from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.pinot import code_source as pc
from provisa.pinot import fetch
from provisa.pinot.fetch import PinotConnection

pytestmark = pytest.mark.unit

COLUMNS = [
    {"name": "Carrier", "type": "VARCHAR"},
    {"name": "FlightNum", "type": "INTEGER"},
    {"name": "Distance", "type": "BIGINT"},
    {"name": "Delay", "type": "DOUBLE"},
    {"name": "Ratio", "type": "REAL"},
    {"name": "Cancelled", "type": "BOOLEAN"},
    {"name": "Departed", "type": "TIMESTAMP"},
    {"name": "Raw", "type": "VARBINARY"},
]
ALL = [c["name"] for c in COLUMNS]

#: Rows as a Pinot broker answers them: a long past 2**53, a BIG_DECIMAL as text, a NaN as
#: text, Pinot's default null values (no null handling asked), and a timestamp to the millisecond.
ROWS = [
    ["AA", 100, 2**62 + 1, 1.5, 0.25, True, "2014-01-01 00:00:00.0", "0a0b"],
    ["DL", -2147483648, -9223372036854775808, "NaN", "1.50", False, "2024-02-29 12:34:56.789", ""],
    ["null", 7, 0, -0.0, 3, False, "1970-01-01 00:00:00.123", "ff"],
]


@dataclass
class Broker:
    """The scripted broker: the answer each request gets, every request it was sent."""

    url: str = ""
    answer: tuple[int, dict] = (200, {})
    requests: list[tuple[str, str, dict[str, str], str]] = field(default_factory=list)


@contextmanager
def broker() -> Iterator[Broker]:
    served = Broker()

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode()
            served.requests.append(
                ("POST", self.path, {k.lower(): v for k, v in self.headers.items()}, body)
            )
            status, page = served.answer
            data = json.dumps(page).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    served.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield served
    finally:
        server.shutdown()
        server.server_close()


def _answer(names: list[str], rows: list[list]) -> dict:
    """A broker's answer to a selection: its columns and rows, and no exception."""
    return {
        "resultTable": {"dataSchema": {"columnNames": names, "columnDataTypes": []}, "rows": rows},
        "exceptions": [],
        "numDocsScanned": len(rows),
    }


class Read:
    """A Pinot source's code started in the Rust worker against ``served``."""

    def __init__(self, tmp_path, served: Broker) -> None:
        self.conn = PinotConnection.build("127.0.0.1", 9000, served.url)
        pc.write_code(tmp_path, pc.configuration(self.conn, {"flights": {"columns": COLUMNS}}))
        self.code = pc.PinotCode.load(tmp_path)
        self.manifest = self.code.manifest()
        command = self.code.host_command(tmp_path, self.manifest)
        grant = services.ServiceGrant(
            org_id="acme", source_id="pinot-src", secrets={}, admin_db=None
        )
        self.worker = w.Worker("pinot-src", "0" * 64, replace(command, services=grant))
        self.worker.start()

    def rows(self, **context) -> list[dict]:
        from provisa.codesource.arrow_rows import row_schema, schema_text

        export = self.manifest.export("flights")
        given = {"filters": [], "order_by": [], "limit": None, "columns": ALL, **context}
        batches = self.worker.rows(
            "flights",
            "table",
            [],
            [],
            schema=schema_text(row_schema(self.manifest, export)),
            takes=export.takes,
            context=given,
        )
        return [r for batch in batches for r in batch]

    def stop(self) -> None:
        self.worker.stop()


@pytest.fixture
def read(tmp_path):
    started: list[Read] = []

    def start(served: Broker) -> Read:
        started.append(Read(tmp_path, served))
        return started[-1]

    yield start
    for one in started:
        one.stop()


_DUCKDB_TYPES = {"INTEGER": "BIGINT", "REAL": "DOUBLE"}


def _landed(value, data_type: str):
    """The Python client's raw ``value`` typed as its registered column ``data_type`` is when
    landed: cast by DuckDB."""
    if value is None:
        return None
    cast = _DUCKDB_TYPES.get(data_type, data_type)
    if data_type == "VARBINARY":
        cast = "VARCHAR"  # a BYTES value is answered, and registered, as its hex text
    [(typed,)] = duckdb.execute(f"SELECT CAST(? AS {cast})", [value]).fetchall()  # noqa: S608
    if isinstance(typed, datetime):
        return typed.replace(tzinfo=timezone.utc)  # Pinot's wall time is UTC
    return typed


def test_typing_a_value_leaves_the_shared_default_connection_free():
    # duckdb.execute() runs on the process's default connection. From DuckDB 2.0 a result not read
    # to its end keeps it busy, and the next duckdb.sql() of any test in the process is refused.
    assert _landed(1, "INTEGER") == 1
    assert duckdb.sql("SELECT 2").fetchall() == [(2,)]


def _same(left, right) -> bool:
    if isinstance(left, float) and isinstance(right, float) and left != left:
        return right != right  # NaN
    return left == right and type(left) is type(right)


def _python_rows(conn: PinotConnection, columns: list[str]) -> list[dict]:
    types = {c["name"]: c["type"] for c in COLUMNS}
    return [
        {k: _landed(v, types[k]) for k, v in row.items()}
        for row in fetch.fetch_rows(conn, "flights", columns)
    ]


def _said(raised: BaseException) -> str:
    return f"{type(raised).__name__}: {raised}"


def test_the_worker_answers_the_python_clients_rows_value_for_value(read):
    with broker() as served:
        served.answer = (200, _answer(ALL, ROWS))
        reader = read(served)
        through_worker = reader.rows()
        through_python = _python_rows(reader.conn, ALL)
        worker_sent, python_sent = served.requests
    assert len(through_worker) == len(through_python) == len(ROWS)
    for got, wanted in zip(through_worker, through_python, strict=True):
        assert list(got) == list(wanted) == ALL
        for name in ALL:
            assert _same(got[name], wanted[name]), (name, got[name], wanted[name])
    # One request each, the same statement sent the same way.
    assert worker_sent[1] == python_sent[1] == "/query/sql"
    assert json.loads(worker_sent[3]) == json.loads(python_sent[3])
    assert json.loads(worker_sent[3]) == {
        "sql": f'SELECT {", ".join(f"{chr(34)}{c}{chr(34)}" for c in ALL)} FROM "flights" '
        f"LIMIT {pc.MAX_ROWS}"
    }
    assert worker_sent[2]["content-type"] == python_sent[2]["content-type"] == "application/json"


def test_a_column_the_answer_lacks_is_null_in_each(read):
    with broker() as served:
        served.answer = (200, _answer(["Carrier"], [["AA"], ["DL"]]))
        reader = read(served)
        through_worker = reader.rows(columns=["Carrier"])
        through_python = fetch.fetch_rows(reader.conn, "flights", ["Carrier"])
    assert [r["Carrier"] for r in through_worker] == [r["Carrier"] for r in through_python]
    assert all(r["FlightNum"] is None for r in through_worker)


def test_an_answer_with_no_table_holds_no_row_in_each(read):
    with broker() as served:
        served.answer = (200, {"exceptions": []})
        reader = read(served)
        assert reader.rows() == []
        assert fetch.fetch_rows(reader.conn, "flights", ALL) == []


def test_the_statement_sent_is_the_compiled_read(read):
    with broker() as served:
        served.answer = (200, _answer(["Carrier", "FlightNum"], [["DL", 7]]))
        rows = read(served).rows(
            columns=["Carrier", "FlightNum"],
            filters=[{"column": "Carrier", "op": "eq", "value": "DL"}],
            order_by=[{"column": "FlightNum", "descending": True, "nulls_first": False}],
            limit=5,
        )
    (sent,) = served.requests
    assert json.loads(sent[3]) == {
        "sql": 'SELECT "Carrier", "FlightNum" FROM "flights" '
        'WHERE "Carrier" = \'DL\' ORDER BY "FlightNum" DESC LIMIT 5'
    }
    assert rows == [{**dict.fromkeys(ALL), "Carrier": "DL", "FlightNum": 7}]


def test_a_failed_query_is_raised_with_the_python_clients_words(read):
    exceptions = [{"errorCode": 150, "message": "SQLParsingError: nope"}]
    with broker() as served:
        served.answer = (200, {**_answer(ALL, ROWS[:1]), "exceptions": exceptions})
        reader = read(served)
        with pytest.raises(w.CodeFailed) as through_worker:
            reader.rows()
        with pytest.raises(ValueError) as through_python:
            fetch.fetch_rows(reader.conn, "flights", ALL)
    assert _said(through_python.value) in str(through_worker.value)
    assert "Pinot query 'SELECT " in str(through_worker.value)


def test_a_broker_error_status_is_raised_as_httpx_raises_it(read):
    with broker() as served:
        served.answer = (500, {"error": "down"})
        reader = read(served)
        with pytest.raises(w.CodeFailed) as through_worker:
            reader.rows()
        with pytest.raises(Exception) as through_python:
            fetch.fetch_rows(reader.conn, "flights", ALL)
    assert type(through_python.value).__name__ == "HTTPStatusError"
    assert _said(through_python.value) in str(through_worker.value)
