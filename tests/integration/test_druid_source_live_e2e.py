# Copyright (c) 2026 Kenneth Stott
# Canary: 2c9f6b18-4e73-4d0a-9b5e-7a1d3c8e0f62
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a Druid source read live through its built-in Rust code source (REQ-2491).

The ``test`` instance: an isolated server on the DuckDB engine, which has no Druid connector of
its own, beside the stack's Druid broker. The broker is the test's own (the stack starts Druid for
each test and removes it after), so one test reads it every way. It holds the widgets
(test_druid_source_e2e._seed_druid) and the gadgets this test ingests: a multi-value dimension, a
long, a float and several times. The server reaches the broker through a proxy that records each
request, so the test sees what the worker sent.

Each read answers what the same statement answers over the rows the Python client reads, typed as
the source declares them; the worker's request carries the read's filters."""

# Requirements: REQ-2491

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
import yaml

from tests.integration.test_druid_source_e2e import _DATASOURCE, _WIDGETS, _http_json, _seed_druid

pytestmark = [pytest.mark.integration, pytest.mark.requires_druid]

_ROLE = "org_admin"
_HOST = os.environ.get("DRUID_HOST", "localhost")
_PORT = int(os.environ.get("DRUID_BROKER_PORT", "8082"))
_COORD = f"http://{_HOST}:{int(os.environ.get('DRUID_COORD_PORT', '31904'))}"
_BROKER = f"http://{_HOST}:{_PORT}"

_GADGETS = "gadgets"
_GADGET_ROWS = [
    {"ts": "2020-01-01T00:00:00Z", "id": "g1", "tags": "a", "qty": 1, "ratio": 0.1},
    {"ts": "2020-01-02T00:00:00Z", "id": "g2", "tags": ["a", "b"], "qty": 2, "ratio": 0.5},
    {"ts": "2020-01-03T00:00:00Z", "id": "g3", "tags": "b", "qty": 3, "ratio": 0.1},
    {"ts": "2020-01-04T00:00:00Z", "id": "h4", "tags": None, "qty": 4, "ratio": 2.25},
]


def _ingest_gadgets() -> None:
    """The gadgets datasource, ingested by Druid's native batch REST API and queryable."""
    rows = "\n".join(
        json.dumps({k: v for k, v in r.items() if v is not None}) for r in _GADGET_ROWS
    )
    dimensions = [
        "id",
        {"type": "string", "name": "tags", "multiValueHandling": "SORTED_ARRAY"},
        {"type": "long", "name": "qty"},
        {"type": "float", "name": "ratio"},
    ]
    task = {
        "type": "index_parallel",
        "spec": {
            "dataSchema": {
                "dataSource": _GADGETS,
                "timestampSpec": {"column": "ts", "format": "iso"},
                "dimensionsSpec": {"dimensions": dimensions},
                "granularitySpec": {
                    "type": "uniform",
                    "segmentGranularity": "day",
                    "queryGranularity": "none",
                    "rollup": False,
                },
            },
            "ioConfig": {
                "type": "index_parallel",
                "inputSource": {"type": "inline", "data": rows},
                "inputFormat": {"type": "json"},
            },
            "tuningConfig": {"type": "index_parallel", "maxRowsInMemory": 25000},
        },
    }
    task_id = _http_json(f"{_COORD}/druid/indexer/v1/task", task)["task"]
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        status = _http_json(f"{_COORD}/druid/indexer/v1/task/{task_id}/status")
        code = status["status"]["statusCode"]
        if code == "SUCCESS":
            break
        assert code != "FAILED", f"Druid ingestion task {task_id} failed: {status!r}"
        time.sleep(5)
    else:
        raise AssertionError(f"Druid ingestion task {task_id} did not finish within 180s")
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            found = _http_json(
                f"{_BROKER}/druid/v2/sql", {"query": f"SELECT COUNT(*) AS c FROM {_GADGETS}"}
            )
        except urllib.error.HTTPError:
            found = []  # not queryable yet: its segments are not loaded
        if found and found[0].get("c") == len(_GADGET_ROWS):
            return
        time.sleep(3)
    raise AssertionError("the gadgets never became queryable within 120s")


class _Recorder:
    """A proxy before the broker, recording the body of each request it passes on."""

    def __init__(self) -> None:
        self.bodies: list[dict] = []
        recorder = self

        class _Handler(BaseHTTPRequestHandler):
            def _pass(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                data = self.rfile.read(length) if length else None
                if data:
                    recorder.bodies.append(json.loads(data))
                sent = urllib.request.Request(  # noqa: S310 -- the test's own broker
                    f"{_BROKER}{self.path}",
                    data=data,
                    method=method,
                    headers={"Content-Type": self.headers.get("Content-Type", "application/json")},
                )
                try:
                    with urllib.request.urlopen(sent, timeout=60) as answer:  # noqa: S310
                        status, body = answer.status, answer.read()
                except urllib.error.HTTPError as refused:
                    status, body = refused.code, refused.read()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802 -- http.server's name
                self._pass("POST")

            def do_DELETE(self) -> None:  # noqa: N802
                self._pass("DELETE")

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def worker_statements(self) -> list[str]:
        """The statements the worker sent: it asks for arrays, the Python client for objects."""
        return [b["query"] for b in self.bodies if b.get("resultFormat") == "array"]


def _config(port: int) -> dict:
    def _visible(*columns: tuple[str, str]) -> list[dict]:
        return [{"name": n, "data_type": t, "visible_to": [_ROLE]} for n, t in columns]

    return {
        "federation_engine": "duckdb",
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
                "id": "remote_druid",
                "type": "druid",
                "host": "127.0.0.1",
                "port": port,
                # Read on every query: no landing TTL (REQ-2267's attach rule).
                "cache_ttl": 0,
            }
        ],
        "tables": [
            {
                "source_id": "remote_druid",
                "domain_id": "shop",
                "schema": "druid",
                "table": _DATASOURCE,
                "columns": _visible(("id", "varchar"), ("name", "varchar")),
            },
            {
                "source_id": "remote_druid",
                "domain_id": "shop",
                "schema": "druid",
                "table": _GADGETS,
                "columns": _visible(
                    ("__time", "timestamp"),
                    ("id", "varchar"),
                    ("tags", "varchar"),
                    ("qty", "bigint"),
                    ("ratio", "double"),
                ),
            },
        ],
    }


