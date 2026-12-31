# Copyright (c) 2026 Kenneth Stott
# Canary: b6971daa-7c55-4da5-ad63-17dc7af6eed7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What is known of the tables' indexes (REQ-2404, amended 2026-12-13): which of a PostgreSQL
source's count, when they are read, what a source that cannot be read answers, what moves a kept
plan, and a nested list over a materialized view before and after its index is built."""

# Requirements: REQ-2404, REQ-2015

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import psycopg
import psycopg_pool
import pytest
import sqlglot
from psycopg.rows import dict_row
from sqlalchemy import insert, select, update

from provisa.api import model_reload
from provisa.api.org_runtime import OrgRuntime
from provisa.core import config_stamp, config_watch, model_epochs, source_indexes, sync_pool
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import mv_build_state
from provisa.executor.drivers.base import DirectDriver
from provisa.executor.drivers.postgresql import PostgreSQLDriver
from provisa.federation import replica_indexes, replica_state
from provisa.federation.engine import build_duckdb_engine, build_pg_engine
from provisa.federation.replica_indexes import IndexSpec
from provisa.federation.replica_address import ReplicaRoutes
from provisa.federation.replica_target import PostgresIndexer
from provisa.federation.runtime import EngineRuntime
from tests.bound_statements import handed
from tests.copies_settled import copies_settled

pytestmark = pytest.mark.unit


# --- Which indexes count -----------------------------------------------------------------------


@pytest.fixture
def source(embedded_postgres):
    name = f"indexes_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        with psycopg.connect(
            embedded_postgres.dsn(), dbname=name, autocommit=True, row_factory=dict_row
        ) as con:
            con.execute("CREATE TABLE trips (id int, zone int, day date, note text, tags int[])")
            yield con
        admin.execute(f"DROP DATABASE {name}")  # pyright: ignore[reportArgumentType]


def _read(con) -> dict:
    asked = []

    async def fetch(sql):
        asked.append(sql)
        return con.execute(sql).fetchall()

    found = asyncio.run(source_indexes.read_catalog(SimpleNamespace(fetch=fetch)))
    assert len(asked) == 1  # one query for the whole source
    return found


def _indexed(con) -> dict:
    """The columns of each index, by its table, of the tables that have one that counts."""
    return {
        table: tuple(tuple(c.name for c in index) for index in told.indexes)
        for table, told in _read(con).items()
        if told.indexes
    }


@pytest.mark.parametrize(
    "ddl, columns",
    [
        ("CREATE INDEX ON trips (zone)", ("zone",)),
        ("CREATE UNIQUE INDEX ON trips (zone DESC, id)", ("zone", "id")),
        ("ALTER TABLE trips ADD PRIMARY KEY (id, zone)", ("id", "zone")),
        ("CREATE INDEX ON trips USING hash (zone)", ("zone",)),
        ("CREATE INDEX ON trips (zone) INCLUDE (note)", ("zone",)),
        ("CREATE INDEX ON trips (zone, lower(note), id)", ("zone",)),
        ("CREATE INDEX ON trips (lower(note), zone)", None),
        ("CREATE INDEX ON trips (zone) WHERE id > 5", None),
        ("CREATE INDEX ON trips USING gin (tags)", None),
        ("CREATE INDEX ON trips USING brin (zone)", None),
    ],
)
def test_an_index_counts_that_covers_every_row_and_is_looked_up_by_its_columns(
    source, ddl, columns
):
    assert _indexed(source) == {}
    source.execute(ddl)
    assert _indexed(source).get(("public", "trips"), ()) == ((columns,) if columns else ())


def test_an_index_that_is_not_valid_does_not_count(source):
    """As a CREATE INDEX CONCURRENTLY that failed leaves one."""
    source.execute("CREATE INDEX i ON trips (zone)")
    source.execute("UPDATE pg_index SET indisvalid = false WHERE indexrelid = 'i'::regclass")
    assert _indexed(source) == {}


def test_every_table_and_schema_is_told_apart(source):
    source.execute("CREATE SCHEMA other")
    source.execute("CREATE TABLE other.trips (id int PRIMARY KEY, zone int)")
    source.execute("CREATE INDEX ON trips (zone)")
    source.execute("CREATE INDEX ON trips (day)")
    assert _indexed(source) == {
        ("other", "trips"): (("id",),),
        ("public", "trips"): (("zone",), ("day",)),
    }


#: A type of each family of operators PostgreSQL compares keys by, and two texts of other orders.
_TYPES = [
    "smallint", "integer", "bigint", "numeric(20,2)", "real", "double precision", "oid", "money",
    "text", "varchar(40)", "char(40)", "name", 'text COLLATE "C"', 'varchar(40) COLLATE "POSIX"',
    "date", "timestamp", "timestamptz", "time", "timetz", "interval",
    "uuid", "boolean", "bytea", "inet", "cidr", "bit(8)", "bit varying(8)", "jsonb", "integer[]",
    "mood", "counted", "noted",
]  # fmt: skip


def _is_looked_up(con, table: str, value: str) -> bool | None:
    """Whether PostgreSQL finds the rows of ``table`` whose ``k`` equals the parent's ``value`` by
    the index of ``k``; None where it compares no such two."""
    try:
        plan = con.execute(
            f"EXPLAIN SELECT (SELECT count(*) FROM {table} c WHERE c.k = p.{value}) FROM p"
        ).fetchall()
    except (
        psycopg.errors.UndefinedFunction,
        psycopg.errors.IndeterminateCollation,
        psycopg.errors.AmbiguousFunction,
    ):
        return None
    return any("Index Cond" in line["QUERY PLAN"] for line in plan)


@pytest.mark.parametrize("method", ["btree", "hash"])
def test_an_index_finds_the_values_postgresql_looks_up_in_it(source, method):
    """Every type against every other: the index is told to find exactly what the planner finds."""
    source.execute("CREATE TYPE mood AS ENUM ('ok')")
    source.execute("CREATE DOMAIN counted AS integer")
    source.execute("CREATE DOMAIN noted AS text")
    source.execute(f"CREATE TABLE p ({', '.join(f'v{i} {t}' for i, t in enumerate(_TYPES))})")
    source.execute("SET enable_seqscan = off")
    held = []
    for i, typed in enumerate(_TYPES):
        if method == "hash" and typed.startswith(("money", "bit")):
            continue  # PostgreSQL has no hash index of one
        source.execute(f"CREATE TABLE c{i} (k {typed})")
        source.execute(f"CREATE INDEX ON c{i} USING {method} (k)")
        held.append(i)
    told = _read(source)
    values = told["public", "p"].types
    wrong = []
    for i in held:
        for j, typed in enumerate(_TYPES):
            looked_up = _is_looked_up(source, f"c{i}", f"v{j}")
            found = told["public", f"c{i}"].finds([("k", values[f"v{j}"])])
            if looked_up is not None and looked_up != found:
                wrong.append((_TYPES[i], typed, looked_up))
    assert not wrong
    both = {t: told["public", f"c{_TYPES.index(t)}"] for t in ("bigint", "text")}
    of = {t: values[f"v{_TYPES.index(t)}"] for t in ("integer", "numeric(20,2)")}
    assert both["bigint"].finds([("k", of["integer"])])
    assert not both["bigint"].finds([("k", of["numeric(20,2)"])])
    assert not both["text"].finds([("k", of["integer"])])


@pytest.mark.parametrize(
    "index, values, found",
    [
        ("(note)", ("note",), True),
        # Ordered by another collation than the two columns are compared under.
        ('(note COLLATE "C")', ("note",), False),
        ("(note text_pattern_ops)", ("note",), True),
        ("(zone, id)", ("id", "zone"), True),
        ("(zone, note)", ("zone", "note"), True),
        ('(zone, note COLLATE "C")', ("zone", "note"), False),
        # A hash index is of one column, so it finds no key of two.
        ("USING hash (zone)", ("zone",), True),
        ("USING hash (zone)", ("zone", "id"), False),
    ],
)
def test_every_column_of_a_key_is_looked_up_in_the_index(source, index, values, found):
    source.execute(f"CREATE INDEX ON trips {index}")
    told = _read(source)["public", "trips"]
    assert told.finds([(name, told.types[name]) for name in values]) is found
    source.execute("SET enable_seqscan = off")
    equal = " AND ".join(f"c.{name} = p.{name}" for name in values)
    plan = source.execute(
        f"EXPLAIN SELECT (SELECT count(*) FROM trips c WHERE {equal}) FROM trips p"
    ).fetchall()
    conditions = [line["QUERY PLAN"] for line in plan if "Index Cond" in line["QUERY PLAN"]]
    assert any(all(f"c.{name}" in c or f"({name} =" in c for name in values) for c in conditions) is found  # fmt: skip


def test_a_column_the_table_does_not_have_is_found_by_no_index(source):
    source.execute("CREATE INDEX ON trips (zone)")
    told = _read(source)["public", "trips"]
    assert not told.finds([("gone", told.types["zone"])])


# --- What states a nested list as rows -----------------------------------------------------------


def _values(con) -> dict:
    async def fetch(sql):
        return con.execute(sql).fetchall()

    return asyncio.run(source_indexes.read_values(SimpleNamespace(fetch=fetch)))


def test_a_column_is_told_of_whose_text_the_encoder_reads(source):
    source.execute("CREATE DOMAIN counted AS int")
    source.execute("CREATE TYPE int4x AS ENUM ('a')")
    source.execute("CREATE TABLE t (b bool, n numeric(9,2), at timestamptz, j jsonb, c counted,"
                   " e int4x, a int[], o int, i interval)")  # fmt: skip
    source.execute("ALTER TABLE t DROP COLUMN o")
    source.execute("CREATE VIEW v AS SELECT id AS n, note FROM trips")
    source.execute("CREATE TABLE odd (a int[])")
    read = _values(source)
    assert {table: dict(told.kinds) for table, told in read.items()} == {
        ("public", "t"): {"b": "bool", "n": "number", "at": "stamp", "j": "json"},
        ("public", "trips"): {"id": "number", "zone": "number", "day": "text", "note": "text"},
        ("public", "v"): {"n": "number", "note": "text"},
    }


def test_a_date_is_not_read_in_a_session_of_another_style(source):
    source.execute("SET DateStyle = 'German'")
    source.execute("ALTER TABLE trips ADD COLUMN at timestamp")
    assert "day" not in _values(source)["public", "trips"].kinds
    assert "at" not in _values(source)["public", "trips"].kinds


def test_columns_compare_exactly_that_are_of_one_class(source):
    source.execute("CREATE DOMAIN counted AS int")
    source.execute("CREATE TABLE t (a smallint, b bigint, c numeric(9,2), r real, f float8,"
                   " t text, v varchar(3), p char(3), x text COLLATE \"C\", s timestamp,"
                   " z timestamptz, i inet, d counted)")  # fmt: skip
    held: dict[str, set[str]] = {}
    for column, said in _values(source)["public", "t"].compares.items():
        held.setdefault(said, set()).add(column)
    alike = [{"a", "b", "c"}, {"r"}, {"f"}, {"t", "v"}, {"p"}, {"x"}, {"s"}, {"z"}, {"i"}]
    assert sorted(held.values(), key=min) == sorted(alike, key=min)


@pytest.mark.parametrize(
    "ddl, keys",
    [
        ("ALTER TABLE trips ADD PRIMARY KEY (id)", (("id",),)),
        ("CREATE UNIQUE INDEX ON trips (zone, id) INCLUDE (note)", (("zone", "id"),)),
        ("CREATE INDEX ON trips (id)", ()),
        ("CREATE UNIQUE INDEX ON trips (id) WHERE zone > 5", ()),
        ("CREATE UNIQUE INDEX ON trips (id, lower(note))", ()),
        ("ALTER TABLE trips ADD UNIQUE (id) DEFERRABLE", ()),
        # Two texts may be one by the column's own collation.
        ('CREATE UNIQUE INDEX ON trips (id, note COLLATE "C")', ()),
        ("CREATE UNIQUE INDEX ON trips (note)", (("note",),)),
        # Its key does not cover the rows of the table that inherits from it.
        ("ALTER TABLE trips ADD PRIMARY KEY (id); CREATE TABLE more () INHERITS (trips)", ()),
    ],
)
def test_a_key_is_unique_that_names_one_row(source, ddl, keys):
    source.execute(ddl)
    assert _values(source)["public", "trips"].unique == keys


# --- Reading them, and what they move ------------------------------------------------------------

_TRIPS = {("public", "trips"): (("zone",),)}


class _Driver:
    def __init__(self, indexes: dict | Exception) -> None:
        self.indexes = indexes
        self.values: dict = {}
        self.reads = 0
        self.unanswered = PostgreSQLDriver.unanswered

    async def fetch_values(self) -> dict:
        return self.values

    async def fetch_indexes(self) -> dict:
        self.reads += 1
        if isinstance(self.indexes, Exception):
            raise self.indexes
        return self.indexes


@pytest.fixture
def worker():
    runtime = OrgRuntime(org_id="acme")
    drivers: dict[str, _Driver] = {}

    class _State(SimpleNamespace):
        @property
        def source_indexes(self):
            return runtime.source_indexes

    state = _State(
        _active_runtime=lambda: runtime,
        source_pools=handed(
            SimpleNamespace(has=lambda sid: sid in drivers, get=lambda s: drivers[s])
        ),
    )

    def register(source_id: str, indexes: dict | Exception, kind: str = "postgresql") -> None:
        runtime.source_types[source_id] = kind
        drivers[source_id] = _Driver(indexes)

    return SimpleNamespace(runtime=runtime, state=state, drivers=drivers, register=register)


async def test_a_source_that_cannot_be_read_has_none_and_says_why(worker):
    worker.register("a", _TRIPS)
    worker.register("b", PermissionError("permission denied for pg_index"))
    worker.register("c", {("x", "y"): ()}, kind="mysql")
    worker.runtime.source_types["d"] = "postgresql"
    await source_indexes.read_sources(worker.state)
    assert source_indexes.of_source(worker.state, "a") == _TRIPS
    assert source_indexes.unread(worker.state, "a") is None
    assert source_indexes.of_source(worker.state, "b") == {}
    assert source_indexes.unread(worker.state, "b") == "permission denied for pg_index"
    assert worker.drivers["c"].reads == 0 and source_indexes.unread(worker.state, "c") is None
    assert source_indexes.unread(worker.state, "d")

    worker.drivers["b"].indexes = _TRIPS
    await source_indexes.read_sources(worker.state)
    assert source_indexes.unread(worker.state, "b") is None
    assert source_indexes.of_source(worker.state, "b") == _TRIPS


async def test_a_source_s_plans_are_made_again_only_when_its_own_indexes_changed(worker):
    worker.register("a", _TRIPS)
    worker.register("b", {})
    await source_indexes.read_sources(worker.state)
    held, a, b = worker.runtime.source_indexes, *_turns(worker.state)

    await source_indexes.read_sources(worker.state)
    # Nothing is put on the runtime again: that alone would drop what is kept by its model.
    assert worker.runtime.source_indexes is held

    worker.drivers["a"].indexes = {("public", "trips"): (("zone",), ("id",))}
    await source_indexes.read_sources(worker.state)
    assert _turns(worker.state) == (a + 1, b)

    # A column's type changed there: the statements that read it by its type are made again.
    changed = {("public", "trips"): source_indexes.TableValues({"fare": "number"}, {})}
    worker.drivers["a"].values = changed
    await source_indexes.read_sources(worker.state)
    assert _turns(worker.state) == (a + 2, b)
    assert source_indexes.values_of(worker.state, "a") == changed

    worker.drivers["a"].indexes = OSError("gone")
    await source_indexes.read_sources(worker.state)
    assert _turns(worker.state) == (a + 3, b)
    assert source_indexes.values_of(worker.state, "a") == {}


class _Answers:
    """A driver of a dialect told by its NOT NULL columns: it answers the one query they are
    read in."""

    def __init__(self, rows: list[tuple[str, str, str]] | Exception) -> None:
        self.rows = rows
        self.asked: list[str] = []
        self.unanswered = DirectDriver.unanswered

    async def execute(self, statement) -> SimpleNamespace:
        self.asked.append(statement.text)
        if isinstance(self.rows, Exception):
            raise self.rows
        return SimpleNamespace(rows=self.rows)


@pytest.mark.parametrize(
    "dialect, catalog", [("tsql", "sys.columns"), ("mysql", "information_schema.columns")]
)
async def test_the_not_null_columns_of_a_source_move_its_own_plans(
    worker, dialect, catalog, caplog
):
    for source_id, said in (("a", dialect), ("b", "oracle"), ("d", dialect)):
        worker.runtime.source_types[source_id] = worker.runtime.source_dialects[source_id] = said
    # ``d`` has no connection of its own: the engine reads it, in the engine's dialect.
    source = worker.drivers["a"] = _Answers([("s", "trips", "id"), ("s", "trips", "zone")])
    other = worker.drivers["b"] = _Answers([("s", "trips", "id")])
    await source_indexes.read_sources(worker.state)
    assert source_indexes.required_of(worker.state, "a") == {("s", "trips"): {"id", "zone"}}
    assert len(source.asked) == 1 and catalog in source.asked[0]
    assert source_indexes.required_of(worker.state, "b") == {} and not other.asked
    assert source_indexes.required_of(worker.state, "d") == {}
    a, b = _turns(worker.state)

    held = worker.runtime.source_indexes
    await source_indexes.read_sources(worker.state)
    assert worker.runtime.source_indexes is held

    # One may be null now: the statements that ordered by it alone are made again.
    source.rows = [("s", "trips", "id")]
    await source_indexes.read_sources(worker.state)
    assert source_indexes.required_of(worker.state, "a") == {("s", "trips"): {"id"}}
    assert _turns(worker.state) == (a + 1, b)

    # Unread, none is known not to be null, and the log says why, once.
    source.rows = PermissionError("the catalog was denied")
    caplog.clear()
    await source_indexes.read_sources(worker.state)
    await source_indexes.read_sources(worker.state)
    assert source_indexes.required_of(worker.state, "a") == {}
    assert _turns(worker.state) == (a + 2, b)
    assert caplog.text.count("the catalog was denied") == 1


def _turns(state: Any) -> tuple[int, int]:
    return source_indexes.turn(state, "a"), source_indexes.turn(state, "b")


async def test_no_one_waits_for_the_read_a_build_starts(worker, monkeypatch):
    answered = asyncio.Event()

    async def slow() -> dict:
        await answered.wait()
        return _TRIPS

    worker.register("a", {})
    worker.drivers["a"].fetch_indexes = slow
    started: list[asyncio.Task] = []
    monkeypatch.setattr(
        source_indexes,
        "spawn_background",
        lambda work, *, name: started.append(asyncio.create_task(work, name=name)),
    )
    source_indexes.start(worker.state)
    assert source_indexes.of_source(worker.state, "a") == {}
    answered.set()
    await asyncio.gather(*started)
    assert source_indexes.of_source(worker.state, "a") == _TRIPS


async def test_they_are_read_again_every_five_minutes_in_every_worker(worker, monkeypatch):
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from provisa.scheduler.executor import PER_WORKER_JOB_IDS

    scheduler = AsyncIOScheduler()
    source_indexes.schedule(scheduler)
    (job,) = scheduler.get_jobs()
    assert job.trigger.interval.total_seconds() == 300
    assert job.id in PER_WORKER_JOB_IDS

    worker.register("a", _TRIPS)
    worker.runtime.model_db = object()
    worker.state.org_registry = SimpleNamespace(runtimes=lambda: [worker.runtime])
    monkeypatch.setattr("provisa.api.app.state", worker.state)
    await job.func()
    assert source_indexes.of_source(worker.state, "a") == _TRIPS


@pytest.mark.parametrize(
    "error", [psycopg_pool.PoolTimeout("no connection"), psycopg.errors.QueryCanceled("cancelled")]
)
async def test_what_was_known_stands_where_the_source_did_not_answer(worker, ticks, caplog, error):
    """REQ-2404: a read of the facts that got no connection, the source's readers holding them all,
    or whose statement was cancelled, learned nothing of the source: its plans keep their form."""
    values = {("public", "trips"): source_indexes.TableValues({"fare": "number"}, {})}
    worker.register("a", _TRIPS)
    worker.drivers["a"].values = values
    await ticks()
    turn = source_indexes.turn(worker.state, "a")
    worker.drivers["a"].indexes = error
    await ticks()
    assert worker.drivers["a"].reads == 2
    assert source_indexes.of_source(worker.state, "a") == _TRIPS
    assert source_indexes.values_of(worker.state, "a") == values
    assert source_indexes.unread(worker.state, "a") is None
    assert worker.runtime.source_indexes.turns["a"] == turn
    assert f"the indexes of source a could not be read; those read before stand: {error}" in (
        caplog.text
    )
    # The next scheduled read asks again, with no query of the source between.
    changed = {("public", "trips"): (("zone",),)}
    worker.drivers["a"].indexes = changed
    await ticks()
    assert source_indexes.of_source(worker.state, "a") == changed
    # One that was refused is still a source with none.
    source_indexes.turn(worker.state, "a")
    worker.drivers["a"].indexes = PermissionError("denied")
    await ticks()
    assert source_indexes.of_source(worker.state, "a") == {}
    assert source_indexes.unread(worker.state, "a") == "denied"


async def test_a_source_that_never_answered_has_none_and_is_asked_again(worker, ticks):
    worker.register("a", psycopg_pool.PoolTimeout("no connection"))
    await ticks()
    assert source_indexes.of_source(worker.state, "a") == {}
    assert source_indexes.unread(worker.state, "a") == "no connection"
    worker.drivers["a"].indexes = _TRIPS
    await ticks()
    assert source_indexes.of_source(worker.state, "a") == _TRIPS
    assert source_indexes.unread(worker.state, "a") is None


async def test_one_that_did_not_answer_after_a_quiet_time_is_asked_by_its_next_query(
    worker, ticks, monkeypatch
):
    """REQ-2404: with nothing held to stand, its plans are not left without the facts until the
    next scheduled read."""
    worker.register("a", _TRIPS)
    await ticks()
    await ticks()  # not queried: quiet now, its facts dropped
    started: list[asyncio.Task] = []
    monkeypatch.setattr(
        source_indexes,
        "spawn_background",
        lambda work, *, name: started.append(asyncio.create_task(work, name=name)),
    )
    worker.drivers["a"].indexes = psycopg_pool.PoolTimeout("no connection")
    source_indexes.turn(worker.state, "a")
    await asyncio.gather(*started)
    assert source_indexes.of_source(worker.state, "a") == {}
    assert source_indexes.unread(worker.state, "a") == "no connection"
    worker.drivers["a"].indexes = _TRIPS
    source_indexes.turn(worker.state, "a")
    assert len(started) == 2
    await asyncio.gather(*started)
    assert source_indexes.of_source(worker.state, "a") == _TRIPS
    assert source_indexes.unread(worker.state, "a") is None


async def test_not_null_columns_stand_where_the_source_did_not_answer(worker, ticks):
    source = worker.drivers["a"] = _Answers([("s", "trips", "id")])
    worker.runtime.source_types["a"] = worker.runtime.source_dialects["a"] = "mysql"
    await ticks()
    turn = source_indexes.turn(worker.state, "a")
    source.rows = sync_pool.PoolTimeout("all 10 checked out")
    await ticks()
    assert len(source.asked) == 2
    assert source_indexes.required_of(worker.state, "a") == {("s", "trips"): {"id"}}
    assert worker.runtime.source_indexes.turns["a"] == turn


# --- Only a source in use is read again ----------------------------------------------------------


@pytest.fixture
def ticks(worker, monkeypatch):
    """The scheduled read, as each worker runs it every five minutes."""
    worker.runtime.model_db = object()
    worker.state.org_registry = SimpleNamespace(runtimes=lambda: [worker.runtime])
    monkeypatch.setattr("provisa.api.app.state", worker.state)
    return source_indexes.read_every_runtime


async def test_a_source_nobody_queries_is_read_once_and_never_again(worker, ticks):
    """One that pauses when idle and bills while awake is not woken by Provisa alone."""
    worker.register("a", _TRIPS)
    warehouse = worker.drivers["w"] = _Answers([("s", "trips", "id")])
    worker.runtime.source_types["w"] = worker.runtime.source_dialects["w"] = "tsql"
    await source_indexes.read_sources(worker.state)  # the build's read
    assert worker.drivers["a"].reads == 1 and len(warehouse.asked) == 1
    a, w = (worker.runtime.source_indexes.turns[sid] for sid in ("a", "w"))

    for _ in range(3):
        await ticks()
    assert worker.drivers["a"].reads == 1 and len(warehouse.asked) == 1
    # Quiet: what was read of it is dropped, and its plans are made again without it.
    assert source_indexes.of_source(worker.state, "a") == {}
    assert source_indexes.required_of(worker.state, "w") == {}
    held = worker.runtime.source_indexes
    assert (held.turns["a"], held.turns["w"]) == (a + 1, w + 1)

    # A build of the model wakes no quiet source.
    await source_indexes.read_sources(worker.state)
    assert worker.drivers["a"].reads == 1 and len(warehouse.asked) == 1


async def test_a_source_in_use_is_read_on_its_five_minutes(worker, ticks):
    worker.register("a", _TRIPS)
    await ticks()  # one never read is read
    assert worker.drivers["a"].reads == 1
    for reads in (2, 3):
        source_indexes.turn(worker.state, "a")  # a query of it
        await ticks()
        assert worker.drivers["a"].reads == reads
        assert source_indexes.of_source(worker.state, "a") == _TRIPS
    await ticks()
    assert worker.drivers["a"].reads == 3


async def test_the_first_query_after_a_quiet_time_reads_beside_it(worker, ticks, monkeypatch):
    worker.register("a", _TRIPS)
    worker.register("b", _TRIPS)
    await ticks()
    source_indexes.turn(worker.state, "b")
    await ticks()  # ``a`` was not queried: it is quiet now
    assert source_indexes.of_source(worker.state, "a") == {}
    answered = asyncio.Event()
    read = worker.drivers["a"].fetch_indexes

    async def slow() -> dict:
        await answered.wait()
        return await read()

    worker.drivers["a"].fetch_indexes = slow
    started: list[asyncio.Task] = []
    monkeypatch.setattr(
        source_indexes,
        "spawn_background",
        lambda work, *, name: started.append(asyncio.create_task(work, name=name)),
    )
    before = source_indexes.turn(worker.state, "a")
    # The query is not held up: its plan is made without the facts, in the form that needs none.
    assert len(started) == 1 and source_indexes.of_source(worker.state, "a") == {}
    assert source_indexes.turn(worker.state, "a") == before and len(started) == 1
    answered.set()
    await asyncio.gather(*started)
    assert source_indexes.of_source(worker.state, "a") == _TRIPS
    assert source_indexes.turn(worker.state, "a") == before + 1
    assert worker.drivers["a"].reads == 2 and worker.drivers["b"].reads == 2
    # In use again: the next five minutes read it again.
    await ticks()
    assert worker.drivers["a"].reads == 3


@pytest.fixture
def told(worker, monkeypatch):
    """What each change ended the kept reads of: an org's sources, or every one ("all")."""
    heard: list[Any] = []
    monkeypatch.setattr(worker.runtime, "served", True)
    monkeypatch.setattr(model_epochs, "_watcher", lambda: heard.append("all"))
    monkeypatch.setattr(
        model_epochs, "_sources_watcher", lambda org, sources: heard.append((org, set(sources)))
    )
    return heard


