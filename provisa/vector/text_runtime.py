# Copyright (c) 2026 Kenneth Stott
# Canary: 6d4919a6-62a8-4db8-8ae7-e2723fc8866d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ``natural_language`` embeddings in a running org (REQ-427, REQ-2282).

* :func:`tag_changed` -- the tag hook: tagging a column declares its companion table and starts
  embedding it in the background, removing the tag drops it.
* :func:`table_registered` -- the registration hook: a table that comes with the tag starts too.
* :func:`configuration_applied` -- the same for the tables a configuration loads.
* :func:`refresh_all` -- one refresh of every companion: reconciled against the tags (any route
  that removed a tag or a table is caught here), then the rows new or changed since the last one
  read and embedded (:mod:`provisa.vector.text_refresh`). Run by the scheduler every
  :data:`REFRESH_MINUTES` per org (:func:`register_org`).
* :func:`clean_up_all` -- the embeddings of rows deleted at their source removed, each column
  every :data:`CLEANUP_HOURS`: a job of its own.
* :func:`rows_changed` -- the rows a table's change events named, noted for the next refresh.
* :func:`check_command` -- the built-in ``provisa.check_embeddings(table_id)``: a full check of one
  table, every text read. A trigger that calls it is the table's own schedule of it.
* :func:`embedding_progress` -- how much of each column is embedded and how its edits are
  followed, at any time.

A refresh and a cleanup of one column never run at once, in this process or another: each holds
the column (:func:`provisa.vector.text_runs.held`), and a refresh is recorded on its row.

How a table's texts are read is :mod:`provisa.vector.text_rows`. A table with no key is not
embedded; ``search_text`` lists it as not searched.
"""

# Requirements: REQ-427, REQ-428, REQ-2282

from __future__ import annotations

import asyncio
import functools
import logging
import threading
import time
from collections import Counter
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from sqlglot import exp
from starlette.exceptions import HTTPException

from provisa.core import request_deadline
from provisa.vector import text_embedding as companions
from provisa.vector import text_runs
from provisa.vector.similarity import lower
from provisa.vector.text_embedding import (
    Companion,
    Progress,
    declare,
    drop,
    drop_outdated,
    progress,
    reconcile,
)
from provisa.vector.text_refresh import Asking, RefreshHalted, clean_up, new_batch, refresh
from provisa.vector.text_rows import REASON, TableRead, column_texts, table_reads, value_of

if TYPE_CHECKING:
    import pyarrow as pa

    from provisa.core.database import Connection
    from provisa.entities.text.scope import ScanTarget
    from provisa.vector.text_search import NotSearched, SearchColumn

log = logging.getLogger(__name__)

JOB_ID = "text-embeddings"
#: How often each org's companions are refreshed.
REFRESH_MINUTES = 15
CLEANUP_JOB_ID = "text-embeddings-cleanup"
#: How long after one cleanup of a column its next is due. The job looks for what is due every
#: hour, so a restart does not start the wait again and a cleanup that failed is tried again.
CLEANUP_HOURS = 24
_CLEANUP_LOOKS_MINUTES = 60
#: The refreshes asked for and not begun, by (org, env): the table (None: every one) and whether
#: every text is read. Whichever job is doing them here goes on until none is left, so a column
#: that takes hours to embed keeps no other worker waiting.
_ASKED: dict[tuple[str, str], dict[int | None, bool]] = {}
#: Held by the job doing what is asked, by (org, env). It orders this process's asks and guards no
#: column: that is ``text_runs.held``'s, across processes.
_DOING: dict[tuple[str, str], threading.Lock] = {}
#: The orgs and environments whose companions this process found to have the columns it writes.
_LAID_OUT: set[tuple[str, str]] = set()
#: How long a full check waits before it asks again for a column another job holds.
FULL_CHECK_AGAIN_S = 60.0


class MaterializationStore:
    """The org's materialization store, as the entity hubs and link tables are written to it
    (``provisa.api._entity_tables.entity_store``): each statement a tree (REQ-913).
    ``pgvector``: its statements run on a PostgreSQL that holds pgvector, so a ranking of vectors
    is written for it."""

    def __init__(self, inner: Any, *, pgvector: bool) -> None:
        self._inner = inner
        self._pgvector = pgvector

    def table(self, schema_name: str, table_name: str) -> "exp.Table":
        return self._inner.table(schema_name, table_name)

    def schema(self, schema_name: str) -> "exp.Table":
        return self._inner.schema(schema_name)

    async def run(self, statement: "exp.Expr") -> None:
        await self._inner.run(statement)

    async def read(self, statement: "exp.Expr") -> list[tuple]:
        if self._pgvector:
            statement = lower(statement, "postgres", pgvector=True)
        return await self._inner.read(statement)

    async def exists(self, schema_name: str, table_name: str) -> bool:
        """Whether the store holds the table, from its own catalog."""
        from provisa.entities.runner import StoreTable

        return await self._inner.exists(StoreTable(schema_name, table_name))

    async def columns(self, schema_name: str, table_name: str) -> list[str] | None:
        """The table's column names; None where it does not stand."""
        from provisa.entities.runner import StoreTable

        return await self._inner.columns(StoreTable(schema_name, table_name))

    @property
    def takes_arrow(self) -> bool:
        return self._inner.takes_arrow

    async def load(
        self,
        schema_name: str,
        table_name: str,
        columns: Sequence[tuple[str, str]],
        batch: "pa.RecordBatch",
    ) -> None:
        await self._inner.load(schema_name, table_name, columns, batch)


def companion_store(state: Any) -> MaterializationStore:
    from provisa.api._entity_tables import entity_store

    runtime = state.federation_engine
    # A store written through a broker is DuckDB's, whatever engine reads it.
    pgvector = runtime.mv_store_broker() is None and runtime.engine.backend.holds_vectors
    return MaterializationStore(entity_store(state, REASON), pgvector=pgvector)


def companion_of(target: "ScanTarget") -> Companion:
    return Companion(target.table_id, target.domain_id, target.table_name, target.column_name)


async def declared_keys(conn: "Connection", table_ids: list[int]) -> dict[int, list[str]]:
    """Each table's declared key columns, in column order; a table with none is absent."""
    from sqlalchemy import select

    from provisa.core.schema_org import table_columns

    if not table_ids:
        return {}
    rows = (
        await conn.execute_core(
            select(table_columns.c.table_id, table_columns.c.column_name)
            .where(table_columns.c.table_id.in_(table_ids) & table_columns.c.is_primary_key)
            .order_by(table_columns.c.table_id, table_columns.c.id)
        )
    ).fetchall()
    out: dict[int, list[str]] = {}
    for r in rows:
        out.setdefault(int(r.table_id), []).append(str(r.column_name))
    return out


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


