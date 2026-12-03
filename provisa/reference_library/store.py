# Copyright (c) 2026 Kenneth Stott
# Canary: af742d6f-6cc2-4a3f-b405-0370515b10c2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The reference library in the org's control plane (REQ-2185).

``reference_documents``, ``reference_document_domains`` and ``reference_passages``
(schema_org.py): each document with its domains and its text as passages, in order, each with its
section and page. A domain's sections table is made from the passages (``domain_tables``), and it
is searched by the companion embeddings of its ``natural_language`` body like any prose column
(REQ-2282, amended 2026-12-02): the library keeps no passage embeddings of its own.

The glossary terms' embeddings governed retrieval seeds its walk with (terms.py) are a pgvector
column of any dimension under one partial HNSW index per dimension in use,
``glossary_term_vectors_vector_<n>``; pgvector indexes a ``vector`` to 2000 dimensions, from 2001 to
4000 the index is over ``vector::halfvec(n)``, and above 4000 the embeddings are refused by name.
"""

# Requirements: REQ-2185

from __future__ import annotations

import zlib
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, insert, or_, select, text, update

from provisa.core import pgvector

from provisa.core.schema_org import (
    reference_document_domains as domains_t,
)
from provisa.core.schema_org import (
    reference_documents as documents_t,
)
from provisa.core.schema_org import (
    reference_passages as passages_t,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection

PROPOSED = "proposed"
KEPT = "kept"
STATUSES = (PROPOSED, KEPT)
FILE = "file"
URL = "url"
#: A document's index status (ADD NOW, INDEX IN THE BACKGROUND): being read and indexed, usable, or
#: stopped with a reason and a retry.
INDEXING = "indexing"
READY = "ready"
FAILED = "failed"


@dataclass(frozen=True)
class DocumentRow:
    id: int
    title: str
    source_kind: str
    source: str
    media_type: str
    content_sha256: str
    status: str
    added_by: str | None
    added_at: datetime
    refreshed_at: datetime | None
    replaced_at: datetime | None
    index_status: str
    index_error: str | None
    index_step: str | None
    index_done: int | None
    index_total: int | None
    terms_note: str | None
    domains: tuple[str, ...]
    passages: int


@dataclass(frozen=True)
class StoredPassage:
    """A passage to be written: where it sits and its text."""

    ordinal: int
    section: str | None
    page: int | None
    text: str


_DOCUMENT_COLUMNS = (
    documents_t.c.id,
    documents_t.c.title,
    documents_t.c.source_kind,
    documents_t.c.source,
    documents_t.c.media_type,
    documents_t.c.content_sha256,
    documents_t.c.status,
    documents_t.c.added_by,
    documents_t.c.added_at,
    documents_t.c.refreshed_at,
    documents_t.c.replaced_at,
    documents_t.c.index_status,
    documents_t.c.index_error,
    documents_t.c.index_step,
    documents_t.c.index_done,
    documents_t.c.index_total,
    documents_t.c.terms_note,
)


async def _domains(conn: Connection, ids: Collection[int]) -> dict[int, tuple[str, ...]]:
    if not ids:
        return {}
    result = await conn.execute_core(
        select(domains_t.c.document_id, domains_t.c.domain_id)
        .where(domains_t.c.document_id.in_(list(ids)))
        .order_by(domains_t.c.domain_id)
    )
    held: dict[int, list[str]] = {}
    for document_id, domain_id in result.fetchall():
        held.setdefault(document_id, []).append(domain_id)
    return {k: tuple(v) for k, v in held.items()}


async def _passage_counts(conn: Connection, ids: Collection[int]) -> dict[int, int]:
    if not ids:
        return {}
    result = await conn.execute_core(
        select(passages_t.c.document_id, func.count())
        .where(passages_t.c.document_id.in_(list(ids)))
        .group_by(passages_t.c.document_id)
    )
    return {document_id: int(n) for document_id, n in result.fetchall()}


async def documents(
    conn: Connection,
    *,
    ids: Collection[int] | None = None,
    status: str | None = None,
    ready: bool = False,
) -> list[DocumentRow]:
    """The library's documents (those of ``ids``, of ``status``, only the ``ready`` ones), newest
    first."""
    query = select(*_DOCUMENT_COLUMNS).order_by(documents_t.c.added_at.desc(), documents_t.c.id)
    if ready:
        query = query.where(documents_t.c.index_status == READY)
    if ids is not None:
        query = query.where(documents_t.c.id.in_(list(ids)))
    if status is not None:
        query = query.where(documents_t.c.status == status)
    rows = (await conn.execute_core(query)).fetchall()
    found = [r[0] for r in rows]
    scopes = await _domains(conn, found)
    counts = await _passage_counts(conn, found)
    return [
        DocumentRow(*r, domains=scopes.get(r[0], ()), passages=counts.get(r[0], 0)) for r in rows
    ]


async def document(conn: Connection, document_id: int) -> DocumentRow | None:
    found = await documents(conn, ids=[document_id])
    return found[0] if found else None


async def find_url(conn: Connection, url: str) -> int | None:
    """The document added from ``url``, if the library holds one."""
    result = await conn.execute_core(
        select(documents_t.c.id).where(
            (documents_t.c.source_kind == URL) & (documents_t.c.source == url)
        )
    )
    row = result.fetchone()
    return None if row is None else int(row[0])


async def find_content(conn: Connection, sha256: str) -> int | None:
    """The document whose content has digest ``sha256``, if the library holds one."""
    result = await conn.execute_core(
        select(documents_t.c.id).where(documents_t.c.content_sha256 == sha256).limit(1)
    )
    row = result.fetchone()
    return None if row is None else int(row[0])


async def insert_document(
    conn: Connection,
    *,
    title: str,
    source_kind: str,
    source: str,
    media_type: str,
    content_sha256: str,
    status: str,
    added_by: str | None,
    domains: Collection[str],
    passages: Sequence[StoredPassage],
) -> int:
    result = await conn.execute_core(
        insert(documents_t)
        .values(
            title=title,
            source_kind=source_kind,
            source=source,
            media_type=media_type,
            content_sha256=content_sha256,
            status=status,
            added_by=added_by,
        )
        .returning(documents_t.c.id)
    )
    document_id = int(result.fetchone()[0])
    await set_domains(conn, document_id, domains)
    await _write_passages(conn, document_id, passages)
    return document_id


async def insert_pending(
    conn: Connection,
    *,
    title: str,
    source_kind: str,
    source: str,
    media_type: str,
    content_sha256: str,
    pending: bytes | None,
    status: str,
    added_by: str | None,
    domains: Collection[str],
    launch: str,
) -> int:
    """A document that exists from now on, with no passages yet: its background job reads and
    indexes it. A URL document's digest and media type are empty until the job has fetched it."""
    result = await conn.execute_core(
        insert(documents_t)
        .values(
            title=title,
            source_kind=source_kind,
            source=source,
            media_type=media_type,
            content_sha256=content_sha256,
            status=status,
            added_by=added_by,
            index_status=INDEXING,
            index_launch=launch,
            index_progress_at=func.now(),
            pending_content=pending,
        )
        .returning(documents_t.c.id)
    )
    document_id = int(result.fetchone()[0])
    await set_domains(conn, document_id, domains)
    return document_id


