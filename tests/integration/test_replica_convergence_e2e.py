# Copyright (c) 2026 Kenneth Stott
# Canary: 1778bdec-88ea-497d-bd78-8f6239fe3f62
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Integration: replicas converge to the declared model (REQ-1915, REQ-1919).

A real pg-engine server (and a second one on the same control plane) over a SOURCE Postgres and
an ENGINE Postgres. A source and a table are created through the admin API and set to replicate.
Nothing reads the table and nothing asks for a build:

* the replica is built because the model declares it, by the build runner, and the admin build
  query shows how;
* setting the source to Never retires the replica — it stands for the grace period — and then
  drops it; setting it back builds it again;
* deleting the table drops its replica the same way;
* two servers that both see the declaration build the replica once between them.
"""

# Requirements: REQ-1915, REQ-1919, REQ-826

from __future__ import annotations

import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import psycopg
from psycopg import sql
import pytest
import yaml


from tests.integration.test_pg_engine_landing_never_writes_source_e2e import (
    _ROLE,
    _ROWS,
    _SourceAndEngine,
)

from tests import source_login

pytestmark = [pytest.mark.integration]

_NAME = "replica_convergence"
_REPLICA = f'"org_{_NAME}_replicas"."src__public__orders"'
# The drop's grace: twice the reload interval plus the longest request timeout.
_RELOAD_S, _TIMEOUT_S = 0.5, 3
_GRACE_S = 2 * _RELOAD_S + _TIMEOUT_S


def _config() -> dict:
    return {
        "federation_engine": "pg",
        "server": {
            "config_reload_interval": _RELOAD_S,
            "limits": {
                "request_timeout": _TIMEOUT_S,
                "request_timeouts": {"flight": _TIMEOUT_S, "pgwire": _TIMEOUT_S},
            },
        },
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "shop", "description": "Shop"}],
        # org_admin is the reserved administrative role (REQ-1349): every org has it and a
        # config file may not declare it.
        "roles": [],
        "sources": [],
        "tables": [],
    }


@pytest.fixture
def databases():
    pg = _SourceAndEngine()
    pg.start()
    try:
        yield pg
    finally:
        pg.stop()


def _server(pg: _SourceAndEngine, workdir: str):
    from tests.integration.isolated_server import IsolatedServer

    path = Path(workdir) / "config.yaml"
    path.write_text(yaml.safe_dump(_config()))
    control_plane = pg.url(pg.engine_port, "provisa", "+psycopg")
    return IsolatedServer(
        _NAME,
        engine="pg",
        config=str(path),
        control_plane="postgres",
        env={
            "PLATFORM_DATABASE_URL": control_plane,
            "TENANT_DATABASE_URL": control_plane,
            "PROVISA_MATERIALIZE_URL": pg.url(pg.engine_port, "provisa"),
            "PROVISA_REDIS_EMBEDDED": "1",
        },
    )


def _admin(srv, document: str) -> dict:
    response = httpx.post(
        f"{srv.base_url}/admin/graphql",
        json={"query": document},
        headers={"X-Provisa-Role": _ROLE},
        timeout=60,
    )
    assert response.status_code == 200, response.text
    assert "errors" not in response.json(), response.text
    return response.json()["data"]


def _mutate(srv, mutation: str) -> dict:
    (result,) = _admin(srv, "mutation { " + mutation + " { success message } }").values()
    assert result["success"], result["message"]
    return result


def _register(srv, pg: _SourceAndEngine) -> None:
    _mutate(
        srv,
        'createSource(input: {id: "src", type: "postgresql", host: "127.0.0.1", '
        f'port: {pg.source_port}, database: "shop", username: "{source_login.USER}", '
        f'password: "{source_login.password()}"}})',
    )
    _mutate(
        srv,
        'registerTable(input: {sourceId: "src", domainId: "shop", schemaName: "public", '
        'tableName: "orders", columns: ['
        '{name: "id", visibleTo: ["org_admin"], dataType: "integer", isPrimaryKey: true}, '
        '{name: "amount", visibleTo: ["org_admin"], dataType: "double"}]})',
    )
    # REQ-1921: registered through the admin, it starts as draft; released, it is served.
    # REQ-1907: a replicated table on the ttl change signal needs its refresh clock.
    _mutate(srv, 'updateSourceCache(sourceId: "src", cacheEnabled: true, cacheTtl: 3600)')


def _replica_rows(pg: _SourceAndEngine) -> int | None:
    """The replica's row count, or None when the store has no such table."""
    with psycopg.connect(pg.url(pg.engine_port, "provisa"), autocommit=True) as conn:
        if conn.execute("SELECT to_regclass(%s)", (_REPLICA,)).fetchone()[0] is None:
            return None
        try:
            return conn.execute(f"SELECT COUNT(*) FROM {_REPLICA}").fetchone()[0]
        except psycopg.errors.UndefinedTable:
            # Dropped (the retirement this module waits for) between the lookup and the count.
            return None


