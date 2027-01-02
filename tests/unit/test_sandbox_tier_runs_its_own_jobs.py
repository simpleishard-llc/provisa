# Copyright (c) 2027 Kenneth Stott
# Canary: ae0c5c2d-53fc-49ea-875c-0d6e7cb9ac46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The loops and scheduled jobs of a sandbox tier process run for the tier's own orgs only
(REQ-2006).

A tier process holds a runtime of the deployment's org too, built on an engine of its own, and a
scheduler claim of its own. Each loop it starts that writes an org's shared state, drives its
sources or judges either by this process's engine therefore ran for the deployment's org a second
time, beside the deployment's API: its busy tables demoted, its running scans failed, its triggers
fired twice. One case per loop: the tier leaves the deployment's org alone and runs its own org's,
and the deployment's API runs its org's as ever."""

# Requirements: REQ-2006, REQ-826, REQ-234, REQ-1926, REQ-2176, REQ-2179, REQ-2221, REQ-2320

from __future__ import annotations

import asyncio
import importlib
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.core.request_context import current_org

pytestmark = [pytest.mark.unit, pytest.mark.unbound]

_DEPLOYMENT = "default"
_SANDBOX = "sbx0123456789ab"
_LOG = logging.getLogger(__name__)


@pytest.fixture(params=["true", "false"], ids=["sandbox-tier", "deployment-api"])
def expected(request, monkeypatch) -> list[str]:
    """The orgs a loop of this process runs for, of the two it holds a runtime of."""
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", request.param)
    return [_SANDBOX] if request.param == "true" else [_DEPLOYMENT, _SANDBOX]


def _runtime(org_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        org_id=org_id,
        env="prod",
        model_db=object(),
        tenant_db=object(),
        federation_engine=None,
        mv_registry=f"views of {org_id}",
    )


def _state() -> SimpleNamespace:
    held = {org: _runtime(org) for org in (_DEPLOYMENT, _SANDBOX)}
    return SimpleNamespace(
        model_db=object(),
        org_registry=SimpleNamespace(
            runtimes=lambda: list(held.values()), all_org_ids=lambda: list(held), get=held.get
        ),
    )


# -- the loops that walk every runtime the process holds -------------------------------------------


async def test_hot_promotion_is_evaluated_for_the_orgs_this_process_runs(monkeypatch, expected):
    """REQ-826: judged by the tier's engine and counts, a table the deployment's traffic keeps busy
    was demoted in the state the deployment's API reads."""
    from provisa.core import settings_registry
    from provisa.federation import replica_hot

    evaluated: list[str] = []

    async def _evaluate(_state, *, workers):
        del workers
        evaluated.append(current_org.get())
        return replica_hot.Evaluation()

    monkeypatch.setattr(replica_hot, "evaluate", _evaluate)
    monkeypatch.setattr(settings_registry, "value", lambda _key: 0.01)
    task = asyncio.ensure_future(
        replica_hot.evaluation_loop(_state(), should_run=lambda: True, workers=1)
    )
    async with asyncio.timeout(5):
        while _SANDBOX not in evaluated:
            await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sorted(set(evaluated)) == expected


async def test_orphaned_view_tables_are_swept_for_the_orgs_this_process_runs(monkeypatch, expected):
    """REQ-234: the registries the server hands its reclamation loop, which drops tables."""
    from provisa.api import app_startup
    from provisa.federation import engine_wake, replica_spool
    from provisa.mv import refresh

    handed: list[Any] = []

    async def _loop(registries, **_gates):
        handed.append(registries)

    started: list[Any] = []

    def _spawn(coro, *, name):
        if name == "mv-reclamation":
            started.append(coro)
        else:
            coro.close()

    state = _state()
    state.federation_engine = SimpleNamespace(is_connected=lambda: True)
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr(refresh, "reclamation_loop", _loop)
    monkeypatch.setattr(app_startup, "spawn_long_lived", _spawn)
    monkeypatch.setattr(
        app_startup,
        "_scheduler_holders",
        lambda _state: SimpleNamespace(region=SimpleNamespace(holds=lambda: True)),
    )
    monkeypatch.setattr(replica_spool, "node_spool_directories", lambda: [])
    monkeypatch.setattr(engine_wake, "defer_to_engine", lambda _name, _start: False)
    monkeypatch.setattr(engine_wake, "start_idle_reaper", lambda _state: None)

    await app_startup._start_background_tasks(_LOG)
    for coro in started:
        await coro
    (registries,) = handed
    assert registries() == [(state.federation_engine, f"views of {org}") for org in expected]