async def test_what_changes_of_a_source_ends_its_own_kept_reads_alone(worker, ticks, told):
    worker.register("a", _TRIPS)
    worker.register("b", _TRIPS)
    await source_indexes.read_sources(worker.state)
    assert told == [("acme", {"a", "b"})]
    source_indexes.turn(worker.state, "b")
    before = model_epochs.current(), model_epochs.sources_current()
    await ticks()  # ``a`` goes quiet; ``b`` is read, and is as it was
    assert told[1:] == [("acme", {"a"})]
    assert model_epochs.current() == before[0]
    assert model_epochs.sources_current() > before[1]
    # The engine's reads are stated by the copies' indexes, whatever sources they are of.
    source_indexes._put(worker.runtime, copies={("s", "t"): (("id",),)})
    assert told[2:] == ["all"]


async def test_a_source_read_only_through_the_adapter_stays_in_use(worker, ticks, monkeypatch):
    """REQ-2404 (amended 2026-12-23): a read the compiled adapter serves, with no compile, counts
    its source as in use, and one that was quiet is read again at once."""
    worker.register("a", _TRIPS)
    worker.state.org_registry.get = lambda org_id: worker.runtime if org_id == "acme" else None
    await ticks()
    for reads in (2, 3):
        source_indexes.answered_in(worker.state, "acme", "a")
        await ticks()
        assert worker.drivers["a"].reads == reads
        assert source_indexes.of_source(worker.state, "a") == _TRIPS
    # One of an org dropped since counts nothing: the source goes quiet.
    source_indexes.answered_in(worker.state, "gone", "a")
    await ticks()
    assert worker.drivers["a"].reads == 3 and source_indexes.of_source(worker.state, "a") == {}

    started: list[asyncio.Task] = []
    monkeypatch.setattr(
        source_indexes,
        "spawn_background",
        lambda work, *, name: started.append(asyncio.create_task(work, name=name)),
    )
    before = worker.runtime.source_indexes.turns["a"]
    source_indexes.answered_in(worker.state, "acme", "a")
    assert len(started) == 1
    await asyncio.gather(*started)
    assert source_indexes.of_source(worker.state, "a") == _TRIPS
    assert worker.runtime.source_indexes.turns["a"] == before + 1
    assert worker.drivers["a"].reads == 4


