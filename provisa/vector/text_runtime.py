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

* :func:`tag_changed` -- the tag hook: tagging a column declares its companion table, removing
  the tag drops it.
* :func:`refresh_all` -- one refresh of every companion: reconciled against the tags (any route
  that removed a tag or a table is caught here), then each refreshed by text hash. Run by the
  scheduler every :data:`REFRESH_MINUTES` per org (:func:`register_org`).
* :func:`embedding_progress` -- how much of each column is embedded, at any time.

The texts are read as the system, a page at a time in the order of their row keys: a table's
declared key (its key columns in column order). A table with no key is not embedded;
``search_text`` lists it as not searched. An empty text has nothing to embed and is not read.
"""

# Requirements: REQ-427, REQ-428, REQ-2282

from __future__ import annotations

import functools
import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from provisa.vector import text_runs
from provisa.vector.similarity import lower
from provisa.vector.text_embedding import (
    Companion,
    KeyedText,
    Progress,
    declare,
    drop,
    progress,
    reconcile,
    row_key,
)
from provisa.vector.text_refresh import Asking, Texts, refresh

if TYPE_CHECKING:
    import pyarrow as pa
    from sqlglot import exp

    from provisa.core.database import Connection
    from provisa.entities.text.scope import ScanTarget
    from provisa.vector.text_search import NotSearched, SearchColumn

log = logging.getLogger(__name__)

JOB_ID = "text-embeddings"
#: How often each org's companions are refreshed.
REFRESH_MINUTES = 15
#: The reason every store statement runs under.
_REASON = "natural_language embeddings"
#: The rows of one page of a column's texts.
PAGE_ROWS = 5_000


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
    return MaterializationStore(entity_store(state, _REASON), pgvector=pgvector)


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


@dataclass(frozen=True)
class KeyColumn:
    name: str
    data_type: str | None  # as registered


@dataclass(frozen=True)
class TableRead:
    """How a table's texts are read: its key columns, in column order, and the column that says
    which rows are newest, where it has one."""

    keys: tuple[KeyColumn, ...]
    newest: str | None = None


async def table_reads(conn: "Connection", table_ids: list[int]) -> dict[int, TableRead]:
    """How each table's texts are read; a table with no declared key is absent. Its newest rows
    are told by its recorded time (REQ-2109), else by its watermark, the column that grows as
    rows are added or changed (REQ-924)."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables, table_columns

    if not table_ids:
        return {}
    columns = (
        await conn.execute_core(
            select(table_columns.c.table_id, table_columns.c.column_name, table_columns.c.data_type)
            .where(table_columns.c.table_id.in_(table_ids) & table_columns.c.is_primary_key)
            .order_by(table_columns.c.table_id, table_columns.c.id)
        )
    ).fetchall()
    keys: dict[int, list[KeyColumn]] = {}
    for c in columns:
        keys.setdefault(int(c.table_id), []).append(KeyColumn(str(c.column_name), c.data_type))
    tables = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.recorded_time,
                registered_tables.c.watermark_column,
            ).where(registered_tables.c.id.in_(list(keys)))
        )
    ).fetchall()
    return {
        int(t.id): TableRead(tuple(keys[int(t.id)]), t.recorded_time or t.watermark_column)
        for t in tables
    }


def _literal(value: object, data_type: str | None) -> "exp.Expr":
    """``value``, as the engine returned it, to compare its column with. A UUID is typed: an
    engine may return one as text and refuse to compare text with a UUID (Trino)."""
    from provisa.compiler.sql_literals import literal_expr

    node = literal_expr(value)
    if isinstance(value, uuid.UUID) or (data_type or "").lower() == "uuid":
        return exp.Cast(this=node, to=exp.DataType(this=exp.DType.UUID))
    return node


def _after(columns: Sequence[tuple["exp.Expr", "exp.Expr", bool]]) -> "exp.Expr":
    """The rows after the one whose ``columns`` hold the values given, in their order: each a
    column, its value there, and whether it descends. ``a > 1 OR (a = 1 AND b > 2)``."""
    (column, value, descends), *rest = columns
    further = exp.LT if descends else exp.GT
    past = further(this=column.copy(), expression=value.copy())
    if not rest:
        return past
    level = exp.EQ(this=column.copy(), expression=value.copy())
    return exp.or_(past, exp.and_(level, _after(rest)))


