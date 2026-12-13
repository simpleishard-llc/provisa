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
  views' default cadence, for inputs whose changes nothing reports.

Either refresh rebuilds only the domains whose input token moved (``runner.refresh_plan``); a
grounding change and a steward's Refresh still refresh at once.
"""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Any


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
