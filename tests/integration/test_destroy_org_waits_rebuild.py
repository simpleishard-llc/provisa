# Copyright (c) 2026 Kenneth Stott
# Canary: d70489a1-5628-49df-a082-262bdc34eea7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An org deleted while its runtime is being rebuilt goes once the rebuild is done (REQ-2006).

One org built by the real ``build_org_runtime`` against a live Postgres, with one PostgreSQL table,
so its rebuild installs a notify trigger: CREATE OR REPLACE FUNCTION in the org's schema, then
CREATE TRIGGER. A rebuild is held at that install while the org is destroyed through
``destroy_org``. Dropped under the running rebuild, DROP SCHEMA org_X CASCADE and the install
deadlocked on the catalog (pg_proc against pg_namespace). Now the drop waits for the rebuild and its
after-answer pass, and the org is gone whole with nothing raised on either side.
"""

# Requirements: REQ-1300, REQ-2006

from __future__ import annotations

import asyncio
import concurrent.futures
import os

import pytest

from provisa.core.request_context import current_org, reset_current_org, set_current_org
from tests import source_login
from tests.helpers import config_write_grants

_CONFIG = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "fixtures", "per_org_triggers_config.yaml")
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_ORG = "dwrgone"
_SRC = "dwr_src"  # the physical schema its table is in
_WAIT_S = 120


def _table() -> dict:
    return {
        "source_id": "trig-pg",
        "domain_id": "trigs",
        "schema": _SRC,
        "table": "marks",
        "columns": [
            {
                "name": "id",
                "data_type": "integer",
                "is_primary_key": True,
                "visible_to": ["trig_writer"],
            },
            {"name": "note", "data_type": "varchar", "visible_to": ["trig_writer"]},
        ],
        "write_grants": config_write_grants(["trig_writer"], ["id", "note"]),  # REQ-2074
    }


async def _drop_all(state) -> None:
    async with state.tenant_db.acquire() as conn:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SRC} CASCADE")
        await conn.execute(f"DROP SCHEMA IF EXISTS org_{_ORG} CASCADE")
        await conn.execute(f"DROP SCHEMA IF EXISTS org_{_ORG}_mv_cache CASCADE")


@pytest.fixture
async def built_org():
    """One org, its table registered and its runtime built, served by the running app."""
    from _pytest.monkeypatch import MonkeyPatch

    from provisa.api.app import _rebuild_schemas, build_org_runtime, create_app, state
    from provisa.core.config_loader import apply_config, parse_config_dict
    from tests.helpers import register_org, unregister_org

    # The boot below seeds the deployment org's runtime with this module's config, and that runtime
    # outlives the app's lifespan: the surfaces it held before are put back at teardown.
    deployment_rt = state._default_runtime()
    held_surfaces = deployment_rt.surfaces
    held_inputs = deployment_rt.role_build_inputs

    mp = MonkeyPatch()
    mp.setenv("PROVISA_CONFIG", _CONFIG)
    mp.setenv("PG_HOST", os.environ.get("PG_HOST", "localhost"))
    mp.setenv("PG_PORT", os.environ.get("PG_PORT", "5432"))
    mp.setenv("PG_PASSWORD", os.environ.get("PG_PASSWORD", "provisa"))
    try:
        app = create_app()
        async with app.router.lifespan_context(app):
            assert state.tenant_db is not None
            await _drop_all(state)
            async with state.tenant_db.acquire() as conn:
                await conn.execute(f"CREATE SCHEMA {_SRC}")
                # REQ-2387: its source signs in as the source login, which this schema is opened to.
                for statement in source_login.grant_statements(_SRC):
                    await conn.execute(statement)
                await conn.execute(
                    f"CREATE TABLE {_SRC}.marks (id integer PRIMARY KEY, note varchar)"
                )
            # An org is created before its runtime is built (REQ-1992 reads its row).
            registered = await register_org(state.admin_db, _ORG)
            rt = await build_org_runtime(_ORG, include_demo=True)
            token = set_current_org(_ORG)
            try:
                assert rt.model_db is not None
                async with rt.model_db.acquire() as conn:
                    await apply_config(
                        parse_config_dict(
                            {"sources": [], "domains": [], "roles": [], "tables": [_table()]}
                        ),
                        conn,
                        state.federation_engine,
                    )
                await _rebuild_schemas(cause="test: the org's table registered")
            finally:
                reset_current_org(token)
            try:
                yield state
            finally:
                # What a failed destroy left behind; nothing when it went whole.
                state.org_registry.invalidate_org(_ORG)
                await _drop_all(state)
                if registered:
                    await unregister_org(state.admin_db, _ORG)
    finally:
        mp.undo()
        deployment_rt.surfaces = held_surfaces
        deployment_rt.role_build_inputs = held_inputs


async def test_an_org_deleted_mid_rebuild_goes_once_the_rebuild_is_done(built_org, monkeypatch):
    from sqlalchemy import select

    from provisa.api import model_reload
    from provisa.api.admin import orgs_router
    from provisa.core import config_stamp, org_provisioning
    from provisa.core.connection_loop import spawn_background
    from provisa.core.schema_admin import orgs
    from provisa.subscriptions import pg_triggers

    state = built_org
    order: list[str] = []
    # Set on one thread's loop and awaited on another's: an asyncio.Event set from another thread
    # leaves its waiter's loop asleep, and the rebuild held its lock until the app shut down.
    at_install: concurrent.futures.Future[None] = concurrent.futures.Future()
    go_on: concurrent.futures.Future[None] = concurrent.futures.Future()

    install = pg_triggers.ensure_pg_notify_triggers

    async def _held_install(conn, tables, source_types):
        # Only this org's rebuild is held, at its notify-trigger install.
        if current_org.get() != _ORG:
            return await install(conn, tables, source_types)
        if not at_install.done():
            at_install.set_result(None)
        await asyncio.wrap_future(go_on)
        installed = await install(conn, tables, source_types)
        order.append("triggers installed")
        return installed

    deprovision = org_provisioning.deprovision_org

    async def _recorded_deprovision(*args, **kwargs):
        order.append("schemas dropped")
        return await deprovision(*args, **kwargs)

    monkeypatch.setattr(pg_triggers, "ensure_pg_notify_triggers", _held_install)
    monkeypatch.setattr(org_provisioning, "deprovision_org", _recorded_deprovision)

    # A change of the org's model, made on another worker: its build stamp moves, and the config
    # watcher's reload of the org rebuilds its runtime. The app's own watcher sees the stamp move too:
    # either reload may be the one held, and the other then waits for its rebuild lock.
    rt = state.org_registry.get(_ORG)
    assert rt is not None and rt.model_db is not None
    async with rt.model_db.acquire() as conn:
        await config_stamp.advance(conn, config_stamp.BUILD)

    # The reload runs as the watcher's does, on a loop of another thread, and its outcome is kept
    # here: a background task's failure is only logged.
    reloaded: concurrent.futures.Future[object] = concurrent.futures.Future()

    async def _reload() -> None:
        try:
            reloaded.set_result(await model_reload.reload_model(rt))
        except BaseException as failure:
            reloaded.set_exception(failure)
            raise

    spawn_background(_reload(), name="test reload of the org")
    rebuilding = asyncio.wrap_future(reloaded)
    await asyncio.wait_for(asyncio.wrap_future(at_install), _WAIT_S)
    destroying = asyncio.create_task(orgs_router.destroy_org(_ORG))
    # Time enough for the destroy to reach the drop, had it not waited for the rebuild.
    await asyncio.sleep(3)
    dropped_under_rebuild = "schemas dropped" in order
    go_on.set_result(None)
    rebuilt, destroyed = await asyncio.wait_for(
        asyncio.gather(rebuilding, destroying, return_exceptions=True), _WAIT_S
    )
    # The reload ran to its end: the org was evicted under it, so it is left to no runtime.
    assert not isinstance(rebuilt, BaseException), f"the reload raised: {rebuilt!r}"
    assert destroyed is None, f"the destroy raised: {destroyed!r}"
    assert not dropped_under_rebuild, f"the org's schemas were dropped under its rebuild: {order}"
    # Every install of its triggers (a reload the app's own watcher began counts too) came first.
    assert "triggers installed" in order and order[-1] == "schemas dropped", order
    assert order.count("schemas dropped") == 1, order

    # The org is gone whole: its row and its schemas.
    async with state.admin_db.acquire() as conn:
        held = (await conn.execute_core(select(orgs.c.id).where(orgs.c.id == _ORG))).fetchone()
    assert held is None
    async with state.tenant_db.acquire() as conn:
        left = await conn.fetch(
            "SELECT nspname FROM pg_namespace WHERE nspname LIKE $1", f"org_{_ORG}%"
        )
    assert [r["nspname"] for r in left] == []