class TableTexts:
    """The texts of ``target``'s column, read as the system by its table's key."""

    def __init__(self, state: Any, target: "ScanTarget", read: TableRead) -> None:
        self._runtime = state.federation_engine
        self._target = target
        self._read = read

    async def _rows(self, statement: "exp.Select") -> list[tuple]:
        from provisa.federation.execution_auth import run_as_system

        runtime = self._runtime
        result = await run_as_system(runtime, runtime.engine_physical(statement), _REASON)
        return result.rows

    async def _from(self, columns: "Sequence[exp.Expr]") -> "exp.Select":
        """``SELECT columns`` of the rows with a key and a text."""
        from provisa.mv.models import TableIdentity

        target = self._target
        table = await self._runtime.read_table(
            TableIdentity(target.source_id, target.schema_name, target.table_name)
        )
        text = exp.column(target.column_name, quoted=True)
        present = [
            exp.Not(this=exp.Is(this=exp.column(k.name, quoted=True), expression=exp.Null()))
            for k in self._read.keys
        ]
        some = exp.GT(this=exp.Length(this=text), expression=exp.Literal.number(0))
        return exp.select(*columns).from_(table).where(*present, some)

    async def count(self) -> int:
        counted = await self._from([exp.Count(this=exp.Star())])
        return int((await self._rows(counted))[0][0])

    def pages(self) -> AsyncIterator[list[KeyedText]]:
        return self._pages(None)

    def newest(self) -> AsyncIterator[list[KeyedText]]:
        assert self._read.newest is not None, "the table has a recorded time"
        return self._pages(self._read.newest)

    async def _pages(self, newest: str | None) -> AsyncIterator[list[KeyedText]]:
        """The rows in pages, in key order; those with a ``newest`` from the greatest of it."""
        from provisa.entities.text.scanner import content_key

        order = [(k.name, k.data_type, False) for k in self._read.keys]
        if newest is not None:
            order.insert(0, (newest, None, True))
        by = [exp.column(name, quoted=True) for name, _, _ in order]
        width = len(order)
        last: tuple | None = None
        while True:
            statement = await self._from(
                [*(c.copy() for c in by), exp.column(self._target.column_name, quoted=True)]
            )
            if newest is not None:
                statement = statement.where(
                    exp.Not(this=exp.Is(this=by[0].copy(), expression=exp.Null()))
                )
            if last is not None:
                at = [
                    (c, _literal(v, kind), descends)
                    for c, v, (_, kind, descends) in zip(by, last, order)
                ]
                statement = statement.where(_after(at))
            statement = statement.order_by(
                *(exp.Ordered(this=c.copy(), desc=d) for c, (_, _, d) in zip(by, order))
            ).limit(PAGE_ROWS)
            rows = await self._rows(statement)
            if rows and last is not None and tuple(rows[-1][:width]) == last:
                raise RuntimeError(
                    f"{self._target.source_ref}: the rows after key {row_key(list(last))} cannot "
                    "be read: the engine returns the key less exactly than it holds it"
                )
            keyed = width - len(self._read.keys)
            yield [
                KeyedText(row_key(list(r[keyed:width])), str(r[width]), content_key(str(r[width])))
                for r in rows
                if last is None or tuple(r[:width]) != last
            ]
            if len(rows) < PAGE_ROWS:
                return
            last = tuple(rows[-1][:width])


class SectionTexts:
    """The texts of a domain's library sections table, read where its rows are written from, each
    keyed by its id and hashed by its ``content_sha256``."""

    def __init__(self, state: Any, target: "ScanTarget") -> None:
        from provisa.api._entity_text import EngineTextSource

        self._source = EngineTextSource(state)
        self._target = target

    async def count(self) -> int:
        return await self._source.section_count(self._target)

    async def pages(self) -> AsyncIterator[list[KeyedText]]:
        last: str | None = None
        while True:
            rows = await self._source.section_page(self._target, after=last, limit=PAGE_ROWS)
            yield [KeyedText(str(r.section_id), r.text, r.content_key) for r in rows]
            if len(rows) < PAGE_ROWS:
                return
            last = rows[-1].section_id


def column_texts(state: Any, target: "ScanTarget", read: TableRead) -> Texts:
    """``target``'s texts with their row keys, read as the system (:class:`Texts`)."""
    if target.sections:
        sections = SectionTexts(state, target)
        return Texts(count=sections.count, pages=sections.pages)
    table = TableTexts(state, target, read)
    return Texts(
        count=table.count,
        pages=table.pages,
        newest=None if read.newest is None else table.newest,
    )


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


async def tag_changed(  # REQ-2282
    state: Any, table_id: int, column_name: str, *, assigned: bool
) -> None:
    """The tag hook: a ``natural_language`` tag put on (``assigned``) or taken off column
    ``column_name`` of table ``table_id``. Putting it on declares the column's companion; taking
    it off drops it. Its rows are embedded by the next refresh."""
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
    else:
        await drop(store, companion)
        await text_runs.forget(state, [(table_id, column_name)])