async def pending_content(conn: Connection, document_id: int) -> bytes | None:
    """The uploaded bytes a document not yet ready is waiting to have read."""
    result = await conn.execute_core(
        select(documents_t.c.pending_content).where(documents_t.c.id == document_id)
    )
    row = result.fetchone()
    return None if row is None or row[0] is None else bytes(row[0])


async def record_index_progress(
    conn: Connection,
    document_id: int,
    *,
    step: str,
    done: int | None = None,
    total: int | None = None,
) -> bool:
    """What the job is doing, if the document is still indexing. False when it no longer is (it was
    removed or given up on), and the job stops there."""
    result = await conn.execute_core(
        update(documents_t)
        .where(documents_t.c.id == document_id, documents_t.c.index_status == INDEXING)
        .values(index_step=step, index_done=done, index_total=total, index_progress_at=func.now())
        .returning(documents_t.c.id)
    )
    return result.fetchone() is not None


async def finish_indexing(
    conn: Connection,
    document_id: int,
    *,
    title: str,
    media_type: str,
    content_sha256: str,
    passages: Sequence[StoredPassage],
) -> bool:
    """The document made ready with ``passages``, its uploaded bytes dropped. False when it is no
    longer indexing, and nothing is written."""
    result = await conn.execute_core(
        update(documents_t)
        .where(documents_t.c.id == document_id, documents_t.c.index_status == INDEXING)
        .values(
            title=title,
            media_type=media_type,
            content_sha256=content_sha256,
            index_status=READY,
            index_error=None,
            index_step=None,
            index_done=None,
            index_total=None,
            pending_content=None,
        )
        .returning(documents_t.c.id)
    )
    if result.fetchone() is None:
        return False
    await _write_passages(conn, document_id, passages)
    return True


