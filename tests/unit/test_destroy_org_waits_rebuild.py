# Copyright (c) 2026 Kenneth Stott
# Canary: 9e0a17ce-d059-48ff-950d-81b786fd6668
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Destroying an org drops each environment's schemas holding that runtime's rebuild lock, once its
after-answer pass has run (REQ-2006). A config-watcher rebuild running when the org was deleted
installed its notify triggers (CREATE OR REPLACE FUNCTION in the org's schema) while DROP SCHEMA
... CASCADE held the schema, and the two deadlocked."""

# Requirements: REQ-1300, REQ-2006

from __future__ import annotations

import asyncio
import concurrent.futures
from contextlib import asynccontextmanager
from types import SimpleNamespace

from provisa.api.admin import orgs_router
from provisa.core.request_context import (
    reset_current_env,
    reset_current_org,
    set_current_env,
    set_current_org,
)

_ORG = "dgone"


class _Conn:
    async def execute_core(self, stmt):
        return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])


class _Pool:
    @asynccontextmanager
    async def acquire(self):
        yield _Conn()


def _lock_of(env: str | None):
    from provisa.api.app import _rebuild_lock

    org_token = set_current_org(_ORG)
    env_token = set_current_env(env)
    try:
        return _rebuild_lock()
    finally:
        reset_current_env(env_token)
        reset_current_org(org_token)


def _wire(monkeypatch, envs: list[str], order: list[str]) -> None:
    from provisa.api import app
    from provisa.core import env_store, org_provisioning, region_purge
    from provisa.federation import pgwire_replica
    from provisa.scheduler import jobs

    async def _envs(pool, org_id):
        return [{"name": name} for name in envs]

    async def _nothing(*args, **kwargs):
        return None

    async def _deprovision(pool, org_id, *, env="prod", redis_url=None):
        # Where each drop ran: under its runtime's rebuild lock or not.
        order.append(f"deprovision {env} locked={_lock_of(env).locked()}")

    monkeypatch.setattr(orgs_router, "_admin_pool", lambda: _Pool())
    monkeypatch.setattr(orgs_router, "_pool", lambda: _Pool())
    monkeypatch.setattr(orgs_router, "_redis_url", lambda: None)
    monkeypatch.setattr(orgs_router, "_refresh_root_registry_view", _nothing)
    monkeypatch.setattr(env_store, "list_envs", _envs)
    monkeypatch.setattr(region_purge, "purge_org_regions", _nothing)
    monkeypatch.setattr(org_provisioning, "deprovision_org", _deprovision)
    monkeypatch.setattr(jobs, "unschedule_org", lambda scheduler, org_id: None)
    monkeypatch.setattr(
        app.state,
        "org_registry",
        SimpleNamespace(invalidate_org=lambda org_id: order.append("evicted")),
    )
    monkeypatch.setattr(pgwire_replica, "_ENDPOINTS", {})


def test_the_drop_waits_for_a_rebuild_in_flight(monkeypatch):
    """A rebuild holding the org's lock when the delete comes finishes before any schema goes; the
    drop then runs holding the lock itself."""
    order: list[str] = []
    _wire(monkeypatch, ["prod"], order)

    async def _scenario():
        lock = _lock_of(None)
        await lock.acquire()  # the config watcher's rebuild, mid trigger install
        destroying = asyncio.create_task(orgs_router.destroy_org(_ORG))
        for _ in range(20):
            await asyncio.sleep(0)
        order.append("rebuild finished")
        lock.release()
        await destroying

    asyncio.run(_scenario())
    assert order == ["evicted", "rebuild finished", "deprovision prod locked=True"]


def test_each_environment_drops_under_its_own_runtimes_lock(monkeypatch):
    """An environment is its own runtime (REQ-1488) with its own rebuild lock: a rebuild of the
    branch holds back the branch's drop."""
    order: list[str] = []
    _wire(monkeypatch, ["prod", "dev"], order)

    async def _scenario():
        lock = _lock_of("dev")
        await lock.acquire()
        destroying = asyncio.create_task(orgs_router.destroy_org(_ORG))
        for _ in range(20):
            await asyncio.sleep(0)
        order.append("dev rebuild finished")
        lock.release()
        await destroying

    asyncio.run(_scenario())
    assert order == [
        "evicted",
        "dev rebuild finished",
        "deprovision dev locked=True",
        "deprovision prod locked=True",
    ]


def test_the_drop_waits_for_the_after_answer_pass(monkeypatch):
    """The last build's after-answer pass is started if it has not been, and runs to its end
    before the drop: none of its writes meets a dropped schema."""
    from provisa.api import build_after_answer

    order: list[str] = []
    _wire(monkeypatch, ["prod"], order)
    passes: dict[str, concurrent.futures.Future[None]] = {}

    def _start(key: str) -> None:
        order.append(f"pass started {key}")
        passes[key] = concurrent.futures.Future()

    monkeypatch.setattr(build_after_answer, "start", _start)
    monkeypatch.setattr(build_after_answer, "draining", lambda key: passes.get(key))

    async def _scenario():
        destroying = asyncio.create_task(orgs_router.destroy_org(_ORG))
        for _ in range(20):
            await asyncio.sleep(0)
        order.append("pass ended")
        passes[_ORG].set_result(None)
        await destroying

    asyncio.run(_scenario())
    assert order == [
        "evicted",
        f"pass started {_ORG}",
        "pass ended",
        "deprovision prod locked=True",
    ]
