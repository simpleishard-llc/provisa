# Copyright (c) 2026 Kenneth Stott
# Canary: 6cc58426-6067-4a59-92bb-106a3a225ec0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (EMBEDDING AND TEXT SEARCH AT VOLUME): the nearest texts are found by the store, never
by reading the vectors into Provisa, and a reader whose rules hide rows, or a column with
embeddings of deleted rows, still gets the best of the rows there are to read.

The companion embeddings stand in one DuckDB (or PostgreSQL), the table as the caller reads it in
another: what its rules hide, and what was deleted, is in the first and not in the second.
"""

# Requirements: REQ-2282, REQ-427

from __future__ import annotations

import threading
import json
import math
from types import SimpleNamespace
from typing import Any

import duckdb
import psycopg2
import pytest
from sqlglot import exp

from provisa.federation import pg_runtime
from provisa.federation.pg_backend import PgBackend
from provisa.transpiler.transpile import transpile
from provisa.vector import similarity, text_search
from provisa.vector.text_embedding import Companion, declare, row_key
from provisa.vector.text_runtime import MaterializationStore
from provisa.vector.text_search import SearchColumn, search

QUESTION = "zzz"  # a word no text holds: found by meaning alone
TOWARDS = [1.0, 0.0]


def _vector(i: int) -> list[float]:
    """Row ``i``'s vector: the greater ``i``, the farther from TOWARDS, from half a right angle
    (row 0) to a whole one (row 10,000), each farther than the last by more than a REAL rounds."""
    angle = (1 + i / 10_000) * math.pi / 4
    return [math.cos(angle), math.sin(angle)]


class DuckStore:
    """The materialization store on DuckDB; every row it answered is kept."""

    takes_arrow = False  # each statement is run, and read by the test, as SQL

    def __init__(self) -> None:
        self.db = duckdb.connect()
        self.answered: list[list[tuple]] = []

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        return exp.table_(table_name, db=schema_name, quoted=True)

    def schema(self, schema_name: str) -> exp.Table:
        return exp.Table(db=exp.to_identifier(schema_name, quoted=True))

    async def run(self, statement: exp.Expr) -> None:
        self.db.cursor().execute(transpile(statement, "duckdb", generated=False))

    async def read(self, statement: exp.Expr) -> list[tuple]:
        rows = self.db.cursor().execute(transpile(statement, "duckdb", generated=False)).fetchall()
        self.answered.append(rows)
        return rows


def _companion(name: str = "notes") -> Companion:
    return Companion(7, "sales", name, "body")


async def _hold(store: Any, companion: Companion, vectors: dict[str, list[float]]) -> None:
    await declare(store, companion)
    store.db.executemany(
        f'INSERT INTO "sales"."{companion.name}" VALUES (?, 0, 0, 9, ?, ?, ?, ?)',
        [(k, v, f"h{k}", "m", "2026-12-12 12:00:00") for k, v in vectors.items()],
    )


def _column(name: str = "notes", keys: tuple[str, ...] = ("id",)) -> SearchColumn:
    return SearchColumn(
        companion=_companion(name),
        domain="sales",
        table=name,
        column="body",
        table_ref=exp.table_(name, db="sales", quoted=True),
        column_sql=exp.column("body", quoted=True),
        key_sql=tuple(exp.column(k, quoted=True) for k in keys),
        state="plain",
        source="s",
    )


class Caller:
    """A caller's governed reads: a DuckDB holding only the rows it reads, each answer cut at
    ``row_limit`` as the pipeline cuts a role's."""

    def __init__(self, ids: Any, *, name: str = "notes", row_limit: int | None = None) -> None:
        self.db = duckdb.connect()
        self.row_limit = row_limit
        self.sent: list[str] = []
        self.db.execute('CREATE SCHEMA "sales"')
        self.db.execute(f'CREATE TABLE "sales"."{name}" ("id" INTEGER, "body" TEXT)')
        for i in ids:
            self.db.execute(f'INSERT INTO "sales"."{name}" VALUES (?, ?)', [i, f"text {i}"])

    async def read(self, sql: str) -> list[tuple]:
        self.sent.append(sql)
        rows = self.db.cursor().execute(transpile(sql, "duckdb", generated=False)).fetchall()
        return rows if self.row_limit is None else rows[: self.row_limit]


