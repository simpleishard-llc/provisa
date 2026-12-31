# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0b8a3e-61f7-4c2a-9e4d-b83f17c6a205
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``GET /health`` reads all it reports from a control-plane database in one statement.

After each round trip the probe waits its turn for the interpreter while another request compiles
a long query, so what it costs is the number of its round trips. These run it against a real
control plane, count what psycopg waits on the server for, and hold every check it reports to what
the plane stores."""

# Requirements: REQ-1900, REQ-1914, REQ-1916, REQ-2291

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from sqlalchemy import event, insert, update
from sqlalchemy.exc import ProgrammingError

from provisa.api import health_report as health_report_mod
from provisa.core import boot_lock, config_stamp, deployment_settings, schema_admin, schema_org
from provisa.core.database import bounded_connection
from provisa.core.environments import org_schema
from provisa.core.platform_admins import SINGLE_PLATFORM_ADMIN
from provisa.security.rights import PLATFORM_ADMIN_ROLE
from tests.deployment_state import DeploymentState
from tests.pg_control_plane import ORG

pytestmark = pytest.mark.unit

_LAUNCH = "launch-1"
_STARTED = datetime(2026, 12, 1, 8, 0, 0, 120000, tzinfo=UTC)
_UNREACHABLE = "postgresql+psycopg://nobody:none@127.0.0.1:1/none"


@pytest.fixture
def launched(monkeypatch):
    monkeypatch.setenv("PROVISA_LAUNCH_ID", _LAUNCH)
    monkeypatch.setenv("PROVISA_WORKERS", "2")


@pytest.fixture
def deployment(control_plane, launched, monkeypatch):
    """A deployment of two ready workers, two nodes and one administrator, both planes in one
    database behind two pools of two connections, as a deployment opens them."""
    now = datetime.now(UTC)
    engines = [control_plane.engine(pool_size=1, max_overflow=1) for _ in range(2)]
    state = DeploymentState(*engines)
    with engines[1].begin() as conn:
        boot_lock._metadata.create_all(conn)
        for launch, pid in ((_LAUNCH, 1), (_LAUNCH, 2), ("another", 3)):
            conn.execute(insert(boot_lock.boot_workers).values(launch_id=launch, host="h", pid=pid))
        for node, started, seen in (
            ("late", _STARTED + timedelta(hours=1), now),
            ("early", _STARTED, now),
            ("gone", _STARTED, now - timedelta(hours=1)),
        ):
            conn.execute(
                insert(schema_admin.cluster_nodes).values(
                    node_id=node, host="h", pid=1, mode="every", started_at=started, last_seen=seen
                )
            )
        conn.execute(
            update(schema_admin.config_stamp)
            .where(schema_admin.config_stamp.c.kind == config_stamp.SETTINGS)
            .values(stamp=41)
        )
    with engines[0].begin() as conn:
        conn.execute(
            insert(
                schema_org.user_role_assignments.to_metadata(
                    schema_org.MetaData(), schema=org_schema(ORG)
                )
            ).values(user_id="ada", role_id=PLATFORM_ADMIN_ROLE, domain_id="*")
        )
    monkeypatch.setattr(deployment_settings, "current_stamp", lambda: 40)
    return state


@pytest.fixture
def waits(monkeypatch):
    """How often psycopg waited on the server: every trip, a BEGIN's, a COMMIT's and the pool's own
    ping included."""
    seen: list[int] = []
    real = psycopg.Connection.wait

    def _counted(gen):
        try:
            ready = next(gen)
        except StopIteration as done:  # nothing was sent: a rollback with no transaction open
            return done.value
        seen.append(1)
        while True:
            try:
                ready = gen.send((yield ready))
            except StopIteration as done:
                return done.value

    monkeypatch.setattr(
        psycopg.Connection, "wait", lambda self, gen, *a, **kw: real(self, _counted(gen), *a, **kw)
    )
    return seen


async def test_the_report_is_one_read_beside_the_pools_own_ping(deployment, waits):
    await health_report_mod.health_report(deployment)  # opens the connection
    waits.clear()

    report = await health_report_mod.health_report(deployment)

    assert report["status"] == "ok"
    assert len(waits) == 2  # the pool's check that its connection lives, and the read


async def test_every_check_is_what_the_control_plane_stores(deployment):
    model = await config_stamp.read(deployment.model_db)

    report = await health_report_mod.health_report(deployment)

    seen = [n.pop("last_seen") for n in report["nodes"]]
    assert all(datetime.fromisoformat(s) > datetime.now(UTC) - timedelta(minutes=1) for s in seen)
    node = {"host": "h", "pid": 1, "mode": "every", "address": None}
    assert report["warnings"][0].pop("message")
    assert report == {
        "status": "ok",
        "dependencies": {"postgres": "ok"},
        "workers": {"ready": 2, "expected": 2},
        "config": {
            "model": {"loaded": 3, "stored": model[config_stamp.MODEL]},
            "org_settings": {"loaded": 4, "stored": model[config_stamp.SETTINGS]},
            "replicas": {"loaded": 5, "stored": model[config_stamp.REPLICA]},
            "settings": {"loaded": 40, "stored": 41},
        },
        "nodes": [
            {**node, "node_id": "early", "started_at": _STARTED.isoformat()},
            {
                **node,
                "node_id": "late",
                "started_at": (_STARTED + timedelta(hours=1)).isoformat(),
            },
        ],
        "warnings": [{"code": SINGLE_PLATFORM_ADMIN}],
    }


async def test_a_bootstrap_claimant_is_a_second_administrator(deployment):
    with deployment.platform_engine.begin() as conn:
        conn.execute(insert(schema_admin.superadmin_bootstrap).values(id=1, user_id="founder"))

    assert (await health_report_mod.health_report(deployment))["warnings"] == []


async def test_a_grant_that_ran_out_and_no_node_are_read_as_none_held(deployment):
    held = schema_org.user_role_assignments
    async with deployment.model_db.acquire() as conn:
        await conn.execute_core(update(held).values(expires_at=_STARTED - timedelta(days=365)))
    async with deployment.platform_state_db.acquire() as conn:
        await conn.execute_core(schema_admin.cluster_nodes.delete())

    report = await health_report_mod.health_report(deployment)

    assert (report["status"], report["nodes"], report["warnings"]) == ("ok", [], [])


async def test_outside_a_launch_the_roll_call_is_not_read(deployment, monkeypatch):
    monkeypatch.delenv("PROVISA_LAUNCH_ID")
    with deployment.platform_engine.begin() as conn:
        boot_lock._metadata.drop_all(conn)  # a process of no launch never laid it out

    report = await health_report_mod.health_report(deployment)

    assert (report["status"], report["workers"]) == ("ok", {"ready": 1, "expected": 1})


async def test_an_exhausted_tenant_pool_is_reported_and_the_platform_still_read(
    deployment, monkeypatch
):
    monkeypatch.setattr(health_report_mod, "_PROBE_WAIT_S", 0.05)
    engine = deployment.tenant_engine
    with bounded_connection(engine), bounded_connection(engine):
        report = await health_report_mod.health_report(deployment)

    assert (report["status"], report["dependencies"]) == ("degraded", {"postgres": "busy"})
    assert report["workers"]["ready"] == 2 and len(report["nodes"]) == 2
    assert report["config"] is None and report["warnings"] is None


async def test_an_exhausted_platform_pool_is_reported_busy(deployment, monkeypatch):
    monkeypatch.setattr(health_report_mod, "_PROBE_WAIT_S", 0.05)
    engine = deployment.platform_engine
    with bounded_connection(engine), bounded_connection(engine):
        report = await health_report_mod.health_report(deployment)

    assert (report["status"], report["dependencies"]) == ("degraded", {"postgres": "busy"})
    assert report["workers"]["ready"] is None and report["nodes"] is None
    assert report["config"] is None and report["warnings"] is None


async def test_a_state_store_in_a_database_of_its_own_is_read_there(deployment, control_plane):
    """A region's state store is another database: one statement each, and its own stamp."""
    from tests.pg_control_plane import _admin

    name = f"{control_plane.name}_state"
    for engine in (deployment.tenant_engine, deployment.platform_engine):
        engine.dispose()  # a database with a connection open cannot be cloned
    _admin(control_plane.pg, f'CREATE DATABASE "{name}" TEMPLATE "{control_plane.name}"')
    apart = control_plane.engine(control_plane.pg.url(name))
    try:
        state = DeploymentState(deployment.tenant_engine, deployment.platform_engine, apart)
        async with state.tenant_db.acquire() as conn:
            await config_stamp.advance(conn, config_stamp.REPLICA)
        sent: list[str] = []
        for engine in (state.tenant_engine, state.platform_engine, apart):
            event.listen(engine, "before_cursor_execute", lambda *a: sent.append(a[2]))
        there = await config_stamp.read(state.tenant_db)
        here = await config_stamp.read(state.model_db)
        sent.clear()

        report = await health_report_mod.health_report(state)

        assert there[config_stamp.REPLICA] == here[config_stamp.REPLICA] + 1
        assert report["status"] == "ok"
        assert report["config"]["replicas"]["stored"] == there[config_stamp.REPLICA]
        assert report["config"]["model"]["stored"] == here[config_stamp.MODEL]
        assert len(sent) == 2
    finally:
        apart.dispose()
        _admin(control_plane.pg, f'DROP DATABASE "{name}" WITH (FORCE)')


async def test_a_state_store_that_is_down_is_the_report(deployment, control_plane):
    state = DeploymentState(
        deployment.tenant_engine, deployment.platform_engine, control_plane.engine(_UNREACHABLE)
    )

    report = await health_report_mod.health_report(state)

    assert (report["status"], report["dependencies"]) == ("degraded", {"postgres": "unavailable"})
    assert report["workers"]["ready"] == 2 and len(report["nodes"]) == 2
    assert report["config"] is None and report["warnings"] is None


async def test_a_control_plane_missing_a_table_is_an_error_not_an_unreachable_one(deployment):
    with deployment.platform_engine.begin() as conn:
        schema_admin.cluster_nodes.drop(conn)

    with pytest.raises(ProgrammingError):
        await health_report_mod.health_report(deployment)
