# Copyright (c) 2026 Kenneth Stott
# Canary: 7b0f6a4e-93c2-4d1e-8a57-1c6de2f0b984
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A FROM with a parenthesised join group reads on each engine what PostgreSQL reads of it as
written: in a row rule, a view's definition, a statement, a write and a statement a code source
answers itself (REQ-039, REQ-263, REQ-2100). ClickHouse answers the same rows or refuses the group
by name. Written queries first, then generated ones, from a fixed seed."""

# Requirements: REQ-039, REQ-263, REQ-2100

from __future__ import annotations

import random
from collections import Counter

import duckdb
import psycopg
import pyarrow as pa
import pytest
import sqlglot
import sqlglot.expressions as exp
from chdb.session import Session

from provisa.codehost import residual
from provisa.compiler.join_groups import groups_flattened, put_in_place
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.transpiler.transpile import JoinGroupRefused
from tests.embedded_pg import own_database
from tests.unit import test_governed_relation_source_name as source

_TRIPS = [(1, 10), (2, 20), (3, 30), (5, 2)]
_ZONES = [(1, "a"), (2, "b"), (4, "d"), (5, "b")]
_KINDS = [(1, "a"), (2, "b"), (5, "b")]
_FILL = [
    f"INSERT INTO s.{table} VALUES {', '.join(map(repr, rows))}"
    for table, rows in (("trips", _TRIPS), ("zones", _ZONES), ("kinds", _KINDS))
]
_SQL = [
    "CREATE SCHEMA s",
    "CREATE TABLE s.trips(id INTEGER, fare INTEGER)",
    "CREATE TABLE s.zones(id INTEGER, name VARCHAR)",
    "CREATE TABLE s.kinds(zone_id INTEGER, kind VARCHAR)",
    *_FILL,
]
_CLICKHOUSE = [
    "CREATE DATABASE s ENGINE = Memory",
    "CREATE TABLE s.trips(id Int32, fare Int32) ENGINE = Memory",
    "CREATE TABLE s.zones(id Int32, name String) ENGINE = Memory",
    "CREATE TABLE s.kinds(zone_id Int32, kind String) ENGINE = Memory",
    *_FILL,
]
_READ = "SELECT id FROM s.trips"


@pytest.fixture(autouse=True)
def _registered(monkeypatch):
    columns = {
        "trips": [("id", "integer"), ("fare", "integer")],
        "zones": [("id", "integer"), ("name", "varchar")],
        "kinds": [("zone_id", "integer"), ("kind", "varchar")],
    }
    monkeypatch.setattr(source, "_REGISTERED", columns)


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    with (
        own_database(embedded_postgres, "join_groups") as name,
        psycopg.connect(embedded_postgres.dsn(name), autocommit=True) as conn,
    ):
        for statement in _SQL:
            conn.execute(statement.encode())
        yield lambda text: _sorted(conn.execute(text.encode()).fetchall())


@pytest.fixture
def clickhouse():
    """chdb's engine is one per process: its database is dropped when the test ends. A row an outer
    join finds no match for is read as NULL, as on Provisa's own connections."""
    with Session() as engine:
        engine.query("SET join_use_nulls = 1")
        for statement in _CLICKHOUSE:
            engine.query(statement)
        try:
            yield lambda text: _tab_separated(engine.query(text, "TabSeparated").bytes().decode())
        finally:
            engine.query("DROP DATABASE IF EXISTS s")


def _sorted(rows) -> list[tuple]:
    return sorted(map(tuple, rows), key=repr)


def _tab_separated(answer: str) -> list[tuple]:
    def value(text: str):
        return None if text == "\\N" else int(text) if text.isdigit() else text

    return _sorted([value(v) for v in line.split("\t")] for line in answer.splitlines())


def _duckdb(*statements: str) -> list[tuple]:
    with duckdb.connect() as con:
        for statement in (*_SQL, *statements[:-1]):
            con.execute(statement)
        return _sorted(con.execute(statements[-1]).fetchall())


