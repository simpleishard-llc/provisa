# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a1d62-94b7-4e0c-8a25-6c1e7d9b04fa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cosmos DB container table read by Provisa's Rust worker (REQ-2491), against a real HTTP server
on an ephemeral loopback port speaking the Cosmos DB REST API: the container's partition key ranges
read, the compiled query POSTed to each range and paged by its continuation, every request signed
as azure-cosmos signs it (or carrying a Microsoft Entra token), a throttled request asked again
after the wait the account names, a refusal raised with the account's words, and a limited read
stopping once it holds its rows.

PARITY. Each document is read twice: through the worker, and through the Python reader a container
table was read by before (cosmosdb.loader, over azure-cosmos), and both must answer the same rows
value for value, or the same refusal."""

# Requirements: REQ-2491, REQ-2267, REQ-1982
from __future__ import annotations

import base64
import json
import re
import threading
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.cosmosdb import code_source as cc

pytestmark = pytest.mark.unit

KEY = base64.b64encode(b"the account key of the loopback account").decode()
SECRET = "${secret:cosmos_key}"

COLUMNS = [
    {"column_name": "id", "data_type": "varchar", "path": None},
    {"column_name": "total", "data_type": "double", "path": None},
    {"column_name": "count", "data_type": "bigint", "path": None},
    {"column_name": "amount", "data_type": "numeric", "path": None},
    {"column_name": "paid", "data_type": "boolean", "path": None},
    {"column_name": "city", "data_type": "text", "path": "address.city"},
    {"column_name": "placed", "data_type": "date", "path": None},
    {"column_name": "at", "data_type": "timestamptz", "path": None},
    {"column_name": "meta", "data_type": "json", "path": None},
    {"column_name": "ts", "data_type": "bigint", "path": "_ts"},
    {"column_name": "rid", "data_type": "varchar", "path": "_rid"},
]
NAMES = [c["column_name"] for c in COLUMNS]
TABLE = {
    "source_id": "cosmos",
    "schema_name": "shop",
    "table_name": "orders",
    "query_template": None,
    "columns": [{**c, "native_filter_type": None} for c in COLUMNS],
}

DOCUMENTS = [
    {
        "id": "o1",
        "total": 120.5,
        "count": 3,
        "amount": 12.5,
        "paid": True,
        "address": {"city": "Oslo", "zip": "0150"},
        "placed": "2025-03-02",
        "at": "2025-03-02T10:20:30.1234567Z",
        "meta": {"tags": ["a", "b"], "n": 1},
        "_ts": 1740910830,
        "_rid": "abc==",
        "_etag": '"0000"',
    },
    {
        "id": "o2",
        "total": 3,
        "count": None,
        "amount": 1e20,
        "paid": False,
        "address": "not a document",
        "placed": "2025-03-05T23:30:00-05:00",
        "at": "2025-03-05 01:02:03+05:30",
        "meta": [1, None, "x"],
        "_ts": 1740910831,
    },
    {"id": "o3", "_ts": 1740910832, "_rid": "def=="},
    {
        "id": "o4",
        "total": -0.0,
        "count": 9007199254740993,
        "amount": 7,
        "placed": "20250401",
        "at": "2025-04-01T08",
        "meta": "text",
        "_ts": 1740910833,
    },
]


#: Cosmos's default indexing policy: every path indexed but the _etag.
DEFAULT_POLICY = {
    "indexingMode": "consistent",
    "automatic": True,
    "includedPaths": [{"path": "/*"}],
    "excludedPaths": [{"path": '/"_etag"/?'}],
}


@dataclass
class Account:
    """The scripted account: its documents by partition key range, every request it was sent, and
    the answers it gives first, in turn, before its own."""

    url: str = ""
    ranges: dict[str, list[dict]] = field(default_factory=dict)
    page: int = 2
    requests: list[dict] = field(default_factory=list)
    first: list[tuple[int, dict, dict]] = field(default_factory=list)
    token: str | None = None
    policy: dict = field(default_factory=lambda: dict(DEFAULT_POLICY))


def _signed(verb: str, kind: str, link: str, date_text: str) -> str:
    """The master-key signature azure-cosmos itself writes (azure/cosmos/auth.py), quoted as its
    request does (azure/cosmos/_base.py)."""
    from azure.cosmos import auth

    sign = vars(auth)["__get_authorization_token_using_master_key"]
    token = sign(verb, link, kind, {"x-ms-date": date_text}, KEY)
    return urllib.parse.quote(token, "-_.!~*'()")


_ALIAS = re.compile(r'"(v\d+)": c((?:\["[^"]*"\])+)')


def _projected(query: str, document: dict) -> dict:
    """``document`` as the query's ``SELECT VALUE {...}`` projects it: an undefined value left out."""
    out = {}
    for alias, path in _ALIAS.findall(query):
        node = document
        for part in re.findall(r'\["([^"]*)"\]', path):
            if not isinstance(node, dict) or part not in node:
                break
            node = node[part]
        else:
            out[alias] = node
    return out


