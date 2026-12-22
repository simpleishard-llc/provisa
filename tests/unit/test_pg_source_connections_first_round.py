# Copyright (c) 2026 Kenneth Stott
# Canary: 3f1c9a2e-6b7d-4e58-9a0c-2d4b8e6f1a73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A worker holds no more connections to a PostgreSQL source than the source's pool size, from
its first request (REQ-236, REQ-1882).

Measured on a real server and a real worker on the DuckDB engine, by counting the source login's
sessions. Before this, a worker's start sized every engine-backed table for the hot tier with a
``COUNT(*)`` read through the engine: DuckDB's postgres extension scans a large table on all of its
threads, one connection each, and keeps them open past the source's pool size (its pool connects
past its limit). A worker on a 32-CPU host held some 30 idle connections to the source through its
first requests, until the extension's reaper closed them (raw-database bench, 2026-12-15)."""

# Requirements: REQ-236, REQ-1882

from __future__ import annotations

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from tests import source_login
from tests.embedded_pg import PASSWORD, ROLE
from tests.integration.worker_boot_harness import WorkerBoot, _config
from tests.unit.test_http_graphql_adapter import (
    UNTIMED,
    _connect,
    _send,
    postgres,  # noqa: F401 -- a fixture
)

pytestmark = pytest.mark.unit

#: The source's pool: one connection, so the engine's threads are more than it.
_POOL = 1
_DATABASE = "provisa_first_round"
#: Large enough for DuckDB to scan it on several threads: its postgres extension splits a table
#: into tasks of 1000 pages; this is some 13,000. Past the hot tier's auto threshold too.
_SETUP = """
CREATE TABLE public.trips (id integer PRIMARY KEY, fare numeric(10, 2), note text);
INSERT INTO public.trips SELECT i, i / 100.0, repeat('z', 200) FROM generate_series(1, 400000) i;
ANALYZE;
"""
_READ = json.dumps({"query": "{ s__trips(order_by: {id: asc}, limit: 1) { id fare } }"})


@pytest.fixture(scope="module")
def server(postgres) -> Iterator[WorkerBoot]:  # noqa: F811
    source = {
        **_config("127.0.0.1", postgres.port, _DATABASE)["sources"][0],
        "pool_min": _POOL,
        "pool_max": _POOL,
    }
    boot = WorkerBoot(
        1,
        pg_host="127.0.0.1",
        pg_port=postgres.port,
        pg_user=ROLE,
        pg_password=PASSWORD,
        database=_DATABASE,
        extra_config={
            "sources": [source],
            "tables": [
                {
                    "source_id": source["id"],
                    "domain_id": "sales",
                    "schema": "public",
                    "table": "trips",
                    "columns": [
                        {"name": name, "data_type": kind, "visible_to": ["org_admin"]}
                        for name, kind in (("id", "integer"), ("fare", "decimal(10,2)"))
                    ],
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    with psycopg.connect(postgres.dsn(_DATABASE), autocommit=True) as conn:
        conn.execute(_SETUP)
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        print(boot.log_text()[-6000:])
        boot.cleanup()
        boot.drop_database()


def _held(postgres) -> dict[str, int]:  # noqa: F811
    """The source login's sessions on the source, by who opened them: the worker's own pool
    (psycopg names none) and its engine's (DuckDB)."""
    with psycopg.connect(postgres.dsn(_DATABASE), autocommit=True) as conn:
        return dict(
            conn.execute(
                "SELECT application_name, count(*)::int FROM pg_stat_activity "
                "WHERE usename = %s AND datname = current_database() GROUP BY 1",
                (source_login.USER,),
            ).fetchall()
        )


def _read(boot: WorkerBoot) -> None:
    with _connect(boot) as sock:
        answer = _send(
            sock, "POST", "/data/graphql", _READ.encode(), {"X-Provisa-Role": "org_admin"}
        )
    assert answer.status == 200, answer.body[:500]
    expected = {"data": {"s__trips": [{"id": 1, "fare": 0.01}]}, "extensions": UNTIMED}
    assert json.loads(answer.body) == expected


def _within_the_pool(held: dict[str, int]) -> None:
    assert all(n <= _POOL for n in held.values()), held


def test_a_ready_worker_holds_no_more_than_the_pool(server, postgres):  # noqa: F811
    _within_the_pool(_held(postgres))


def test_the_first_requests_hold_no_more_than_the_pool(server, postgres):  # noqa: F811
    _read(server)
    _within_the_pool(_held(postgres))
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: _read(server), range(64)))
    _within_the_pool(_held(postgres))
