# Copyright (c) 2026 Kenneth Stott
# Canary: e22ab6b0-c5c2-4357-93ce-3ff2c31b9fab
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-427, REQ-2282 on real stores: the companion embedding table of a ``natural_language``
column is built in the materialization store, and ``search_text`` reads it.

The three stores an org's materialization store can be: the embedded DuckDB file store written
through its broker (``BrokerStore``), a PostgreSQL store written as the engine's SQL
(``EngineStore``), and PostgreSQL reached through a Trino catalog (``EngineStore`` with the
store's catalog, the catalog registered as the product registers a store's, ``store_catalog_spec``).
The tagged columns, their keys, the model and the caller's governance are stood in for as
tests/unit/test_mcp_search_text.py does; everything from the refresh to the answer is the product's:
``refresh_all`` (declare, reconcile, read the texts, embed by hash, write ``REAL[]`` vectors),
``EngineTextSource``, and ``search_text_command`` (``search_as``). The embedding is a fixed vector
per text: no model is called. A role's governed read runs on the same engine, against the view of
the table that role reads.
"""

# Requirements: REQ-427, REQ-428, REQ-2282

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import random
import time
import uuid
from array import array
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
import psycopg2
import pytest
import sqlglot

from provisa.federation.execution_auth import run_as_system
from provisa.transpiler.transpile import lowered_statement, transpile
from provisa.vector.registry import VectorModel
from provisa.vector.text_rows import KeyColumn, TableRead
from tests.helpers import RendersTrees

pytestmark = [pytest.mark.integration]

_RUN = uuid.uuid4().hex[:8]
DOMAIN = f"stx{_RUN}"
SOURCE_SCHEMA = f"{DOMAIN}_src"
ROLE_SCHEMA = f"{DOMAIN}_ro"
CATALOG = f"stx_store_{_RUN}"
MODEL = "stub-3d"

# id, body, confidential, memo
NOTES = [
    (1, "the shipment arrived late and the customer was upset", False, "internal: expedite delay"),
    (2, "ordered two widget pro units for the warehouse", False, "internal: reorder widgets"),
    (3, "confidential: late payment from the board member", True, "internal: hold board payment"),
]
# Each text's vector: what it is about, on axes (delay, product, finance).
MEANING: dict[str, list[float]] = {
    NOTES[0][1]: [1.0, 0.0, 0.1],
    NOTES[1][1]: [0.0, 1.0, 0.0],
    NOTES[2][1]: [0.9, 0.0, 0.9],
    NOTES[0][3]: [0.9, 0.1, 0.0],
    NOTES[1][3]: [0.0, 1.0, 0.0],
    NOTES[2][3]: [0.5, 0.0, 0.8],
}
QUESTION = "late deliveries"
QUESTION_VECTOR = [1.0, 0.0, 0.2]
TABLE_ID = 7
TABLE_READ = TableRead((KeyColumn("id", "integer"),))


def _pg_dsn(host: str | None = None, port: str | None = None) -> str:
    return (
        f"postgresql://{os.environ.get('PG_USER', 'provisa')}:"
        f"{os.environ.get('PG_PASSWORD', 'provisa')}@{host or os.environ.get('PG_HOST', 'localhost')}:"
        f"{port or os.environ.get('PG_PORT', '5432')}/{os.environ.get('PG_DATABASE', 'provisa')}"
    )


def _holds_vectors() -> bool:
    from provisa.federation.pg_runtime import _install_vector

    con = psycopg2.connect(_pg_dsn())
    con.autocommit = True
    try:
        return _install_vector(con)
    finally:
        con.close()


class Engine:
    """One store: how a statement is addressed to it, written for it and run on it."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.dialect = {"duckdb": "duckdb", "postgres": "postgres", "trino": "trino"}[kind]
        self.broker: Any = None
        self.trino: Any = None
        self.catalog: str | None = CATALOG if kind == "trino" else None

    def engine_ref(self, schema: str, table: str) -> str:
        """``schema.table`` as a statement run on the engine names it."""
        if self.kind == "duckdb":
            return f'mat_store."{schema}"."{table}"'
        if self.kind == "trino":
            return f'"{CATALOG}"."{schema}"."{table}"'
        return f'"{schema}"."{table}"'

    def setup(self, pg_sql: str) -> None:
        """A statement that builds the test's own tables, written as PostgreSQL."""
        if self.kind == "duckdb":
            self.broker.execute(transpile(pg_sql, "duckdb", generated=False))
            return
        with psycopg.connect(_pg_dsn(), autocommit=True) as conn:
            conn.execute(pg_sql)  # type: ignore[arg-type]

    def run(self, sql: str) -> list[tuple]:
        """An engine-dialect statement, run on the engine."""
        if self.kind == "duckdb":
            return [tuple(r) for r in self.broker.execute(sql)]
        if self.kind == "postgres":
            with psycopg.connect(_pg_dsn(), autocommit=True) as conn:
                cur = conn.execute(sql)  # type: ignore[arg-type]
                return [tuple(r) for r in cur.fetchall()] if cur.description else []
        cur = self.trino.cursor()
        cur.execute(sql)
        return [tuple(r) for r in cur.fetchall()]


