# Copyright (c) 2026 Kenneth Stott
# Canary: bf359a8a-a358-44cd-a0c4-5510d10f141f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: a refresh brings its hub's standing rows to the staged ones by an update whose plan
reads the stage table once, never once per hub row, on every engine whose store an entity is built
in and whose plan can be read here: DuckDB (and MotherDuck, the same engine), PostgreSQL (the store
of the PostgreSQL engine and of Trino, which runs a build's updates in the store) and ClickHouse
(the embedded engine, which runs the update as the table written again). The second build of a
hub of a few hundred rows is read: some renamed, some gone, some new. ClickHouse, given the rows
DuckDB's update met, leaves the rows DuckDB's update leaves."""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import datetime
import json
from collections.abc import Iterator

import duckdb
import pytest
from sqlglot import exp

from provisa.compiler.naming import entity_stage_name
from provisa.entities.build import HUB_COLUMNS
from provisa.entities.plans import EntityPlan
from provisa.entities.runner import EngineStore, ScanBook, refresh_plan, targets_of
from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.transpiler.transpile import transpile
from tests.helpers import HubKeyring
from tests.unit.test_entities_runner import FakeRuntime, Signals
from tests.unit.test_entity_hub_rebuilt_joined import COMPANY, GROUNDINGS, PgRuntime

N = 400
FIRST, SECOND = "2026-12-26 10:00:00", "2026-12-26 11:00:00"
BEFORE = [(i, f"Company {i}", f"C-{i}") for i in range(1, N + 1)]
# Every seventh renamed (its reference keeps its hub row), every eleventh gone, twenty new.
AFTER = [
    (i, f"Company {i} Inc" if i % 7 == 0 else f"Company {i}", f"C-{i}")
    for i in range(1, N + 21)
    if i % 11
]


def _brings_hub(tree: exp.Expr) -> bool:
    """Whether ``tree`` is the update that brings the hub's rows to the staged ones."""
    return isinstance(tree, exp.Update) and any(
        s.this.name == "last_seen" for s in tree.expressions
    )


def _stage_of(tree: exp.Update) -> exp.Table:
    """The table the update joins: the stage, as the update names it."""
    joined = tree.args.get("from_")
    assert joined is not None, f"the hub is brought to the stage by no join: {tree.sql()}"
    return joined.this


def _scans(node: dict, table: str) -> Iterator[dict]:
    """Each node of DuckDB's JSON plan ``node`` that reads ``table``."""
    if node.get("extra_info", {}).get("Table", "").split(".")[-1] == table:
        yield node
    for child in node.get("children", []):
        yield from _scans(child, table)


def _pg_scans(node: dict, table: str) -> Iterator[dict]:
    """Each node of PostgreSQL's JSON plan ``node`` that reads ``table``."""
    if node.get("Relation Name") == table:
        yield node
    for child in node.get("Plans", []):
        yield from _pg_scans(child, table)


class DuckPlans(FakeRuntime):
    """The serving engine over a DuckDB store, reading the plan of each update that brings the hub
    to the staged rows as it runs, and the rows of the hub and the stage it meets and leaves."""

    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        super().__init__(con)
        self.trees: dict[str, exp.Update] = {}
        self.reads: list[list[dict]] = []
        self.met: tuple[list[tuple], list[tuple]] = ([], [])
        self.staged: list[str] = []
        self.stage = exp.table_("unset")
        self.left: list[tuple] = []

    def engine_physical(self, tree) -> str:
        text = super().engine_physical(tree)
        if _brings_hub(tree):
            self.trees[text] = tree.copy()
        return text

    def _rows(self, table: exp.Table, names: list[str]) -> list[tuple]:
        plain = exp.table_(table.name, db=table.db, quoted=True)
        query = exp.select(*names).from_(plain).order_by(*names[:1])
        return self.con.execute(transpile(query, "duckdb", generated=False)).fetchall()

    async def execute_engine(self, statement, *, authorization):
        tree = self.trees.get(statement.text)
        if tree is None:
            return await super().execute_engine(statement, authorization=authorization)
        hub, stage = tree.this, self.stage
        names = [n for n, _ in HUB_COLUMNS]
        self.staged = [r[0] for r in self.con.execute(f"DESCRIBE {_duck(stage)}").fetchall()]
        self.met = (self._rows(hub, names), self._rows(stage, self.staged))
        plan = json.loads(
            self.con.execute("EXPLAIN (FORMAT JSON) " + statement.text).fetchall()[0][1]
        )
        self.reads.append([s for root in plan for s in _scans(root, stage.name)])
        out = await super().execute_engine(statement, authorization=authorization)
        self.left = self._rows(hub, names)
        return out


def _duck(table: exp.Table) -> str:
    plain = exp.table_(table.name, db=table.db, quoted=True)
    return transpile(plain, "duckdb", generated=False)


class PgPlans(PgRuntime):
    """The serving engine over a PostgreSQL store, running each update that brings the hub to the
    staged rows as ``EXPLAIN ANALYZE``, so its plan says how often each node ran."""

    def __init__(self, con) -> None:
        super().__init__(con)
        self.runs: list[dict] = []
        self.stage = exp.table_("unset")

    async def execute_engine(self, statement, *, authorization):
        sql = statement.text
        if not (sql.startswith("UPDATE") and "SET last_seen" in sql):
            return await super().execute_engine(statement, authorization=authorization)
        assert authorization.expected_sql == sql
        with self.con.cursor() as cur:
            cur.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + sql)
            self.runs.append(cur.fetchone()[0][0]["Plan"])
        from tests.unit.test_entities_runner import _Result

        return _Result([])


