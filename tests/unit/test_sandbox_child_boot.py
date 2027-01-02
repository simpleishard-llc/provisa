# Copyright (c) 2026 Kenneth Stott
# Canary: 5e81c3a7-9d24-4b6f-a0c8-2f7e1b94d6a3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 (amended 2026-12-08): a sandbox child runs no deployment boot.

A demo template's or a visitor sandbox's own process (``PROVISA_SANDBOX_ORG``) builds only its own
org. Started as the deployment's other processes start, each child took the deployment-wide boot
lock and, under it, laid out the default org's whole schema, seeded the built-in sources and
rebuilt the org registry view, so every child waited on every other child's boot and a child's
start grew with the number of demos and sandboxes running. The deployment boot runs once for the
tier, at its supervisor's start (test_sandbox_supervisor_boot.py)."""

# Requirements: REQ-2006

from __future__ import annotations

import logging

import pytest

from provisa.core.sandbox_pg_budget import CHILD_POOL_ENV, CHILD_POOL_FLOOR

#: A visitor sandbox's org id, as new_sandbox_org_id mints them.
_SANDBOX = "sbx0123456789ab"


@pytest.fixture
def child(control_plane, tmp_path, monkeypatch):
    """This process as the supervisor starts a sandbox's child, on a control plane the tier's
    deployment boot has laid out (the platform registry and org ``default``), with each step of
    the deployment boot recorded as it is called."""
    from provisa.api import app as app_mod
    from provisa.api import startup_seed
    from provisa.core import boot_lock, deployment_settings

    monkeypatch.setenv("PROVISA_CONFIG", str(tmp_path / "absent.yaml"))
    monkeypatch.setenv("PLATFORM_DATABASE_URL", control_plane.url)
    monkeypatch.setenv("TENANT_DATABASE_URL", control_plane.url)
    monkeypatch.setenv("ORG_ID", "default")
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", _SANDBOX)
    monkeypatch.setenv(CHILD_POOL_ENV, str(CHILD_POOL_FLOOR))
    monkeypatch.delenv("PROVISA_LAUNCH_ID", raising=False)
    monkeypatch.delenv("PROVISA_IDP", raising=False)
    # The process state the boot binds, restored after the test.
    for name in (
        "org_id",
        "tenant_engine",
        "model_db",
        "tenant_db",
        "record_db",
        "admin_db",
        "platform_state_db",
    ):
        monkeypatch.setattr(app_mod.state, name, getattr(app_mod.state, name, None), raising=False)
    monkeypatch.setattr(deployment_settings, "_db", None)
    monkeypatch.setattr(deployment_settings, "_held", None)

    called: list[str] = []

    def _recorded(name, real):
        def call(*args, **kwargs):
            called.append(name)
            return real(*args, **kwargs)

        return call

    monkeypatch.setattr(
        boot_lock,
        "control_plane_boot_lock",
        _recorded("the boot lock", boot_lock.control_plane_boot_lock),
    )
    real_lay_out = startup_seed.lay_out_schema

    async def _lay_out_schema(db, ddl, org_id, *args, **kwargs):
        called.append(f"lay_out_schema({org_id})")
        return await real_lay_out(db, ddl, org_id, *args, **kwargs)

    monkeypatch.setattr(startup_seed, "lay_out_schema", _lay_out_schema)
    monkeypatch.setattr(
        startup_seed,
        "_seed_built_in_sources",
        _recorded("_seed_built_in_sources", startup_seed._seed_built_in_sources),
    )
    monkeypatch.setattr(
        startup_seed,
        "seed_org_registry_view",
        _recorded("seed_org_registry_view", startup_seed.seed_org_registry_view),
    )

    async def _own_org_work(_log) -> None:
        # The child's own org's work (its template, or its demo's embedding models), stood in
        # for: it is the per-org path's (tests of demo_templates), not the deployment boot's.
        called.append("its own org's work")

    monkeypatch.setattr(app_mod, "_seed_sandbox_org", _own_org_work)
    yield app_mod, called
    _close_boot_stores(app_mod)


def _close_boot_stores(app_mod) -> None:
    """Close what the boot opened on the control plane, before the plane is dropped."""
    import asyncio

    from provisa.core import model_change

    state = app_mod.state
    if state.admin_db is not None:
        model_change.detach()
        asyncio.run(state.admin_db.close())
    if state.tenant_engine is not None:
        state.tenant_engine.dispose()


