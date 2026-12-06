# Copyright (c) 2026 Kenneth Stott
# Canary: 3b9e5d27-81c4-4f6a-a0d2-6c47e1f95b38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the domain-table store and the ``natural_language`` companion store build their
statements as SQLGlot trees, so ``EngineRuntime.engine_physical`` is handed a tree built upstream
and no text is read at the engine seam. Each tree is the one the statement's former text read as:
each engine renders the same SQL from it (the fixtures below are that text)."""

from __future__ import annotations

import asyncio
import datetime
from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot
import sqlglot.parser
from sqlglot import exp

from provisa.entities.runner import EngineStore
from provisa.federation.engine import build_engine
from provisa.federation.runtime import EngineRuntime
from provisa.reference_library import domain_tables
from provisa.transpiler.transpile import transpile
from provisa.vector import text_embedding
from provisa.vector.text_runtime import MaterializationStore

ENGINES = ("duckdb", "pg", "clickhouse")
NOW = "2026-12-02 12:00:00"
COMPANION = text_embedding.Companion(7, "sales", "notes", "body")
EMBEDDING = '"cat"."sales"."notes__body_embedding"'
MANIFEST = '"cat"."embeddings"."companions"'
MANIFEST_CREATE = (
    f"CREATE TABLE IF NOT EXISTS {MANIFEST} "
    "(domain_id TEXT, table_id BIGINT, table_name TEXT, column_name TEXT)"
)
MANIFEST_MATCH = "domain_id = 'sales' AND table_name = 'notes' AND column_name = 'body'"
ROW = "CAST(ARRAY[1.0, 2.5] AS REAL[]), '{h}', 'm', CAST('2026-12-02 12:00:00' AS TIMESTAMP)"

#: The text each companion statement was written as, in the order :func:`_drive` sends them.
COMPANION_TEXT = [
    'CREATE SCHEMA IF NOT EXISTS "cat"."embeddings"',
    MANIFEST_CREATE,
    'CREATE SCHEMA IF NOT EXISTS "cat"."sales"',
    f"CREATE TABLE IF NOT EXISTS {EMBEDDING} "
    "(row_key TEXT, vector REAL[], text_hash TEXT, model TEXT, embedded_at TIMESTAMP)",
    f"DELETE FROM {MANIFEST} WHERE {MANIFEST_MATCH}",
    f"INSERT INTO {MANIFEST} (domain_id, table_id, table_name, column_name) VALUES "
    "('sales', 7, 'notes', 'body')",
    'CREATE SCHEMA IF NOT EXISTS "cat"."embeddings"',
    MANIFEST_CREATE,
    "SELECT domain_id, table_id, table_name, column_name FROM "
    f"{MANIFEST} ORDER BY domain_id, table_name, column_name",
    f"SELECT row_key, vector FROM {EMBEDDING} WHERE model = 'm''1'",
    # A refresh over held rows: one changed, one gone, one new.
    f"SELECT row_key, text_hash, model FROM {EMBEDDING}",
    f"DELETE FROM {EMBEDDING} WHERE row_key IN ('gone', 'k1')",
    f"INSERT INTO {EMBEDDING} (row_key, vector, text_hash, model, embedded_at) VALUES "
    f"('k''2', {ROW.format(h='h2')}), ('k1', {ROW.format(h='h1')})",
    # A refresh after a model change: every row rebuilt.
    f"SELECT row_key, text_hash, model FROM {EMBEDDING}",
    f"DELETE FROM {EMBEDDING}",
    f"INSERT INTO {EMBEDDING} (row_key, vector, text_hash, model, embedded_at) VALUES "
    f"('k1', {ROW.format(h='h1')})",
    'CREATE SCHEMA IF NOT EXISTS "cat"."embeddings"',
    MANIFEST_CREATE,
    f"DROP TABLE IF EXISTS {EMBEDDING}",
    f"DELETE FROM {MANIFEST} WHERE {MANIFEST_MATCH}",
]


async def _embed(texts: list[str]) -> list[list[float]]:
    return [[1.0, 2.5] for _ in texts]


def _physical_text(runtime: Any, tree: Any) -> str:
    """The physical statement ``runtime.engine_physical`` lowers ``tree`` to, written once."""
    return runtime.render(runtime.engine_physical(tree))


class _Recorded:
    """A companion store naming its tables under catalog ``cat``, recording every statement; a
    read of the companion answers ``held``."""

    def __init__(self) -> None:
        self.sent: list[exp.Expr] = []
        self.held: list[tuple] = []

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        return exp.table_(table_name, db=schema_name, catalog="cat", quoted=True)

    def schema(self, schema_name: str) -> exp.Table:
        return exp.Table(
            db=exp.to_identifier(schema_name, quoted=True),
            catalog=exp.to_identifier("cat", quoted=True),
        )

    async def run(self, statement: exp.Expr) -> None:
        assert isinstance(statement, exp.Expr)
        self.sent.append(statement)

    async def read(self, statement: exp.Expr) -> list[tuple]:
        assert isinstance(statement, exp.Expr)
        self.sent.append(statement)
        return self.held if "text_hash" in statement.sql() else []


async def _drive(store: Any) -> None:
    await text_embedding.declare(store, COMPANION)
    await text_embedding.declared(store)
    await text_embedding.vectors(store, COMPANION, "m'1")
    store.held = [("k1", "old", "m"), ("gone", "h", "m")]
    texts = [
        text_embedding.KeyedText("k1", "late", "h1"),
        text_embedding.KeyedText("k'2", "x", "h2"),
    ]
    await text_embedding.refresh(store, COMPANION, texts, "m", 2, _embed, now=NOW)
    store.held = [("k1", "h1", "older-model")]
    await text_embedding.refresh(store, COMPANION, texts[:1], "m", 2, _embed, now=NOW)
    await text_embedding.drop(store, COMPANION)


def _runtime(engine_name: str) -> EngineRuntime:
    state = SimpleNamespace(view_sql_map={}, replica_routes=None, schema_build_cache={"tables": []})
    return EngineRuntime(build_engine(engine_name), state)


def _same_sql(texts: list[str], trees: list[exp.Expr]) -> None:
    """Each engine renders each tree as it renders the text the statement was written as."""
    assert len(texts) == len(trees)
    for engine_name in ENGINES:
        runtime = _runtime(engine_name)
        for text, tree in zip(texts, trees, strict=True):
            was = _physical_text(runtime, sqlglot.parse_one(text, read="postgres"))
            assert _physical_text(runtime, tree.copy()) == was, (engine_name, text)
    for text, tree in zip(texts, trees, strict=True):
        was = transpile(text, "duckdb", generated=False)
        assert transpile(tree.copy(), "duckdb", generated=False) == was, text


def _refuse_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a store statement was read from SQL text (REQ-913)")

    monkeypatch.setattr(sqlglot.parser.Parser, "parse", refuse)


def _seam(runtime: EngineRuntime, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``runtime`` with its engine terminal recording what it is sent; the store's address is the
    table's own name and the engine writes its store as SQL."""
    sent: list[str] = []

    async def execute_engine(statement: Any, **_kw: object) -> Any:
        statement = runtime._statement(statement).text
        sent.append(statement)
        return SimpleNamespace(rows=[])

    def replica_address(*, source_id: str, schema_name: str, table_name: str) -> Any:
        return SimpleNamespace(schema=schema_name, table=table_name)

    monkeypatch.setattr(runtime, "execute_engine", execute_engine)
    monkeypatch.setattr(runtime, "replica_address", replica_address)
    monkeypatch.setattr(runtime, "mv_store_broker", lambda: None)
    return sent


