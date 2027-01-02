# Copyright (c) 2026 Kenneth Stott
# Canary: 91f4c0d7-2b6e-4e35-8a1c-6d70b3e9f528
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each Syncing entry's own export schedule: armed, run once, and its last result kept (REQ-2247)."""

# Requirements: REQ-2247, REQ-1072, REQ-1900

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from provisa.api import model_reload
from provisa.api.admin import syncing_import
from provisa.api.metadata_export import entry_schedules, publishing
from provisa.api.metadata_export.provider import PublishResult
from provisa.core.cron import cron_trigger
from provisa.core.models import CatalogConnection
from provisa.scheduler import executor
from provisa.scheduler.executor import BackgroundJobExecutor, background_scheduler
from provisa.scheduler.holder import Holders
from tests.unit.test_syncing_admin_surface import (  # noqa: F401 - fixtures
    ORG_ID,
    _catalog,
    _get,
    _Partial,
    _put,
    _request,
    _served,
    _stub_publish,
    surface,
)


def _export_job(entry_id: str) -> str:
    return entry_schedules.job_id(ORG_ID, "export", entry_id)


def _scheduled(scheduler) -> dict[str, str]:
    """Each scheduled Export and Import armed for the org, by job id, with its trigger."""
    return {j.id: str(j.trigger) for j in scheduler.get_jobs() if j.id.startswith("syncing:")}


@pytest.fixture
def scheduler():
    """A worker's scheduler, started so that arming a job again replaces it."""
    made = background_scheduler()

    async def _start():
        made.start(paused=True)

    return SimpleNamespace(scheduler=made, start=_start)


# --- the setting -------------------------------------------------------------------------------


def test_an_entry_that_does_not_export_has_no_export_schedule():
    with pytest.raises(ValueError, match="does not export, so it has no export schedule"):
        CatalogConnection(**_catalog(direction="import", export_cron="0 3 * * *"))
    with pytest.raises(ValueError, match="does not export, so it has no export schedule"):
        CatalogConnection(id="terms", type="ontology", direction="both", export_cron="0 3 * * *")
    with pytest.raises(ValueError):
        CatalogConnection(**_catalog(export_cron="not a cron"))
    both = CatalogConnection(**_catalog(export_cron="0 3 * * *", import_cron="0 4 * * *"))
    assert (both.schedule("export"), both.schedule("import")) == ("0 3 * * *", "0 4 * * *")
    assert CatalogConnection(**_catalog()).export_cron == ""


# --- arming ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_each_entry_is_armed_on_its_own_export_schedule(surface, scheduler):  # noqa: F811
    await scheduler.start()
    surface.settings["catalogs"] = [
        _catalog(id="hourly", export_cron="0 * * * *"),
        _catalog(id="nightly", export_cron="0 3 * * *"),
        _catalog(id="unscheduled"),
    ]
    await publishing.register_org_jobs(scheduler.scheduler, ORG_ID)

    assert _scheduled(scheduler.scheduler) == {
        _export_job("hourly"): str(cron_trigger("0 * * * *")),
        _export_job("nightly"): str(cron_trigger("0 3 * * *")),
    }
    job = scheduler.scheduler.get_job(_export_job("nightly"))
    assert (job.func, job.args) == (publishing.reconcile_entry, (ORG_ID, "nightly"))
    assert (job.max_instances, job.coalesce) == (1, True)


@pytest.mark.asyncio
async def test_an_entry_with_no_schedule_still_publishes_its_changes(surface, scheduler):  # noqa: F811
    await scheduler.start()
    surface.settings["catalogs"] = [_catalog()]
    await publishing.register_org_jobs(scheduler.scheduler, ORG_ID)

    assert _scheduled(scheduler.scheduler) == {}
    drain = scheduler.scheduler.get_job(publishing.drain_job_id(ORG_ID))
    due = drain.next_run_time
    # Arming again, which every save on any server does, does not put the next drain off.
    await asyncio.sleep(0.01)
    await publishing.register_org_jobs(scheduler.scheduler, ORG_ID)
    assert scheduler.scheduler.get_job(drain.id).next_run_time == due


