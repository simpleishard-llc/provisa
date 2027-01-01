# Copyright (c) 2026 Kenneth Stott
# Canary: 48a7d57e-5e11-476f-9ce0-2ff2afad139c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view's body whose select lists read no column hidden from the reader gives the reader the rows
its database gives (REQ-039): its other clauses read every column as it is stored, and each name in
it is the column, or the row, the engine reads by it. Each body runs as it is governed and as it is
written, on the same database."""

# Requirements: REQ-039, REQ-603

from __future__ import annotations

from collections.abc import Callable, Iterator
from types import SimpleNamespace
import uuid

import duckdb
import psycopg
import pytest
import sqlglot

import provisa.api.app as app_mod
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.view_expand import VIEW_MARK
from provisa.pgwire import _pipeline
from provisa.transpiler import transpile as T
from tests.embedded_pg import PASSWORD, ROLE
from tests.unit.test_cte_shadows_table import _col, _meta, _table
from tests.unit.test_statement_items_of_several_columns import (
    _governed,
    _joined_by,
    _title_hidden,
)

pytestmark = pytest.mark.unit

_TABLES = """
CREATE SCHEMA s;
CREATE TABLE s.people(id INT, pay VARCHAR, ssn VARCHAR);
INSERT INTO s.people VALUES (1, 'low', 'one-aaa'), (2, 'high', 'two-bbb');
CREATE TABLE s.dept(id INT, title VARCHAR, region VARCHAR, addr VARCHAR);
INSERT INTO s.dept VALUES (1, 'head-aaa', 'east', 'here'), (2, 'head-bbb', 'west', 'there');
"""

Run = Callable[[str], list[tuple]]


@pytest.fixture(scope="module")
def on_duckdb() -> Iterator[Run]:
    con = duckdb.connect()
    con.execute(_TABLES)
    yield lambda sql: con.execute(sql).fetchall()
    con.close()


@pytest.fixture(scope="module")
def on_postgres(embedded_postgres) -> Iterator[Run]:
    at = f"host=127.0.0.1 port={embedded_postgres.port} user={ROLE} password={PASSWORD}"
    name = f"as_stored_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(f"{at} dbname=postgres", autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
    with psycopg.connect(f"{at} dbname={name}", autocommit=True) as con:
        con.execute(_TABLES)  # pyright: ignore[reportArgumentType]
        yield lambda sql: con.execute(sql).fetchall()  # pyright: ignore[reportArgumentType]


@pytest.fixture(params=["duckdb", "postgres"])
def engine(request) -> tuple[str, Run]:
    """Its dialect, and what runs a statement on it."""
    return request.param, request.getfixturevalue(f"on_{request.param}")


def _run(engine: tuple[str, Run], sql: str) -> list[tuple]:
    kind, run = engine
    return run(sqlglot.transpile(sql, read="postgres", write=kind)[0])


def _view(body: str) -> str:
    return f'SELECT * FROM ({body}) AS "{VIEW_MARK}v"'


def _is_as_stored(engine: tuple[str, Run], body: str) -> list[tuple]:
    """The rows of a view of ``body`` to a reader ``title`` of ``s.dept`` is hidden from, which are
    those ``body`` gives on its database."""
    rows = _run(engine, _governed(_view(body), _title_hidden()))
    assert sorted(rows) == sorted(_run(engine, body))
    return rows


# --- a filter on what a function gives of a hidden column --------------------------------------------

_WORDS = "unnest(string_to_array(title, '-')) AS u"
_LISTED = f"SELECT 1 FROM {_WORDS} JOIN (VALUES ('aaa')) k(title) ON k.title = u"
_FILTERS = {
    "EXISTS": (f"SELECT x.id FROM s.dept x WHERE EXISTS ({_LISTED})", [(1,)]),
    "NOT EXISTS": (f"SELECT x.id FROM s.dept x WHERE NOT EXISTS ({_LISTED})", [(2,)]),
    "IN": (
        f"SELECT x.id FROM s.dept x WHERE 'aaa' IN "
        f"(SELECT u FROM {_WORDS} CROSS JOIN (SELECT 'q' AS title) k)",
        [(1,)],
    ),
    "a CTE's column": (
        "WITH k(title) AS (SELECT 'aaa') SELECT x.id FROM s.dept x "
        f"WHERE EXISTS (SELECT 1 FROM {_WORDS} JOIN k ON k.title = u)",
        [(1,)],
    ),
    "ON": (
        "SELECT x.id FROM s.dept x JOIN (SELECT 1 AS one) o "
        f"ON (SELECT count(*) FROM {_WORDS}, (SELECT 'aaa' AS title) k WHERE k.title = u) = 1",
        [(1,)],
    ),
    "HAVING": (
        "SELECT title AS region FROM (SELECT 'a' AS title) t GROUP BY title "
        f"HAVING EXISTS (SELECT 1 FROM s.dept x WHERE EXISTS ({_LISTED}))",
        [("a",)],
    ),
    "a filter in a select list": (
        "SELECT x.id, (SELECT max(region) FROM (SELECT 'yes' AS region) y "
        f"WHERE EXISTS ({_LISTED})) AS a FROM s.dept x",
        [(1, "yes"), (2, None)],
    ),
    "ORDER BY": (
        f"SELECT x.id FROM s.dept x ORDER BY (SELECT max(u) FROM {_WORDS}, "
        "(SELECT 1 AS title) k WHERE u <> 'head') DESC LIMIT 1",
        [(2,)],
    ),
}


@pytest.mark.parametrize("clause", _FILTERS)
def test_a_filter_reads_a_hidden_column_through_a_function(engine, clause):
    body, rows = _FILTERS[clause]
    assert sorted(_is_as_stored(engine, body), key=str) == rows


_WORD = f"(SELECT max(u) FROM {_WORDS}, (SELECT 'q' AS title) k)"
_SHOWN = f"SELECT x.id, {_WORD} AS a FROM s.dept x"


def test_what_a_function_gives_of_a_hidden_column_is_not_shown(engine):
    rows = _run(engine, _governed(_view(_SHOWN), _title_hidden()))
    assert sorted(rows) == [(1, None), (2, None)]


@pytest.mark.parametrize(
    "read",
    [
        "SELECT 1 AS found WHERE EXISTS (SELECT 1 FROM ({v}) v WHERE v.a LIKE '%head%')",
        "SELECT 1 AS found FROM (SELECT 1 AS o) o JOIN (SELECT 2 AS p) p "
        "ON EXISTS (SELECT 1 FROM ({v}) v WHERE v.a LIKE '%head%')",
    ],
)
def test_nor_does_a_reader_s_own_filter_tell_it(engine, read):
    """The view stands in a condition of the statement that reads it, not of its own body."""
    assert _run(engine, _governed(read.replace("{v}", _view(_SHOWN)), _title_hidden())) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("negated, rows", [("", [(1, "low")]), ("NOT ", [(2, "high")])])
async def test_a_registered_view_withholds_the_rows_its_filter_does(
    engine, monkeypatch, negated, rows
):
    _joined_by("ssn", monkeypatch, hidden=("ssn",))
    state = app_mod.state
    monkeypatch.setitem(state.masking_rules, (1, "analyst"), {})
    monkeypatch.setitem(state.contexts["analyst"].tables, "v", _meta(3, "v", "v"))
    state.tables = [*state.tables, _table(3, "v", [_col("id"), _col("pay", "varchar")])]
    listed = _LISTED.replace("title", "ssn")
    state.view_sql_map = {
        "s.v": f"SELECT x.id, x.pay FROM s.people x WHERE {negated}EXISTS ({listed})"
    }
    state.mv_registry = SimpleNamespace(get=lambda _key: None)
    state.role_build_inputs = {"withdrawn_tables": []}
    kind, run = engine
    governed = await _pipeline.govern_statement("SELECT id, pay FROM s.v", "analyst")
    tree = lowered_to_physical(governed.tree.copy(), governed.ctx)
    if kind == "duckdb":
        tree = T.duckdb_lowered(tree, generated=False)
    assert run(T.written(tree, kind)) == rows


def _of_any_type(engine: tuple[str, Run], function: str) -> None:
    size = f"(SELECT length({function}(title)::text))"
    ordered = (
        "SELECT (SELECT v.n FROM (VALUES (1), (2)) v(n), (SELECT 'own' AS \"TITLE\") z "
        f"ORDER BY {size} * v.n, 1 LIMIT 1) AS a FROM s.dept title"
    )
    assert _is_as_stored(engine, ordered) == [(1,), (1,)]
    shown = f"SELECT x.id, {function}((title))::text AS a FROM s.dept x"
    rows = _run(engine, _governed(_view(shown), _title_hidden()))
    assert sorted(rows) == [(1, None), (2, None)]


def test_a_function_of_any_type_takes_a_hidden_column_as_no_value(engine):
    _of_any_type(engine, "to_json")


def test_so_does_the_one_postgres_alone_has(on_postgres):
    _of_any_type(("postgres", on_postgres), "to_jsonb")


# --- a function that names its column itself ---------------------------------------------------------

_GIVEN = """('["q"]')"""
_OWN_COLUMN = [
    f"SELECT x.id, t.value AS a FROM s.dept x, {name}{_GIVEN} AS t"
    for name in (
        "json_array_elements",
        "json_array_elements_text",
        "jsonb_array_elements",
        "jsonb_array_elements_text",
    )
] + [
    f"SELECT x.id, t.value AS a, t.ordinality AS n FROM s.dept x, jsonb_array_elements_text{_GIVEN} "
    "WITH ORDINALITY AS t",
    f"SELECT x.id, max(t.value) AS a FROM s.dept x, jsonb_array_elements_text{_GIVEN} AS t GROUP BY x.id",
    "SELECT x.id FROM s.dept x WHERE EXISTS "
    f"(SELECT 1 FROM jsonb_array_elements_text{_GIVEN} AS t WHERE t.value = 'q')",
    f"SELECT x.id, t.value AS a FROM s.dept x CROSS JOIN LATERAL json_array_elements_text{_GIVEN} AS t",
    "SELECT x.id, (SELECT value.value FROM (SELECT 1 AS k) z, LATERAL (SELECT value.value) w) AS a "
    f"FROM s.dept x, jsonb_array_elements_text{_GIVEN} AS value",
    "SELECT x.id, t.relid FROM s.dept x, pg_partition_ancestors('s.dept'::regclass) AS t",
]


@pytest.mark.parametrize("body", _OWN_COLUMN)
def test_a_function_s_own_column_is_read_by_its_name(on_postgres, body):
    _is_as_stored(("postgres", on_postgres), body)


@pytest.mark.parametrize(
    "given, wanted, rows",
    [
        ("""'["q"]'""", "head-aaa", [(1,)]),
        ("to_jsonb(string_to_array(title, '-'))", "aaa", []),
    ],
)
def test_its_alias_is_the_name_of_no_column_of_it(on_postgres, given, wanted, rows):
    """A column of the alias's name is another relation's, the hidden one here."""
    items = f"jsonb_array_elements_text({given}) AS title"
    body = (
        f"SELECT x.id FROM s.dept x WHERE EXISTS (SELECT 1 FROM {items} WHERE title = '{wanted}')"
    )
    assert _is_as_stored(("postgres", on_postgres), body) == rows


def test_nor_is_that_column_shown_by_it(on_postgres):
    body = (
        f"SELECT (SELECT title FROM jsonb_array_elements_text{_GIVEN} AS title) AS a FROM s.dept x"
    )
    governed = _governed(_view(body), _title_hidden())
    assert on_postgres(governed) == [(None,), (None,)]


# --- a quoted name is one letter case ----------------------------------------------------------------

_Y = "(SELECT 'y' AS title)"
_IN_ANOTHER_CASE = {
    "an item beside the column": f'FROM (SELECT 1 AS p) "TITLE", {_Y} y1',
    "a LATERAL": (
        f'FROM (SELECT 1 AS p) "TITLE", {_Y} y1, LATERAL (SELECT CAST("TITLE" AS text) AS v) q'
    ),
    "a USING": "FROM (SELECT 1 AS p) \"TITLE\" JOIN (SELECT 1 AS p, 'y' AS title) y1 USING (p)",
}


@pytest.mark.parametrize("items", _IN_ANOTHER_CASE)
@pytest.mark.parametrize("table", ["x", '"TITLE"'])
def test_an_item_is_read_by_its_name_past_a_column_of_another_case(engine, items, table):
    given = _IN_ANOTHER_CASE[items]
    read = "q.v" if "LATERAL" in given else 'CAST("TITLE" AS text)'
    _is_as_stored(engine, f"SELECT (SELECT {read} {given}) AS a FROM s.dept {table}")


def test_an_item_is_read_by_its_name_past_two_columns_of_another_case(on_postgres):
    given = f'FROM (SELECT 1 AS p) "TITLE", {_Y} y1, {_Y} y2'
    body = f'SELECT (SELECT CAST("TITLE" AS text) {given}) AS a FROM s.dept x'
    assert _is_as_stored(("postgres", on_postgres), body) == [("(1)",), ("(1)",)]


def test_an_item_is_read_by_its_name_past_one_that_may_lack_the_column(on_duckdb):
    """DuckDB, which finds no column in the nearer item, would read the hidden one."""
    item = "(SELECT unnest(struct_pack(k := 1)) AS title) y1"
    body = f'SELECT (SELECT CAST("TITLE" AS text) FROM {item}) AS a FROM s.dept x, (SELECT 1 AS p) "TITLE"'
    rows = _run(("duckdb", on_duckdb), _governed(_view(body), _title_hidden()))
    assert rows == [("{'p': 1}",), ("{'p': 1}",)]


def test_a_table_s_row_is_read_twice_in_a_filter_by_its_name_in_the_other_case(engine):
    read = 'CAST("TITLE" AS text)'
    given = f"(SELECT 'own' AS title) z WHERE {read} <> 'q' AND {read} <> 'z'"
    assert _is_as_stored(engine, f'SELECT (SELECT 1 FROM {given}) AS a FROM s.dept "TITLE"') == [
        (1,),
        (1,),
    ]
