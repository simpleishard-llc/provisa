# Copyright (c) 2026 Kenneth Stott
# Canary: 0a7d3e59-2c18-4b6f-9e47-d1b85c2f6a93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a Qdrant source's collection table read by the engine through its built-in Rust
code source (REQ-2491), on the qdrant/qdrant image.

The ``test`` instance: an isolated server on each of the DuckDB and PostgreSQL engines, and a Qdrant
this module starts on a leased port and removes, reached through a recording proxy of the module's
own so every request Qdrant is sent is seen. A search over the collection is joined back to the
collection under a condition on the collection: the engine answers the statement, and the
collection's part is read live by the code's worker (``Provisa/...`` its user agent), as scrolls
whose filter holds the condition in Qdrant's own form -- an equality, an inequality, an IN list
of values and of point ids, a range -- never a scroll of the whole collection; a point added
afterwards is in the very next answer. A part whose condition the code does not send exactly is
still read through the driver."""

# Requirements: REQ-2491

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
import yaml

from tests.integration.test_qdrant_source_e2e import _DOCS, _Qdrant

#: What each point holds beside its title and language: its pages and whether it is ok.
_PAGES = {1: 2, 2: 5, 3: 9, 4: 1}
_OK = {1: True, 2: False, 3: True, 4: False}

pytestmark = [pytest.mark.integration]

_ROLE = "org_admin"


class _Recorder:
    """A proxy in front of Qdrant recording each request's path, user agent and body."""

    def __init__(self, target: str) -> None:
        self.seen: list[tuple[str, str, dict]] = []
        recorder = self

        class _Handler(BaseHTTPRequestHandler):
            def _forward(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                agent = self.headers.get("User-Agent") or ""
                recorder.seen.append((self.path, agent, json.loads(body) if body else {}))
                headers = {
                    k: v
                    for k, v in self.headers.items()
                    if k.lower() not in ("host", "content-length", "connection")
                }
                answer = httpx.request(
                    method, f"{target}{self.path}", content=body, headers=headers, timeout=60
                )
                self.send_response(answer.status_code)
                self.send_header("Content-Type", answer.headers.get("content-type", ""))
                self.send_header("Content-Length", str(len(answer.content)))
                self.end_headers()
                self.wfile.write(answer.content)

            def do_GET(self) -> None:  # noqa: N802 -- http.server's name
                self._forward("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._forward("POST")

            def do_PUT(self) -> None:  # noqa: N802
                self._forward("PUT")

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                del format, args

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def scrolls(self, since: int) -> list[tuple[str, dict]]:
        """The scrolls of ``docs`` sent since request ``since``: each one's user agent and body."""
        return [
            (agent, body)
            for path, agent, body in self.seen[since:]
            if path.startswith("/collections/docs/points/scroll")
        ]

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture(scope="module")
def qdrant():
    from qdrant_client import QdrantClient

    q = _Qdrant()
    try:
        q.start()
        client = QdrantClient(url=q.url)
        for i, pages in _PAGES.items():
            client.set_payload("docs", {"pages": pages, "ok": _OK[i]}, points=[i], wait=True)
        yield q
    finally:
        q.stop()


@pytest.fixture(scope="module")
def recorder(qdrant):
    r = _Recorder(qdrant.url)
    try:
        yield r
    finally:
        r.stop()


def _col(name: str, data_type: str, **kw) -> dict:
    return {"name": name, "data_type": data_type, "visible_to": [_ROLE], **kw}


@pytest.fixture(scope="module", params=["duckdb", "pg"])
def server(request, recorder, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    engine = request.param
    search = {"collection": "docs", "query": "@q", "using": "text", "limit": "@k"}
    cfg = {
        "federation_engine": engine,
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "kb", "description": "qdrant live e2e"}],
        "roles": [],
        "sources": [{"id": "vec", "type": "qdrant", "host": recorder.url}],
        "tables": [
            {
                "source_id": "vec",
                "domain_id": "kb",
                "schema": "default",
                "table": "docs",
                # A part the driver reads is inlined into its statement (a TTL of 0, REQ-1986),
                # never landed in the engine's cache schema.
                "cache_ttl": 0,
                "columns": [
                    _col("id", "bigint", path="@id", is_primary_key=True),
                    _col("title", "varchar"),
                    _col("lang", "varchar"),
                    _col("pages", "bigint"),
                    _col("ok", "boolean"),
                ],
            },
            {
                "source_id": "vec",
                "domain_id": "kb",
                "schema": "default",
                "table": "docs_search",
                "query_template": json.dumps(search),
                "columns": [
                    _col("id", "bigint", path="@id"),
                    _col("score", "double", path="@score"),
                    {
                        "name": "_nf_q",
                        "data_type": "array(double)",
                        "native_filter_type": "query_arg",
                        "native_filter_required": True,
                        "visible_to": [],
                    },
                    {
                        "name": "_nf_k",
                        "data_type": "integer",
                        "native_filter_type": "query_arg",
                        "native_filter_required": False,
                        "visible_to": [],
                    },
                ],
            },
        ],
        "relationships": [
            {
                "id": "search-doc",
                "source_table_id": "docs_search",
                "target_table_id": "docs",
                "source_column": "id",
                "target_column": "id",
                "cardinality": "many-to-one",
            }
        ],
    }
    work = tmp_path_factory.mktemp(f"qdrant_live_{engine}")
    path = work / "config.yaml"
    path.write_text(yaml.safe_dump(cfg))
    owned = []
    if engine == "pg":
        from tests.embedded_pg import start_local_postgres

        store = start_local_postgres(fdws=True)
        owned.append(store)
        # The engine runs on the store, beside the sidecar on this host.
        how = {"env": {"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()}}
    else:
        how = {"materialize_store_url": f"duckdb:///{work / 'store.duckdb'}"}
    srv = IsolatedServer(
        f"qdrant_live_{engine}", engine=engine, config=str(path), control_plane="own", **how
    )
    srv.start(timeout=300)
    try:
        yield srv
    finally:
        srv.stop_process()
        for pg in owned:
            pg.stop()


def _rows(server, sql: str) -> list[dict]:
    resp = httpx.post(
        f"{server.base_url}/data/sql",
        json={"sql": sql},
        headers={"X-Provisa-Role": _ROLE},
        timeout=server.request_timeout + 120,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["sql"]


_JOIN = (
    "SELECT d.id, d.title FROM docs_search s JOIN docs d ON d.id = s.id "
    "WHERE s._nf_q = '[1, 0, 0, 0]' AND s._nf_k = 10 AND {condition} ORDER BY d.id"
)


def _docs(keep) -> list[dict]:
    return [
        {"id": i, "title": t}
        for i, t, lang, _ in _DOCS
        if keep({"id": i, "lang": lang, "pages": _PAGES[i], "ok": _OK[i]})
    ]


# Each condition on the collection, the points it keeps, and its form in the scroll's filter.
_SENT = [
    pytest.param(
        "d.lang = 'de'",
        lambda p: p["lang"] == "de",
        {"key": "lang", "match": {"value": "de"}},
        id="eq",
    ),
    pytest.param(
        "d.lang <> 'en'",
        lambda p: p["lang"] != "en",
        {"must_not": [{"key": "lang", "match": {"value": "en"}}, {"is_empty": {"key": "lang"}}]},
        id="ne",
    ),
    pytest.param(
        "d.lang IN ('de', 'fr')",
        lambda p: p["lang"] in ("de", "fr"),
        {"key": "lang", "match": {"any": ["de", "fr"]}},
        id="in",
    ),
    pytest.param("d.id IN (2, 4)", lambda p: p["id"] in (2, 4), {"has_id": [2, 4]}, id="ids"),
    pytest.param(
        "d.pages >= 5",
        lambda p: p["pages"] >= 5,
        {"key": "pages", "range": {"gte": 5}},
        id="range",
    ),
]


@pytest.mark.parametrize(("condition", "keep", "held"), _SENT)
def test_the_collection_part_is_read_by_the_codes_worker_in_qdrants_form(
    server, recorder, condition, keep, held
):
    since = len(recorder.seen)
    rows = _rows(server, _JOIN.format(condition=condition))
    assert rows == _docs(keep)
    scrolls = recorder.scrolls(since)
    assert scrolls, "the collection's part was read by a scroll"
    assert all(agent.startswith("Provisa/") for agent, _ in scrolls), scrolls
    # Never the whole collection: every scroll's filter holds the condition, in any order.
    for _, body in scrolls:
        must = body["filter"]["must"]
        if "any" in held.get("match", {}):
            must = [
                {**m, "match": {"any": sorted(m["match"]["any"])}}
                if "any" in m.get("match", {})
                else m
                for m in must
            ]
        if "has_id" in held:
            must = [{"has_id": sorted(m["has_id"])} if "has_id" in m else m for m in must]
        assert held in must, body
    assert all(body["with_vector"] is False for _, body in scrolls), scrolls


def test_the_collection_part_is_read_live(server, qdrant):
    from qdrant_client import QdrantClient, models

    condition = "d.lang = 'fr'"
    assert _rows(server, _JOIN.format(condition=condition)) == []
    client = QdrantClient(url=qdrant.url)
    client.upsert(
        "docs",
        points=[
            models.PointStruct(
                id=9,
                vector={"text": [1.0, 0.0, 0.0, 0.0]},
                payload={"title": "Chiens", "lang": "fr"},
            )
        ],
        wait=True,
    )
    try:
        assert _rows(server, _JOIN.format(condition=condition)) == [{"id": 9, "title": "Chiens"}]
    finally:
        client.delete("docs", points_selector=models.PointIdsList(points=[9]), wait=True)


def test_a_condition_the_code_does_not_send_exactly_is_read_through_the_driver(server, recorder):
    """A boolean condition: an engine may send it as the bare column (PostgreSQL does), which the
    read context does not carry, so the part stays the driver's rather than a whole scroll."""
    since = len(recorder.seen)
    rows = _rows(
        server,
        "SELECT d.id FROM docs_search s JOIN docs d ON d.id = s.id "
        "WHERE s._nf_q = '[1, 0, 0, 0]' AND s._nf_k = 10 AND d.ok = TRUE ORDER BY d.id",
    )
    assert rows == [{"id": d["id"]} for d in _docs(lambda p: p["ok"])]
    scrolls = recorder.scrolls(since)
    assert scrolls and not any(agent.startswith("Provisa/") for agent, _ in scrolls), scrolls
