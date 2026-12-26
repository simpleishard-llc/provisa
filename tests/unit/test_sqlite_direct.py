# Copyright (c) 2026 Kenneth Stott
# Canary: b2f4c1d8-96e7-4a03-8d5b-1e7c30a9f264
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SQLite file asked directly answers as the DuckDB engine that attaches it does (REQ-1660), and
what it would answer otherwise is the engine's (transpiler/sqlite_direct.py)."""

# Requirements: REQ-1660, REQ-2404

from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import duckdb
import pytest
import sqlglot

from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.core import source_indexes
from provisa.core.source_indexes import SourceIndexes
from provisa.pgwire import _pipeline
from provisa.transpiler import sqlite_direct
from provisa.transpiler.bind_style import NAMED
from provisa.transpiler.duckdb_keywords import DUCKDB_KEYWORDS
from provisa.transpiler.router import Route, RouteDecision
from provisa.transpiler.sqlite_direct import DeclaredTable
from provisa.transpiler.transpile import lowered_statement, transpile, transpile_to_duckdb
from tests import city_rows
from tests.bound_statements import handed
from tests.nested_forms import QUERIES, answer, city, compiled
from tests.sql_text import entry_statement
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401

#: The routing itself, which the ``pipeline`` fixture stands in for.
_ROUTE = _pipeline._optimize_and_route

ORDERS_LISTS = sqlite3.sqlite_version_info >= (3, 44)

_SEED = """
CREATE TABLE pets (id INTEGER PRIMARY KEY, name TEXT, kind VARCHAR(20), price REAL,
    fee DECIMAL(10,2), tame BOOLEAN, loose, raw BLOB, born DATE, "Odd Name" TEXT);
INSERT INTO pets VALUES (1, 'Ün"it\\', 'cat', 0.1, 7, 1, 7, x'00ff41', '2024-01-02', 'a');
INSERT INTO pets VALUES (2, NULL, 'dog', 1e20, 1.5, 0, 'seven', NULL, NULL, NULL);
INSERT INTO pets VALUES (3, '', 'cat', -2, NULL, NULL, 1.5, x'', '1999-12-31', 'b');
INSERT INTO pets VALUES (4, 'x', NULL, NULL, -0.05, 1, NULL, x'41', NULL, 'c');
CREATE TABLE visits (id INTEGER PRIMARY KEY, pet_id INTEGER, note TEXT);
INSERT INTO visits VALUES (1, 1, 'a'), (2, 1, 'b"'), (3, 3, NULL);
CREATE TABLE notes (id INTEGER, said TEXT COLLATE NOCASE);
CREATE VIEW cats AS SELECT id, name FROM pets WHERE kind = 'cat';
CREATE VIEW broken AS SELECT * FROM gone;
CREATE TABLE wrong (id INTEGER, n INTEGER, r REAL, t TEXT, d NUMERIC);
INSERT INTO wrong VALUES (1, 'word', 'word', x'41', 'word'), (2, 1, 1, 'fine', 1);
"""


@pytest.fixture(scope="module")
def file(tmp_path_factory):
    path = tmp_path_factory.mktemp("sqlite") / "pets.sqlite"
    con = sqlite3.connect(path)
    con.executescript(_SEED)
    con.close()
    return path


def _driver(path) -> SQLAlchemyDriver:
    driver = SQLAlchemyDriver("sqlite")
    asyncio.run(driver.connect("", 0, str(path), "", ""))
    return driver


@pytest.fixture(scope="module")
def declared(file):
    driver = _driver(file)
    try:
        yield asyncio.run(driver.fetch_declared())
    finally:
        asyncio.run(driver.close())


@pytest.fixture(scope="module")
def engine(file):
    with duckdb.connect() as con:
        con.execute(f"ATTACH '{file}' AS s (TYPE sqlite)")
        con.execute("USE s")
        yield con


