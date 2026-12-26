# Copyright (c) 2026 Kenneth Stott
# Canary: 0c1d7b8e-5f2a-4b36-9e41-d7a6c3f09b58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DuckDB and SQLite page a list's parents before they build the JSON of its children (REQ-2404):
the grouped read of a nested field takes the keys of the parents that a filter or a limit left, as
it does on PostgreSQL. Each read is compiled, governed for a role and lowered as the product lowers
it, and answers what the statement that read the whole child table answers, and what PostgreSQL
does."""

# Requirements: REQ-2404, REQ-2405, REQ-005, REQ-041

from __future__ import annotations

import importlib
import json
import sqlite3
import uuid

import duckdb
import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp
from graphql import parse, validate

from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.stage2 import GovernanceContext, governed_tree
from provisa.executor import json_encoders as je
from provisa.executor.drivers import postgresql as pgd
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.bind_style import NAMED
from provisa.transpiler.transpile import lowered_statement, transpile
from tests import city_rows
from tests.nested_forms import city

pytestmark = pytest.mark.unit

transpiling = importlib.import_module("provisa.transpiler.transpile")

CITY = city(3000)
# Trips of no zone, zones of no key, and two parents of one key: neither may gain, lose or share
# out a child.
CITY["trips"] += [(5001, None, 3, 1), (5002, None, None, None)]
CITY["zones"] += [(None, 1, 1), (None, 2, 0), (7, 9, 9), (7, 8, 8)]
_IDS = {name: i for i, name in enumerate(city_rows.TABLES, 1)}


def _role(name: str) -> GovernanceContext:
    """``open`` reads every row; ``ruled`` reads some of the parents and some of the children, and
    zones' kinds masked; ``masked`` reads the children's own key as another number;
    ``three`` is answered three rows of any list, ``unlimited`` every row."""
    gov = GovernanceContext()
    gov.table_map = {
        n: i for table, i in _IDS.items() for n in (table, f"city.{table}", f"public.{table}")
    }
    gov.all_columns = {
        _IDS[t]: [(c, "integer") for c in columns] for t, columns in city_rows.TABLES.items()
    }
    if name != "unlimited":
        gov.limit_ceiling = 3 if name == "three" else 10_000
    if name == "ruled":
        gov.rls_rules = {_IDS["trips"]: "fare >= 1", _IDS["zones"]: "id <> 5"}
        mask = MaskingRule(mask_type=MaskType.constant, value=None)
        gov.masking_rules = {(_IDS["zones"], "kind"): (mask, "integer")}
    if name == "masked":
        mask = MaskingRule(mask_type=MaskType.constant, value=7)
        gov.masking_rules = {(_IDS["trips"], "zone_id"): (mask, "integer")}
    return gov


ROLES = ["open", "ruled", "masked"]


def _governed(query: str, role: str) -> tuple:
    schema, ctx = city_rows.schema_and_context()
    document = parse(query)
    refused = validate(schema, document)
    assert not refused, refused
    (root,) = compile_query(document, ctx)
    tree = make_semantic_sql(root.statement_tree.copy(), ctx)
    return root, governed_tree(tree, _role(role), params=root.params)


@pytest.fixture(scope="module")
def duck():
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA city")
        for name, columns in city_rows.TABLES.items():
            con.execute(f"CREATE TABLE city.{name} ({', '.join(f'{c} INTEGER' for c in columns)})")
            con.executemany(
                f"INSERT INTO city.{name} VALUES ({', '.join('?' for _ in columns)})", CITY[name]
            )
        yield con


@pytest.fixture(scope="module")
def lite():
    con = sqlite3.connect(":memory:")
    for name, columns in city_rows.TABLES.items():
        con.execute(f"CREATE TABLE {name} ({', '.join(f'{c} INTEGER' for c in columns)})")
        con.executemany(
            f"INSERT INTO {name} VALUES ({', '.join('?' for _ in columns)})", CITY[name]
        )
    yield con
    con.close()


@pytest.fixture(scope="module")
def postgres(embedded_postgres):
    name = f"nested_pages_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        with psycopg.connect(embedded_postgres.dsn(), dbname=name, autocommit=True) as con:
            pgd._configure(con)  # its json as the text PostgreSQL wrote
            con.execute("CREATE SCHEMA city")
            for table, columns in city_rows.TABLES.items():
                held = ", ".join(f"{c} integer" for c in columns)
                con.execute(f"CREATE TABLE city.{table} ({held})")  # pyright: ignore[reportArgumentType]
                with con.cursor() as cur:
                    cur.executemany(
                        f"INSERT INTO city.{table} VALUES ({', '.join('%s' for _ in columns)})",  # pyright: ignore[reportArgumentType]
                        CITY[table],
                    )
            yield con
        admin.execute(f"DROP DATABASE {name}")  # pyright: ignore[reportArgumentType]


@pytest.fixture
def whole_table(monkeypatch):
    """The statement as it was: each nested field reads its whole target."""

    def written(write, *args):
        with monkeypatch.context() as patched:
            patched.setattr(transpiling, "of_kept_parents", lambda tree: tree)
            transpiling._duckdb_form.cache_clear()
            sql = write(*args)
        transpiling._duckdb_form.cache_clear()
        return sql

    return written


def _on_postgres(con, tree: exp.Expr, params: list) -> list[tuple]:
    cur = psycopg.RawCursor(con)
    cur.execute(city_rows.unindexed(tree), params)  # pyright: ignore[reportArgumentType]
    return cur.fetchall()


def _answer(root, rows: list[tuple]) -> list[dict]:
    batches = je._encoders().RowBatches([rows], None)
    return json.loads(je.graphql_field(batches, root.columns, root.result_limit, "postgres").body)


def _pages(sql: str) -> list[exp.CTE]:
    """The parents a DuckDB statement reads first."""
    return list(sqlglot.parse_one(sql, read="duckdb").find_all(exp.CTE))


_BY_ID = "order_by: [{id: asc}, {kind: asc}, {area: asc}]"
_TRIPS = "trips(order_by: [{id: asc}]) { id fare }"
#: Reads whose every order is whole, so each has one answer.
PAGED = {
    "a page": f"zones({_BY_ID}, limit: 5) {{ id kind {_TRIPS} }}",
    "a later page": f"zones({_BY_ID}, limit: 5, offset: 3) {{ id kind {_TRIPS} }}",
    "the page of the null keys": f"zones({_BY_ID}, limit: 6, offset: 38) {{ id kind {_TRIPS} }}",
    "a page of none": f"zones({_BY_ID}, limit: 0) {{ id kind {_TRIPS} }}",
    "descending": f"zones(order_by: [{{id: desc}}, {{kind: asc}}], limit: 8) {{ id kind {_TRIPS} }}",
    "two parents of one key": (
        f"zones(where: {{id: {{eq: 7}}}}, {_BY_ID}, limit: 9) {{ id kind area {_TRIPS} }}"
    ),
    "a filter of the parents": f"zones(where: {{area: {{eq: 1}}}}, {_BY_ID}) {{ id kind {_TRIPS} }}",
    "a filter of the children": (
        f"zones({_BY_ID}, limit: 12) {{ id kind"
        " trips(where: {fare: {gt: 2}}, order_by: [{id: asc}]) { id fare } }"
    ),
    "a page of the children": (
        f"zones({_BY_ID}, limit: 12) {{ id kind"
        " trips(order_by: [{id: desc}], limit: 3, offset: 1) { id fare } }"
    ),
    "one child of each value": (
        f"zones({_BY_ID}, limit: 12) {{ id kind"
        " trips(distinct_on: [fare], order_by: [{fare: asc}, {id: desc}]) { id fare } }"
    ),
    "two lists": (
        f"zones({_BY_ID}, limit: 12) {{ id kind {_TRIPS}"
        " signs(order_by: [{colour: desc}]) { colour } }"
    ),
    "a list in a list, and an object in it": (
        f"zones({_BY_ID}, limit: 4) {{ id kind trips(order_by: [{{id: asc}}], limit: 5)"
        " { id driver { id grade } stops(order_by: [{place: desc}]) { place } } }"
    ),
    "an object": "trips(order_by: [{id: asc}], limit: 9) { id fare driver { id grade } }",
}


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("case", list(PAGED))
def test_the_page_is_answered_as_the_whole_table_answered_it(
    duck, postgres, whole_table, case, role
):
    root, tree = _governed(f"{{ {PAGED[case]} }}", role)
    paged, before = city_rows.on_duckdb(tree), whole_table(city_rows.on_duckdb, tree)
    assert _pages(paged) and not _pages(before)
    got = _answer(root, duck.execute(paged, root.params).fetchall())
    assert got == _answer(root, duck.execute(before, root.params).fetchall())
    assert got == _answer(root, _on_postgres(postgres, tree, root.params))
    assert bool(got) == (case != "a page of none")


def _of_no_order(rows: list[dict]) -> list:
    return sorted(
        (
            {k: _of_no_order(v) if isinstance(v, list) else v for k, v in row.items()}
            for row in rows
        ),
        key=lambda row: json.dumps(row, sort_keys=True),
    )


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize(
    "query",
    [
        f"zones({_BY_ID}, limit: 5) {{ id kind trips {{ id fare }} }}",
        f"zones({_BY_ID}, limit: 5, offset: 38) {{ id kind trips {{ id }} signs {{ colour }} }}",
        "zones(where: {area: {eq: 1}}) { id kind trips(where: {fare: {gt: 2}}) { id } }",
        f"zones({_BY_ID}, limit: 5) {{ id trips {{ id driver {{ id grade }} stops {{ place }} }} }}",
    ],
)
def test_a_file_answers_a_page_as_the_engine_does(duck, lite, whole_table, query, role):
    root, tree = _governed(f"{{ {query} }}", role)

    def on_sqlite():
        return lowered_statement(tree.copy(), "sqlite", generated=True)

    def read(statement):
        rows = lite.execute(*statement.bound(NAMED, root.params).args(NAMED)).fetchall()
        return _of_no_order(_answer(root, rows))

    paged = on_sqlite()
    before = whole_table(on_sqlite)
    assert len(list(paged.tree.find_all(exp.CTE))) >= 1
    assert not list(before.tree.find_all(exp.CTE))
    got = read(paged)
    assert got == read(before)
    rows = duck.execute(city_rows.on_duckdb(tree), root.params).fetchall()
    assert got == _of_no_order(_answer(root, rows))


@pytest.mark.parametrize(
    "arguments",
    [
        "limit: 7",
        "order_by: [{area: asc}], limit: 7",
        "order_by: [{area: desc}], limit: 3, offset: 2",
    ],
)
def test_parents_chosen_in_no_whole_order_have_all_their_children(duck, lite, arguments):
    """Which parents a tied order or none chooses is the engine's; each has its own children."""
    root, tree = _governed(f"{{ zones({arguments}) {{ id trips {{ id }} }} }}", "open")
    sent = lowered_statement(tree.copy(), "sqlite", generated=True)
    for rows in (
        duck.execute(city_rows.on_duckdb(tree), root.params).fetchall(),
        lite.execute(*sent.bound(NAMED, root.params).args(NAMED)).fetchall(),
    ):
        got = _answer(root, rows)
        assert len(got) == root.params[0]
        for zone in got:
            assert sorted(t["id"] for t in zone["trips"]) == sorted(
                t[0] for t in CITY["trips"] if t[1] == zone["id"] and zone["id"] is not None
            )


