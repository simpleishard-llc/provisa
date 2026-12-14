# Copyright (c) 2026 Kenneth Stott
# Canary: 0b56265e-8414-4e60-9b46-636da5f69c27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 (amended 2026-11-30): under process-per-sandbox the supervisor gives the demos'
templates their turn to prepare in the tier's order -- a demo with an order first, then the ones
visitors asked for, then the rest, then the failed -- ``sandbox.template_builds_at_once`` at a time,
starting each template's process when it has none; a failed template is queued again by itself,
at the back, after the delay, at most the bound."""

# Requirements: REQ-2006

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from provisa.api import demo_templates
from provisa.sandbox_template_order import TemplateOrder, template_org

pytestmark = pytest.mark.unit


def _demo(name: str, order: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(name=name, order=order)


class _Machine:
    """The supervisor's children, and what each template's process says."""

    def __init__(self, demos: list[SimpleNamespace]) -> None:
        self.demos = demos
        self.ports: dict[str, int] = {}
        self.events: list[tuple[str, str]] = []
        #: Each template's process's report, by demo.
        self.reports: dict[str, dict[str, Any]] = {}
        self.unreachable: set[str] = set()
        self.refuse_start: set[str] = set()
        self.now = 0.0

    def _name(self, port: int) -> str:
        org = next(org for org, p in self.ports.items() if p == port)
        return org[len("sbxtpl") :]

    async def start(self, org: str) -> int:
        name = org[len("sbxtpl") :]
        if name in self.refuse_start:
            raise RuntimeError(f"the sandbox process for {org!r} exited before it was ready")
        if org not in self.ports:
            self.ports[org] = 9000 + len(self.events)
            self.events.append(("start", name))
            self.reports[name] = {
                "state": "queued",
                "waiting": True,
                "granted": False,
                "aside": False,
            }
        return self.ports[org]

    async def stop(self, org: str) -> bool:
        self.events.append(("stop", org[len("sbxtpl") :]))
        return self.ports.pop(org, None) is not None

    async def grant(self, port: int) -> dict[str, Any]:
        name = self._name(port)
        self.events.append(("grant", name))
        self.reports[name]["granted"] = True
        return self.reports[name]

    async def report(self, port: int) -> dict[str, Any]:
        name = self._name(port)
        if name in self.unreachable:
            raise httpx.ConnectError("connection refused")
        return dict(self.reports[name])

    def finish(self, name: str, state: str) -> None:
        self.reports[name] = {"state": state, "waiting": False, "granted": False, "aside": False}

    def granted(self) -> list[str]:
        return [name for event, name in self.events if event == "grant"]

    def order(self, at_once: int) -> TemplateOrder:
        return TemplateOrder(
            demos=lambda: self.demos,
            children=lambda: dict(self.ports),
            start=self.start,
            stop=self.stop,
            grant=self.grant,
            report=self.report,
            at_once=at_once,
            clock=lambda: self.now,
        )


async def _pass(order: TemplateOrder) -> None:
    await order.step()
    await order.settle()


async def test_templates_are_given_their_turn_in_rank_order_at_the_configured_concurrency():
    machine = _Machine(
        [
            _demo("churn"),
            _demo("files"),
            _demo("weblogs"),
            _demo("starthere", order=1),
            _demo("intro", order=2),
        ]
    )
    order = machine.order(at_once=2)
    await _pass(order)
    # The demos with an order first, lowest first; two at a time, each process started for it.
    assert machine.events == [
        ("start", "starthere"),
        ("grant", "starthere"),
        ("start", "intro"),
        ("grant", "intro"),
    ]
    assert order.preparing() == {"starthere", "intro"}
    assert order.waiting() == ["churn", "files", "weblogs"]
    # A visitor asks for weblogs while it waits: it goes ahead of the demos not asked for.
    order.prefer("weblogs")
    assert order.waiting() == ["weblogs", "churn", "files"]
    await _pass(order)
    assert order.preparing() == {"starthere", "intro"}  # no place is free yet
    machine.finish("starthere", "ready")
    await _pass(order)
    assert machine.granted()[2:] == ["weblogs"]
    assert order.preparing() == {"intro", "weblogs"}
    machine.finish("intro", "ready")
    machine.finish("weblogs", "ready")
    await _pass(order)
    assert machine.granted()[2:] == ["weblogs", "churn", "files"]
    machine.finish("churn", "ready")
    machine.finish("files", "ready")
    await _pass(order)
    assert order.ready() == {"starthere", "intro", "weblogs", "churn", "files"}
    assert order.preparing() == set() and order.waiting() == []


async def test_a_template_waiting_for_its_turn_has_a_place_in_line_and_an_estimate():
    """REQ-2006: a visitor whose demo's template waits for its turn is told so, with about how
    long until it from how long the turns before it took."""
    machine = _Machine([_demo(name) for name in ("a", "b", "c", "d", "e", "f")])
    order = machine.order(at_once=1)
    await _pass(order)
    assert order.place("a") is None  # it has its turn
    assert order.place("unknown") is None
    assert order.place("b") == {"position": 1, "estimated_seconds": None}
    order.prefer("f")
    assert order.place("f") == {"position": 1, "estimated_seconds": None}
    assert order.place("b") == {"position": 2, "estimated_seconds": None}
    for name, seconds in (("a", 20.0), ("f", 30.0), ("b", 40.0)):
        machine.now += seconds
        machine.finish(name, "ready")
        await _pass(order)
    # c has its turn; d and e wait behind it, each turn an average of the last three.
    assert order.preparing() == {"c"}
    assert order.place("d") == {"position": 1, "estimated_seconds": 30}
    assert order.place("e") == {"position": 2, "estimated_seconds": 60}


async def test_a_template_process_a_visitor_started_waits_for_its_turn():
    """The UI server reaches a demo's template at its own process, so a visitor's request starts
    one before its turn: it prepares nothing until it is given its turn."""
    machine = _Machine([_demo("starthere", order=1), _demo("a"), _demo("b")])
    order = machine.order(at_once=1)
    await _pass(order)
    # A visitor's request for b: the supervisor starts its process and moves it forward.
    order.prefer("b")
    await machine.start(template_org("b"))
    await _pass(order)
    assert machine.granted() == ["starthere"]
    machine.finish("starthere", "ready")
    await _pass(order)
    assert machine.granted() == ["starthere", "b"]
    assert ("start", "b") in machine.events and machine.events.count(("start", "b")) == 1


async def test_a_failed_template_is_queued_again_after_the_delay_at_the_back_in_a_fresh_process(
    caplog,
):
    machine = _Machine([_demo("streaming"), _demo("a"), _demo("b")])
    order = machine.order(at_once=1)
    caplog.set_level(logging.INFO, logger="provisa.sandbox_template_order")
    await _pass(order)
    assert machine.granted() == ["streaming"]
    machine.finish("streaming", "failed")
    await _pass(order)
    assert order.failed() == {"streaming"}
    assert machine.granted() == ["streaming", "a"]
    assert any(
        "streaming failed" in r.getMessage()
        and "queued again in 120 seconds (1 of 5)" in r.getMessage()
        for r in caplog.records
    )
    # Not before the delay.
    machine.now = demo_templates.TEMPLATE_RETRY_DELAY_S - 1
    await _pass(order)
    assert order.waiting() == ["b"]
    machine.now = demo_templates.TEMPLATE_RETRY_DELAY_S
    await _pass(order)
    # Queued again at the back, behind b, which waited before it.
    assert order.waiting() == ["b", "streaming"]
    machine.finish("a", "ready")
    await _pass(order)
    machine.finish("b", "ready")
    await _pass(order)
    # Its turn: a fresh process, which asks for its stores and prepares it from the start.
    assert machine.events[-3:] == [
        ("stop", "streaming"),
        ("start", "streaming"),
        ("grant", "streaming"),
    ]
    machine.finish("streaming", "ready")
    await _pass(order)
    assert order.ready() == {"streaming", "a", "b"}
    assert order.failed() == set()


async def test_a_template_that_keeps_failing_is_queued_again_at_most_the_bound(caplog):
    machine = _Machine([_demo("streaming")])
    order = machine.order(at_once=1)
    caplog.set_level(logging.INFO, logger="provisa.sandbox_template_order")
    for attempt in range(demo_templates.TEMPLATE_RETRIES + 3):
        await _pass(order)
        if "streaming" in order.preparing():
            machine.finish("streaming", "failed")
            await _pass(order)
        machine.now += demo_templates.TEMPLATE_RETRY_DELAY_S
    assert machine.granted().count("streaming") == 1 + demo_templates.TEMPLATE_RETRIES
    assert order.failed() == {"streaming"} and order.waiting() == []
    assert any("not queued again" in r.getMessage() for r in caplog.records)


async def test_a_template_ready_again_has_its_retries_counted_afresh():
    machine = _Machine([_demo("streaming")])
    order = machine.order(at_once=1)
    await _pass(order)
    machine.finish("streaming", "failed")
    await _pass(order)
    machine.now += demo_templates.TEMPLATE_RETRY_DELAY_S
    await _pass(order)
    machine.finish("streaming", "ready")
    await _pass(order)
    assert order.ready() == {"streaming"}
    # A newer version queued in its process (an open) and failed: retried from the first again.
    machine.reports["streaming"] = {
        "state": "queued",
        "waiting": True,
        "granted": False,
        "aside": False,
    }
    await _pass(order)
    machine.finish("streaming", "failed")
    await _pass(order)
    assert order._retried.get("streaming", 0) == 0
    assert "streaming" in order._retry_at


async def test_a_template_that_steps_aside_gives_its_place_to_the_next():
    """A live landing only waits (demo_templates.step_aside): its place goes to the next."""
    machine = _Machine([_demo("provisioning"), _demo("a")])
    order = machine.order(at_once=1)
    await _pass(order)
    machine.reports["provisioning"] = {
        "state": "building",
        "waiting": False,
        "granted": False,
        "aside": True,
    }
    await _pass(order)
    assert machine.granted() == ["provisioning", "a"]
    assert order.preparing() == {"a"}
    machine.finish("provisioning", "ready")
    machine.finish("a", "ready")
    await _pass(order)
    assert order.ready() == {"provisioning", "a"}


async def test_a_process_started_again_is_given_its_turn_again():
    machine = _Machine([_demo("a")])
    order = machine.order(at_once=1)
    await _pass(order)
    # It crashed and its supervisor started it again: a fresh process holds no turn.
    machine.reports["a"] = {"state": "unknown", "waiting": False, "granted": False, "aside": False}
    await _pass(order)
    assert machine.granted() == ["a", "a"]


async def test_a_process_that_does_not_answer_is_asked_again_and_one_left_stopped_failed():
    machine = _Machine([_demo("a")])
    order = machine.order(at_once=1)
    await _pass(order)
    machine.unreachable.add("a")
    await _pass(order)
    assert order.preparing() == {"a"} and order.failed() == set()
    # Its supervisor left it stopped (it kept exiting before it was ready).
    machine.ports.pop(template_org("a"))
    await _pass(order)
    assert order.failed() == {"a"}


async def test_a_template_whose_process_cannot_start_failed_and_is_queued_again():
    machine = _Machine([_demo("a"), _demo("b")])
    machine.refuse_start.add("a")
    order = machine.order(at_once=1)
    await _pass(order)
    await _pass(order)
    assert order.failed() == {"a"}
    assert machine.granted() == ["b"]
    assert "a" in order._retry_at


async def test_a_template_queued_again_in_its_process_takes_its_place_in_the_queue():
    """A visitor's open asks for a failed template, or for a newer version, in its process
    (demo_templates.serve_ready): it waits there for a turn the supervisor gives in order."""
    machine = _Machine([_demo("a"), _demo("b"), _demo("c")])
    order = machine.order(at_once=1)
    await _pass(order)
    machine.finish("a", "failed")
    await _pass(order)
    assert machine.granted() == ["a", "b"]
    machine.reports["a"] = {"state": "failed", "waiting": True, "granted": False, "aside": False}
    await _pass(order)
    # Failed: at the back, behind c.
    assert order.waiting() == ["c", "a"]
    machine.finish("b", "ready")
    await _pass(order)
    machine.finish("c", "ready")
    await _pass(order)
    # Its process is running and has it queued: given its turn, not started afresh.
    assert machine.granted() == ["a", "b", "c", "a"]
    assert ("stop", "a") not in machine.events


async def test_a_demo_published_later_is_queued_behind_the_others():
    machine = _Machine([_demo("a")])
    order = machine.order(at_once=1)
    await _pass(order)
    machine.demos.append(_demo("late"))
    await _pass(order)
    assert order.waiting() == ["late"]
    machine.finish("a", "ready")
    await _pass(order)
    assert machine.granted() == ["a", "late"]


def test_at_least_one_template_is_prepared_at_a_time():
    machine = _Machine([])
    with pytest.raises(ValueError, match="at least one"):
        machine.order(at_once=0)
