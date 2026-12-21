# Copyright (c) 2026 Kenneth Stott
# Canary: 5f1c7e2a-9b44-4d0e-a3c8-6e2d18b7f903
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-860 and REQ-1661, amended 2026-12-14): a refresh that fails leaves the table answered
from its last completed copy, with a warning that names the table and the time the copy is
current as of; the build's own error is the operator's, never the reader's.

A real Provisa server, on the DuckDB engine and on the pg engine, registers an RSS feed served by
this test's own HTTP server. RSS is attached by no engine, so every read is answered from its
replica. The source declares no freshness guarantee. A restricted role (served the title, not the
link) reads it once, which lands the feed; the feed then fails (HTTP 500) and the source's 2s
cache_ttl runs out. The read past the TTL asks for the refresh, which fails. Once that failure is
recorded, the same read is answered from the copy with the warning, in the GraphQL body's
``extensions.warnings``, in the ``X-Provisa-Warnings`` header, and on SQL over HTTP.

Before the amendment the read failed with the land's own cause (REQ-1661, 2026-09-30): that is
this test's red.
"""

# Requirements: REQ-860, REQ-1661, REQ-1350

from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import yaml

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

pytest.importorskip("duckdb")

_ADMIN = "org_admin"
#: The restricted role: served the items' titles, not their links.
_READER = "feed_reader"
_FEED = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>t</title>
<item><title>stale-one</title><link>http://x/1</link><guid>1</guid>
<pubDate>Tue, 29 Sep 2026 10:00:00 GMT</pubDate></item>
<item><title>stale-two</title><link>http://x/2</link><guid>2</guid>
<pubDate>Tue, 29 Sep 2026 11:00:00 GMT</pubDate></item>
</channel></rss>"""
_QUERY = {"query": "{ feedItems { title } }"}
_LINKS = {"query": "{ feedItems { title link } }"}
_SQL = {"sql": 'SELECT title FROM "default"."feed_items" ORDER BY title'}
_REPLICA = ("feed-rss", "default", "feed_items")
_TABLE = ".".join(_REPLICA)
_STALE = ["stale-one", "stale-two"]
_HEADERS = {"X-Provisa-Role": _READER}


class _Feed:
    """The RSS feed: serves ``_FEED`` until ``fail`` is set, then answers HTTP 500."""

    def __init__(self) -> None:
        feed = self
        self.fail = False

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - http.server's handler name
                if feed.fail:
                    self.send_response(500)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/rss+xml")
                self.end_headers()
                self.wfile.write(_FEED)

            def log_message(self, *_args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/rss"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()


def _config(engine: str, feed_url: str) -> dict:
    def column(name: str, data_type: str, *roles: str) -> dict:
        return {"name": name, "data_type": data_type, "visible_to": [_ADMIN, *roles]}

    return {
        "federation_engine": engine,
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [
                {"domain_id": "*", "role_id": _ADMIN},
                {"domain_id": "*", "role_id": _READER},
            ],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "shelter", "description": "Animal shelter"}],
        "roles": [
            {
                "id": _READER,
                "description": "Reads the feed's titles, not its links.",
                "capabilities": ["query_development", "full_results"],
                "domain_access": ["*"],
            }
        ],
        "sources": [
            {
                "id": "feed-rss",
                "type": "rss",
                "cache_ttl": 2,
                "federation_hints": {"feed_url": feed_url},
            }
        ],
        "tables": [
            {
                "source_id": "feed-rss",
                "table": "feed_items",
                "schema": "default",
                "domain_id": "shelter",
                "columns": [
                    column("id", "varchar", _READER),
                    column("title", "varchar", _READER),
                    column("link", "varchar"),
                    column("description", "varchar", _READER),
                    column("published", "timestamp", _READER),
                ],
            }
        ],
    }


