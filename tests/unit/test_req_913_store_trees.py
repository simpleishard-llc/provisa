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
import re
from types import SimpleNamespace
from typing import Any

import duckdb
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
from tests.unit.text_refresh_double import clean_up_rows, refresh_rows

ENGINES = ("duckdb", "pg", "clickhouse")
NOW = "2026-12-02 12:00:00"
COMPANION = text_embedding.Companion(7, "sales", "notes", "body")
EMBEDDING = '"cat"."sales"."notes__body_embedding"'
MANIFEST = '"cat"."embeddings"."companions"'
REFUSED = '"cat"."embeddings"."refused"'
PROGRESS = '"cat"."embeddings"."progress"'
CHANGED = '"cat"."embeddings"."changed"'
FOLLOWING = '"cat"."embeddings"."following"'
MATCH = "domain_id = 'sales' AND table_name = 'notes' AND column_name = 'body'"
AT = "CAST('2026-12-02 12:00:00' AS TIMESTAMP)"
VECTOR = "CAST(ARRAY[1.0, 2.5] AS REAL[])"
INTO_EMBEDDING = (
    f"INSERT INTO {EMBEDDING} (row_key, chunk, chunk_start, chunk_stop, vector, text_hash, model, "
    "embedded_at) VALUES "
)
INTO_PROGRESS = (
    f"INSERT INTO {PROGRESS} "
    "(domain_id, table_name, column_name, texts, model, started_at, finished_at) VALUES "
)


FOLLOWED = (
    "domain_id, table_name, column_name, edits, change_time, read_to, checked_at, cleaned_at, "
    "cleaned, not_cleaned"
)


def _follows(cleaned_at: str, cleaned: int) -> str:
    return (
        f"INSERT INTO {FOLLOWING} ({FOLLOWED}) VALUES ('sales', 'notes', 'body', 'not_followed', "
        f"CAST(NULL AS TEXT), CAST(NULL AS TEXT), {AT}, {cleaned_at}, {cleaned}, "
        "CAST(NULL AS TEXT))"
    )


def _started(texts: int, model: str) -> list[str]:
    """What a refresh says of itself as it starts, and asks of what is held."""
    return [
        f"{INTO_PROGRESS}('sales', 'notes', 'body', {texts}, '{model}', {AT}, "
        "CAST(NULL AS TIMESTAMP))",
        f"SELECT COUNT(*) FROM {EMBEDDING} WHERE model = '{model}' AND chunk = 0",
        f"SELECT COUNT(*) FROM {REFUSED} WHERE ({MATCH}) AND model = '{model}'",
    ]


def _hashes(keys: str) -> list[str]:
    return [
        f"SELECT row_key, text_hash FROM {EMBEDDING} WHERE chunk = 0 AND row_key IN ({keys})",
        f"SELECT row_key, text_hash FROM {REFUSED} WHERE ({MATCH}) AND row_key IN ({keys})",
    ]


def _made(model: str, hashes: str) -> str:
    return (
        f"SELECT text_hash, chunk_start, chunk_stop, vector FROM {EMBEDDING} "
        f"WHERE model = '{model}' "
        f"AND text_hash IN ({hashes})"
    )


def _ended(texts: int, model: str) -> str:
    return f"{INTO_PROGRESS}('sales', 'notes', 'body', {texts}, '{model}', {AT}, {AT})"