def _view(sql: str) -> exp.Expr:
    context = source._served(None, None).contexts["analyst"]
    return lowered_to_physical(sqlglot.parse_one(sql, read="postgres"), context)


def _clickhouse_reads(physical: exp.Expr, clickhouse) -> list[tuple] | str:
    """What ClickHouse answers of ``physical``: ``refused`` where Provisa refuses the group by name,
    ``unread`` where ClickHouse refuses the text it is sent."""
    try:
        text = source._written(physical.copy(), "clickhouse")
    except JoinGroupRefused:
        return "refused"
    try:
        return clickhouse(text)
    except RuntimeError as refused:
        codes = (
            "SYNTAX_ERROR",
            "INVALID_JOIN_ON_EXPRESSION",
            "AMBIGUOUS_IDENTIFIER",
            # its own fault, of a condition written twice on a column an outer join makes nullable
            "AMBIGUOUS_COLUMN_NAME",
        )
        assert any(code in str(refused) for code in codes), text
        return "unread"


def _reads(physical: exp.Expr, pg, clickhouse) -> dict[str, list[tuple] | str]:
    """What each engine answers of ``physical`` (:func:`_clickhouse_reads`)."""
    return {
        "postgres": pg(source._written(physical.copy(), "postgres")),
        "duckdb": _duckdb(source._written(physical.copy(), "duckdb")),
        "clickhouse": _clickhouse_reads(physical, clickhouse),
    }


_NONE = "(SELECT id FROM s.zones WHERE id > 99) n"
_PAIR = "(s.trips t JOIN s.zones y ON y.id = t.id)"
_DERIVED = "(s.zones t JOIN (SELECT id AS k FROM s.zones) y ON y.k = t.id AND t.name = 'zz') AS g"

# A rule whose FROM holds a group beside an outer join -> the trips it keeps.
_BESIDE_OUTER = {
    f"id IN (SELECT w.id FROM {_NONE}, (s.trips t JOIN (SELECT id AS k FROM s.zones) y ON y.k = t.id)"
    " AS g RIGHT JOIN s.zones w ON w.id = g.id)": [],
    f"id IN (SELECT w.id FROM {_NONE}, (s.trips t JOIN (SELECT id AS k FROM s.zones) y ON y.k = t.id)"
    " AS g FULL JOIN s.zones w ON w.id = g.id)": [],
    # a comma binds looser than the outer join after it
    f"id IN (SELECT w.id FROM {_NONE}, {_PAIR} RIGHT JOIN s.zones w ON w.id = t.id)": [],
    f"id IN (SELECT w.id FROM {_NONE}, {_PAIR} FULL JOIN s.zones w ON w.id = t.id)": [],
    f"id IN (SELECT w.id FROM {_NONE}, ((SELECT id FROM s.zones) d JOIN s.zones y ON y.id = d.id)"
    " RIGHT JOIN s.zones w ON w.id = d.id)": [],
    "NOT EXISTS (SELECT 1 FROM s.zones n, (s.trips t JOIN s.zones y ON y.id = t.id"
    " AND y.name = 'zz') RIGHT JOIN s.zones w ON w.id = t.id WHERE n.id = trips.id)": [3],
    # a row with no match is NULL
    f"id IN (SELECT z.id FROM s.zones z LEFT JOIN {_DERIVED} ON z.id = g.id"
    " WHERE g.name IS NOT NULL)": [],
    f"id IN (SELECT z.id FROM {_DERIVED} RIGHT JOIN s.zones z ON z.id = g.id"
    " WHERE g.name IS NOT NULL)": [],
    "id IN (SELECT g.id FROM (s.zones t JOIN (SELECT id AS k FROM s.zones) y ON y.k = t.id) AS g"
    " LEFT JOIN s.zones z ON z.id = g.id AND z.name = 'zz' WHERE z.id IS NOT NULL)": [],
    "id IN (SELECT t.id FROM (s.zones t JOIN s.zones y ON y.id = t.id)"
    " LEFT JOIN s.zones z ON z.id = t.id AND z.name = 'zz' WHERE z.id IS NOT NULL)": [],
    "id IN (SELECT z.id FROM s.zones z LEFT JOIN s.zones x ON x.id = z.id AND x.name = 'zz'"
    " JOIN (s.zones a JOIN s.zones b ON b.id = a.id) ON a.id = z.id WHERE x.id IS NOT NULL)": [],
    "id IN (SELECT g.id FROM (s.zones t JOIN (SELECT id AS k FROM s.zones) y"
    " LEFT JOIN (SELECT id AS m, name AS n FROM s.zones WHERE name = 'zz') w ON w.m = y.k"
    " ON y.k = t.id) AS g WHERE g.n IS NOT NULL)": [],
}  # fmt: skip
# One with none beside it.
_INNER = {
    f"id IN (SELECT t.id FROM s.zones z, {_PAIR} JOIN s.zones w ON w.id = t.id"
    " WHERE z.id = t.id AND y.name = 'b')": [2, 5],
    f"id IN (SELECT t.id FROM {_NONE}, {_PAIR})": [],
    f"id IN (SELECT t.id FROM s.zones z CROSS JOIN {_PAIR} WHERE y.name = 'b')": [2, 5],
    "id IN (SELECT q.id FROM (s.trips q JOIN s.zones y JOIN s.zones w ON w.id = y.id"
    " AND w.name = 'a' ON y.id = q.id) UNION ALL SELECT 3)": [1, 3],
}  # fmt: skip
# One whose group reads the row around, which a rule may not (test_join_group_names).
_AROUND = {
    "NOT EXISTS (SELECT 1 FROM s.zones z JOIN (s.zones a JOIN s.zones b ON b.id = a.id"
    " AND trips.id = 2) ON z.id = a.id)": [1, 3, 5],
}  # fmt: skip
# ClickHouse takes no ``a JOIN b JOIN c ON .. ON ..``.
_UNREAD = [rule for rule in (*_BESIDE_OUTER, *_INNER) if "s.trips q" in rule or "w.m = y.k" in rule]