def test_a_test_may_name_a_shorter_period(monkeypatch):
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    monkeypatch.setenv(source_indexes.MINUTES_ENV, "0.1")
    scheduler = AsyncIOScheduler()
    source_indexes.schedule(scheduler)
    (job,) = scheduler.get_jobs()
    assert job.trigger.interval.total_seconds() == 6


def test_the_reason_is_shown_with_the_source_to_who_may_see_its_connection(monkeypatch, worker):
    from provisa.api.admin._row_mappers import _source_from_row

    worker.register("crm", PermissionError("permission denied"))
    asyncio.run(source_indexes.read_sources(worker.state))
    monkeypatch.setattr("provisa.api.app.state", worker.state)
    row = {
        **dict.fromkeys(("host", "port", "database", "username", "replicate", "region")),
        "id": "crm",
        "type": "postgresql",
        "dialect": "postgres",
        "withdrawn": False,
        "setup_outcomes": {},
        "approval_hook": False,  # REQ-204: the stored column
        "cdc": None,
    }
    assert _source_from_row(row, connection=True).indexes_unread == "permission denied"
    assert _source_from_row(row, connection=False).indexes_unread is None


async def test_an_engine_form_is_made_again_when_a_copy_s_indexes_change():
    from provisa.pgwire._pipeline import _kept_engine_form

    forms = iter(["grouped", "per row"])
    memo: dict[str, Any] = {}

    async def derive() -> str:
        return next(forms)

    state = SimpleNamespace(
        federation_engine=object(),
        hot_tables=None,
        source_indexes=source_indexes.SourceIndexes(),
        replica_routes=ReplicaRoutes(),
    )

    async def kept(turn: int) -> Any:
        return await _kept_engine_form(memo, "SELECT 1", state, derive, indexes=turn)

    assert [await kept(0), await kept(0), await kept(1)] == ["grouped", "grouped", "per row"]