@pytest.fixture
def server(_heavy_db_service, tmp_path) -> Iterator[tuple[object, _Recorder]]:
    """The isolated server, started once this test's Druid holds the widgets and the gadgets."""
    from tests.integration.isolated_server import IsolatedServer

    _seed_druid()
    _ingest_gadgets()
    recorder = _Recorder()
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(_config(recorder.port)))
    srv = IsolatedServer(
        "druid_source_live", engine="duckdb", config=str(path), control_plane="own"
    )
    srv.start(timeout=300)
    try:
        yield srv, recorder
    finally:
        srv.stop_process()
        recorder.server.shutdown()


def _sql(srv, sql: str) -> list[dict]:
    response = httpx.post(
        f"{srv.base_url}/data/sql",
        json={"sql": sql},
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["sql"]


def _ids(rows: list[dict]) -> list[str]:
    return [r["id"] for r in rows]


def _text(value) -> str | None:
    """A text column's value as the source declares it: a multi-value row's list as its JSON."""
    return value if value is None or isinstance(value, str) else json.dumps(value)


def test_druid_is_read_live_through_its_code_source(server):
    from provisa.druid.fetch import DruidConnection, fetch_rows

    srv, recorder = server
    # A filtered read answers the rows the filter keeps, the filter sent to the broker.
    rows = _sql(srv, f"SELECT id, name FROM {_DATASOURCE} WHERE name = 'Widget B'")
    assert rows == [{"id": "2", "name": "Widget B"}]
    assert any("\"name\" = 'Widget B'" in s for s in recorder.worker_statements())
    # An order a Druid scan does not sort by, with a limit, answers as the statement asks.
    rows = _sql(srv, f"SELECT id FROM {_DATASOURCE} ORDER BY id DESC LIMIT 2")
    assert rows == [{"id": "3"}, {"id": "2"}]
    widgets = fetch_rows(DruidConnection.build(_HOST, _PORT), _DATASOURCE, ["id", "name"])
    rows = _sql(srv, f"SELECT id, name FROM {_DATASOURCE} ORDER BY id")
    assert rows == sorted(widgets, key=lambda r: r["id"])
    assert [(r["id"], r["name"]) for r in rows] == _WIDGETS

    python = fetch_rows(
        DruidConnection.build(_HOST, _PORT), _GADGETS, ["__time", "id", "tags", "qty", "ratio"]
    )
    by_id = sorted(python, key=lambda r: r["id"])
    assert len(by_id) == len(_GADGET_ROWS)
    # Each text value as the source declares it: a multi-value row's list as its JSON text.
    rows = _sql(srv, f"SELECT id, tags, qty FROM {_GADGETS} ORDER BY id")
    assert rows == [{"id": r["id"], "tags": _text(r["tags"]), "qty": r["qty"]} for r in by_id]
    # A text filter keeps the rows whose whole value it matches: never the multi-value row's.
    rows = _sql(srv, f"SELECT id FROM {_GADGETS} WHERE tags = 'a' ORDER BY id")
    assert _ids(rows) == [r["id"] for r in by_id if _text(r["tags"]) == "a"]
    assert any("\"tags\" = 'a'" in s for s in recorder.worker_statements())
    rows = _sql(srv, f"SELECT id FROM {_GADGETS} WHERE tags <> 'a' ORDER BY id")
    expected = [r["id"] for r in by_id if r["tags"] is not None and _text(r["tags"]) != "a"]
    assert _ids(rows) == expected
    assert "g2" in expected  # the multi-value row, which Druid's own <> would drop
    rows = _sql(srv, f"SELECT id FROM {_GADGETS} WHERE id LIKE 'g%' ORDER BY id")
    assert _ids(rows) == [r["id"] for r in by_id if r["id"].startswith("g")]
    # A FLOAT column's filter compares the value as it is read.
    rows = _sql(srv, f"SELECT id FROM {_GADGETS} WHERE ratio = 0.1 ORDER BY id")
    assert _ids(rows) == [r["id"] for r in by_id if r["ratio"] == 0.1]
    # A time range, and the latest rows by time.
    since = datetime.fromisoformat("2020-01-02T00:00:00+00:00")
    rows = _sql(
        srv,
        f"SELECT id FROM {_GADGETS} WHERE __time >= TIMESTAMP '2020-01-02 00:00:00' ORDER BY id",
    )
    times = {r["id"]: datetime.fromisoformat(r["__time"].replace("Z", "+00:00")) for r in python}
    assert _ids(rows) == [i for i in sorted(times) if times[i] >= since]
    rows = _sql(srv, f"SELECT id FROM {_GADGETS} ORDER BY __time DESC LIMIT 2")
    assert _ids(rows) == sorted(times, key=lambda i: times[i], reverse=True)[:2]