#: The text each companion statement is written as, in the order :func:`_drive` first sends it.
COMPANION_TEXT = [
    'CREATE SCHEMA IF NOT EXISTS "cat"."embeddings"',
    f"CREATE TABLE IF NOT EXISTS {REFUSED} (domain_id TEXT, table_name TEXT, column_name TEXT, "
    "row_key TEXT, text_hash TEXT, model TEXT, reason TEXT)",
    f"CREATE TABLE IF NOT EXISTS {PROGRESS} (domain_id TEXT, table_name TEXT, column_name TEXT, "
    "texts BIGINT, model TEXT, started_at TIMESTAMP, finished_at TIMESTAMP)",
    f"CREATE TABLE IF NOT EXISTS {CHANGED} "
    "(domain_id TEXT, table_name TEXT, column_name TEXT, row_key TEXT, noted TEXT)",
    f"CREATE TABLE IF NOT EXISTS {FOLLOWING} (domain_id TEXT, table_name TEXT, "
    "column_name TEXT, edits TEXT, change_time TEXT, read_to TEXT, checked_at TIMESTAMP, "
    "cleaned_at TIMESTAMP, cleaned BIGINT, not_cleaned TEXT)",
    f"CREATE TABLE IF NOT EXISTS {MANIFEST} "
    "(domain_id TEXT, table_id BIGINT, table_name TEXT, column_name TEXT)",
    'CREATE SCHEMA IF NOT EXISTS "cat"."sales"',
    f"CREATE TABLE IF NOT EXISTS {EMBEDDING} "
    "(row_key TEXT, chunk BIGINT, chunk_start BIGINT, chunk_stop BIGINT, vector REAL[], "
    "text_hash TEXT, model TEXT, embedded_at TIMESTAMP)",
    f"DELETE FROM {MANIFEST} WHERE {MATCH}",
    f"INSERT INTO {MANIFEST} (domain_id, table_id, table_name, column_name) VALUES "
    "('sales', 7, 'notes', 'body')",
    "SELECT domain_id, table_id, table_name, column_name FROM "
    f"{MANIFEST} ORDER BY domain_id, table_name, column_name",
    f"SELECT row_key, vector FROM {EMBEDDING} WHERE model = 'm''1' ORDER BY row_key, chunk",
    # The first refresh: two new rows.
    f"SELECT DISTINCT model FROM {EMBEDDING}",
    f"SELECT DISTINCT model FROM {REFUSED} WHERE {MATCH}",
    f"SELECT {FOLLOWED} FROM {FOLLOWING}",
    f"SELECT noted, row_key FROM {CHANGED} WHERE {MATCH}",
    f"DELETE FROM {PROGRESS} WHERE {MATCH}",
    *_started(2, "m"),
    *_hashes("'k1', 'gone'"),
    _made("m", "'old', 'h'"),
    f"DELETE FROM {EMBEDDING} WHERE row_key IN ('k1', 'gone')",
    f"{INTO_EMBEDDING}('k1', 0, 0, 5, {VECTOR}, 'old', 'm', {AT}), "
    f"('gone', 0, 0, 1, {VECTOR}, 'h', 'm', {AT})",
    f"DELETE FROM {FOLLOWING} WHERE {MATCH}",
    _follows("CAST(NULL AS TIMESTAMP)", 0),
    _ended(2, "m"),
    # A full check over held rows: one changed, one new.
    *_hashes("'k1', 'k''2'"),
    _made("m", "'h1', 'h2'"),
    f"DELETE FROM {EMBEDDING} WHERE row_key IN ('k1', 'k''2')",
    f"{INTO_EMBEDDING}('k1', 0, 0, 4, {VECTOR}, 'h1', 'm', {AT}), "
    f"('k''2', 0, 0, 1, {VECTOR}, 'h2', 'm', {AT})",
    # The cleanup of the one gone.
    f"SELECT COUNT(*) FROM {EMBEDDING} WHERE chunk = 0",
    f"SELECT COUNT(*) FROM {REFUSED} WHERE {MATCH}",
    f"SELECT row_key FROM {EMBEDDING} WHERE chunk = 0 ORDER BY row_key LIMIT 50000",
    f"SELECT row_key FROM {REFUSED} WHERE {MATCH} ORDER BY row_key LIMIT 50000",
    f"DELETE FROM {EMBEDDING} WHERE row_key IN ('gone')",
    f"DELETE FROM {REFUSED} WHERE ({MATCH}) AND row_key IN ('gone')",
    f"SELECT row_key FROM {EMBEDDING} GROUP BY row_key HAVING MIN(chunk) > 0",
    _follows(AT, 1),
    # One after a model change: every row rebuilt.
    f"DELETE FROM {EMBEDDING} WHERE model <> 'newer'",
    f"DELETE FROM {REFUSED} WHERE ({MATCH}) AND model <> 'newer'",
    *_started(1, "newer"),
    *_hashes("'k1'"),
    _made("newer", "'h1'"),
    f"DELETE FROM {EMBEDDING} WHERE row_key IN ('k1')",
    f"{INTO_EMBEDDING}('k1', 0, 0, 4, {VECTOR}, 'h1', 'newer', {AT})",
    _ended(1, "newer"),
    # One over a row a change event named, and a new one found by its key.
    f"DELETE FROM {CHANGED} WHERE ({MATCH}) AND row_key IN ('k1')",
    f"INSERT INTO {CHANGED} (domain_id, table_name, column_name, row_key, noted) VALUES "
    "('sales', 'notes', 'body', 'k1', 'b1')",
    _started(2, "newer")[0],
    *_hashes("'k''2'"),
    _made("newer", "'h2'"),
    f"DELETE FROM {EMBEDDING} WHERE row_key IN ('k''2')",
    f"{INTO_EMBEDDING}('k''2', 0, 0, 1, {VECTOR}, 'h2', 'newer', {AT})",
    f"DELETE FROM {CHANGED} WHERE ({MATCH}) AND noted IN ('b1')",
    _ended(2, "newer"),
    f"DROP TABLE IF EXISTS {EMBEDDING}",
    f"DELETE FROM {REFUSED} WHERE {MATCH}",
    f"DELETE FROM {CHANGED} WHERE {MATCH}",
]


async def _embed(texts: list[str]) -> list[list[float]]:
    return [[1.0, 2.5] for _ in texts]


def _physical_text(runtime: Any, tree: Any) -> str:
    """The physical statement ``runtime.engine_physical`` lowers ``tree`` to, written once."""
    return runtime.render(runtime.engine_physical(tree))


class _Recorded:
    """A companion store naming its tables under catalog ``cat``, an in-memory DuckDB, recording
    every statement."""

    takes_arrow = False  # each statement is run, and read by the test, as SQL

    def __init__(self) -> None:
        self.sent: list[exp.Expr] = []
        self.db = duckdb.connect()
        self.db.execute("ATTACH ':memory:' AS cat")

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
        self.db.execute(transpile(statement.copy(), "duckdb", generated=False))

    async def read(self, statement: exp.Expr) -> list[tuple]:
        assert isinstance(statement, exp.Expr)
        self.sent.append(statement)
        return self.db.execute(transpile(statement.copy(), "duckdb", generated=False)).fetchall()