# --- A nested list over a materialized view (REQ-2015) --------------------------------------------

_NESTED = """
SELECT "t0"."id" AS "id", COALESCE("t1_read"."_value", JSON_ARRAY()) AS "gold"
FROM "shop"."customers" AS "t0" LEFT JOIN (
  SELECT "_key0", JSON_ARRAYAGG("_rows"."_value" ORDER BY "_rows"."_row") AS "_value" FROM (
    SELECT "t1"."customer_id" AS "_key0", JSON_OBJECT('id': "t1"."id") AS "_value",
      ROW_NUMBER() OVER (PARTITION BY "t1"."customer_id" ORDER BY "t1"."id") AS "_row"
    FROM (SELECT * FROM {stored}) AS "t1"
  ) AS "_rows" GROUP BY "_key0"
) AS "t1_read" ON "t1_read"."_key0" = "t0"."id"
WHERE "t0"."id" <= 3 ORDER BY "t0"."id" LIMIT 100
"""


def _plan_nodes(plan: dict) -> list[dict]:
    return [plan, *(n for below in plan.get("Plans", []) for n in _plan_nodes(below))]


async def test_a_nested_list_over_a_view_before_and_after_its_index_is_built(
    control_plane, embedded_postgres
):
    schema, table = f"mv_{uuid.uuid4().hex[:8]}", "mv_gold"
    ledger = control_plane.org(holds="state")
    runtime = OrgRuntime(org_id="acme")
    runtime.tenant_db = ledger
    state = SimpleNamespace(_active_runtime=lambda: runtime, replica_routes=None)
    state.source_pools = handed(SimpleNamespace(has=lambda _sid: False))
    engine = EngineRuntime(build_pg_engine(), state)
    state.federation_engine = engine
    spec = IndexSpec(f"ix_{schema}", ("customer_id",))
    landed = datetime.now(UTC)

    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as con:
        con.execute("CREATE SCHEMA IF NOT EXISTS shop")
        con.execute("DROP TABLE IF EXISTS shop.customers")
        con.execute("CREATE TABLE shop.customers AS SELECT g AS id FROM generate_series(1, 500) g")
        con.execute(f"CREATE SCHEMA {schema}")  # pyright: ignore[reportArgumentType]
        con.execute(
            f"CREATE TABLE {schema}.{table} AS"  # pyright: ignore[reportArgumentType]
            " SELECT g AS id, g % 500 AS customer_id FROM generate_series(1, 20000) g"
        )
        con.execute("ANALYZE")

        async def asked() -> tuple[str, list, list[dict]]:
            state.source_indexes = runtime.source_indexes
            tree = sqlglot.parse_one(_NESTED.format(stored=f'"{schema}"."{table}"'), "postgres")
            sql = engine.physical_tree(tree, generated=True).sql("postgres")
            rows = con.execute(sql).fetchall()  # pyright: ignore[reportArgumentType]
            ((plan,),) = con.execute(f"EXPLAIN (FORMAT JSON) {sql}").fetchall()  # pyright: ignore[reportArgumentType]
            return sql, rows, _plan_nodes(plan[0]["Plan"])

        def view_reads(nodes: list[dict]) -> set[str]:
            return {n["Node Type"] for n in nodes if n.get("Relation Name") == table}

        async with ledger.acquire() as conn:
            await conn.execute_core(insert(mv_build_state).values(mv_id="gold", region="default"))
            await replica_state.record_view_index_plan(
                conn, "gold", landed, [spec], (schema, table)
            )
        await source_indexes.read_copies(state)
        assert runtime.source_indexes.copies == {(schema, table): ()}
        sql, before, nodes = await asked()
        # Grouped over the keys of the three customers, with one pass over the view.
        assert "LATERAL" not in sql and "_provisa_rows_t0" in sql
        assert view_reads(nodes) == {"Seq Scan"}
        turn = source_indexes.turn(state, None)

        # Built on the store, but not yet recorded: still none.
        await PostgresIndexer(embedded_postgres.dsn(), schema=schema, table=table).build(spec)
        await source_indexes.read_copies(state)
        assert "LATERAL" not in (await asked())[0]

        async with ledger.acquire() as conn:
            assert await replica_state.settle_index_state(
                conn,
                replica_state.view_index_key("gold"),
                landed.isoformat(),
                lambda held: held["built"].append(spec.name),
            )
        # Another process learns of it from the stamp, not from a request.
        assert await config_watch.check([_copies_target(runtime, state)]) == ["indexes"]
        sql, after, nodes = await asked()
        assert "LATERAL" in sql
        assert "Seq Scan" not in view_reads(nodes) and view_reads(nodes)
        assert source_indexes.turn(state, None) == turn + 1

        assert after == before
        read = [(i, json.loads(v) if isinstance(v, str) else v) for i, v in after]
        assert [(i, len(rows)) for i, rows in read] == [(1, 40), (2, 40), (3, 40)]
        con.execute(f"DROP SCHEMA {schema} CASCADE")  # pyright: ignore[reportArgumentType]
        con.execute("DROP SCHEMA shop CASCADE")


