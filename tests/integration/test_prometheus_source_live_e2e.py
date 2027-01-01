# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1e9d27-4f83-4c0a-a5d2-71c8e3f09b46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a Prometheus source read live through its built-in Rust code source (REQ-2491).

The ``test`` instance: an isolated server on the DuckDB engine beside a PostgreSQL source of its
own holding the team that owns each scrape job. The Prometheus source is the stack's Prometheus
server, reached through a recording proxy in this process, so the test sees every call the
server is sent. A role joins the ``up`` metric with the teams, filtering on the job label:

- the join is answered from the samples of that job alone;
- the samples are read live: the read itself makes a ``query_range`` call, with no copy landed;
- the label filter is sent in the PromQL: the call's query is ``up{job="trino"}``."""

# Requirements: REQ-2491

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import yaml

pytestmark = [pytest.mark.integration, pytest.mark.requires_prometheus]

_ROLE = "org_admin"
#: The scrape jobs of observability/prometheus.yml, each with an ``up`` series.
_TEAMS = {"trino": "engine", "otel-collector": "telemetry"}


def _prometheus() -> str:
    return f"http://localhost:{os.environ['PROMETHEUS_PORT']}"


class Recorder:
    """A proxy to the stack's Prometheus that keeps each call's path and parameters."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, list[str]]]] = []
        self.url = ""

    def range_queries(self) -> list[str]:
        return [p["query"][0] for path, p in self.calls if path.endswith("/api/v1/query_range")]


@pytest.fixture(scope="module")
def recorder() -> Iterator[Recorder]:
    held = Recorder()
    upstream = _prometheus()

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 -- http.server's name
            parts = urlsplit(self.path)
            held.calls.append((parts.path, parse_qs(parts.query, keep_blank_values=True)))
            answer = httpx.get(f"{upstream}{self.path}", timeout=60)
            self.send_response(answer.status_code)
            self.send_header("Content-Type", answer.headers["content-type"])
            self.send_header("Content-Length", str(len(answer.content)))
            self.end_headers()
            self.wfile.write(answer.content)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    held.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield held
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def scraped() -> None:
    """Wait until every job has an ``up`` sample (observability/prometheus.yml, every 15 s)."""
    deadline = time.monotonic() + 180
    with httpx.Client(timeout=10) as client:
        while True:
            answer = client.get(f"{_prometheus()}/api/v1/query", params={"query": "up"})
            if answer.status_code == 200:
                jobs = {r["metric"].get("job") for r in answer.json()["data"]["result"]}
                if set(_TEAMS) <= jobs:
                    return
            assert time.monotonic() < deadline, "prometheus never scraped every job"
            time.sleep(3)


def _config(source, prometheus_url: str) -> dict:
    from tests.embedded_pg import DATABASE, PASSWORD, ROLE

    return {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "ops", "description": "Operations"}],
        "roles": [],
        "sources": [
            {
                "id": "ops_pg",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": source.port,
                "database": DATABASE,
                "username": ROLE,
                "password": PASSWORD,
            },
            {
                "id": "ops_prom",
                "type": "prometheus",
                "host": prometheus_url,
                # No landing TTL is given: a Prometheus source is live by default (REQ-2491 (4)).
            },
        ],
        "tables": [
            {
                "source_id": "ops_pg",
                "domain_id": "ops",
                "schema": "public",
                "table": "teams",
                "columns": [
                    {"name": "job", "data_type": "varchar", "visible_to": [_ROLE]},
                    {"name": "team", "data_type": "varchar", "visible_to": [_ROLE]},
                ],
            },
            {
                "source_id": "ops_prom",
                "domain_id": "ops",
                "schema": "default",
                "table": "up",
                "columns": [
                    {"name": "timestamp", "data_type": "timestamp", "visible_to": [_ROLE]},
                    {"name": "value", "data_type": "double", "visible_to": [_ROLE]},
                    {"name": "job", "data_type": "varchar", "visible_to": [_ROLE]},
                    {"name": "instance", "data_type": "varchar", "visible_to": [_ROLE]},
                ],
            },
        ],
        "relationships": [
            {
                "id": "teams-up",
                "source_table_id": "teams",
                "target_table_id": "up",
                "source_column": "job",
                "target_column": "job",
                "cardinality": "one-to-many",
                "graphql_alias": "samples",
            }
        ],
    }


@pytest.fixture(scope="module")
def server(recorder, scraped, tmp_path_factory):
    import psycopg

    from tests.embedded_pg import start_local_postgres
    from tests.integration.isolated_server import IsolatedServer

    source = start_local_postgres()
    with psycopg.connect(source.dsn(), autocommit=True) as conn:
        conn.execute("CREATE TABLE teams (job text PRIMARY KEY, team text)")
        for job, team in _TEAMS.items():
            conn.execute("INSERT INTO teams VALUES (%s, %s)", (job, team))
    path = tmp_path_factory.mktemp("prometheus_source_live") / "config.yaml"
    path.write_text(yaml.safe_dump(_config(source, recorder.url)))
    srv = IsolatedServer(
        "prometheus_source_live", engine="duckdb", config=str(path), control_plane="own"
    )
    srv.start(timeout=300)
    try:
        yield srv
    finally:
        srv.stop_process()
        source.stop()


def _sql(srv, sql: str) -> list[dict]:
    response = httpx.post(
        f"{srv.base_url}/data/sql",
        json={"sql": sql},
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["sql"]


def test_a_join_reads_the_samples_live_with_the_label_filter_in_the_promql(server, recorder):
    before = len(recorder.range_queries())
    rows = _sql(
        server,
        "SELECT t.team, u.job, u.value FROM teams t JOIN up u ON t.job = u.job "
        "WHERE u.job = 'trino'",
    )
    assert rows, "the join answered the trino job's samples"
    assert {(r["team"], r["job"]) for r in rows} == {("engine", "trino")}
    assert all(isinstance(r["value"], float) for r in rows)
    # Read live: this read made the call, and its PromQL carries the label filter.
    sent = recorder.range_queries()[before:]
    assert sent, "the read called Prometheus itself, no landed copy answered it"
    assert 'up{job="trino"}' in sent, sent


def test_each_read_calls_prometheus_again(server, recorder):
    first = len(recorder.range_queries())
    _sql(server, "SELECT u.job FROM up u WHERE u.job = 'otel-collector'")
    second = len(recorder.range_queries())
    _sql(server, "SELECT u.job FROM up u WHERE u.job = 'otel-collector'")
    assert first < second < len(recorder.range_queries())
    assert recorder.range_queries()[-1] == 'up{job="otel-collector"}'