class Runtime(RendersTrees):
    """The federation runtime the entity store and the text readers address: the engine's
    addressing, its dialect, its statements and, for DuckDB, its store broker."""

    def __init__(self, engine: Engine) -> None:
        self.e = engine
        self.dialect = engine.dialect
        backend = SimpleNamespace(
            replica_read_catalog=lambda state: engine.catalog,
            # What PgFederationRuntime proves of the engine's PostgreSQL when it comes up.
            holds_vectors=engine.kind == "postgres" and _holds_vectors(),
        )
        self.engine = SimpleNamespace(backend=backend)

    def mv_store_broker(self) -> Any:
        return self.e.broker

    def replica_address(self, *, source_id: str, schema_name: str, table_name: str) -> Any:
        return SimpleNamespace(schema=schema_name, table=table_name)

    def engine_physical(self, tree: Any) -> Any:
        return lowered_statement(tree, self.e.dialect, generated=False).tree

    async def read_table(self, identity: Any) -> Any:
        if self.e.kind == "duckdb":
            catalog: str | None = "mat_store"
        elif self.e.kind == "trino":
            catalog = CATALOG
        else:
            catalog = None
        return sqlglot.exp.table_(
            identity.table_name, db=identity.schema_name, catalog=catalog, quoted=True
        )

    takes_arrow = True

    async def append_arrow(self, *, schema: str, table: str, columns: Any, batch: Any) -> None:
        """As the engine's own backend appends it: Trino's on a connection of the store's
        (``TrinoBackend``), PostgreSQL's on the engine's (``PgFederationRuntime``)."""
        if self.e.kind == "trino":
            from provisa.federation.replica_target import copy_batch

            await asyncio.to_thread(copy_batch, _pg_dsn(), schema, table, batch)
            return
        from provisa.federation.land_guard import LandGuard
        from provisa.federation.pg_runtime import PgFederationRuntime

        runtime: Any = PgFederationRuntime.__new__(PgFederationRuntime)
        runtime._land_guard = LandGuard("test")
        runtime._con = psycopg2.connect(_pg_dsn())
        runtime._con.autocommit = True
        try:
            await runtime.append_arrow(schema=schema, table=table, columns=columns, batch=batch)
        finally:
            runtime._con.close()

    async def execute_engine(self, statement: Any, *, authorization: Any = None) -> Any:
        return SimpleNamespace(rows=await asyncio.to_thread(self.e.run, self.ran(statement)))

    async def write_store(self, statements: Any, placed: Any, *, reason: str) -> None:
        """As the engine's own backend writes its store (``EngineBackend.write_store``): Trino's
        (``TrinoBackend``) makes its tables itself, then runs the rest with ``placed`` in one
        transaction on a connection to the store; every other engine runs each statement itself.
        The text readers put no rows in place (``MaterializationStore.run``)."""
        assert not placed, "the text readers put no rows in place"
        if self.e.kind == "trino":
            from provisa.federation.placed_rows import commit_in_store

            made: list[Any] = []
            rest: list[Any] = []
            for statement in statements:
                plain = isinstance(statement, sqlglot.exp.Create) and statement.expression is None
                (made if plain else rest).append(statement)
            for statement in made:
                await run_as_system(self, self.engine_physical(statement), reason)
            await asyncio.to_thread(commit_in_store, _pg_dsn(), (), rest)
            return
        for statement in statements:
            await run_as_system(self, self.engine_physical(statement), reason)