@contextmanager
def account() -> Iterator[Account]:
    served = Account()

    class _Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: dict, headers: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def _answer(self, verb: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode()
            headers = {k.lower(): v for k, v in self.headers.items()}
            path = urllib.parse.unquote(self.path)
            served.requests.append({"verb": verb, "path": path, "headers": headers, "body": body})
            if path.endswith("/oauth2/v2.0/token"):
                form = urllib.parse.parse_qs(body)
                served.token = f"token-for-{form['client_id'][0]}-{form['scope'][0]}"
                self._send(200, {"access_token": served.token, "expires_in": 3600}, {})
                return
            if served.first:
                self._send(*served.first.pop(0))
                return
            kind = path.rsplit("/", 1)[1]
            link = path.strip("/").rsplit("/", 1)[0]
            if kind not in ("pkranges", "docs"):
                kind, link = "colls", path.strip("/")
            expected = (
                urllib.parse.quote(f"type=aad&ver=1.0&sig={served.token}", "-_.!~*'()")
                if served.token
                else _signed(verb, kind, link, headers["x-ms-date"])
            )
            if headers.get("authorization") != expected:
                self._send(401, {"code": "Unauthorized", "message": "bad signature"}, {})
                return
            if kind == "colls":
                self._send(200, {"id": "orders", "indexingPolicy": served.policy}, {})
                return
            if kind == "pkranges":
                ranges = [{"id": r, "parents": []} for r in served.ranges]
                # A range a split left: its children are listed beside it.
                ranges.append({"id": "gone"})
                ranges[0]["parents"] = ["gone"]
                self._send(200, {"PartitionKeyRanges": ranges}, {})
                return
            query = json.loads(body)["query"]
            documents = served.ranges[headers["x-ms-documentdb-partitionkeyrangeid"]]
            at = int(headers.get("x-ms-continuation") or 0)
            page = [_projected(query, d) for d in documents[at : at + served.page]]
            more = {"x-ms-continuation": str(at + served.page)}
            self._send(200, {"Documents": page}, more if at + served.page < len(documents) else {})

        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            self._answer("POST")

        def do_GET(self) -> None:  # noqa: N802
            self._answer("GET")

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    served.url = f"http://127.0.0.1:{server.server_address[1]}/"
    try:
        yield served
    finally:
        server.shutdown()
        server.server_close()


class Read:
    """A Cosmos DB source's code started in the Rust worker against ``served``."""

    def __init__(self, tmp_path, served: Account, hints: dict) -> None:
        row = {
            "host": served.url,
            "database": "shop",
            "password_ref": SECRET,
            "federation_hints": hints,
        }
        config, secrets, _ = cc.configuration("cosmos", row, [TABLE])
        cc.write_code(tmp_path, config)
        self.code = cc.CosmosCode.load(tmp_path)
        self.manifest = self.code.manifest()
        command = self.code.host_command(tmp_path, self.manifest)
        operations = json.loads(command.stdin)
        operations["authority"] = served.url.rstrip("/")
        command = replace(command, stdin=json.dumps(operations))
        grant = services.ServiceGrant(
            org_id="acme", source_id="cosmos", secrets=secrets, admin_db=None
        )
        self.worker = w.Worker("cosmos", "0" * 64, replace(command, services=grant))
        self.worker.start()

    def rows(self, **context) -> list[dict]:
        from provisa.codesource.arrow_rows import row_schema, schema_text

        export = self.manifest.export("orders")
        given = {"filters": [], "order_by": [], "limit": None, "columns": NAMES, **context}
        batches = self.worker.rows(
            "orders",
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
def read(tmp_path, monkeypatch):
    from provisa.core import secrets_store

    async def decrypted(admin_db, org_id, owner_id):
        return {"cosmos_key": KEY} if org_id == "acme" else {}

    async def audit(grant, name, outcome):
        return None

    monkeypatch.setattr(secrets_store, "_decrypted", decrypted)
    monkeypatch.setattr(services, "_audit", audit)
    started: list[Read] = []

    def start(served: Account, hints: dict | None = None) -> Read:
        started.append(Read(tmp_path, served, hints or {}))
        return started[-1]

    yield start
    for one in started:
        one.stop()


def _python_rows(documents: list[dict], monkeypatch) -> list[dict]:
    """The rows the Python reader reads ``documents`` as: the container table's whole-table load
    (cosmosdb.loader), its azure-cosmos container answering them as one page."""
    import asyncio

    from provisa.cosmosdb import fetch
    from provisa.cosmosdb.loader import make_cosmosdb_loader

    container = MagicMock()
    container.query_items.return_value.by_page.return_value = iter([documents])
    monkeypatch.setattr(fetch.CosmosConnection, "container", lambda self, name: container)
    source = SimpleNamespace(
        id="cosmos",
        host="https://acct.documents.azure.com:443/",
        database="shop",
        password=KEY,
        federation_hints={},
    )
    table = SimpleNamespace(
        table_name="orders",
        query_template=None,
        columns=[
            SimpleNamespace(
                name=c["column_name"],
                data_type=c["data_type"],
                path=c["path"],
                native_filter_type=None,
            )
            for c in COLUMNS
        ],
    )
    return asyncio.run(make_cosmosdb_loader()(source, table))


def _by_id(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: r["id"])


def test_each_value_is_read_as_the_python_reader_reads_it(read, monkeypatch):
    with account() as served:
        served.ranges = {"0": DOCUMENTS[:3], "1": DOCUMENTS[3:]}
        rows = read(served).rows()
    python = _python_rows([dict(d) for d in DOCUMENTS], monkeypatch)
    assert _by_id(rows) == _by_id(python)
    o1, o2, o3, o4 = _by_id(rows)
    assert o1["amount"] == Decimal("12.5") and o2["amount"] == Decimal("1E+20")
    assert o1["at"] == datetime(2025, 3, 2, 10, 20, 30, 123456, tzinfo=timezone.utc)
    assert o2["placed"] == date(2025, 3, 5)  # the day of its own offset, as Python reads it
    assert o1["meta"] == {"tags": ["a", "b"], "n": 1} and o4["meta"] == "text"
    assert o1["city"] == "Oslo" and o2["city"] is None
    assert o1["ts"] == 1740910830 and o1["rid"] is None  # _rid is dropped, _ts kept
    assert o3 == {**dict.fromkeys(NAMES), "id": "o3", "ts": 1740910832}


def test_every_range_is_read_through_its_continuation(read):
    with account() as served:
        served.ranges = {"0": DOCUMENTS[:3], "1": DOCUMENTS[3:]}
        read(served).rows(columns=["id"])
    sent = [r for r in served.requests if r["verb"] == "POST"]
    pages = [
        (r["headers"]["x-ms-documentdb-partitionkeyrangeid"], r["headers"].get("x-ms-continuation"))
        for r in sent
    ]
    assert pages == [("0", None), ("0", "2"), ("1", None)]  # the split range "gone" is not read
    first = sent[0]
    assert first["path"] == "/dbs/shop/colls/orders/docs"
    assert first["headers"]["x-ms-documentdb-isquery"] == "True"
    assert first["headers"]["content-type"] == "application/query+json"
    assert first["headers"]["x-ms-version"] == "2020-07-15"
    assert json.loads(first["body"]) == {
        "query": 'SELECT VALUE {"v0": c["id"]} FROM c',
        "parameters": [],
    }


def test_the_filters_are_sent_as_the_compiled_query_its_values_beside_it(read):
    with account() as served:
        served.ranges = {"0": []}
        read(served).rows(columns=["id"], filters=[{"column": "total", "op": "gt", "value": 5}])
    body = json.loads([r for r in served.requests if r["verb"] == "POST"][0]["body"])
    assert body == {
        "query": 'SELECT VALUE {"v0": c["id"]} FROM c WHERE (c["total"] > @p0)',
        "parameters": [{"name": "@p0", "value": 5}],
    }


def test_a_limited_read_stops_once_it_holds_its_rows(read):
    with account() as served:
        served.ranges = {"0": DOCUMENTS[:3], "1": DOCUMENTS[3:]}
        rows = read(served).rows(columns=["id"], limit=1)
    assert [r["id"] for r in rows] == ["o1"]
    sent = [r for r in served.requests if r["verb"] == "POST"]
    assert len(sent) == 1 and json.loads(sent[0]["body"])["query"].startswith("SELECT TOP 1 ")


def test_a_throttled_request_is_asked_again_after_the_wait_it_names(read):
    with account() as served:
        served.ranges = {"0": DOCUMENTS[:1]}
        served.first = [
            (429, {"code": "TooManyRequests", "message": "slow"}, {"x-ms-retry-after-ms": "5"})
        ]
        rows = read(served).rows(columns=["id"])
    assert [r["id"] for r in rows] == ["o1"]
    assert [r["verb"] for r in served.requests][:2] == ["GET", "GET"]


def test_a_refusal_is_raised_with_the_accounts_words(read):
    with account() as served:
        served.ranges = {"0": []}
        served.first = [
            (200, {"PartitionKeyRanges": [{"id": "0"}]}, {}),
            (400, {"code": "BadRequest", "message": "One of the input values is invalid."}, {}),
        ]
        with pytest.raises(w.CodeFailed) as failed:
            read(served).rows(columns=["id"])
    assert (
        "CosmosHttpResponseError: Status code: 400 (BadRequest) One of the input values is invalid."
        in str(failed.value)
    )


def test_a_value_of_another_type_is_refused_as_the_python_reader_refuses_it(read, monkeypatch):
    from provisa.mongodb.pipeline_rows import PipelineOutputMismatch

    odd = [{"id": "o9", "count": "three"}]
    with account() as served:
        served.ranges = {"0": odd}
        with pytest.raises(w.CodeFailed) as failed:
            read(served).rows()
    with pytest.raises(PipelineOutputMismatch) as python:
        _python_rows(odd, monkeypatch)
    assert f"PipelineOutputMismatch: {python.value}" in str(failed.value)


def test_an_entra_service_principal_signs_in_with_its_token(read):
    hints = {"auth": "entra", "tenant_id": "t1", "client_id": "c1"}
    with account() as served:
        served.ranges = {"0": DOCUMENTS[:1]}
        rows = read(served, hints).rows(columns=["id"])
        asked = served.requests[0]
    assert [r["id"] for r in rows] == ["o1"]
    assert asked["path"] == "/t1/oauth2/v2.0/token"
    form = urllib.parse.parse_qs(asked["body"])
    assert form["grant_type"] == ["client_credentials"] and form["client_secret"] == [KEY]
    assert form["scope"] == ["http://127.0.0.1/.default"]


_BY_TOTAL = [{"column": "total", "descending": True, "nulls_first": False}]


def _posted(served: Account) -> list[str]:
    return [json.loads(r["body"])["query"] for r in served.requests if r["verb"] == "POST"]


def test_an_ordered_limited_read_is_sent_ordered_where_every_path_is_indexed(read):
    with account() as served:
        served.ranges = {"0": []}
        read(served).rows(columns=["id"], order_by=_BY_TOTAL, limit=2)
    assert [r["path"] for r in served.requests if r["verb"] == "GET"] == [
        "/dbs/shop/colls/orders",
        "/dbs/shop/colls/orders/pkranges",
    ]
    valued, unvalued = _posted(served)
    assert valued.startswith("SELECT TOP 2 ") and valued.endswith('ORDER BY c["total"] DESC')
    assert unvalued.startswith("SELECT TOP 2 ") and "IS_NULL" in unvalued


def test_an_ordered_read_is_sent_whole_where_a_path_is_not_indexed(read):
    """Cosmos refuses an ORDER BY on a path its indexing policy leaves out: the read is sent with
    no order and no limit, and the engine orders and limits it."""
    with account() as served:
        served.ranges = {"0": DOCUMENTS[:2]}
        served.policy = {**DEFAULT_POLICY, "excludedPaths": [{"path": "/total/?"}]}
        rows = read(served).rows(columns=["id"], order_by=_BY_TOTAL, limit=1)
    assert _posted(served) == ['SELECT VALUE {"v0": c["id"]} FROM c']
    assert sorted(r["id"] for r in rows) == ["o1", "o2"]


@pytest.mark.parametrize(
    "written",
    [
        "2025-03-02",
        "20250302",
        "2025-W10-1",
        "2025W101",
        "2025-W10",
        "2026-W53",
        "2025-W53",
        "2025-03-02T10:20:30,5",
        "2025-03-02T10:20:30.123456789012",
        "0000-01-01",
        "2025-03-02T10:20:30+05:30:15",
        "2025-03-02T10:20:30+05:30:15.5",
        "2025-03-02é10:00",
        "2025-03-0é",
        "2025-03-02T10.5",
        "2025-03-02T10:20.5",
        "2025-03-02T24:00",
        "2025-03-02T10:20:30.",
        "20250302T1020",
        "2025-03-02T10:2030",
        "2025-03-02T10+0530",
        "2025-03-02T10:20:30+24:00",
        "2025-03-02T10-23:59",
        "9999-W52-6",
        "2025-3-2",
        "  2025-03-02",
        "2025-03-02T10:20:30Z",
        "2025-03-02T10:20:30Z+01:00",
        "2025-03-02T10:20:30.1234567x",
        "2025-W01-1-10:00",
        "2025W10110",
        "2025W1010:00",
        "someday",
    ],
)
def test_each_date_text_is_read_or_refused_as_the_python_reader_does(read, monkeypatch, written):
    document = {"id": "d1", "placed": written, "at": written}
    with account() as served:
        served.ranges = {"0": [document]}
        try:
            worker: list[dict] | str = read(served).rows(columns=["id", "placed", "at"])
        except w.CodeFailed as failed:
            worker = str(failed)
    from provisa.mongodb.pipeline_rows import PipelineOutputMismatch

    try:
        python = _python_rows([dict(document)], monkeypatch)
    except PipelineOutputMismatch as refused:
        assert isinstance(worker, str), worker
        assert f"PipelineOutputMismatch: {refused}" in worker
        return
    assert not isinstance(worker, str), worker
    assert [{k: r[k] for k in ("id", "placed", "at")} for r in worker] == [
        {k: r[k] for k in ("id", "placed", "at")} for r in python
    ]