async def tag_changed(  # REQ-2282
    state: Any, table_id: int, column_name: str, *, assigned: bool
) -> None:
    """The tag hook: a ``natural_language`` tag put on (``assigned``) or taken off column
    ``column_name`` of table ``table_id``. Putting it on declares the column's companion and
    starts embedding its rows in the background; taking it off drops it."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables

    async with state.model_db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(registered_tables.c.domain_id, registered_tables.c.table_name).where(
                    registered_tables.c.id == table_id
                )
            )
        ).fetchone()
    assert row is not None, f"tagged table {table_id} is registered"
    companion = Companion(table_id, str(row.domain_id), str(row.table_name), column_name)
    store = companion_store(state)
    if assigned:
        await declare(store, companion)
        start(state, table_id)
    else:
        await drop(store, companion)
        await text_runs.forget(state, [(table_id, column_name)])


async def table_registered(state: Any, pool: Any, table_id: int) -> None:  # REQ-2282
    """The registration hook: a table saved with a ``natural_language`` column has it embedded in
    the background from then on."""
    from sqlalchemy import select

    from provisa.core.schema_org import tag_assignments
    from provisa.entities.text.scope import SCAN_TAG

    async with pool.acquire() as conn:
        tagged = (
            await conn.execute_core(
                select(tag_assignments.c.column_name)
                .where(
                    tag_assignments.c.base_tag_id == SCAN_TAG,
                    tag_assignments.c.object_type == "column",
                    tag_assignments.c.table_id == table_id,
                )
                .limit(1)
            )
        ).fetchone()
    if tagged is not None:
        start(state, table_id)


async def configuration_applied(state: Any) -> bool:  # REQ-2282
    """The configuration's registration hook: every ``natural_language`` column of the tables it
    loaded has its companion declared, as a table registered in the admin does, so it can be
    searched at once. Whether there is one; the caller starts its embedding, or leaves it to the
    org's next scheduled refresh."""
    from provisa.entities.text.scope import load_targets

    async with state.model_db.acquire() as conn:
        tagged = await load_targets(conn)
    if tagged:
        await _reconcile(state, companion_store(state), tagged)
    return bool(tagged)


def start(state: Any, table_id: int | None, *, full: bool = False) -> None:  # REQ-2282
    """Start a refresh of table ``table_id``'s companions (None: every table's) in the
    background, a ``full`` check of every text when asked; the caller never waits for it."""
    from provisa.core.connection_loop import spawn_background

    _ask(table_id, full=full)
    of = "every_table" if table_id is None else f"table_{table_id}"
    spawn_background(_do_asked(state), name=f"{JOB_ID}:{of}")


def _bound() -> tuple[str, str]:
    from provisa.core.request_context import active_env, require_current_org

    return require_current_org(), active_env()


def _ask(table_id: int | None, *, full: bool) -> None:
    asked = _ASKED.setdefault(_bound(), {})
    asked[table_id] = full or asked.get(table_id, False)


async def _do_asked(state: Any) -> None:
    """Do the refreshes asked for, unless a job is doing them now: it does these when it ends.
    One that fails does not stop the rest; the first failure is raised after them."""
    key = _bound()
    asked, lock = _ASKED.setdefault(key, {}), _DOING.setdefault(key, threading.Lock())
    failure: Exception | None = None
    # Looked at again after each release: what was asked while the lock was held is seen here.
    while asked:
        with request_deadline.holding(lambda: lock.acquire(blocking=False), lock.release) as mine:
            if not mine:
                break
            try:
                table_id, full = asked.popitem()
                await refresh_all(state, table_id=table_id, full=full)
            except Exception as exc:
                log.exception("natural_language embeddings: a refresh failed")
                failure = failure or exc
    if failure is not None:
        raise failure


async def _reads(
    state: Any, conn: "Connection", targets: "Sequence[ScanTarget]"
) -> dict[int, TableRead]:
    """How each target's table is read; one with no declared key is absent. A table whose change
    events Provisa lands by key is followed by them."""
    from provisa.events.push_wiring import tables_landed_by_key

    reads = await table_reads(conn, sorted({t.table_id for t in targets}))
    by_events = await tables_landed_by_key(state, conn, set(reads))
    return {
        table_id: replace(read, edits=companions.BY_EVENTS) if table_id in by_events else read
        for table_id, read in reads.items()
    }


async def _reconcile(state: Any, store: Any, tagged: "Sequence[ScanTarget]") -> int:
    """Declare and drop companions as the tags say; how many were dropped, their rows with them.
    The first in a process also replaces those an earlier version of Provisa made with other
    columns (:func:`drop_outdated`)."""
    key = _bound()
    if key not in _LAID_OUT:
        await drop_outdated(store)
        _LAID_OUT.add(key)
    dropped = await reconcile(store, [companion_of(t) for t in tagged])
    await text_runs.forget(state, [(c.table_id, c.column_name) for c in dropped])
    return len(dropped)


async def refresh_all(  # REQ-427, REQ-428, REQ-2282
    state: Any,
    *,
    table_id: int | None = None,
    only: frozenset[text_runs.Column] | None = None,
    full: bool = False,
) -> dict[str, int]:
    """Reconcile the companions with the ``natural_language`` tags and refresh each (those of
    table ``table_id``, and each of ``only``, when given), every text read on a ``full`` check;
    counts of what was done. A paused column, and one another job holds, is left
    (:mod:`provisa.vector.text_runs`); a full check of one that is held is asked for again."""
    from provisa.core.connection_loop import spawn_after
    from provisa.api.mcp.tools import resolve_embedding_model
    from provisa.entities.text.scope import load_targets
    from provisa.vector.providers import batch_limits, get_provider

    async with state.model_db.acquire() as conn:
        tagged = await load_targets(conn)
        targets = [t for t in tagged if table_id is None or t.table_id == table_id]
        reads = await _reads(state, conn, targets)
    store = companion_store(state)
    dropped = await _reconcile(state, store, tagged)
    counts = {"columns": len(targets), "dropped": dropped, "embedded": 0, "refused": 0}
    counts["removed"] = 0
    counts["keyless"] = sum(1 for t in targets if t.table_id not in reads)
    due = await text_runs.due(state, [t for t in targets if t.table_id in reads], only)
    if not due:
        return counts
    async with text_runs.failing(state, due):
        model = await resolve_embedding_model(state, purpose="natural_language embeddings")
        provider = get_provider(model.provider)

    async def embed(texts: list[str]) -> list[list[float]]:
        return await provider.embed(texts, model)

    asking = Asking(
        model_id=model.id,
        dimensions=model.dimensions,
        embed=embed,
        limits=batch_limits(model),
        at_once=model.concurrent_requests,
    )
    for target in due:
        companion = companion_of(target)
        # A library section is the same text in each domain it relates to.
        shared = [companion_of(t) for t in tagged if t.sections and t != target]
        refreshing = functools.partial(
            refresh,
            store,
            companion,
            column_texts(state, target, reads[target.table_id]),
            asking,
            now=_now,
            shared=shared if target.sections else (),
            full=full,
        )
        outcome = await text_runs.recorded(state, target, refreshing)
        if outcome is None:  # paused, or another job is at it
            column = text_runs.column_of(target)
            if full and not await text_runs.is_paused(state, column):
                # What holds the column does not read every text for it: no other refresh would.
                spawn_after(
                    FULL_CHECK_AGAIN_S,
                    refresh_all(state, only=frozenset({column}), full=True),
                    name=f"{JOB_ID}:check_{column[0]}.{column[1]}",
                )
            continue
        if outcome.refused:
            log.warning(
                "%s: the service of model %s refused %d texts; embeddings.refused says why",
                target.source_ref,
                model.id,
                outcome.refused,
            )
        counts["embedded"] += outcome.embedded
        counts["refused"] += outcome.refused
        counts["removed"] += outcome.removed
    return counts


