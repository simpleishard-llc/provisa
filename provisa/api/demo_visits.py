# Copyright (c) 2026 Kenneth Stott
# Canary: 4e065461-ba67-4c9f-af86-c5a1994797e0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The count of visits to the live demos (REQ-2006): which demo, which link brought the visit, and
whether a query was run in it. Nothing about who the visitor was is kept: no address, no browser, no
name (``schema_admin.demo_visits``). The privacy page (site/privacy.html) says what is kept; scripts/demo-visits.sh prints the counts."""

# Requirements: REQ-2006

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, insert, update

from provisa.core import request_deadline
from provisa.core.schema_admin import demo_visits

#: A link's label, or the host of the site that held it: a short plain word, which no email address
#: is. provisa-ui/src/lib/demoVisit.ts holds the same rule, so a mistyped link still opens its demo.
CAME_FROM = r"^[A-Za-z0-9._-]{1,64}$"
#: How long a visit is kept (maintainer 2026-12-28: 12 months), as the privacy page says.
KEPT = timedelta(days=365)
#: The most seconds one statement here may take, a wait for a locked table included: the count
#: must not hold up a demo that is opening, a control thread or the housekeeping pass.
AT_MOST_S = 1.0


async def record_open(org_id: str, demo: str, came_from: str) -> None:
    """A visitor's sandbox ``org_id`` of ``demo`` was opened from the demo page."""
    from provisa.api.admin.orgs_router import _admin_pool

    with request_deadline.within(AT_MOST_S):
        async with _admin_pool().acquire() as conn:
            await conn.execute_core(
                insert(demo_visits).values(
                    org_id=org_id, demo=demo, came_from=came_from, opened_at=datetime.now(UTC)
                )
            )


async def record_query(org_id: str) -> None:
    """A query was run in the visit to ``org_id``: its first is kept. A sandbox the deployment
    opened itself has no visit, and nothing is written."""
    from provisa.api.admin.orgs_router import _admin_pool

    with request_deadline.within(AT_MOST_S):
        async with _admin_pool().acquire() as conn:
            await conn.execute_core(
                update(demo_visits)
                .where(demo_visits.c.org_id == org_id, demo_visits.c.queried_at.is_(None))
                .values(queried_at=datetime.now(UTC))
            )


async def forget_old() -> None:
    """Delete the visits older than :data:`KEPT`."""
    from provisa.api.admin.orgs_router import _admin_pool

    with request_deadline.within(AT_MOST_S):
        async with _admin_pool().acquire() as conn:
            await conn.execute_core(
                delete(demo_visits).where(demo_visits.c.opened_at < datetime.now(UTC) - KEPT)
            )
