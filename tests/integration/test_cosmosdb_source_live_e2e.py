# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2e9a14-5b83-4f06-9d1e-a4f8c3b62d07
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: an Azure Cosmos DB container read live through its built-in Rust code source
(REQ-2491), on the Cosmos DB Linux emulator.

The ``test`` instance: an emulator this module starts on a leased port and removes, and an
isolated server on the DuckDB engine and one on the PostgreSQL engine. The source's account key is
a reference (``${env:...}``), so its code is written and attached; no table has a landing TTL, so
every read is the worker's. The container's documents carry a nested path, a date, a missing and a
null sort value, and a number:

- a filtered, ordered, limited read is answered as the statement asks, value for value, and the
  queries the account was sent (recorded by a proxy between the server and the emulator) are the
  worker's: the filter a parameter, the order and the limit Cosmos's own, never the whole
  container;
- a document added afterwards is in the very next answer, with no copy refreshed in between."""

# Requirements: REQ-2491, REQ-2486

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
import yaml

pytestmark = [pytest.mark.integration]

_ROLE = "org_admin"
# The image test_cosmosdb_source_e2e pins (vnext-EN20261019), for the same reason.
_IMAGE = (
    "mcr.microsoft.com/cosmosdb/linux/azure-cosmos-emulator@sha256:"
    "e2b2c3ca0b99b256ff0781518714592a0f54fefc30d76d70a450d65ead3c96cb"
)
# The emulator's published, well-known account key (not a secret), given to the server in its
# environment so the source names it by reference, as a built-in's credential must be.
_KEY = "C2y6yDjf5/R+ob0N8A7Cgv30VRDJIWEHLM+4QDU5DE2nQ9nDuVTqobD4b8mGGyPMbIZnqyMsEcaGQy67XIw/Jw=="
_KEY_ENV = "PROVISA_ITEST_COSMOS_KEY"
_ORDERS = [
    {
        "id": "o1",
        "customerId": "c1",
        "total": 120.5,
        "placed": "2025-03-02",
        "ship": {"city": "Oslo"},
    },
    {"id": "o2", "customerId": "c1", "total": 15, "placed": "2025-03-05", "ship": {"city": "Rome"}},
    {
        "id": "o3",
        "customerId": "c2",
        "total": 300.0,
        "placed": "2025-04-01",
        "ship": {"city": "Oslo"},
    },
    {"id": "o4", "customerId": "c3", "total": None, "placed": "2025-04-02"},
    {"id": "o5", "customerId": "c4", "placed": "2025-04-03", "ship": {"city": "Lima"}},
]


class _Emulator:
    def __init__(self) -> None:
        from provisa.core.port_lease import lease_ports

        (self.port,) = lease_ports(1)
        self._name = f"provisa-itest-cosmos-live-{os.getpid()}"

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def start(self) -> None:
        from azure.cosmos import CosmosClient, PartitionKey

        subprocess.run(
            ["docker", "run", "-d", "--rm", "--memory", "2g", "--name", self._name]
            + ["-p", f"127.0.0.1:{self.port}:8081", _IMAGE],
            check=True,
            capture_output=True,
        )
        deadline = time.monotonic() + 300
        while True:
            try:
                client = CosmosClient(self.endpoint, credential=_KEY)
                db = client.create_database_if_not_exists("shop")
                break
            except Exception:  # allow-blind-except: polling the emulator until it answers
                if time.monotonic() > deadline:
                    raise
                time.sleep(3)
        self.orders = db.create_container_if_not_exists("orders", PartitionKey(path="/customerId"))
        for doc in _ORDERS:
            self.orders.upsert_item(dict(doc))

    def stop(self) -> None:
        subprocess.run(["docker", "rm", "-f", self._name], capture_output=True)


@pytest.fixture(scope="module")
def emulator():
    e = _Emulator()
    try:
        e.start()
        yield e
    finally:
        e.stop()


class _Recorder:
    """A proxy the source's host names: each request forwarded to the emulator as it came (a
    request's signature does not cover the host), the query of each POST recorded."""

    def __init__(self, target: str) -> None:
        self.queries: list[dict] = []
        recorder = self

        class _Forward(BaseHTTPRequestHandler):
            def _forward(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                if self.command == "POST" and self.path.endswith("/docs"):
                    recorder.queries.append(json.loads(body))
                skipped = {"host", "content-length", "connection", "accept-encoding"}
                headers = {k: v for k, v in self.headers.items() if k.lower() not in skipped}
                answer = httpx.request(
                    self.command,
                    target.rstrip("/") + self.path,
                    headers=headers,
                    content=body,
                    timeout=120,
                )
                self.send_response(answer.status_code)
                for name, value in answer.headers.items():
                    if name.lower() not in {
                        "content-length",
                        "transfer-encoding",
                        "connection",
                        "content-encoding",
                    }:
                        self.send_header(name, value)
                self.send_header("Content-Length", str(len(answer.content)))
                self.end_headers()
                self.wfile.write(answer.content)

            do_GET = do_POST = do_PUT = do_DELETE = _forward  # noqa: N815 -- http.server's names

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Forward)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.endpoint = f"http://127.0.0.1:{self._server.server_address[1]}/"

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture(scope="module")
def recorder(emulator):
    r = _Recorder(emulator.endpoint)
    try:
        yield r
    finally:
        r.stop()