@pytest.mark.asyncio
async def test_a_stored_org_wide_schedule_is_named_and_arms_nothing(surface, scheduler, caplog):  # noqa: F811
    await scheduler.start()
    surface.settings["catalogs"] = [_catalog()]
    surface.settings["metadata_export"] = {"reconcile_cron": "*/5 * * * *"}
    with caplog.at_level(logging.ERROR):
        await publishing.register_org_jobs(scheduler.scheduler, ORG_ID)

    (said,) = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert ORG_ID in said
    assert "metadata_export.reconcile_cron is no longer a setting" in said
    assert "Set export_cron on each entry" in said
    assert _scheduled(scheduler.scheduler) == {}


# --- one server of several ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_schedule_saved_on_one_server_is_armed_on_the_others(
    surface,  # noqa: F811
    scheduler,
    monkeypatch,
):
    """Only the server holding the scheduler lock runs the jobs, and it is seldom the one the save
    reached: each server arms them again when it reads the saved settings."""
    from provisa.api.app import state

    await scheduler.start()
    monkeypatch.setattr(state, "_scheduler", scheduler.scheduler, raising=False)
    monkeypatch.setattr(model_reload, "_held", lambda _rt: True)
    saved = [_catalog(export_cron="0 3 * * *", import_cron="0 4 * * *")]

    async def _read_again(rt):
        rt.settings_overrides = {"catalogs": surface.settings["catalogs"]}

    monkeypatch.setattr(model_reload, "load_org_settings", _read_again)
    rt = SimpleNamespace(org_id=ORG_ID, env="prod", settings_overrides={})
    surface.settings["catalogs"] = saved  # by another server
    await model_reload.reload_org_settings(rt)  # type: ignore[arg-type]

    assert _scheduled(scheduler.scheduler) == {
        _export_job("mz"): str(cron_trigger("0 3 * * *")),
        entry_schedules.job_id(ORG_ID, "import", "mz"): str(cron_trigger("0 4 * * *")),
    }

    surface.settings["catalogs"] = [_catalog()]
    await model_reload.reload_org_settings(rt)  # type: ignore[arg-type]
    assert _scheduled(scheduler.scheduler) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(("org", "env"), [(ORG_ID, "dev"), ("sbxtplopioids", "prod")])
async def test_only_prods_entries_are_scheduled_and_a_demo_templates_never(
    surface,  # noqa: F811
    scheduler,
    monkeypatch,
    org,
    env,
):
    from provisa.api.app import state

    await scheduler.start()
    monkeypatch.setattr(state, "_scheduler", scheduler.scheduler, raising=False)
    surface.org(org_id=org)
    surface.settings["catalogs"] = [_catalog(export_cron="0 3 * * *")]
    await model_reload.reschedule_syncing(org, env)
    assert scheduler.scheduler.get_jobs() == []


class _Lock:
    """The deployment's scheduler lock as one server sees it."""

    def __init__(self, holds: bool) -> None:
        self._holds = holds

    def holds(self) -> bool:
        return self._holds


@pytest.mark.parametrize("direction", ["export", "import"])
def test_a_schedule_due_on_several_servers_runs_on_one(direction):
    """REQ-1900: every server holds the job and its firing; the lock's holder alone runs it."""
    job_id = entry_schedules.job_id(ORG_ID, direction, "mz")
    ran: list[str] = []
    for server, holds in (("a", False), ("b", True), ("c", False)):
        # The deployment's lock decides, never the region's, which every region holds its own of.
        ex = BackgroundJobExecutor(Holders(_Lock(holds), _Lock(True)))  # type: ignore[arg-type]
        ex._logger = SimpleNamespace(name="test")  # type: ignore[assignment]
        ex._run_job_success = lambda *_a: None
        job = SimpleNamespace(
            id=job_id, func=lambda server=server: ran.append(server), _jobstore_alias="default"
        )
        with (
            patch.object(executor, "spawn_background", lambda coro, name: asyncio.run(coro)),
            patch.object(executor, "run_job", lambda job, *_a: (job.func(), [])[1]),
        ):
            ex._do_submit_job(job, [datetime(2027, 1, 2, 3, 0, tzinfo=UTC)])
    assert ran == ["b"]