async def fail_indexing(conn: Connection, document_id: int, reason: str) -> None:
    """The document's job has stopped, for ``reason``; a retry can run it again."""
    await conn.execute_core(
        update(documents_t)
        .where(documents_t.c.id == document_id, documents_t.c.index_status == INDEXING)
        .values(index_status=FAILED, index_error=reason, index_step=None)
    )


async def begin_retry(conn: Connection, document_id: int, launch: str) -> bool:
    """A failed document back to indexing, in ``launch``. False when it is not a failed one."""
    result = await conn.execute_core(
        update(documents_t)
        .where(documents_t.c.id == document_id, documents_t.c.index_status == FAILED)
        .values(
            index_status=INDEXING,
            index_error=None,
            index_step=None,
            index_done=None,
            index_total=None,
            index_launch=launch,
            index_progress_at=func.now(),
            terms_note=None,
        )
        .returning(documents_t.c.id)
    )
    return result.fetchone() is not None


async def fail_indexing_left_behind(conn: Connection, launch: str, reason: str) -> int:
    """Fail the documents indexing in an earlier launch, whose server is gone; how many."""
    result = await conn.execute_core(
        update(documents_t)
        .where(
            documents_t.c.index_status == INDEXING,
            or_(documents_t.c.index_launch.is_(None), documents_t.c.index_launch != launch),
        )
        .values(index_status=FAILED, index_error=reason, index_step=None)
        .returning(documents_t.c.id)
    )
    return len(result.fetchall())


async def fail_indexing_stalled(conn: Connection, after: timedelta, reason: str) -> int:
    """Fail the documents whose job has not moved on for ``after``; how many."""
    result = await conn.execute_core(
        update(documents_t)
        .where(
            documents_t.c.index_status == INDEXING,
            documents_t.c.index_progress_at < datetime.now(UTC) - after,
        )
        .values(index_status=FAILED, index_error=reason, index_step=None)
        .returning(documents_t.c.id)
    )
    return len(result.fetchall())


async def set_terms_note(conn: Connection, document_id: int, note: str | None) -> None:
    """Why the document's terms were not looked for; None when they were."""
    await conn.execute_core(
        update(documents_t).where(documents_t.c.id == document_id).values(terms_note=note)
    )


async def set_domains(conn: Connection, document_id: int, domains: Collection[str]) -> None:
    await conn.execute_core(delete(domains_t).where(domains_t.c.document_id == document_id))
    if domains:
        await conn.execute_core_many(
            insert(domains_t),
            [{"document_id": document_id, "domain_id": d} for d in sorted(domains)],
        )


async def set_status(conn: Connection, document_id: int, status: str) -> None:
    await conn.execute_core(
        update(documents_t).where(documents_t.c.id == document_id).values(status=status)
    )


async def set_title(conn: Connection, document_id: int, title: str) -> None:
    await conn.execute_core(
        update(documents_t).where(documents_t.c.id == document_id).values(title=title)
    )


async def _write_passages(
    conn: Connection, document_id: int, passages: Sequence[StoredPassage]
) -> None:
    if passages:
        await conn.execute_core_many(
            insert(passages_t),
            [
                {
                    "document_id": document_id,
                    "ordinal": p.ordinal,
                    "section": p.section,
                    "page": p.page,
                    "text": p.text,
                }
                for p in passages
            ],
        )