async def clean_up_all(state: Any) -> dict[str, int]:  # REQ-2282
    """Remove the embeddings of rows their tables no longer have, for each column whose last
    cleanup was :data:`CLEANUP_HOURS` ago; how many, by column. A table that cannot be read, or
    answers no text at all, removes nothing: its column's status says so, and the others go on. A
    column another job holds is left to the next look."""
    from provisa.entities.text.scope import load_targets

    removed: dict[str, int] = {}
    async with state.model_db.acquire() as conn:
        targets = await load_targets(conn)
        reads = await _reads(state, conn, targets)
    store = companion_store(state)
    await _reconcile(state, store, targets)
    followed = await companions.following(store)
    for target in targets:
        c = companion_of(target)
        now = followed.get((c.domain_id, c.table_name, c.column_name))
        if target.table_id not in reads or now is None or not _due(now.cleaned_at):
            continue
        texts = column_texts(state, target, reads[target.table_id])
        try:
            async with text_runs.held(state, text_runs.column_of(target)) as hold:
                if hold is None:
                    continue
                removed[target.source_ref] = await clean_up(
                    store, c, texts, now=_now, halted=functools.partial(_lost, hold)
                )
        except RefreshHalted:
            log.info("%s: another job took the column; its cleanup is due still", target.source_ref)
        except (
            Exception
        ):  # allow-ble: one table's failed cleanup, kept on its status, does not stop the others'
            log.exception("%s: no embedding of a deleted row was removed", target.source_ref)
    return removed


async def _lost(hold: text_runs.Hold) -> bool:
    return not await hold.kept()


def _due(cleaned_at: datetime | str | None) -> bool:
    if cleaned_at is None:
        return True
    at = datetime.fromisoformat(cleaned_at) if isinstance(cleaned_at, str) else cleaned_at
    if at.tzinfo is None:  # stored in UTC (_now)
        at = at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - at >= timedelta(hours=CLEANUP_HOURS)


async def rows_changed(  # REQ-2282
    state: Any, key: tuple[str, str, str], rows: Sequence[dict[str, Any]]
) -> None:
    """Note that ``rows`` of the table ``key`` (source id, schema, name) were added, changed or
    deleted: the next refresh reads those rows by their keys. ``rows`` hold at least the table's
    key columns. A table with no ``natural_language`` column notes nothing."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables, table_columns, tag_assignments
    from provisa.entities.text.scope import SCAN_TAG

    source_id, schema_name, table_name = key
    async with state.model_db.acquire() as conn:
        tagged = (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.domain_id,
                    tag_assignments.c.column_name,
                )
                .select_from(
                    tag_assignments.join(
                        registered_tables, registered_tables.c.id == tag_assignments.c.table_id
                    )
                )
                .where(
                    tag_assignments.c.base_tag_id == SCAN_TAG,
                    tag_assignments.c.object_type == "column",
                    registered_tables.c.source_id == source_id,
                    registered_tables.c.schema_name == schema_name,
                    registered_tables.c.table_name == table_name,
                )
            )
        ).fetchall()
        if not tagged:
            return
        key_columns = (
            await conn.execute_core(
                select(table_columns.c.column_name, table_columns.c.data_type)
                .where(table_columns.c.table_id == tagged[0].id, table_columns.c.is_primary_key)
                .order_by(table_columns.c.id)
            )
        ).fetchall()
    if not key_columns:
        return  # a table with no key is not embedded
    keys = dict.fromkeys(
        companions.row_key([value_of(str(row[c.column_name]), c.data_type) for c in key_columns])
        for row in rows
    )
    store, noted = companion_store(state), new_batch()
    for t in tagged:
        companion = Companion(int(t.id), str(t.domain_id), table_name, str(t.column_name))
        await companions.note_changed(store, companion, list(keys), noted=noted)


async def check_command(args: dict, state: Any, role: str) -> list[dict]:  # REQ-2282
    """The built-in ``provisa.check_embeddings(table_id)``: a full check of one table's
    ``natural_language`` columns started as the caller, who needs the table editor's right. A
    paused column is not started."""
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.api.data_change_commands import caller_request
    from provisa.entities.text.scope import load_targets

    require_capability_request(await caller_request(state, role), "table_registration")
    table_id = int(args["table_id"])
    async with state.model_db.acquire() as conn:
        targets = [t for t in await load_targets(conn) if t.table_id == table_id]
    if not targets:
        raise ValueError(f"table {table_id} has no column tagged natural_language to check")
    due = await text_runs.due(state, targets, None)
    if due:
        start(state, table_id, full=True)
    return [{"column": t.column_name, "started": t in due} for t in targets]


async def embedding_progress(  # REQ-2282
    state: Any, *, only: "set[Companion] | None" = None
) -> list[Progress]:
    """How much of each ``natural_language`` column of the bound org (of ``only``, when given) is
    embedded, as a refresh under way has it now, how its edits are followed and what its last
    cleanup did; a column no refresh has reached is absent."""
    return await progress(companion_store(state), only=only)


#: REQ-2282 (ESTIMATE): a refresh that embedded fewer texts than this measures its reads of the
#: source, not the service: it is left out of the measured rate.
MEASURED_FROM = 100
#: REQ-2282 (ESTIMATE): the rate a first run is estimated at before any refresh by the org's model
#: has measured one. The requirement asks for a stated assumption there, shown as one
#: (``EmbeddingRate.measured`` False); it is about what a hosted service and the store wrote at in
#: the measurements of text-embed-batches.
ASSUMED_TEXTS_PER_SECOND = 100.0


@dataclass(frozen=True)
class EmbeddingRate:  # REQ-2282
    """The texts ``model`` embeds a second: as its refreshes measured it (``measured``), or the
    stated assumption before any has."""

    model: str
    per_second: float
    measured: bool


async def embedding_rate(state: Any, model_id: str) -> EmbeddingRate:  # REQ-2282
    """The rate the refreshes of the bound org's columns by ``model_id`` embedded at, taken
    together: each refresh's texts made over the time it ran, to now for one under way. Refreshes
    by another model, those that made fewer than :data:`MEASURED_FROM`, and those that stopped
    short (paused or failed: no end is recorded) are left out; with none left the rate is
    :data:`ASSUMED_TEXTS_PER_SECOND`, said to be assumed."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    made, seconds = 0, 0.0
    for status in await text_runs.status(state):
        p = status.progress
        if p is None or p.model != model_id or p.made < MEASURED_FROM:
            continue
        if p.finished_at is None and status.state != text_runs.RUNNING:
            continue
        ran = ((p.finished_at or now) - p.started_at).total_seconds()
        if ran > 0:
            made, seconds = made + p.made, seconds + ran
    if made == 0:
        return EmbeddingRate(model_id, ASSUMED_TEXTS_PER_SECOND, measured=False)
    return EmbeddingRate(model_id, made / seconds, measured=True)


