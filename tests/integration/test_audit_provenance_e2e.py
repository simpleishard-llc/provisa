# Copyright (c) 2026 Kenneth Stott
# Canary: 7b3e9d15-2c86-4a40-b9f7-0d5e1c4a8f63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An audit row names what makes its provenance checkable, on a real server: the model stamp
in force and the commit it equals, what was enforced on the statement (row filters with the
names of the session variables they read, masks by kind, row caps, a write's table and columns),
why it took its route and what it read, and how old the rows it was answered with were."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import (
    HTTP_LISTENERS,
    WorkerBoot,
    _config,
    http_listener_env,
)
from tests.helpers import config_write_grants

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLES = ["org_admin", "east_reader"]


@pytest.fixture(scope="module", params=HTTP_LISTENERS)
def server(request):
    base = _config(_PG_HOST, _PG_PORT, "unused")
    orders = base["tables"][0]
    orders["columns"] = [
        {
            "name": "id",
            "data_type": "integer",
            "visible_to": _ROLES,
            "is_primary_key": True,
        },
        {
            "name": "region",
            "data_type": "varchar",
            "visible_to": _ROLES,
            "masks": [
                {"to": ["org_admin"], "mask": None},
                {"mask": {"type": "constant", "value": "***"}},
            ],
        },
    ]
    orders["write_grants"] = config_write_grants(["org_admin"], ["id", "region"])  # REQ-2074
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [orders],
            # org_admin is the reserved administrative role (REQ-1349): not declared.
            "roles": [
                {
                    "id": "east_reader",
                    "description": "Test role.",
                    "capabilities": ["query_development"],
                    "domain_access": ["*"],
                },
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "orders",
                    "role_id": "east_reader",
                    "filter": "id < 100 AND region <> current_setting('provisa.blocked_region')",
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false", **http_listener_env(request.param)},
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        _await_settled_model(boot)
        yield boot
    finally:
        boot.cleanup()


def _post(boot, role: str, path: str, body: dict, headers: dict | None = None) -> dict:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role, **(headers or {})},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return {"status": resp.status, "cache": resp.headers.get("X-Provisa-Cache")}


def _audit_rows(boot, n: int) -> list[dict]:
    """The newest ``n`` audit rows, waiting for the writer (it inserts in batches)."""
    engine = sa.create_engine(boot.url)
    try:
        with engine.connect() as conn:
            schema = conn.execute(
                sa.text(
                    "SELECT table_schema FROM information_schema.tables "
                    "WHERE table_name = 'query_audit_log' AND table_schema LIKE 'org%' LIMIT 1"
                )
            ).scalar_one()
        deadline = time.monotonic() + 60
        while True:
            with engine.connect() as conn:
                rows = [
                    dict(r._mapping)
                    for r in conn.execute(
                        sa.text(
                            f"SELECT role_id, route, model_stamp, model_commit, enforced, "
                            f"route_reason, sources, data_age FROM {schema}.query_audit_log "
                            f"ORDER BY id DESC LIMIT {n}"
                        )
                    )
                ]
            if len(rows) >= n or time.monotonic() > deadline:
                return list(reversed(rows))
            time.sleep(0.5)
    finally:
        engine.dispose()


def _position(boot) -> dict:
    """Where the environment stands and the stamp its model is at now, for a commit not proven."""
    engine = sa.create_engine(boot.url)
    try:
        with engine.connect() as conn:
            tables = conn.execute(
                sa.text(
                    "SELECT table_schema, table_name FROM information_schema.tables "
                    "WHERE table_name IN ('environments', 'config_stamp', 'query_audit_log')"
                )
            ).fetchall()
            said = {}
            for schema, name in tables:
                columns = {
                    "environments": "name, drifted, deployed_sha, deployed_stamp",
                    "config_stamp": "kind, stamp",
                    "query_audit_log": "id, source, model_stamp, model_commit",
                }[name]
                rows = conn.execute(sa.text(f'SELECT {columns} FROM "{schema}".{name}')).fetchall()
                said[f"{schema}.{name}"] = [tuple(row) for row in rows]
            return said
    finally:
        engine.dispose()


def _await_settled_model(boot, timeout: float = 120) -> None:
    """Wait until the worker serves the model the environment stands at. The boot's own model is
    followed by one more change: a detached check records the type the source gives each column of a
    table loaded from a configuration (REQ-2320), commits it, and the worker reloads. A statement
    run on the model in between is not proven to be of the commit the environment then stands at,
    so its row names none."""
    engine = sa.create_engine(boot.url)
    deadline = time.monotonic() + timeout
    try:
        while True:
            with engine.connect() as conn:
                unrecorded = conn.execute(
                    sa.text(
                        "SELECT count(*) FROM org_default.table_columns c "
                        "JOIN org_default.registered_tables t ON t.id = c.table_id "
                        "WHERE t.source_id = 'sales-pg' AND c.listed_type IS NULL"
                    )
                ).scalar_one()
                drifted, committed_at = conn.execute(
                    sa.text("SELECT drifted, deployed_stamp FROM environments WHERE name = 'prod'")
                ).one()
            health = boot.health()
            model = health["config"]["model"] if health is not None else None
            if (
                unrecorded == 0
                and not drifted
                and model is not None
                and model["loaded"] == model["stored"] == committed_at
            ):
                return
            assert time.monotonic() < deadline, (
                f"the model did not settle in {timeout}s: {unrecorded} column type(s) unrecorded, "
                f"worker {model}, {_position(boot)}"
            )
            time.sleep(0.2)
    finally:
        engine.dispose()


