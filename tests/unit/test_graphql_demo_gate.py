# Copyright (c) 2026 Kenneth Stott
# Canary: f514d5df-ca96-4b9c-9c85-7acf645522f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An optional integration's ENABLED switch must be able to say no.

The class of defect: a feature is gated on "is any of its config present?" while the deployment
template always supplies that config with a default. The gate is then permanently open and the
explicit off switch is dead. graphql-demo did exactly this — docker-compose.app.yml:33 always
injects ``GRAPHQL_DEMO_URL``, so ``GRAPHQL_DEMO_ENABLED=false`` never disabled anything and every
deploy without a graphql-demo container tried to introspect ``graphql-demo:4000`` at boot.

So these tests vary ONLY the switch while holding the URL set, which is the state every real
deployment is in, and is the state the old gate could not distinguish from "on".
"""

from __future__ import annotations

import concurrent.futures
import logging
import re
from pathlib import Path

import pytest

from provisa.api import app_startup

_URL = "http://graphql-demo:4000/graphql"


@pytest.fixture(autouse=True)
def _own_ready_after(monkeypatch):
    """REQ-1900: each test's registration futures are its own, never left for another test's
    readiness to wait on."""
    monkeypatch.setattr(app_startup, "_READY_AFTER", [])


def _done() -> concurrent.futures.Future[None]:
    """What spawn_background returns, for work that has ended."""
    future: concurrent.futures.Future[None] = concurrent.futures.Future()
    future.set_result(None)
    return future


@pytest.fixture
def registrations(monkeypatch):
    """Records the registration coroutines the gate would have scheduled, without running one.

    REQ-1882: the registration is detached onto a background worker (spawn_background)."""
    scheduled: list[str] = []

    def _fake_spawn(coro, *a, **kw):
        scheduled.append(getattr(coro, "__name__", repr(coro)))
        coro.close()  # never let the real introspection run
        return _done()

    monkeypatch.setattr(app_startup, "spawn_background", _fake_spawn)
    return scheduled


async def _run(monkeypatch, enabled: str | None, url: str | None = _URL):
    for name, value in (("GRAPHQL_DEMO_ENABLED", enabled), ("GRAPHQL_DEMO_URL", url)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    await app_startup._auto_register_graphql_demo(logging.getLogger("test"))


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", ["false", "0", "no", "", None])
async def test_a_set_url_does_not_enable_the_demo(monkeypatch, registrations, enabled):
    # The regression: URL set (as compose always sets it) + switch off must mean OFF. Reaching out
    # to a host that is not in the stack is what produced the boot-time name-resolution error.
    await _run(monkeypatch, enabled)
    assert registrations == [], f"GRAPHQL_DEMO_ENABLED={enabled!r} still scheduled a registration"


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", ["1", "true", "TRUE", "yes"])
async def test_the_switch_still_turns_the_demo_on(monkeypatch, registrations, enabled):
    await _run(monkeypatch, enabled)
    assert len(registrations) == 1


@pytest.mark.asyncio
async def test_the_switch_alone_is_enough_without_a_url(monkeypatch, registrations):
    """URL absent falls back to the compose service name — the URL says WHERE, not WHETHER."""
    await _run(monkeypatch, "true", url=None)
    assert len(registrations) == 1


def test_compose_always_supplies_a_default_url():
    """Pins the deployment fact the gate has to survive: the template gives GRAPHQL_DEMO_URL a
    default, so 'is the URL set?' can never be the switch. If this stops being true the gate is
    still correct — but the reason it must stay ENABLED-only should be re-read."""
    compose = Path(__file__).resolve().parents[2] / "docker-compose.app.yml"
    src = compose.read_text()
    assert re.search(r"GRAPHQL_DEMO_URL:\s*\"\$\{GRAPHQL_DEMO_URL:-", src), (
        "docker-compose.app.yml no longer defaults GRAPHQL_DEMO_URL"
    )
    assert re.search(r"GRAPHQL_DEMO_ENABLED:\s*\"\$\{GRAPHQL_DEMO_ENABLED:-false\}\"", src)


@pytest.mark.asyncio
async def test_the_registration_writes_the_model_inside_one_change(monkeypatch):
    # REQ-1524: the seed runs on a background worker after the boot's change has closed, and every
    # model write must be part of a change, so the worker opens its own around the registration.
    from provisa.api.admin import graphql_remote_router
    from provisa.core import model_change

    seen: list[object] = []

    async def _introspect(*_a, **_kw):
        seen.append(model_change._SCOPE.get())
        raise RuntimeError("stop after recording the scope")

    monkeypatch.setattr(graphql_remote_router, "_introspect_and_map", _introspect)
    spawned: list = []
    monkeypatch.setattr(
        app_startup, "spawn_background", lambda coro, **_kw: spawned.append(coro) or _done()
    )
    monkeypatch.setenv("GRAPHQL_DEMO_ENABLED", "true")
    await app_startup._auto_register_graphql_demo(logging.getLogger("test"))
    assert len(spawned) == 1
    # Not a refused connection: raised, for the background pool to log with its traceback.
    with pytest.raises(RuntimeError, match="stop after recording the scope"):
        await spawned[0]
    assert len(seen) == 1 and seen[0] is not None, "the registration ran outside a model change"


async def _registration(monkeypatch, url: str):
    spawned: list = []
    monkeypatch.setattr(
        app_startup, "spawn_background", lambda coro, **_kw: spawned.append(coro) or _done()
    )
    monkeypatch.setenv("GRAPHQL_DEMO_ENABLED", "true")
    monkeypatch.setenv("GRAPHQL_DEMO_URL", url)
    await app_startup._auto_register_graphql_demo(logging.getLogger("test.graphql_demo"))
    (coro,) = spawned
    return coro


@pytest.mark.asyncio
async def test_a_refused_graphql_demo_is_one_warning_line_without_a_traceback(monkeypatch, caplog):
    """The demo service down at boot is an outage, said in one line naming the address; a
    traceback is for a failure nobody expects."""
    from provisa.core.port_lease import lease_ports

    from provisa.api.admin import graphql_remote_router
    from provisa.graphql_remote.introspect import introspect_schema

    async def _introspect(_source_id, url, *_a, **_kw):
        await introspect_schema(url)  # the real request: refused by the closed port
        raise AssertionError(f"{url} answered")

    monkeypatch.setattr(graphql_remote_router, "_introspect_and_map", _introspect)
    (port,) = lease_ports(1)  # leased and closed: nothing listens on it
    url = f"http://localhost:{port}/graphql"
    coro = await _registration(monkeypatch, url)
    with caplog.at_level(logging.DEBUG, logger="test.graphql_demo"):
        await coro
    records = [r for r in caplog.records if r.name == "test.graphql_demo"]
    assert len(records) == 1, [r.getMessage() for r in records]
    (record,) = records
    assert record.levelno == logging.WARNING
    assert record.exc_info is None
    assert record.getMessage().startswith(
        f"graphql-demo auto-registration skipped: the connection to POST {url} was refused"
    ), record.getMessage()


@pytest.mark.asyncio
async def test_an_unexpected_registration_failure_is_raised_not_logged_as_an_outage(
    monkeypatch, caplog
):
    from provisa.api.admin import graphql_remote_router

    async def _introspect(*_a, **_kw):
        raise ValueError("Introspection errors: [boom]")

    monkeypatch.setattr(graphql_remote_router, "_introspect_and_map", _introspect)
    coro = await _registration(monkeypatch, _URL)
    with caplog.at_level(logging.DEBUG, logger="test.graphql_demo"):
        with pytest.raises(ValueError, match="Introspection errors"):
            await coro
    assert not [r for r in caplog.records if "skipped" in r.getMessage()]


def test_detached_work_does_not_join_its_spawners_change():
    # A background worker outlives the change it was spawned in, so its context carries none.
    from provisa.core import connection_loop, model_change

    sentinel = object()
    token = model_change._SCOPE.set(sentinel)  # type: ignore[arg-type]
    try:
        ctx = connection_loop._caller_context()
    finally:
        model_change._SCOPE.reset(token)
    assert ctx.run(model_change._SCOPE.get) is None
