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

from provisa.core.request_context import current_org
from provisa.scheduler import jobs
from provisa.scheduler.executor import background_scheduler


def test_each_org_has_its_own_text_scan_job_on_the_cycle_cadence():
    scheduler = background_scheduler()
    jobs.register_org_text_scan(scheduler, "a")
    jobs.register_org_text_scan(scheduler, "b")
    for org in ("a", "b"):
        job = scheduler.get_job(f"entities:text_scan:org_{org}")
        assert job is not None and job.args == (org,)
        assert job.trigger.interval.total_seconds() == jobs.TEXT_SCAN_CYCLE_MINUTES * 60
        assert job.max_instances == 1 and job.coalesce


async def test_registering_again_replaces_rather_than_duplicates():
    scheduler = background_scheduler()
    scheduler.start(paused=True)
    try:
        jobs.register_org_text_scan(scheduler, "a")
        jobs.register_org_text_scan(scheduler, "a")
        assert [j.id for j in scheduler.get_jobs()] == ["entities:text_scan:org_a"]
    finally:
        scheduler.shutdown(wait=False)


async def test_the_cycle_runs_bound_to_its_org_and_unbinds(monkeypatch):
    seen = []

    async def fake_scan_cycle():
        seen.append(current_org.get())
        return "status"

    monkeypatch.setattr("provisa.api._entity_text.scan_cycle", fake_scan_cycle)
    before = current_org.get()
    await jobs._text_scan_cycle("a")
    assert seen == ["a"] and current_org.get() == before