async def scheduled_refresh(org_id: str) -> None:
    """``org_id``'s refresh, run by the scheduler."""
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(org_id)
    try:
        _ask(None, full=False)
        await _do_asked(state)
    finally:
        reset_current_org(token)


async def scheduled_cleanup(org_id: str) -> None:
    """``org_id``'s cleanup, run by the scheduler."""
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(org_id)
    try:
        await clean_up_all(state)
    finally:
        reset_current_org(token)


def job_id(org_id: str) -> str:
    return f"{JOB_ID}:org_{org_id}"


def cleanup_job_id(org_id: str) -> str:
    return f"{CLEANUP_JOB_ID}:org_{org_id}"


def register_org(scheduler: Any, org_id: str) -> None:
    """Refresh ``org_id``'s companions every REFRESH_MINUTES, and look every hour for those whose
    cleanup is due. A job already held is kept."""
    from apscheduler.triggers.interval import IntervalTrigger

    for run, minutes, name, held_id in (
        (scheduled_refresh, REFRESH_MINUTES, JOB_ID, job_id(org_id)),
        (scheduled_cleanup, _CLEANUP_LOOKS_MINUTES, CLEANUP_JOB_ID, cleanup_job_id(org_id)),
    ):
        if scheduler.get_job(held_id) is not None:
            continue
        scheduler.add_job(
            run,
            trigger=IntervalTrigger(minutes=minutes),
            args=[org_id],
            id=held_id,
            name=name,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )


# -- search_text: the built-in command (REQ-2282) ---------------------------------------------

#: Why a column is listed as not searched.
KEYLESS = "the table declares no key, so its rows cannot be read back by key"
KEY_UNREADABLE = "your role does not read the table's key plainly, so its rows cannot be read back"
MASKED = "your role reads this column masked: it is not ranked by meaning and takes no condition"

#: The columns of search_text's rows, in order. A hit fills the first eight; a column not
#: searched fills domain, table, column and not_searched (the reason); a word of the question
#: corrected to a name fills typed (the word) and searched_as (the name), REQ-2282 KEYWORD SEARCH.
ROW_COLUMNS = (
    "domain",
    "table",
    "column",
    "row_key",
    "snippet",
    "score",
    "ranked_by",
    "mentions",
    "not_searched",
    "typed",
    "searched_as",
)


def names_list(value: str | None) -> frozenset[str] | None:
    """A comma-separated list argument as its names; None (no narrowing) when empty."""
    if value is None:
        return None
    names = frozenset(n.strip() for n in str(value).split(",") if n.strip())
    return names or None


def _quoted(name: str) -> exp.Column:
    """Column ``name`` as the caller's quoted identifier (REQ-913: a node, not text)."""
    return exp.column(exp.to_identifier(name, quoted=True))


def _semantic_table(meta: Any) -> exp.Table:
    """The registered table ``meta`` as the caller addresses it, ``"domain"."table"``: the node
    :func:`provisa.compiler.sql_rewrite.semantic_ref` spells."""
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name

    return exp.table_(semantic_table_name(meta), db=domain_to_sql_name(meta.domain_id), quoted=True)


def _link_ref(ctx: Any, metas: dict[int, Any], link_id: int | None) -> Any:
    """The domain's link table (``link_id``: its registered view's id, REQ-2281 amended
    2026-12-01; None while it is not registered or not built, :func:`_built_links`) as the caller
    reads it, or None when the caller reads none of it."""
    from provisa.vector.text_search import LinkRef

    meta = None if link_id is None else metas.get(link_id)
    if meta is None:
        return None
    names = {}
    for col in (
        "source_table",
        "source_column",
        "raw_value",
        "entity",
        "hub_key",
        "norm_value",
        "score",
    ):
        sql = ctx.physical_to_sql.get((meta.table_id, col))
        if sql is None:
            return None
        names[col] = _quoted(sql)
    return LinkRef(ref=_semantic_table(meta), **names)


async def _built_links(state: Any) -> dict[str, int]:
    """The id of each domain's registered link view whose build is recorded as completed, by
    domain.

    REQ-2281, REQ-2282: a link view is registered with a text column's tag and first built on a
    background worker after it (``entities.views.start_first_builds``). Until that build is
    recorded no link of the domain is served and a read of the view is refused
    (``query_residency.ViewAgeUnknown``), so a hit has no mentions to show; the search itself reads
    nothing of the view and answers. Its stored table standing is not that: the text scanner writes
    mentions into it before the build is recorded."""
    from provisa.entities.served import LINKS, entity_view, served_ids
    from provisa.federation.query_residency import builds_completed

    ids = {key: id_ for (kind, key), id_ in served_ids(state.tables).items() if kind == LINKS}
    builds = {domain: state.mv_registry.get(entity_view(LINKS, domain).mv_id) for domain in ids}
    completed = await builds_completed(state, [mv for mv in builds.values() if mv is not None])
    return {d: ids[d] for d, mv in builds.items() if mv is not None and mv.id in completed}


@dataclass(frozen=True)
class Searched:
    """A column the caller may search -- one tagged ``natural_language``, or a domain's library
    sections body -- its scan target, its table's metadata as the caller's context holds it, and
    the column as search_text reads it."""

    target: "ScanTarget"
    meta: Any
    column: "SearchColumn"


