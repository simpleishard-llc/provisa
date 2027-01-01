# Copyright (c) 2026 Kenneth Stott
# Canary: c45a6718-316d-4562-a4f1-86ea4a26921d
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

A real Provisa server, on the DuckDB engine and on the pg engine, registers a PostgreSQL table its
own setting puts on its replica (``replicate: 0``), refreshed on a 2s cache_ttl; the source
declares no freshness guarantee. A restricted role (served the ids, not the amounts) reads it
once, which lands it. The source table is then renamed away, so every refresh fails. The read past
the TTL asks for the refresh; once its failure is recorded, and the server's freshness reader has
seen it (REQ-2404, amended 2026-12-24: it looks at a refresh under way once a second), the same
read is answered from the copy with the warning, over SQL on HTTP and GraphQL, in the body's
``extensions.warnings`` and in the ``X-Provisa-Warnings`` header.

Before the amendment the read failed with the build's own cause (REQ-1661, 2026-09-30).
"""

# Requirements: REQ-860, REQ-1661, REQ-1350, REQ-2404

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

import httpx
import psycopg
import pytest
import yaml

from tests.embedded_pg import DATABASE, PASSWORD, ROLE, start_local_postgres

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

pytest.importorskip("duckdb")

_ADMIN = "org_admin"
#: The restricted role: served the orders' ids, not their amounts.
_READER = "orders_reader"
_REPLICA = ("shop_pg", "public", "orders")
_TABLE = ".".join(_REPLICA)
_SQL = 'SELECT id FROM "shop"."orders" ORDER BY id'
_AMOUNTS = 'SELECT id, amount FROM "shop"."orders" ORDER BY id'
_GRAPHQL = {"query": "{ orders { id } }"}
_HEADERS = {"X-Provisa-Role": _READER}
_OLD = [1, 2]
#: How long past the second within which the freshness reader sees a failure a read may still go
#: unwarned: a loaded machine's delay, not the product's.
_MACHINE_SLACK_S = 4.0


def _config(engine: str, pg) -> dict:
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
        "domains": [{"id": "shop", "description": "Shop"}],
        "roles": [
            {
                "id": _READER,
                "description": "Reads the orders' ids, not their amounts.",
                "capabilities": ["query_development", "full_results"],
                "domain_access": ["*"],
            }
        ],
        "sources": [
            {
                "id": "shop_pg",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": pg.port,
                "database": DATABASE,
                "username": ROLE,
                "password": PASSWORD,
                "cache_ttl": 2,
                "change_signal": "ttl",
            }
        ],
        "tables": [
            {
                "source_id": "shop_pg",
                "domain_id": "shop",
                "schema": "public",
                "table": "orders",
                "replicate": 0,  # always read from its replica, never live
                "columns": [
                    {"name": "id", "data_type": "integer", "visible_to": [_ADMIN, _READER]},
                    {"name": "amount", "data_type": "integer", "visible_to": [_ADMIN]},
                ],
            }
        ],
    }


@pytest.fixture
def source_pg():
    pg = start_local_postgres()
    try:
        with psycopg.connect(pg.dsn(), autocommit=True) as conn:
            conn.execute("CREATE TABLE orders (id integer PRIMARY KEY, amount integer)")
            conn.execute("INSERT INTO orders VALUES (1, 10), (2, 20)")
        yield pg
    finally:
        pg.stop()


@pytest.fixture(params=["duckdb", "pg"])
def server(request, source_pg):
    from tests.integration.isolated_server import IsolatedServer

    engine = request.param
    store = start_local_postgres(fdws=True) if engine == "pg" else None
    try:
        with tempfile.TemporaryDirectory() as workdir:
            path = Path(workdir) / "config.yaml"
            path.write_text(yaml.safe_dump(_config(engine, source_pg)))
            if store is None:
                srv = IsolatedServer(
                    f"old_copy_{engine}",
                    engine=engine,
                    config=str(path),
                    control_plane="own",
                    materialize_store_url=f"duckdb:///{Path(workdir) / 'materialize.duckdb'}",
                )
            else:
                srv = IsolatedServer(
                    f"old_copy_{engine}",
                    engine=engine,
                    config=str(path),
                    control_plane="own",
                    # The engine runs on the store this test starts, beside its source: left to
                    # the control plane, it would run in the stack's container, where 127.0.0.1
                    # is not the source.
                    env={"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()},
                )
            try:
                srv.start()
                yield srv
            finally:
                srv.stop_process()
    finally:
        if store is not None:
            store.stop()


def _sql(srv, sql: str) -> httpx.Response:
    return httpx.post(
        f"{srv.base_url}/data/sql",
        json={"sql": sql, "role": _READER},
        headers=_HEADERS,
        timeout=120,
    )


def _ids(response: httpx.Response) -> list[int]:
    assert response.status_code == 200, response.text
    return [r["id"] for r in response.json()["data"]["sql"]]


def _failed_build(srv) -> str | None:
    """The error of the replica's failed build, read from the server's own control plane, waiting
    for the build the read asked for to finish; None when none failed by the deadline."""
    import sqlalchemy as sa

    from provisa.core.database import create_engine_from_url

    engine = create_engine_from_url(srv.plane.url)
    query = sa.text(
        f"SELECT last_error FROM org_{srv.org_id}.replica_state "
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


def _first_warned(srv) -> httpx.Response:
    """The first answer that carries a warning, of reads made after the failure was recorded. Until
    the freshness reader has looked at the record, once a second (REQ-2404), a read is answered
    from the copy without one; a read begun later than that fails the test."""
    from provisa.federation.replica_state_view import EVERY_TICKS, TICK_S

    seen_by = time.monotonic() + TICK_S * EVERY_TICKS + _MACHINE_SLACK_S
    while True:
        begun = time.monotonic()
        answer = _sql(srv, _SQL)
        assert _ids(answer) == _OLD
        if "X-Provisa-Warnings" in answer.headers:
            return answer
        assert begun < seen_by, "the failed refresh was recorded, and reads are still not warned"
        time.sleep(0.1)


def _assert_warned(entries: list[dict], response: httpx.Response, error: str) -> None:
    """The answer says, once, that the table was read from its copy and as of when; never the
    build's own error."""
    said = [w for w in entries if w["code"] == "statement.old_copy_served"]
    assert len(said) == 1, response.text
    (warning,) = said
    assert warning["params"]["table"] == _TABLE
    as_of = warning["params"]["current_as_of"]
    assert as_of and _TABLE in warning["message"] and as_of in warning["message"]
    assert error not in response.text, response.text
    assert error not in response.headers["X-Provisa-Warnings"]