async def _drive(store: Any) -> None:
    await text_embedding.declare(store, COMPANION)
    await text_embedding.declared(store)
    await text_embedding.vectors(store, COMPANION, "m'1")
    before = [
        text_embedding.KeyedText("k1", "early", "old"),
        text_embedding.KeyedText("gone", "y", "h"),
    ]
    await refresh_rows(store, COMPANION, before, "m", 2, _embed, now=NOW)
    texts = [
        text_embedding.KeyedText("k1", "late", "h1"),
        text_embedding.KeyedText("k'2", "x", "h2"),
    ]
    await refresh_rows(store, COMPANION, texts, "m", 2, _embed, now=NOW)
    await clean_up_rows(store, COMPANION, texts, now=NOW)
    await refresh_rows(store, COMPANION, texts[:1], "newer", 2, _embed, now=NOW)
    await text_embedding.note_changed(store, COMPANION, ["k1"], noted="b1")
    await refresh_rows(store, COMPANION, texts, "newer", 2, _embed, now=NOW, full=False)
    await text_embedding.drop(store, COMPANION)


def _runtime(engine_name: str) -> EngineRuntime:
    state = SimpleNamespace(view_sql_map={}, replica_routes=None, schema_build_cache={"tables": []})
    return EngineRuntime(build_engine(engine_name), state)


def laid_out(engine_name: str, text: str) -> str:
    """What an engine's statement says of a table's layout beyond ``text``: an entity link table's
    partitioning on ClickHouse, where one entity's links are replaced in one step by it
    (``placed_rows.partitioned_by``)."""
    links = re.match(r'CREATE TABLE IF NOT EXISTS ("s"\.)?"links?_', text)
    return " PARTITION BY COALESCE(entity, '')" if engine_name == "clickhouse" and links else ""


def _same_sql(texts: list[str], trees: list[exp.Expr]) -> None:
    """Each engine renders each tree as it renders the text the statement was written as."""
    assert len(texts) == len(trees)
    for engine_name in ENGINES:
        runtime = _runtime(engine_name)
        for text, tree in zip(texts, trees, strict=True):
            was = _physical_text(runtime, sqlglot.parse_one(text, read="postgres"))
            was += laid_out(engine_name, text)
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
    _same_sql(COMPANION_TEXT, list({t.sql(): t for t in store.sent}.values()))


@pytest.mark.parametrize("engine_name", ["duckdb", "pg"])
def test_the_companion_store_reads_no_text_at_the_engine_seam(monkeypatch, engine_name):
    runtime = _runtime(engine_name)
    sent = _seam(runtime, monkeypatch)
    store = MaterializationStore(
        EngineStore(runtime, catalog="cat", reason="test"), pgvector=engine_name == "pg"
    )
    asyncio.run(_drive(_Held(store)))  # warm-up: the lowering's modules read their templates
    sent.clear()
    _refuse_parse(monkeypatch)
    asyncio.run(_drive(_Held(store)))
    assert len(set(sent)) == len(COMPANION_TEXT)


class _Held:
    """``store``, whose engine terminal answers no rows, with the rows held beside it
    (:class:`_Recorded`)."""

    takes_arrow = False  # each statement is run, and read by the test, as SQL

    def __init__(self, store: MaterializationStore) -> None:
        self._store = store
        self._rows = _Recorded()

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        return self._store.table(schema_name, table_name)

    def schema(self, schema_name: str) -> exp.Table:
        return self._store.schema(schema_name)

    async def run(self, statement: exp.Expr) -> None:
        await self._rows.run(statement)
        await self._store.run(statement)

    async def read(self, statement: exp.Expr) -> list[tuple]:
        rows = await self._rows.read(statement)
        await self._store.read(statement)
        return rows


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
    # REQ-2389: each ends with its heading path, its parent's id and its neighbours' ids.
    ("5-1", 5, 1, "Scope", None, "It's late.", "abc", "Scope", None, None, "5-2"),
    ("5-2", 5, 2, "Who's in", 3, "Body", "def", "Scope > Who's in", "5-1", "5-1", "5-3"),
    ("5-3", 5, 3, None, 4, "Tail", "ghi", None, None, "5-2", None),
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
        f"INSERT INTO {TARGET} (id, document_id, ordinal, heading, page, body, content_sha256, "
        "heading_path, parent_id, previous_id, next_id) "
        "VALUES ('5-1', 5, 1, 'Scope', NULL, 'It''s late.', 'abc', 'Scope', NULL, NULL, '5-2'), "
        "('5-2', 5, 2, 'Who''s in', 3, 'Body', 'def', 'Scope > Who''s in', '5-1', '5-1', '5-3'), "
        "('5-3', 5, 3, NULL, 4, 'Tail', 'ghi', NULL, NULL, '5-2', NULL)",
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