async def library_tables(conn: "Connection") -> dict[str, dict[str, int]]:
    """Each domain's library tables registered now (``reference_library.domain_tables``): domain
    id to its documents and sections tables' ids by kind."""
    from provisa.reference_library.domain_tables import registered

    out: dict[str, dict[str, int]] = {}
    for (kind, domain_id), table_id in (await registered(conn)).items():
        out.setdefault(domain_id, {})[kind] = table_id
    return out


def _document_targets(
    library: dict[str, dict[str, int]], tagged: "Sequence[ScanTarget]"
) -> list["ScanTarget"]:
    """The body of each domain's library sections table whose tag is not among ``tagged``: a
    document the role may read is searched whether or not its body carries the tag (REQ-2282,
    amended 2026-12-17)."""
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.entities.text.scope import ScanTarget
    from provisa.reference_library.domain_tables import (
        SECTION_BODY,
        SECTIONS,
        VIEW_SCHEMA,
        table_name,
    )

    held = {(t.table_id, t.column_name) for t in tagged}
    return [
        ScanTarget(
            table_id=kinds[SECTIONS],
            source_id=DERIVED_SOURCE_ID,
            schema_name=VIEW_SCHEMA,
            table_name=table_name(SECTIONS, domain_id),
            domain_id=domain_id,
            column_name=SECTION_BODY,
            sections=True,
        )
        for domain_id, kinds in sorted(library.items())
        if SECTIONS in kinds and (kinds[SECTIONS], SECTION_BODY) not in held
    ]


async def searchable(  # REQ-2282
    state: Any,
    role: str,
    *,
    domains: frozenset[str] | None = None,
    tables: frozenset[str] | None = None,
    sections_only: bool = False,
) -> tuple[list[Searched], list["NotSearched"]]:
    """The columns ``role`` may search: those tagged ``natural_language`` and each domain's library
    sections body (only those of ``domains`` and ``tables`` when given: a domain by its id or SQL
    name, a table by its name or ``schema.table``; only the domains' library sections tables when
    ``sections_only``), and the columns it reads but cannot search, with why. Unless ``tables``
    names them, only the columns of the domain filter's selection and the system domains
    (REQ-2376)."""
    columns, skipped = await _searchable(
        state, role, domains=domains, tables=tables, sections_only=sections_only
    )
    return columns, [n for _, n in skipped]


async def _searchable(
    state: Any,
    role: str,
    *,
    domains: frozenset[str] | None,
    tables: frozenset[str] | None,
    sections_only: bool,
) -> tuple[list[Searched], list[tuple["ScanTarget", "NotSearched"]]]:
    """:func:`searchable`, each column not searched with its scan target."""
    from provisa.api.mcp.column_state import column_state
    from provisa.api.catalog_commands import _role_governance
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name
    from provisa.entities.text.scope import load_targets
    from provisa.security.selected_domains import admits, wildcard_admits
    from provisa.vector.text_reader import TextReader
    from provisa.vector.text_search import NotSearched, SearchColumn

    async with state.model_db.acquire() as conn:
        tagged = await load_targets(conn)
        untagged = _document_targets(await library_tables(conn), tagged)
        targets = sorted(
            [t for t in tagged if t.sections or not sections_only] + untagged,
            key=lambda t: (t.table_id, t.column_name),
        )
        keys = await declared_keys(conn, sorted({t.table_id for t in targets}))
    ctx = state.contexts[role]
    gov = _role_governance(state, role)
    reader = TextReader(state, gov)
    metas = {m.table_id: m for m in ctx.tables.values() if admits(m.domain_id)}
    # REQ-2281 (amended 2026-12-01): each domain's built link view, by its registration's id.
    link_ids = await _built_links(state)
    columns: list[Searched] = []
    skipped: list[tuple[ScanTarget, NotSearched]] = []
    for target in targets:
        meta = metas.get(target.table_id)
        if meta is None:  # a table the caller does not read is never named
            continue
        domain = domain_to_sql_name(meta.domain_id)
        table = semantic_table_name(meta)
        if domains is not None and not ({meta.domain_id, domain} & domains):
            continue
        if tables is not None and not ({table, f"{domain}.{table}"} & tables):
            continue
        # REQ-2376: a search is a wildcard, reaching only the domain filter's selection; a table
        # named in ``tables`` is an explicit reference, governed by the role alone.
        if tables is None and not wildcard_admits(meta.domain_id):
            continue
        # Its companion holds the text as the system reads it: a view's column is read as what it
        # is computed from is, and one several roles read differently as the strictest reads it.
        state_of = reader.reads(meta.table_id, target.column_name)
        column = ctx.physical_to_sql.get((meta.table_id, target.column_name))
        if state_of == "hidden" or column is None:
            continue
        if target.table_id not in keys:
            skipped.append((target, NotSearched(domain, table, column, KEYLESS)))
            continue
        key_sql = [ctx.physical_to_sql.get((meta.table_id, c)) for c in keys[target.table_id]]
        if any(
            s is None or column_state(gov, meta.table_id, c) != "plain"
            for s, c in zip(key_sql, keys[target.table_id])
        ):
            skipped.append((target, NotSearched(domain, table, column, KEY_UNREADABLE)))
            continue
        if state_of == "masked":
            skipped.append((target, NotSearched(domain, table, column, MASKED)))
            continue
        columns.append(
            Searched(
                target,
                meta,
                SearchColumn(
                    companion=companion_of(target),
                    domain=domain,
                    table=table,
                    column=column,
                    table_ref=_semantic_table(meta),
                    column_sql=_quoted(column),
                    key_sql=tuple(_quoted(s) for s in key_sql if s is not None),
                    # An untagged sections body has no companion embeddings (only a tagged
                    # column is embedded): ``faked`` is search()'s keyword-only reading, as with
                    # no vector model set (REQ-2282, amended 2026-12-17).
                    state="faked" if state_of == "faked" or target in untagged else "plain",
                    source=None if target.sections else target.source_id,
                    link=_link_ref(ctx, metas, link_ids.get(target.domain_id)),
                ),
            )
        )
    return columns, skipped


def caller_read(state: Any, role: str) -> Any:
    """A statement run as ``role`` through the governed pipeline, its rows."""
    from provisa.pgwire._pipeline import execute_sql_batch

    async def read(sql: str) -> list[tuple]:
        result = await execute_sql_batch(sql, role, state, buffered=True)
        return [tuple(r) for r in result.rows]

    return read


def caller_admit(state: Any, role: str) -> Any:
    """Raises the refusal ``role`` would get for a statement, which is not run."""
    from provisa.pgwire._pipeline import admit_read

    async def admit(sql: str) -> None:
        await admit_read(sql, role, state)

    return admit


