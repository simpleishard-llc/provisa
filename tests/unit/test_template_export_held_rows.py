# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6c1e2a-8d4b-4a7e-9b52-1c0e7d9a4f36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo template is exported with the rows its stopped store holds as its readiness record
(REQ-2006).

A template's runtime keeps writing its store after it is recorded ready, until the preparing tier
stops: a live topic lands on, a replica the template does not wait for is built. Exported with the
counts taken at ready, the demo image's tier found every such store not holding the rows recorded
and refused the demo (Docker Image run 47706190648: 19 of 30 templates). The export records what
the stopped store holds, so the importing tier's check (demo_templates.warm_ready) reads the
store it was given against the record that describes it. A demo image's tier that refuses a
template refuses it for good, and the open stage stops at that refusal by name."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio

import duckdb
import httpx
import pytest
from sqlalchemy import insert, select

from provisa.api import demo_template_prepare
from provisa.api.demo_replicas import store_counts_at
from provisa.api.demo_template_prepare import PrepareError, record_held
from provisa.core.database import Database
from provisa.core.env_store import ensure_prod
from provisa.core.environments import org_schema
from provisa.core.org_provisioning import provision_org
from provisa.core.schema_admin import demo_template_readiness, orgs
from provisa.core.template_export import export_template, import_template
from provisa.federation.replica_address import MVS_SUFFIX, REPLICAS_SUFFIX
from tests.pg_control_plane import SCHEMA_SQL, clone

pytestmark = pytest.mark.unit

ORG = "sbxtplheld"
VERSION = "held-1-abc@0.1.0@ddl"


def _run(coro):
    return asyncio.run(coro)


def _planes(plane):
    return plane.platform, Database(plane.engine(), name="tenant")


@pytest.fixture
def second_plane(embedded_postgres, control_plane_template):
    plane = clone(embedded_postgres, control_plane_template)
    yield plane
    plane.close()


async def _recorded_at_ready(platform: Database, tenant: Database) -> None:
    """A template recorded ready with 3 replica rows and no view."""
    async with platform.acquire() as conn:
        await conn.execute_core(
            insert(orgs).values(
                id=ORG,
                name="Demo template: held",
                created_by=None,
                provisioning_state="ready",
                seeded_demo=True,
            )
        )
        await conn.execute_core(
            insert(demo_template_readiness).values(
                template_org=ORG, version=VERSION, replicas={"orders": 3}, views={}
            )
        )
    await ensure_prod(platform, ORG, None)
    await provision_org(tenant, SCHEMA_SQL, org_id=ORG)


def _store_written_after_ready(folder) -> None:
    """The template's store as its tier stopped: its live replica landed on past the 3 rows
    recorded at ready, and a view built after it."""
    folder.mkdir(parents=True)
    store = duckdb.connect(str(folder / "materialize.duckdb"))
    try:
        replicas = org_schema(ORG, None, REPLICAS_SUFFIX)
        views = org_schema(ORG, None, MVS_SUFFIX)
        store.execute(f'CREATE SCHEMA "{replicas}"')
        store.execute(f'CREATE TABLE "{replicas}".orders AS SELECT * FROM range(7) t(id)')
        store.execute(f'CREATE SCHEMA "{views}"')
        store.execute(f'CREATE TABLE "{views}".daily AS SELECT * FROM range(2) t(id)')
    finally:
        store.close()


async def _record(platform: Database):
    async with platform.acquire() as conn:
        return (
            await conn.execute_core(
                select(
                    demo_template_readiness.c.version,
                    demo_template_readiness.c.replicas,
                    demo_template_readiness.c.views,
                ).where(demo_template_readiness.c.template_org == ORG)
            )
        ).one()


def test_the_export_carries_the_rows_its_stopped_store_holds(control_plane, second_plane, tmp_path):
    platform, tenant = _planes(control_plane)
    folder = tmp_path / "built" / ORG
    _run(_recorded_at_ready(platform, tenant))
    _store_written_after_ready(folder)
    held = {"replicas": {"orders": 7}, "views": {"daily": 2}}

    assert _run(record_held(platform, ORG, folder)) == held
    record = _run(_record(platform))
    assert record.version == VERSION
    assert {"replicas": record.replicas, "views": record.views} == held

    out = tmp_path / "export" / "held"
    _run(export_template(platform, tenant, ORG, folder, out))
    to_platform, to_tenant = _planes(second_plane)
    target = tmp_path / "tier" / ORG
    _run(import_template(to_platform, to_tenant, ORG, out, target, version=VERSION))

    # The importing tier's store holds exactly the rows its imported record says.
    imported = _run(_record(to_platform))
    assert {"replicas": imported.replicas, "views": imported.views} == held
    assert store_counts_at(str(target / "materialize.duckdb"), ORG) == held


def test_a_template_never_recorded_ready_is_refused_by_name(control_plane, tmp_path):
    platform, _tenant = _planes(control_plane)
    folder = tmp_path / "built" / ORG
    _store_written_after_ready(folder)
    with pytest.raises(PrepareError, match=f"template {ORG} was never recorded ready"):
        _run(record_held(platform, ORG, folder))


def test_a_template_the_image_tier_did_not_import_ends_the_wait_by_name(monkeypatch):
    def _status(url, timeout):
        return httpx.Response(
            503,
            json={"code": "sandbox.demo_not_prepared", "detail": "The held demo is not prepared"},
        )

    monkeypatch.setattr(demo_template_prepare.httpx, "get", _status)
    states = demo_template_prepare._states("http://tier", ["held"])
    assert states["held"].startswith("failed: sandbox.demo_not_prepared")


def test_a_store_not_holding_its_record_names_each_table_that_differs():
    from provisa.api.demo_templates import store_drift

    recorded = {"replicas": {"orders": 3, "gone": 1}, "views": {}}
    held = {"replicas": {"orders": 7}, "views": {"daily": 2}}
    assert store_drift(recorded, held) == [
        "replicas.gone: recorded 1, held none",
        "replicas.orders: recorded 3, held 7",
        "views.daily: recorded none, held 2",
    ]
    assert store_drift(held, held) == []
