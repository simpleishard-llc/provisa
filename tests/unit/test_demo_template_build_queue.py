# Copyright (c) 2026 Kenneth Stott
# Canary: 484dc390-91b3-4093-bf2e-279938d365fd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The sandbox tier builds its demos' templates a few at a time (REQ-2006).

After a restart the tier built every published demo's template at once; on a 2-vCPU VM the load
reached 76 and visitors' opens were refused as busy. The templates wait in a queue and
``sandbox.template_builds_at_once`` are built together; a demo a visitor opens while it is still
waiting is built next, and the visitor is told it is still being prepared."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from provisa.api.demo_templates import TemplateBuilds
from provisa.core.connection_loop import shutdown_background

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _no_retry_outlives_its_test():
    """A failed template is queued again by itself TEMPLATE_RETRY_DELAY_S (120 s) later, on the
    process's background timer. The retry of a test here fired during a later test of the same
    worker, whose log then held "demo template a could not be prepared" (Unit Tests run
    51705784930, test_source_watch). What a test left due is dropped when it ends."""
    yield
    shutdown_background(timeout=5)


def _demo(name: str, order: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(name=name, order=order)


async def _until_set(event: threading.Event) -> None:
    """Wait for ``event`` from any loop: each template is prepared on a loop of its own."""
    while not event.is_set():
        await asyncio.sleep(0.01)


async def test_no_more_than_the_setting_are_built_at_once_and_an_opened_demo_goes_next():
    queue = TemplateBuilds()
    for name in ("a", "b", "c", "d", "e", "f"):
        queue.add(_demo(name), build=True)
    started: list[str] = []
    running: set[str] = set()
    most = 0
    # Each worker prepares on a thread and loop of its own (TemplateBuilds.run): thread-safe.
    counted = threading.Lock()
    first_two = threading.Event()
    go_on = threading.Event()

    async def _prepare(demo, build):
        nonlocal most
        assert build is True
        with counted:
            started.append(demo.name)
            running.add(demo.name)
            most = max(most, len(running))
            place = len(started)
        if place == 2:
            first_two.set()
        await (_until_set(go_on) if place <= 2 else asyncio.sleep(0.01))
        with counted:
            running.discard(demo.name)

    builds = asyncio.ensure_future(queue.run(2, _prepare))
    await asyncio.wait_for(_until_set(first_two), 5)
    # A visitor opens f while it is still waiting: it is built next.
    assert queue.prefer("f") is True
    assert queue.prefer("a") is False  # already being built: nothing to move
    go_on.set()
    await asyncio.wait_for(builds, 5)
    assert most == 2
    assert started[:2] == ["a", "b"]
    assert started[2] == "f"
    assert sorted(started) == ["a", "b", "c", "d", "e", "f"]


async def test_a_template_whose_build_fails_does_not_stop_the_others():
    queue = TemplateBuilds()
    for name in ("a", "b", "c"):
        queue.add(_demo(name), build=False)
    built: list[str] = []

    async def _prepare(demo, _build):
        if demo.name == "a":
            raise RuntimeError("its source is unreachable")
        built.append(demo.name)

    await asyncio.wait_for(queue.run(1, _prepare), 5)
    assert built == ["b", "c"]


async def test_each_template_says_whether_it_waits_is_built_is_ready_or_failed():
    queue = TemplateBuilds()
    assert queue.state_of("a") == "unknown"  # never queued: the tier has not started its builds
    for name in ("a", "b", "c"):
        queue.add(_demo(name), build=True)
    seen: dict[str, dict[str, str]] = {}
    release = threading.Event()

    async def _prepare(demo, _build):
        seen[demo.name] = {n: queue.state_of(n) for n in ("a", "b", "c")}
        if demo.name == "a":
            await _until_set(release)
        if demo.name == "b":
            return False  # its replicas failed to land
        if demo.name == "c":
            raise RuntimeError("its source is unreachable")
        return True

    builds = asyncio.ensure_future(queue.run(1, _prepare))
    await asyncio.sleep(0.05)
    assert seen["a"] == {"a": "building", "b": "queued", "c": "queued"}
    release.set()
    await asyncio.wait_for(builds, 5)
    assert {n: queue.state_of(n) for n in ("a", "b", "c")} == {
        "a": "ready",
        "b": "failed",
        "c": "failed",
    }


async def test_a_template_queued_after_the_workers_stopped_is_built_by_new_ones():
    """REQ-2049: workers stop when nothing waits; a template queued later claims new ones, and
    one queued while some work is taken by them."""
    queue = TemplateBuilds()
    built: list[str] = []

    async def _prepare(demo, _build):
        built.append(demo.name)
        return True

    queue.add(_demo("a"), build=True)
    assert queue.claim() is True
    assert queue.claim() is False  # claimed, starting: not claimed again
    await asyncio.wait_for(queue.run(2, _prepare), 5)
    queue.add(_demo("b"), build=True)
    assert queue.claim() is True  # the workers stopped: new ones are started
    await asyncio.wait_for(queue.run(2, _prepare), 5)
    assert built == ["a", "b"]
    assert queue.state_of("b") == "ready"


async def _order_built(queue: TemplateBuilds) -> list[str]:
    built: list[str] = []

    async def _prepare(demo, _build):
        built.append(demo.name)
        return True

    await asyncio.wait_for(queue.run(1, _prepare), 5)
    return built


async def test_the_default_demo_is_prepared_first_though_queued_last():
    """cloud-dev 2026-11-29: Start here (order: 1) was queued behind about 30 other demos whose
    stores came up first, and waited over 30 minutes."""
    queue = TemplateBuilds()
    for name in ("churn", "cloudpolicy", "files"):
        queue.add(_demo(name), build=True)
    queue.add(_demo("starthere", order=1), build=True)
    queue.add(_demo("weblogs"), build=True)
    assert await _order_built(queue) == ["starthere", "churn", "cloudpolicy", "files", "weblogs"]


async def test_a_requested_demo_goes_ahead_of_the_unrequested_behind_the_default():
    queue = TemplateBuilds()
    for name in ("a", "b", "c"):
        queue.add(_demo(name), build=True)
    queue.add(_demo("starthere", order=1), build=True)
    assert queue.prefer("c") is True
    assert queue.prefer("b") is True
    assert queue.prefer("c") is True  # asked again: keeps its place among the asked
    # Asked for before its stores were up: queued later, it goes where it was asked.
    assert queue.prefer("d") is False
    queue.add(_demo("d"), build=True)
    queue.add(_demo("e"), build=True)
    assert await _order_built(queue) == ["starthere", "c", "b", "d", "a", "e"]


async def test_a_failing_template_goes_to_the_back_with_its_failure_kept():
    """A template that failed and is queued again (an open asks for it) does not go ahead of
    the others, asked for or not, and says it failed until it is taken again."""
    queue = TemplateBuilds()
    queue.add(_demo("cloudpolicy"), build=True)
    queue.add(_demo("a"), build=True)
    attempts: list[str] = []

    async def _prepare(demo, _build):
        attempts.append(demo.name)
        return demo.name != "cloudpolicy"

    await asyncio.wait_for(queue.run(1, _prepare), 5)
    assert queue.state_of("cloudpolicy") == "failed"
    queue.add(_demo("b"), build=True)
    queue.add(_demo("cloudpolicy"), build=True)  # an open asks for it again
    queue.add(_demo("c"), build=True)
    assert queue.prefer("cloudpolicy") is True  # asked for: stays at the back
    assert queue.state_of("cloudpolicy") == "failed"
    queue.add(_demo("cloudpolicy"), build=True)  # asked again: not queued twice
    assert queue.waits("cloudpolicy") is True
    attempts.clear()
    await asyncio.wait_for(queue.run(1, _prepare), 5)
    assert attempts == ["b", "c", "cloudpolicy"]
    assert queue.state_of("cloudpolicy") == "failed"
    assert queue.waits("cloudpolicy") is False


def test_start_here_is_the_published_demo_with_the_lowest_order(monkeypatch):
    """The default demo is told by its demo.yaml's order, as the live demos page lists it first."""
    from pathlib import Path

    from provisa.api import demo_templates

    named = Path(__file__).resolve().parents[2] / "demo" / "named"
    monkeypatch.setattr(demo_templates, "bundled_demos", lambda: ())
    monkeypatch.setattr(demo_templates, "named_demos_dir", lambda: named)
    ordered = sorted(
        (demo for demo in demo_templates.published_demos().values() if demo.order is not None),
        key=lambda demo: demo.order,
    )
    assert ordered[0].name == "starthere"
    assert ordered[0].order == 1


def test_an_order_that_is_not_a_positive_integer_is_refused(monkeypatch, tmp_path):
    from provisa.api import demo_templates

    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "demo.yaml").write_text("title: X\npublished: true\norder: first\n")
    monkeypatch.setattr(demo_templates, "bundled_demos", lambda: ())
    monkeypatch.setattr(demo_templates, "named_demos_dir", lambda: tmp_path)
    with pytest.raises(ValueError, match="order must be a positive integer"):
        demo_templates.published_demos()