async def _search(store: Any, read: Any, columns: list[SearchColumn], **how: Any) -> list[dict]:
    asked = {"k": 3, "question": QUESTION, **how}
    found = await search(
        asked["question"],
        columns,
        [],
        asked["k"],
        store=store,
        model_id="m",
        question_vector=TOWARDS,
        read=read,
        corrected={},
    )
    return found["hits"]


def _keys(hits: list[dict]) -> list[str]:
    return [h["row_key"] for h in hits]


async def _notes(count: int) -> DuckStore:
    store = DuckStore()
    await _hold(store, _companion(), {str(i): _vector(i) for i in range(count)})
    return store


# -- the reader's rules decide which rows are ranked -------------------------------------------


async def test_a_reader_of_few_rows_gets_the_nearest_of_them():
    """500 rows the reader may not read are nearer than any it may."""
    caller = Caller([510, 560, 530, 599, 520])
    hits = await _search(await _notes(600), caller.read, [_column()])
    assert _keys(hits) == ["510", "520", "530"]


async def test_a_reader_of_many_rows_gets_the_nearest_of_them(monkeypatch):
    """More rows than are ranked as the reader's own: the next nearest are tried until there are
    enough."""
    monkeypatch.setattr(text_search, "KEYS_PER_READ", 20)
    monkeypatch.setattr(text_search, "OWN_ROWS_PAGES", 2)
    caller = Caller(range(500, 900))
    hits = await _search(await _notes(900), caller.read, [_column()])
    assert _keys(hits) == ["500", "501", "502"]


async def test_a_row_limit_hides_no_nearer_row(monkeypatch):
    """A read the caller's row limit cuts short says nothing of the rows it left out."""
    monkeypatch.setattr(text_search, "OWN_ROWS_PAGES", 2)
    for readable in ([510, 560, 530, 599, 520, 505, 590], range(500, 900)):
        caller = Caller(reversed(readable), row_limit=2)
        hits = await _search(await _notes(900), caller.read, [_column()])
        assert _keys(hits) == [str(i) for i in sorted(readable)[:3]]


async def test_embeddings_of_deleted_rows_take_no_place():
    caller = Caller([40, 41])  # rows 0 to 39 were deleted; their embeddings stay
    hits = await _search(await _notes(42), caller.read, [_column()])
    assert _keys(hits) == ["40", "41"]


async def test_a_reader_of_nothing_is_answered_nothing():
    caller = Caller([])
    assert await _search(await _notes(100), caller.read, [_column()]) == []


async def test_a_key_of_two_columns_is_ranked_for_its_reader(monkeypatch):
    monkeypatch.setattr(text_search, "KEYS_PER_READ", 4)
    store = DuckStore()
    vectors = {row_key([f"r{i % 3}", i]): _vector(i) for i in range(200)}
    await _hold(store, _companion(), vectors)
    caller = Caller([])
    caller.db.execute('ALTER TABLE "sales"."notes" ADD COLUMN "region" TEXT')
    for i in (190, 151, 170, 163, 188, 199, 152):
        caller.db.execute(
            'INSERT INTO "sales"."notes" ("region", "id", "body") VALUES (?, ?, ?)',
            [f"r{i % 3}", i, f"text {i}"],
        )
    hits = await _search(store, caller.read, [_column(keys=("region", "id"))])
    assert _keys(hits) == [row_key([f"r{i % 3}", i]) for i in (151, 152, 163)]


class IndexedStore(DuckStore):
    """A store whose vector index ranks first and filters after: of a ranking in the order it
    serves it answers ``held`` rows at most, however many were asked for."""

    held = 2

    async def read(self, statement: exp.Expr) -> list[tuple]:
        rows = await super().read(statement)
        order = statement.args["order"].expressions
        served = len(order) == 1 and not statement.find(exp.Coalesce)
        return rows[: self.held] if served else rows


async def test_an_index_that_answers_short_hides_no_row():
    store = IndexedStore()
    await _hold(store, _companion(), {str(i): _vector(i) for i in range(50)})
    hits = await _search(store, Caller(range(50)).read, [_column()])
    assert _keys(hits) == ["0", "1", "2"]


