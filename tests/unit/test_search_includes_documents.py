# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0e7c1d-2f3a-4c8e-9d61-7a4b2e9f0c38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Context > Search also searches the library documents the role may read (REQ-2282, amended
2026-12-17).

The role reads one domain's library sections and documents tables and no column tagged
``natural_language``: the sections body carries no tag (a steward removed it, or the table predates
the system's tag). The page is told there is something to search, the search answers from the
documents, and a document's hit names its document and section. The caller's governed reads run on
an in-memory DuckDB; no vector model is set.
"""

# Requirements: REQ-2282

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import duckdb
import pytest

from provisa.core import request_deadline
from provisa.transpiler.transpile import transpile

SECTIONS_ID = 7
DOCUMENTS_ID = 8
QUESTION = "currency transaction"
SECTIONS = [
    (
        "41:1",
        41,
        "Scope",
        None,
        "A bank files a currency transaction report for cash over $10,000.",
    ),
    ("41:2", 41, None, 3, "Records are kept for five years."),
]


class _Pool:
    def acquire(self) -> Any:
        class Held:
            async def __aenter__(self) -> object:
                return object()

            async def __aexit__(self, *exc: object) -> bool:
                return False

        return Held()


def _caller_db() -> duckdb.DuckDBPyConnection:
    db = duckdb.connect()
    db.execute('CREATE SCHEMA "sales"')
    db.execute(
        'CREATE TABLE "sales"."library_sections" ("id" TEXT, "document_id" INTEGER, '
        '"heading" TEXT, "page" INTEGER, "body" TEXT)'
    )
    for row in SECTIONS:
        db.execute('INSERT INTO "sales"."library_sections" VALUES (?, ?, ?, ?, ?)', list(row))
    db.execute('CREATE TABLE "sales"."library_documents" ("id" INTEGER, "title" TEXT)')
    db.execute('INSERT INTO "sales"."library_documents" VALUES (41, \'31 CFR 1010.311\')')
    return db


@pytest.fixture
def documents(monkeypatch) -> Any:
    """The analyst reads the sales domain's library sections and documents, nothing tagged."""
    from provisa.api import catalog_commands
    from provisa.api.mcp import column_state, tools
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.core.builtin_commands import declared
    from provisa.entities.text import scope
    from provisa.pgwire import _pipeline
    from provisa.vector import text_runtime

    async def nothing_tagged(_conn: Any) -> list:
        return []

    async def library_tables(_conn: Any) -> dict[str, dict[str, int]]:
        return {"sales": {"library_sections": SECTIONS_ID, "library_documents": DOCUMENTS_ID}}

    async def declared_keys(_conn: Any, _ids: Any) -> dict[int, list[str]]:
        return {SECTIONS_ID: ["id"], DOCUMENTS_ID: ["id"]}

    async def no_model(_state: Any) -> None:
        return None

    db = _caller_db()
    sent: list[str] = []

    async def execute_sql_batch(sql: str, role: str, state: Any, buffered: bool, **_: Any) -> Any:
        if "search_text(" in sql:  # the call itself, not a read it makes
            return await pipeline(sql, role, state, buffered=buffered)
        sent.append(sql)
        rows = db.cursor().execute(transpile(sql, "duckdb", generated=False)).fetchall()
        return SimpleNamespace(rows=rows)

    async def admit_read(_sql: str, _role: str, _state: Any) -> None:
        return None

    pipeline = _pipeline.execute_sql_batch
    monkeypatch.setattr(scope, "load_targets", nothing_tagged)
    monkeypatch.setattr(text_runtime, "library_tables", library_tables)
    monkeypatch.setattr(text_runtime, "declared_keys", declared_keys)
    monkeypatch.setattr(text_runtime, "companion_store", lambda state: None)
    monkeypatch.setattr(column_state, "column_state", lambda gov, tid, col: "plain")
    monkeypatch.setattr(
        catalog_commands, "_role_governance", lambda state, role: GovernanceContext(role_id=role)
    )
    monkeypatch.setattr(tools, "enabled_embedding_model", no_model)
    monkeypatch.setattr(_pipeline, "execute_sql_batch", execute_sql_batch)
    monkeypatch.setattr(_pipeline, "admit_read", admit_read)
    # The names Provisa holds (REQ-2282 KEYWORD SEARCH): none, as one model build read them.
    from provisa.entities.text import patterns as pl
    from provisa.vector import name_vocabulary

    async def held(_state: Any) -> name_vocabulary.HeldNames:
        return name_vocabulary.HeldNames.of(pl.build([], [], []), {})

    monkeypatch.setattr(name_vocabulary, "held", held)
    fn = next(f for f in declared() if f["name"] == "provisa.search_text")
    fn["visible_to"] = ["analyst"]

    def meta(table_id: int, name: str) -> SimpleNamespace:
        return SimpleNamespace(
            table_id=table_id, domain_id="sales", display_name=name, field_name=name
        )

    context = SimpleNamespace(
        tables={
            1: meta(SECTIONS_ID, "library_sections"),
            2: meta(DOCUMENTS_ID, "library_documents"),
        },
        physical_to_sql={
            **{(SECTIONS_ID, c): c for c in ("id", "document_id", "heading", "page", "body")},
            **{(DOCUMENTS_ID, c): c for c in ("id", "title")},
        },
    )
    return SimpleNamespace(
        model_db=_Pool(),
        contexts={"analyst": context},
        tables=[],  # the build's registered tables: no entity view (REQ-2281)
        schemas={"analyst": object()},
        tracked_functions={"provisa.search_text": fn},
        tracked_webhooks={},
        org_registry={},
        roles={
            "analyst": {
                "id": "analyst",
                "capabilities": ["catalog_read"],
                "domain_access": ["sales", "meta"],
            }
        },
    )


async def test_the_page_is_told_there_are_documents_to_search(documents):
    from provisa.vector.text_runtime import search_scope

    scope = await search_scope(documents, "analyst")
    assert scope["tagged"] is False
    assert scope["documents"] is True
    (column,) = scope["columns"]
    assert (column["table"], column["column"]) == ("library_sections", "body")


async def test_a_search_answers_from_the_documents(documents):
    from provisa.vector.text_runtime import search_text_command

    rows = await search_text_command(
        {"question": QUESTION, "k": 5, "domains": "", "tables": ""}, documents, "analyst"
    )
    hits = [r for r in rows if r["not_searched"] is None]
    assert [(h["table"], h["row_key"], h["ranked_by"]) for h in hits] == [
        ("library_sections", "41:1", "keyword")
    ]


async def test_a_streamed_document_hit_names_its_document_and_section(documents):
    from provisa.vector.text_runtime import search_text_stream

    with request_deadline.within(10.0):
        messages = [
            m async for m in search_text_stream(documents, "analyst", {"question": QUESTION})
        ]
    start, found, done = messages
    assert start["sources"] == [None]
    assert done == {"type": "done"}
    (hit,) = [r for r in found["rows"] if r["not_searched"] is None]
    assert hit["row_key"] == "41:1"
    assert hit["document"] == {"title": "31 CFR 1010.311", "heading": "Scope", "page": None}