@pytest.mark.parametrize("rule", [*_BESIDE_OUTER, *_INNER])
async def test_a_rule_keeps_what_postgres_reads_of_it(monkeypatch, pg, clickhouse, rule):
    kept = [(i,) for i in {**_BESIDE_OUTER, **_INNER}[rule]]
    assert pg(f"{_READ} WHERE {rule}") == kept
    read = _reads(await source._physical(monkeypatch, _READ, rule), pg, clickhouse)
    assert read["postgres"] == read["duckdb"] == kept
    assert read["clickhouse"] == ("unread" if rule in _UNREAD else kept)


_KEYED = "(s.trips t JOIN (SELECT id AS k, name FROM s.zones) y ON y.k = t.id)"


@pytest.mark.parametrize(
    ("given", "on_clickhouse"),
    [
        (f"(SELECT id + 1 AS id FROM s.zones) z, {_KEYED} JOIN s.zones w USING (id)", "unread"),
        # ``part`` is of what stands before the comma, so the NATURAL JOIN is by ``fare`` alone
        (
            f"(SELECT 1 AS part) z, {_KEYED} NATURAL JOIN (SELECT id AS part, fare FROM s.trips) w",
            "refused",
        ),
        (
            f"(SELECT 1 AS part) z, {_KEYED} AS t NATURAL JOIN"
            " (SELECT id AS part, fare FROM s.trips) w, (SELECT 'n' AS name) y",
            "refused",
        ),
        (
            f"{_KEYED}, (SELECT 1 AS one) z NATURAL JOIN (SELECT 1 AS one, id AS k FROM s.zones) w",
            "refused",
        ),
    ],
)
def test_a_join_by_shared_names_after_a_comma(pg, clickhouse, given, on_clickhouse):
    sql = f"SELECT t.id, y.name FROM {given}"
    read = _reads(_view(sql), pg, clickhouse)
    assert read["postgres"] == read["duckdb"] == pg(sql) != []
    assert read["clickhouse"] == on_clickhouse


