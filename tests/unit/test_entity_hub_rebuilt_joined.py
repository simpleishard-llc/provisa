# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b1d0e-8a2c-4e57-b9d4-61c7e0a5f2b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: a refresh brings the hub's standing rows to the staged ones in one joined update, so
a second build of a large hub on a PostgreSQL store reads the stage once by a join, never once per
hub row by a subquery. The hub it leaves is the same on DuckDB and on PostgreSQL: a renamed row
keeps its key and when it was first seen, a row whose source rows are gone is retired as it was, a
new row is added, and a row with no name says so."""

# Requirements: REQ-2281, REQ-2394

from __future__ import annotations

import asyncio
import datetime

import duckdb
import psycopg2
import pyarrow as pa
import pytest
from sqlglot import exp

from provisa.entities.build import Grounding
from provisa.entities.model import Entity
from provisa.entities.plans import EntityPlan, GroundedColumn
from provisa.entities.runner import EngineStore, ScanBook, refresh_plan
from provisa.entities.served import hub_table
from tests.helpers import HubKeyring, store_ref
from tests.unit.test_entities_runner import FakeRuntime, Signals, _Result

COMPANY = Entity(
    name="company",
    name_rules=("trim", "lowercase"),
    identifier_rules={"reference": ("trim",)},
)
FIRST, SECOND = "2026-12-26 10:00:00", "2026-12-26 11:00:00"
BEFORE = [(1, "Acme", "A-1"), (2, "Globex", "G-1"), (3, "Initech", "I-1"), (4, None, "N-1")]
# Acme renamed (its reference keeps its hub row), Initech gone, Hooli new, the unnamed row kept.
AFTER = [(1, "Acme Corp", "A-1"), (2, "Globex", "G-1"), (4, None, "N-1"), (5, "Hooli", "H-1")]
HUB_COLUMNS = "hub_key, display_name, display_reason, norm_name, first_seen, last_seen, retired"


def _g(column: str, role: str, key_space: str | None = None) -> GroundedColumn:
    node = exp.table_("companies", db="src", quoted=True)
    grounding = Grounding("crm", "companies", node, column, role, key_space, key_columns=("id",))
    return GroundedColumn(7, "pg", "src", grounding)


GROUNDINGS = [_g("name", "name"), _g("code", "identifier", "reference")]


class PgRuntime(FakeRuntime):
    """The serving engine over a PostgreSQL store: every statement written for PostgreSQL and run
    on ``con``. ``plans``: the plan of each update that brings the hub's rows to the staged ones,
    read as it runs."""

    def __init__(self, con) -> None:
        super().__init__(con)
        self.plans: list[str] = []

    def engine_physical(self, tree) -> str:
        from provisa.transpiler.transpile import transpile

        return transpile(tree, "postgres", generated=False)

    async def execute_engine(self, statement, *, authorization):
        sql = statement.text
        assert authorization.expected_sql == sql
        self.executed.append(sql)
        with self.con.cursor() as cur:
            if sql.startswith("UPDATE") and "SET last_seen" in sql:
                cur.execute("EXPLAIN " + sql)
                self.plans.append("\n".join(row[0] for row in cur.fetchall()))
            cur.execute(sql)
            if cur.description is None:
                return _Result([])
            return _Result(cur.fetchall(), [d[0] for d in cur.description])

    def execute_engine_stream(self, statement, *, authorization):
        sql = statement.text
        assert authorization.expected_sql == sql
        self.executed.append(sql)
        with self.con.cursor() as cur:
            cur.execute(sql)
            rows, names = cur.fetchall(), [d[0] for d in cur.description]
        table = pa.table({n: [r[i] for r in rows] for i, n in enumerate(names)})
        return table.schema, iter(table.to_batches())

    async def landed_table_exists(self, *, schema, table):
        with self.con.cursor() as cur:
            cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f'"{schema}"."{table}"',))
            return cur.fetchone()[0]

    async def place_rows(self, placed, *, reason) -> None:
        with self.con.cursor() as cur:
            cur.execute("BEGIN")
            for s in (s for p in placed for s in p.statements()):
                cur.execute(self.engine_physical(s))
            cur.execute("COMMIT")


def _refresh(store, keys, at: str) -> None:
    plan = EntityPlan(5, COMPANY, GROUNDINGS, [])
    asyncio.run(refresh_plan(plan, store, book=ScanBook(), now=at, signals=Signals(), keys=keys))


def _hub(rows: list[tuple]) -> dict[str | None, tuple]:
    """Each hub row by its name: its key, shown name, reason, first and last seen, and whether it
    is retired."""
    out = {}
    for key, shown, reason, norm, first, last, retired in rows:
        seen = tuple(str(t) if isinstance(t, datetime.datetime) else t for t in (first, last))
        out[norm] = (key, shown, reason, *seen, retired)
    return out


def _two_builds(fill, read, store) -> tuple[dict, dict]:
    keys = HubKeyring()
    fill(BEFORE)
    _refresh(store, keys, FIRST)
    before = _hub(read())
    fill(AFTER)
    _refresh(store, keys, SECOND)
    return before, _hub(read())


def _assert_rebuilt(before: dict, after: dict) -> None:
    first, second = FIRST, SECOND
    assert sorted(before, key=str) == [None, "acme", "globex", "initech"]
    acme, globex, initech, unnamed = (before[n][0] for n in ("acme", "globex", "initech", None))
    assert after == {
        "acme corp": (acme, "Acme Corp", "survivorship:most_complete", first, second, False),
        "globex": (globex, "Globex", "survivorship:most_complete", first, second, False),
        "initech": (initech, "Initech", "survivorship:most_complete", first, first, True),
        None: (unnamed, None, "no_name", first, second, False),
        "hooli": (after["hooli"][0], "Hooli", "survivorship:most_complete", second, second, False),
    }
    assert after["hooli"][0] not in {acme, globex, initech, unnamed}


def test_a_duckdb_store_brings_its_hub_to_the_second_build():
    con = duckdb.connect()
    con.execute("CREATE SCHEMA src")
    con.execute("CREATE TABLE src.companies (id INTEGER, name VARCHAR, code VARCHAR)")
    store = EngineStore(FakeRuntime(con), catalog=None, reason="test")

    def fill(rows):
        con.execute("DELETE FROM src.companies")
        con.executemany("INSERT INTO src.companies VALUES (?, ?, ?)", rows)

    def read():
        ref = store_ref(store, hub_table("company"))
        return con.execute(f"SELECT {HUB_COLUMNS} FROM {ref}").fetchall()

    _assert_rebuilt(*_two_builds(fill, read, store))


@pytest.fixture
def pg(control_plane):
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


def test_a_postgres_store_brings_its_hub_to_the_second_build_by_a_join(pg):
    runtime = PgRuntime(pg)
    store = EngineStore(runtime, catalog=None, reason="test")

    def fill(rows):
        with pg.cursor() as cur:
            cur.execute("DELETE FROM src.companies")
            cur.executemany("INSERT INTO src.companies VALUES (%s, %s, %s)", rows)

    def read():
        with pg.cursor() as cur:
            cur.execute(f"SELECT {HUB_COLUMNS} FROM {store_ref(store, hub_table('company'))}")
            return cur.fetchall()

    _assert_rebuilt(*_two_builds(fill, read, store))
    # One update a build, each reading the stage by a join: no subquery run once per hub row.
    assert len(runtime.plans) == 2
    for plan in runtime.plans:
        assert "SubPlan" not in plan, plan
