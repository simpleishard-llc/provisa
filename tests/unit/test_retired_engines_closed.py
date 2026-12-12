# Copyright (c) 2026 Kenneth Stott
# Canary: 7cc21a9f-06d9-45f4-b563-89a9a2ab21dc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.


"""Every engine a runtime held is closed once the runtime is no longer served (REQ-1316, REQ-2006).

An engine left open keeps its DuckDB instance, and with it the connections of every postgres
database the instance attached, after the process's shutdown. Two paths lost one: the background
work that closes a retired runtime's engine was cancelled, or refused, by the shutdown that started
before it ran; and a build that failed dropped its runtime with the engine it had bound."""

# Requirements: REQ-1316, REQ-2006

from __future__ import annotations

import asyncio
import inspect
import threading
from types import SimpleNamespace

import pytest

from provisa.api.org_runtime import OrgRegistry, OrgRuntime
from provisa.core.connection_loop import (
    DEFAULT_BACKGROUND_WORKERS,
    configure_background_workers,
    reopen_background,
    shutdown_background,
    spawn_background,
)
from provisa.federation.engine import build_engine
from provisa.federation.runtime import EngineRuntime

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def one_background_worker():
    shutdown_background(timeout=5)
    configure_background_workers(1)
    yield
    shutdown_background(timeout=5)
    configure_background_workers(DEFAULT_BACKGROUND_WORKERS)


def _isolated(org_id: str):
    """A runtime on a DuckDB engine of its own, and the DuckDB runtime that engine has open."""
    rt = OrgRuntime(org_id=org_id)
    rt.isolated_engine = True
    rt.federation_engine = EngineRuntime(build_engine("duckdb"), SimpleNamespace())
    return rt, rt.federation_engine.engine.backend._store_runtime()


def _closed_by_shutdown(registry: OrgRegistry) -> None:
    """What the lifespan's shutdown does once its background work has stopped."""
    for retired in registry.retired_engines():
        retired.close()


async def test_a_close_still_queued_at_shutdown_is_made_by_the_shutdown():
    registry = OrgRegistry()
    rt, duck = _isolated("acme")
    registry.set("acme", rt)
    started = threading.Event()

    async def _busy():
        started.set()
        await asyncio.sleep(60)

    spawn_background(_busy(), name="busy")  # holds the one worker: the close queues behind it
    assert await asyncio.to_thread(started.wait, 5)
    registry.invalidate("acme")
    await asyncio.to_thread(shutdown_background, 5, reopen=False)
    assert not duck._closed  # the shutdown cancelled the work that was to close it
    _closed_by_shutdown(registry)
    assert duck._closed
    assert registry.retired_engines() == []


async def test_a_runtime_retired_while_background_work_is_refused_is_closed_by_the_shutdown():
    registry = OrgRegistry()
    rt, duck = _isolated("acme")
    registry.set("acme", rt)
    await asyncio.to_thread(shutdown_background, 5, reopen=False)
    try:
        registry.invalidate("acme")
        assert registry.get("acme") is None
        _closed_by_shutdown(registry)
    finally:
        reopen_background()
    assert duck._closed


async def _until(done) -> None:
    async with asyncio.timeout(5):
        while not done():
            await asyncio.sleep(0.01)


async def test_a_failed_build_closes_the_engine_it_bound():
    registry = OrgRegistry()
    building, duck = _isolated("acme")
    started = registry.begin_build("acme", building)
    registry.end_build(started, built=False)
    await _until(lambda: duck._closed)


async def test_a_failed_build_leaves_an_engine_still_served_open():
    registry = OrgRegistry()
    served, duck = _isolated("acme")
    registry.set("acme", served)
    building = OrgRuntime(org_id="acme")
    building.isolated_engine = True
    building.federation_engine = served.federation_engine
    started = registry.begin_build("acme", building)
    registry.end_build(started, built=False)
    assert registry.retired_engines() == [] and not duck._closed
    served.federation_engine.close()


async def test_the_shared_engine_a_replaced_deployment_runtime_held_is_closed():
    """The deployment org's runtime holds the shared engine without owning it (``isolated_engine``
    is False); built again (its store set), the replacement holds a new one."""
    registry = OrgRegistry()
    before, duck = _isolated("default")
    before.isolated_engine = False
    registry.set("default", before)
    registry.set("default", OrgRuntime(org_id="default"))
    await _until(lambda: duck._closed)


async def test_a_retired_engine_is_closed_as_its_own_runtimes():
    """An engine's close reaches its terminal through the state's routed shims: they resolve the
    retired runtime, never the one registered in its place."""
    registry = OrgRegistry()
    resolved: list = []
    first, second = OrgRuntime(org_id="acme"), OrgRuntime(org_id="acme")
    first.isolated_engine = second.isolated_engine = True
    first.federation_engine = SimpleNamespace(
        close=lambda: resolved.append((registry.get("acme"), first.federation_engine is not None))
    )
    registry.set("acme", first)
    registry.set("acme", second)
    await _until(lambda: resolved)
    assert resolved == [(first, True)]


async def test_a_renamed_org_keeps_its_engine():
    """The boot org takes its configured id with its runtime: the runtime is served on."""
    registry = OrgRegistry()
    rt, duck = _isolated("default")
    registry.set("default", rt)
    registry.rename("default", "acme")
    assert registry.get("acme") is rt and registry.get("default") is None
    assert registry.retired_engines() == [] and not duck._closed
    rt.federation_engine.close()


def test_the_shutdown_closes_retired_engines_once_background_work_has_stopped():
    from provisa.api import app as app_module

    src = inspect.getsource(app_module)
    stopped = src.index("functools.partial(shutdown_background, reopen=False)")
    assert (
        stopped
        < src.index("org_registry.retired_engines()")
        < src.index("reopen_background()", stopped)
    )


def test_coinciding_first_uses_of_the_shared_engine_build_one(monkeypatch):
    from provisa.api import app as app_module

    built: list = []
    both = threading.Barrier(2)

    class _Runtime:
        def __init__(self, engine, _state):
            built.append(engine)
            try:
                both.wait(0.5)  # a second builder, when there is one, builds beside this one
            except threading.BrokenBarrierError:
                pass

    monkeypatch.setattr("provisa.federation.engine.build_engine", object)
    monkeypatch.setattr("provisa.federation.runtime.EngineRuntime", _Runtime)
    state = app_module.AppState()
    users = [
        threading.Thread(target=lambda: state.shared_federation_engine)  # its first use
        for _ in range(2)
    ]
    for user in users:
        user.start()
    for user in users:
        user.join(10)
    assert len(built) == 1


def test_an_orgs_trino_engine_closes_its_own_terminal_alone():
    """The Arrow Flight connections are shared by every org the process serves: one org's engine
    closing leaves them open."""
    closed: list[str] = []
    state = SimpleNamespace(
        engine_conn=SimpleNamespace(close=lambda: closed.append("terminal")),
        flight_client=SimpleNamespace(close=lambda: closed.append("proxy")),
        flight_clients={"pool-1": (1, SimpleNamespace(close=lambda: closed.append("pool-1")))},
    )
    build_engine("trino").backend.close(state)
    assert closed == ["terminal"] and list(state.flight_clients) == ["pool-1"]