def _col(name: str, data_type: str, **kw) -> dict:
    return {"name": name, "data_type": data_type, "visible_to": [_ROLE], **kw}


def _config(engine: str, endpoint: str) -> dict:
    return {
        "federation_engine": engine,
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "shop", "description": "cosmos live e2e"}],
        "roles": [],
        "sources": [
            {
                "id": "cosmos",
                "type": "cosmosdb",
                "host": endpoint,
                "database": "shop",
                "password": "${env:" + _KEY_ENV + "}",
                # Read on every query: no landing TTL (REQ-2267's attach rule).
                "cache_ttl": 0,
            }
        ],
        "tables": [
            {
                "source_id": "cosmos",
                "domain_id": "shop",
                "schema": "shop",
                "table": "orders",
                "columns": [
                    _col("id", "varchar"),
                    _col("customerId", "varchar"),
                    _col("total", "double"),
                    _col("placed", "date"),
                    _col("city", "varchar", path="ship.city"),
                ],
            }
        ],
    }


@pytest.fixture(
    scope="module",
    params=[pytest.param("duckdb", id="duckdb"), pytest.param("pg", id="pg")],
)
def server(request, recorder, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    engine = request.param
    work = tmp_path_factory.mktemp(f"cosmos_live_{engine}")
    path = work / "config.yaml"
    path.write_text(yaml.safe_dump(_config(engine, recorder.endpoint)))
    env = {_KEY_ENV: _KEY}
    owned = []
    if engine == "pg":
        from tests.embedded_pg import start_local_postgres

        store = start_local_postgres(fdws=True)
        owned.append(store)
        env |= {"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()}
    srv = IsolatedServer(
        f"cosmos_live_{engine}",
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


def test_a_filtered_ordered_limited_read_is_answered_value_for_value(server, recorder):
    recorder.queries.clear()
    rows = _sql(
        server,
        "SELECT id, total, placed, city FROM orders WHERE total > 10 ORDER BY total DESC LIMIT 2",
    )
    assert rows == [
        {"id": "o3", "total": 300.0, "placed": "2025-04-01", "city": "Oslo"},
        {"id": "o1", "total": 120.5, "placed": "2025-03-02", "city": "Oslo"},
    ]
    sent = [q["query"] for q in recorder.queries]
    assert sent, "the read reached the account through the worker"
    # The worker's projection of the columns read, each under its alias; never the whole document.
    assert all(q.startswith("SELECT ") and 'VALUE {"v0": c[' in q for q in sent), sent
    assert "SELECT * FROM c" not in sent
    for query in recorder.queries:
        if " WHERE " in query["query"]:
            assert {"name": "@p0", "value": 10} in query["parameters"], query


def test_missing_and_null_values_sort_as_the_statement_asks(server):
    rows = _sql(server, "SELECT id, total FROM orders ORDER BY total ASC NULLS FIRST, id LIMIT 3")
    assert rows == [
        {"id": "o4", "total": None},
        {"id": "o5", "total": None},
        {"id": "o2", "total": 15.0},
    ]


def test_a_nested_path_filters(server):
    rows = _sql(server, "SELECT id FROM orders WHERE city = 'Oslo' ORDER BY id")
    assert rows == [{"id": "o1"}, {"id": "o3"}]


def test_cosmos_rows_are_read_live_with_no_copy(server, emulator):
    assert _sql(server, "SELECT id FROM orders WHERE \"customerId\" = 'c9'") == []
    emulator.orders.upsert_item(
        {"id": "o9", "customerId": "c9", "total": 1, "placed": "2025-05-01"}
    )
    try:
        assert _sql(server, "SELECT id FROM orders WHERE \"customerId\" = 'c9'") == [{"id": "o9"}]
    finally:
        emulator.orders.delete_item("o9", partition_key="c9")