async def replace_content(
    conn: Connection,
    document_id: int,
    *,
    media_type: str,
    content_sha256: str,
    passages: Sequence[StoredPassage],
    source: str | None,
    refreshed: bool,
) -> None:
    """The document's content replaced by ``passages``; earlier content is not kept. Its place,
    status and domains stay. ``refreshed``: fetched again from its URL (else a new version was
    uploaded, named ``source``)."""
    now = func.now()
    values: dict[str, Any] = {
        "media_type": media_type,
        "content_sha256": content_sha256,
    }
    if refreshed:
        values["refreshed_at"] = now
    else:
        values["replaced_at"] = now
    if source is not None:
        values["source"] = source
    await conn.execute_core(
        update(documents_t).where(documents_t.c.id == document_id).values(**values)
    )
    await conn.execute_core(delete(passages_t).where(passages_t.c.document_id == document_id))
    await _write_passages(conn, document_id, passages)


async def remove(conn: Connection, document_id: int) -> bool:
    """Remove the document with its domains and passages. False when there is none."""
    result = await conn.execute_core(
        delete(documents_t).where(documents_t.c.id == document_id).returning(documents_t.c.id)
    )
    return result.fetchone() is not None


# -- the vector index ---------------------------------------------------------------------------

#: The table whose ``vector`` column is held under one partial index per dimension: the glossary
#: terms' embeddings governed retrieval seeds its walk with (terms.py).
TERM_VECTORS = "glossary_term_vectors"
_V = pgvector.SCHEMA


def _prefix(table: str) -> str:
    return f"{table}_vector_"


def dimensions_of(vectors: Sequence[Sequence[float]]) -> int:
    """The one dimension of ``vectors``, refused when they differ or pgvector cannot index it."""
    found = {len(v) for v in vectors}
    if len(found) != 1:
        raise ValueError(f"embeddings of {sorted(found)} dimensions given together; one is needed")
    (dimensions,) = found
    _indexable(dimensions)
    return dimensions


#: The most dimensions pgvector's HNSW index takes for a ``halfvec``.
_MAX_HALF_DIMENSIONS = 4000


def _half(dimensions: int) -> bool:
    """Whether ``dimensions`` are indexed as ``halfvec``: more than a ``vector`` index takes."""
    return dimensions > pgvector.MAX_INDEXED_DIMENSIONS


def vector_type(dimensions: int) -> str:
    """The type the index of ``dimensions`` is over, and a search casts to."""
    return f"{_V}.{'halfvec' if _half(dimensions) else 'vector'}({int(dimensions)})"


def _ops(dimensions: int) -> str:
    return f"{_V}.{'halfvec' if _half(dimensions) else 'vector'}_cosine_ops"


def _indexable(dimensions: int) -> None:
    if not 0 < dimensions <= _MAX_HALF_DIMENSIONS:
        raise ValueError(
            f"the embeddings have {dimensions} dimensions; the glossary indexes embeddings of at "
            f"most {_MAX_HALF_DIMENSIONS}, so it cannot hold them"
        )


def _table(schema: str | None, table: str) -> str:
    return f'"{schema}".{table}' if schema else table


def _in_schema(schema: str | None) -> str:
    return "schemaname = :schema" if schema else "schemaname = current_schema()"


async def _indexed(conn: Connection, schema: str | None, table: str) -> set[int]:
    """The dimensions ``schema`` (None: the connection's) has a vector index of ``table`` for."""
    rows = await conn.execute_core(
        text(
            f"SELECT indexname FROM pg_indexes WHERE {_in_schema(schema)} "
            f"AND tablename = '{table}' AND indexname LIKE '{_prefix(table)}%'"
        ).bindparams(**({"schema": schema} if schema else {}))
    )
    return {int(r[0].removeprefix(_prefix(table))) for r in rows.fetchall()}


async def _held_dimensions(conn: Connection, schema: str | None, table: str) -> set[int]:
    rows = await conn.execute_core(
        text(f"SELECT DISTINCT {_V}.vector_dims(vector) FROM {_table(schema, table)}")
    )
    return {int(r[0]) for r in rows.fetchall()}


