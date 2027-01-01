# Copyright (c) 2026 Kenneth Stott
# Canary: 8e1f4c27-9b30-4a6d-a5e2-1c7d0b3f6a58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Druid source read by Provisa's Rust worker (REQ-2491) answers as its Python client
(provisa.druid.fetch) does, value for value (REQ-2491 (5)).

Each case scripts one broker, a real HTTP server on an ephemeral loopback port speaking Druid's
SQL endpoint: it answers a statement's rows as objects, as the Python client asks, or as arrays
under a header, as the worker asks. Each read goes both ways: through the worker, with its read
context compiled to its statement, and through the Python client's own read of the same rows. Both
send the same statement and answer the same rows, or fail with the same words."""

# Requirements: REQ-2491, REQ-2267

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.druid import code_source as dc
from provisa.druid import fetch

pytestmark = pytest.mark.unit

COLUMNS = [
    ("__time", "TIMESTAMP"),
    ("id", "VARCHAR"),
    ("tags", "VARCHAR"),
    ("count", "BIGINT"),
    ("price", "DOUBLE"),
    ("ratio", "FLOAT"),
    ("doc", "COMPLEX<json>"),
]
ALL = [c for c, _ in COLUMNS]
ROWS = [
    {
        "__time": "2020-01-01T00:00:00.000Z",
        "id": "1",
        "tags": ["a", "b"],
        "count": 3,
        "price": 1.5,
        "ratio": 0.25,
        "doc": {"k": [1, "two"]},
    },
    {
        "__time": "2020-01-02T03:04:05.678Z",
        "id": "Wídget \u2603",
        "tags": "solo",
        "count": -9007199254740993,
        "price": 2,
        "ratio": None,
        "doc": None,
    },
    {
        "__time": "1969-12-31T23:59:59.999Z",
        "id": None,
        "tags": None,
        "count": None,
        "price": None,
        "ratio": 1e-7,
        "doc": "text",
    },
]


@dataclass
class Broker:
    """The scripted broker: its rows, the status it answers, every request it was sent."""

    url: str = ""
    rows: list[dict] = field(default_factory=list)
    status: int = 200
    requests: list[tuple[str, str, dict]] = field(default_factory=list)
    hold: threading.Event | None = None
    deleted: threading.Event = field(default_factory=threading.Event)


def _named(query: str) -> list[str]:
    """The columns a statement reads, as the broker names them in its header."""
    import sqlglot

    return [c.alias_or_name for c in sqlglot.parse_one(query, read="druid").expressions]


@contextmanager
def broker() -> Iterator[Broker]:
    served = Broker()

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            served.requests.append(("POST", self.path, body))
            if served.hold is not None:
                served.hold.wait(10)
            if served.status != 200:
                data = json.dumps({"error": "Unknown exception", "errorMessage": "no"}).encode()
            else:
                names = _named(body["query"])
                picked = [{n: r[n] for n in names} for r in served.rows]
                if body.get("resultFormat") == "array":
                    assert body["header"] is True
                    data = json.dumps([names, *([r[n] for n in names] for r in picked)]).encode()
                else:
                    data = json.dumps(picked).encode()
            self.send_response(served.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_DELETE(self) -> None:  # noqa: N802
            served.requests.append(("DELETE", self.path, {}))
            served.deleted.set()
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    served.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield served
    finally:
        if served.hold is not None:
            served.hold.set()
        server.shutdown()
        server.server_close()


class Read:
    """A Druid source's code started in the Rust worker against ``served``."""

    def __init__(self, tmp_path, served: Broker) -> None:
        tables = dc.tables_of(
            [{"TABLE_NAME": "widgets", "COLUMN_NAME": c, "DATA_TYPE": t} for c, t in COLUMNS]
        )
        dc.write_code(tmp_path, dc.configuration(dc.Broker(served.url), tables))
        self.code = dc.DruidCode.load(tmp_path)
        self.manifest = self.code.manifest()
        command = self.code.host_command(tmp_path, self.manifest)
        grant = services.ServiceGrant(org_id="acme", source_id="dr", secrets={}, admin_db=None)
        self.worker = w.Worker("dr", "0" * 64, replace(command, services=grant))
        self.worker.start()

    def rows(self, **context) -> Iterator[list[dict]]:
        from provisa.codesource.arrow_rows import row_schema, schema_text

        export = self.manifest.export("widgets")
        given = {"filters": [], "order_by": [], "limit": None, "columns": ALL, **context}
        return self.worker.rows(
            "widgets",
            "table",
            [],
            [],
            schema=schema_text(row_schema(self.manifest, export)),
            takes=export.takes,
            context=given,
        )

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