def test_a_role_s_row_limit_is_a_page(duck, whole_table):
    query = "{ zones(order_by: [{id: asc}, {kind: asc}]) { id kind trips(order_by: [{id: asc}]) { id } } }"
    root, tree = _governed(query, "three")
    paged, before = city_rows.on_duckdb(tree), whole_table(city_rows.on_duckdb, tree)
    assert _pages(paged) and not _pages(before)
    got = _answer(root, duck.execute(paged, root.params).fetchall())
    assert got == _answer(root, duck.execute(before, root.params).fetchall())
    assert len(got) == 3 and all(len(zone["trips"]) == 3 for zone in got)


def _operators(operators: list[dict]) -> list[dict]:
    return [o for one in operators for o in (one, *_operators(one.get("children", [])))]


def _rows_made_json(con, sql: str, params: list) -> int:
    """The most rows a projection of the plan wrote as it ran: the children's, where their JSON is."""
    ((_, plan),) = con.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql}", params).fetchall()
    operators = _operators(json.loads(plan)["operator"])
    return max(o["intermediate_rows"] for o in operators if o["type"] == "PROJECTION")


def test_json_is_built_for_the_children_of_the_page_alone(duck, whole_table):
    root, tree = _governed(f"{{ {PAGED['a page']} }}", "open")
    page = {
        z["id"]
        for z in _answer(root, duck.execute(city_rows.on_duckdb(tree), root.params).fetchall())
    }
    children = sum(1 for t in CITY["trips"] if t[1] in page)
    before = whole_table(city_rows.on_duckdb, tree)
    assert _rows_made_json(duck, before, root.params) == len(CITY["trips"])
    assert _rows_made_json(duck, city_rows.on_duckdb(tree), root.params) == children
    assert children < len(CITY["trips"]) / 5


