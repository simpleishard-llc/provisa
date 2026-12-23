# Copyright (c) 2026 Kenneth Stott
# Canary: 325aa5de-d75e-4635-9aaf-07d45558f838
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo template's materialized views, built while it is prepared, so every sandbox opened from it
is handed them built (REQ-2006, amended 2026-11-30; demo_replicas.copy_built_views_to_sandbox).

A view is built when a table it reads changes, and otherwise at its first poll, a whole refresh
interval after the start. A template's replicas are copied from its bundle's seed and its other
tables are read where they are, so nothing it reads changes: it was ready, and its sandboxes were
opened, with its views never built. Each was read through its SQL meanwhile, the right rows read
from its sources."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from graphlib import TopologicalSorter
from typing import Any

#: How often a view another builder holds is asked after.
_POLL_S = 1.0


async def build_view(org_id: str, mv_id: str) -> None:
    """Build the template's materialized view ``mv_id`` now; a failed build is recorded on the view
    (mv.refresh.refresh_mv), where whoever waits for it reads it."""
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.mv.refresh import refresh_mv

    token = set_current_org(org_id)
    try:
        assert state.federation_engine is not None
        mv = state.mv_registry.get(mv_id)
        if mv is None:
            raise LookupError(f"view {mv_id!r} is kept here and not registered")
        await refresh_mv(
            state.federation_engine,
            mv,
            state.mv_registry,
            store=state.model_db,
            ledger=state.tenant_db,
        )
    finally:
        reset_current_org(token)


async def build_views(org_id: str, config: Any) -> list[str]:
    """Build every view a sandbox of the template is handed built: those of its configuration
    (demo_replicas.built_view_tables), each after the views it reads, and its library's tables
    (REQ-2282). The ones that are not built at the end, each with why."""
    from provisa.api.app import state
    from provisa.api.demo_replicas import built_view_tables
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.entities import views as entity_views
    from provisa.reference_library.domain_tables import first_builds, owned_builds

    token = set_current_org(org_id)
    try:
        await first_builds(state)
        # REQ-2281: its entity views (owned reads, checked with the library's tables below) are
        # the entity machinery's to build, not the library's.
        await entity_views.first_builds(state)
        unresolved: dict[str, str] = {}
        ids = set(built_view_tables(config))
        for mv_id in _inputs_first(state, ids, unresolved):
            await build_view(org_id, mv_id)
        ids |= {mv.id for mv in owned_builds(state)}
        return await _unbuilt(state, ids, unresolved)
    finally:
        reset_current_org(token)


def _inputs_first(state: Any, ids: set[str], unresolved: dict[str, str]) -> list[str]:
    """``ids`` with each view after those it reads. One whose inputs do not resolve against the
    model is left out, and named in ``unresolved`` with the reason."""
    from provisa.events.nodes import lineage_graph, view_node

    def refuse(mv: Any, why: Exception) -> None:
        unresolved[mv.id] = str(why)

    views = state.mv_registry.get_enabled()
    by_node = {view_node(mv): mv.id for mv in views}
    order = TopologicalSorter(lineage_graph(views, state, refuse)).static_order()
    return [by_node[node] for node in order if by_node.get(node) in ids]


async def _unbuilt(state: Any, ids: set[str], unresolved: dict[str, str]) -> list[str]:
    """Those of ``ids`` this org's record does not hold as built, each with why, once no other
    builder (the event loop, the build's after-answer pass) holds one of them."""
    from sqlalchemy import select

    from provisa.core.schema_org import mv_build_state

    if not ids:
        return []
    while True:
        async with state.tenant_db.acquire() as conn:
            rows = (
                await conn.execute_core(
                    select(
                        mv_build_state.c.mv_id,
                        mv_build_state.c.status,
                        mv_build_state.c.lease_until,
                    ).where(mv_build_state.c.mv_id.in_(sorted(ids)))
                )
            ).fetchall()
        now = datetime.now(UTC)
        if not any(r.status == "refreshing" and r.lease_until > now for r in rows):
            break
        await asyncio.sleep(_POLL_S)
    recorded = {r.mv_id: r.status for r in rows}
    fresh = {mv_id for mv_id, status in recorded.items() if status == "fresh"}
    out = []
    for mv_id in sorted(ids - fresh):
        mv = state.mv_registry.get(mv_id)
        if mv is None:
            why = "not registered"
        else:
            why = unresolved.get(mv_id) or mv.last_error or recorded.get(mv_id, "no build recorded")
        out.append(f"{mv_id}: {why}")
    return out
