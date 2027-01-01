# Copyright (c) 2026 Kenneth Stott
# Canary: 0d6b2f8e-3c41-4a97-b5e2-81f4c9a7d360
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SPARQL source read live by Provisa's Rust worker answers as the API caller's read of it does
(REQ-2491 (5): the same answers, value for value, as the Python client's).

Each case scripts one endpoint's answers, on a real HTTP server on an ephemeral loopback port, and
reads the table twice: through the worker (its compiled query in its read context), and through
:func:`provisa.api_source.caller.call_api` and :func:`answer_rows` with the same query, the read the
API caller makes of a SPARQL table. Both must send the same request and answer the same rows, or
fail with the same words."""

# Requirements: REQ-2491, REQ-2490, REQ-2138
from __future__ import annotations

import asyncio
import base64
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

import pytest

from provisa.api_source.models import ApiColumn, ApiColumnType
from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.sparql import code_source as sc

pytestmark = pytest.mark.unit

_XSD = "http://www.w3.org/2001/XMLSchema#"
TEMPLATE = "PREFIX ex: <http://ex.org/>\nSELECT ?name ?n ?x ?ok ?day ?at WHERE { ?s ex:p ?name }"
COLUMNS = [
    ApiColumn(name="name", type=ApiColumnType.string),
    ApiColumn(name="n", type=ApiColumnType.integer),
    ApiColumn(name="x", type=ApiColumnType.number),
    ApiColumn(name="ok", type=ApiColumnType.boolean),
    ApiColumn(name="day", type=ApiColumnType.date),
    ApiColumn(name="at", type=ApiColumnType.timestamp),
]
ALL = [c.name for c in COLUMNS]
#: The headers a request's meaning is in; the transport's own (Host, Content-Length, Connection,
#: Accept-Encoding) are each client's.
MEANT = ("accept", "authorization", "content-type", "user-agent")

#: An answer: its status, its body (a JSON value, or bytes sent as they are) and its headers.
Answer = tuple[int, Any, dict[str, str]]


@dataclass
class Endpoint:
    """The scripted endpoint: the answers it gives in turn, every request it was sent."""

    url: str = ""
    answers: list[Answer] = field(default_factory=list)
    requests: list[tuple[str, str, dict[str, str], dict[str, list[str]]]] = field(
        default_factory=list
    )


@contextmanager
def endpoint() -> Iterator[Endpoint]:
    served = Endpoint()

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            length = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(length).decode())
            headers = {k.lower(): v for k, v in self.headers.items() if k.lower() in MEANT}
            served.requests.append(("POST", self.path, headers, form))
            at = min(len(served.requests) - 1, len(served.answers) - 1)
            status, body, extra = served.answers[at]
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", extra.get("Content-Type", "application/json"))
            for name, value in extra.items():
                if name != "Content-Type":
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    served.url = f"http://127.0.0.1:{server.server_address[1]}/ds/sparql"
    try:
        yield served
    finally:
        server.shutdown()
        server.server_close()


def _config(url: str, auth: dict | None) -> dict:
    from provisa.api_source.models import ApiEndpoint

    table = ApiEndpoint(
        source_id="kg",
        path="/ds/sparql",
        method="POST",
        table_name="t",
        columns=COLUMNS,
        body_encoding="form",
        query_template=TEMPLATE,
        response_normalizer="sparql_bindings",
    )
    return sc.configured("kg", url, sc.held(auth, "kg")[0], [table])


class Worker:
    """The SPARQL source's code started in the Rust worker against ``served``."""

    def __init__(self, tmp_path, served: Endpoint, auth: dict | None) -> None:
        self.config = _config(served.url, auth)
        sc.write_code(tmp_path, self.config)
        self.code = sc.SparqlCode.load(tmp_path)
        self.manifest = self.code.manifest()
        command = self.code.host_command(tmp_path, self.manifest)
        secrets = {"credential": auth[_credential(auth)]} if auth else {}
        grant = services.ServiceGrant(org_id="acme", source_id="kg", secrets=secrets, admin_db=None)
        self.worker = w.Worker("kg", "0" * 64, replace(command, services=grant))
        self.worker.start()

    def rows(self, **context) -> list[dict]:
        from provisa.codesource.arrow_rows import row_schema, schema_text

        export = self.manifest.export("t")
        given = {"filters": [], "order_by": [], "limit": None, "columns": ALL, **context}
        batches = self.worker.rows(
            "t",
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


def _credential(auth: dict) -> str:
    return "token" if auth["type"] == "bearer" else "password"


def _python_auth(auth: dict | None) -> Any:
    from provisa.sparql.source import sparql_auth

    if auth is None:
        return None
    return sparql_auth("kg", {"auth": auth["type"]}, auth.get("username"), auth[_credential(auth)])


def _through_python(url: str, auth: dict | None, query: str) -> list[dict]:
    from provisa.api_source.caller import answer_rows, call_api
    from provisa.sparql.source import (
        SparqlSourceConfig,
        build_api_source,
        build_endpoint,
        sparql_headers,
    )

    cfg = SparqlSourceConfig(source_id="kg", endpoint_url=url, auth=_python_auth(auth))
    source = build_api_source(cfg)
    table = build_endpoint(cfg, "t", TEMPLATE, COLUMNS)

    async def run() -> list[dict]:
        answer = await call_api(
            table, {"query": query}, source.base_url, source.auth, source_headers=sparql_headers()
        )
        rows, _ = answer_rows(table, answer)
        return rows

    return asyncio.run(run())


def _said(raised: BaseException) -> str:
    return f"{type(raised).__name__}: {raised}"


def _as_landed(row: dict) -> dict:
    """A worker's row as the API caller's holds it: a timestamp as its UTC wall time, no zone."""
    at = row.get("at")
    if isinstance(at, datetime) and at.tzinfo is not None:
        row = {**row, "at": at.astimezone(timezone.utc).replace(tzinfo=None)}
    return row


@pytest.fixture
def both(tmp_path, monkeypatch):
    """Read ``context``'s table through the worker and through the API caller, each from an
    endpoint answering ``answers`` in turn: each read's requests, and its rows or its error."""
    from provisa.core import secrets_store

    async def decrypted(admin_db, org_id, owner_id):
        return {"kg_token": "s3cret"} if org_id == "acme" else {}

    async def audit(grant, name, outcome):
        return None

    monkeypatch.setattr(secrets_store, "_decrypted", decrypted)
    monkeypatch.setattr(services, "_audit", audit)
    monkeypatch.setenv("KG_TOKEN", "s3cret")

    def read(answers: list[Answer], auth: dict | None = None, **context) -> list:
        out = []
        with endpoint() as served:
            started = Worker(tmp_path, served, auth)
            try:
                given = {"filters": [], "order_by": [], "limit": None, "columns": ALL, **context}
                query = started.code.read_context("t", given)["query"]
                python_auth = (
                    None if auth is None else {**auth, _credential(auth): "${env:KG_TOKEN}"}
                )
                for read_it in (
                    lambda: [_as_landed(r) for r in started.rows(**context)],
                    lambda: _through_python(served.url, python_auth, query),
                ):
                    served.answers = list(answers)
                    served.requests.clear()
                    try:
                        answered: Any = read_it()
                    except w.CodeFailed as failed:
                        answered = failed.said
                    except Exception as raised:  # noqa: BLE001 -- the Python read's, by its text
                        answered = _said(raised)
                    out.append((list(served.requests), answered))
            finally:
                started.stop()
        return out

    return read


def _bindings(*rows: dict) -> dict:
    return {"head": {"vars": ALL}, "results": {"bindings": list(rows)}}


def _lit(value: str, datatype: str | None = None, **more: str) -> dict:
    term = {"type": "literal", "value": value, **more}
    if datatype is not None:
        term["datatype"] = _XSD + datatype
    return term


def test_each_value_is_typed_as_the_api_callers_flattener_types_it(both):
    answer = _bindings(
        {
            "name": {"type": "uri", "value": "http://ex.org/a"},
            "n": _lit("42", "integer"),
            "x": _lit("1.5e3", "double"),
            "ok": _lit("true", "boolean"),
            "day": _lit("2002-09-24", "date"),
            "at": _lit("2002-05-30T09:30:10.5", "dateTime"),
        },
        {
            "name": _lit("chat", **{"xml:lang": "fr"}),
            "n": _lit(" -7 ", "integer"),
            "x": _lit("NaN", "double"),
            "ok": _lit("0", "boolean"),
            "day": _lit("20200101", "date"),
            "at": _lit("2002-05-30T09:30:10-06:00", "dateTime"),
        },
        {
            "name": {"type": "bnode", "value": "b0"},
            "x": _lit("-INF", "double"),
            "ok": _lit("1", "boolean"),
            "at": _lit("2002-05-30T09:30:10Z", "dateTime"),
        },
        {"n": _lit("12", "decimal"), "x": _lit("3", "integer")},
    )
    worker, python = both([(200, answer, {})])
    assert worker[0] == python[0]
    rows = worker[1]
    assert _nan_rows_same(rows, python[1])
    assert rows[0] == {
        "name": "http://ex.org/a",
        "n": 42,
        "x": 1500.0,
        "ok": True,
        "day": date(2002, 9, 24),
        "at": datetime(2002, 5, 30, 9, 30, 10, 500000),
    }
    assert rows[1]["at"] == datetime(2002, 5, 30, 15, 30, 10) and rows[1]["ok"] is False
    assert rows[2]["n"] is None and rows[2]["day"] is None  # unbound
    assert rows[2]["x"] == float("-inf")


def _nan_rows_same(rows: list[dict], expected: list[dict]) -> bool:
    """``rows`` and ``expected`` the same, a NaN the same as a NaN."""

    def held(row: dict) -> dict:
        return {k: "NaN" if isinstance(v, float) and v != v else v for k, v in row.items()}

    return [held(r) for r in rows] == [held(r) for r in expected]


def _requests_and_answers_same(worker, python) -> None:
    assert worker[0] == python[0]
    assert worker[1] == python[1]


def test_the_request_is_the_api_callers_the_compiled_query_its_form(both):
    answer = _bindings({"n": _lit("3", "integer")})
    auth = {"type": "bearer", "token": "${secret:kg_token}"}
    worker, python = both(
        [(200, answer, {})],
        auth,
        columns=["n"],
        filters=[{"column": "n", "op": "gt", "value": 2}],
        order_by=[{"column": "n", "descending": True, "nulls_first": True}],
        limit=10,
    )
    _requests_and_answers_same(worker, python)
    [(method, path, headers, form)] = worker[0]
    assert (method, path) == ("POST", "/ds/sparql")
    assert headers["accept"] == "application/sparql-results+json"
    assert headers["content-type"] == "application/x-www-form-urlencoded"
    assert headers["authorization"] == "Bearer s3cret"
    assert headers["user-agent"].startswith("Provisa/")
    [query] = form["query"]
    assert query.startswith("PREFIX ex: <http://ex.org/>\nSELECT ?n WHERE {")
    assert "FILTER(?n > 2)" in query
    assert query.endswith("ORDER BY DESC(!BOUND(?n)) DESC(?n)\nLIMIT 10")


def test_a_basic_credential_is_sent_as_the_api_caller_sends_it(both):
    auth = {"type": "basic", "username": "reader", "password": "${secret:kg_token}"}
    worker, python = both([(200, _bindings(), {})], auth)
    _requests_and_answers_same(worker, python)
    expected = "Basic " + base64.b64encode(b"reader:s3cret").decode()
    assert worker[0][0][2]["authorization"] == expected


def test_a_value_its_column_cannot_hold_fails_the_read_with_the_same_words(both):
    worker, python = both([(200, _bindings({"n": _lit("4.5", "decimal")}), {})])
    _requests_and_answers_same(worker, python)
    assert worker[1] == ("ValueError: column 'n' was given a value that is not of type integer")


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("ok", "yes"),
        ("day", "2002-09-24Z"),
        ("day", "2002-02-30"),
        ("day", "2002-13-01"),
        ("at", "noon"),
        ("at", "2002-05-30T24:00"),
        ("at", "2002-05-30T10:00+25:01"),
        ("at", "0001-01-01T00:00+01:00"),
        ("x", "many"),
    ],
)
def test_each_malformed_value_fails_as_the_flattener_fails(both, column, value):
    worker, python = both([(200, _bindings({column: _lit(value)}), {})])
    _requests_and_answers_same(worker, python)


