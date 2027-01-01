# Copyright (c) 2026 Kenneth Stott
# Canary: ef7c0e12-c744-420b-b297-89505507bd69
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``apply_cdc_events``'s row-materialize branch (REQ-1865, design doc section 5).

For a ``row_materialize`` table, an incoming CDC batch is NOT applied via the ordinary
``materialize_exec.apply_cdc`` upsert-every-event path — that would eagerly insert rows nothing has
queried yet, which constraint 2 forbids. Instead: filter events to PKs ALREADY present in the row
cache (a bounded existence check), and for exactly those already-cached keys post one
``row_refresh`` event (payload ``{"keys": [...]}``) to the event-substrate outbox
(``provisa.events.queue``). The actual re-fetch never runs inline here — it runs later, out-of-band,
through ``provisa.events.row_materialize_lifecycle.process_row_refresh_events`` (section 6b: the
fetch is a real network round trip to the live source and must not sit on the CDC ingestion path).
An event for a key NOT already cached is dropped before any post — never triggers a fetch, never
inserted (constraint 2: never eager, never a background prefetch of a key nothing has asked for)."""

from __future__ import annotations

from typing import Any


#: The claim lane a ``row_refresh`` event is fanned to beside its table's node (an event-queue
#: key, not SQL).
_CLAIM_LANE = "::row_refresh"


def row_refresh_claim_node(node: str) -> str:
    """The ``event_status.dependent_table`` claim key a ``row_refresh`` event fans out to --
    DELIBERATELY NOT the bare physical node string.

    A row_materialize table's own ordinary whole-table federation strategy can independently
    resolve to MATERIALIZED (design doc section 3a: row_materialize does not suppress the
    is_stale / replica-build fallback), in which case ``provisa.events.boot.
    build_source_node_spec`` registers a plain ``SourceTableProcessor`` under the EXACT SAME
    node string this module uses (``events.nodes.source_node``, the same key
    ``land_lock``/``ensure_resident`` use). ``queue.claim`` claims ALL pending unclaimed work
    for a ``dependent_table`` regardless of ``event_type`` -- it has no event-type filter. If a
    ``row_refresh`` event were fanned to the bare node, whichever processor's tick fires first
    (the ordinary source processor or this mechanism's background drain) claims it indiscriminately:
    the ordinary processor's ``handle()`` has no notion of a ``{"keys": [...]}`` payload and would
    either drop it or misinterpret it as a plain refresh trigger, silently completing the claim
    without ever calling ``ensure_rows_resident`` -- and conversely this mechanism's own claim could
    steal an ordinary ``delta``/``replace`` event meant for the whole-table path, skipping a real
    refresh cycle. Fanning to a NAMESPACED pseudo-node (this function's output) instead of the bare
    node gives row_refresh its own claim lane that can never collide with the table's ordinary
    processor, while ``post_event``'s own ``source_table=node`` (the event's provenance, not its
    claim key) still names the real table for audit/debugging."""
    return node + _CLAIM_LANE


def _event_keys(events: list, pk_columns: list[str]) -> list[tuple[Any, ...]]:
    return [tuple(getattr(ev, "row", {}).get(pk) for pk in pk_columns) for ev in events]


async def handle_row_materialize_cdc(
    state: Any,
    *,
    pk_columns: list[str],
    events: list,
    node: str,
) -> dict[str, int]:
    """Filter ``events``, changes to the rows of the table at ``node``, to already-cached PKs and
    post one ``row_refresh`` event naming them. The keys are looked for where the reads look for
    them: the row cache of the version of its source's connection in force (REQ-1914), on either
    kind of store. A table that is not replicated row by row on this engine has none.

    Returns ``{"cached": n_already_cached, "dropped": n_not_cached}`` — never ``{"upsert",
    "delete"}`` counts, because nothing is written to the row cache here; the write happens later,
    when the background processor calls ``ensure_rows_resident(force=True)``."""
    db = getattr(state, "tenant_db", None)
    engine = getattr(state, "federation_engine", None)
    if db is None or engine is None:
        return {"cached": 0, "dropped": len(events)}

    keys = _event_keys(events, pk_columns)
    if not keys:
        return {"cached": 0, "dropped": 0}

    from provisa.federation.query_residency import (
        _ensure_and_read_row_cache,
        _node,
        active_row_materialize_tables,
        row_cache_address,
        row_cache_version,
    )
    from provisa.federation.registry_view import registered_sources
    from provisa.federation.residency import resolve_landing_args

    table = next((t for t in await active_row_materialize_tables(state) if _node(t) == node), None)
    if table is None:
        return {"cached": 0, "dropped": len(keys)}
    source = {s.id: s for s in await registered_sources(state)}[table.source_id]
    backend = engine.engine.backend
    address = row_cache_address(
        state,
        backend,
        source_id=source.id,
        schema_name=table.schema_name,
        table_name=table.table_name,
        version=row_cache_version(state, source.id),
    )
    _cache_table, already_cached = await _ensure_and_read_row_cache(
        engine,
        backend,
        state,
        address.schema,
        address.table,
        resolve_landing_args(source, table, platform=backend.dialect).columns,
        pk_columns,
        keys,
    )

    if not already_cached:
        return {"cached": 0, "dropped": len(keys)}

    from provisa.events import queue

    async with db.acquire() as conn:
        event_id = await queue.post_event(
            conn,
            source_table=node,
            event_type="row_refresh",
            payload={"keys": [list(k) for k in already_cached]},
        )
        # Fan to the NAMESPACED pseudo-node (row_refresh_claim_node's own docstring explains why
        # the bare node would collide with this table's ordinary whole-table processor's claim).
        await queue.fan_out(conn, event_id, [row_refresh_claim_node(node)])

    return {"cached": len(already_cached), "dropped": len(keys) - len(already_cached)}