async def index(conn: Connection, dimensions: int, schema: str | None, table: str) -> None:
    """``table``'s partial HNSW index of ``dimensions``, created if it is not there. Under a lock
    on the schema's ``table``, so two first writes of a dimension do not both create it."""
    if dimensions in await _indexed(conn, schema, table):
        return
    async with conn.transaction():
        await conn.execute_core(
            text("SELECT pg_advisory_xact_lock(:key)").bindparams(
                key=await _lock_key(conn, schema, table)
            )
        )
        await conn.execute_core(
            text(
                f"CREATE INDEX IF NOT EXISTS {_prefix(table)}{int(dimensions)} "
                f"ON {_table(schema, table)} "
                f"USING hnsw ((vector::{vector_type(dimensions)}) {_ops(dimensions)}) "
                f"WHERE {_V}.vector_dims(vector) = {int(dimensions)}"
            )
        )


async def drop_unused_indexes(conn: Connection, schema: str | None, table: str) -> None:
    """Drop ``table``'s index of each dimension no row of it has any more."""
    indexed = await _indexed(conn, schema, table)
    if not indexed:
        return
    unused = indexed - await _held_dimensions(conn, schema, table)
    prefix = f'"{schema}".' if schema else ""
    for dimensions in sorted(unused):
        await conn.execute_core(text(f"DROP INDEX IF EXISTS {prefix}{_prefix(table)}{dimensions}"))


async def _lock_key(conn: Connection, schema: str | None, table: str) -> int:
    if schema is None:
        schema = (await conn.execute_core(text("SELECT current_schema()"))).scalar()
    return zlib.crc32(f"{schema}.{table}.vector".encode())


async def index_vectors(conn: Connection, schema: str | None = None) -> None:
    """``schema``'s (None: the connection's) vector indexes made to fit the term embeddings it
    holds, for rows written other than through the library: a demo's carried library
    (provisa.term_finding.carry) and a sandbox's copy of its template's (env_copy)."""
    for dimensions in sorted(await _held_dimensions(conn, schema, TERM_VECTORS)):
        _indexable(dimensions)
        await index(conn, dimensions, schema, TERM_VECTORS)
    await drop_unused_indexes(conn, schema, TERM_VECTORS)


async def passages(
    conn: Connection, document_id: int
) -> list[tuple[int, str | None, int | None, str]]:
    """The document's passages in order: ordinal, section, page, text."""
    result = await conn.execute_core(
        select(passages_t.c.ordinal, passages_t.c.section, passages_t.c.page, passages_t.c.text)
        .where(passages_t.c.document_id == document_id)
        .order_by(passages_t.c.ordinal)
    )
    return [tuple(r) for r in result.fetchall()]  # type: ignore[misc]


async def passage_sections(
    conn: Connection, document_ids: Collection[int]
) -> dict[tuple[int, int], tuple[int, int]]:
    """Each passage of ``document_ids`` ((document id, passage ordinal)) and the section holding
    it ((document id, section ordinal)), numbered as ``meta.library_sections`` numbers them: a
    document's passages under one heading and page are one section, the sections in the order of
    their first passage."""
    if not document_ids:
        return {}
    rows = (
        await conn.execute_core(
            select(
                passages_t.c.document_id,
                passages_t.c.ordinal,
                passages_t.c.section,
                passages_t.c.page,
            )
            .where(passages_t.c.document_id.in_(sorted(document_ids)))
            .order_by(passages_t.c.document_id, passages_t.c.ordinal)
        )
    ).fetchall()
    numbered: dict[tuple[int, str | None, int | None], int] = {}
    counts: dict[int, int] = {}
    out: dict[tuple[int, int], tuple[int, int]] = {}
    for document_id, ordinal, section, page in rows:
        place = (int(document_id), section, page)
        if place not in numbered:
            numbered[place] = counts.get(int(document_id), 0)
            counts[int(document_id)] = numbered[place] + 1
        out[(int(document_id), int(ordinal))] = (int(document_id), numbered[place])
    return out