def _direct(file, declared, sql: str):
    tree = sqlite_direct.mark_declared(sqlglot.parse_one(sql, read="postgres"), declared)
    with sqlite3.connect(file) as con:
        cur = con.execute(transpile(tree, "sqlite", generated=True))
        return [d[0] for d in cur.description], cur.fetchall()


def _on_engine(engine, sql: str):
    cur = engine.execute(transpile_to_duckdb(sql, generated=True))
    return [d[0] for d in cur.description], cur.fetchall()


#: Statements the file answers, each in a total order.
DIRECT = {
    "each column it reads": 'SELECT id, name, kind, price, fee, tame, "Odd Name" FROM pets ORDER BY id',
    "an untyped column and a blob": "SELECT p.id, p.loose, p.raw AS bytes FROM pets AS p ORDER BY p.id",
    "a filter": "SELECT id FROM pets WHERE kind = 'cat' AND (price > 0 OR fee IS NULL) ORDER BY id",
    "a list of values": "SELECT id FROM pets WHERE id IN (1, 2) AND NOT kind <> 'cat'",
    "a flag": "SELECT id FROM pets WHERE tame = TRUE ORDER BY id",
    "the order of nulls": "SELECT id, price FROM pets ORDER BY price DESC NULLS LAST, id LIMIT 3",
    "nulls first": "SELECT name FROM pets ORDER BY name ASC NULLS FIRST LIMIT 2 OFFSET 1",
    "PostgreSQL's own order of nulls": "SELECT id, kind FROM pets ORDER BY kind DESC, id",
    "an aggregate": "SELECT COUNT(*) AS c, COUNT(name) AS n, MIN(fee) AS f, MAX(kind) AS k FROM pets",
    "a count of distinct values": "SELECT COUNT(DISTINCT kind) AS c FROM pets",
    "groups": "SELECT kind, COUNT(*) AS c FROM pets GROUP BY kind ORDER BY c DESC, kind",
    "distinct rows": "SELECT DISTINCT fee FROM pets ORDER BY fee",
    "a join": "SELECT p.id, v.note FROM pets p LEFT JOIN visits v ON v.pet_id = p.id ORDER BY p.id, v.id",
    "an EXISTS": "SELECT id FROM pets p WHERE EXISTS (SELECT 1 AS one FROM visits v WHERE v.pet_id = p.id) ORDER BY id",
    "a common table expression": "WITH c AS (SELECT id, fee FROM pets) SELECT id, fee FROM c ORDER BY id",
    "a mask": "SELECT id, '***' AS name, CAST('x' AS TEXT) AS kind, CAST(NULL AS DOUBLE PRECISION) AS price, CAST(NULL AS INT) AS fee FROM pets ORDER BY id",
    "aggregates of no name": 'SELECT COUNT(*), COUNT(p.fee), COUNT(DISTINCT p.kind), MAX("Odd Name"), MIN(kind) FROM pets AS p',
    "a mask of some rows": "SELECT id, CASE WHEN id = 1 THEN name ELSE 'x' END AS name FROM pets ORDER BY id",
    "a row limit around it": 'SELECT * FROM (SELECT p.id AS id, "p"."loose" FROM (SELECT q.id AS id, q.loose AS loose FROM pets AS q) AS p ORDER BY "id" DESC LIMIT 3) AS c LIMIT 2',
    "a filter that may be unknown": "SELECT id FROM pets AS p WHERE COALESCE(EXISTS(SELECT 1 AS one FROM visits AS v WHERE v.pet_id = p.id), FALSE) ORDER BY id",
    "a view": "SELECT id FROM cats ORDER BY id",
}


@pytest.mark.parametrize("name", DIRECT)
def test_the_file_answers_as_the_engine_does(file, declared, engine, name):
    sql = DIRECT[name]
    assert sqlite_direct.engine_keeps(sqlglot.parse_one(sql, read="postgres"), declared) is None
    got = _direct(file, declared, sql)
    assert got == _on_engine(engine, sql)
    assert [[type(v) for v in row] for row in got[1]] == [
        [type(v) for v in row] for row in _on_engine(engine, sql)[1]
    ]