def _retired_at(pg: _SourceAndEngine) -> datetime:
    """When the replica of ``orders`` was retired, as its record in the control plane holds it."""
    with psycopg.connect(pg.url(pg.engine_port, "provisa"), autocommit=True) as conn:
        schemas = [
            row[0]
            for row in conn.execute(
                "SELECT table_schema FROM information_schema.tables "
                "WHERE table_name = 'replica_state'"
            ).fetchall()
        ]
        stamps = [
            row[0]
            for schema in schemas
            for row in conn.execute(
                sql.SQL(
                    "SELECT retired_at FROM {}.replica_state WHERE source_id = 'src' "
                    "AND schema_name = 'public' AND table_name = 'orders' "
                    "AND retired_at IS NOT NULL"
                ).format(sql.Identifier(schema))
            ).fetchall()
        ]
    (stamp,) = stamps
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)


def _since(stamp: datetime) -> float:
    """Seconds from ``stamp`` to now, on the wall clock the server stamps with (same host)."""
    return (datetime.now(UTC) - stamp).total_seconds()


def _wait(
    condition,
    *,
    seconds: float,
    what: str,
    watching: tuple,
    engine: "_SourceAndEngine | None" = None,
) -> None:
    """Wait for ``condition``; a timeout says what each server in ``watching`` was doing, and with
    ``engine``, what the replica holds and every statement the engine ran on it."""
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "\n".join(
            [
                f"timed out waiting for {what}",
                *(_what_it_was_doing(srv) for srv in watching),
                *(_what_the_engine_did(engine) if engine is not None else []),
            ]
        )
        time.sleep(0.25)


def _what_the_engine_did(pg: "_SourceAndEngine") -> list[str]:
    """The replica's row count and the engine's statements on the replica or the source's foreign
    schema, in order: what became of a build its record calls complete."""
    done = subprocess.run(
        ["docker", "logs", pg._engine], check=True, capture_output=True, text=True
    )
    # This module's own polling (_replica_rows: a to_regclass lookup and a COUNT) is left out: it
    # filled the dump, and the build, its index and any drop of the replica fell off its end.
    touched = [
        line
        for line in (done.stdout + done.stderr).splitlines()
        if ("src__public__orders" in line or "fdw_src" in line)
        and "SELECT COUNT(*) FROM" not in line
        and "DETAIL:  parameters: $1 =" not in line
    ]
    return [
        f"--- the engine: replica rows {_replica_rows(pg)!r}",
        f"statements on the replica or fdw_src ({len(touched)}):",
        *touched[-300:],
    ]


#: The tail of a server's stderr a timeout shows.
_STDERR_TAIL_LINES = 200


def _what_it_was_doing(srv) -> str:
    """A server's build records (or why they could not be read) and the tail of its stderr: what
    a timeout needs to name its cause."""
    try:
        records = repr(_builds(srv))
    except Exception as unread:  # noqa: BLE001 -- the server may be the reason; say what the read said
        records = f"unreadable: {type(unread).__name__}: {unread}"
    stderr = srv.dump_stderr_debug().splitlines()[-_STDERR_TAIL_LINES:]
    return "\n".join(
        [
            f"--- {srv.org_id} on {srv.base_url}",
            f"replica builds: {records}",
            f"stderr (last {len(stderr)} lines):",
            *stderr,
        ]
    )


def _builds(srv) -> dict:
    return _admin(
        srv,
        "{ replicaBuilds { builds { sourceId schemaName tableName state requestedReason method "
        "loadKind rowsCopied completedAt lastError } convergenceError } }",
    )["replicaBuilds"]


def _builds_of_orders(pg: _SourceAndEngine) -> list[str]:
    """Statements the ENGINE ran that copy ``orders`` from the source into a replica: one per build.

    The source's own log cannot count builds: every server that attaches the source ANALYZEs its
    foreign table, and postgres_fdw samples a small table with a full read of it; and the build's
    read reaches the source as a multi-line extended-protocol statement."""
    done = subprocess.run(
        ["docker", "logs", pg._engine], check=True, capture_output=True, text=True
    )
    return [
        line
        for line in (done.stdout + done.stderr).splitlines()
        if f'INSERT INTO "org_{_NAME}_replicas".' in line and 'FROM "fdw_src"."orders"' in line
    ]


