# Copyright (c) 2026 Kenneth Stott
# Canary: 2c7f4a90-8d13-4e6b-b5a2-0f9e3d81c467
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: an Elasticsearch source read live through its built-in Rust code source
(REQ-2487).

The ``test`` instance: an isolated server on the DuckDB engine, and one on the PostgreSQL engine,
each beside a PostgreSQL source of its own holding orders. The Elasticsearch source is the stack's
Elasticsearch, reached through a recording proxy this module runs on a loopback port, holding an
index of the regions orders are placed in. A role joins the regions with the orders, filtering on
a region's label:

- the join is answered, the regions read live: a region indexed afterwards is in the very next
  answer, with no copy refreshed in between;
- Elasticsearch is sent only the documents the filter keeps: the search the proxy saw for the
  read holds the filter as a term query, and asks only for the columns the read names."""

# Requirements: REQ-2487

from __future__ import annotations

import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
import yaml

pytestmark = [pytest.mark.integration, pytest.mark.requires_elasticsearch]

_ROLE = "org_admin"
#: The index this module makes on the stack's Elasticsearch.
_INDEX = f"itest_es_live_{uuid.uuid4().hex[:8]}"


def _es() -> str:
    return f"http://localhost:{os.environ['ELASTICSEARCH_PORT']}"


class _Recorder:
    """A proxy in front of the stack's Elasticsearch, recording every request sent through it."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str, str]] = []
        recorder = self

        class _Handler(BaseHTTPRequestHandler):
            def _forward(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                recorder.seen.append((self.command, self.path, body.decode()))
                headers = {
                    k: v
                    for k, v in self.headers.items()
                    if k.lower() in ("content-type", "authorization")
                }
                answer = httpx.request(
                    self.command, f"{_es()}{self.path}", content=body, headers=headers, timeout=60
                )
                self.send_response(answer.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer.content)))
                self.end_headers()
                self.wfile.write(answer.content)

            do_GET = do_POST = do_PUT = do_DELETE = _forward  # noqa: N815 -- http.server's names

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def searches(self, since: int) -> list[dict]:
        """The searches sent to the module's index since the ``since``-th request."""
        return [
            json.loads(body)
            for method, path, body in self.seen[since:]
            if method == "POST" and path.startswith(f"/{_INDEX}/_search")
        ]

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _regions(*rows: tuple[str, str]) -> None:
    """The index made afresh holding ``rows`` (region, label); ``note`` is a field no read here
    asks for."""
    with httpx.Client(base_url=_es(), timeout=60) as c:
        c.delete(f"/{_INDEX}")
        made = c.put(
            f"/{_INDEX}",
            json={
                "mappings": {
                    "properties": {
                        "region": {"type": "keyword"},
                        "label": {"type": "keyword"},
                        "note": {"type": "keyword"},
                    }
                }
            },
        )
        assert made.status_code == 200, made.text
        for region, label in rows:
            _index(c, region, label)


def _index(c: httpx.Client, region: str, label: str) -> None:
    put = c.put(
        f"/{_INDEX}/_doc/{region}",
        params={"refresh": "wait_for"},
        json={"region": region, "label": label, "note": "unread"},
    )
    assert put.status_code in (200, 201), put.text


@pytest.fixture(scope="module")
def recorder():
    _regions(("east", "East"), ("west", "West"))
    proxy = _Recorder()
    try:
        yield proxy
    finally:
        proxy.stop()
        httpx.delete(f"{_es()}/{_INDEX}", timeout=60)


@pytest.fixture
def east_and_west(recorder):
    """Each test starts from the regions east and west, whatever a test before it indexed."""
    with httpx.Client(base_url=_es(), timeout=60) as c:
        deleted = c.post(
            f"/{_INDEX}/_delete_by_query",
            params={"refresh": "true"},
            json={"query": {"bool": {"must_not": {"terms": {"region": ["east", "west"]}}}}},
        )
        assert deleted.status_code == 200, deleted.text