class _Pool:
    def acquire(self):
        class Ctx:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, *exc):
                return False

        return Ctx()


def _target(column: str):
    from provisa.entities.text.scope import ScanTarget

    return ScanTarget(
        table_id=TABLE_ID,
        source_id="notes_src",
        schema_name=SOURCE_SCHEMA,
        table_name="notes",
        domain_id=DOMAIN,
        column_name=column,
    )


TARGETS = [_target("body"), _target("memo")]


def _seed(engine: Engine) -> None:
    for schema in (SOURCE_SCHEMA, ROLE_SCHEMA):
        if engine.kind == "duckdb":
            engine.setup(f'CREATE SCHEMA IF NOT EXISTS mat_store."{schema}"')
        else:
            engine.setup(f'CREATE SCHEMA "{schema}"')
    src = (
        f'mat_store."{SOURCE_SCHEMA}"."notes"'
        if engine.kind == "duckdb"
        else f'"{SOURCE_SCHEMA}"."notes"'
    )
    view = (
        f'mat_store."{ROLE_SCHEMA}"."notes"'
        if engine.kind == "duckdb"
        else f'"{ROLE_SCHEMA}"."notes"'
    )
    engine.setup(
        f'CREATE TABLE {src} ("id" INTEGER PRIMARY KEY, "body" TEXT, "confidential" BOOLEAN, "memo" TEXT)'
    )
    values = ", ".join(f"({i}, '{b}', {'TRUE' if c else 'FALSE'}, '{m}')" for i, b, c, m in NOTES)
    engine.setup(f"INSERT INTO {src} VALUES {values}")
    # What a role whose row rule hides the confidential notes reads.
    engine.setup(
        f'CREATE VIEW {view} AS SELECT "id", "body", "confidential", "memo" FROM {src} '
        'WHERE NOT "confidential"'
    )


def _teardown(engine: Engine) -> None:
    if engine.kind == "duckdb":
        return
    with psycopg.connect(_pg_dsn(), autocommit=True) as conn:
        for schema in (DOMAIN, SOURCE_SCHEMA, ROLE_SCHEMA):
            conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')  # type: ignore[arg-type]
        found = conn.execute("SELECT to_regclass('embeddings.companions')").fetchone()
        if found is not None and found[0] is not None:
            conn.execute(  # type: ignore[arg-type]
                f"DELETE FROM embeddings.companions WHERE domain_id = '{DOMAIN}'"
            )


