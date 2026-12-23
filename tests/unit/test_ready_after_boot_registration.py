# Copyright (c) 2026 Kenneth Stott
# Canary: a0b024fc-fe2f-42b4-9648-f22faede33d8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1900: the graphql-demo registration is boot work, so /ready waits for it to end.

It runs on a background worker (REQ-1882) and ends with a schema build. Readiness flipped before
it ended: the Linux install smoke on Trino (release 517) read graphql.employees and
default.get_inventory while that build was running, and both failed, though /ready had answered.
"""

# Requirements: REQ-1900

from __future__ import annotations

import asyncio
import concurrent.futures
import gc
import logging

import pytest

from provisa.api import app_startup
from provisa.api.admin import schema as admin_schema_mod
from provisa.api.app import state


class _NoEngine:
    def is_connected(self) -> bool:
        return False


class _Result:
    errors = None


@pytest.fixture
def ready_after(monkeypatch) -> list:
    pending: list = []
    monkeypatch.setattr(app_startup, "_READY_AFTER", pending)
    return pending


@pytest.fixture
def warmup(monkeypatch):
    monkeypatch.setattr(state, "federation_engine", _NoEngine(), raising=False)
    monkeypatch.setattr(state, "is_warm", False, raising=False)

    async def _execute(_query, context_value):
        return _Result()

    monkeypatch.setattr(admin_schema_mod.admin_schema, "execute", _execute)
    gc.unfreeze()
    yield
    gc.unfreeze()


@pytest.mark.asyncio
async def test_the_graphql_demo_registration_is_work_readiness_waits_for(monkeypatch, ready_after):
    registration: concurrent.futures.Future[None] = concurrent.futures.Future()

    def _spawn(coro, **_kw):
        coro.close()
        return registration

    monkeypatch.setattr(app_startup, "spawn_background", _spawn)
    monkeypatch.setenv("GRAPHQL_DEMO_ENABLED", "true")
    await app_startup._auto_register_graphql_demo(logging.getLogger("test"))
    assert ready_after == [registration]


@pytest.mark.asyncio
async def test_the_worker_is_not_ready_until_the_registration_has_ended(warmup, ready_after):
    registration: concurrent.futures.Future[None] = concurrent.futures.Future()
    ready_after.append(registration)
    warming = asyncio.ensure_future(app_startup._warmup_readiness(logging.getLogger("test")))
    for _ in range(20):
        await asyncio.sleep(0)
    assert not warming.done()
    assert not state.is_warm, "/ready answered while the graphql-demo registration was running"

    registration.set_result(None)
    await asyncio.wait_for(warming, timeout=5)
    assert state.is_warm
    assert ready_after == []


@pytest.mark.asyncio
async def test_a_failed_registration_still_ends_the_wait(warmup, ready_after):
    """spawn_background resolves its future when the work ends, failed or not; the failure is
    the log's, so readiness is not held by it."""
    registration: concurrent.futures.Future[None] = concurrent.futures.Future()
    registration.set_result(None)
    ready_after.append(registration)
    await app_startup._warmup_readiness(logging.getLogger("test"))
    assert state.is_warm


@pytest.mark.asyncio
async def test_the_worker_is_not_ready_until_the_boots_after_answer_pass_has_ended(
    warmup, ready_after, monkeypatch
):
    """REQ-2403: the pass's last phase builds every role's surface. It ran from 2.5 s before
    /ready to 3.6 s after it (run 51381828668), beside the first requests, and one of them took
    84.8 ms where a later one took 19.6."""
    from provisa.api import build_after_answer

    boot_pass: concurrent.futures.Future[None] = concurrent.futures.Future()
    draining = {state.org_id: boot_pass}
    monkeypatch.setattr(build_after_answer, "_draining", draining)
    warming = asyncio.ensure_future(app_startup._warmup_readiness(logging.getLogger("test")))
    done, _ = await asyncio.wait({warming}, timeout=1)
    assert not done
    assert not state.is_warm, "/ready answered while the boot was building the roles' surfaces"

    draining.clear()
    boot_pass.set_result(None)
    await asyncio.wait_for(warming, timeout=5)
    assert state.is_warm
