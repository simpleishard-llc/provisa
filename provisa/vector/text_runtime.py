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

How a table's texts are read is :mod:`provisa.vector.text_rows`. A table with no key is not
embedded; ``search_text`` lists it as not searched.
"""

# Requirements: REQ-427, REQ-428, REQ-2282

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from provisa.vector import text_embedding as companions
from provisa.vector.text_embedding import Companion, Progress, declare, drop, progress, reconcile
from provisa.vector.text_refresh import Asking, clean_up, new_batch, refresh
from provisa.vector.text_rows import REASON, TableRead, column_texts, table_reads, value_of

if TYPE_CHECKING:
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
#: One job over an org environment's companions at a time in this process, by (org, env): a
#: refresh, a cleanup and a full check read and write the same rows, on different event loops.
_LOCKS: dict[tuple[str, str], threading.Lock] = {}
#: The refreshes asked for and not begun, by (org, env): the table (None: every one) and whether
#: every text is read. Whichever job holds the lock does them when it ends, so a column that takes
#: hours to embed keeps no other worker waiting.
_ASKED: dict[tuple[str, str], dict[int | None, bool]] = {}


class MaterializationStore:
    """The org's materialization store, as the entity hubs and link tables are written to it
    (``provisa.api._entity_tables.entity_store``): each statement a tree (REQ-913)."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def table(self, schema_name: str, table_name: str) -> "exp.Table":
        return self._inner.table(schema_name, table_name)

    def schema(self, schema_name: str) -> "exp.Table":
        return self._inner.schema(schema_name)

    async def run(self, statement: "exp.Expr") -> None:
        await self._inner.run(statement)

    async def read(self, statement: "exp.Expr") -> list[tuple]:
        return await self._inner.read(statement)


def companion_store(state: Any) -> MaterializationStore:
    from provisa.api._entity_tables import entity_store

    return MaterializationStore(entity_store(state, REASON))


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


def start(state: Any, table_id: int, *, full: bool = False) -> None:  # REQ-2282
    """Start a refresh of table ``table_id``'s companions in the background, a ``full`` check of
    every text when asked; the caller never waits for it."""
    from provisa.core.connection_loop import spawn_background

    _ask(table_id, full=full)
    spawn_background(_do_asked(state), name=f"{JOB_ID}:table_{table_id}")


def _bound() -> tuple[str, str]:
    from provisa.core.request_context import active_env, require_current_org

    return require_current_org(), active_env()


def _ask(table_id: int | None, *, full: bool) -> None:
    asked = _ASKED.setdefault(_bound(), {})
    asked[table_id] = full or asked.get(table_id, False)


async def _do_asked(state: Any) -> None:
    """Do the refreshes asked for, unless a job is at the companions now: it does them when it
    ends. One that fails does not stop the rest; the first failure is raised after them."""
    key = _bound()
    asked, lock = _ASKED.setdefault(key, {}), _LOCKS.setdefault(key, threading.Lock())
    failure: Exception | None = None
    # Looked at again after each release: what was asked while the lock was held is seen here.
    while asked and lock.acquire(blocking=False):
        try:
            table_id, full = asked.popitem()
            await refresh_all(state, table_id=table_id, full=full)
        except Exception as exc:
            log.exception("natural_language embeddings: a refresh failed")
            failure = failure or exc
        finally:
            lock.release()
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


async def refresh_all(  # REQ-427, REQ-428, REQ-2282
    state: Any, *, table_id: int | None = None, full: bool = False
) -> dict[str, int]:
    """Reconcile the companions with the ``natural_language`` tags and refresh each, or those of
    table ``table_id`` alone, every text read on a ``full`` check; counts of what was done."""
    from provisa.api.mcp.tools import resolve_embedding_model
    from provisa.entities.text.scope import load_targets
    from provisa.vector.providers import batch_limits, get_provider

    async with state.model_db.acquire() as conn:
        tagged = await load_targets(conn)
        targets = [t for t in tagged if table_id is None or t.table_id == table_id]
        reads = await _reads(state, conn, targets)
    store = companion_store(state)
    dropped = await reconcile(store, [companion_of(t) for t in tagged])
    counts = {"columns": len(targets), "dropped": len(dropped), "embedded": 0, "refused": 0}
    counts["removed"] = 0
    counts["keyless"] = sum(1 for t in targets if t.table_id not in reads)
    if not targets:
        return counts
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
    for target in targets:
        if target.table_id not in reads:
            continue
        companion = companion_of(target)
        # A library section is the same text in each domain it relates to.
        shared = [companion_of(t) for t in tagged if t.sections and t != target]
        outcome = await refresh(
            store,
            companion,
            column_texts(state, target, reads[target.table_id]),
            asking,
            now=_now,
            shared=shared if target.sections else (),
            full=full,
        )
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
    answers no text at all, removes nothing: its column's status says so, and the others go on."""
    from provisa.entities.text.scope import load_targets

    removed: dict[str, int] = {}
    async with state.model_db.acquire() as conn:
        targets = await load_targets(conn)
        reads = await _reads(state, conn, targets)
    store = companion_store(state)
    await reconcile(store, [companion_of(t) for t in targets])
    followed = await companions.following(store)
    for target in targets:
        c = companion_of(target)
        now = followed.get((c.domain_id, c.table_name, c.column_name))
        if target.table_id not in reads or now is None or not _due(now.cleaned_at):
            continue
        texts = column_texts(state, target, reads[target.table_id])
        try:
            removed[target.source_ref] = await clean_up(store, c, texts, now=_now)
        except (
            Exception
        ):  # allow-ble: one table's failed cleanup, kept on its status, does not stop the others'
            log.exception("%s: no embedding of a deleted row was removed", target.source_ref)
    return removed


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
    ``natural_language`` columns started as the caller, who needs the table editor's right."""
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.api.data_change_commands import caller_request
    from provisa.entities.text.scope import load_targets

    require_capability_request(await caller_request(state, role), "table_registration")
    table_id = int(args["table_id"])
    async with state.model_db.acquire() as conn:
        columns = [t.column_name for t in await load_targets(conn) if t.table_id == table_id]
    if not columns:
        raise ValueError(f"table {table_id} has no column tagged natural_language to check")
    start(state, table_id, full=True)
    return [{"column": name, "started": True} for name in columns]


