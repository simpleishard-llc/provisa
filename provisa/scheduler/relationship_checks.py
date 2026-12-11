# Copyright (c) 2026 SimpleIsHard LLC
# Canary: d177c987-783e-4c06-bba3-ad62f9f987ca
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371 (amended 2026-12-03, kind checks run on demand and on a schedule): each org's
scheduler runs its relationship kind checks every ``relationships.check_interval`` seconds,
through the governed pipeline, and records the run's counts as the latest
(:func:`provisa.core.relationship_checks.record_run`), which Context Health shows beside the
checks it runs as its reader.

A scheduled run has no reader. It acts as the platform's system execution role for governed
internal SQL, ``org_admin`` (REQ-1003, as a scheduled SQL trigger does), with the node's region
derived role (REQ-2057), audited as the scheduler's (REQ-2001). It records counts only, so no
value a check finds reaches a reader who could not read it."""

# Requirements: REQ-2371

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

log = logging.getLogger(__name__)

JOB_ID = "relationships:kind_checks"
SETTING = "relationships.check_interval"


def job_id(org_id: str) -> str:
    return f"{JOB_ID}:org_{org_id}"


async def run_org(org_id: str) -> dict[str, int]:
    """One scheduled run of ``org_id``'s checks, recorded; each check's count of findings."""
    from provisa.api.admin.relationship_checks_router import run_checks
    from provisa.api.app import state
    from provisa.audit.context import audit_identity_scope
    from provisa.auth.derived_roles import service_acting_role
    from provisa.core import relationship_checks as checks
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.security.rights import ORG_ADMIN_ROLE

    token = set_current_org(org_id)
    try:
        with audit_identity_scope(f"scheduler:{JOB_ID}", "scheduler"):
            role = service_acting_role(state, ORG_ADMIN_ROLE)
            found, unread = await run_checks(state, role)
        assert state.model_db is not None, "the org's model store is bound with its runtime"
        async with state.model_db.acquire() as conn:
            await checks.record_run(conn, datetime.now(UTC), found, unread)
    finally:
        reset_current_org(token)
    counts = checks.counts(found)
    log.info("org %s: relationship kind checks ran: %s, %d not run", org_id, counts, unread)
    return counts


def register_org(scheduler: Any, org_id: str) -> None:
    """Run ``org_id``'s checks every ``relationships.check_interval`` seconds. One run at a time:
    a run still going when the next is due makes it skip, never overlap. A job held at another
    interval is rescheduled."""
    from apscheduler.triggers.interval import IntervalTrigger

    from provisa.core import settings_registry

    seconds = int(settings_registry.value(SETTING))
    held = scheduler.get_job(job_id(org_id))
    if held is not None and held.trigger.interval.total_seconds() == seconds:
        return
    scheduler.add_job(
        run_org,
        trigger=IntervalTrigger(seconds=seconds),
        args=[org_id],
        id=job_id(org_id),
        name=JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