# -- the companion store ------------------------------------------------------------------------


def test_each_companion_statement_renders_as_its_former_text():
    store = _Recorded()
    asyncio.run(_drive(store))
    _same_sql(COMPANION_TEXT, store.sent)


@pytest.mark.parametrize("engine_name", ["duckdb", "pg"])
def test_the_companion_store_reads_no_text_at_the_engine_seam(monkeypatch, engine_name):
    runtime = _runtime(engine_name)
    sent = _seam(runtime, monkeypatch)
    store = MaterializationStore(EngineStore(runtime, catalog="cat", reason="test"))
    asyncio.run(_drive(_Held(store)))  # warm-up: the lowering's modules read their templates
    sent.clear()
    _refuse_parse(monkeypatch)
    asyncio.run(_drive(_Held(store)))
    assert len(sent) == len(COMPANION_TEXT)


class _Held:
    """``store`` whose companion reads answer ``held`` (the engine terminal answers no rows)."""

    def __init__(self, store: MaterializationStore) -> None:
        self._store = store
        self.held: list[tuple] = []

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        return self._store.table(schema_name, table_name)

    def schema(self, schema_name: str) -> exp.Table:
        return self._store.schema(schema_name)

    async def run(self, statement: exp.Expr) -> None:
        await self._store.run(statement)

    async def read(self, statement: exp.Expr) -> list[tuple]:
        await self._store.read(statement)
        return self.held if "text_hash" in statement.sql() else []