# --- The types a copy's index is looked up by (REQ-2404) ------------------------------------------

_TYPED = """
SELECT "t0"."id" AS "id", COALESCE("t1_read"."_value", JSON_ARRAY()) AS "lines"
FROM {parent} AS "t0" LEFT JOIN (
  SELECT "t1"."k" AS "_key0", JSON_AGG(JSON_OBJECT('n': "t1"."n")) AS "_value"
  FROM {child} AS "t1" GROUP BY "t1"."k"
) AS "t1_read" ON "t1_read"."_key0" = "t0"."a"
WHERE "t0"."id" <= 3
"""


class _Copies:
    """The tables ``p(id, a)`` and ``c(k, n)`` as an org's copies in the PostgreSQL engine's store:
    two replicas or two stored views, landed and indexed as the product does it."""

    def __init__(self, kind: str, org: str, ledger: Any, dsn: str) -> None:
        self.kind, self.ledger, self.dsn = kind, ledger, dsn
        self.runtime = OrgRuntime(org_id=org)
        self.runtime.tenant_db = ledger
        self.state = SimpleNamespace(
            _active_runtime=lambda: self.runtime,
            replica_routes=None,
        )
        self.state.source_pools = handed(SimpleNamespace(has=lambda _sid: False))
        self.engine = EngineRuntime(build_pg_engine(), self.state)
        self.state.federation_engine = self.engine
        self.at = {name: self._address(name) for name in ("p", "c")}

    def _address(self, name: str) -> tuple[str, str]:
        if self.kind == "view":
            return f"mv_{self.runtime.org_id}", name
        found = self.engine.engine.backend.replica_address(
            self.state, source_id="shop", schema_name="public", table_name=name
        )
        return found.schema, found.table

    def named(self, name: str) -> str:
        return ".".join(f'"{part}"' for part in self.at[name])

    async def land(self, name: str, column: str) -> None:
        """A landing of the copy ``name`` that asks for an index on ``column``."""
        landed, address = datetime.now(UTC), self.at[name]
        specs = [IndexSpec(f"ix_{name}_{self.runtime.org_id}", (column,))]
        async with self.ledger.acquire() as conn:
            if self.kind == "view":
                held = select(mv_build_state.c.mv_id).where(mv_build_state.c.mv_id == name)
                if (await conn.execute_core(held)).first() is None:
                    await conn.execute_core(
                        insert(mv_build_state).values(mv_id=name, region="default")
                    )
                await replica_indexes.record_view_plan(conn, name, landed, specs, address)
                return
            key = ("shop", "public", name)
            await replica_state.request_build(conn, key, replica_state.REASON_MODEL)
            await replica_state.record_completed(
                conn,
                key,
                rows_copied=1,
                method="stream_batches",
                content_hash=None,
                store="store-a",
                next_refresh_at=None,
                now=landed,
                kept_for_good=False,
            )
            await replica_indexes.record_plan(conn, key, landed, specs)

    async def index(self) -> None:
        """The runner's pass over what is due."""
        async with self.ledger.acquire() as conn:
            due = await replica_indexes.due(conn, lambda: "store-a")
        for item in due:
            schema, table = item.address or self.at[item.key[2]]
            indexer = PostgresIndexer(self.dsn, schema=schema, table=table)
            await replica_indexes.build_due(self.ledger, item, indexer)
        await source_indexes.read_copies(self.state)

    def read(self, con: Any) -> tuple[str, list, list[dict]]:
        """The nested read as the engine is sent it, its rows and its plan's nodes."""
        self.state.source_indexes = self.runtime.source_indexes
        written = _TYPED.format(parent=self.named("p"), child=self.named("c"))
        sql = self.engine.physical_tree(sqlglot.parse_one(written, "postgres"), generated=True).sql(
            "postgres"
        )
        rows = [
            (i, sorted(r["n"] for r in (json.loads(v) if isinstance(v, str) else v)))
            for i, v in con.execute(sql).fetchall()
        ]
        ((plan,),) = con.execute(f"EXPLAIN (FORMAT JSON) {sql}").fetchall()
        return sql, sorted(rows), _plan_nodes(plan[0]["Plan"])