def _config(engine: str, source, proxy: _Recorder) -> dict:
    from tests.embedded_pg import DATABASE, PASSWORD, ROLE

    return {
        "federation_engine": engine,
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "shop", "description": "Shop"}],
        "roles": [],
        "sources": [
            {
                "id": "shop_pg",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": source.port,
                "database": DATABASE,
                "username": ROLE,
                "password": PASSWORD,
            },
            {
                "id": "regions_es",
                "type": "elasticsearch",
                "host": "127.0.0.1",
                "port": proxy.port,
                # Read on every query: no landing TTL (REQ-2267's attach rule).
                "cache_ttl": 0,
            },
        ],
        "tables": [
            {
                "source_id": "shop_pg",
                "domain_id": "shop",
                "schema": "public",
                "table": "orders",
                "columns": [
                    {"name": "id", "data_type": "integer", "visible_to": [_ROLE]},
                    {"name": "region", "data_type": "varchar", "visible_to": [_ROLE]},
                ],
            },
            {
                "source_id": "regions_es",
                "domain_id": "shop",
                "schema": "default",
                "table": _INDEX,
                "alias": "regions",
                "columns": [
                    {"name": "region", "data_type": "varchar", "visible_to": [_ROLE]},
                    {"name": "label", "data_type": "varchar", "visible_to": [_ROLE]},
                    {"name": "note", "data_type": "varchar", "visible_to": [_ROLE]},
                ],
            },
        ],
        "relationships": [
            {
                "id": "orders-regions",
                "source_table_id": "orders",
                # A table is named by its alias (config_loader.declared_table_names).
                "target_table_id": "regions",
                "source_column": "region",
                "target_column": "region",
                "cardinality": "many-to-one",
                "graphql_alias": "placed_in",
            }
        ],
    }


@pytest.fixture(
    scope="module",
    params=[
        pytest.param("duckdb", id="duckdb"),
        pytest.param("pg", id="pg"),
    ],
)
def server(request, recorder, tmp_path_factory):
    from tests.embedded_pg import start_local_postgres
    from tests.integration.isolated_server import IsolatedServer

    engine = request.param
    source = start_local_postgres()
    owned = [source]
    import psycopg

    with psycopg.connect(source.dsn(), autocommit=True) as conn:
        conn.execute("CREATE TABLE orders (id integer PRIMARY KEY, region text)")
        conn.execute("INSERT INTO orders VALUES (1, 'east'), (2, 'west'), (3, 'north')")
    path = tmp_path_factory.mktemp(f"es_source_live_{engine}") / "config.yaml"
    path.write_text(yaml.safe_dump(_config(engine, source, recorder)))
    env: dict[str, str] = {}
    if engine == "pg":
        store = start_local_postgres(fdws=True)
        owned.append(store)
        # The engine runs on the store, beside the source and the sidecar on this host.
        env = {"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()}
    srv = IsolatedServer(
        f"es_source_live_{engine}",
        engine=engine,
        config=str(path),
        control_plane="own",
        env=env,
    )
    srv.start(timeout=300)
    try:
        yield srv
    finally:
        srv.stop_process()
        for pg in owned:
            pg.stop()


def _sql(srv, sql: str) -> list[dict]:
    response = httpx.post(
        f"{srv.base_url}/data/sql",
        json={"sql": sql},
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["sql"]


_JOIN = (
    "SELECT o.id, r.label FROM orders o JOIN regions r ON o.region = r.region "
    "WHERE r.label = '{label}' ORDER BY o.id"
)


def test_elasticsearch_is_sent_only_the_documents_the_filter_keeps(server, recorder, east_and_west):
    since = len(recorder.seen)
    assert _sql(server, _JOIN.format(label="East")) == [{"id": 1, "label": "East"}]
    sent = recorder.searches(since)
    assert sent, "the read reached Elasticsearch"
    # The filter, sent to Elasticsearch as a term query on the label.
    filtered = [s["query"]["bool"]["filter"] for s in sent if "bool" in s["query"]]
    assert any({"term": {"label": "East"}} in f for f in filtered), sent
    # Only the columns the read asks for.
    assert all(s["_source"] is False or "note" not in s["_source"] for s in sent), sent


def test_elasticsearch_documents_are_read_live_with_no_copy(server, east_and_west):
    assert _sql(server, _JOIN.format(label="North")) == []
    with httpx.Client(base_url=_es(), timeout=60) as c:
        _index(c, "north", "North")
    # The very next read answers the document indexed: nothing was copied in between.
    assert _sql(server, _JOIN.format(label="North")) == [{"id": 3, "label": "North"}]
