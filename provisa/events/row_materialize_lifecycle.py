# Copyright (c) 2026 Kenneth Stott
# Canary: b89cbfec-503e-45be-9d1b-d5525b790865
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Out-of-band lifecycle for row-materialize tables (REQ-1865, design doc sections 6b/6c).

Two independent mechanisms, both taking each candidate key's ``row_lock`` so they never race a
query-driven fetch (or each other) on the same key:

- ``process_row_refresh_events`` claims ``row_refresh`` events posted by
  ``provisa.federation.row_materialize_cdc.handle_row_materialize_cdc`` (the same claim/heartbeat/
  complete shape ``provisa.events.queue``'s own docstring describes for a TABLE PROCESSOR) and is
  the ONE place that actually calls ``ensure_rows_resident(force=True)`` for a CDC batch's
  already-cached keys.
- ``reap_expired_rows`` is a periodic batched ``DELETE`` of rows expired past an operator-set
  ``reap_grace_period`` — storage hygiene only, never freshness enforcement (that's ``_row_expires_
  at``, checked on every touch by ``ensure_rows_resident``).

``wire_row_materialize_background`` registers both as APScheduler interval jobs on the SAME
embedded scheduler the rest of the event loop uses (``provisa.events.boot.register_runtime``), one
job pair per ``row_materialize`` table found in the registry at wiring time.

Why this is a standalone scheduling path rather than a ``TableProcessor`` subclass (a concrete
conflict, not a style preference): a ``row_materialize`` table's ORDINARY whole-table federation
strategy can independently resolve to ``Strategy.MATERIALIZED`` (design doc section 3a explicitly
requires this -- row_materialize does not suppress the whole-table fallback), in which case
``provisa.events.boot.build_source_node_spec`` already registers a plain ``SourceTableProcessor``
under that table's bare physical node string. ``provisa.events.queue.claim`` claims ALL pending
unclaimed ``event_status`` rows for a ``dependent_table`` with NO ``event_type`` filter -- it has no
way to hand a ``row_refresh`` event to one processor and a ``delta``/``replace`` event to another
sharing the same claim key. Registering a second ``TableProcessor`` for row_refresh under that
SAME node id would race the table's own ordinary processor: whichever's ``tick()`` fires first
claims indiscriminately, so a ``row_refresh`` event could be silently swallowed by a processor with
no notion of its ``{"keys": [...]}`` payload (never calling ``ensure_rows_resident``), or this
mechanism's own claim could steal an ordinary refresh event and skip a real whole-table land cycle.
Resolved not by hand-waving past it but by giving ``row_refresh`` its OWN claim lane: see
``provisa.federation.row_materialize_cdc.row_refresh_claim_node`` -- ``event_status.dependent_table``
for a ``row_refresh`` event is a namespaced pseudo-node (``f"{node}::row_refresh"``), never the bare
node a table's ordinary processor claims against, while the event's own ``source_table`` (pure
provenance, not a claim key) still names the real table. A full ``TableProcessor`` subclass would
ALSO have inherited the base loop's mandatory post-handle ``post_event``+``fan_out`` of a NEW change
event for the same node (``TableProcessor._process``'s unconditional ripple when ``handle()``
returns non-``None``) -- for row_refresh there is no further ripple to announce (nothing downstream
depends on "the row cache got refreshed" the way an MV depends on its source), so every drained
batch would need to return ``None`` (the framework's explicit no-ripple sentinel) rather than use
any of the shape/emit-outcome machinery a real subclass exists to use -- one more concrete signal
that this mechanism doesn't fit the shape the base class is built around.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

_PROCESSOR_NAME = "row_refresh"


async def _read_event_payloads(conn: Any, event_ids: list[int]) -> list[dict]:
    from sqlalchemy import select

    from provisa.core.schema_org import events

    if not event_ids:
        return []
    result = await conn.execute_core(select(events.c.payload).where(events.c.id.in_(event_ids)))
    return [row[0] or {} for row in result.fetchall()]


async def process_row_refresh_events(
    state: Any,
    *,
    node: str,
    source_id: str,
    schema_name: str,
    table_name: str,
    pk_columns: list[str],
) -> int:
    """Claim and drain every pending ``row_refresh`` event for ``node`` (one table's claim unit,
    on its OWN namespaced claim lane -- see ``row_refresh_claim_node``'s docstring for why this
    must not be the bare node), calling ``ensure_rows_resident(force=True)`` once for the union of
    every claimed event's keys. Returns the number of events completed. Best-effort: an ownership
    loss (a peer's claim CAS beat this one) just means fewer events complete this pass — the next
    tick tries again."""
    from provisa.compiler.pk_bounds import PkBound
    from provisa.events import queue
    from provisa.federation.query_residency import ensure_rows_resident
    from provisa.federation.row_materialize_cdc import row_refresh_claim_node

    db = getattr(state, "tenant_db", None)
    if db is None:
        return 0

    claim_node = row_refresh_claim_node(node)
    now = datetime.now(timezone.utc)
    async with db.acquire() as conn:
        event_ids = await queue.claim(
            conn, dependent_table=claim_node, processor_name=_PROCESSOR_NAME, now=now
        )
        if not event_ids:
            return 0
        payloads = await _read_event_payloads(conn, event_ids)

    keys: set[tuple[Any, ...]] = set()
    for payload in payloads:
        for key in payload.get("keys", []):
            keys.add(tuple(key))

    if keys:
        bound = PkBound(
            source_id=source_id,
            schema_name=schema_name,
            table_name=table_name,
            pk_columns=tuple(pk_columns),
            values=tuple(keys),
        )
        # No reader: a CDC-driven refresh re-fetches the already-cached keys (force=True), so no
        # reader's TTL is consulted (REQ-1907).
        await ensure_rows_resident(state, [bound], reader_role=None, force=True)

    completed = 0
    async with db.acquire() as conn:
        for event_id in event_ids:
            ok = await queue.complete(
                conn,
                event_id=event_id,
                dependent_table=claim_node,
                processor_name=_PROCESSOR_NAME,
                now=now,
            )
            if ok:
                completed += 1
    return completed


async def reap_expired_rows(
    state: Any,
    *,
    node: str,
    schema_name: str,
    table_name: str,
    pk_columns: list[str],
    reap_grace_period: float,
    batch_size: int,
) -> int:
    """Delete rows expired past ``reap_grace_period`` (operator-set, section 6c — this mechanism
    never auto-derives a value), through the store's one write face
    (``query_residency.reap_row_cache``). A row goes once it is older than the longest TTL any
    reader accepts now, and past the one it was landed under, each by at least the grace period;
    the record of the fetch that brought it goes with it. Nothing of a table that never expires is
    deleted (REQ-2031). Returns the count deleted."""
    from datetime import timedelta

    from provisa.core.cache_ttl import NEVER_EXPIRES
    from provisa.federation.query_residency import (
        _row_cache_ttls,
        reap_row_cache,
        row_cache_address,
        row_cache_version,
    )
    from provisa.federation.registry_view import registered_sources, registered_tables
    from provisa.federation.residency import resolve_landing_args

    engine = getattr(state, "federation_engine", None)
    backend = getattr(getattr(engine, "engine", None), "backend", None)
    if engine is None or backend is None:
        return 0

    tables_by_name = {t.table_name: t for t in await registered_tables(state)}
    table = tables_by_name.get(table_name)
    if table is None:
        return 0
    sources_by_id = {s.id: s for s in await registered_sources(state)}
    source = sources_by_id.get(table.source_id)
    if source is None:
        return 0

    _reader_ttl, horizon = _row_cache_ttls(table, source, None)
    if horizon == NEVER_EXPIRES:
        return 0
    expired_before = datetime.now(timezone.utc) - timedelta(seconds=reap_grace_period)
    address = row_cache_address(
        state,
        backend,
        source_id=source.id,
        schema_name=schema_name,
        table_name=table_name,
        version=row_cache_version(state, source.id),
    )
    return await reap_row_cache(
        engine,
        backend,
        state,
        address.schema,
        address.table,
        resolve_landing_args(source, table, platform=backend.dialect).columns,
        pk_columns,
        node=node,
        landed_before=expired_before - timedelta(seconds=horizon),
        expired_before=expired_before,
        batch_size=batch_size,
    )


async def wire_row_materialize_background(
    scheduler: Any,
    *,
    state: Any,
    log: Any,
    tick_seconds: int = 5,
    reap_interval_seconds: int = 300,
    reap_grace_period: float,
    reap_batch_size: int = 1000,
) -> int:
    """Register the row_refresh drain + reaper sweep as APScheduler interval jobs, one pair per
    ``row_materialize`` table currently in the registry. ``reap_grace_period``/``reap_batch_size``/
    ``reap_interval_seconds`` are ordinary operator-set config (section 6c) — no default here is
    derived from any assumption about a deployment's source characteristics; the caller supplies
    them from config. Returns the number of tables wired. Best-effort: a table whose source can no
    longer be resolved is skipped and logged, never aborts wiring for every other table."""
    from apscheduler.triggers.interval import IntervalTrigger

    from provisa.core.org_ids import runs_jobs_of
    from provisa.core.request_context import (
        require_current_org,
        reset_current_org,
        set_current_org,
    )
    from provisa.events.nodes import source_node
    from provisa.federation.query_residency import row_materialized_tables_by_name

    # REQ-1266: wired for the org bound now (the boot's, or the runtime build's); each fire binds
    # it again -- a scheduled job fires with nothing bound -- and the job ids carry it, so one
    # org's wiring never replaces another's.
    org_id = require_current_org()
    if not runs_jobs_of(org_id):
        # REQ-2006: on the sandbox tier, the deployment's refresh queue and expired rows are its
        # API's: drained here, a queued refresh would land in this tier's store.
        return 0
    db = getattr(state, "tenant_db", None)
    engine = getattr(state, "federation_engine", None)
    if db is None or engine is None:
        return 0

    row_tables = await row_materialized_tables_by_name(state)
    wired = 0
    for table_name, table in row_tables.items():
        node = source_node(table.source_id, table.schema_name, table.table_name)
        pk_columns = [c.name for c in table.columns if c.is_primary_key]
        if not pk_columns:
            log.warning("row-materialize %s: no primary key column — skipping wiring", node)
            continue

        async def _refresh(
            _node: str = node,
            _sid: str = table.source_id,
            _schema: str = table.schema_name,
            _table: str = table_name,
            _pk: list[str] = pk_columns,
        ) -> None:
            token = set_current_org(org_id)
            try:
                await process_row_refresh_events(
                    state,
                    node=_node,
                    source_id=_sid,
                    schema_name=_schema,
                    table_name=_table,
                    pk_columns=_pk,
                )
            finally:
                reset_current_org(token)

        async def _reap(
            _node: str = node,
            _schema: str = table.schema_name,
            _table: str = table_name,
            _pk: list[str] = pk_columns,
        ) -> None:
            token = set_current_org(org_id)
            try:
                await reap_expired_rows(
                    state,
                    node=_node,
                    schema_name=_schema,
                    table_name=_table,
                    pk_columns=_pk,
                    reap_grace_period=reap_grace_period,
                    batch_size=reap_batch_size,
                )
            finally:
                reset_current_org(token)

        scheduler.add_job(
            _refresh,
            trigger=IntervalTrigger(seconds=tick_seconds),
            id=f"row_materialize:refresh:{node}:org_{org_id}",
            replace_existing=True,
        )
        scheduler.add_job(
            _reap,
            trigger=IntervalTrigger(seconds=reap_interval_seconds),
            id=f"row_materialize:reap:{node}:org_{org_id}",
            replace_existing=True,
        )
        wired += 1
    return wired