async def source_kinds(conn: Any, ids: Sequence[str]) -> dict[str, tuple[str, dict]]:
    """The type and the federation hints of each of the sources ``ids`` in service, as registered.
    One deleted (REQ-2248: retired, under a key of its own) is not among them."""
    from sqlalchemy import select

    from provisa.core.schema_org import sources

    rows = await conn.execute_core(
        select(sources.c.id, sources.c.type, sources.c.federation_hints).where(
            sources.c.id.in_(ids) & sources.c.retired.is_(False)
        )
    )
    return {r.id: (r.type, r.federation_hints) for r in rows.fetchall()}


#: How the sources every org is seeded with are named: Provisa's own tables and its views.
_OWN_SOURCE = "Provisa"


def display_names(kinds: dict[str, tuple[str, dict]]) -> dict[str, str]:
    """What each of a search's sources is called: the label of its brand or type in the source
    picker, numbered in the order given where two have the same one (REQ-2282, HOW A DATABASE IS
    NAMED)."""
    from provisa.api.admin.source_types import shown_label
    from provisa.core.models import BUILT_IN_SOURCE_IDS

    labels = {
        source: _OWN_SOURCE if source in BUILT_IN_SOURCE_IDS else shown_label(kind, hints)
        for source, (kind, hints) in kinds.items()
    }
    alike = Counter(labels.values())
    given: Counter[str] = Counter()
    names = {}
    for source, label in labels.items():
        given[label] += 1
        names[source] = label if alike[label] == 1 else f"{label} {given[label]}"
    return names


async def _names_of(state: Any, columns: Sequence["SearchColumn"]) -> dict[str | None, str | None]:
    """The name of each source of ``columns``, in their order; None for the reference library. A
    source deleted while this process still serves the model that holds it has none."""
    found = list(dict.fromkeys(c.source for c in columns))
    ids = [s for s in found if s is not None]
    if not ids:
        return dict.fromkeys(found)
    async with state.model_db.acquire() as conn:
        kinds = await source_kinds(conn, ids)
    named = display_names({source: kinds[source] for source in ids if source in kinds})
    return {s: None if s is None else named[s] for s in found if s is None or s in named}


async def _in_service(state: Any, columns: Sequence["SearchColumn"]) -> list["SearchColumn"]:
    """``columns`` less those of a source deleted while this process still serves the model that
    holds it: a search leaves such a source out at once, the model not rebuilt yet (REQ-2248)."""
    names = await _names_of(state, columns)
    return [c for c in columns if c.source in names]


@dataclass(frozen=True)
class _Search:
    """One question as ``role`` asks it: the columns it is searched in, those not searched with
    why, the hits asked for, the vector model set (None for none), the library sections
    columns among those searched, and each word corrected to the names ``role`` sees."""

    state: Any
    role: str
    question: str
    k: int
    columns: list["SearchColumn"]
    skipped: list["NotSearched"]
    model: Any
    sections: list[Searched]
    corrected: dict[str, tuple[str, ...]]

    async def inputs(self, seconds: float) -> dict[str, Any]:
        """What ``text_search`` searches with, the question embedded within ``seconds``. With no
        vector model set the question has no vector, and every column is searched by keyword
        alone (REQ-2282, A SEARCH PAGE)."""
        import asyncio

        from provisa.vector.providers import get_provider
        from provisa.vector.text_search import SearchFailed

        if self.model is None:
            # ``faked`` is search()'s keyword-only reading of a column: no vector of it is read,
            # and its hits say they were ranked by keyword.
            columns = [replace(c, state="faked") for c in self.columns]
            model_id, vector = "", []
        else:
            columns, model_id = self.columns, self.model.id
            provider = get_provider(self.model.provider)
            try:
                async with asyncio.timeout(seconds):
                    (vector,) = await provider.embed([self.question], self.model)
            except TimeoutError as exc:
                raise SearchFailed(
                    "the embedding service did not answer within the search's time limit"
                ) from exc
        return {
            "question": self.question,
            "columns": columns,
            "k": self.k,
            "store": companion_store(self.state),
            "model_id": model_id,
            "question_vector": vector,
            "read": caller_read(self.state, self.role),
            "corrected": self.corrected,
        }


#: The aliases of a sections table and its domain's documents table in the read naming a hit's
#: document and section.
_SECTION_ALIAS = "s"
_DOCUMENT_ALIAS = "d"


@dataclass(frozen=True)
class _DocumentNames:
    """A domain's sections table as the caller names a hit's document and section: the caller's
    names of the sections table's key, document id, heading and page, and of its domain's
    documents table and that table's id and title (None: one the caller does not read)."""

    sections: exp.Table
    key: str
    document_id: str | None
    heading: str | None
    page: str | None
    documents: exp.Table | None
    documents_id: str | None
    title: str | None

    def _joined(self) -> bool:
        return None not in (self.document_id, self.documents, self.documents_id, self.title)

    def read_tree(self, keys: Sequence[str]) -> exp.Select:
        """The caller's read of the sections of ``keys``: key, the document's title, heading and
        page, as a tree (REQ-913): each name a quoted identifier, each key a literal node."""

        def named(name: str | None, alias: str) -> exp.Expr:
            if name is None or (alias == _DOCUMENT_ALIAS and not self._joined()):
                return exp.Null()
            return exp.column(exp.to_identifier(name, quoted=True), table=alias)

        key = exp.Cast(this=named(self.key, _SECTION_ALIAS), to=exp.DataType(this=exp.DType.TEXT))
        select = exp.Select(
            expressions=[
                key,
                named(self.title, _DOCUMENT_ALIAS),
                named(self.heading, _SECTION_ALIAS),
                named(self.page, _SECTION_ALIAS),
            ],
            from_=exp.From(this=_aliased(self.sections, _SECTION_ALIAS)),
            where=exp.Where(
                this=exp.In(this=key.copy(), expressions=[exp.Literal.string(k) for k in keys])
            ),
        )
        if not self._joined():
            return select
        assert self.documents is not None  # _joined
        return select.join(
            _aliased(self.documents, _DOCUMENT_ALIAS),
            on=exp.EQ(
                this=named(self.documents_id, _DOCUMENT_ALIAS),
                expression=named(self.document_id, _SECTION_ALIAS),
            ),
            join_type="left",
        )


def _aliased(table: exp.Table, alias: str) -> exp.Table:
    found = table.copy()
    found.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))
    return found


