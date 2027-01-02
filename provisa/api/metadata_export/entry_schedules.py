# Copyright (c) 2026 Kenneth Stott
# Canary: 3b8d51c6-e7a2-4f09-9c64-5d1f7a20be83
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The scheduled jobs of a Syncing entry's directions (REQ-2247).

One job per entry and direction that has a schedule. Every server holds the jobs and the one that
holds the deployment's scheduler lock runs each firing (REQ-1900, ``scheduler.executor``), so a
schedule runs once however many servers there are.
"""

# Requirements: REQ-2247, REQ-1072, REQ-1900

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from provisa.core.models import SyncRunDirection


def job_id(org_id: str, direction: "SyncRunDirection", entry_id: str) -> str:
    """The job of one entry's ``direction``. It ends in the org, as every job a deleted org's
    schedule is cleared of does (``scheduler.jobs.unschedule_org``)."""
    return f"{_prefix(direction)}{entry_id}{_suffix(org_id)}"


def _prefix(direction: "SyncRunDirection") -> str:
    return f"syncing:{direction}:"


def _suffix(org_id: str) -> str:
    return f":org_{org_id}"


def arm(
    scheduler: "AsyncIOScheduler",
    org_id: str,
    direction: "SyncRunDirection",
    run: "Callable[[str, str], Awaitable[Any]]",
    crons: dict[str, str],
) -> None:
    """Arm, or re-arm, one job per entry of ``crons`` (its crontab by entry id), each firing
    ``run(org_id, entry_id)``; every other job of the org's ``direction`` is removed."""
    from provisa.core.cron import cron_trigger

    wanted = {job_id(org_id, direction, entry_id) for entry_id in crons}
    for job in scheduler.get_jobs():
        ours = job.id.startswith(_prefix(direction)) and job.id.endswith(_suffix(org_id))
        if ours and job.id not in wanted:
            scheduler.remove_job(job.id)
    for entry_id, cron in crons.items():
        scheduler.add_job(
            run,
            trigger=cron_trigger(cron),
            args=[org_id, entry_id],
            id=job_id(org_id, direction, entry_id),
            name=job_id(org_id, direction, entry_id),
            replace_existing=True,
            # One run at a time per entry and direction: a second would publish the same snapshot,
            # or decide the same differences, again.
            max_instances=1,
            coalesce=True,
        )
