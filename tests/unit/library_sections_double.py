# Copyright (c) 2026 Kenneth Stott
# Canary: 3c1f9b2e-6a4d-4e0b-9d57-8f2a1c6e4b73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A caller's sections, as ``retrieve.caller_library`` gives them, for the library's unit tests.

The library is searched through each domain's sections table, read as the caller, and by the
companion embeddings of its ``natural_language`` body (REQ-2282, amended 2026-12-02). Here the
sections a role reads are those of the kept, ready documents of the control plane whose domains it
reads, numbered and joined as ``meta.library_sections`` makes them; they stand in an in-memory
DuckDB table the caller's governed read runs on, and their companion embeddings, made by the
test's embedder, in a DuckDB store.
"""

# Requirements: REQ-2185, REQ-2282

from __future__ import annotations

from collections.abc import Collection, Sequence
from collections.abc import Set as AbstractSet
from typing import Any

import duckdb

from provisa.reference_library import library, retrieve, store
from provisa.reference_library.citations import text_hash
from provisa.transpiler.transpile import transpile
from sqlglot import exp
from provisa.vector.text_embedding import Companion, KeyedText, declare
from provisa.vector.text_search import SearchColumn
from tests.unit.text_refresh_double import refresh_rows

NOW = "2026-12-02 12:00:00"


class DuckStore:
    """The materialization store the companions are written to, on DuckDB."""

    takes_arrow = False  # each statement is run, and read by the test, as SQL

    def __init__(self, db: Any) -> None:
        self.db = db

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        return exp.table_(table_name, db=schema_name, quoted=True)

    def schema(self, schema_name: str) -> exp.Table:
        return exp.Table(db=exp.to_identifier(schema_name, quoted=True))

    async def run(self, statement: exp.Expr) -> None:
        self.db.cursor().execute(transpile(statement, "duckdb", generated=False))

    async def read(self, statement: exp.Expr) -> list[tuple]:
        return self.db.cursor().execute(transpile(statement, "duckdb", generated=False)).fetchall()

    async def exists(self, schema_name: str, table_name: str) -> bool:
        found = self.db.cursor().execute(
            "SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ?",
            [schema_name, table_name],
        )
        return found.fetchone() is not None


async def sections_of(conn: Any, allowed: AbstractSet[str] | None) -> list[tuple]:
    """The sections of the kept, ready documents a role whose domains are ``allowed`` (None: every
    domain) reads: (id, document id, ordinal, heading, page, body, heading path, parent id), in
    document and section order."""
    readable = [
        d
        for d in await store.documents(conn, status=store.KEPT, ready=True)
        if retrieve.readable(allowed, frozenset(d.domains))
    ]
    ids = sorted(d.id for d in readable)
    placed = await store.passage_sections(conn, ids)
    grouped: dict[tuple[int, int], list[store.StoredPassage]] = {}
    for document_id in ids:
        for p in await store.passages(conn, document_id):
            grouped.setdefault(placed[(document_id, p.ordinal)], []).append(p)

    def above(document_id: int, parent: int | None) -> str | None:
        return None if parent is None else retrieve.section_key(*placed[(document_id, parent)])

    return [
        (
            retrieve.section_key(document_id, ordinal),
            document_id,
            ordinal,
            held[0].section,
            held[0].page,
            "".join((" " if p.continues else "\n\n") + p.text for p in held)[2:],
            held[0].heading_path,
            above(document_id, held[0].parent_ordinal),
        )
        for (document_id, ordinal), held in sorted(grouped.items())
    ]


async def caller_library(
    conn: Any,
    allowed: AbstractSet[str] | None,
    embedder: library.Embedder,
    *,
    hidden: Collection[str] = (),
    domains: Sequence[str] = ("d",),
    reads: list[str] | None = None,
    not_ready: Collection[str] = (),
) -> retrieve.Library:
    """The sections a role whose domains are ``allowed`` reads, each domain of ``domains`` holding
    a copy of them in its own sections table and companion, as a document related to several
    domains is held. ``hidden`` are section ids the caller's row rules hide: their rows are not in
    the caller's read, while their embeddings are in the companion. ``reads`` collects every
    statement the caller ran. The domains of ``not_ready`` have no embeddings table yet."""
    rows = await sections_of(conn, allowed)
    # One thread each: a test builds many of these, and DuckDB's default is a thread per core.
    db = duckdb.connect(config={"threads": 1})
    companions = DuckStore(duckdb.connect(config={"threads": 1}))
    tables = []
    for n, domain in enumerate(domains, start=1):
        db.execute(f'CREATE SCHEMA "{domain}"')
        db.execute(
            f'CREATE TABLE "{domain}"."library_sections" '
            '("id" TEXT, "heading" TEXT, "page" INTEGER, "heading_path" TEXT, "parent_id" TEXT, '
            '"body" TEXT)'
        )
        for key, _document_id, _ordinal, heading, page, body, path, parent in rows:
            if key not in hidden:
                db.execute(
                    f'INSERT INTO "{domain}"."library_sections" VALUES (?, ?, ?, ?, ?, ?)',
                    [key, heading, page, path, parent, body],
                )
        companion = Companion(n, domain, "library_sections", "body")
        if domain not in not_ready:
            await declare(companions, companion)
        texts = [
            KeyedText(key, body, text_hash(body))
            for key, _document_id, _ordinal, _heading, _page, body, _path, _parent in rows
        ]
        dimensions = len((await embedder.embed([texts[0].text]))[0]) if texts else 1
        if domain not in not_ready:
            await refresh_rows(
                companions, companion, texts, embedder.model, dimensions, embedder.embed, now=NOW
            )
        tables.append(
            retrieve.SectionTable(
                column=SearchColumn(
                    companion=companion,
                    domain=domain,
                    table=f"{domain}_library_sections",
                    column="body",
                    table_ref=exp.table_("library_sections", db=domain, quoted=True),
                    column_sql=exp.column(exp.to_identifier("body", quoted=True)),
                    key_sql=(exp.column(exp.to_identifier("id", quoted=True)),),
                    state="plain",
                    source=None,
                ),
                table=exp.table_("library_sections", db=domain, quoted=True),
                key="id",
                body="body",
                heading="heading",
                page="page",
                heading_path="heading_path",
                parent="parent_id",
            )
        )

    async def read(sql: str) -> list[tuple]:
        if reads is not None:
            reads.append(sql)
        return db.cursor().execute(transpile(sql, "duckdb", generated=False)).fetchall()

    return retrieve.Library(tables, companions, embedder.model, read)