async def _document_names(
    state: Any, role: str, sections: Sequence[Searched]
) -> dict[tuple[str, str], _DocumentNames]:
    """How ``role`` names the document and section of a hit in each of the ``sections`` columns,
    by the domain and table search_text shows the column by (REQ-2282, amended 2026-12-17: Found
    in names a document hit's document and section)."""
    from provisa.api.catalog_commands import _role_governance
    from provisa.api.mcp.column_state import column_state
    from provisa.reference_library.domain_tables import DOCUMENTS

    if not sections:
        return {}
    async with state.model_db.acquire() as conn:
        library = await library_tables(conn)
    ctx, gov = state.contexts[role], _role_governance(state, role)
    metas = {m.table_id: m for m in ctx.tables.values()}

    def read(table_id: int, name: str) -> str | None:
        sql = ctx.physical_to_sql.get((table_id, name))
        return None if sql is None or column_state(gov, table_id, name) == "hidden" else sql

    out: dict[tuple[str, str], _DocumentNames] = {}
    for c in sections:
        table_id = c.target.table_id
        (key,) = c.column.key_sql  # a sections table's key is its id (domain_tables)
        documents = metas.get(library.get(c.meta.domain_id, {}).get(DOCUMENTS, -1))
        out[(c.column.domain, c.column.table)] = _DocumentNames(
            sections=c.column.table_ref,
            key=key.name,
            document_id=read(table_id, "document_id"),
            heading=read(table_id, "heading"),
            page=read(table_id, "page"),
            documents=None if documents is None else _semantic_table(documents),
            documents_id=None if documents is None else read(documents.table_id, "id"),
            title=None if documents is None else read(documents.table_id, "title"),
        )
    return out


async def _named(
    names: dict[tuple[str, str], _DocumentNames], read: Any, rows: list[dict]
) -> list[dict]:
    """``rows`` with each document hit's ``document``: its title, heading and page as the caller
    reads them. A hit whose section the caller no longer reads is left as search_text gives it."""
    wanted: dict[tuple[str, str], list[str]] = {}
    for r in rows:
        place = (r["domain"], r["table"])
        if r["not_searched"] is None and place in names:
            wanted.setdefault(place, []).append(str(r["row_key"]))
    found: dict[tuple[str, str, str], dict] = {}
    for place, keys in wanted.items():
        # The caller's read runs its statement through the governed pipeline as text: the tree
        # rendered once in PostgreSQL, the pipeline's client dialect.
        sql = names[place].read_tree(keys).sql(dialect="postgres")
        for key, title, heading, page in await read(sql):
            found[(*place, str(key))] = {
                "title": None if title is None else str(title),
                "heading": None if heading is None else str(heading),
                "page": None if page is None else int(page),
            }
    return [
        {**r, "document": found[at]}
        if (at := (r["domain"], r["table"], str(r["row_key"]))) in found
        else r
        for r in rows
    ]


async def _asked(
    state: Any,
    role: str,
    question: str,
    *,
    domains: frozenset[str] | None,
    tables: frozenset[str] | None,
    k: int,
) -> _Search:
    import asyncio

    from provisa.api.mcp.tools import enabled_embedding_model
    from provisa.vector.name_vocabulary import names_for
    from provisa.vector.text_search import corrections, read_forms

    if not question or not question.strip():
        raise ValueError("search_text needs a question")
    if k <= 0:
        raise ValueError("k must be a positive integer")
    columns, skipped = await searchable(state, role, domains=domains, tables=tables)
    # REQ-2282 KEYWORD SEARCH: a word close to a name the role sees is searched for as that name
    # too. Off the loop: it reads the dictionary and compares the word with the names.
    corrected = await asyncio.to_thread(corrections, question, await names_for(state, role))
    await read_forms(question, corrected)
    return _Search(
        state,
        role,
        question.strip(),
        k,
        [c.column for c in columns],
        skipped,
        await enabled_embedding_model(state),
        [c for c in columns if c.target.sections],
        corrected,
    )


async def search_as(  # REQ-2282
    state: Any,
    role: str,
    question: str,
    *,
    domains: frozenset[str] | None = None,
    tables: frozenset[str] | None = None,
    k: int = 5,
) -> dict:
    """``question`` searched over every ``natural_language`` column ``role`` reads (only those
    of ``domains`` and ``tables`` when given, :func:`searchable`), by meaning and by keyword; the
    ``k`` best hits and the columns not searched (:func:`provisa.vector.text_search.search`),
    within the operator's time limit (``text_search.answer_seconds``), the question's embedding
    included. A source deleted since the model was built is left out (:func:`_in_service`)."""
    from provisa.vector.text_search import answer_seconds, search

    asked = await _asked(state, role, question, domains=domains, tables=tables, k=k)
    asked = replace(asked, columns=await _in_service(state, asked.columns))
    seconds = answer_seconds()
    began = time.monotonic()
    inputs = await asked.inputs(seconds)
    return await search(
        **inputs, not_searched=asked.skipped, seconds=seconds - (time.monotonic() - began)
    )


async def search_scope(state: Any, role: str) -> dict:  # REQ-2282
    """What the Search page says before a question is asked, as ``role``: whether a vector model is
    set, whether any column it reads is tagged ``natural_language`` (``tagged``, the library's
    sections aside), whether it reads any library document (``documents``: a domain's sections
    table, REQ-2282 amended 2026-12-17), and each column :func:`searchable` searches for it -- its
    table's id, the names search_text shows it by, the key columns its ``row_key`` is made of,
    and, for a library sections table, the columns that name a section (None where the role does
    not read the document's id plainly)."""
    from provisa.api.catalog_commands import _role_governance
    from provisa.api.mcp.column_state import column_state
    from provisa.api.mcp.tools import enabled_embedding_model

    columns, skipped = await _searchable(
        state, role, domains=None, tables=None, sections_only=False
    )
    read = [c.target for c in columns] + [t for t, _ in skipped]
    ctx, gov = state.contexts[role], _role_governance(state, role)

    def plain(table_id: int, name: str) -> str | None:
        """Column ``name``'s SQL name where the role reads it plainly."""
        sql = ctx.physical_to_sql.get((table_id, name))
        return sql if sql and column_state(gov, table_id, name) == "plain" else None

    def section(c: Searched) -> dict | None:
        table_id = c.target.table_id
        document = plain(table_id, "document_id") if c.target.sections else None
        if document is None:
            return None
        return {
            "document": document,
            "heading": plain(table_id, "heading"),
            "page": plain(table_id, "page"),
        }

    return {
        "vectorModel": await enabled_embedding_model(state) is not None,
        "tagged": any(not t.sections for t in read),
        "documents": any(t.sections for t in read),
        "columns": [
            {
                "tableId": c.target.table_id,
                "domainId": c.meta.domain_id,
                "domain": c.column.domain,
                "table": c.column.table,
                "column": c.column.column,
                "physicalColumn": c.target.column_name,
                "key": [k.name for k in c.column.key_sql],
                "section": section(c),
            }
            for c in columns
        ],
    }


