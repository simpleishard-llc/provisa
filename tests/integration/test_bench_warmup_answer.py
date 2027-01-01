# Copyright (c) 2026 Kenneth Stott
# Canary: 7d0e4b1a-52c8-4f3e-9a67-1b8c5f2d9e40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-2396: the nested benchmark's ``trip_zone`` warm-up after a step of 64 clients whose
requests are not answered in time. The same requests are answered with the same bytes as before it.

What is known of the source's tables (``core.source_indexes``) is read on a schedule, over the
source's own pool. The step holds every connection of the pool longer than a borrower waits for
one, so a scheduled read of those facts gets none. It learned nothing of the source, and what was
known before stands: were it dropped, the zone of a trip would be read by another form of the
statement, whose JSON PostgreSQL writes with spaces, until the next scheduled read."""

# Requirements: REQ-2404, REQ-2396

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import psycopg
import pytest
import yaml

from tests.embedded_pg import DATABASE, PASSWORD, ROLE, start_local_postgres

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "demo" / "named" / "perf" / "bench"))

import loadgen  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_ADMIN = "org_admin"
#: The schedule's period, in minutes: longer than what follows a failed read of the facts here, so
#: no later read of them comes before the warm-up has been judged.
_MINUTES = "1"
_PERIOD_S = 60.0
#: How long a borrower of the source's pool waits for a connection (``PostgreSQLDriver``).
_POOL_WAIT_S = 10.0
_CLIENTS = 64
#: The most connections of the source's pool (``core.sync_pool.SOURCE_POOL_MAX``).
_POOL = 10
#: What the server logs of a scheduled read of the facts that failed.
_UNREAD = "the indexes of source shop_pg could not be read"
_TRIP_ZONE = (
    "query($first: Int!, $n: Int!) { trips(where: {tripId: {gte: $first}}, "
    "order_by: {tripId: asc}, limit: $n) { tripId fare pickupZone { locationId zone } } }"
)
_STEP = "query($first: Int!) { waits(where: {id: {gte: $first}}) { id } }"
#: The same read in a document no request has been answered for: no request of it is kept, so
#: each is run by one of Python's request threads.
_UNKEPT_STEP = "query Unkept($first: Int!) { waits(where: {id: {gte: $first}}) { id } }"
_DRAWS = 20


def _table(name: str, columns: dict[str, str], key: str) -> dict:
    return {
        "source_id": "shop_pg",
        "domain_id": "shop",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": column,
                "data_type": kind,
                "is_primary_key": column == key,
                "visible_to": [_ADMIN],
            }
            for column, kind in columns.items()
        ],
    }


def _config(pg) -> dict:
    return {
        "federation_engine": "pg",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ADMIN}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        # Longer than a facts read waits for a connection: the step's own keep theirs meanwhile.
        "server": {"limits": {"request_timeout": 300, "engine_query_timeout": 300}},
        "domains": [{"id": "shop", "description": "Shop"}],
        "roles": [],
        "sources": [
            {
                "id": "shop_pg",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": pg.port,
                "database": DATABASE,
                "username": ROLE,
                "password": PASSWORD,
                "replicate": -1,
            }
        ],
        "tables": [
            _table("zones", {"location_id": "integer", "zone": "varchar"}, "location_id"),
            _table(
                "trips",
                {"trip_id": "integer", "zone_id": "integer", "fare": "numeric(10,2)"},
                "trip_id",
            ),
            _table("waits", {"id": "integer"}, "id"),
        ],
        "relationships": [
            {
                "id": "trips-zone",
                "source_table_id": "trips",
                "target_table_id": "zones",
                "source_column": "zone_id",
                "target_column": "location_id",
                "cardinality": "many-to-one",
                "graphql_alias": "pickupZone",
            }
        ],
    }


@pytest.fixture(scope="module")
def stack():
    from tests.integration.isolated_server import IsolatedServer

    source = start_local_postgres()
    try:
        store = start_local_postgres(fdws=True)
        try:
            with psycopg.connect(source.dsn(), autocommit=True) as conn:
                for statement in (
                    "CREATE TABLE zones (location_id int PRIMARY KEY, zone text)",
                    "CREATE TABLE trips (trip_id int PRIMARY KEY, zone_id int, fare numeric(10,2))",
                    "CREATE TABLE waits (id int PRIMARY KEY)",
                    "INSERT INTO zones SELECT g, 'Zone ' || g FROM generate_series(1, 260) g",
                    "INSERT INTO trips SELECT g, 1 + g % 260, g / 4.0"
                    " FROM generate_series(1, 5000) g",
                    "ANALYZE",
                ):
                    conn.execute(statement)
            with tempfile.TemporaryDirectory() as workdir:
                path = Path(workdir) / "config.yaml"
                path.write_text(yaml.safe_dump(_config(source)))
                server = IsolatedServer(
                    "bench_warmup_answer",
                    engine="pg",
                    config=str(path),
                    control_plane="own",
                    env={
                        "PROVISA_MATERIALIZE_URL": store.dsn(),
                        "PROVISA_ENGINE_URL": store.dsn(),
                        "PROVISA_REQUEST_TIMEOUT": "300",
                        "PROVISA_SOURCE_INDEXES_MINUTES": _MINUTES,
                        # As many request threads as the pool has connections: a step whose read
                        # is not kept, or no longer is (an epoch moved), holds the pool too.
                        "PROVISA_REQUEST_THREADS": str(_POOL),
                        "PROVISA_AUDIT_QUERY_LOG": "false",
                    },
                )
                try:
                    server.start()
                    yield server, source
                finally:
                    server.stop_process()
        finally:
            store.stop()
    finally:
        source.stop()


def _body(draw: int) -> dict:
    return {"query": _TRIP_ZONE, "variables": {"first": 1 + 37 * draw, "n": 1 + draw % 3}}


def _answers(srv) -> list[bytes]:
    out = []
    with httpx.Client(headers={"X-Provisa-Role": _ADMIN}, timeout=120) as client:
        for draw in range(_DRAWS):
            response = client.post(f"{srv.base_url}/data/graphql", json=_body(draw))
            assert response.status_code == 200 and b'"errors"' not in response.content, (
                f"{response.text}\n{srv.dump_stderr_debug()[-6000:]}"
            )
            # Without its timings (REQ-2441), which are each request's own.
            out.append(response.content[: loadgen.data_size(response.content)] + b"}")
    return out


def _settled(srv) -> list[bytes]:
    """The answers once they stay the same: the facts of the source are read beside its start."""
    deadline, before, since = time.monotonic() + 120, _answers(srv), time.monotonic()
    while time.monotonic() - since < 3:
        assert time.monotonic() < deadline, srv.dump_stderr_debug()[-6000:]
        now = _answers(srv)
        if now != before:
            before, since = now, time.monotonic()
    return before


def _until_unread(srv, ended: threading.Event, step: str) -> None:
    """The step's requests, one client's: each is given up only once the step has ended."""
    with httpx.Client(headers={"X-Provisa-Role": _ADMIN}, timeout=_PERIOD_S * 3) as client:
        while not ended.is_set():
            client.post(
                f"{srv.base_url}/data/graphql", json={"query": step, "variables": {"first": 1}}
            )


def _keep_the_step(srv) -> None:
    """The step's read, answered until the compiled adapter keeps it: it sends the statements of
    all the clients at once, where Python's own request threads are fewer than the pool's
    connections."""
    asked = {"query": _STEP, "variables": {"first": 1}}
    with httpx.Client(headers={"X-Provisa-Role": _ADMIN}, timeout=120) as client:
        for _ in range(10):
            client.post(f"{srv.base_url}/data/graphql", json=asked).raise_for_status()


def _held(watcher) -> int:
    """How many of the source's connections wait for the locked table."""
    return watcher.execute(
        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
        " AND query LIKE '%waits%' AND pid <> pg_backend_pid()"
    ).fetchone()[0]