@pytest_asyncio.fixture(params=["duckdb", "pg"], scope="module")
async def feed_server(request):
    from tests.embedded_pg import start_local_postgres
    from tests.integration.isolated_server import IsolatedServer

    engine = request.param
    feed = _Feed()
    workdir = tempfile.TemporaryDirectory()
    path = Path(workdir.name) / "config.yaml"
    path.write_text(yaml.safe_dump(_config(engine, feed.url)))
    store = start_local_postgres(fdws=True) if engine == "pg" else None
    if store is None:
        server = IsolatedServer(
            f"failed_refresh_old_copy_{engine}",
            engine=engine,
            config=str(path),
            control_plane="own",
            materialize_store_url=f"duckdb:///{Path(workdir.name) / 'materialize.duckdb'}",
        )
    else:
        server = IsolatedServer(
            f"failed_refresh_old_copy_{engine}",
            engine=engine,
            config=str(path),
            control_plane="own",
            # The engine runs on the store this test starts, beside the feed: left to the control
            # plane, it would run in the stack's container, where 127.0.0.1 is not the feed.
            env={"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()},
        )
    try:
        server.start()
        yield feed, server
    finally:
        server.stop_process()
        if store is not None:
            store.stop()
        workdir.cleanup()
        feed.close()


def _failed_land(server) -> str | None:
    """The error of the replica's failed land, read from the server's own control plane, waiting
    for the land the read asked for to finish; None when no land of it failed by the deadline."""
    import sqlalchemy as sa

    from provisa.core.database import create_engine_from_url

    engine = create_engine_from_url(server.plane.url)
    query = sa.text(
        f"SELECT last_error FROM org_{server.org_id}.replica_state "
        "WHERE source_id = :s AND schema_name = :sc AND table_name = :t AND build_state = 'failed'"
    )
    source_id, schema_name, table_name = _REPLICA
    deadline = time.monotonic() + 60
    try:
        while True:
            with engine.connect() as conn:
                error = conn.execute(
                    query, {"s": source_id, "sc": schema_name, "t": table_name}
                ).scalar()
            if error is not None or time.monotonic() > deadline:
                return error
            time.sleep(0.2)
    finally:
        engine.dispose()


def _titles(response: httpx.Response) -> list[str]:
    assert response.status_code == 200, response.text
    body = response.json()
    assert not body.get("errors"), body
    return sorted(r["title"] for r in body["data"]["feedItems"])


def _old_copy_warnings(entries: list[dict]) -> list[dict]:
    return [w for w in entries if w["code"] == "statement.old_copy_served"]


def _assert_warned(said: list[dict], response: httpx.Response) -> None:
    """The answer says, once, that the table was read from its copy, and as of when; never the
    build's own error."""
    assert len(said) == 1, response.text
    (warning,) = said
    assert warning["params"]["table"] == _TABLE
    assert warning["params"]["current_as_of"], warning  # an ISO 8601 time, UTC
    assert _TABLE in warning["message"] and warning["params"]["current_as_of"] in warning["message"]
    assert "500" not in response.text, response.text  # the land's cause is the operator's


async def test_a_failed_refresh_is_answered_from_the_old_copy_with_a_warning(feed_server):
    from provisa.federation.query_residency import _BUILD_POLL_S

    feed, server = feed_server
    async with httpx.AsyncClient(base_url=server.base_url, timeout=60.0) as client:
        first = await client.post("/data/graphql", json=_QUERY, headers=_HEADERS)
        assert _titles(first) == _STALE
        # The role is restricted: the feed's links are not served to it.
        links = await client.post("/data/graphql", json=_LINKS, headers=_HEADERS)
        assert links.status_code >= 400 or links.json().get("errors"), links.text

        feed.fail = True
        await asyncio.sleep(3)  # past the source's 2s cache_ttl: the replica must be re-landed

        # This read asks for the re-land and, without the freshness guarantee, is answered from
        # the copy held while the refresh runs (REQ-860, amended 2026-11-09).
        past_ttl = await client.post("/data/graphql", json=_QUERY, headers=_HEADERS)
        asked_at = time.monotonic()
        assert _titles(past_ttl) == _STALE

        error = await asyncio.to_thread(_failed_land, server)
        assert error is not None, "the re-land of the failing feed was never recorded as failed"
        assert "500" in error, error  # the operator has the build's own cause
        # A reader reuses its process's copy of a record that shows a build running for
        # _BUILD_POLL_S without reading it again (query_residency._joins): the next read comes
        # after that copy has lapsed, so it reads the failure the control plane now holds.
        await asyncio.sleep(max(0.0, asked_at + _BUILD_POLL_S - time.monotonic()))

        after_failure = await client.post("/data/graphql", json=_QUERY, headers=_HEADERS)
        assert _titles(after_failure) == _STALE
        _assert_warned(
            _old_copy_warnings(after_failure.json()["extensions"]["warnings"]), after_failure
        )
        header = json.loads(after_failure.headers["X-Provisa-Warnings"])
        _assert_warned(_old_copy_warnings(header), after_failure)

        sql = await client.post("/data/sql", json={**_SQL, "role": _READER}, headers=_HEADERS)
    assert sql.status_code == 200, sql.text
    assert sorted(r["title"] for r in sql.json()["data"]["sql"]) == _STALE
    _assert_warned(_old_copy_warnings(json.loads(sql.headers["X-Provisa-Warnings"])), sql)