def test_the_entity_store_names_its_tables_and_schema_as_nodes(monkeypatch):
    runtime = _runtime("pg")
    _seam(runtime, monkeypatch)
    store = EngineStore(runtime, catalog="cat", reason="test")
    table = store.table("sales", "notes")
    assert table.sql(dialect="postgres") == '"cat"."sales"."notes"'
    assert exp.Create(this=store.schema("sales"), kind="SCHEMA", exists=True).sql(
        dialect="postgres"
    ) == ('CREATE SCHEMA IF NOT EXISTS "cat"."sales"')


@pytest.mark.parametrize("engine_name", ["duckdb", "pg", "clickhouse"])
def test_the_entity_store_prepares_its_schema_with_no_text_read(monkeypatch, engine_name):
    runtime = _runtime(engine_name)
    sent = _seam(runtime, monkeypatch)
    catalog = None if engine_name == "clickhouse" else "cat"
    store = EngineStore(runtime, catalog=catalog, reason="test")
    asyncio.run(store.prepare())
    _refuse_parse(monkeypatch)
    asyncio.run(store.prepare())
    target = '"entities"' if catalog is None else '"cat"."entities"'
    monkeypatch.undo()
    assert sent[1] == _physical_text(
        _runtime(engine_name),
        sqlglot.parse_one(f"CREATE SCHEMA IF NOT EXISTS {target}", read="postgres"),
    )


# -- the domain-table store ---------------------------------------------------------------------


ADDED = datetime.datetime(2026, 12, 1, 9, 30, tzinfo=datetime.timezone.utc)
DOCUMENT = (5, "Policy", "policy.md", "upload", "ann", ADDED, None)
SECTIONS = (
    ("5-1", 5, 1, "Scope", None, "It's late.", "abc"),
    ("5-2", 5, 2, None, 3, "Body", "def"),
)
TARGET = '"cat"."views"."library_documents__a"'
DOMAIN_TEXT = {
    domain_tables.DOCUMENTS: [
        f"DELETE FROM {TARGET} WHERE id = 5",
        f"INSERT INTO {TARGET} (id, title, source, source_kind, added_by, added_at, "
        "refreshed_at) VALUES (5, 'Policy', 'policy.md', 'upload', 'ann', "
        "CAST('2026-12-01T09:30:00+00:00' AS TIMESTAMPTZ), NULL)",
    ],
    domain_tables.SECTIONS: [
        f"DELETE FROM {TARGET} WHERE document_id = 5",
        f"INSERT INTO {TARGET} (id, document_id, ordinal, heading, page, body, content_sha256) "
        "VALUES ('5-1', 5, 1, 'Scope', NULL, 'It''s late.', 'abc'), "
        "('5-2', 5, 2, NULL, 3, 'Body', 'def')",
    ],
}


def _target() -> exp.Table:
    return exp.table_("library_documents__a", db="views", catalog="cat", quoted=True)


@pytest.mark.parametrize("kind", [domain_tables.DOCUMENTS, domain_tables.SECTIONS])
def test_each_domain_table_statement_renders_as_its_former_text(kind):
    rows = domain_tables.DocumentRows(DOCUMENT, SECTIONS)
    _same_sql(DOMAIN_TEXT[kind], domain_tables.statements(_target(), kind, 5, rows))


def test_a_document_gone_is_deleted_alone():
    trees = domain_tables.statements(
        _target(), domain_tables.DOCUMENTS, 5, domain_tables.DocumentRows(None, ())
    )
    _same_sql(DOMAIN_TEXT[domain_tables.DOCUMENTS][:1], trees)


@pytest.mark.parametrize("engine_name", ["duckdb", "pg"])
def test_the_domain_table_store_reads_no_text_at_the_engine_seam(monkeypatch, engine_name):
    runtime = _runtime(engine_name)
    sent = _seam(runtime, monkeypatch)
    store = domain_tables.OwnedStore(runtime, "test")
    rows = domain_tables.DocumentRows(DOCUMENT, SECTIONS)

    async def refresh() -> None:
        for kind in (domain_tables.DOCUMENTS, domain_tables.SECTIONS):
            for statement in domain_tables.statements(_target(), kind, 5, rows):
                await store.run(statement)

    asyncio.run(refresh())
    sent.clear()
    _refuse_parse(monkeypatch)
    asyncio.run(refresh())
    assert len(sent) == 4