@pytest.mark.parametrize(
    "selected",
    [
        "g.id, g.name FROM (a LEFT JOIN b ON b.k = a.id) AS g",
        "g.id, g.name, c.id FROM (a LEFT JOIN b ON b.k = a.id) AS g JOIN c ON c.id = g.id",
        "g.id, c.id FROM (a JOIN b ON b.k = a.id) AS g LEFT JOIN c ON c.id = g.id AND c.id > 1",
        "count(*) FROM c LEFT JOIN (a JOIN b ON b.k = a.id) AS g ON g.id = c.id",
        "count(*) FROM (a LEFT JOIN b ON b.k = a.id)",
        "sum(g.k) FROM (a RIGHT JOIN b ON b.k = a.id CROSS JOIN (SELECT id AS m FROM c) x) AS g",
        "count(g.m) FROM (a FULL JOIN b ON b.k = a.id CROSS JOIN (SELECT id AS m FROM c) x) AS g",
        "g.id, c.id FROM a NATURAL JOIN c, (a x JOIN b ON b.k = x.id) AS g",
        "count(*) FROM (SELECT id FROM c WHERE id > 99) AS n, (a JOIN b ON b.k = a.id) AS g"
        " RIGHT JOIN c ON c.id = g.id",
        "sum(c.id) FROM (a JOIN b ON b.k = a.id) AS g RIGHT JOIN c ON c.id = g.id"
        " CROSS JOIN (SELECT id AS m FROM c) AS x",
        "count(*) FROM (SELECT id FROM c WHERE id > 99) AS n, (a JOIN b ON b.k = a.id) AS g"
        " FULL JOIN c ON c.id = g.id",
        "sum(c.id) FROM (a JOIN b ON b.k = a.id) AS g FULL JOIN c ON c.id = g.id"
        " CROSS JOIN (SELECT id AS m FROM c) AS x",
    ],
)
async def test_a_group_beside_an_outer_join_reads_the_same_on_each_engine(
    monkeypatch, pg, clickhouse, selected
):
    sql = (
        "WITH a AS (SELECT id FROM s.trips), b AS (SELECT id AS k, name FROM s.zones),"
        f" c AS (SELECT id FROM s.zones) SELECT {selected}"
    )
    for physical in (_view(sql), await source._physical(monkeypatch, sql)):
        read = _reads(physical, pg, clickhouse)
        assert read["postgres"] == read["duckdb"] == read["clickhouse"] == pg(sql) != []


async def test_a_statement_and_a_write_read_what_postgres_reads(monkeypatch, pg, clickhouse):
    named = "WITH a AS (SELECT id FROM s.trips), b AS (SELECT id AS k, name FROM s.zones)"
    sql = (
        f"{named} SELECT count(*) FROM {_NONE}, (a JOIN b ON b.k = a.id)"
        " RIGHT JOIN s.zones w ON w.id = a.id"
    )
    assert pg(sql) == [(0,)]
    read = _reads(await source._physical(monkeypatch, sql), pg, clickhouse)
    assert read == {"postgres": [(0,)], "duckdb": [(0,)], "clickhouse": [(0,)]}
    for rule, kept in {**_BESIDE_OUTER, **_INNER, **_AROUND}.items():
        write = source._written(_view(f"DELETE FROM s.trips WHERE {rule}"), "duckdb")
        assert _duckdb(write, _READ) == [(i,) for i, _ in _TRIPS if i not in kept], rule


# --- a statement a code source answers itself ------------------------------------------------ #


@pytest.fixture
def code_source():
    """The rows a code source's statement answers, on the process's DuckDB, its bounds set once."""
    from provisa.codesource.worker import duckdb_bounds
    from provisa.core.org_files import data_dir

    residual.configure(**duckdb_bounds(), spill_dir=str(data_dir() / "code-spill"))

    def answer(physical: exp.Expr) -> list[tuple]:
        held = {
            "trips": pa.table({"id": [i for i, _ in _TRIPS], "fare": [f for _, f in _TRIPS]}),
            "zones": pa.table({"id": [i for i, _ in _ZONES], "name": [n for _, n in _ZONES]}),
            "kinds": pa.table({"zone_id": [i for i, _ in _KINDS], "kind": [k for _, k in _KINDS]}),
        }
        read = {t.name for t in physical.find_all(exp.Table)}
        rows = {name: table for name, table in held.items() if name in read}
        answered = residual.answer_reads(physical, rows, residual.Interrupt()).read_all()
        return _sorted(row.values() for row in answered.to_pylist())

    return answer