async def embedding_progress(state: Any) -> list[Progress]:  # REQ-2282
    """How much of each ``natural_language`` column of the bound org is embedded, as a refresh
    under way has it now, how its edits are followed and what its last cleanup did; a column no
    refresh has reached is absent."""
    return await progress(companion_store(state))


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
    """``org_id``'s cleanup, run by the scheduler; left to the next look while another job is at
    the companions."""
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(org_id)
    try:
        lock = _LOCKS.setdefault(_bound(), threading.Lock())
        if not lock.acquire(blocking=False):
            return
        try:
            await clean_up_all(state)
        finally:
            lock.release()
        await _do_asked(state)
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
#: searched fills domain, table, column and not_searched (the reason).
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


def _link_ref(ctx: Any, metas: dict[int, Any], domain_id: str) -> Any:
    """The domain's link table as the caller reads it, or None when the caller reads none of it."""
    from provisa.entities.served import link_table_id
    from provisa.vector.text_search import LinkRef

    meta = metas.get(link_table_id(domain_id))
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


@dataclass(frozen=True)
class Searched:
    """A ``natural_language`` column the caller may search: its scan target, its table's
    metadata as the caller's context holds it, and the column as search_text reads it."""

    target: "ScanTarget"
    meta: Any
    column: "SearchColumn"


async def searchable(  # REQ-2282
    state: Any,
    role: str,
    *,
    domains: frozenset[str] | None = None,
    tables: frozenset[str] | None = None,
    sections_only: bool = False,
) -> tuple[list[Searched], list["NotSearched"]]:
    """The ``natural_language`` columns ``role`` may search (only those of ``domains`` and
    ``tables`` when given: a domain by its id or SQL name, a table by its name or
    ``schema.table``; only the domains' library sections tables when ``sections_only``), and the
    columns it reads but cannot search, with why. Unless ``tables`` names them, only the columns
    of the domain filter's selection and the system domains (REQ-2376)."""
    from provisa.api.mcp.column_state import column_state
    from provisa.api.catalog_commands import _role_governance
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name
    from provisa.entities.text.scope import load_targets
    from provisa.security.selected_domains import admits, wildcard_admits
    from provisa.vector.text_search import NotSearched, SearchColumn

    async with state.model_db.acquire() as conn:
        targets = [t for t in await load_targets(conn) if t.sections or not sections_only]
        keys = await declared_keys(conn, sorted({t.table_id for t in targets}))
    ctx = state.contexts[role]
    gov = _role_governance(state, role)
    metas = {m.table_id: m for m in ctx.tables.values() if admits(m.domain_id)}
    columns: list[Searched] = []
    skipped: list[NotSearched] = []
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
        state_of = column_state(gov, meta.table_id, target.column_name)
        column = ctx.physical_to_sql.get((meta.table_id, target.column_name))
        if state_of == "hidden" or column is None:
            continue
        if target.table_id not in keys:
            skipped.append(NotSearched(domain, table, column, KEYLESS))
            continue
        key_sql = [ctx.physical_to_sql.get((meta.table_id, c)) for c in keys[target.table_id]]
        if any(
            s is None or column_state(gov, meta.table_id, c) != "plain"
            for s, c in zip(key_sql, keys[target.table_id])
        ):
            skipped.append(NotSearched(domain, table, column, KEY_UNREADABLE))
            continue
        if state_of == "masked":
            skipped.append(NotSearched(domain, table, column, MASKED))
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
                    state="faked" if state_of == "faked" else "plain",
                    link=_link_ref(ctx, metas, target.domain_id),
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
    ``k`` best hits and the columns not searched (:func:`provisa.vector.text_search.search`)."""
    from provisa.api.mcp.tools import resolve_embedding_model
    from provisa.vector.providers import get_provider
    from provisa.vector.text_search import search

    if not question or not question.strip():
        raise ValueError("search_text needs a question")
    if k <= 0:
        raise ValueError("k must be a positive integer")
    columns, skipped = await searchable(state, role, domains=domains, tables=tables)
    model = await resolve_embedding_model(state, purpose="search_text")
    (question_vector,) = await get_provider(model.provider).embed([question.strip()], model)
    return await search(
        question.strip(),
        [c.column for c in columns],
        skipped,
        k,
        store=companion_store(state),
        model_id=model.id,
        question_vector=question_vector,
        read=caller_read(state, role),
    )


def as_rows(found: dict) -> list[dict]:
    """:func:`search_as`'s answer as search_text's rows (:data:`ROW_COLUMNS`): each hit, then
    each column not searched. A hit's mentions are a JSON array, its ranking ``meaning+keyword``
    or ``keyword``."""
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
    return rows


def from_rows(rows: list[dict]) -> dict:
    """search_text's rows back as hits (mentions a list) and the columns not searched."""
    import json

    hits, skipped = [], []
    for r in rows:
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
    return {"hits": hits, "not_searched": skipped}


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