def test_a_limited_read_walks_the_index_it_is_ordered_by(file, declared):
    sql = 'SELECT "id" FROM (SELECT "s"."id" AS "id" FROM pets AS "s") AS "p" ORDER BY "id" LIMIT 2'
    tree = sqlite_direct.mark_declared(sqlglot.parse_one(sql, read="postgres"), declared)
    with sqlite3.connect(file) as con:
        plan = con.execute("EXPLAIN QUERY PLAN " + transpile(tree, "sqlite", generated=True))
        assert "TEMP B-TREE" not in str(plan.fetchall())


#: Statements the engine keeps, each with a part of the reason.
KEPT = {
    "SELECT born FROM pets": "the declared type of pets.born",
    "SELECT id FROM pets WHERE born > '2024-01-01'": "the declared type of pets.born",
    "SELECT id FROM pets WHERE loose = 7": "a value that is untyped",
    "SELECT DISTINCT loose FROM pets": "untyped",
    "SELECT id FROM pets ORDER BY loose": "untyped",
    "SELECT id FROM pets WHERE name = id": "text with a number",
    "SELECT id FROM pets WHERE name LIKE 'x%'": "Like",
    "SELECT AVG(price) AS a FROM pets": "avg()",
    "SELECT UPPER(name) AS u FROM pets": "upper()",
    "SELECT id + 1 AS n FROM pets": "Add",
    "SELECT price > 1 AS dear FROM pets": "GT",
    "SELECT CAST(name AS INTEGER) AS n FROM pets": "a cast",
    "SELECT id FROM notes": "a collation",
    "SELECT id FROM broken": "what its file declares of broken",
    "SELECT id FROM nowhere": "what its file declares of nowhere",
    "SELECT rowid FROM pets": "column rowid",
    "SELECT * FROM pets": "a star",
    "SELECT COALESCE(name, 'x') FROM pets": "an expression of no name",
    "SELECT id, 1.5 AS half FROM pets": "no type of its own",
    "SELECT id FROM pets WHERE id IN (SELECT loose FROM pets)": "an IN of values",
    "SELECT q.id FROM (SELECT * FROM pets) q WHERE q.loose = 1": "untyped",
    "SELECT id FROM pets UNION ALL SELECT id FROM visits": "a UNION",
    "SELECT id FROM pets FULL JOIN visits USING (id)": "JOIN",
    "SELECT JSON_OBJECT('p': price) AS j FROM pets": "a number with a fraction",
    "SELECT JSON_OBJECT('l': loose) AS j FROM pets": "an untyped column",
}


@pytest.mark.parametrize("sql", KEPT)
def test_the_engine_keeps_what_the_file_would_answer_otherwise(declared, sql):
    why = sqlite_direct.engine_keeps(sqlglot.parse_one(sql, read="postgres"), declared)
    assert why is not None and KEPT[sql] in why, why


def _state_with(declared):
    return SimpleNamespace(
        source_indexes=SourceIndexes(declared=declared),
        source_types={"pets-file": "sqlite", "orders-pg": "postgresql"},
        kafka_table_physical={},
        tables=[],
    )


def test_a_remote_file_is_not_read_as_a_local_one(file, declared):
    """REQ-1997: what a remote file declares is never read, so its reads stay the engine's."""
    local, remote = _driver(file), _driver(file)
    remote._shown = "s3://bucket/pets.sqlite"
    try:
        assert local.reads_local_file and not remote.reads_local_file
        read = asyncio.run(
            source_indexes._read_declared(
                SimpleNamespace(source_pools=SimpleNamespace(has=lambda _: True)),
                SimpleNamespace(source_types={"local": "sqlite", "remote": "sqlite"}),
                {"local": local, "remote": remote},
            )
        )
        assert read == ({"local": declared}, {"local"})
    finally:
        asyncio.run(local.close())
        asyncio.run(remote.close())