def test_a_sandbox_child_takes_no_boot_lock_and_runs_no_deployment_boot(child):
    """The child's boot builds this process only: no boot lock, no layout of the default org's
    schema, no built-in seed, no rebuild of the org registry view."""
    import asyncio

    from provisa.core.request_context import reset_current_org, set_current_org

    app_mod, called = child
    app_mod.state.org_id = "default"

    from provisa.core.config_loader import load_control_plane
    from provisa.core.config_location import config_path_str

    platform_url = load_control_plane(config_path_str()).resolved_platform_url()

    async def _boot() -> str:
        token = set_current_org("default")
        try:
            return await app_mod._boot(logging.getLogger("test"), None, platform_url)
        finally:
            reset_current_org(token)

    outcome = asyncio.run(_boot())
    assert called == ["its own org's work"], called
    assert outcome == app_mod.BOOT_LEFT_TO_THE_TIER
    # The per-worker half ran: this process is connected to the tier's control plane.
    assert app_mod.state.admin_db is not None


_CONFIG = """
sources: []
domains: []
tables: []
roles:
  - id: clerk
    description: Reads what it is granted
    capabilities: [query_development]
    domain_access: ["*"]
"""


@pytest.fixture
def booted(child, control_plane, tmp_path, monkeypatch):
    """The child booted on a deployment whose configuration file was applied at its start and whose
    org holds the roles the tests name; with every schema build asked for recorded by its org."""
    import asyncio
    import contextlib

    from provisa.core.config_loader import load_control_plane
    from provisa.core.config_location import config_path_str
    from provisa.core.request_context import reset_current_org, set_current_org

    app_mod, _called = child
    config = tmp_path / "config.yaml"
    config.write_text(_CONFIG)
    monkeypatch.setenv("PROVISA_CONFIG", str(config))
    state = app_mod.state
    state.org_id = "default"
    for name in ("config", "raw_config", "seed_config", "hot_manager"):
        monkeypatch.setattr(state, name, getattr(state, name))

    built: list[str] = []

    async def _rebuild(*_args, **_kwargs) -> bool:
        from provisa.core.request_context import require_current_org

        built.append(require_current_org())
        return False

    monkeypatch.setattr(app_mod, "_rebuild_schemas", _rebuild)

    @contextlib.contextmanager
    def bound():
        token = set_current_org("default")
        try:
            yield
        finally:
            reset_current_org(token)

    platform_url = load_control_plane(config_path_str()).resolved_platform_url()
    with bound():
        asyncio.run(app_mod._boot(logging.getLogger("test"), None, platform_url))
    return app_mod, built, bound


def _add_role(model_db, role_id: str) -> None:
    import asyncio

    from sqlalchemy import insert

    from provisa.core.schema_org import roles

    async def _write() -> None:
        async with model_db.acquire() as conn:
            await conn.execute_core(
                insert(roles).values(
                    id=role_id,
                    description="Runs the platform",
                    capabilities=["cross_org"],
                    domain_access=[],
                )
            )

    asyncio.run(_write())


def test_a_sandbox_child_builds_no_schema_of_the_deployments_org(booted):
    """The deployment org's schema is its own processes' to build: a child built it in full at
    every start, 65-76 s of each on the hosted tier, and served nothing from it."""
    _app_mod, built, _bound = booted
    assert built == []


def test_a_sandbox_child_reads_platform_rights_from_the_deployments_roles(booted, control_plane):
    """Who is a platform administrator is still read from the deployment org's stored roles."""
    import asyncio

    app_mod, _built, _bound = booted
    from sqlalchemy import select

    from provisa.core.schema_org import roles

    async def _stored() -> set[str]:
        async with control_plane.org("default").acquire() as conn:
            return {row[0] for row in (await conn.execute_core(select(roles.c.id))).fetchall()}

    stored = asyncio.run(_stored())
    assert stored and set(app_mod.state.platform_roles) == stored
    assert all(
        role["acting_chain"][0] == role_id for role_id, role in app_mod.state.platform_roles.items()
    )


def test_a_role_saved_in_the_deployments_org_reaches_a_running_child(booted, control_plane):
    """The config watcher loads the roles again when that org's model changes, and builds nothing."""
    import asyncio

    from provisa.api import model_reload
    from provisa.core import config_watch

    app_mod, built, bound = booted
    _add_role(control_plane.org("default"), "platform_operator")
    with bound():
        asyncio.run(config_watch.check(model_reload.targets()))
    assert app_mod.state.platform_roles["platform_operator"]["capabilities"] == ["cross_org"]
    assert built == []