@pytest.fixture(
    scope="module",
    params=["duckdb", "postgres", pytest.param("trino", marks=pytest.mark.requires_trino)],
)
def built(request, tmp_path_factory):
    """The store of one kind, the tables the test tags, and one ``refresh_all`` over them."""
    from provisa.api import catalog_commands
    from provisa.api.mcp import column_state as column_state_mod
    from provisa.api.mcp import tools
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.entities.text import scope
    from provisa.federation.materialize_broker import get_broker
    from provisa.pgwire import _pipeline
    from provisa.vector import name_vocabulary, providers, text_runs, text_runtime

    engine = Engine(request.param)
    if engine.kind == "duckdb":
        engine.broker = get_broker(str(tmp_path_factory.mktemp("store") / "store.duckdb"))
    else:
        request.getfixturevalue("docker_postgres")
    if engine.kind == "trino":
        import trino.dbapi

        from provisa.core.trino_system_catalogs import register_catalog, store_catalog_spec

        engine.trino = trino.dbapi.connect(
            host=os.environ.get("TRINO_HOST", "localhost"),
            port=int(os.environ["TRINO_PORT"]),
            user="itest",
        )
        # The coordinator runs inside the compose network: it reaches the stack's PostgreSQL at the
        # engine-visible address (tests/conftest.py sets these), not the host-mapped PG_PORT.
        register_catalog(
            engine.trino,
            store_catalog_spec(
                CATALOG,
                _pg_dsn(
                    os.environ["PROVISA_ENGINE_CONTROL_PLANE_HOST"],
                    os.environ["PROVISA_ENGINE_CONTROL_PLANE_PORT"],
                ),
            ),
        )
    runtime = Runtime(engine)
    state = SimpleNamespace(
        model_db=_Pool(),
        # The build's registered tables: no entity link view among them (REQ-2281).
        tables=[],
        federation_engine=runtime,
        contexts={role: _context() for role in ("analyst", "restricted")},
    )
    mp = pytest.MonkeyPatch()

    async def load_targets(_conn):
        return TARGETS

    async def declared_keys(_conn, _ids):
        return {TABLE_ID: ["id"]}

    # The domains' library tables registered (REQ-2282, amended 2026-12-17): none here, so only the
    # tagged columns are searched.
    async def no_library(_conn):
        return {}

    # The table's source, in service (REQ-2248: a search leaves a deleted source out).
    async def kinds(_conn, ids):
        return {source: ("postgresql", {}) for source in ids}

    async def reads(_state, _conn, _targets):
        return {TABLE_ID: TABLE_READ}

    async def model(_state):
        return VectorModel(id=MODEL, provider="openai", dimensions=3)

    class Provider:
        async def embed(self, texts, _model):
            return [QUESTION_VECTOR if t == QUESTION else MEANING[t] for t in texts]

    async def execute_sql_batch(sql, role, _state, buffered):
        """A role's governed read, on the engine: the role reads its own view of the table."""
        assert buffered
        schema = {"analyst": SOURCE_SCHEMA, "restricted": ROLE_SCHEMA}[role]
        read = sql.replace(f'"{DOMAIN}"."notes"', engine.engine_ref(schema, "notes"))
        result = await run_as_system(
            runtime, runtime.engine_physical(sqlglot.parse_one(read, read="postgres")), "test read"
        )
        return SimpleNamespace(rows=result.rows)

    def governance(_state, role):
        return GovernanceContext(role_id=role)

    def state_of(gov, _table_id, column):
        return "masked" if (gov.role_id, column) == ("restricted", "memo") else "plain"

    # The columns' rows as jobs are the control plane's (tests/unit/test_text_embedding_jobs.py);
    # here is the store.
    async def no_runs(_state):
        return {}

    async def unrecorded(*_args):
        return None

    async def never_paused(_state, _column):
        return False

    @contextlib.asynccontextmanager
    async def held(_state, _column):
        async def kept():
            return True

        yield SimpleNamespace(kept=kept)

    mp.setattr(text_runs, "read", no_runs)
    mp.setattr(text_runs, "is_paused", never_paused)
    mp.setattr(text_runs, "held", held)
    for name in ("started", "finished", "failed", "forget"):
        mp.setattr(text_runs, name, unrecorded)
    mp.setattr(scope, "load_targets", load_targets)
    mp.setattr(text_runtime, "declared_keys", declared_keys)
    mp.setattr(text_runtime, "library_tables", no_library)
    mp.setattr(text_runtime, "source_kinds", kinds)
    mp.setattr(text_runtime, "_reads", reads)
    mp.setattr(column_state_mod, "column_state", state_of)
    mp.setattr(catalog_commands, "_role_governance", governance)
    mp.setattr(tools, "enabled_embedding_model", model)
    mp.setattr(providers, "get_provider", lambda name: Provider())
    mp.setattr(_pipeline, "execute_sql_batch", execute_sql_batch)

    # The names a word may be corrected to (REQ-2282 KEYWORD SEARCH): none here, so the words
    # are searched as typed.
    async def no_names(_state, _role):
        from provisa.entities.text import patterns as pl
        from provisa.vector.name_vocabulary import HeldNames, ReaderNames

        return ReaderNames(HeldNames.of(pl.build([], [], []), {}), frozenset(), frozenset())

    mp.setattr(name_vocabulary, "names_for", no_names)
    try:
        _seed(engine)
        org = set_current_org("search_text_on_stores")  # a refresh is an org's job
        try:
            counts = asyncio.run(text_runtime.refresh_all(state))
        finally:
            reset_current_org(org)
        yield SimpleNamespace(engine=engine, runtime=runtime, state=state, counts=counts)
    finally:
        mp.undo()
        _teardown(engine)
        if engine.kind == "trino":
            cur = engine.trino.cursor()
            cur.execute(f"DROP CATALOG IF EXISTS {CATALOG}")
            cur.fetchall()
            engine.trino.close()


def _context() -> Any:
    meta = SimpleNamespace(
        table_id=TABLE_ID, domain_id=DOMAIN, display_name="notes", field_name="notes"
    )
    return SimpleNamespace(
        tables={1: meta},
        physical_to_sql={
            (TABLE_ID, "id"): "id",
            (TABLE_ID, "body"): "body",
            (TABLE_ID, "memo"): "memo",
        },
    )