def _two_builds(runtime, fill) -> str:
    """The two builds run, and the name of the stage table of the hub rows in the store, which
    ``runtime.stage`` is set to before they run."""
    store = EngineStore(runtime, catalog=None, reason="test")
    runtime.stage = targets_of(store).stage_table(entity_stage_name(COMPANY.name, "hub"))
    keys = HubKeyring()
    for rows, at in ((BEFORE, FIRST), (AFTER, SECOND)):
        fill(rows)
        plan = EntityPlan(5, COMPANY, GROUNDINGS, [])
        asyncio.run(
            refresh_plan(plan, store, book=ScanBook(), now=at, signals=Signals(), keys=keys)
        )
    return runtime.stage.name


@pytest.fixture
def duck_build() -> DuckPlans:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA src")
    con.execute("CREATE TABLE src.companies (id INTEGER, name VARCHAR, code VARCHAR)")
    runtime = DuckPlans(con)

    def fill(rows):
        con.execute("DELETE FROM src.companies")
        con.executemany("INSERT INTO src.companies VALUES (?, ?, ?)", rows)

    _two_builds(runtime, fill)
    return runtime


def test_on_duckdb_the_hub_update_reads_the_stage_once(duck_build):
    assert len(duck_build.reads) == 2, "one update a build"
    # The second build's: the hub met holds the first build's rows.
    assert len(duck_build.met[0]) == N
    assert len(duck_build.reads[1]) == 1, duck_build.reads[1]
    stage = duck_build.stage.name
    assert [t.name for t in map(_stage_of, duck_build.trees.values())] == [stage, stage]


def test_on_postgresql_the_hub_update_reads_the_stage_once(pg):
    runtime = PgPlans(pg)

    def fill(rows):
        with pg.cursor() as cur:
            cur.execute("DELETE FROM src.companies")
            cur.executemany("INSERT INTO src.companies VALUES (%s, %s, %s)", rows)

    stage = _two_builds(runtime, fill)
    assert len(runtime.runs) == 2, "one update a build"
    second = runtime.runs[1]
    reads = list(_pg_scans(second, stage))
    assert len(reads) == 1, json.dumps(second, indent=1)
    assert reads[0]["Actual Loops"] == 1, json.dumps(second, indent=1)
    assert second["Actual Rows"] == 0 and _pg_updated(second) > 0


def _pg_updated(update: dict) -> int:
    """The rows PostgreSQL's update node ``update`` read to change: those of its one child."""
    (child,) = update["Plans"]
    return child["Actual Rows"]