def test_an_integer_past_64_bits_is_refused_by_the_worker_by_name(tmp_path, both):
    worker, _ = both([(200, _bindings({"n": _lit("9" * 20, "integer")}), {})])
    assert "OverflowError" in worker[1]


def test_a_refusal_that_may_pass_is_asked_again(both):
    answers = [(503, {}, {"Retry-After": "0"}), (200, _bindings({"n": _lit("1")}), {})]
    worker, python = both(answers)
    _requests_and_answers_same(worker, python)
    assert len(worker[0]) == 2


def test_a_refusal_every_time_fails_after_the_retries_with_the_same_words(both):
    worker, python = both([(500, b"boom", {"Retry-After": "0", "Content-Type": "text/plain"})])
    _requests_and_answers_same(worker, python)
    assert "API call failed after 3 retries: 500 (Retry-After: 0) boom" in worker[1]


def test_an_endpoint_not_found_fails_by_name(both):
    worker, python = both([(404, {}, {})])
    _requests_and_answers_same(worker, python)
    assert "ApiNotFoundError: 404 Not Found" in worker[1]


def test_a_client_error_fails_as_raise_for_status_raises_it(both):
    worker, python = both([(400, b"bad query", {"Content-Type": "text/plain"})])
    _requests_and_answers_same(worker, python)


def test_an_answer_that_is_not_json_fails_with_the_same_words(both):
    worker, python = both([(200, b"<sparql/>", {"Content-Type": "application/sparql-results+xml"})])
    _requests_and_answers_same(worker, python)
    assert "ApiAnswerNotJson" in worker[1]


def test_an_answer_with_no_bindings_has_no_rows(both):
    worker, python = both([(200, {"boolean": True}, {})])
    _requests_and_answers_same(worker, python)
    assert worker[1] == []