def test_a_failed_refresh_is_answered_from_the_old_copy_with_a_warning(server, source_pg):
    deadline = time.monotonic() + 120
    while True:
        first = _sql(server, _SQL)
        if first.status_code == 200:
            break
        # Until its first build lands a read waits on it, or is answered that it is building.
        assert first.status_code in (503, 504), first.text
        assert time.monotonic() < deadline, server.dump_stderr_debug()[-6000:]
        time.sleep(1)
    assert _ids(first) == _OLD
    # The role is restricted: the amounts are not served to it.
    amounts = _sql(server, _AMOUNTS)
    assert amounts.status_code >= 400 or amounts.json().get("errors"), amounts.text

    with psycopg.connect(source_pg.dsn(), autocommit=True) as conn:
        conn.execute("ALTER TABLE orders RENAME TO orders_moved")  # every refresh now fails
    time.sleep(3)  # past the 2s cache_ttl: the replica must be refreshed

    # This read asks for the refresh and, without the freshness guarantee, is answered from the
    # copy held while it runs (REQ-860, amended 2026-11-09).
    assert _ids(_sql(server, _SQL)) == _OLD
    error = _failed_build(server)
    assert error is not None, "the failing refresh was never recorded as failed"

    after = _first_warned(server)
    _assert_warned(json.loads(after.headers["X-Provisa-Warnings"]), after, error)

    graphql = httpx.post(
        f"{server.base_url}/data/graphql", json=_GRAPHQL, headers=_HEADERS, timeout=120
    )
    assert graphql.status_code == 200, graphql.text
    body = graphql.json()
    assert not body.get("errors"), body
    assert sorted(r["id"] for r in body["data"]["orders"]) == _OLD
    _assert_warned(body["extensions"]["warnings"], graphql, error)
    _assert_warned(json.loads(graphql.headers["X-Provisa-Warnings"]), graphql, error)