def _companion(column: str):
    from provisa.vector.text_runtime import companion_of

    return companion_of(_target(column))


async def test_each_tagged_column_builds_its_companion_table(built):
    from provisa.vector.text_embedding import companion_name, declared
    from provisa.vector.text_runtime import companion_store

    assert built.counts["columns"] == 2 and built.counts["dropped"] == 0
    assert built.counts["embedded"] == 2 * len(NOTES) and built.counts["keyless"] == 0
    store = companion_store(built.state)
    assert [c.name for c in await declared(store)] == [
        companion_name("notes", "body"),
        companion_name("notes", "memo"),
    ]
    for column in ("body", "memo"):
        rows = built.engine.run(
            built.runtime.ran(
                built.runtime.engine_physical(
                    sqlglot.parse_one(
                        "SELECT row_key, text_hash, model FROM "
                        f"{built.engine.engine_ref(DOMAIN, companion_name('notes', column))} "
                        "ORDER BY row_key",
                        read="postgres",
                    )
                )
            )
        )
        assert [r[0] for r in rows] == ["1", "2", "3"]
        assert {r[2] for r in rows} == {MODEL}


async def test_the_store_says_how_far_each_column_is_and_how_fast_it_went(built):
    """What the Scheduled Tasks page reads (text_runs.ColumnStatus), from each store's clock."""
    from provisa.vector import text_runs
    from provisa.vector.text_runtime import embedding_progress

    (body,) = await embedding_progress(built.state, only={_companion("body")})
    assert (body.texts, body.embedded, body.made, body.refused) == (len(NOTES), 3, 3, 0)
    assert body.model == MODEL and body.finished_at is not None
    assert datetime(2026, 1, 1) < body.started_at <= body.finished_at
    under_way = dataclasses.replace(body, finished_at=None)
    status = text_runs.ColumnStatus(_target("body"), text_runs.RUNNING, text_runs.Run(), under_way)
    later = body.started_at + timedelta(seconds=10)
    assert status.rate(later) == pytest.approx(0.3)
    assert status.seconds_left(later) == 0


async def test_real_array_embeddings_round_trip(built):
    from provisa.vector.text_embedding import vectors
    from provisa.vector.text_runtime import companion_store

    store = companion_store(built.state)
    for column, position in (("body", 1), ("memo", 3)):
        held = await vectors(store, _companion(column), MODEL)
        assert sorted(held) == ["1", "2", "3"]
        for key, row in zip(sorted(held), NOTES):
            assert held[key] == [pytest.approx(MEANING[row[position]], abs=1e-6)]


async def test_a_batch_loaded_and_one_written_as_sql_hold_the_same_vectors(built, monkeypatch):
    """REQ-990, REQ-2404: the bulk load and the INSERT an engine with none is sent agree."""
    from provisa.vector import text_embedding
    from provisa.vector.text_runtime import MaterializationStore, companion_store

    draw = random.Random(1)

    def chunk(start: int) -> text_embedding.Chunk:
        vector = [draw.gauss(0, 0.05) for _ in range(384)]
        return text_embedding.Chunk(start, start + 9, vector)

    made = [(f"k{i:03d}", f"h{i}", [chunk(7 * n) for n in range(1 + i % 3)]) for i in range(150)]
    store = companion_store(built.state)
    held = []
    for takes in (True, False):
        companion = text_embedding.Companion(TABLE_ID, DOMAIN, "bulk" if takes else "sql", "body")
        await text_embedding.declare(store, companion)
        monkeypatch.setattr(MaterializationStore, "takes_arrow", takes)
        batch = text_embedding.Embedded(made, [])
        started = time.perf_counter()
        await text_embedding.write(
            store, companion, MODEL, batch, held=[], held_refused=[], now="2026-12-12 12:00:00"
        )
        print(f"{built.engine.kind} takes_arrow={takes}: {time.perf_counter() - started:.3f}s")
        held.append(await text_embedding.vectors(store, companion, MODEL))
        await text_embedding.drop(store, companion)
    assert held[0] == held[1]
    assert held[0] == {k: [list(array("f", c.vector)) for c in cs] for k, _, cs in made}