@pytest.fixture(params=["replica", "view"])
def copies(request, control_plane, embedded_postgres, monkeypatch):
    """The copies, and a connection to their store; the tables are the test's to fill."""
    org = f"acme{uuid.uuid4().hex[:8]}"  # its replicas' schema is this test's own
    monkeypatch.setattr("provisa.federation.replica_address.active_org_id", lambda _state: org)
    held = _Copies(request.param, org, control_plane.org(holds="state"), embedded_postgres.dsn())
    schema = held.at["p"][0]
    with psycopg.connect(held.dsn, autocommit=True) as con:
        con.execute(f'CREATE SCHEMA "{schema}"')  # pyright: ignore[reportArgumentType]
        yield held, con
        con.execute(f'DROP SCHEMA "{schema}" CASCADE')  # pyright: ignore[reportArgumentType]


def _fill(held: _Copies, con: Any, key: str, parent: str) -> None:
    con.execute(f"CREATE TABLE {held.named('p')} (id int, a {parent})")
    con.execute(f"CREATE TABLE {held.named('c')} (k {key}, n int)")
    con.execute(f"INSERT INTO {held.named('p')} SELECT g, g FROM generate_series(1, 2000) g")
    con.execute(f"INSERT INTO {held.named('c')} SELECT g % 1990, g FROM generate_series(1, 6000) g")
    con.execute("ANALYZE")