# --- the run and its last result ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_scheduled_export_publishes_its_entry_alone_and_is_its_last_result(
    surface,  # noqa: F811
    monkeypatch,
):
    """The result is the org's record, so the page shows it whichever server ran the schedule."""
    surface.settings["catalogs"] = [
        _catalog(id="mz", role="steward", export_cron="0 3 * * *"),
        _catalog(id="dh", role="steward", export_cron="0 4 * * *"),
    ]
    built = _stub_publish(
        monkeypatch,
        _Partial(PublishResult(provider_name="openlineage", published={"dataset": 2, "term": 1})),
    )
    before = {e["id"]: e["last_run"] for e in (await _get())["entries"]}
    assert before == {"mz": None, "dh": None}

    result = await publishing.reconcile_entry(ORG_ID, "mz")

    assert result is not None and result.ok
    assert built == ["mz"]
    after = {e["id"]: e["last_run"] for e in (await _get())["entries"]}
    assert after["dh"] is None
    last = after["mz"]
    assert (last["trigger"], last["ok"], last["total_published"], last["errors"]) == (
        "schedule",
        True,
        3,
        [],
    )
    assert last["published"] == {"dataset": 2, "term": 1}


@pytest.mark.asyncio
async def test_a_scheduled_export_the_catalog_never_answered_is_a_failed_last_result(
    surface,  # noqa: F811
    monkeypatch,
):
    class _Unreachable(_Partial):
        async def publish(self, snapshot):
            raise ConnectionError("no route to mz")

    surface.settings["catalogs"] = [_catalog(role="steward", export_cron="0 3 * * *")]
    _stub_publish(monkeypatch, _Unreachable(None))
    with pytest.raises(ConnectionError):
        await publishing.reconcile_entry(ORG_ID, "mz")

    (entry,) = (await _get())["entries"]
    last = entry["last_run"]
    assert (last["trigger"], last["ok"]) == ("schedule", False)
    (error,) = last["errors"]
    assert error["asset"] == "mz"
    assert "no route to mz" in error["message"]


@pytest.mark.asyncio
async def test_a_schedule_whose_entry_stopped_exporting_or_is_gone_runs_nothing(
    surface,  # noqa: F811
    monkeypatch,
):
    """The job fires on a server that has not read the save yet."""
    _stub_publish(monkeypatch)  # a publish fails the test
    surface.settings["catalogs"] = [_catalog(direction="import", role="steward")]
    assert await publishing.reconcile_entry(ORG_ID, "mz") is None
    surface.settings["catalogs"] = [_catalog(id="dh", role="steward")]
    assert await publishing.reconcile_entry(ORG_ID, "mz") is None
    assert (await _get())["entries"][0]["last_run"] is None


@pytest.mark.asyncio
async def test_a_save_arms_both_directions_on_the_server_it_reached(
    surface,  # noqa: F811
    scheduler,
    monkeypatch,
):
    from provisa.api.app import state

    await scheduler.start()
    monkeypatch.setattr(state, "_scheduler", scheduler.scheduler, raising=False)
    # What the save wrote is what the arming reads.
    surface.settings["catalogs"] = [_catalog(export_cron="0 3 * * *", import_cron="0 4 * * *")]
    await _put(surface.settings["catalogs"])
    assert set(_scheduled(scheduler.scheduler)) == {
        _export_job("mz"),
        entry_schedules.job_id(ORG_ID, "import", "mz"),
    }
    assert (
        syncing_import.import_job
        is scheduler.scheduler.get_job(entry_schedules.job_id(ORG_ID, "import", "mz")).func
    )