async def refresh_all(  # REQ-427, REQ-428, REQ-2282
    state: Any, *, only: frozenset[text_runs.Column] | None = None
) -> dict[str, int]:
    """Reconcile the companions with the ``natural_language`` tags and refresh each (each of
    ``only``, when given); counts of what was done. A paused column, and one another process is
    refreshing, is left (:mod:`provisa.vector.text_runs`)."""
    from provisa.api.mcp.tools import resolve_embedding_model
    from provisa.entities.text.scope import load_targets
    from provisa.vector.providers import batch_limits, get_provider

    async with state.model_db.acquire() as conn:
        targets = await load_targets(conn)
        reads = await table_reads(conn, sorted({t.table_id for t in targets}))
    store = companion_store(state)
    dropped = await reconcile(store, [companion_of(t) for t in targets])
    await text_runs.forget(state, [(c.table_id, c.column_name) for c in dropped])
    counts = {"columns": len(targets), "dropped": len(dropped), "embedded": 0, "refused": 0}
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
        shared = [companion_of(t) for t in targets if t.sections and t != target]
        refreshing = functools.partial(
            refresh,
            store,
            companion,
            column_texts(state, target, reads[target.table_id]),
            asking,
            now=_now,
            shared=shared if target.sections else (),
        )
        outcome = await text_runs.recorded(state, target, refreshing)
        if outcome is None:  # paused, or another process is at it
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


async def embedding_progress(  # REQ-2282
    state: Any, *, only: "set[Companion] | None" = None
) -> list[Progress]:
    """How much of each ``natural_language`` column of the bound org (of ``only``, when given) is
    embedded, as a refresh under way has it now; a column no refresh has reached is absent."""
    return await progress(companion_store(state), only=only)


async def scheduled_refresh(org_id: str) -> dict[str, int]:
    """``org_id``'s refresh, run by the scheduler."""
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(org_id)
    try:
        return await refresh_all(state)
    finally:
        reset_current_org(token)


def job_id(org_id: str) -> str:
    return f"{JOB_ID}:org_{org_id}"


def register_org(scheduler: Any, org_id: str) -> None:
    """Refresh ``org_id``'s companions every REFRESH_MINUTES. A job already held is kept."""
    from apscheduler.triggers.interval import IntervalTrigger

    if scheduler.get_job(job_id(org_id)) is not None:
        return
    scheduler.add_job(
        scheduled_refresh,
        trigger=IntervalTrigger(minutes=REFRESH_MINUTES),
        args=[org_id],
        id=job_id(org_id),
        name=JOB_ID,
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
    ``k`` best hits and the columns not searched (:func:`provisa.vector.text_search.search`).
    With no vector model set the question has no vector, and every column is searched by keyword
    alone (REQ-2282, A SEARCH PAGE)."""
    from provisa.api.mcp.tools import enabled_embedding_model
    from provisa.vector.providers import get_provider
    from provisa.vector.text_search import search

    if not question or not question.strip():
        raise ValueError("search_text needs a question")
    if k <= 0:
        raise ValueError("k must be a positive integer")
    columns, skipped = await searchable(state, role, domains=domains, tables=tables)
    model = await enabled_embedding_model(state)
    if model is None:
        # ``faked`` is search()'s keyword-only reading of a column: no vector of it is read, and
        # its hits say they were ranked by keyword.
        read_columns = [replace(c.column, state="faked") for c in columns]
        model_id, question_vector = "", []
    else:
        read_columns = [c.column for c in columns]
        (question_vector,) = await get_provider(model.provider).embed([question.strip()], model)
        model_id = model.id
    return await search(
        question.strip(),
        read_columns,
        skipped,
        k,
        store=companion_store(state),
        model_id=model_id,
        question_vector=question_vector,
        read=caller_read(state, role),
    )


async def search_scope(state: Any, role: str) -> dict:  # REQ-2282
    """What the Search page says before a question is asked, as ``role``: whether a vector model is
    set, whether any column it reads is tagged ``natural_language``, and each column
    :func:`searchable` searches for it -- its table's id, the names search_text shows it by, the
    key columns its ``row_key`` is made of, and, for a library sections table, the columns that
    name a section (None where the role does not read the document's id plainly)."""
    from provisa.api.catalog_commands import _role_governance
    from provisa.api.mcp.column_state import column_state
    from provisa.api.mcp.tools import enabled_embedding_model

    columns, skipped = await searchable(state, role)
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
        "tagged": bool(columns or skipped),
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
