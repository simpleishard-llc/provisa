# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0b7e41-8a3c-4f96-b2e1-6c9a0f3d7b58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An engine never opens more connections to a PostgreSQL source than the source's pool (REQ-1909,
amended 2026-12-15).

Measured on a real server and the real DuckDB runtime, by counting the source login's sessions
while a full scan of a large table runs on several engine threads. DuckDB's postgres extension
splits such a scan into tasks of 1000 pages and opens one connection per thread, past its pool's
limit, unless the pool is configured to wait. Every PostgreSQL source is attached with a pool of
``min(pool_max, cap // workers)`` (``pool_max`` with no cap) that waits for a free connection."""

# Requirements: REQ-1909

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator

import psycopg
import pytest

import provisa.api.app  # noqa: F401 -- the API layer the runtime's reads ask about orgs
from provisa.core.models import Source, SourceType
from provisa.federation.connector_duckdb import DuckDBPostgresConnector
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from tests import source_login
from tests.bound_statements import duck
from tests.unit.test_http_graphql_adapter import postgres  # noqa: F401 -- a fixture

pytestmark = pytest.mark.unit

_DATABASE = "provisa_engine_pool"
#: More engine threads than any pool below, so an unconfigured pool shows past it.
_THREADS = 8
#: Large enough for the extension to scan it on several threads: some 13,000 pages.
_SETUP = """
CREATE TABLE public.trips (id integer PRIMARY KEY, fare numeric(10, 2), note text);
INSERT INTO public.trips SELECT i, i / 100.0, repeat('z', 200) FROM generate_series(1, 400000) i;
ANALYZE;
"""


@pytest.fixture(scope="module")
def database(postgres) -> Iterator[str]:  # noqa: F811
    with psycopg.connect(postgres.dsn(), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{_DATABASE}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{_DATABASE}"')
    with psycopg.connect(postgres.dsn(_DATABASE), autocommit=True) as conn:
        conn.execute(_SETUP)
        for statement in source_login.database_statements(_DATABASE, "public"):
            conn.execute(statement)
    try:
        yield _DATABASE
    finally:
        with psycopg.connect(postgres.dsn(), autocommit=True) as conn:
            conn.execute(f'DROP DATABASE "{_DATABASE}" WITH (FORCE)')


@pytest.fixture
def workers(monkeypatch):
    def _set(n: int) -> None:
        monkeypatch.setattr("provisa.core.boot_lock.expected_workers", lambda: n)

    return _set


def _held(postgres) -> int:  # noqa: F811
    """The source login's sessions on the source database."""
    with psycopg.connect(postgres.dsn(_DATABASE), autocommit=True) as conn:
        row = conn.execute(
            "SELECT count(*)::int FROM pg_stat_activity WHERE usename = %s AND datname = %s",
            (source_login.USER, _DATABASE),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _source(postgres, *, pool_max: int, cap: int | None) -> Source:  # noqa: F811
    return Source(
        id="trips-pg",
        type=SourceType.postgresql,
        host="127.0.0.1",
        port=postgres.port,
        database=_DATABASE,
        username=source_login.USER,
        password=source_login.password(),
        pool_max=pool_max,
        max_live_concurrency=cap,
    )


def _peak_of_a_full_scan(postgres, source: Source) -> int:  # noqa: F811
    """Attach ``source`` to a fresh runtime, scan the whole table on several engine threads, and
    return the most source sessions seen open meanwhile."""
    rt = DuckDBFederationRuntime()
    try:
        rt._on_instance(f"SET GLOBAL threads = {_THREADS}")
        alias = rt._attach_raw(source, DuckDBPostgresConnector().details(source))
        scan = duck(f'SELECT count(*), sum(length(note)) FROM "{alias}"."public"."trips"')
        errors: list[BaseException] = []
        answers: list[object] = []

        def read() -> None:
            loop = asyncio.new_event_loop()
            try:
                answers.append(loop.run_until_complete(rt.run(scan)))
            except BaseException as exc:  # reported by the assertion below
                errors.append(exc)
            finally:
                loop.close()

        peak = 0
        thread = threading.Thread(target=read, daemon=True)
        thread.start()
        while thread.is_alive():
            peak = max(peak, _held(postgres))
            time.sleep(0.02)
        thread.join(timeout=120)
        assert errors == []
        assert len(answers) == 1
        return max(peak, _held(postgres))
    finally:
        rt.close()


def test_an_uncapped_source_holds_no_more_than_its_pool(database, postgres, workers):  # noqa: F811
    workers(1)
    peak = _peak_of_a_full_scan(postgres, _source(postgres, pool_max=2, cap=None))
    assert 1 <= peak <= 2


def test_a_capped_source_holds_no_more_than_its_pool_when_the_pool_is_smaller(
    database,
    postgres,  # noqa: F811
    workers,
):
    workers(1)
    peak = _peak_of_a_full_scan(postgres, _source(postgres, pool_max=2, cap=6))
    assert 1 <= peak <= 2


def test_a_capped_source_holds_no_more_than_its_share_of_the_cap(database, postgres, workers):  # noqa: F811
    workers(2)
    peak = _peak_of_a_full_scan(postgres, _source(postgres, pool_max=10, cap=6))
    assert 1 <= peak <= 3