@pytest.mark.parametrize(
    ("module", "each", "one_pass"),
    [
        # REQ-1926: dropped in the tier's store, the schema stayed in the deployment's, unrecorded.
        ("provisa.pgwire.temp_keeper", "_reap_here", lambda m, s: m.reap(s, None)),
        # REQ-2176: ended by the rights of the tier's own build of the model.
        ("provisa.api.graph_session", "sweep", lambda m, s: m._sweep_every(s)),
        # REQ-2179: every running scan is of another launch than the tier's, so it was failed.
        (
            "provisa.api.admin.term_finding_router",
            "give_up_on_left_behind",
            lambda m, s: m._watch_once(s),
        ),
        # REQ-2221: a poll can run a host's @on-start.
        ("provisa.codesource.lifecycle", "_sweep_runtime", lambda m, s: m.sweep(s)),
        # REQ-2320: a type the tier's engine lists was recorded in the shared model.
        (
            "provisa.api.column_drift",
            "_check_one_at_a_time",
            lambda m, _s: m.check_every_runtime(),
        ),
    ],
    ids=["temp-tables", "graph-sessions", "term-scans", "code-source-health", "column-types"],
)
async def test_a_keeper_s_pass_is_over_the_orgs_this_process_runs(
    monkeypatch, expected, module, each, one_pass
):
    passed: list[str] = []

    async def _one(*args):
        # The health sweep names its runtime; the others run with its org bound.
        named = [a.org_id for a in args if hasattr(a, "org_id")]
        passed.append(named[0] if named else current_org.get())
        return []

    keeper = importlib.import_module(module)
    state = _state()
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr(keeper, each, _one)
    await one_pass(keeper, state)
    assert passed == expected


# -- what is started or scheduled for the bound org -------------------------------------------------


class _Reached(Exception):
    """The work went past its guard, to the first thing it asks of its org."""


def _reached(*_args, **_kwargs):
    raise _Reached


async def _triggers(monkeypatch, org: str) -> None:
    from provisa.scheduler.jobs import register_org_triggers

    monkeypatch.setattr(
        "provisa.api.app.state", SimpleNamespace(model_db=SimpleNamespace(acquire=_reached))
    )
    assert await register_org_triggers(None, org, None) == 0


async def _type_checks(monkeypatch, org: str) -> None:
    from provisa.dq.scan import schedule_build_type_checks

    monkeypatch.setattr(
        "provisa.api.app.state", SimpleNamespace(model_db=SimpleNamespace(acquire=_reached))
    )
    assert await schedule_build_type_checks(None, org) == 0


async def _live_queries(monkeypatch, _org: str) -> None:
    from provisa.api.app_rebuild import start_org_live_engine

    state = SimpleNamespace(live_engine=None, tenant_db=None, model_db=None)
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr("provisa.live.engine.LiveEngine", _reached)
    await start_org_live_engine(None)
    assert state.live_engine is None


async def _push_listeners(_monkeypatch, _org: str) -> None:
    from provisa.events.push_wiring import wire_push_listeners

    state = SimpleNamespace(
        model_db=object(), federation_engine=SimpleNamespace(materialize_store_dsn=_reached)
    )
    assert await wire_push_listeners(state=state, log=_LOG) == []


async def _row_refreshes(monkeypatch, _org: str) -> None:
    from provisa.events.row_materialize_lifecycle import wire_row_materialize_background

    monkeypatch.setattr(
        "provisa.federation.query_residency.row_materialized_tables_by_name", _reached
    )
    state = SimpleNamespace(tenant_db=object(), federation_engine=object())
    assert (
        await wire_row_materialize_background(None, state=state, log=_LOG, reap_grace_period=1.0)
        == 0
    )


async def _column_types(monkeypatch, _org: str) -> None:
    from provisa.api import column_drift

    monkeypatch.setattr(column_drift, "_asked", _reached)
    column_drift.start(SimpleNamespace())


async def _view_builds(monkeypatch, org: str) -> None:
    """The phase of a build's after-answer pass that starts the stored views' builds: each reload
    of a model the config watcher finds changed runs it."""
    from provisa.api import app, rebuild_trace

    monkeypatch.setattr("provisa.mv.view_rebuild.rebuild_redefined", _reached)
    steps = app._after_answer_steps(
        runtime=SimpleNamespace(org_id=org, role_build_inputs=None),
        env="prod",
        announce=False,
        checked={},
        names=None,
        build=rebuild_trace.BuildRecord(org_id=org, env="prod", cause="test"),
    )
    await steps[rebuild_trace.VIEW_REBUILDS]()


@pytest.mark.parametrize("org", [_DEPLOYMENT, _SANDBOX])
@pytest.mark.parametrize(
    "start",
    [
        _triggers,
        _type_checks,
        _live_queries,
        _push_listeners,
        _row_refreshes,
        _column_types,
        _view_builds,
    ],
)
async def test_an_org_s_work_starts_only_where_its_jobs_run(monkeypatch, expected, start, org):
    token = current_org.set(org)
    try:
        if org in expected:
            with pytest.raises(_Reached):
                await start(monkeypatch, org)
        else:
            await start(monkeypatch, org)
    finally:
        current_org.reset(token)