def test_a_file_whose_declarations_are_not_read_is_the_engines(declared):
    tree = sqlglot.parse_one("SELECT id FROM pets", read="postgres")

    def why_kept(state):
        told = source_indexes.declared_of(state, "pets-file")
        return _pipeline.file_keeps(tree, state, "pets-file", told)

    assert why_kept(_state_with({"pets-file": declared})) is None
    why = why_kept(_state_with({}))
    assert why == "what the file of 'pets-file' declares is not read on this node"


def test_only_a_file_is_judged_by_what_it_declares():
    state = _state_with({})
    assert _pipeline.answered_by_file({"pets-file"}, state)
    assert not _pipeline.answered_by_file({"orders-pg"}, state)
    assert not _pipeline.answered_by_file(set(), state)


def test_a_column_registered_as_another_class_is_compared_by_the_engine(declared):
    """A date kept as text: an engine reads a bound date's value, SQLite its text."""
    told = sqlite_direct.as_registered(
        declared, {"visits": {"note": sqlglot.exp.DataType.build("timestamp")}}
    )

    def why(sql: str) -> str | None:
        return sqlite_direct.engine_keeps(sqlglot.parse_one(sql, read="postgres"), told)

    assert why("SELECT note FROM visits ORDER BY note, id") is None
    assert "registered otherwise" in str(why("SELECT id FROM visits WHERE note = $1"))


def test_a_statement_types_only_the_tables_it_reads(declared, monkeypatch):
    """Every column of the source was typed, and classed, for each new statement: of 300 tables,
    63 ms of it (run 51768850611)."""
    from provisa.federation import typed_transpile

    column = SimpleNamespace(column_name="note", data_type="timestamp")
    names = ["pets", "visits", *(f"other{n}" for n in range(20))]
    state = _state_with({"pets-file": declared})
    state.tables = [
        {"id": n, "source_id": "pets-file", "schema_name": "default", "table_name": name}
        for n, name in enumerate(names)
    ]
    state.schema_build_cache = {"column_types": {n: [column] for n in range(len(names))}}
    typed = []
    registered = typed_transpile._registered_columns

    def counted(state, table):
        typed.append(table["table_name"])
        return registered(state, table)

    monkeypatch.setattr(typed_transpile, "_registered_columns", counted)
    told = source_indexes.declared_of(state, "pets-file")

    def why(sql: str) -> str | None:
        tree = sqlglot.parse_one(sql, read="postgres")
        return _pipeline.file_keeps(tree, state, "pets-file", told)

    assert "registered otherwise" in str(why("SELECT id FROM Visits AS v WHERE v.note = $1"))
    assert typed == ["visits"]
    typed.clear()
    within = "SELECT id FROM pets WHERE id IN (SELECT id FROM visits WHERE note = $1)"
    assert "registered otherwise" in str(why(within))
    assert typed == ["pets", "visits"]


def test_a_columns_class_is_told_from_its_type_without_making_others(monkeypatch):
    kinds = list(sqlglot.exp.DataType.Type)
    types = [sqlglot.exp.DataType(this=kind) for kind in kinds]
    text, number = sqlglot.exp.DataType.TEXT_TYPES, sqlglot.exp.DataType.NUMERIC_TYPES
    want = [
        "text"
        if t.is_type(*text)
        else "number"
        if t.is_type(*number, sqlglot.exp.DataType.Type.BOOLEAN)
        else None
        for t in types
    ]

    def made(*_args, **_kwargs):
        raise AssertionError("a type was made to compare one with")

    monkeypatch.setattr(sqlglot.exp.DataType, "build", made)
    assert [sqlite_direct._registered_class(t) for t in types] == want


