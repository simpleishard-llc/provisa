# Copyright (c) 2026 Kenneth Stott
# Canary: 7aa6eff8-8cf7-49f1-9755-e7f8eabb0b66
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Trino source read by Provisa's Rust worker (REQ-2486), against a real HTTP server on an
ephemeral loopback port speaking Trino's client protocol: the compiled statement POSTed to
/v1/statement, each page its nextUri names read in turn and its rows typed as the call's schema
types them, a busy coordinator asked again, a failed query raised with Trino's words, and a read
left before its last page cancelling the query (a DELETE of its nextUri)."""

# Requirements: REQ-2486, REQ-2267

from __future__ import annotations

import base64
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.trino_source import code_source as tc

pytestmark = pytest.mark.unit

COLUMNS = [
    ("s", "t", "id", "bigint"),
    ("s", "t", "name", "varchar"),
    ("s", "t", "amount", "decimal(10,2)"),
    ("s", "t", "day", "date"),
    ("s", "t", "at", "timestamp(3)"),
    ("s", "t", "score", "double"),
    ("s", "t", "ok", "boolean"),
    ("s", "t", "tags", "array(varchar)"),
]
ALL = [c[2] for c in COLUMNS]


@dataclass
class Coordinator:
    """The scripted coordinator: the pages each statement answers, every request it was sent."""

    url: str = ""
    pages: list[tuple[int, dict]] = field(default_factory=list)
    requests: list[tuple[str, str, dict[str, str], str]] = field(default_factory=list)
    deleted: threading.Event = field(default_factory=threading.Event)
    hold_after: int | None = None


@contextmanager
def coordinator() -> Iterator[Coordinator]:
    served = Coordinator()

    class _Handler(BaseHTTPRequestHandler):
        def _answer(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode()
            served.requests.append(
                (method, self.path, {k.lower(): v for k, v in self.headers.items()}, body)
            )
            if method == "DELETE":
                served.deleted.set()
                self.send_response(204)
                self.end_headers()
                return
            asked = sum(1 for r in served.requests if r[0] != "DELETE")
            if served.hold_after is not None and asked > served.hold_after:
                served.deleted.wait(10)
            status, page = served.pages[min(asked - 1, len(served.pages) - 1)]
            data = json.dumps(page).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            self._answer("POST")

        def do_GET(self) -> None:  # noqa: N802
            self._answer("GET")

        def do_DELETE(self) -> None:  # noqa: N802
            self._answer("DELETE")

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    served.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield served
    finally:
        served.deleted.set()
        server.shutdown()
        server.server_close()


def _columns(names: list[str]) -> list[dict]:
    return [{"name": n, "type": "x"} for n in names]


def _page(served: Coordinator, n: int, rows: list[list], names: list[str], last: bool) -> dict:
    page: dict = {"id": "q1", "columns": _columns(names), "data": rows}
    if not last:
        page["nextUri"] = f"{served.url}/v1/statement/executing/q1/{n}"
    return page


class Read:
    """A Trino source's code started in the Rust worker against ``served``."""

    def __init__(self, tmp_path, served: Coordinator, password: str | None) -> None:
        config = {
            "server": served.url,
            "catalog": "lake",
            "schema": "s",
            "user": "reader",
            "password": password,
            "tables": tc.tables_of(COLUMNS, "s"),
        }
        tc.write_code(tmp_path, config)
        self.code = tc.TrinoCode.load(tmp_path)
        self.manifest = self.code.manifest()
        command = self.code.host_command(tmp_path, self.manifest)
        secrets = {"credential": password} if password else {}
        grant = services.ServiceGrant(
            org_id="acme", source_id="trino-src", secrets=secrets, admin_db=None
        )
        self.worker = w.Worker("trino-src", "0" * 64, replace(command, services=grant))
        self.worker.start()

    def rows(self, **context) -> Iterator[list[dict]]:
        from provisa.codesource.arrow_rows import row_schema, schema_text

        export = self.manifest.export("t")
        given = {"filters": [], "order_by": [], "limit": None, "columns": ALL, **context}
        return self.worker.rows(
            "t",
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
def read(tmp_path, monkeypatch):
    from provisa.core import secrets_store

    async def decrypted(admin_db, org_id, owner_id):
        return {"trino": "s3cret"} if org_id == "acme" else {}

    async def audit(grant, name, outcome):
        return None

    monkeypatch.setattr(secrets_store, "_decrypted", decrypted)
    monkeypatch.setattr(services, "_audit", audit)
    started: list[Read] = []

    def start(served: Coordinator, password: str | None = None) -> Read:
        started.append(Read(tmp_path, served, password))
        return started[-1]

    yield start
    for one in started:
        one.stop()


def test_each_page_is_read_in_turn_its_values_typed(read):
    with coordinator() as served:
        served.pages = [
            (200, {"id": "q1", "nextUri": f"{served.url}/v1/statement/queued/q1/1"}),
            (
                200,
                _page(
                    served,
                    2,
                    [[1, "a", "1.50", "2024-01-02", "2024-01-02 03:04:05.678", "NaN", True, ["x"]]],
                    ALL,
                    last=False,
                ),
            ),
            (200, _page(served, 3, [[2, None, None, None, None, 2.5, None, None]], ALL, True)),
        ]
        rows = [r for batch in read(served).rows() for r in batch]
    assert rows[0]["id"] == 1 and rows[0]["name"] == "a"
    assert rows[0]["amount"] == Decimal("1.50")
    assert rows[0]["day"] == date(2024, 1, 2)
    assert rows[0]["at"] == datetime(2024, 1, 2, 3, 4, 5, 678000, tzinfo=timezone.utc)
    assert rows[0]["score"] != rows[0]["score"]  # NaN
    assert rows[0]["ok"] is True and rows[0]["tags"] == ["x"]
    assert rows[1] == {
        "id": 2,
        "name": None,
        "amount": None,
        "day": None,
        "at": None,
        "score": 2.5,
        "ok": None,
        "tags": None,
    }
    methods = [(m, p.split("/")[3] if p.count("/") > 2 else p) for m, p, _, _ in served.requests]
    assert methods == [("POST", "/v1/statement"), ("GET", "queued"), ("GET", "executing")]


def test_the_statement_sent_is_the_compiled_read(read):
    with coordinator() as served:
        served.pages = [(200, _page(served, 1, [[7, "east"]], ["id", "name"], last=True))]
        rows = [
            r
            for batch in read(served).rows(
                columns=["id", "name"],
                filters=[{"column": "name", "op": "eq", "value": "east"}],
                limit=5,
            )
            for r in batch
        ]
    method, path, headers, body = served.requests[0]
    assert (method, path) == ("POST", "/v1/statement")
    assert body == ('SELECT "id", "name" FROM "lake"."s"."t" WHERE "name" = \'east\' LIMIT 5')
    assert headers["x-trino-user"] == "reader" and headers["x-trino-catalog"] == "lake"
    assert "authorization" not in headers
    # A column the statement did not read is null.
    assert rows == [{**dict.fromkeys(ALL), "id": 7, "name": "east"}]


def test_the_password_is_read_from_its_declared_secret(read):
    with coordinator() as served:
        served.pages = [(200, _page(served, 1, [], ["id"], last=True))]
        list(read(served, "${secret:trino}").rows(columns=["id"]))
    sent = served.requests[0][2]["authorization"]
    assert sent == "Basic " + base64.b64encode(b"reader:s3cret").decode()


def test_a_busy_coordinator_is_asked_again(read):
    with coordinator() as served:
        served.pages = [
            (503, {}),
            (200, _page(served, 1, [[1]], ["id"], last=True)),
        ]
        rows = [r for batch in read(served).rows(columns=["id"]) for r in batch]
    assert [r["id"] for r in rows] == [1]
    assert [m for m, *_ in served.requests] == ["POST", "POST"]


def test_a_failed_query_is_raised_with_trinos_words(read):
    with coordinator() as served:
        served.pages = [
            (
                200,
                {
                    "id": "q1",
                    "error": {
                        "errorName": "TABLE_NOT_FOUND",
                        "message": "Table 'lake.s.t' does not exist",
                    },
                },
            )
        ]
        with pytest.raises(w.CodeFailed) as failed:
            list(read(served).rows(columns=["id"]))
    assert "TrinoQueryError: TABLE_NOT_FOUND: Table 'lake.s.t' does not exist" in str(failed.value)


def test_a_read_left_before_its_last_page_cancels_the_query(read):
    with coordinator() as served:
        served.pages = [(200, _page(served, n, [[n]], ["id"], last=False)) for n in range(1, 4)]
        served.hold_after = 2
        batches = read(served).rows(columns=["id"])
        assert next(batches)[0]["id"] == 1
        batches.close()  # the call is cancelled
        assert served.deleted.wait(10)
        time.sleep(0.1)
    deletes = [p for m, p, *_ in served.requests if m == "DELETE"]
    assert deletes and deletes[0].startswith("/v1/statement/executing/q1/")


@pytest.mark.parametrize("last", [True, False])
def test_a_next_page_at_another_address_is_refused_by_name(read, last):
    """The other address is sent nothing. The query left open is ended at the coordinator's own,
    and the refusal does not show the page's path, which lets whoever has it read the query."""
    with coordinator() as served, coordinator() as other:
        other.pages = [(200, _page(other, 9, [[2]], ["id"], last=True))]
        away = {**_page(served, 1, [[1]], ["id"], last=True), "nextUri": f"{other.url}/v1/q1/1"}
        first = (200, _page(served, 1, [], ["id"], last=False))
        served.pages = [(200, away)] if last else [first, (200, away)]
        with pytest.raises(w.CodeFailed) as failed:
            list(read(served, "${secret:trino}").rows(columns=["id"]))
        assert served.deleted.wait(10)
        assert not other.deleted.wait(0.5)
    assert other.url in str(failed.value) and served.url in str(failed.value)
    assert "q1" not in str(failed.value)
    assert other.requests == []
    ((path, headers),) = [(p, h) for m, p, h, _ in served.requests if m == "DELETE"]
    assert path == "/v1/q1/1" and headers["authorization"].startswith("Basic ")


def test_a_source_without_a_password_follows_its_next_page_elsewhere(read):
    with coordinator() as served, coordinator() as other:
        other.pages = [(200, _page(other, 9, [[2]], ["id"], last=True))]
        away = {**_page(served, 1, [[1]], ["id"], last=True), "nextUri": f"{other.url}/v1/q1/1"}
        served.pages = [(200, away)]
        rows = [r for batch in read(served).rows(columns=["id"]) for r in batch]
    assert [r["id"] for r in rows] == [1, 2]
    assert [(m, p) for m, p, *_ in other.requests] == [("GET", "/v1/q1/1")]


def test_the_tables_are_discovered_from_information_schema_page_by_page():
    import asyncio

    with coordinator() as served:
        found = tc.Coordinator(
            server=served.url, catalog="lake", schema="s", user="reader", password=None
        )
        served.pages = [
            (200, {"id": "q1", "nextUri": f"{served.url}/v1/statement/queued/q1/1"}),
            (
                200,
                {
                    "id": "q1",
                    "data": [["s", "t", "id", "bigint"]],
                    "nextUri": f"{served.url}/v1/statement/executing/q1/2",
                },
            ),
            (200, {"id": "q1", "data": [["s", "t", "name", "varchar"]]}),
        ]
        tables = asyncio.run(tc.discover(found, "s3cret"))
    assert tables == {
        "t": {
            "schema": "s",
            "table": "t",
            "columns": [{"name": "id", "type": "bigint"}, {"name": "name", "type": "varchar"}],
        }
    }
    method, path, headers, body = served.requests[0]
    assert (method, path, body) == ("POST", "/v1/statement", tc.columns_statement(found))
    assert headers["authorization"] == "Basic " + base64.b64encode(b"reader:s3cret").decode()
    assert headers["x-trino-catalog"] == "lake"


def test_a_catalog_trino_cannot_read_is_refused_with_trinos_words():
    import asyncio

    with coordinator() as served:
        found = tc.Coordinator(
            server=served.url, catalog="nope", schema=None, user="reader", password=None
        )
        served.pages = [
            (
                200,
                {"id": "q1", "error": {"errorName": "CATALOG_NOT_FOUND", "message": "no nope"}},
            )
        ]
        with pytest.raises(tc.ConfigRefused, match="CATALOG_NOT_FOUND: no nope"):
            asyncio.run(tc.discover(found, None))


def _generated(tmp_path, port: int):
    """The Trino source's code generated for a coordinator at ``port`` on loopback."""
    import asyncio

    from provisa.codesource import builtin

    reached = builtin.Reached("127.0.0.1", port, "lake/s", "reader", "")
    return asyncio.run(
        builtin._generate(tmp_path, "trino-src", "trino", {}, None, None, None, reached)
    )


def test_a_coordinator_that_is_down_refuses_the_source_by_name(tmp_path):
    import socket

    from provisa.codesource.bundle import BundleRefused

    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]  # closed when the block ends: nothing listens there
    with pytest.raises(BundleRefused) as refused:
        _generated(tmp_path, port)
    assert refused.value.code == "codesource.builtin_unwritable"
    assert "trino-src" in str(refused.value)


def test_a_busy_coordinator_at_the_save_refuses_the_source_by_name(tmp_path):
    from provisa.codesource.bundle import BundleRefused

    with coordinator() as served:
        served.pages = [(503, {})]
        port = int(served.url.rsplit(":", 1)[1])
        with pytest.raises(BundleRefused) as refused:
            _generated(tmp_path, port)
    assert refused.value.code == "codesource.builtin_unwritable"
    assert "503" in str(refused.value)
