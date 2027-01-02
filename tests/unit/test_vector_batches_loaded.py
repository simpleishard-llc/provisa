# Copyright (c) 2026 Kenneth Stott
# Canary: ec1484d4-6f80-40b3-96a2-4d807f1e6d48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282, REQ-990, REQ-2404: a batch of vectors is handed to the store as Arrow or a bulk load
wherever the store's engine takes one, never as SQL text, and the event loop answers meanwhile; a
statement that stays text is not tried for a function's name at each of its numbers."""

# Requirements: REQ-2282, REQ-990, REQ-2404

from __future__ import annotations

import asyncio
import random
import time
from array import array
from types import SimpleNamespace
from typing import Any

import pyarrow as pa
import pytest
import sqlglot
from sqlglot import exp

from provisa.entities.runner import BrokerStore, EngineStore
from provisa.federation.arrow_append import copy_statement, csv_rows
from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from provisa.federation.engine import build_engine
from provisa.federation.materialize_broker import get_broker
from provisa.federation.pg_runtime import PgFederationRuntime
from provisa.transpiler import function_macros
from provisa.transpiler.transpile import transpile
from provisa.vector import text_embedding
from provisa.vector.chunks import Span
from provisa.vector.text_embedding import (
    COMPANION_IR,
    Chunk,
    Companion,
    Embedded,
    Made,
    declare,
    vectors,
    vectors_by_hash,
    write,
)
from provisa.vector.text_runtime import MaterializationStore
from tests.frozen_heap import heap_frozen_as_a_ready_worker_freezes_it

NOTES = Companion(table_id=7, domain_id="sales", table_name="notes", column_name="body")
NOW = "2026-12-12 12:00:00"
DIMENSIONS = 384


def _made(rows: int, dimensions: int = DIMENSIONS) -> list[Made]:
    draw = random.Random(1)
    return [
        (f"k{i}", f"h{i}", [Chunk(0, 9, [draw.gauss(0, 0.05) for _ in range(dimensions)])])
        for i in range(rows)
    ]


def _single(vector: list[float]) -> list[float]:
    """``vector`` as a REAL column holds it."""
    return list(array("f", vector))


class Broker:
    """The embedded store's broker, each statement it runs recorded."""

    def __init__(self, path: str) -> None:
        self._broker = get_broker(path)
        self.statements: list[str] = []

    def execute(self, sql: str, *, written: Any = None) -> Any:
        self.statements.append(sql)
        return self._broker.execute(sql, written=written)

    def append_arrow(self, schema: str, table: str, batch: pa.RecordBatch) -> None:
        self._broker.append_arrow(schema, table, batch)


def _address(*, source_id: str, schema_name: str, table_name: str) -> Any:
    del source_id
    return SimpleNamespace(schema=schema_name, table=table_name)


@pytest.fixture
def embedded(tmp_path):
    broker = Broker(str(tmp_path / "store.duckdb"))
    runtime = SimpleNamespace(replica_address=_address)
    store = MaterializationStore(BrokerStore(runtime, broker, reason="test"), pgvector=False)
    return SimpleNamespace(store=store, broker=broker)


async def test_the_embedded_store_takes_the_vectors_as_arrow_and_no_statement_holds_them(embedded):
    made = _made(5)
    await declare(embedded.store, NOTES)
    await write(embedded.store, NOTES, "m", Embedded(made, []), held=[], held_refused=[], now=NOW)
    held = await vectors(embedded.store, NOTES, "m")
    assert held == {k: [_single(c.vector) for c in chunks] for k, _, chunks in made}
    assert not [s for s in embedded.broker.statements if s.startswith("INSERT") and "k0" in s]
    table = embedded.store.table(NOTES.schema_name, NOTES.name).sql("duckdb")
    rows = embedded.broker.execute(f"SELECT DISTINCT model, embedded_at::TEXT FROM {table}")
    assert [tuple(r) for r in rows] == [("m", NOW)]


async def test_a_vector_is_read_as_the_reals_its_column_holds_however_a_client_spells_them():
    """PostgreSQL and Trino send a REAL as its shortest digits, DuckDB as its exact value."""
    vector = _made(1)[0][2][0].vector
    spelled = [float(text) for text in pa.array(vector, pa.float32()).cast(pa.string()).to_pylist()]
    assert spelled != _single(vector)

    class Store:
        def table(self, schema_name: str, table_name: str) -> exp.Table:
            return exp.table_(table_name, db=schema_name, quoted=True)

        async def read(self, statement: exp.Expr) -> list[tuple]:
            return [("k0", spelled) if len(statement.expressions) == 2 else ("k0", 0, 9, spelled)]

    store: Any = Store()
    assert await vectors(store, NOTES, "m") == {"k0": [_single(vector)]}
    by_hash = await vectors_by_hash(store, NOTES, "m", ["k0"])
    assert by_hash == {"k0": {Span(0, 9): _single(vector)}}


