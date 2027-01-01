# Copyright (c) 2026 Kenneth Stott
# Canary: 5c1e7a2d-9b34-4f60-8d21-3e7f0a9c4b58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2491: a Qdrant source's collection table read by Provisa's Rust worker, against Qdrant's
REST scroll served on an ephemeral loopback port by Qdrant's own client (an in-process Qdrant),
answers value for value what Provisa's Python driver answers for the same read over the same
points: each page read in turn past the first, the filters sent in Qdrant's own form, a limit
sent where every filter was, the API key read from its declared secret, a value of another type
than its column's refused with the driver's words, and a failed request raised with the client's.
"""

# Requirements: REQ-2491, REQ-2267

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from qdrant_client import QdrantClient, models

from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.qdrant import code_source as qc
from provisa.qdrant.direct import QdrantDriver
from provisa.qdrant.fetch import QdrantConnection
from provisa.transpiler.bind_style import TREE
from tests.bound_statements import bound

pytestmark = pytest.mark.unit

POINTS = 600  # past two of the worker's pages of 256

COLUMNS = [
    ("id", "bigint", "@id"),
    ("title", "text", None),
    ("lang", "text", None),
    ("pages", "integer", "meta.pages"),
    ("score", "double", None),
    ("ok", "boolean", None),
    ("at", "timestamptz", None),
    ("day", "date", None),
    ("tags", "json", None),
    ("amount", "numeric", None),
    ("body_vec", "json", "@vector.text"),
]
ALL = [c[0] for c in COLUMNS]

TABLE = {
    "id": 9,
    "source_id": "vec",
    "schema_name": "default",
    "table_name": "docs",
    "query_template": None,
    "columns": [
        {
            "column_name": name,
            "data_type": data_type,
            "path": path,
            "embedding": name == "body_vec",
            "native_filter_type": None,
        }
        for name, data_type, path in COLUMNS
    ],
}

_STAMPS = ["2024-01-02T03:04:05Z", "2024-01-02 03:04:05", "2024-01-02T23:30:00.123-05:30"]


def _payload(i: int) -> dict:
    payload: dict = {
        "lang": ["en", "de", "fr"][i % 3],
        "meta": {"pages": i % 13},
        "score": i / 3 if i % 4 else i,
        "ok": i % 2 == 0,
        "at": _STAMPS[i % 3],
        "day": ["2024-02-29", "2024-03-01T01:00:00+02:00"][i % 2],
        "tags": [f"t{i % 5}", {"n": i}],
        "amount": [i, i / 8][i % 2],
    }
    if i % 7:
        payload["title"] = f"title {i}"
    if i % 11 == 0:
        payload["lang"] = None
    if i % 17 == 0:
        del payload["meta"]
    return payload


@pytest.fixture
def points(monkeypatch):
    """An in-process Qdrant holding ``docs``: POINTS points of a named vector ``text``."""
    from provisa.api import app as app_mod

    client = QdrantClient(":memory:")
    client.create_collection(
        "docs",
        vectors_config={"text": models.VectorParams(size=2, distance=models.Distance.COSINE)},
    )
    client.upsert(
        "docs",
        points=[
            models.PointStruct(id=i, vector={"text": [1.0, i / POINTS]}, payload=_payload(i))
            for i in range(1, POINTS + 1)
        ],
    )
    monkeypatch.setattr(QdrantConnection, "client", lambda self: client)
    monkeypatch.setattr(app_mod.state, "tables", [TABLE], raising=False)
    return client


@dataclass
class Served:
    url: str = ""
    requests: list[tuple[str, dict[str, str], dict]] = field(default_factory=list)
    status: int | None = None


@contextmanager
def rest(client: QdrantClient) -> Iterator[Served]:
    """Qdrant's REST scroll, answered by ``client``."""
    served = Served()

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length))
            headers = {k.lower(): v for k, v in self.headers.items()}
            served.requests.append((self.path, headers, body))
            if served.status is not None:
                data = b'{"status":{"error":"Wrong input: Collection `docs` is gone"}}'
                self.send_response(served.status)
            else:
                collection = self.path.split("/")[2]
                found = body.get("filter")
                page, next_offset = client.scroll(
                    collection,
                    scroll_filter=None if found is None else models.Filter.model_validate(found),
                    limit=body["limit"],
                    offset=body.get("offset"),
                    with_payload=body["with_payload"],
                    with_vectors=body["with_vector"],
                )
                result = {
                    "points": [
                        {"id": p.id, "payload": p.payload, "vector": p.vector} for p in page
                    ],
                    "next_page_offset": next_offset,
                }
                data = json.dumps({"result": result, "status": "ok", "time": 0.0}).encode()
                self.send_response(200)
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