#: A row of three chunks, the last of which alone is near the question, and two rows nearer it
#: than that row's other chunks are.
LONG_ROWS = {
    "long": [(0, 90, [0.0, 1.0]), (80, 170, [0.1, 1.0]), (160, 200, [1.0, 0.1])],
    "near": [(0, 20, [1.0, 0.0])],
    "nearer": [(0, 20, [1.0, 0.5])],
}


async def test_each_store_ranks_a_row_by_its_best_chunk(built):
    """REQ-427: the rows, each once, by their nearest chunk, and where in the text that is."""
    from provisa.vector import text_embedding
    from provisa.vector.text_runtime import companion_store
    from provisa.vector.text_search import _Question, _ranked

    store = companion_store(built.state)
    companion = text_embedding.Companion(TABLE_ID, DOMAIN, "long", "body")
    await text_embedding.declare(store, companion)
    try:
        made = [
            (key, f"h{key}", [text_embedding.Chunk(*c) for c in chunks])
            for key, chunks in LONG_ROWS.items()
        ]
        await text_embedding.write(
            store,
            companion,
            MODEL,
            text_embedding.Embedded(made, []),
            held=[],
            held_refused=[],
            now="2026-12-31 12:00:00",
        )
        assert await text_embedding.row_count(store, companion) == len(LONG_ROWS)
        await text_embedding.remove_unfinished(store, companion)
        question = _Question([], [1.0, 0.0], MODEL, 3, 15)
        ranked = await _ranked(store, companion, question, 4)
        assert [(k, tuple(n.chunk)) for k, n in ranked.items()] == [
            ("near", (0, 20)),
            ("long", (160, 200)),
            ("nearer", (0, 20)),
        ]
        assert {k: n.text_hash for k, n in ranked.items()} == {k: f"h{k}" for k in ranked}
        assert ranked["long"].similarity == pytest.approx(1 / 1.01**0.5, abs=1e-5)
        two = await _ranked(store, companion, question, 2, keys=["long", "nearer"])
        assert list(two) == ["long", "nearer"]
        served = await _ranked(store, companion, question, 2, exact=False)
        assert [(k, n.text_hash) for k, n in served.items()] == [
            ("near", "hnear"),
            ("long", "hlong"),
        ]
    finally:
        await text_embedding.drop(store, companion)


#: A row of no direction, whose key comes first; a row whose one chunk of two has none; and two rows.
ZERO_ROWS = {
    "a_zero": [(0, 20, [0.0, 0.0])],
    "b_far": [(0, 20, [-0.5, 1.0])],
    "c_part": [(0, 90, [0.0, 0.0]), (80, 170, [1.0, 0.5])],
    "d_near": [(0, 20, [1.0, 0.0])],
}


async def test_a_zero_vector_is_ranked_last_and_fails_no_search(built):
    """REQ-427: a vector of no direction has no nearness. Stored, its row is the farthest and every
    other row ranks as it would without it; asked, no row is nearer than another."""
    from provisa.vector import text_embedding
    from provisa.vector.text_runtime import companion_store
    from provisa.vector.text_search import _Question, _ranked

    store = companion_store(built.state)
    companion = text_embedding.Companion(TABLE_ID, DOMAIN, "zeros", "body")
    await text_embedding.declare(store, companion)
    try:
        made = [
            (key, f"h{key}", [text_embedding.Chunk(*c) for c in chunks])
            for key, chunks in ZERO_ROWS.items()
        ]
        await text_embedding.write(
            store,
            companion,
            MODEL,
            text_embedding.Embedded(made, []),
            held=[],
            held_refused=[],
            now="2026-12-31 12:00:00",
        )
        question = _Question([], [1.0, 0.0], MODEL, 3, 15)
        ranked = await _ranked(store, companion, question, 10)
        assert [(k, tuple(n.chunk)) for k, n in ranked.items()] == [
            ("d_near", (0, 20)),
            ("c_part", (80, 170)),
            ("b_far", (0, 20)),
            ("a_zero", (0, 20)),
        ]
        assert [n.similarity for n in ranked.values()] == [
            pytest.approx(1.0, abs=1e-5),
            pytest.approx(1 / 1.25**0.5, abs=1e-5),
            pytest.approx(-0.5 / 1.25**0.5, abs=1e-5),
            0.0,
        ]
        some = await _ranked(store, companion, question, 10, keys=["a_zero", "b_far"])
        assert list(some) == ["b_far", "a_zero"]
        # Nearest chunks first: the rows with a direction lead, in their order.
        served = await _ranked(store, companion, question, 10, exact=False)
        assert list(served)[:3] == ["d_near", "c_part", "b_far"]
        assert set(served) == set(ZERO_ROWS)

        nowhere = _Question([], [0.0, 0.0], MODEL, 3, 15)
        ranked = await _ranked(store, companion, nowhere, 10)
        assert [(k, n.similarity) for k, n in ranked.items()] == [(k, 0.0) for k in ZERO_ROWS]
        served = await _ranked(store, companion, nowhere, 10, exact=False)
        assert {k: n.similarity for k, n in served.items()} == dict.fromkeys(ZERO_ROWS, 0.0)
    finally:
        await text_embedding.drop(store, companion)