def test_a_batch_is_built_without_importing_a_module():
    """A module imported on the thread the batch is built on holds the interpreter while it loads,
    the event loop's thread included: Arrow converting a Python list loads pandas the first time a
    process does it, which held the loop over a second. The batch is built from buffers alone, so
    the first batch a process stores imports nothing, whatever ran before it."""
    import subprocess
    import sys

    probe = (
        "import sys\n"
        "import pyarrow\n"
        "from tests.unit.test_vector_batches_loaded import _made, NOW\n"
        "from provisa.vector.text_embedding import _batch\n"
        "made = _made(3)\n"
        "before = set(sys.modules)\n"
        "batch = _batch(made, 'm', NOW)\n"
        "print(sorted(set(sys.modules) - before))\n"
        "print(batch.to_pylist()[0]['embedded_at'].isoformat(), batch.column(0).to_pylist())\n"
    )
    said = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert said == ["[]", "2026-12-12T12:00:00 ['k0', 'k1', 'k2']"]


async def test_the_event_loop_answers_while_a_batch_is_stored(embedded):
    await declare(embedded.store, NOTES)
    batch = Embedded(_made(1000), [])
    longest = 0.0

    async def answering() -> None:
        nonlocal longest
        while True:
            asked = time.perf_counter()
            await asyncio.sleep(0.001)
            longest = max(longest, time.perf_counter() - asked)

    # A full collection of what a shard's earlier tests left alive stops every thread, the loop's
    # included, and was counted as the store's (Unit run 53221421110).
    with heap_frozen_as_a_ready_worker_freezes_it():
        beat = asyncio.create_task(answering())
        await asyncio.sleep(0.01)
        await write(embedded.store, NOTES, "m", batch, held=[], held_refused=[], now=NOW)
        beat.cancel()
    assert longest < 0.5, f"the loop was held {longest:.2f}s"  # an INSERT of 104 held it 2 to 3 s


@pytest.mark.parametrize("dialect", ["duckdb", "trino", "clickhouse", "bigquery"])
def test_a_statement_is_not_tried_for_a_name_at_each_of_its_numbers(dialect):
    made = _made(104)
    said = "SELECT " + ", ".join(repr(v) for _, _, [c] in made for v in c.vector)
    assert not function_macros.mentioned(said[:200], dialect)  # its patterns compiled
    started = time.perf_counter()
    assert not function_macros.mentioned(said, dialect)
    assert time.perf_counter() - started < 0.5  # 1.7 s when every name was tried at each number


@pytest.mark.parametrize("dialect", ["duckdb", "trino", "bigquery", "postgres"])
def test_no_step_of_a_lowering_reads_the_numbers_of_a_vector(dialect, monkeypatch):
    """The text each step's mention test reads holds none of them, so twenty tests cost nothing."""
    read: list[str] = []
    elided = function_macros.without_number_lists
    monkeypatch.setattr(
        function_macros, "without_number_lists", lambda sql: read.append(elided(sql)) or read[-1]
    )
    vector = text_embedding._vector(_made(1)[0][2][0].vector)
    written = transpile(exp.select(vector), dialect, generated=False)
    assert read and max(map(len, read)) < 100 < len(written)


def test_a_mention_beside_a_list_of_numbers_is_still_told():
    numbers = ", ".join(["-0.5"] * 20)
    told = [f"SELECT ARRAY[1, {numbers}, md5(x)]", f"SELECT ARRAY[1, {numbers}, '1.5'::integer]"]
    assert all(function_macros.mentioned(sql, "trino") for sql in told)
    assert not function_macros.mentioned(f"SELECT ARRAY[1, {numbers}, 2]", "trino")


@pytest.mark.parametrize("sql", ["SELECT 1, md5(x)", 'SELECT 1,"md5" (x)', "SELECT 1e5, MD5(x)"])
def test_a_call_among_numbers_is_still_told(sql):
    assert function_macros.mentioned(sql, "trino")


@pytest.mark.parametrize("dialect", ["trino", "bigquery", "databricks", "clickhouse", "postgres"])
def test_a_vector_left_as_text_is_written_as_the_array_of_its_numbers(dialect):
    vector = [0.5, -1e-7, 3.0, 0.1]
    select = exp.select(text_embedding._vector(vector))
    literal = "SELECT CAST(ARRAY[0.5, -1.00000001e-07, 3.0, 0.100000001] AS REAL[])"
    was = transpile(sqlglot.parse_one(literal, read="postgres"), dialect, generated=False)
    assert transpile(select, dialect, generated=False) == was


def _batch(rows: list[Made]) -> pa.RecordBatch:
    return text_embedding._batch(rows, 'it\'s "m"', NOW)


def test_a_postgres_store_is_sent_a_copy_of_the_batch():
    long = [Chunk(0, 90, [0.5, -1e-7]), Chunk(80, 120, [1.0, 2.0])]
    batch = _batch([("k,1", "", long), ('["a", "b"]', "h", [Chunk(0, 4, [3.0, 0.1])])])
    assert copy_statement("sales", "notes", batch.schema.names) == (
        'COPY "sales"."notes" ("row_key", "chunk", "chunk_start", "chunk_stop", "vector", '
        '"text_hash", "model", "embedded_at") '
        "FROM STDIN WITH (FORMAT csv)"
    )
    stamp, model = "2026-12-12 12:00:00.000000", 'it\'s ""m""'
    assert csv_rows(batch).read().decode().splitlines() == [
        # Each row's chunk 0 after every other chunk (REQ-427).
        f'"k,1","1","80","120","{{1,2}}","","{model}","{stamp}"',
        f'"k,1","0","0","90","{{0.5,-1e-7}}","","{model}","{stamp}"',
        f'"[""a"", ""b""]","0","0","4","{{3,0.1}}","h","{model}","{stamp}"',
    ]


