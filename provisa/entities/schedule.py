# Copyright (c) 2026 Kenneth Stott
# Canary: c1f47b20-8e93-4d6a-b5c2-0a7d3e9f1864
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 HUB AND LINKS: when the hubs and links are refreshed, as a materialized view is.

* a change a grounded table's change signal reports (a replica build landing, a feed, a write:
  ``scheduler.table_triggers.table_changed``) refreshes the entities its columns feed;
* the scheduler that keeps the materialized views (the event loop's) refreshes every entity on the
  views' default cadence, for inputs whose changes nothing reports;
* a demo's are built once as it starts (:func:`register_first_build`), before that cadence's first,
  once its worker reports ready.

Either refresh rebuilds only the domains whose input token moved (``runner.refresh_plan``); a
grounding change and a steward's Refresh still refresh at once.
"""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

log = logging.getLogger(__name__)

#: How long after a first build that failed it is tried again.
FIRST_BUILD_RETRY_S = 10.0

#: The first builds this process holds until its worker reports ready (:func:`hold_first_builds`),
#: each the adding of its job; None when none is held.
_HELD: "list[Callable[[], None]] | None" = None


def hold_first_builds() -> None:
    """Hold each first build registered from now on until :func:`start_first_builds`: a start's
    own work (its sources, its model, its schema) is not slowed by a build beside it, and the
    worker reports ready without waiting for one."""
    global _HELD
    if _HELD is None:
        _HELD = []


def start_first_builds() -> None:
    """Add the job of each first build held, and of every one registered after, at once."""
    global _HELD
    held, _HELD = _HELD or [], None
    for add in held:
        add()


def entities_fed_by(declared: Iterable[dict], key: tuple[str, str, str]) -> set[str]:
    """The entities a column of the table ``key`` (source, schema, table) feeds, by the
    ``groundings.entity_sources`` rows: a column of its own, or one looked up in it."""
    return {
        c["entity"]
        for c in declared
        for at in (c, c.get("lookup"))  # an edge's declaration looks nothing up
        if at is not None and (at["source_id"], at["schema_name"], at["table_name"]) == key
    }


def register_refresh_job(
    scheduler: Any,
    *,
    wiring: tuple[str, str],
    seconds: int,
    refresh: Callable[[], Awaitable[Any]],
) -> None:
    """Register the entity refresh of the org environment ``wiring`` on the views' ``scheduler``
    (APScheduler), every ``seconds``: one job per org environment, replaced when registered again.
    Each fire binds the org and environment, as the views' own jobs do."""
    from apscheduler.triggers.interval import IntervalTrigger

    from provisa.events.app_wiring import bound_to

    async def _fire() -> None:
        with bound_to(wiring):
            await refresh()

    org_id, env = wiring
    scheduler.add_job(
        _fire,
        trigger=IntervalTrigger(seconds=seconds),
        id=f"entities:refresh:org_{org_id}:env_{env}",
        replace_existing=True,
    )


def register_first_build(
    scheduler: Any,
    *,
    wiring: tuple[str, str],
    seconds: int,
    refresh: Callable[[], Awaitable[Any]],
) -> None:
    """Build the entities of the org environment ``wiring`` once, as soon as ``scheduler`` runs the
    job: a demo's, as it starts (once its worker reports ready, when the start holds it:
    :func:`hold_first_builds`). A source may still be landing then, and an entity that cannot be
    read yet ends the refresh before the ones after it, so a build that fails is tried again until
    ``seconds`` have passed, when the refresh on the cadence (:func:`register_refresh_job`) takes
    over. Each failure is the entity's scan status, and logged here."""
    from provisa.events.app_wiring import bound_to

    async def _build() -> None:
        until = time.monotonic() + seconds
        with bound_to(wiring):
            while True:
                try:
                    await refresh()
                    return
                except Exception:  # allow-ble: the failure is logged and kept as the entity's scan status; the next try, or the cadence's refresh, builds it
                    log.exception("entities of %s: the first build failed", wiring)
                if time.monotonic() + FIRST_BUILD_RETRY_S >= until:
                    return
                await asyncio.sleep(FIRST_BUILD_RETRY_S)

    org_id, env = wiring

    def add() -> None:
        scheduler.add_job(
            _build,
            id=f"entities:first:org_{org_id}:env_{env}",
            replace_existing=True,
            # Late is fine: a loop busy with the start runs it after, never drops it.
            misfire_grace_time=None,
        )

    if _HELD is None:
        add()
    else:
        _HELD.append(add)