_LINES = [(i, [i, i + 1990, i + 3980, i + 5970]) for i in (1, 2, 3)]


@pytest.mark.parametrize(
    "key, parent, per_row",
    [
        ("bigint", "bigint", True),
        ("numeric", "bigint", True),
        ("bigint", "numeric", False),
        ("text", 'text COLLATE "C"', False),
    ],
)
async def test_a_copy_is_read_per_row_where_its_index_is_looked_up_by_the_parent_s_type(
    copies, key, parent, per_row
):
    """As its source is (``test_nested_read_by_index``): PostgreSQL finds no numeric in an index of
    bigints, and would scan the copy for each parent."""
    held, con = copies
    _fill(held, con, key, parent)
    await held.land("p", "a")
    await held.land("c", "k")
    await held.index()
    sql, rows, nodes = held.read(con)
    assert rows == _LINES
    assert ("LATERAL" in sql) is per_row, sql
    child = [n for n in nodes if n.get("Relation Name") == held.at["c"][1]]
    assert child and any("Index Cond" in n for n in nodes) is per_row, nodes
    if not per_row:  # one pass over the copy, not one for each parent
        assert [n["Node Type"] for n in child] == ["Seq Scan"] and "_provisa_rows_t0" in sql

    # What is recorded is what the store's catalog tells, whole; read again, nothing has changed.
    async def fetch(statement):
        return con.cursor(row_factory=dict_row).execute(statement).fetchall()

    told = await source_indexes.read_catalog(SimpleNamespace(fetch=fetch))
    known = held.runtime.source_indexes.copies
    assert known == {address: told[address] for address in held.at.values()}
    turn = held.runtime.source_indexes.turns
    await source_indexes.read_copies(held.state)
    assert held.runtime.source_indexes.turns == turn


