# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7d3e52-6c19-4a8f-9e24-3f5a1d8c7b60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A build answers once its model is published; what nobody waits on runs after the answer, in
the build's after-answer pass (REQ-1914, REQ-2129; provisa.api.build_after_answer).

Each build here is a request's: the real entry (``app._rebuild_schemas``) on a connection loop,
the model build stood in for (``model_builds``), so what ran after the answer and for which build
stamp is counted, never timed.
"""

# Requirements: REQ-1914, REQ-2129

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING, cast

import pytest

from provisa.api import rebuild_trace
from provisa.api.org_runtime import OrgRuntime
from provisa.core import config_stamp
from provisa.core.connection_loop import run_on_own_thread

if TYPE_CHECKING:
    from provisa.core.database import Database

_ALL = list(rebuild_trace.AFTER_PHASES)


@pytest.fixture
def stored(monkeypatch) -> dict[str, int]:
    """The stamps the control plane holds, read by each build."""
    held = {config_stamp.MODEL: 9, config_stamp.BUILD: 4}

    async def _read(db):
        del db
        return dict(held)

    monkeypatch.setattr(config_stamp, "read", _read)
    return held


@pytest.fixture
def runtime(monkeypatch, stored):
    from provisa.api.app import AppState

    del stored
    state = AppState()
    state.org_id = "default"
    rt = OrgRuntime(org_id="default")
    rt.model_db = cast("Database", object())  # read only through the stood-in stamp read
    state.org_registry.set("default", rt)
    monkeypatch.setattr("provisa.api.app.state", state)
    return rt


async def _request_build() -> None:
    """A build a request asks for: on a connection loop, as every request runs. It returns when
    the request has its answer."""
    from provisa.api.app import _rebuild_schemas

    await asyncio.wrap_future(
        run_on_own_thread(lambda: _rebuild_schemas(cause="a test"), name="a request's build")
    )


class _Gate:
    """Holds the first pass to reach ``phase`` there until opened; later passes go through."""

    def __init__(self) -> None:
        self._open = threading.Event()
        self.reached = threading.Event()
        self._used = False

    async def __call__(self) -> None:
        if self._used:
            return
        self._used = True
        self.reached.set()
        await asyncio.to_thread(self._open.wait, 30)

    def wait_reached(self) -> None:
        assert self.reached.wait(30), "the pass never reached the gate"

    def open(self) -> None:
        self._open.set()


def _ran_for(ran: list[tuple[str, int]], stamp: int) -> list[str]:
    return [phase for phase, at in ran if at == stamp]


@pytest.mark.usefixtures("runtime")
async def test_the_four_phases_and_the_warm_up_run_after_the_answer_in_order(model_builds):
    gate = _Gate()
    model_builds.after.before[rebuild_trace.DERIVED_WRITES] = gate

    await _request_build()
    await asyncio.to_thread(gate.wait_reached)

    # The request has its answer while the pass is held at its first phase: nothing of it ran.
    (build,) = model_builds.builds
    assert build.after is not None
    assert build.after.outcome == rebuild_trace.PENDING
    assert model_builds.after.ran == []

    gate.open()
    await asyncio.to_thread(model_builds.after.settle)

    assert model_builds.after.ran == [(phase, 4) for phase in _ALL]
    assert _ALL == [
        rebuild_trace.DERIVED_WRITES,
        rebuild_trace.NAMES_TABLE,
        rebuild_trace.ANNOUNCE,
        rebuild_trace.LIFECYCLE,
        rebuild_trace.VIEW_REBUILDS,
        rebuild_trace.WARM_UP,
    ]
    assert build.after.outcome == rebuild_trace.RAN
    assert build.after.phase_names == _ALL
    assert build.after.stamps == {config_stamp.MODEL: 9, config_stamp.BUILD: 4}
    assert build.after.answered_s >= 0
    assert model_builds.passes == [build.after]


@pytest.mark.usefixtures("runtime")
async def test_two_quick_builds_give_one_pass_for_the_newer_stamp(model_builds, stored):
    gate = _Gate()
    model_builds.after.before[rebuild_trace.DERIVED_WRITES] = gate

    await _request_build()  # build 4: its pass is held at its first phase
    await asyncio.to_thread(gate.wait_reached)
    stored[config_stamp.BUILD] = 5
    await _request_build()  # build 5: published while build 4's pass runs
    stored[config_stamp.BUILD] = 6
    await _request_build()  # build 6: published before build 5's pass began
    gate.open()
    await asyncio.to_thread(model_builds.after.settle)

    first, second, third = (b.after for b in model_builds.builds)
    assert first is not None and second is not None and third is not None
    # Build 5's pass never began; build 6's ran every phase, once.
    assert (second.outcome, second.stopped_before, second.phases) == (
        rebuild_trace.SUPERSEDED,
        rebuild_trace.DERIVED_WRITES,
        [],
    )
    assert _ran_for(model_builds.after.ran, 5) == []
    assert (third.outcome, third.phase_names) == (rebuild_trace.RAN, _ALL)
    assert _ran_for(model_builds.after.ran, 6) == _ALL
    # Build 4's pass ended at the phase it was in.
    assert first.outcome == rebuild_trace.SUPERSEDED
    assert _ran_for(model_builds.after.ran, 4) == [rebuild_trace.DERIVED_WRITES]


@pytest.mark.usefixtures("runtime")
async def test_a_superseded_pass_stops_at_its_next_phase_boundary(model_builds, stored):
    gate = _Gate()
    model_builds.after.before[rebuild_trace.NAMES_TABLE] = gate

    await _request_build()  # build 4: its pass is held in the names table
    await asyncio.to_thread(gate.wait_reached)
    stored[config_stamp.BUILD] = 5
    await _request_build()
    gate.open()
    await asyncio.to_thread(model_builds.after.settle)

    first, second = (b.after for b in model_builds.builds)
    assert first is not None and second is not None
    # The phase it was in finished; it stopped before the next one.
    assert first.outcome == rebuild_trace.SUPERSEDED
    assert first.phase_names == [rebuild_trace.DERIVED_WRITES, rebuild_trace.NAMES_TABLE]
    assert first.stopped_before == rebuild_trace.ANNOUNCE
    assert _ran_for(model_builds.after.ran, 4) == [
        rebuild_trace.DERIVED_WRITES,
        rebuild_trace.NAMES_TABLE,
    ]
    assert (second.outcome, _ran_for(model_builds.after.ran, 5)) == (rebuild_trace.RAN, _ALL)


@pytest.mark.usefixtures("runtime")
async def test_a_failing_phase_is_recorded_and_the_next_pass_runs_every_phase(
    model_builds, stored, caplog
):
    failed = []

    async def fails_once() -> None:
        if not failed:
            failed.append(True)
            raise RuntimeError("the catalog would not take the notice")

    model_builds.after.before[rebuild_trace.ANNOUNCE] = fails_once

    await _request_build()
    await asyncio.to_thread(model_builds.after.settle)
    (first,) = (b.after for b in model_builds.builds)
    assert first is not None
    assert first.outcome == rebuild_trace.FAILED
    assert first.failed_in == rebuild_trace.ANNOUNCE
    assert first.error is not None and "the catalog would not take the notice" in first.error
    assert first.phase_names == [
        rebuild_trace.DERIVED_WRITES,
        rebuild_trace.NAMES_TABLE,
        rebuild_trace.ANNOUNCE,
    ]
    assert _ran_for(model_builds.after.ran, 4) == [
        rebuild_trace.DERIVED_WRITES,
        rebuild_trace.NAMES_TABLE,
    ]
    assert any(
        "after-answer pass" in r.getMessage() and "failed in announce" in r.getMessage()
        for r in caplog.records
    )

    # The next build's pass runs every phase again, the ones before the failure among them.
    stored[config_stamp.BUILD] = 5
    await _request_build()
    await asyncio.to_thread(model_builds.after.settle)
    second = model_builds.builds[1].after
    assert second is not None
    assert (second.outcome, _ran_for(model_builds.after.ran, 5)) == (rebuild_trace.RAN, _ALL)


@pytest.mark.usefixtures("stored")
async def test_a_runtime_no_longer_served_is_freed_once_its_pass_has_run(monkeypatch, model_builds):
    """REQ-2006, REQ-2149: the pass of a runtime's last build held the runtime, and the model its
    build read, for the life of the process: every demo sandbox opened and deleted stayed."""
    import gc
    import weakref

    from provisa.api import build_after_answer
    from provisa.api.app import AppState

    state = AppState()
    state.org_id = "default"
    served = OrgRuntime(org_id="default")
    served.model_db = cast("Database", object())
    state.org_registry.set("default", served)
    monkeypatch.setattr("provisa.api.app.state", state)
    await _request_build()
    await asyncio.to_thread(model_builds.after.settle)
    assert model_builds.builds[0].after.outcome == rebuild_trace.RAN
    assert build_after_answer._latest == {}

    kept = OrgRuntime(org_id="default")
    gone = weakref.ref(kept)
    held = build_after_answer.Pass(
        record=rebuild_trace.AfterAnswer(
            runtime="sbxgone", org_id="sbxgone", env="prod", cause="a test", stamps={}
        ),
        steps={phase: _holding(kept) for phase in _ALL},
    )
    del kept
    build_after_answer.publish(held)
    await build_after_answer.run(held)
    del held
    gc.collect()
    assert gone() is None


def _holding(runtime: OrgRuntime):
    async def step() -> None:
        assert runtime.org_id == "default"

    return step


async def test_a_pass_its_build_runs_itself_is_not_run_by_a_draining_worker_too():
    """REQ-1914: a worker draining the runtime took the pass a build off a connection loop was
    running itself. Both ran its phases and counted them, and the build after it, superseding a
    pass that had counted more phases than there are, raised IndexError (Integration suite run
    51362336062, test_table_profile_endpoint)."""
    from provisa.api import build_after_answer

    key = "one-runner"
    ran: list[tuple[str, str]] = []
    draining, second_begun = _Gate(), _Gate()

    def pass_of(name: str, gates: dict[str, _Gate]) -> build_after_answer.Pass:
        def step(phase: str):
            async def _run() -> None:
                if phase in gates:
                    await gates[phase]()
                ran.append((name, phase))

            return _run

        return build_after_answer.Pass(
            record=rebuild_trace.AfterAnswer(
                runtime=key, org_id=key, env="prod", cause=name, stamps={}
            ),
            steps={phase: step(phase) for phase in _ALL},
        )

    first = pass_of("first", {rebuild_trace.WARM_UP: draining})
    build_after_answer.publish(first)
    build_after_answer.start(key)
    await asyncio.to_thread(draining.wait_reached)
    worker = build_after_answer.draining(key)
    assert worker is not None

    # The next build runs its pass itself while the worker is still in the one before.
    second = pass_of("second", {rebuild_trace.DERIVED_WRITES: second_begun})
    build_after_answer.publish(second, claimed=True)
    own = asyncio.create_task(build_after_answer.run(second, before=rebuild_trace.WARM_UP))
    await asyncio.to_thread(second_begun.wait_reached)
    draining.open()
    await asyncio.to_thread(worker.result, 30)
    assert [phase for name, phase in ran if name == "second"] == []

    second_begun.open()
    await own
    assert [phase for name, phase in ran if name == "second"] == _ALL[:-1]

    # What it left, the warm-up, is a worker's, and the pass ends having run each phase once.
    build_after_answer.start(key)
    left = build_after_answer.draining(key)
    assert left is not None
    await asyncio.to_thread(left.result, 30)
    assert [phase for name, phase in ran if name == "second"] == _ALL
    assert (first.record.outcome, second.record.outcome) == (rebuild_trace.RAN, rebuild_trace.RAN)


async def test_a_pass_waits_until_the_sandbox_open_it_was_built_in_is_over():
    """REQ-2006: a sandbox's own process finishes its open and is then asked for its first page:
    a pass run beside the open took its time from it. It runs bound to the org its build ran
    bound to, and runs when the open fails too."""
    from provisa.api import build_after_answer
    from provisa.core.request_context import current_org, reset_current_org, set_current_org

    key = "sbx0123456789ab"
    ran: list[str | None] = []
    begun = _Gate()

    async def step() -> None:
        await begun()
        ran.append(current_org.get())

    build_pass = build_after_answer.Pass(
        record=rebuild_trace.AfterAnswer(
            runtime=key, org_id=key, env="prod", cause="org build", stamps={}
        ),
        steps={phase: step for phase in _ALL},
    )
    with pytest.raises(RuntimeError, match="the open failed"):
        with build_after_answer.after_an_open():
            token = set_current_org(key)
            try:
                build_after_answer.publish(build_pass)
                build_after_answer.start(key)
            finally:
                reset_current_org(token)
            assert build_after_answer.draining(key) is None and ran == []
            raise RuntimeError("the open failed")
    worker = build_after_answer.draining(key)
    assert worker is not None
    begun.open()
    await asyncio.to_thread(worker.result, 30)
    assert ran == [key] * len(_ALL)