async def _until(check, within_s: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + within_s
    while not check():
        assert asyncio.get_running_loop().time() < deadline, "not reached in time"
        await asyncio.sleep(0.01)


async def test_a_failed_template_is_queued_again_by_itself_after_the_delay(monkeypatch):
    """REQ-2006 (amended 2026-11-30): cloud-dev's streaming template failed once while the demo
    stores' Kafka was still starting, and nothing prepared it again until a restart. A failed
    template goes back on the queue by itself after the stated delay, and is ready once its
    preparation succeeds."""
    from provisa.api import demo_templates

    monkeypatch.setattr(demo_templates, "TEMPLATE_RETRY_DELAY_S", 0.05)
    queue = TemplateBuilds()
    queue.add(_demo("streaming"), build=True)
    attempts: list[float] = []

    async def _prepare(demo, _build):
        attempts.append(asyncio.get_running_loop().time())
        if len(attempts) == 1:
            raise ConnectionError("Unable to bootstrap from provisa-demo-stores-kafka-1:29092")
        return True

    await asyncio.wait_for(queue.run(1, _prepare), 5)
    assert queue.state_of("streaming") == "failed"
    await _until(lambda: queue.state_of("streaming") == "ready")
    assert len(attempts) == 2
    assert attempts[1] - attempts[0] >= 0.05


async def test_a_template_that_keeps_failing_is_retried_at_most_the_bound(monkeypatch, caplog):
    from provisa.api import demo_templates

    monkeypatch.setattr(demo_templates, "TEMPLATE_RETRY_DELAY_S", 0.01)
    queue = TemplateBuilds()
    queue.add(_demo("streaming"), build=True)
    attempts: list[str] = []

    async def _prepare(demo, _build):
        attempts.append(demo.name)
        return False

    caplog.set_level("INFO", logger="provisa.api.demo_templates")
    await asyncio.wait_for(queue.run(1, _prepare), 5)
    await _until(lambda: len(attempts) == 1 + demo_templates.TEMPLATE_RETRIES)
    await asyncio.sleep(0.1)
    assert len(attempts) == 1 + demo_templates.TEMPLATE_RETRIES
    assert queue.state_of("streaming") == "failed"
    assert queue.waits("streaming") is False
    retried = [r for r in caplog.records if "queued again by itself (" in r.getMessage()]
    assert len(retried) == demo_templates.TEMPLATE_RETRIES
    assert any("not queued again" in r.getMessage() for r in caplog.records)


def test_a_failed_templates_retry_runs_when_the_loop_it_failed_on_has_stopped(monkeypatch):
    """The queue runs on a connection loop (spawn_background), which runs only while its work
    does: a retry timed on that loop fired only when the next piece of work ran there, and that
    work's end cancelled the retry it started as a task left behind. On cloud-dev (2026-11-30)
    retail's template was left taken and never prepared, and every open waited on it
    (sandbox.demo_not_ready). The retry runs as background work of its own."""
    import time

    from provisa.api import demo_templates

    monkeypatch.setattr(demo_templates, "TEMPLATE_RETRY_DELAY_S", 0.05)
    queue = TemplateBuilds()
    queue.add(_demo("retail"), build=True)
    attempts: list[str] = []

    async def _prepare(demo, _build):
        attempts.append(demo.name)
        return len(attempts) > 1

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(queue.run(1, _prepare))
    finally:
        loop.close()
    assert queue.state_of("retail") == "failed"
    deadline = time.monotonic() + 5
    while queue.state_of("retail") != "ready":
        assert time.monotonic() < deadline, f"not prepared again: {queue.state_of('retail')}"
        time.sleep(0.01)
    assert attempts == ["retail", "retail"]