def _activity(watcher) -> list[tuple]:
    """What each connection to the source is doing, for a step that does not hold the pool."""
    return watcher.execute(
        "SELECT pid, application_name, state, wait_event_type, wait_event, left(query, 120)"
        " FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()"
    ).fetchall()


def _step_that_times_out(srv, pg, kept: bool, since: int) -> None:
    """64 clients on a table no read of which ends, until a scheduled read of the source's facts
    has had no connection for as long as it waits for one. ``kept``: the step's read is kept by the
    compiled adapter first; else every request of it is Python's. ``since``: where the server's
    log of this step begins."""
    ended = threading.Event()
    deadline = time.monotonic() + _PERIOD_S + 4 * _POOL_WAIT_S
    if kept:
        _keep_the_step(srv)
    step = _STEP if kept else _UNKEPT_STEP
    with (
        psycopg.connect(pg.dsn(), autocommit=True) as watcher,
        ThreadPoolExecutor(_CLIENTS) as clients,
        psycopg.connect(pg.dsn()) as lock,
    ):
        lock.execute("LOCK TABLE waits IN ACCESS EXCLUSIVE MODE")
        asked = [clients.submit(_until_unread, srv, ended, step) for _ in range(_CLIENTS)]
        try:
            full = time.monotonic() + 20
            while (held := _held(watcher)) < _POOL:
                assert time.monotonic() < full, (
                    f"the step holds {held} of {_POOL} connections: {_activity(watcher)}\n"
                    f"{srv.dump_stderr_debug()[-8000:]}"
                )
                time.sleep(0.2)
            while _UNREAD not in srv.dump_stderr_debug()[since:]:
                assert time.monotonic() < deadline, srv.dump_stderr_debug()[-8000:]
                time.sleep(0.2)
        finally:
            ended.set()
            lock.rollback()
    for one in asked:
        one.result()


@pytest.mark.parametrize("kept", [True, False], ids=["kept", "python"])
def test_the_warm_up_after_a_step_that_times_out_answers_as_before(stack, tmp_path, kept):
    srv, source = stack
    # The server serves both steps: each reads its own part of the log.
    since = len(srv.dump_stderr_debug())
    checked = _settled(srv)
    # Stated by what is known of the source: the compact form.
    assert all(b'"locationId":' in body for body in checked), checked[0]
    assert _UNREAD not in srv.dump_stderr_debug()[since:]
    _step_that_times_out(srv, source, kept, since)
    answered = _answers(srv)
    pairs = [loadgen.Differing(n, *pair) for n, pair in enumerate(zip(checked, answered))]
    differ = [pair.told() for pair in pairs if pair.checked != pair.answered]
    assert not differ, f"{len(differ)} of {_DRAWS}: {differ[:3]}"

    # The benchmark's own warm-up, each answer held to the length of the one checked before: that
    # before its timings, so without the brace that closes it above.
    url, headers = f"{srv.base_url}/data/graphql", {"X-Provisa-Role": _ADMIN}
    sent = [
        loadgen.Sent(loadgen.request_bytes(url, _body(n), headers), len(body) - 1)
        for n, body in enumerate(checked)
    ]
    row, _ = loadgen.play(
        loadgen.build(tmp_path), url, sent, _CLIENTS, 0.0, 1.5, {}, keep_bytes=4096
    )
    assert row["requests"] > _DRAWS
    assert not row["errors"], (row["error_samples"], [d.told() for d in row["differing"]])
    assert all(json.loads(body)["data"]["trips"] for body in checked)
