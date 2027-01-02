# Copyright (c) 2026 SimpleIsHard LLC
# Canary: cc506a7d-47b2-4a03-b152-282471e12f00
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: the rotating text scanner's cycle is a per-org scheduled job that never overlaps itself."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.core.models import SCAN_TRIGGER_ID, ScheduledTrigger
from provisa.core.request_context import active_env, current_org
from provisa.entities.text.scanner import TextScanFailed
from provisa.scheduler import jobs, text_scan
from provisa.scheduler.executor import background_scheduler
from provisa.scheduler.trigger_runs import last_runs

pytestmark = pytest.mark.unbound


class _State:
    """App state whose stores are the bound org's."""

    _scheduler = None
    org_registry: dict = {}  # no runtime is built: no model names to put in a message

    def __init__(self, stores):
        self._stores = stores

    @property
    def model_db(self):
        return self._stores[current_org.get()]

    tenant_db = model_db


@pytest.fixture
async def state(control_plane, monkeypatch):
    from provisa.core.db import init_schema
    from tests.pg_control_plane import SCHEMA_SQL

    stores = {}
    for org in ("a", "b", "sbxtplopioids"):
        stores[org] = control_plane.org(org)
        await init_schema(stores[org], SCHEMA_SQL, org_id=org)
    held = _State(stores)
    monkeypatch.setattr("provisa.api.app.state", held, raising=False)
    return held


async def _set(state, org, minutes):
    from provisa.core.org_settings import write_org_overrides

    await write_org_overrides(
        state._stores[org], {"text_scan": {"interval_minutes": minutes}}, updated_by="ann"
    )


def _job(scheduler, org, env="prod"):
    job = scheduler.get_job(f"entities:text_scan:org_{org}:env_{env}")
    assert job is not None
    return job


def _minutes(job):
    return job.trigger.interval.total_seconds() / 60


def _scans(scheduler):
    return [j.id for j in scheduler.get_jobs() if "text_scan" in j.id]


async def test_each_org_environment_has_one_scan_at_its_own_interval(state):
    """One schedule: a second would read the budget twice over, and take no notice of the
    setting."""
    await _set(state, "b", 90)
    scheduler = background_scheduler()
    for org, env in (("a", None), ("b", "prod"), ("b", "draft")):
        await jobs.register_org_triggers(scheduler, org, env)
    assert sorted(_scans(scheduler)) == [
        "entities:text_scan:org_a:env_prod",
        "entities:text_scan:org_b:env_draft",
        "entities:text_scan:org_b:env_prod",
    ]
    assert _minutes(_job(scheduler, "a")) == 5
    assert _minutes(_job(scheduler, "b")) == _minutes(_job(scheduler, "b", "draft")) == 90
    assert _job(scheduler, "a").max_instances == 1 and _job(scheduler, "a").coalesce


async def test_a_demo_template_has_no_scan(state):
    """REQ-2006: it runs no scheduled job of its own; each sandbox copied from it does."""
    scheduler = background_scheduler()
    await jobs.register_org_triggers(scheduler, "sbxtplopioids", None)
    assert _scans(scheduler) == []


@pytest.mark.parametrize("env", ["prod", "draft"])
@pytest.mark.parametrize(("tier", "scans"), [("true", 0), ("false", 1)])
async def test_the_sandbox_tier_schedules_no_scan_of_the_deployments_org(
    state, monkeypatch, tier, scans, env
):
    """REQ-2006: its scheduler holds a claim of its own, so the scan would run a second time, on
    the tier's engine. Neither a build of the org there nor its settings read again schedules one."""
    from provisa.api import model_reload

    monkeypatch.setenv("PROVISA_SANDBOX_TIER", tier)
    for register in (
        lambda scheduler: text_scan.register(scheduler, "a", env),
        lambda _scheduler: model_reload.reschedule_text_scan("a", env),
    ):
        state._scheduler = background_scheduler()
        await register(state._scheduler)
        assert len(_scans(state._scheduler)) == scans


async def test_registering_again_neither_adds_a_scan_nor_puts_the_next_one_off(state):
    """Every change of the model registers the org's jobs again. Every worker names one next
    scan, so the one the Triggers page shows is the one that runs."""
    await _set(state, "a", 600)
    due = []
    for _worker in range(2):
        scheduler = background_scheduler()
        scheduler.start(paused=True)
        try:
            for _again in range(2):
                await text_scan.register(scheduler, "a", "prod")
                due.append(_job(scheduler, "a").next_run_time)
            assert _scans(scheduler) == ["entities:text_scan:org_a:env_prod"]
        finally:
            scheduler.shutdown(wait=False)
    assert len(set(due)) == 1


async def test_a_worker_that_reads_the_orgs_settings_again_takes_the_new_interval(
    state, monkeypatch
):
    from provisa.api import model_reload

    scheduler = background_scheduler()
    scheduler.start(paused=True)  # one not started yet only lists a job to replace
    state._scheduler = scheduler
    try:
        await text_scan.register(scheduler, "a", "prod")
        await _set(state, "a", 30)  # saved on another worker
        monkeypatch.setattr(model_reload, "_held", lambda _rt: True)
        rt = SimpleNamespace(
            org_id="a", env="prod", model_db=state._stores["a"], settings_overrides={}
        )
        await model_reload.reload_org_settings(rt)  # type: ignore[arg-type]
        assert _minutes(_job(scheduler, "a")) == 30
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.parametrize(
    ("raised", "outcome", "error"),
    [
        (None, "succeeded", None),
        (RuntimeError("no model"), "failed", "no model"),
        (
            TextScanFailed({"hr.pay.note": "secret-host refused"}),
            "failed",
            "1 of the text columns could not be scanned",
        ),
    ],
)
async def test_a_run_is_bound_to_its_org_and_kept_as_a_triggers_last_run_is(
    state, monkeypatch, raised, outcome, error
):
    seen = []

    async def cycle():
        seen.append((current_org.get(), active_env()))
        if raised is not None:
            raise raised

    monkeypatch.setattr("provisa.api._entity_text.scan_cycle", cycle)
    before = current_org.get()
    if raised is None:
        await text_scan.run("a", "draft")
    else:
        with pytest.raises(type(raised)):
            await text_scan.run("a", "draft")
    assert seen == [("a", "draft")] and current_org.get() == before
    token = current_org.set("a")
    try:
        run = (await last_runs(state))[SCAN_TRIGGER_ID]
    finally:
        current_org.reset(token)
    assert (run["outcome"], run["error"], run["fired_by"]) == (outcome, error, None)


def test_no_trigger_takes_the_scans_id():
    with pytest.raises(ValueError, match="the text scan's own"):
        ScheduledTrigger(id=SCAN_TRIGGER_ID, cron="0 2 * * *", sql="SELECT 1", role="ops")
