# Copyright (c) 2026 Kenneth Stott
# Canary: 5b56b9c1-3f2b-42f6-a280-0eb7e9e1758d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a table on the ``probe`` or ``ttl_probe`` signal follows its source (REQ-855).

Real PostgreSQL on both sides: the source, and the engine -- a URL engine, which attaches nothing,
so the table is read from its copy. Nothing reads the table while the test waits, since a read past
its tolerance asks for a build of its own: what refreshes the copy here is the table's probe. An
edited row reaches the copy, and reads, after the next probe; a source found unchanged is not
copied again; and a table emptied at its source, whose probe has no maximum left to answer with, is
emptied in the copy.
"""

# Requirements: REQ-855, REQ-982, REQ-926

from __future__ import annotations

import tempfile
import time
from datetime import datetime
from pathlib import Path

import httpx
import psycopg
import pytest
import yaml
from psycopg import sql

from tests.embedded_pg import DATABASE, PASSWORD, ROLE, start_local_postgres

pytestmark = [pytest.mark.integration]

_ADMIN = "org_admin"
_PROBE_S = 4


def _config(pg, signal: str) -> dict:
    visible = {"visible_to": [_ADMIN]}
    return {
        "federation_engine": "sqlalchemy",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ADMIN}],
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
                "port": pg.port,
                "database": DATABASE,
                "username": ROLE,
                "password": PASSWORD,
                "change_signal": signal,
                "cache_ttl": _PROBE_S,
            }
        ],
        "tables": [
            {
                "source_id": "shop_pg",
                "domain_id": "shop",
                "schema": "public",
                "table": "orders",
                "watermark_column": "updated_at",
                "columns": [
                    {"name": "id", "data_type": "integer", "is_primary_key": True, **visible},
                    {"name": "status", "data_type": "varchar", **visible},
                    {"name": "updated_at", "data_type": "timestamp", **visible},
                ],
            }
        ],
    }


@pytest.fixture
def source_pg():
    pg = start_local_postgres()
    try:
        _at_source(
            pg,
            "CREATE TABLE orders (id integer PRIMARY KEY, status text, updated_at timestamp)",
            "INSERT INTO orders VALUES (1, 'open', '2026-01-01'), (2, 'open', '2026-01-02')",
        )
        yield pg
    finally:
        pg.stop()


def _at_source(pg, *statements: str) -> None:
    with psycopg.connect(pg.dsn(), autocommit=True) as conn:
        for statement in statements:
            conn.execute(statement)


@pytest.fixture
def store_pg():
    store = start_local_postgres()
    try:
        yield store
    finally:
        store.stop()


@pytest.fixture(params=["probe", "ttl_probe"])
def server(request, source_pg, store_pg):
    from tests.integration.isolated_server import IsolatedServer

    with tempfile.TemporaryDirectory() as workdir:
        path = Path(workdir) / "config.yaml"
        path.write_text(yaml.safe_dump(_config(source_pg, request.param)))
        url = store_pg.dsn().replace("postgresql://", "postgresql+psycopg://", 1)
        srv = IsolatedServer(
            f"{request.param}_copy",
            engine="sqlalchemy",
            config=str(path),
            control_plane="own",
            env={"PROVISA_MATERIALIZE_URL": url, "PROVISA_ENGINE_URL": url},
        )
        try:
            srv.start()
            yield srv
        finally:
            srv.stop_process()


def _copy(store, srv) -> dict[int, str] | None:
    """The rows the copy holds, read from the store itself; None while there is no copy."""
    with psycopg.connect(store.dsn(), autocommit=True) as conn:
        try:
            rows = conn.execute(
                sql.SQL("SELECT id, status FROM {}.{}").format(
                    sql.Identifier(f"org_{srv.org_id}_replicas"),
                    sql.Identifier("shop_pg__public__orders"),
                )
            ).fetchall()
        except (psycopg.errors.UndefinedTable, psycopg.errors.InvalidSchemaName):
            return None
    return {int(i): status for i, status in rows}


def _record(srv) -> tuple[datetime | None, datetime | None]:
    """When the copy was last built, and when its probe last verified it since."""
    url = srv.plane.url.replace("+psycopg", "").replace("+asyncpg", "")
    with psycopg.connect(url, autocommit=True) as conn:
        found = []
        for (schema,) in conn.execute(
            "SELECT table_schema FROM information_schema.tables WHERE table_name = 'replica_state'"
        ).fetchall():
            found += conn.execute(
                sql.SQL(
                    "SELECT completed_at, verified_at FROM {}.replica_state "
                    "WHERE source_id = 'shop_pg' AND table_name = 'orders'"
                ).format(sql.Identifier(schema))
            ).fetchall()
    return found[0] if found else (None, None)


def _read(srv) -> dict[int, str]:
    response = httpx.post(
        f"{srv.base_url}/data/sql",
        json={"sql": "SELECT id, status FROM orders ORDER BY id", "role": _ADMIN},
        timeout=120,
    )
    assert response.status_code == 200, f"{response.text}\n{srv.dump_stderr_debug()[-6000:]}"
    return {int(r["id"]): r["status"] for r in response.json()["data"]["sql"]}


def _wait(condition, what: str, srv) -> None:
    deadline = time.monotonic() + 90
    while not condition():
        assert time.monotonic() < deadline, f"{what}\n{srv.dump_stderr_debug()[-6000:]}"
        time.sleep(0.5)


def test_a_probed_tables_copy_follows_its_source(server, source_pg, store_pg):
    first = {1: "open", 2: "open"}
    _wait(lambda: _copy(store_pg, server) == first, "the first copy was never built", server)
    _wait(lambda: _record(server)[1] is not None, "no probe ever verified the copy", server)
    built, verified = _record(server)

    # Unchanged at the source: verified again, and not copied again.
    _wait(lambda: _record(server)[1] not in (None, verified), "the probe stopped", server)
    assert _record(server)[0] == built

    _at_source(
        source_pg, "UPDATE orders SET status = 'shipped', updated_at = '2026-02-01' WHERE id = 2"
    )
    edited = {1: "open", 2: "shipped"}
    _wait(
        lambda: _copy(store_pg, server) == edited,
        f"the edited row never reached the copy (built, verified: {_record(server)})",
        server,
    )
    assert _read(server) == edited
    _wait(lambda: _record(server)[1] is not None, "the new copy was never verified", server)

    _at_source(source_pg, "DELETE FROM orders")
    _wait(lambda: _copy(store_pg, server) == {}, "the emptied table kept its rows", server)
    assert _read(server) == {}