@pytest.mark.parametrize("column", ["n", "r", "t", "d"])
def test_a_value_its_declared_type_does_not_hold_is_refused_as_the_engine_refuses_it(
    file, declared, engine, column
):
    # The engine reads the whole table to answer one row, and refuses that too.
    assert len(_direct(file, declared, f"SELECT {column} FROM wrong WHERE id = 2")[1]) == 1
    wrong = f"SELECT {column} FROM wrong"
    with pytest.raises(duckdb.Error):
        _on_engine(engine, wrong)
    with pytest.raises(sqlite3.OperationalError, match=f"column {column} is not"):
        _direct(file, declared, wrong)


# -- nested reads: a list is a list of objects ------------------------------------------------------


@pytest.fixture(scope="module")
def town(tmp_path_factory):
    path = tmp_path_factory.mktemp("city") / "city.sqlite"
    rows = city()
    with sqlite3.connect(path) as con:
        for table, columns in city_rows.TABLES.items():
            con.execute(f"CREATE TABLE {table} ({', '.join(f'{c} INTEGER' for c in columns)})")
            con.executemany(
                f"INSERT INTO {table} VALUES ({', '.join('?' for _ in columns)})", rows[table]
            )
    driver = _driver(path)
    told = asyncio.run(driver.fetch_declared())
    asyncio.run(driver.close())
    con = sqlite3.connect(path)
    engine = duckdb.connect()
    engine.execute(f"ATTACH '{path}' AS f (TYPE sqlite)")
    engine.execute("CREATE SCHEMA city")
    for table in city_rows.TABLES:
        engine.execute(f"CREATE VIEW city.{table} AS SELECT * FROM f.{table}")

    def read(tree, params):
        if not tree.find(sqlglot.exp.JSONArrayAgg):
            # The flat rows the nested read is held to, by the engine.
            return engine.execute(city_rows.on_duckdb(tree), params).fetchall()
        assert sqlite_direct.engine_keeps(tree, told) is None
        sqlite_direct.mark_declared(tree, told)
        sent = lowered_statement(tree, "sqlite", generated=True).bound(NAMED, params)
        return con.execute(*sent.args(NAMED)).fetchall()

    yield read
    con.close()
    engine.close()


NESTED = {
    "a list": "trips { id fare }",
    "a list with a to-one": "trips { id driver { id grade } }",
    "a list in a list": "trips { id stops { place } zone { id signs { colour } } }",
}


def _in_any_order(value):
    if isinstance(value, dict):
        return {name: _in_any_order(held) for name, held in value.items()}
    if isinstance(value, list):
        return sorted((_in_any_order(held) for held in value), key=repr)
    return value


@pytest.mark.parametrize("name", NESTED)
def test_a_nested_list_is_objects(town, name):
    query = f"{{ zones(order_by: [{{id: asc}}]) {{ id kind {NESTED[name]} }} }}"
    nested = answer(town, query, flat=False)
    assert all(isinstance(trip, dict) for zone in nested for trip in zone["trips"])
    assert any(zone["trips"] == [] for zone in nested) and any(zone["trips"] for zone in nested)
    assert _in_any_order(nested) == _in_any_order(answer(town, query, flat=True))


@pytest.mark.parametrize("name", QUERIES)
def test_an_ordered_list_is_the_file_s_where_its_sqlite_orders_one(town, name):
    query = f"{{ zones(order_by: [{{id: asc}}]) {{ id kind {QUERIES[name]} }} }}"
    if ORDERS_LISTS or "order_by" not in QUERIES[name]:
        assert answer(town, query, flat=False) == answer(town, query, flat=True)
        return
    told = {
        t: sqlite_direct.DeclaredTable(dict.fromkeys(columns, sqlite_direct.INTEGER))
        for t, columns in city_rows.TABLES.items()
    }
    why = sqlite_direct.engine_keeps(compiled(query)[1], told)
    assert why is not None and "an ordered list" in why