async def test_the_text_source_reads_the_table_with_its_keys(built):
    from provisa.api._entity_text import EngineTextSource
    from provisa.vector.text_rows import TableTexts

    texts = TableTexts(built.state, _target("body"), TABLE_READ)
    assert await texts.count() == len(NOTES)
    keyed = [k for page in [p async for p in texts.pages()] for k in page]
    assert [k.row_key for k in keyed] == [str(i) for i, _, _, _ in NOTES]
    assert {k.row_key: k.text for k in keyed} == {str(i): b for i, b, _, _ in NOTES}
    assert all(k.text_hash for k in keyed)
    rows = await EngineTextSource(built.state).read(_target("memo"))
    assert sorted(r.text for r in rows) == sorted(m for _, _, _, m in NOTES)


async def test_search_text_returns_ranked_rows(built):
    from provisa.vector.text_runtime import ROW_COLUMNS, search_text_command

    rows = await search_text_command(
        {"question": QUESTION, "k": 10, "domains": "", "tables": "notes"}, built.state, "analyst"
    )
    assert all(set(r) == set(ROW_COLUMNS) for r in rows)
    body = [r for r in rows if r["column"] == "body"]
    assert [r["row_key"] for r in body] == ["1", "3", "2"]
    assert [r["score"] for r in body] == sorted((r["score"] for r in body), reverse=True)
    assert body[0]["ranked_by"] == "meaning+keyword"
    assert body[0]["snippet"] == NOTES[0][1] and json.loads(body[0]["mentions"]) == []
    assert {r["domain"] for r in rows} == {DOMAIN} and {r["table"] for r in rows} == {"notes"}
    assert [r["not_searched"] for r in rows] == [None] * len(rows)
    assert {r["column"] for r in rows} == {"body", "memo"}


async def test_a_restricted_role_reads_neither_the_hidden_rows_nor_the_masked_column(built):
    from provisa.vector.text_runtime import MASKED, search_text_command

    rows = await search_text_command(
        {"question": QUESTION, "k": 10, "domains": "", "tables": ""}, built.state, "restricted"
    )
    hits = [r for r in rows if r["not_searched"] is None and r["typed"] is None]
    assert [r["row_key"] for r in hits] == ["1", "2"]
    assert {r["column"] for r in hits} == {"body"}
    assert "board member" not in json.dumps(rows) and "internal" not in json.dumps(rows)
    skipped = [r for r in rows if r["not_searched"] is not None]
    assert [(r["column"], r["not_searched"]) for r in skipped] == [("memo", MASKED)]


@pytest.mark.parametrize(
    ("question", "keys"),
    [("orders", ["2"]), ("arriving", ["1"]), ("deliveries", [])],
)
async def test_the_keyword_read_finds_every_dictionary_form_on_the_store(built, question, keys):
    """REQ-2282: the keyword read, run on each engine, finds a row by any dictionary form of the
    word typed (orders finds "ordered", arriving finds "arrived"), and never by a different word."""
    from provisa.pgwire import _pipeline
    from provisa.vector.text_search import SearchColumn, _as_caller, _keyword_read, words

    def quoted(name: str) -> sqlglot.exp.Column:
        return sqlglot.exp.column(sqlglot.exp.to_identifier(name, quoted=True))

    col = SearchColumn(
        companion=_companion("body"),
        domain=DOMAIN,
        table="notes",
        column="body",
        table_ref=sqlglot.exp.table_("notes", db=DOMAIN, quoted=True),
        column_sql=quoted("body"),
        key_sql=(quoted("id"),),
        state="plain",
        source="notes_src",
    )
    statement = _as_caller(_keyword_read(col, words(question), 10))
    result = await _pipeline.execute_sql_batch(statement, "analyst", built.state, True)
    assert sorted(str(row[0]) for row in result.rows) == keys