def test_a_declared_replica_is_built_retired_and_dropped_with_no_read(databases):
    pg = databases
    with tempfile.TemporaryDirectory() as workdir:
        srv = _server(pg, workdir)
        try:
            srv.start()
            _register(srv, pg)
            assert _replica_rows(pg) in (None, 0)  # declared live: nothing is copied

            # Declared replicated. No statement reads the table, nothing asks for a build.
            _mutate(srv, 'updateSourceReplicate(sourceId: "src", replicate: 0)')
            _wait(
                lambda: _replica_rows(pg) == len(_ROWS),
                seconds=60,
                what="the replica",
                watching=(srv,),
            )
            _wait(
                lambda: _builds(srv)["builds"] and _builds(srv)["builds"][0]["state"] == "idle",
                seconds=30,
                what="the build's completion on the record",
                watching=(srv,),
            )
            shown = _builds(srv)
            (build,) = shown["builds"]
            assert (build["sourceId"], build["schemaName"], build["tableName"]) == (
                "src",
                "public",
                "orders",
            )
            assert build["method"] == "engine_statement" and build["loadKind"] == "bulk_stream"
            assert build["rowsCopied"] == len(_ROWS) and build["completedAt"]
            assert build["lastError"] is None and shown["convergenceError"] is None

            # No longer declared: retired first, standing through the grace, then dropped.
            # The grace runs from the retirement the record holds (REQ-1915), which the setting's
            # own model rebuild may stamp before the mutation answers.
            _mutate(srv, 'updateSourceReplicate(sourceId: "src", replicate: -1)')
            _wait(
                lambda: _builds(srv)["builds"] and _builds(srv)["builds"][0]["state"] == "retired",
                seconds=30,
                what="the replica being retired",
                watching=(srv,),
            )
            retired = _retired_at(pg)
            standing = _replica_rows(pg)
            # Read before the clock is: a read the clock still places inside the grace was one.
            if _since(retired) < _GRACE_S:
                assert standing == len(_ROWS)  # it stands while nodes may still route to it
            _wait(
                lambda: _replica_rows(pg) is None,
                seconds=60,
                what="the replica's drop",
                watching=(srv,),
            )
            assert _since(retired) >= _GRACE_S
            _wait(
                lambda: _builds(srv)["builds"] == [],
                seconds=30,
                what="the record's removal",
                watching=(srv,),
            )

            # Declared again: built again.
            _mutate(srv, 'updateSourceReplicate(sourceId: "src", replicate: 0)')
            _wait(
                lambda: _replica_rows(pg) == len(_ROWS),
                seconds=60,
                what="the rebuilt replica",
                watching=(srv,),
            )

            # The table is deleted: its replica goes the same way.
            (table,) = [
                t
                for t in _admin(srv, "{ tables { id tableName } }")["tables"]
                if t["tableName"] == "orders"
            ]
            _mutate(srv, f"deleteTable(id: {table['id']})")
            _wait(
                lambda: _replica_rows(pg) is None,
                seconds=60,
                what="the deleted table's drop",
                watching=(srv,),
            )
            _wait(
                lambda: _builds(srv)["builds"] == [],
                seconds=30,
                what="the record's removal",
                watching=(srv,),
            )
        finally:
            srv.stop_process()


def test_two_servers_that_see_the_declaration_build_the_replica_once(databases):
    pg = databases
    with tempfile.TemporaryDirectory() as dir_a, tempfile.TemporaryDirectory() as dir_b:
        first, second = _server(pg, dir_a), _server(pg, dir_b)
        try:
            first.start()
            second.start()
            _register(first, pg)
            _mutate(first, 'updateSourceReplicate(sourceId: "src", replicate: 0)')
            _wait(
                lambda: _replica_rows(pg) == len(_ROWS),
                seconds=60,
                what="the replica",
                watching=(first, second),
                engine=pg,
            )
            time.sleep(2 * _RELOAD_S + 2)  # the other server has reloaded and converged too
            (build,) = _builds(second)["builds"]  # it sees the same record
            assert build["state"] == "idle"
            records = {"first": _builds(first), "second": _builds(second)}
        finally:
            first.stop_process()
            second.stop_process()
    builds = _builds_of_orders(pg)
    # A second build says why in its record (requestedReason) and when in the engine's log: both
    # are shown whole, one statement per line.
    assert len(builds) == 1, "\n".join(["builds of orders:", *builds, f"records: {records}"])