class Read:
    """The source's code started in the Rust worker against ``served``."""

    def __init__(self, tmp_path, served: Served, password: str | None) -> None:
        row = {"host": served.url, "port": None, "username": None, "password_ref": password}
        config, secrets, refused = qc.configuration("vec", row, [TABLE])
        assert refused == {}
        qc.write_code(tmp_path, config)
        self.code = qc.QdrantCode.load(tmp_path)
        self.manifest = self.code.manifest()
        command = self.code.host_command(tmp_path, self.manifest)
        grant = services.ServiceGrant(
            org_id="acme", source_id="vec", secrets=secrets, admin_db=None
        )
        self.worker = w.Worker("vec", "0" * 64, replace(command, services=grant))
        self.worker.start()

    def rows(self, **context) -> list[dict]:
        from provisa.codesource.arrow_rows import row_schema, schema_text

        export = self.manifest.export("docs")
        given = {"filters": [], "order_by": [], "limit": None, "columns": ALL, **context}
        batches = self.worker.rows(
            "docs",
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
        return {"qdrant": "k3y"} if org_id == "acme" else {}

    async def audit(grant, name, outcome):
        return None

    monkeypatch.setattr(secrets_store, "_decrypted", decrypted)
    monkeypatch.setattr(services, "_audit", audit)
    started: list[Read] = []

    def start(served: Served, password: str | None = None) -> Read:
        started.append(Read(tmp_path, served, password))
        return started[-1]

    yield start
    for one in started:
        one.stop()


async def _driver_rows(columns: list[str], where: str = "", limit: int | None = None) -> list:
    """The rows Provisa's Python driver reads for the same statement over the same points."""
    driver = QdrantDriver()
    driver.bind_source("vec")
    driver._conn = QdrantConnection(url="http://q", api_key=None)
    sql = 'SELECT {} FROM "default"."docs"{}{}'.format(
        ", ".join(f'"{c}"' for c in columns),
        f" WHERE {where}" if where else "",
        f" LIMIT {limit}" if limit is not None else "",
    )
    result = await driver.execute(bound(sql, [], style=TREE, dialect="qdrant"))
    return [dict(zip(result.column_names, row)) for row in result.rows]


def _projected(rows: list[dict], columns: list[str]) -> list[dict]:
    return [{c: r[c] for c in columns} for r in rows]


# Each read: its context's filters, the same filters as SQL, and whether each is sent exactly.
CASES = [
    pytest.param([], "", True, id="every-point"),
    pytest.param([{"column": "lang", "op": "eq", "value": "en"}], "\"lang\" = 'en'", True, id="eq"),
    pytest.param(
        [{"column": "lang", "op": "ne", "value": "en"}], "\"lang\" <> 'en'", True, id="ne"
    ),
    pytest.param(
        [{"column": "lang", "op": "in", "value": ["de", "fr"]}],
        "\"lang\" IN ('de', 'fr')",
        True,
        id="in",
    ),
    pytest.param([{"column": "id", "op": "eq", "value": 300}], '"id" = 300', True, id="id"),
    pytest.param(
        [{"column": "id", "op": "in", "value": [3, 299, 598]}],
        '"id" IN (3, 299, 598)',
        True,
        id="ids",
    ),
    pytest.param(
        [{"column": "score", "op": "gte", "value": 150}], '"score" >= 150', True, id="range"
    ),
    pytest.param([{"column": "ok", "op": "eq", "value": True}], '"ok" = TRUE', True, id="boolean"),
    pytest.param(
        [
            {"column": "lang", "op": "eq", "value": "de"},
            {"column": "score", "op": "lt", "value": 40},
        ],
        '"lang" = \'de\' AND "score" < 40',
        True,
        id="and",
    ),
    pytest.param(
        [{"column": "pages", "op": "gt", "value": 9}], '"pages" > 9', False, id="dotted-path"
    ),
]


@pytest.mark.parametrize(("filters", "where", "exact"), CASES)
async def test_the_worker_reads_what_the_python_driver_reads(read, points, filters, where, exact):
    expected = await _driver_rows(ALL, where)
    with rest(points) as served:
        rows = read(served).rows(filters=filters)
    if not exact:
        # A filter not sent exactly keeps more points; the engine applies it to the rows.
        assert len(rows) >= len(expected)
        held = {r["id"] for r in expected}
        rows = [r for r in rows if r["id"] in held]
    assert rows == expected
    sent = [b.get("filter") for _, _, b in served.requests]
    if filters and exact:
        assert all(s is not None for s in sent)
    if not filters:
        assert len(served.requests) == 3  # 256 + 256 + 88 points


async def test_a_limit_is_sent_where_every_filter_was(read, points):
    # 300 points are ok: the limit, not the filter, ends the read, on its second page.
    expected = await _driver_rows(["id", "title"], '"ok" = TRUE', limit=290)
    with rest(points) as served:
        rows = read(served).rows(
            columns=["id", "title"],
            filters=[{"column": "ok", "op": "eq", "value": True}],
            limit=290,
        )
    assert len(expected) == 290
    assert _projected(rows, ["id", "title"]) == expected
    assert [b["limit"] for _, _, b in served.requests] == [256, 34]
    # Only the fields read are asked for, and no vector.
    assert all(b["with_payload"] == ["title"] for _, _, b in served.requests)
    assert all(b["with_vector"] is False for _, _, b in served.requests)


async def test_a_limit_is_not_sent_past_a_filter_that_was_not(read, points):
    with rest(points) as served:
        rows = read(served).rows(
            columns=["id"], filters=[{"column": "pages", "op": "gt", "value": 9}], limit=5
        )
    assert len(rows) > 5  # every point the filter keeps: the engine applies the limit
    assert all(b["limit"] == 256 for _, _, b in served.requests)


async def test_the_columns_not_read_are_null(read, points):
    expected = await _driver_rows(["id", "body_vec"], '"id" = 7')
    with rest(points) as served:
        rows = read(served).rows(
            columns=["id", "body_vec"], filters=[{"column": "id", "op": "eq", "value": 7}]
        )
    assert rows == [{**dict.fromkeys(ALL), **expected[0]}]
    assert served.requests[0][2]["with_vector"] == ["text"]
    assert served.requests[0][2]["with_payload"] is False


async def test_a_value_of_another_type_is_refused_with_the_drivers_words(read, points):
    from provisa.mongodb.pipeline_rows import PipelineOutputMismatch

    points.set_payload("docs", payload={"title": 12}, points=[5])
    with pytest.raises(PipelineOutputMismatch) as driver_said:
        await _driver_rows(["id", "title"])
    with rest(points) as served:
        with pytest.raises(w.CodeFailed) as worker_said:
            read(served).rows(columns=["id", "title"])
    assert f"PipelineOutputMismatch: {driver_said.value}" in str(worker_said.value)


async def test_an_unparsable_timestamp_is_refused_with_the_drivers_words(read, points):
    from provisa.mongodb.pipeline_rows import PipelineOutputMismatch

    points.set_payload("docs", payload={"at": "someday"}, points=[8])
    with pytest.raises(PipelineOutputMismatch) as driver_said:
        await _driver_rows(["id", "at"])
    with rest(points) as served:
        with pytest.raises(w.CodeFailed) as worker_said:
            read(served).rows(columns=["id", "at"])
    assert f"PipelineOutputMismatch: {driver_said.value}" in str(worker_said.value)


def test_the_api_key_is_read_from_its_declared_secret(read, points):
    with rest(points) as served:
        read(served, "${secret:qdrant}").rows(
            columns=["id"], filters=[{"column": "id", "op": "eq", "value": 1}]
        )
    assert served.requests[0][1]["api-key"] == "k3y"


def test_no_key_sends_none(read, points):
    with rest(points) as served:
        read(served).rows(columns=["id"], filters=[{"column": "id", "op": "eq", "value": 1}])
    assert "api-key" not in served.requests[0][1]


def test_a_failed_request_is_raised_with_the_clients_words(read, points):
    with rest(points) as served:
        served.status = 404
        with pytest.raises(w.CodeFailed) as failed:
            read(served).rows(columns=["id"])
    assert (
        "UnexpectedResponse: Unexpected Response: 404 (Not Found)\nRaw response content:\n"
        'b\'{"status":{"error":"Wrong input: Collection `docs` is gone"}}\''
    ) in str(failed.value)


@pytest.fixture
def unnamed(monkeypatch):
    """A collection of an unnamed vector, its ids UUIDs."""
    client = QdrantClient(":memory:")
    client.create_collection(
        "flat", vectors_config=models.VectorParams(size=2, distance=models.Distance.DOT)
    )
    client.upsert(
        "flat",
        points=[
            models.PointStruct(
                id="5c56c793-69f3-4fbf-87e6-c4bf54c28c26", vector=[0.5, 0.25], payload={"n": 1}
            ),
            models.PointStruct(
                id="936da01f-9abd-4d9d-80c7-02af85c822a8", vector=[1.0, 0.0], payload={}
            ),
        ],
    )
    monkeypatch.setattr(QdrantConnection, "client", lambda self: client)
    return client


def test_an_unnamed_vector_and_uuid_ids_are_read_as_the_driver_reads_them(
    tmp_path, monkeypatch, unnamed
):
    import asyncio

    from provisa.api import app as app_mod

    table = {
        **TABLE,
        "table_name": "flat",
        "columns": [
            {"column_name": "id", "data_type": "text", "path": "@id", "native_filter_type": None},
            {"column_name": "n", "data_type": "bigint", "path": None, "native_filter_type": None},
            {
                "column_name": "vector",
                "data_type": "json",
                "path": "@vector",
                "native_filter_type": None,
            },
        ],
    }
    monkeypatch.setattr(app_mod.state, "tables", [table], raising=False)
    driver = QdrantDriver()
    driver.bind_source("vec")
    driver._conn = QdrantConnection(url="http://q", api_key=None)
    result = asyncio.run(
        driver.execute(
            bound(
                'SELECT "id", "n", "vector" FROM "default"."flat"', [], style=TREE, dialect="qdrant"
            )
        )
    )
    expected = [dict(zip(result.column_names, row)) for row in result.rows]
    with rest(unnamed) as served:
        row = {"host": served.url, "port": None, "username": None, "password_ref": None}
        config, secrets, _ = qc.configuration("vec", row, [table])
        qc.write_code(tmp_path, config)
        code = qc.QdrantCode.load(tmp_path)
        manifest = code.manifest()
        grant = services.ServiceGrant(org_id="acme", source_id="vec", secrets={}, admin_db=None)
        worker = w.Worker(
            "vec", "0" * 64, replace(code.host_command(tmp_path, manifest), services=grant)
        )
        worker.start()
        try:
            from provisa.codesource.arrow_rows import row_schema, schema_text

            export = manifest.export("flat")
            context = {
                "filters": [],
                "order_by": [],
                "limit": None,
                "columns": ["id", "n", "vector"],
            }
            rows = [
                r
                for batch in worker.rows(
                    "flat",
                    "table",
                    [],
                    [],
                    schema=schema_text(row_schema(manifest, export)),
                    takes=export.takes,
                    context=context,
                )
                for r in batch
            ]
        finally:
            worker.stop()
    assert rows == expected
    assert served.requests[0][2]["with_vector"] is True


def test_a_source_whose_code_serves_no_table_is_served_with_none(tmp_path):
    """A source whose key is given as a value: its code serves no table and is still read and
    started, so the schema build does not log the source unavailable; its tables keep the
    driver's reads (codesource.attach.attached finds no export of theirs)."""
    from provisa.codesource.builtin import served

    row = {"host": "http://q", "port": None, "username": None, "password_ref": "plain-key"}
    config, secrets, refused = qc.configuration("vec", row, [TABLE])
    assert config["tables"] == {} and secrets == {} and list(refused) == ["docs"]
    qc.write_code(tmp_path, config)
    manifest, command = served(tmp_path, "qdrant")
    assert manifest.exports == ()
    grant = services.ServiceGrant(org_id="acme", source_id="vec", secrets={}, admin_db=None)
    worker = w.Worker("vec", "0" * 64, replace(command, services=grant))
    worker.start()
    worker.stop()