def test_a_read_a_cache_hit_and_a_write_record_their_provenance(server):
    _post(
        server,
        "east_reader",
        "/data/sql",
        {"sql": "SELECT id, region FROM sales.orders"},
        {"x-provisa-session-blocked_region": "west"},  # a value: never recorded
    )
    cached = {"sql": "-- @provisa cache=true\nSELECT id FROM sales.orders ORDER BY id"}
    _post(server, "org_admin", "/data/sql", cached)
    hit = _post(server, "org_admin", "/data/sql", cached)
    assert hit["cache"] == "HIT"
    _post(
        server,
        "org_admin",
        "/data/sql",
        {"sql": "INSERT INTO sales.orders (id, region) VALUES (90, 'north')"},
    )

    read, _miss, cache_hit, write = _audit_rows(server, 4)

    assert read["role_id"] == "east_reader"
    assert isinstance(read["model_stamp"], int)
    enforced = read["enforced"]
    ((table_id, row_filter),) = enforced["row_filters"].items()
    assert row_filter["session_variables"] == ["blocked_region"]
    assert "west" not in json.dumps(enforced)  # the session variable's value is not recorded
    assert enforced["masks"] == {table_id: {"region": "constant"}}
    assert enforced["row_cap"] is not None  # east_reader has no full_results
    assert read["route_reason"]
    assert read["sources"] == ["sales-pg"]
    assert read["data_age"] is None  # read live

    # The model the statement ran on is named by its commit: the settled server's model is the one
    # its environment stands at, at the stamp it was built at (_await_settled_model). With the
    # commit, the visible columns are left out of the row (the commit holds them).
    assert read["model_commit"] is not None and len(read["model_commit"]) == 40, str(
        _position(server)
    )
    assert "visible_columns" not in enforced

    assert cache_hit["route"] == "cache"
    assert isinstance(cache_hit["data_age"]["cache_age_seconds"], int)

    assert write["enforced"]["write"] == {
        "table": int(table_id),
        "columns": ["id", "region"],
        "row_filter": False,
    }
    assert "row_cap" not in write["enforced"]


# --- the SQLite control plane ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def sqlite_server():
    import tempfile
    from pathlib import Path

    from tests.integration.isolated_server import IsolatedServer

    store_dir = tempfile.TemporaryDirectory()
    srv = IsolatedServer(
        "audit_provenance_sqlite",
        engine="duckdb",
        config="tests/fixtures/duckdb_sqlite_config.yaml",
        control_plane="own",
        materialize_store_url=f"duckdb:///{Path(store_dir.name) / 'materialize.duckdb'}",
    )
    srv.start(timeout=240)
    try:
        yield srv
    finally:
        srv.stop_process()
        store_dir.cleanup()


def test_the_provenance_columns_land_on_a_sqlite_control_plane(sqlite_server):
    # A DuckDB engine reading a SQLite source; the server's control plane is a PostgreSQL database
    # of its own (control_plane="own", REQ-2014), where the org's audit log is read back.
    req = urllib.request.Request(
        f"{sqlite_server.base_url}/data/sql",
        data=json.dumps({"sql": "SELECT pet_id FROM shelter.inquiries"}).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": "org_admin"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        assert resp.status == 200

    assert sqlite_server.plane is not None
    engine = sqlite_server.plane.engine()
    read = sa.text(
        "SELECT model_stamp, enforced, route_reason, sources, data_age "
        f'FROM "org_{sqlite_server.org_id}".query_audit_log '
        "WHERE role_id = 'org_admin' ORDER BY id DESC LIMIT 1"
    )
    deadline = time.monotonic() + 60
    row = None
    try:
        while row is None and time.monotonic() < deadline:
            with engine.connect() as conn:
                row = conn.execute(read).fetchone()
            if row is None:
                time.sleep(0.5)
    finally:
        engine.dispose()
    assert row is not None, "no audit row landed"
    model_stamp, enforced, route_reason, sources, data_age = row
    assert isinstance(model_stamp, int)
    assert set(enforced) >= {"row_filters", "masks"}
    assert route_reason
    assert sources == ["inquiries-sqlite"]
    assert data_age is None