def test_a_list_a_copy_would_write_wrong_is_refused():
    texts = pa.record_batch({"a": pa.array([["x,y"]])})
    with pytest.raises(TypeError, match="only lists of floats"):
        csv_rows(texts)
    with pytest.raises(ValueError, match="holding a NULL"):
        csv_rows(pa.record_batch({"a": pa.array([[1.0, None]], pa.list_(pa.float32()))}))


async def test_the_postgres_engine_copies_on_its_own_connection():
    sent: list[tuple[str, bytes]] = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def copy_expert(self, sql, data):
            sent.append((sql, data.read()))

    from provisa.federation.land_guard import LandGuard

    runtime: Any = PgFederationRuntime.__new__(PgFederationRuntime)
    runtime._con = SimpleNamespace(cursor=Cursor)
    runtime._land_guard = LandGuard("test")
    batch = _batch(_made(3, 4))
    await runtime.append_arrow(schema="sales", table="notes", columns=COMPANION_IR, batch=batch)
    assert sent == [
        (copy_statement("sales", "notes", batch.schema.names), csv_rows(batch).getvalue())
    ]


async def test_the_clickhouse_engine_inserts_the_batch_itself():
    runtime = ClickHouseFederationRuntime.embedded()
    try:
        runtime._backend.command("CREATE DATABASE IF NOT EXISTS vector_batches")
        create = text_embedding._create(
            exp.table_("notes", db="vector_batches", quoted=True), text_embedding.COMPANION_COLUMNS
        )
        ddl = transpile(create, "clickhouse", generated=False)
        runtime._backend.command(f"{ddl} ENGINE = Memory")
        made = _made(3, 4)
        await runtime.append_arrow(
            schema="vector_batches", table="notes", columns=COMPANION_IR, batch=_batch(made)
        )
        rows, _ = runtime._backend.query(
            "SELECT row_key, vector, toString(embedded_at) FROM vector_batches.notes ORDER BY row_key"
        )
        assert [(r[0], list(r[1]), r[2]) for r in rows] == [
            (k, _single(c.vector), f"{NOW}.000000") for k, _, [c] in made
        ]
    finally:
        runtime._backend.command("DROP DATABASE IF EXISTS vector_batches")
        runtime.close()


async def test_the_duckdb_engine_writes_an_attached_store_from_the_batch():
    import duckdb

    from provisa.federation.land_guard import LandGuard

    runtime: Any = DuckDBFederationRuntime.__new__(DuckDBFederationRuntime)
    runtime._con = duckdb.connect()
    runtime._land_guard = LandGuard("test")
    runtime.ensure_materialize_attached = lambda: "mat_store"
    runtime._store_is_duckdb = lambda: False
    runtime._con.execute("ATTACH ':memory:' AS mat_store")
    runtime._con.execute("CREATE SCHEMA mat_store.sales")
    runtime._con.execute(
        "CREATE TABLE mat_store.sales.notes (row_key TEXT, chunk BIGINT, chunk_start BIGINT, "
        "chunk_stop BIGINT, vector FLOAT[], text_hash TEXT, "
        "model TEXT, embedded_at TIMESTAMP)"
    )
    made = _made(3, 4)
    await runtime.append_arrow(
        schema="sales", table="notes", columns=COMPANION_IR, batch=_batch(made)
    )
    rows = runtime._con.execute(
        "SELECT row_key, vector FROM mat_store.sales.notes ORDER BY row_key"
    ).fetchall()
    assert rows == [(k, _single(c.vector)) for k, _, [c] in made]


@pytest.mark.parametrize(
    ("dsn", "takes"),
    [("postgresql://u:p@h/db", True), ("mysql+pymysql://u:p@h/db", False)],
)
def test_trino_hands_a_batch_to_the_store_behind_it_where_that_is_postgres(monkeypatch, dsn, takes):
    engine = build_engine("trino")
    monkeypatch.setattr(type(engine), "materialize_store", lambda self: dsn)
    assert engine.backend.takes_arrow is takes


async def test_an_engine_store_asks_its_engine_and_addresses_the_table_as_its_own():
    loaded: list[dict] = []

    async def append_arrow(**sent: Any) -> None:
        loaded.append(sent)

    runtime = SimpleNamespace(takes_arrow=True, append_arrow=append_arrow, replica_address=_address)
    store = EngineStore(runtime, catalog="cat", reason="test")
    batch = _batch(_made(2, 4))
    assert store.takes_arrow
    await store.load("sales", "notes", COMPANION_IR, batch)
    assert loaded == [
        {"schema": "sales", "table": "notes", "columns": COMPANION_IR, "batch": batch}
    ]