#: The large table's rows: every one holds "late", and only its last three hold more of the
#: question's words, behind more rows than any read returns.
BIG_ROWS = 200_000
BIG_QUESTION = "late deliveries warehouse"
BIG_BEST = {
    BIG_ROWS - 2: ("late delivery again", False),
    BIG_ROWS - 1: ("late deliveries held at the warehouse", True),
    BIG_ROWS: ("the warehouse logged late deliveries", False),
}


@pytest.fixture(scope="module")
def big(built):
    """A table of BIG_ROWS notes beside the tagged one, and the view a role whose row rule hides
    the confidential ones reads."""
    engine = built.engine
    src, view = (
        (f'mat_store."{s}"."big"' if engine.kind == "duckdb" else f'"{s}"."big"')
        for s in (SOURCE_SCHEMA, ROLE_SCHEMA)
    )
    engine.setup(f'CREATE TABLE {src} ("id" INTEGER, "body" TEXT, "confidential" BOOLEAN)')
    engine.setup(
        f"INSERT INTO {src} SELECT g, 'note ' || g || ' was late', FALSE "
        f"FROM generate_series(1, {BIG_ROWS - len(BIG_BEST)}) AS s(g)"
    )
    values = ", ".join(
        f"({k}, '{body}', {'TRUE' if hidden else 'FALSE'})"
        for k, (body, hidden) in BIG_BEST.items()
    )
    engine.setup(f"INSERT INTO {src} VALUES {values}")
    engine.setup(f'CREATE VIEW {view} AS SELECT "id", "body" FROM {src} WHERE NOT "confidential"')
    return built


@pytest.mark.parametrize(
    ("role", "first"),
    [
        ("analyst", [BIG_ROWS - 1, BIG_ROWS, BIG_ROWS - 2, 1]),
        ("restricted", [BIG_ROWS, BIG_ROWS - 2, 1, 2]),
    ],
)
async def test_the_keyword_read_returns_the_rows_matching_most_words_first(
    big, role, first, capsys
):
    """REQ-2282: on a large table the rows holding the most of the question's words come first,
    under the caller's row rules, wherever they lie in the table. What it costs there is printed
    beside what the same read without its order costs."""
    from provisa.vector.text_search import SearchColumn, _as_caller, _keyword_read, words

    def quoted(name: str) -> sqlglot.exp.Column:
        return sqlglot.exp.column(sqlglot.exp.to_identifier(name, quoted=True))

    col = SearchColumn(
        companion=_companion("body"),
        domain=DOMAIN,
        table="big",
        column="body",
        table_ref=sqlglot.exp.table_("big", db=DOMAIN, quoted=True),
        column_sql=quoted("body"),
        key_sql=(quoted("id"),),
        state="plain",
        source="notes_src",
    )
    schema = {"analyst": SOURCE_SCHEMA, "restricted": ROLE_SCHEMA}[role]
    engine, runtime = big.engine, big.runtime

    async def read(tree: sqlglot.exp.Expr) -> tuple[list[int], float]:
        """``tree`` as the caller's read: written as the client statement, on the role's view."""
        sql = _as_caller(tree).replace(f'"{DOMAIN}"."big"', engine.engine_ref(schema, "big"))
        started = time.perf_counter()
        result = await run_as_system(
            runtime, runtime.engine_physical(sqlglot.parse_one(sql, read="postgres")), "test read"
        )
        return [int(r[0]) for r in result.rows], time.perf_counter() - started

    ordered = _keyword_read(col, words(BIG_QUESTION), len(first))
    got, took = await read(ordered)
    unordered = ordered.copy()
    unordered.set("order", None)
    _, took_unordered = await read(unordered)
    with capsys.disabled():  # the cost on a large table, in the log whether the test passes or not
        print(  # noqa: T201
            f"\nTIMING keyword read {engine.kind} {role} rows={BIG_ROWS} "
            f"best_first={took:.3f}s unordered={took_unordered:.3f}s"
        )
    assert got == first