@pytest.mark.parametrize(
    "query",
    [
        # Nothing narrows the parents, for a role of no row limit.
        "{ zones { id trips { id } } }",
        "{ zones(order_by: [{id: asc}]) { id trips { id } } }",
        # The order is of a related object's column, which the parents do not hold.
        "{ trips(order_by: [{driver: {grade: asc}}], limit: 5) { id stops { place } } }",
        # No nested field.
        "{ zones(limit: 5) { id } }",
    ],
)
@pytest.mark.parametrize("dialect", ["duckdb", "sqlite"])
def test_any_other_read_is_written_as_it_was(whole_table, query, dialect):
    _, tree = _governed(query, "unlimited")

    def write():
        return transpile(tree.copy(), dialect, generated=True)

    assert write() == whole_table(write)


@pytest.mark.parametrize(
    "dialect", ["trino", "clickhouse", "bigquery", "mysql", "snowflake", "tsql"]
)
def test_an_engine_that_may_choose_the_parents_twice_reads_them_once(dialect):
    _, tree = _governed(f"{{ {PAGED['a page']} }}", "open")
    sent = sqlglot.parse_one(transpile(tree, dialect, generated=True), read=dialect)
    assert not list(sent.find_all(exp.CTE))
    assert sum(t.name == "zones" for t in sent.find_all(exp.Table)) == 1
