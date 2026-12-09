# Copyright (c) 2026 Kenneth Stott
# Canary: ca3d38e1-94f2-4cf0-96bd-73c82507260d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Preparing a demo template runs no scheduled job of the template (REQ-2006).

Demo-image run 48203069669 prepared its templates from 01:36 to 02:10 UTC; the testdata and
profiling demos' profiler sources fire at ``0 2 * * *``, so the 02:00 profile ran inside their
template orgs and added a run per table to what the bundle carried. A template's runtime schedules
none of its org's jobs, so the template is the same whatever time of day it is prepared. The clock
is the trigger's own: each job's fire times are asked of it from a chosen instant, never waited on.
"""

# Requirements: REQ-2006

from __future__ import annotations

from datetime import datetime

import pytest
from tests.helpers import PROFILER_RUN_DEFAULTS

from provisa.core.models import ScheduledTrigger
from provisa.core.org_ids import TEMPLATE_PREFIX
from provisa.core.repositories import scheduled_trigger as trigger_repo
from provisa.core.request_context import current_org
from provisa.scheduler import jobs
from provisa.scheduler.executor import background_scheduler

pytestmark = pytest.mark.unbound

TEMPLATE = f"{TEMPLATE_PREFIX}profiling"
ORG = "acme"
#: The prepare of run 48203069669 (its runner's clock is UTC), as wall-clock times: each job's
#: window is read in its trigger's own zone, the process's, so the test holds on any host.
PREPARE_START = datetime(2026, 12, 9, 1, 36)
PREPARE_END = datetime(2026, 12, 9, 2, 10)


class _Orgs:
    """App state whose model store is the bound org's, as the runtime registry serves it."""

    _scheduler = None

    def __init__(self, stores):
        self._stores = stores

    @property
    def model_db(self):
        return self._stores[current_org.get()]

    @property
    def tenant_db(self):
        return self._stores[current_org.get()]


async def _store(control_plane, org_id):
    from provisa.core.db import init_schema
    from tests.pg_control_plane import SCHEMA_SQL

    db = control_plane.org(org_id)
    await init_schema(db, SCHEMA_SQL, org_id=org_id)
    return db


async def _profiled_org(db) -> None:
    """A profiler source on the demos' cron with one member, and a trigger on the same hour."""
    from provisa.core.schema_org import domains, registered_tables, sources

    async with db.acquire() as conn:
        await conn.execute_core(
            sources.insert().values(
                id="prof",
                type="data_profiler",
                mapping={"cron": "0 2 * * *", **PROFILER_RUN_DEFAULTS},
            )
        )
        await conn.execute_core(domains.insert().values(id="sales"))
        await conn.execute_core(
            registered_tables.insert().values(
                source_id="prof",
                domain_id="sales",
                schema_name="public",
                table_name="customers",
                profiler_source_id="prof",
            )
        )
        await trigger_repo.create(
            conn,
            ScheduledTrigger(
                id="nightly",
                cron="0 2 * * *",
                sql="DELETE FROM s.customers WHERE day < '{{YYYY-MM-DD}}'",
                role="ops",
            ),
        )


@pytest.fixture
async def orgs(control_plane, monkeypatch):
    stores = {org: await _store(control_plane, org) for org in (ORG, TEMPLATE)}
    for db in stores.values():
        await _profiled_org(db)
    monkeypatch.setattr("provisa.api.app.state", _Orgs(stores), raising=False)
    return stores


def _due_during_prepare(scheduler, org_id: str) -> list[str]:
    """The jobs of ``org_id`` whose trigger fires between the prepare's start and end."""
    due = []
    for job in scheduler.get_jobs():
        if not job.id.endswith(f":org_{org_id}"):
            continue
        zone = job.trigger.timezone
        start, end = (moment.replace(tzinfo=zone) for moment in (PREPARE_START, PREPARE_END))
        fire = job.trigger.get_next_fire_time(None, start)
        if fire is not None and fire <= end:
            due.append(job.id)
    return sorted(due)


async def test_an_orgs_profiler_and_trigger_are_due_during_the_prepare_window(orgs):
    """The control: an ordinary org's profiler and trigger at 02:00 fall inside 01:36-02:10, beside
    its other jobs."""
    scheduler = background_scheduler()
    await jobs.register_org_triggers(scheduler, ORG, None)
    due = _due_during_prepare(scheduler, ORG)
    assert f"nightly:org_{ORG}" in due and f"profiler:prof:org_{ORG}" in due


async def test_a_template_org_schedules_no_job_so_none_runs_during_its_prepare(orgs):
    scheduler = background_scheduler()
    assert await jobs.register_org_triggers(scheduler, TEMPLATE, None) == 0
    assert _due_during_prepare(scheduler, TEMPLATE) == []
    assert [j.id for j in scheduler.get_jobs() if j.id.endswith(f":org_{TEMPLATE}")] == []