async def test_a_copy_s_change_ends_the_kept_reads_of_its_table_alone(copies, monkeypatch):
    """A view's copy answers reads that name only the tables it is built from: its change ends
    every kept read."""
    held, con = copies
    _fill(held, con, "bigint", "bigint")
    held.state.tables = [
        {"id": number, "source_id": "shop", "schema_name": "public", "table_name": name}
        for number, name in ((1, "p"), (2, "c"))
    ]
    heard: list[Any] = []
    monkeypatch.setattr(held.runtime, "served", True)
    monkeypatch.setattr(model_epochs, "_watcher", lambda: heard.append("all"))
    monkeypatch.setattr(model_epochs, "_tables_watcher", lambda ids: heard.append(set(ids)))
    await held.land("p", "a")
    await held.land("c", "k")
    await held.index()
    heard.clear()
    before = model_epochs.current()

    await source_indexes.read_copies(held.state)  # as they were
    assert heard == [] and model_epochs.current() == before
    await held.land("c", "k")  # its index is to be built again
    await source_indexes.read_copies(held.state)
    await held.index()
    if held.kind == "view":
        assert heard == ["all", "all"]
    else:
        assert heard == [{2}, {2}] and model_epochs.current() == before


@pytest.mark.parametrize("copies", ["view"], indirect=True)
async def test_a_view_stored_where_a_table_s_replica_would_be_ends_every_kept_read(
    copies, monkeypatch
):
    """An entity view is stored at the replica address of its own registration
    (``entities.views.stored_target``), and is a view all the same."""
    held, _con = copies
    held.state.tables = [
        {"id": 7, "source_id": DERIVED_SOURCE_ID, "schema_name": "crm", "table_name": "person"}
    ]
    at = held.engine.engine.backend.replica_address(
        held.state, source_id=DERIVED_SOURCE_ID, schema_name="crm", table_name="person"
    )
    held.at["p"] = (at.schema, at.table)
    heard: list[Any] = []
    monkeypatch.setattr(held.runtime, "served", True)
    monkeypatch.setattr(model_epochs, "_watcher", lambda: heard.append("all"))
    monkeypatch.setattr(model_epochs, "_tables_watcher", lambda ids: heard.append(set(ids)))
    await held.land("p", "a")
    await source_indexes.read_copies(held.state)
    assert heard == ["all"]


async def test_a_server_has_settled_once_it_has_read_its_copies_indexes_as_built(copies):
    """What a test of kept reads waits for (``tests.settled_main``)."""
    held, con = copies
    _fill(held, con, "bigint", "bigint")
    await held.land("p", "a")
    if held.kind == "replica":
        assert not await copies_settled(held.state)  # its index is still to build
    async with held.ledger.acquire() as conn:
        for item in await replica_indexes.due(conn, lambda: "store-a"):
            schema, table = item.address or held.at[item.key[2]]
            indexer = PostgresIndexer(held.dsn, schema=schema, table=table)
            await replica_indexes.build_due(held.ledger, item, indexer)
    assert held.runtime.source_indexes.copies == {}  # built, and not read yet
    assert await copies_settled(held.state)
    (known,) = held.runtime.source_indexes.copies.values()
    assert [column.name for index in known.indexes for column in index] == ["a"]


async def test_a_landing_that_keeps_the_table_records_its_index_s_types_again(copies):
    """The index is found standing, not built: what it is looked up by is recorded all the same."""
    held, con = copies
    _fill(held, con, "bigint", "numeric")
    for _ in range(2):
        await held.land("p", "a")
        await held.land("c", "k")
        await held.index()
        sql, rows, _nodes = held.read(con)
        assert "LATERAL" not in sql and rows == _LINES


async def test_a_record_made_before_the_types_were_kept_tells_the_columns_alone(copies):
    """Its types are not known, so its read stays per row until its next build records them."""
    held, con = copies
    _fill(held, con, "bigint", "numeric")
    await held.land("p", "a")
    await held.land("c", "k")
    await held.index()
    table = mv_build_state if held.kind == "view" else replica_state.replica_state
    async with held.ledger.acquire() as conn:
        for state in (await conn.execute_core(select(table.c.index_state))).scalars().all():
            older = {k: v for k, v in state.items() if k != "told"}
            name = state["wanted"][0]["name"].split("_")[1]
            row = table.c.mv_id if held.kind == "view" else table.c.table_name
            await conn.execute_core(update(table).where(row == name).values(index_state=older))
    await source_indexes.read_copies(held.state)
    assert held.runtime.source_indexes.copies == {held.at["p"]: (("a",),), held.at["c"]: (("k",),)}
    sql, rows, _nodes = held.read(con)
    assert "LATERAL" in sql and rows == _LINES


def _copies_target(runtime: OrgRuntime, state: Any) -> config_watch.Target:
    return config_watch.Target(
        name="indexes",
        db=runtime.tenant_db,
        kind=config_stamp.INDEXES,
        loaded=lambda: runtime.index_stamp,
        reload=lambda: source_indexes.read_copies(state),
    )


def test_each_org_s_copies_are_watched(monkeypatch):
    rt = OrgRuntime(org_id="acme")
    rt.model_db, rt.tenant_db = object(), object()
    rt.index_stamp = 4
    registry = SimpleNamespace(all_org_ids=lambda: ["acme"], get=lambda _key: rt)
    monkeypatch.setattr(
        "provisa.api.app.state", SimpleNamespace(admin_db=None, org_registry=registry)
    )
    (target,) = [t for t in model_reload.targets() if t.kind == config_stamp.INDEXES]
    assert (target.db, target.loaded()) == (rt.tenant_db, 4)


async def test_another_engine_reads_no_copy_s_record(control_plane):
    """Only PostgreSQL's nested reads are stated by them."""
    runtime = OrgRuntime(org_id="acme")
    runtime.tenant_db = control_plane.org(holds="state")
    async with runtime.tenant_db.acquire() as conn:
        await conn.execute_core(insert(mv_build_state).values(mv_id="gold", region="default"))
        spec = IndexSpec("ix", ("customer_id",))
        await replica_state.record_view_index_plan(
            conn, "gold", datetime.now(UTC), [spec], ("mv", "gold")
        )
    state = SimpleNamespace(_active_runtime=lambda: runtime)
    state.federation_engine = EngineRuntime(build_duckdb_engine(), state)
    await source_indexes.read_copies(state)
    assert runtime.source_indexes.copies == {} and runtime.index_stamp == 1