@pytest.fixture
def pg(control_plane):
    import psycopg2

    url = control_plane.url
    for driver in ("+psycopg2", "+psycopg", "+asyncpg"):
        url = url.replace(driver, "")
    con = psycopg2.connect(url)
    con.autocommit = True
    with con.cursor() as cur:
        cur.execute("CREATE SCHEMA src")
        cur.execute("CREATE TABLE src.companies (id INTEGER, name TEXT, code TEXT)")
    yield con
    con.close()


#: The replicas schema a ClickHouse hub is written in: one Provisa writes, so the update is run as
#: the table written again (``ClickHouseFederationRuntime._written_whole``).
CH_DB = "org_acme_replicas"
CH_TYPES = {
    "TEXT": "Nullable(String)",
    "TIMESTAMP": "Nullable(DateTime64(6, 'UTC'))",
    "BOOLEAN": "Nullable(Bool)",
}


def _moved(tree: exp.Update) -> exp.Update:
    """``tree`` with every table and column it names moved to schema ``CH_DB``."""
    out = tree.copy()
    for node in [*out.find_all(exp.Table), *out.find_all(exp.Column)]:
        if node.args.get("db") is not None:
            node.set("db", exp.to_identifier(CH_DB, quoted=True))
            node.set("catalog", None)
    return out


def _ch_value(value):
    if isinstance(value, datetime.datetime):
        return value.replace(tzinfo=None).isoformat(sep=" ")
    return value


def _ch_literal(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(_ch_value(value)).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{text}'"


@pytest.fixture
def chdb() -> Iterator[ClickHouseFederationRuntime]:
    runtime = ClickHouseFederationRuntime.embedded()
    runtime._backend.command(f"CREATE DATABASE {CH_DB}")
    yield runtime
    runtime._backend.command(f"DROP DATABASE {CH_DB}")
    runtime.close()


def test_on_clickhouse_the_hub_update_reads_the_stage_once_and_leaves_duckdbs_rows(
    duck_build, chdb
):
    tree = _moved(list(duck_build.trees.values())[1])
    hub, stage = tree.this, _stage_of(tree)
    hub_rows, stage_rows = duck_build.met
    names = [n for n, _ in HUB_COLUMNS]
    command = chdb._backend.command
    staged = ", ".join(f"{n} Nullable(String)" for n in duck_build.staged)
    command(
        f"CREATE TABLE {CH_DB}.{hub.name} "
        f"({', '.join(f'{n} {CH_TYPES[t]}' for n, t in HUB_COLUMNS)}) "
        "ENGINE = MergeTree ORDER BY tuple()"
    )
    command(f"CREATE TABLE {CH_DB}.{stage.name} ({staged}) ENGINE = MergeTree ORDER BY tuple()")
    for table, rows in ((hub.name, hub_rows), (stage.name, stage_rows)):
        values = ", ".join("(" + ", ".join(map(_ch_literal, r)) + ")" for r in rows)
        command(f"INSERT INTO {CH_DB}.{table} VALUES {values}")

    plans: list[str] = []
    write = chdb._backend.write

    def explained(sql: str, params: dict | None = None) -> None:
        inserted = sql.split(") SELECT ", 1)
        if len(inserted) == 2:
            rows, _ = chdb._backend.query(f"EXPLAIN PLAN SELECT {inserted[1]}", params)
            plans.append("\n".join(r[0] for r in rows))
        write(sql, params)

    chdb._backend.write = explained  # pyright: ignore[reportAttributeAccessIssue]
    asyncio.run(chdb.execute(transpile(tree, "clickhouse", generated=False), generated=True))
    assert len(plans) == 1, "the update is run as the table written again, by one statement"
    # ClickHouse from 26.11 draws the plan's tree in box characters.
    reads = [
        s for s in (n.strip(" │├└─") for n in plans[0].splitlines()) if s.startswith("ReadFrom")
    ]
    assert len([line for line in reads if f"({CH_DB}.{stage.name})" in line]) == 1, plans[0]
    left, _ = chdb._backend.query(
        f"SELECT {', '.join(names)} FROM {CH_DB}.{hub.name} ORDER BY hub_key"
    )
    expected = [tuple(map(_ch_value, r)) for r in duck_build.left]
    assert [tuple(map(_ch_value, r)) for r in left] == expected
