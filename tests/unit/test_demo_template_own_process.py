# Copyright (c) 2026 Kenneth Stott
# Canary: 526c3930-c4ea-48c5-85a6-2ff3c845d706
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 (amended 2026-11-30): under process-per-sandbox each demo template's process prepares
its own demo only, and only once its supervisor gives it its turn; a failed template is queued
again by the supervisor, not by the process. Without a supervisor one process prepares every
demo, as before."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from provisa.api import demo_templates, sandbox_process
from provisa.api.demo_templates import TemplateBuilds
from provisa.api.errors import ApiError
from provisa.sandbox_supervisor import OPEN_KEY_ENV

pytestmark = pytest.mark.unit

KEY = "the-supervisors-key"


def _demo(name: str, order: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(name=name, order=order, stores_ready=True, template_org=f"sbxtpl{name}")


@pytest.fixture
def demos(monkeypatch):
    published = {name: _demo(name) for name in ("churn", "files", "weblogs")}
    monkeypatch.setattr(demo_templates, "published_demos", lambda: published)
    return published


@pytest.fixture
def queue(monkeypatch):
    """A fresh build queue, its workers' start recorded rather than run."""
    builds = TemplateBuilds()
    monkeypatch.setattr(demo_templates, "template_builds", builds)
    monkeypatch.setattr(demo_templates, "_granted", threading.Event())
    started: list[Any] = []

    class _Task:
        def add_done_callback(self, _callback: Any) -> None:
            pass

    def _spawn(coro, name):
        coro.close()
        started.append(name)
        return _Task()

    monkeypatch.setattr("provisa.core.connection_loop.spawn_background", _spawn)
    monkeypatch.setattr(demo_templates, "_build_tasks", set())
    builds.started = started
    return builds


def _template_process(monkeypatch, demo: str) -> None:
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    monkeypatch.setenv("PROVISA_SANDBOX_SUPERVISOR_URL", "http://supervisor.test:9300")
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", f"sbxtpl{demo}")
    monkeypatch.setenv(OPEN_KEY_ENV, KEY)


def _one_process(monkeypatch) -> None:
    for var in ("PROVISA_SANDBOX_SUPERVISOR_URL", "PROVISA_SANDBOX_ORG"):
        monkeypatch.delenv(var, raising=False)


def test_a_template_process_prepares_its_own_demo_only(monkeypatch, demos):
    _template_process(monkeypatch, "files")
    assert list(demo_templates.own_demos()) == ["files"]


def test_a_visitor_sandbox_process_prepares_no_template(monkeypatch, demos):
    _template_process(monkeypatch, "files")
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", "sbx0123456789ab")
    assert demo_templates.own_demos() == {}


def test_one_process_for_the_tier_prepares_every_demo(monkeypatch, demos):
    _one_process(monkeypatch)
    assert list(demo_templates.own_demos()) == ["churn", "files", "weblogs"]


async def test_the_startup_queues_its_own_demos_template_only(monkeypatch, demos, queue):
    _template_process(monkeypatch, "weblogs")
    queued: list[str] = []

    async def _queue_template(_pool, demo):
        queued.append(demo.name)
        queue.add(demo, build=True)
        return "building"

    monkeypatch.setattr(demo_templates, "_queue_template", _queue_template)
    monkeypatch.setattr(demo_templates, "start_building_ahead", lambda _pool: False)
    monkeypatch.setattr(demo_templates, "_startup_queued", threading.Event())
    outcome = await demo_templates.ensure_demo_templates(object())
    assert outcome == {"weblogs": "building"}
    assert queued == ["weblogs"]
    # Queued, and not built before its supervisor gives it its turn.
    assert queue.state_of("weblogs") == "queued"
    assert queue.started == []


def test_a_template_process_builds_once_given_its_turn(monkeypatch, demos, queue):
    _template_process(monkeypatch, "weblogs")
    queue.add(demos["weblogs"], build=True)
    demo_templates._start_builds()
    assert queue.started == []
    assert demo_templates.preparation_report() == {
        "demo": "weblogs",
        "state": "queued",
        "waiting": True,
        "granted": False,
        "aside": False,
    }
    report = demo_templates.grant_preparation()
    assert queue.started == ["demo-templates"]
    assert report["granted"] is True


def test_a_template_served_as_built_takes_no_turn(monkeypatch, demos, queue):
    _template_process(monkeypatch, "weblogs")
    queue.record("weblogs", True)
    report = demo_templates.grant_preparation()
    assert report == {
        "demo": "weblogs",
        "state": "ready",
        "waiting": False,
        "granted": False,
        "aside": False,
    }
    assert queue.started == []


def test_one_process_for_the_tier_builds_at_once(monkeypatch, demos, queue):
    """No supervisor: unchanged."""
    _one_process(monkeypatch)
    queue.add(demos["weblogs"], build=True)
    demo_templates._start_builds()
    assert queue.started == ["demo-templates"]


async def test_a_turn_is_taken_once(monkeypatch, demos):
    """A template queued again in its process after its turn was taken (an open asks for it)
    waits for the next turn its supervisor gives."""
    _template_process(monkeypatch, "weblogs")
    granted = threading.Event()
    monkeypatch.setattr(demo_templates, "_granted", granted)
    queue = TemplateBuilds()
    queue.add(demos["weblogs"], build=True)
    granted.set()

    async def _prepare(_demo, _build):
        assert granted.is_set() is False  # taken
        return True

    await asyncio.wait_for(queue.run(1, _prepare), 5)
    assert queue.state_of("weblogs") == "ready"
    assert granted.is_set() is False


async def test_a_failed_template_is_queued_again_by_its_supervisor_not_its_process(
    monkeypatch, demos, caplog
):
    _template_process(monkeypatch, "streaming")
    monkeypatch.setattr(demo_templates, "TEMPLATE_RETRY_DELAY_S", 0.01)
    queue = TemplateBuilds()
    queue.add(_demo("streaming"), build=True)
    attempts: list[str] = []

    async def _prepare(demo, _build):
        attempts.append(demo.name)
        raise ConnectionError("Unable to bootstrap from provisa-demo-stores-kafka-1:29092")

    caplog.set_level("INFO", logger="provisa.api.demo_templates")
    await asyncio.wait_for(queue.run(1, _prepare), 5)
    await asyncio.sleep(0.1)
    assert attempts == ["streaming"]
    assert queue.state_of("streaming") == "failed"
    assert queue.waits("streaming") is False
    assert any("its supervisor queues it again" in r.getMessage() for r in caplog.records)


async def test_one_process_for_the_tier_still_queues_a_failed_template_again(monkeypatch, demos):
    """No supervisor: unchanged (test_demo_template_build_queue covers the bound)."""
    _one_process(monkeypatch)
    monkeypatch.setattr(demo_templates, "TEMPLATE_RETRY_DELAY_S", 0.01)
    queue = TemplateBuilds()
    queue.add(_demo("streaming"), build=True)
    attempts: list[str] = []

    async def _prepare(demo, _build):
        attempts.append(demo.name)
        return len(attempts) > 1

    await asyncio.wait_for(queue.run(1, _prepare), 5)
    deadline = asyncio.get_running_loop().time() + 5
    while queue.state_of("streaming") != "ready":
        assert asyncio.get_running_loop().time() < deadline
        await asyncio.sleep(0.01)
    assert attempts == ["streaming", "streaming"]


async def test_a_template_that_steps_aside_says_so(monkeypatch, demos):
    _template_process(monkeypatch, "provisioning")
    queue = TemplateBuilds()
    monkeypatch.setattr(demo_templates, "template_builds", queue)
    queue.add(_demo("provisioning"), build=True)
    seen: list[dict[str, Any]] = []
    # Prepared on a thread and loop of its own (TemplateBuilds.run): a thread-safe release.
    release = threading.Event()

    async def _prepare(_demo, _build):
        demo_templates.step_aside()
        seen.append(demo_templates.preparation_report())
        while not release.is_set():
            await asyncio.sleep(0.01)
        return True

    runs = asyncio.ensure_future(queue.run(1, _prepare))
    deadline = asyncio.get_running_loop().time() + 5
    while not seen and not runs.done():
        assert asyncio.get_running_loop().time() < deadline, "not reached in time"
        await asyncio.sleep(0.01)
    release.set()
    await asyncio.wait_for(runs, 5)
    assert seen[0]["aside"] is True and seen[0]["state"] == "building"
    assert demo_templates.preparation_report()["aside"] is False


def test_a_template_never_queued_after_its_startup_failed(monkeypatch, demos, queue):
    """Its stores were asked for and never came up (build ahead gave up): said failed, so its
    supervisor queues it again."""
    _template_process(monkeypatch, "weblogs")
    monkeypatch.setattr(demo_templates, "_startup_queued", threading.Event())
    assert demo_templates.preparation_report()["state"] == "unknown"  # still starting
    demo_templates._startup_queued.set()
    monkeypatch.setattr(demo_templates, "building_ahead", lambda: True)
    assert demo_templates.preparation_report()["state"] == "unknown"  # waiting on its stores
    monkeypatch.setattr(demo_templates, "building_ahead", lambda: False)
    assert demo_templates.preparation_report()["state"] == "failed"


def _child_app() -> FastAPI:
    app = FastAPI()
    app.include_router(sandbox_process.router)

    @app.exception_handler(ApiError)
    async def _refused(_request: Any, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            {"detail": exc.detail, "code": exc.code, "params": exc.params},
            status_code=exc.status_code,
        )

    return app


async def test_the_supervisor_asks_and_grants_through_keyed_routes(monkeypatch, demos, queue):
    _template_process(monkeypatch, "weblogs")
    queue.add(demos["weblogs"], build=True)
    transport = httpx.ASGITransport(app=_child_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://child") as client:
        refused = await client.get(sandbox_process.TEMPLATE_PATH)
        assert refused.status_code == 404
        headers = {sandbox_process.KEY_HEADER: KEY}
        asked = await client.get(sandbox_process.TEMPLATE_PATH, headers=headers)
        assert asked.json()["state"] == "queued" and asked.json()["granted"] is False
        granted = await client.post(sandbox_process.PREPARE_PATH, headers=headers)
        assert granted.status_code == 200 and granted.json()["granted"] is True
        assert queue.started == ["demo-templates"]
        # A visitor sandbox's process has no template to prepare.
        monkeypatch.setenv("PROVISA_SANDBOX_ORG", "sbx0123456789ab")
        wrong = await client.post(sandbox_process.PREPARE_PATH, headers=headers)
        assert wrong.status_code == 421
        assert wrong.json()["code"] == "sandbox.wrong_process"