def test_the_words_held_are_the_engine_s_own():
    with duckdb.connect() as con:
        words = con.execute("SELECT keyword_name FROM duckdb_keywords()").fetchall()
    assert DUCKDB_KEYWORDS == {word for (word,) in words}


def test_text_that_reads_as_json_stays_text(file, declared):
    """Only what the statement built is read as JSON again."""
    with sqlite3.connect(file) as con:
        con.execute("INSERT INTO visits VALUES (9, 4, '[1]')")
    sql = (
        "SELECT q.j FROM (SELECT v.pet_id, JSON_AGG(JSON_OBJECT('note': v.note)) AS j "
        "FROM visits v GROUP BY v.pet_id) q WHERE q.pet_id = 4"
    )
    assert json.loads(_direct(file, declared, sql)[1][0][0]) == [{"note": "[1]"}]


# -- what the file declares changes while a statement is answered -----------------------------------


@pytest.fixture
def of_a_file(two, monkeypatch):  # noqa: F811
    """``sales.orders`` kept in a SQLite file, routed for real. ``during``: what the file is read
    to declare once the next statement is routed, before it is written for the file."""
    state = two.state
    state.source_types = {**state.source_types, "pg": "sqlite"}
    state.source_dialects = {**state.source_dialects, "pg": "sqlite"}
    state.source_dsns = {}
    state.schema_build_cache = {"column_types": {}}
    state.source_pools = handed(SimpleNamespace(source_ids={"pg"}, has=lambda sid: sid == "pg"))
    state.kafka_table_physical = {}
    during: list[str | None] = []
    decided: list[RouteDecision] = []
    turns = iter(range(1, 100))

    def declare(kind: str | None) -> None:
        """Its ``id`` of that kind, or, for None, a file that can no longer be read."""
        tables = {"orders": DeclaredTable({"id": kind, "region": "text", "note": "text"})}
        state.source_indexes = SourceIndexes(
            declared={} if kind is None else {"pg": tables}, turns={"pg": next(turns)}
        )

    async def route(*args, **kwargs):
        routed = await _ROUTE(*args, **kwargs)
        decided.append(routed[1])
        if during:
            declare(during.pop())
        return routed

    two.mod._optimize_and_route.side_effect = route

    async def planned(path: str, sql: str):
        if path == "raw":
            return await two.mod._govern_and_route(sql, "analyst")
        return await two.mod._govern_and_route_compiled(
            entry_statement(sql), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
        )

    declare("integer")
    return SimpleNamespace(state=state, during=during, decided=decided, planned=planned)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["raw", "compiled"])
@pytest.mark.parametrize("now", ["untyped", None])
async def test_a_file_that_declares_otherwise_mid_request_answers_as_it_was_routed(
    of_a_file, path, now
):
    """REQ-1660: what the file declares is read once per statement. The next one reads it anew."""
    sql = "SELECT id FROM sales.orders WHERE id = 1"

    of_a_file.during.append(now)
    changed = await of_a_file.planned(path, sql)
    assert changed.route == Route.DIRECT, changed.route_reason
    assert "column id is not integer" in changed.sql

    of_a_file.state.schema_version += 1  # as the change itself does (source_indexes._put_from)
    with pytest.raises(AttributeError, match="engine"):  # the state has no engine to run it
        await of_a_file.planned(path, sql)
    assert of_a_file.decided[-1].route == Route.ENGINE


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["raw", "compiled"])
async def test_a_statement_written_by_what_a_file_declared_is_not_kept_for_what_it_declares_now(
    of_a_file, path
):
    sql = "SELECT id FROM sales.orders"

    of_a_file.during.append("text")
    changed = await of_a_file.planned(path, sql)
    of_a_file.state.schema_version += 1
    after = await of_a_file.planned(path, sql)
    assert changed.route == after.route == Route.DIRECT, after.route_reason
    assert "column id is not integer" in changed.sql
    assert "column id is not text" in after.sql
