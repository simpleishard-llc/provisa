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