@pytest.mark.parametrize(
    "query",
    [
        "SELECT g.id FROM (s.zones z JOIN s.kinds k ON k.zone_id = z.id AND k.kind = 'b') AS g",
        "SELECT z.id FROM (s.zones z JOIN s.kinds k ON k.zone_id = z.id AND k.kind = 'b')",
        "SELECT z.id FROM s.trips z JOIN s.zones w JOIN s.kinds k ON k.zone_id = w.id"
        " AND k.kind = 'b' ON z.id = w.id",
        # a table read twice in one group
        "SELECT g.zone_id FROM (s.kinds k JOIN (s.zones a JOIN s.zones b ON b.id = a.id"
        " AND b.name = 'b') ON a.id = k.zone_id) AS g",
    ],
)
async def test_a_code_sources_statement_reads_what_postgres_reads(
    monkeypatch, pg, code_source, query
):
    assert code_source(_view(query)) == pg(query) == [(2,), (5,)]
    rule = f"id IN ({query})"
    kept = code_source(await source._physical(monkeypatch, _READ, rule))
    assert kept == pg(f"{_READ} WHERE {rule}") == [(2,), (5,)]


@pytest.mark.parametrize("where", ["", " WHERE name = 'b'"])
@pytest.mark.parametrize("alias", ["", " AS g"])
@pytest.mark.parametrize(("table", "column"), [("trips", "fare"), ("zones", "name")])
def test_a_code_sources_function_is_given_no_limit_for_a_table_joined_in_a_group(
    table, column, alias, where
):
    group = "(s.trips t JOIN s.zones y ON y.id = t.id AND y.name = 'b')"
    selected = "g.name, g.fare" if alias else "name, fare"
    sql = f"SELECT {selected} FROM {group}{alias}{where} LIMIT 1"
    given = residual.read_context(sqlglot.parse_one(sql, read="postgres"), table, ["id", column])
    assert given == {"filters": [], "order_by": [], "limit": None, "columns": ["id", column]}


# --- a relation put in a table's place ------------------------------------------------------- #


@pytest.mark.parametrize(
    "relation",
    ["(VALUES (1), (2)) AS e(id)", "LATERAL (SELECT x.id) AS e"],
)
def test_a_relation_that_takes_no_joins_keeps_those_of_the_table(relation):
    given = sqlglot.parse_one(f"SELECT 1 FROM {relation}", read="postgres").args["from_"].this
    tree = sqlglot.parse_one(
        "SELECT g.name FROM (SELECT 2 AS id) x, (s.other e JOIN s.zones y ON y.id = e.id) AS g",
        read="postgres",
    )
    put_in_place(next(t for t in tree.find_all(exp.Table) if t.name == "other"), given)
    names = [("a",), ("b",)] if "VALUES" in relation else [("b",)]
    assert _duckdb(tree.sql(dialect="duckdb")) == names
    groups_flattened(tree)
    assert _duckdb(tree.sql(dialect="duckdb")) == names


def test_the_rows_of_a_text_search_call_keep_the_joins_of_its_group(pg):
    sql = "SELECT count(*) FROM (ts_parse('default', 'a b') j JOIN s.zones y ON false) AS g"
    assert _duckdb(source._written(_view(sql), "duckdb")) == pg(sql) == [(0,)]


# --- generated queries ----------------------------------------------------------------------- #