def as_rows(found: dict) -> list[dict]:
    """:func:`search_as`'s answer as search_text's rows (:data:`ROW_COLUMNS`): each hit, then
    each column not searched, then each word corrected with a name it was searched for as well.
    A hit's mentions are a JSON array; its ``ranked_by`` is what matched that row: ``meaning``,
    ``keyword`` or ``meaning+keyword``."""
    import json

    rows = []
    for h in found["hits"]:
        rows.append(
            {
                "domain": h["domain"],
                "table": h["table"],
                "column": h["column"],
                "row_key": h["row_key"],
                "snippet": h["snippet"],
                "score": h["score"],
                "ranked_by": "+".join(h["ranked_by"]),
                "mentions": json.dumps(h["mentions"]),
                "not_searched": None,
                "typed": None,
                "searched_as": None,
            }
        )
    for n in found["not_searched"]:
        rows.append(
            {
                **{c: None for c in ROW_COLUMNS},
                "domain": n["domain"],
                "table": n["table"],
                "column": n["column"],
                "not_searched": n["reason"],
            }
        )
    for fix in found["corrected"]:
        rows.append(
            {**{c: None for c in ROW_COLUMNS}, "typed": fix["typed"], "searched_as": fix["name"]}
        )
    return rows


def from_rows(rows: list[dict]) -> dict:
    """search_text's rows back as hits (mentions a list), the columns not searched and the words
    corrected."""
    import json

    hits, skipped, corrected = [], [], []
    for r in rows:
        if r["typed"] is not None:
            corrected.append({"typed": r["typed"], "name": r["searched_as"]})
            continue
        if r["not_searched"] is not None:
            skipped.append(
                {
                    "domain": r["domain"],
                    "table": r["table"],
                    "column": r["column"],
                    "reason": r["not_searched"],
                }
            )
            continue
        hits.append(
            {
                "domain": r["domain"],
                "table": r["table"],
                "column": r["column"],
                "row_key": r["row_key"],
                "snippet": r["snippet"],
                "score": r["score"],
                "ranked_by": r["ranked_by"],
                "mentions": json.loads(r["mentions"]),
            }
        )
    return {"hits": hits, "not_searched": skipped, "corrected": corrected}


async def search_text_command(args: dict, state: Any, role_id: str) -> list[dict]:  # REQ-2282
    """The built-in ``provisa.search_text(question, k, domains, tables)``: ``domains`` and ``tables``
    are comma-separated names, empty for every one; run as the calling role."""
    found = await search_as(
        state,
        role_id,
        str(args["question"]),
        domains=names_list(args["domains"]),
        tables=names_list(args["tables"]),
        k=int(args["k"]),
    )
    return as_rows(found)


#: The command a text search is, whichever way it answers.
SEARCH_TEXT = "provisa.search_text"


async def search_text_stream(  # REQ-2282
    state: Any, role_id: str, given: dict
) -> AsyncGenerator[dict, None]:
    """The call ``provisa.search_text(given...)`` answered source by source: the same command, with
    the same admission, record and rows (:data:`ROW_COLUMNS`) as a SQL call of it, and the same
    hits. A message as it is known:

    * ``start``: the ``sources`` searched, by display name (:func:`display_names`; None: the
      reference library), without those whose every read the role is refused and those deleted
      since the model was built, and the ``rows`` of the columns not searched;
    * ``source``, once for each, in the order they finish: the ``source``, its ``rows`` (its best
      hits, then its columns not searched; a library document's hit also names its ``document``:
      title, heading and page, REQ-2282 amended 2026-12-17) and the sources ``remaining``;
    * ``done``, the last.

    It runs until every source has finished or its request's time is nearly up, and then names what
    had not; closing it stops the statements still running. Refused before the first message where
    the call would be. The call is recorded when the stream ends, one its client closed as served,
    with the rows sent (REQ-2410)."""
    from provisa.api.data.action_exec import admitted_call

    command, args, ended = await admitted_call(SEARCH_TEXT, given, state, role_id)
    status, sent = 500, 0
    try:
        async with aclosing(_search_messages(state, role_id, command, args)) as messages:
            async for message in messages:
                sent += len(message.get("rows", ()))
                yield message
        status = 200
    except (GeneratorExit, asyncio.CancelledError):
        status = 200
        raise
    except HTTPException as exc:
        status = exc.status_code
        raise
    finally:
        ended(status, sent)


async def _search_messages(
    state: Any, role_id: str, command: dict, args: dict
) -> AsyncGenerator[dict, None]:
    """The messages of :func:`search_text_stream`, its call admitted as ``command`` of ``args``."""
    from provisa.api.data.action_exec import answered_rows
    from provisa.core import request_deadline
    from provisa.vector.text_search import ANSWER_SHARE, admitted, corrected_list, stream

    async def rows(found: dict) -> list[dict]:
        return await answered_rows(
            as_rows({"hits": [], "corrected": [], **found}), command, role_id, state
        )

    asked = await _asked(
        state,
        role_id,
        str(args["question"]),
        domains=names_list(args["domains"]),
        tables=names_list(args["tables"]),
        k=int(args["k"]),
    )
    columns = await admitted(
        asked.columns,
        asked.question,
        asked.k,
        caller_admit(state, role_id),
        corrected=asked.corrected,
    )
    names = await _names_of(state, columns)
    documents = await _document_names(state, role_id, asked.sections)
    read = caller_read(state, role_id)
    asked = replace(asked, columns=[c for c in columns if c.source in names])
    remaining = list(names.values())
    yield {
        "type": "start",
        "sources": list(remaining),
        # REQ-2282 KEYWORD SEARCH: the words corrected are told before any source answers.
        "rows": await rows(
            {
                "not_searched": [n.as_dict() for n in asked.skipped],
                "corrected": corrected_list(asked.corrected),
            }
        ),
    }

    def seconds() -> float:
        left = request_deadline.remaining()
        assert left is not None  # the route is a transport of its own: its request has a timeout
        return left * (1 - ANSWER_SHARE)

    if remaining:
        inputs = await asked.inputs(seconds())
        async with aclosing(stream(**inputs, seconds=seconds())) as sources:
            async for found in sources:
                name = names[found.source]
                remaining.remove(name)
                if found.refused:  # since the search began: it is named no more
                    continue
                answered = await rows(
                    {
                        "hits": found.hits,
                        "not_searched": [n.as_dict() for n in found.not_searched],
                    }
                )
                yield {
                    "type": "source",
                    "source": name,
                    "rows": await _named(documents, read, answered),
                    "remaining": list(remaining),
                }
    yield {"type": "done"}