# -- the store ranks ---------------------------------------------------------------------------


async def test_no_vector_is_read_into_provisa_and_only_the_candidates_are():
    store = await _notes(5_000)
    hits = await _search(store, Caller(range(5_000)).read, [_column()])
    assert _keys(hits) == ["0", "1", "2"]
    assert not any(isinstance(v, list) for rows in store.answered for r in rows for v in r)
    assert sum(len(rows) for rows in store.answered) <= 3 * text_search.CANDIDATES_PER_HIT


async def test_a_row_found_by_keyword_is_scored_by_its_meaning_too():
    """Row 4000 is far past the nearest candidates; its words find it, and its meaning counts."""
    store = await _notes(5_000)
    hits = await _search(store, Caller(range(5_000)).read, [_column()], question="4000")
    by_key = {h["row_key"]: h for h in hits}
    expected = text_search.MEANING_WEIGHT * _vector(4000)[0] + text_search.KEYWORD_WEIGHT
    assert by_key["4000"]["score"] == pytest.approx(expected, abs=1e-3)


async def test_a_zero_vector_is_the_farthest():
    store = DuckStore()
    vectors = {"1": [0.0, 0.0], "2": _vector(9_000), "3": _vector(1)}
    await _hold(store, _companion(), vectors)
    hits = await _search(store, Caller([1, 2, 3]).read, [_column()])
    assert _keys(hits) == ["3", "2", "1"]
    assert hits[-1]["score"] == 0.0


async def test_the_columns_are_searched_at_once():
    """Neither column's read answers before the other's has begun, though each blocks its thread
    as a driver's read does."""
    store = await _notes(10)
    await _hold(store, _companion("memos"), {str(i): _vector(i) for i in range(10)})
    notes, memos = Caller(range(10)), Caller(range(10), name="memos")
    begun: set[str] = set()
    both = threading.Event()

    async def read(sql: str) -> list[tuple]:
        table = "memos" if '"memos"' in sql else "notes"
        begun.add(table)
        if len(begun) == 2:
            both.set()
        assert both.wait(10)
        return await (memos if table == "memos" else notes).read(sql)

    hits = await _search(store, read, [_column(), _column("memos")], k=4)
    assert sorted((h["table"], h["row_key"]) for h in hits) == [
        ("memos", "0"),
        ("memos", "1"),
        ("notes", "0"),
        ("notes", "1"),
    ]


async def test_one_columns_failure_names_it_and_every_columns_is_the_searchs():
    """REQ-2282 (SEARCH STREAMS BY DATABASE): a source that fails never fails the search."""
    store = await _notes(10)
    await _hold(store, _companion("memos"), {str(i): _vector(i) for i in range(10)})
    notes = Caller(range(10))

    async def read(sql: str) -> list[tuple]:
        if '"memos"' in sql:
            raise RuntimeError("the database's own words")
        return await notes.read(sql)

    async def searched(columns: list[SearchColumn]) -> dict:
        return await search(
            QUESTION,
            columns,
            [],
            3,
            store=store,
            model_id="m",
            question_vector=TOWARDS,
            read=read,
            corrected={},
        )

    found = await searched([_column(), _column("memos")])
    assert _keys(found["hits"]) == ["0", "1", "2"]
    assert found["not_searched"] == [
        {"domain": "sales", "table": "memos", "column": "body", "reason": text_search.FAILED}
    ]
    with pytest.raises(text_search.SearchFailed) as failed:
        await searched([_column("memos")])
    assert "own words" not in str(failed.value)


# -- each store's form -------------------------------------------------------------------------


class PgInner:
    """The entity store of a PostgreSQL engine, on one connection."""

    def __init__(self, con: Any) -> None:
        self.con = con
        self.sent: list[str] = []

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        return exp.table_(table_name, db=schema_name, quoted=True)

    async def read(self, statement: exp.Expr) -> list[tuple]:
        sql = transpile(statement, "postgres", generated=False)
        self.sent.append(sql)
        with self.con.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()


