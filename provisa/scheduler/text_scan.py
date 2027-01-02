# Copyright (c) 2026 Kenneth Stott
# Canary: 2ce422f0-2e3d-4322-a0a2-16395bf9e8cc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: when the scan of text for entities runs, and how its last run ended.

Each org environment has one job, every ``interval_minutes`` of its ``text_scan`` setting. Every
worker holds it and the scheduler's holder runs it (REQ-1900). The Triggers page lists it beside the
org's triggers (REQ-2054, TRIGGER OWNERS: shown there, changed on its owner's page, the Entities
settings), so each run is kept as a trigger's last run is, under :data:`SCAN_TRIGGER_ID`.
"""

# Requirements: REQ-2282, REQ-2054, REQ-2006

from __future__ import annotations

import zlib
from datetime import UTC, datetime, timedelta
from typing import Any

from provisa.core.models import SCAN_TRIGGER_ID


def job_id(org_id: str, env: str) -> str:
    return f"{SCAN_TRIGGER_ID}:org_{org_id}:env_{env}"


def _first_due(org_id: str, env: str, minutes: int) -> datetime:
    """A fixed time the schedule is counted from. Registering the job again, which every change of
    the org's model does, so never puts off the next scan, and every worker names the same next
    one; the orgs' own offsets keep their scans from starting together."""
    offset = zlib.crc32(f"{org_id}:{env}".encode()) % (minutes * 60)
    return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=offset)


async def run(org_id: str, env: str) -> None:
    """One cycle of the scanner on ``org_id``'s environment ``env``, recorded."""
    from provisa.api._entity_text import scan_cycle
    from provisa.api.app import state
    from provisa.api.engine_error_names import client_value
    from provisa.entities.text.scanner import TextScanFailed
    from provisa.events.app_wiring import bound_to
    from provisa.scheduler.trigger_runs import FAILED, SUCCEEDED, record

    with bound_to((org_id, env)):
        try:
            await scan_cycle()
        except TextScanFailed as exc:
            # Its message names each column and what its read raised, which a reader of the
            # Triggers page may not be served; the Entities page's own line says more.
            kept = f"{len(exc.errors)} of the text columns could not be scanned"
            await record(state, SCAN_TRIGGER_ID, FAILED, kept, None)
            raise
        except Exception as exc:
            await record(state, SCAN_TRIGGER_ID, FAILED, client_value(str(exc)), None)
            raise
        await record(state, SCAN_TRIGGER_ID, SUCCEEDED, None, None)


async def register(scheduler: Any, org_id: str, env: str) -> None:
    """Schedule the scan of ``org_id``'s environment ``env`` at the interval its setting holds. One
    run at a time: a cycle still running when the next is due makes it skip, never overlap. A demo
    template has none: each sandbox copied from it schedules its own (REQ-2006). Nor has the
    deployment's org on the sandbox tier, whose scheduler holds a claim of its own: the scan would
    run there a second time."""
    from apscheduler.triggers.interval import IntervalTrigger

    from provisa.api._entity_text import scan_interval
    from provisa.api.app import state
    from provisa.core.org_ids import is_template_org, runs_jobs_of
    from provisa.events.app_wiring import bound_to

    if not runs_jobs_of(org_id) or is_template_org(org_id):
        return
    with bound_to((org_id, env)):
        assert state.model_db is not None, "the org's model store is bound with its runtime"
        async with state.model_db.acquire() as conn:
            minutes = await scan_interval(conn)
    scheduler.add_job(
        run,
        trigger=IntervalTrigger(
            minutes=minutes, start_date=_first_due(org_id, env, minutes), timezone=UTC
        ),
        args=[org_id, env],
        id=job_id(org_id, env),
        name=SCAN_TRIGGER_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