def _as_declared(value, data_type: str):
    """A Python client's value as the worker's row types it (its column's declared kind)."""
    if value is None:
        return None
    kind = dc.decoding(data_type)
    if kind == "instant":
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    if kind == "dimension" and not isinstance(value, str):
        return json.dumps(value)  # a multi-value dimension's list, as text
    if kind == "double":
        return float(value)
    return value


def _expected(python_rows: list[dict], columns: list[str]) -> list[dict]:
    types = dict(COLUMNS)
    return [
        {c: (_as_declared(r[c], types[c]) if c in columns else None) for c in ALL}
        for r in python_rows
    ]


def _sent(served: Broker) -> list[str]:
    return [body["query"] for method, _, body in served.requests if method == "POST"]


def test_every_column_answers_as_the_python_client_does(read):
    with broker() as served:
        served.rows = ROWS
        worker = [r for batch in read(served).rows() for r in batch]
        python = fetch.fetch_rows(fetch.DruidConnection(served.url), "widgets", ALL)
    assert worker == _expected(python, ALL)
    worker_sent, python_sent = _sent(served)
    assert (
        worker_sent
        == python_sent
        == (
            'SELECT "__time", "id", "tags", "count", "price", "ratio", "doc" FROM "druid"."widgets"'
        )
    )
    (_, path, body) = served.requests[0]
    assert path == "/druid/v2/sql"
    assert body["context"]["sqlTimeZone"] == "Etc/UTC"


def test_a_keyed_read_answers_the_python_clients_rows(read):
    with broker() as served:
        served.rows = ROWS[:2]
        keys = [("1",), ("Wídget \u2603",)]
        worker = [
            r
            for batch in read(served).rows(
                columns=["id", "count"],
                filters=[{"column": "id", "op": "in", "value": [k[0] for k in keys]}],
            )
            for r in batch
        ]
        python = fetch.fetch_rows_by_keys(
            fetch.DruidConnection(served.url), "widgets", ["id", "count"], ["id"], keys
        )
    assert worker == _expected(python, ["id", "count"])
    worker_sent, python_sent = _sent(served)
    # The Python client's keyed statement, its text filter also answering every multi-value row.
    assert python_sent == (
        'SELECT "id", "count" FROM "druid"."widgets" WHERE "id" IN (\'1\', \'Wídget ☃\')'
    )
    assert worker_sent == (
        'SELECT "id", "count" FROM "druid"."widgets" '
        "WHERE (\"id\" IN ('1', 'Wídget ☃') OR MV_LENGTH(\"id\") > 1)"
    )


def test_no_rows_answer_no_rows(read):
    with broker() as served:
        worker = [r for batch in read(served).rows() for r in batch]
        python = fetch.fetch_rows(fetch.DruidConnection(served.url), "widgets", ALL)
    assert worker == python == []


def test_a_count_of_rows_counts_each_row(read):
    with broker() as served:
        served.rows = ROWS
        worker = [r for batch in read(served).rows(columns=[]) for r in batch]
    assert len(worker) == 3
    assert _sent(served) == ['SELECT "__time" FROM "druid"."widgets"']


def test_a_broker_failure_fails_with_the_python_clients_words(read):
    with broker() as served:
        served.status = 500
        with pytest.raises(w.CodeFailed) as failed:
            list(read(served).rows())
        import httpx

        with pytest.raises(httpx.HTTPStatusError) as said:
            fetch.fetch_rows(fetch.DruidConnection(served.url), "widgets", ALL)
    assert f"HTTPStatusError: {said.value}" in str(failed.value)


def test_a_read_left_before_the_broker_answers_cancels_its_query(read):
    """A read whose request's deadline passes is cancelled in the worker, which cancels the query
    on the broker by its id."""
    from provisa.core import request_deadline

    with broker() as served:
        served.rows = ROWS
        served.hold = threading.Event()
        reader = read(served)
        with pytest.raises(TimeoutError):
            with request_deadline.within(1.0):
                list(reader.rows())
        assert served.deleted.wait(10)
        served.hold.set()
    query_id = served.requests[0][2]["context"]["sqlQueryId"]
    assert ("DELETE", f"/druid/v2/sql/{query_id}", {}) in served.requests