@pytest.fixture
def pg(control_plane):
    """A PostgreSQL with pgvector, holding a companion of 300 rows and a zero vector."""
    con = psycopg2.connect(control_plane.url.replace("postgresql+psycopg", "postgresql"))
    con.autocommit = True
    with con.cursor() as cur:
        cur.execute('CREATE SCHEMA "sales"')
        cur.execute(
            f'CREATE TABLE "sales"."{_companion().name}" '
            "(row_key TEXT, chunk BIGINT, chunk_start BIGINT, chunk_stop BIGINT, vector REAL[], "
            "text_hash TEXT, model TEXT, embedded_at TIMESTAMP)"
        )
        rows = [(str(i), _vector(i * 30)) for i in range(300)] + [("zero", [0.0, 0.0])]
        cur.executemany(
            f"INSERT INTO \"sales\".\"{_companion().name}\" VALUES (%s, 0, 0, 9, %s, 'h', 'm', now())",
            rows,
        )
    yield con
    con.close()


@pytest.mark.parametrize("pgvector", [False, True])
async def test_postgresql_ranks_with_pgvector_and_without(pg, pgvector):
    assert pgvector is False or pg_runtime._install_vector(pg) is True
    inner = PgInner(pg)
    store = MaterializationStore(inner, pgvector=pgvector)
    hits = await _search(store, Caller([250, 260, 270, 299]).read, [_column()])
    assert _keys(hits) == ["250", "260", "270"]
    assert hits[0]["score"] == pytest.approx(
        text_search.MEANING_WEIGHT * _vector(7_500)[0], abs=1e-3
    )
    assert all(("<=>" in sql) is pgvector for sql in inner.sent)


class _Cursor:
    def __init__(self, refuses: tuple[str, ...]) -> None:
        self.refuses = refuses

    def execute(self, sql: str) -> None:
        if sql.startswith(self.refuses):
            raise psycopg2.Error("refused")

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    "refuses, holds", [(("CREATE",), True), (("CREATE", "SELECT"), False), ((), True)]
)
def test_the_engine_holds_pgvector_where_its_distance_runs(refuses, holds):
    con = SimpleNamespace(cursor=lambda: _Cursor(refuses))
    assert pg_runtime._install_vector(con) is holds


def test_the_backend_reports_what_its_runtime_proved():
    backend = PgBackend.__new__(PgBackend)
    assert backend.holds_vectors is False  # no runtime yet
    backend._runtime = type("R", (), {"holds_vectors": True})()
    assert backend.holds_vectors is True


_FORMS = {
    "clickhouse": (
        "(1 - cosineDistance(CAST(vector, 'Array(Float64)'), "
        "JSONExtract('[1.0, 0.5]', 'Array(Float64)')))"
    ),
    "bigquery": ("(1 - COSINE_DISTANCE(CAST(vector AS ARRAY<FLOAT64>), ARRAY<FLOAT64>[1.0, 0.5]))"),
    "databricks": (
        "AGGREGATE(ZIP_WITH(CAST(vector AS ARRAY<DOUBLE>), FROM_JSON('[1.0, 0.5]', "
        "'array<double>'), (x, y) -> x * y), CAST(0 AS DOUBLE), (x, y) -> x + y)"
    ),
}


@pytest.mark.parametrize("dialect", sorted(_FORMS))
def test_each_warehouse_ranks_in_its_own_form(dialect):
    call = similarity.distance_to(exp.column("vector"), [1.0, 0.5], "m")
    tree = exp.select(exp.alias_(call, "distance")).from_("c")
    assert _FORMS[dialect] in similarity.lower(tree, dialect).sql(dialect=dialect)


def test_a_dialect_with_no_form_is_refused_by_name():
    call = similarity.distance_to(exp.column("vector"), [1.0], "m")
    tree = exp.select(call).from_("c")
    with pytest.raises(similarity.SimilarityRefused, match="mysql"):
        similarity.lower(tree, "mysql")


def test_the_question_travels_as_one_text():
    """One literal however many dimensions: no step of the lowering walks its numbers."""
    call = similarity.distance_to(exp.column("vector"), [0.25] * 1536, "m")
    assert len(list(call.walk())) < 10
    assert json.loads(call.expressions[1].this) == [0.25] * 1536