class _Queries:
    """Queries over the tables, each with at least one parenthesised join group in its FROM."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)

    def query(self) -> tuple[str, str, str]:
        """A FROM, a column of it and a WHERE or nothing."""
        while True:
            self.names = self.groups = 0
            depth = self.random.choice([1, 1, 2])
            text, columns = self._joined(depth, self.random.choice([0, 1, 1, 2]))
            if self.random.random() < 0.6:
                more, others = self._joined(1, self.random.choice([0, 1]))
                text, columns = f"{text}, {more}", columns + others
            ids = [f"{table}.id" for table, name in columns if name == "id"]
            if self.groups and ids:
                break
        where = ""
        if self.random.random() < 0.5:
            table, name = self.random.choice(columns)
            tests = [f"{table}.{name} IS NOT NULL", self._test(f"{table}.{name}")]
            where = f" WHERE {self.random.choice(tests)}"
        return text, self.random.choice(ids), where

    def _test(self, column: str) -> str:
        name = column.split(".")[1]
        return column + {"id": " > 1", "fare": " > 5", "name": " = 'b'"}[name]

    def _name(self) -> str:
        self.names += 1
        return f"q{self.names}"

    def _table(self):
        name, pick = self._name(), self.random.random()
        if pick < 0.45:
            return f"s.trips {name}", [(name, "id"), (name, "fare")]
        read = "s.zones" if pick < 0.92 else "(SELECT id, name FROM s.zones WHERE id > 1)"
        return f"{read} {name}", [(name, "id"), (name, "name")]

    def _on(self, left, right) -> str:
        def ids(columns):
            return [t for t, name in columns if name == "id"]

        if not ids(left) or not ids(right):
            return "true"
        on = f"{self.random.choice(ids(left))}.id = {self.random.choice(ids(right))}.id"
        if self.random.random() < 0.45:
            on += " AND " + self._test(".".join(self.random.choice(left + right)))
        return on

    def _item(self, depth: int):
        if depth <= 0 or self.random.random() < 0.4:
            return self._table()
        text, columns = self._joined(depth - 1, self.random.choice([1, 1, 2]))
        self.groups += 1
        if self.random.random() < 0.2:
            once = [n for n, count in Counter(n for _, n in columns).items() if count == 1]
            if once:
                name = self._name()
                return f"({text}) AS {name}", [(name, n) for n in once]
        return f"({text})", columns

    def _joined(self, depth: int, count: int):
        text, columns = self._item(depth)
        for _ in range(count):
            item, more = self._item(depth)
            pick = self.random.random()
            if pick < 0.1:
                side = self.random.choice(["LEFT", "LEFT", "RIGHT", "FULL"])
                text += f" {side} JOIN {item} ON {self._on(columns, more)}"
            elif pick < 0.22:
                text += f" CROSS JOIN {item}"
            elif pick < 0.35:
                last, also = self._table()
                text += f" JOIN {item} JOIN {last} ON {self._on(more, also)}"
                more = more + also
                text += f" ON {self._on(columns, more)}"
            else:
                text += f" JOIN {item} ON {self._on(columns, more)}"
            columns = columns + more
        return text, columns


_COUNT = 40
_SEEDS = {"view": 5, "rule": 129}


@pytest.mark.parametrize("read_in", _SEEDS)
async def test_generated_groups_read_what_postgres_reads(monkeypatch, pg, clickhouse, read_in):
    queries, answered = _Queries(_SEEDS[read_in]), Counter()
    for number in range(_COUNT):
        given, column, where = queries.query()
        sql = f"SELECT {column} FROM {given}{where}"
        if read_in == "rule":
            also = f"{where} AND" if where else " WHERE"
            rule = [
                f"id IN ({sql})",
                f"id NOT IN ({sql}{' AND' if where else ' WHERE'} {column} IS NOT NULL)",
                f"EXISTS (SELECT 1 FROM {given}{also} {column} = trips.id)",
            ][number % 3]
            sql = f"{_READ} WHERE {rule}"
            physical = await source._physical(monkeypatch, _READ, rule)
        else:
            physical = _view(sql)
        reference = pg(sql)
        for engine, read in _reads(physical, pg, clickhouse).items():
            if engine == "clickhouse" and read in ("refused", "unread"):
                continue
            assert read == reference, f"{engine}: {sql}"
            answered[engine] += 1
    assert answered["postgres"] == answered["duckdb"] == _COUNT
    assert answered["clickhouse"] >= 5
