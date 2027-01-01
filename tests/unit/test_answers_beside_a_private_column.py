# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0c7a18-4d3b-4f86-a2c9-91b7e6d05f3c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement whose FROM item goes by the name of a private column, or of the table that has one,
is answered as PostgreSQL answers it, and tells nothing of the private values (REQ-039). Each runs on
two databases that differ in those values alone, and must answer the same on both."""

# Requirements: REQ-039, REQ-603

from __future__ import annotations

from collections.abc import Callable, Iterator
import uuid

import duckdb
import psycopg
import pytest
import sqlglot

from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.view_expand import VIEW_MARK
from provisa.pgwire import _pipeline
from provisa.transpiler import transpile as T
from tests.embedded_pg import PASSWORD, ROLE
from tests.unit.test_statement_items_of_several_columns import (  # noqa: F401
    _governed,
    _title_hidden,
    masked,
)

pytestmark = pytest.mark.unit

_TABLES = """
CREATE SCHEMA s;
CREATE TABLE s.people(id INT, pay VARCHAR, ssn VARCHAR);
INSERT INTO s.people VALUES (1, '{private}-pay', '{private}-ssn');
CREATE TABLE s.acct(id INT, held_by VARCHAR);
INSERT INTO s.acct VALUES (7, '{private}-pay');
CREATE TABLE s.dept(id INT, title VARCHAR, region VARCHAR, addr VARCHAR);
INSERT INTO s.dept VALUES (1, '{private}-title', 'east', 'here');
"""
_PRIVATE = ("aaa", "bbb")

Runs = Callable[[str], list[tuple]]


def _same_on_both(run: list[Runs]) -> Runs:
    def rows(sql: str) -> list[tuple]:
        one, other = (r(sql) for r in run)
        assert one == other, sql
        return one

    return rows


@pytest.fixture(scope="module")
def duckdbs() -> Iterator[Runs]:
    cons = [duckdb.connect() for _ in _PRIVATE]
    for con, private in zip(cons, _PRIVATE):
        con.execute(_TABLES.format(private=private))
    yield _same_on_both([lambda sql, c=c: c.execute(sql).fetchall() for c in cons])
    for con in cons:
        con.close()


@pytest.fixture(scope="module")
def postgreses(embedded_postgres) -> Iterator[Runs]:
    at = f"host=127.0.0.1 port={embedded_postgres.port} user={ROLE} password={PASSWORD}"
    cons = []
    for private in _PRIVATE:
        name = f"beside_{private}_{uuid.uuid4().hex[:8]}"
        with psycopg.connect(f"{at} dbname=postgres", autocommit=True) as admin:
            admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        con = psycopg.connect(f"{at} dbname={name}", autocommit=True)
        con.execute(_TABLES.format(private=private))  # pyright: ignore[reportArgumentType]
        cons.append(con)
    yield _same_on_both([lambda sql, c=c: c.execute(sql).fetchall() for c in cons])
    for con in cons:
        con.close()


@pytest.fixture(params=["duckdb", "postgres"])
def engine(request) -> tuple[str, Runs]:
    """Its dialect, and what runs a statement on both of its databases."""
    kind = request.param
    return kind, request.getfixturevalue("duckdbs" if kind == "duckdb" else "postgreses")


async def _read(engine: tuple[str, Runs], sql: str) -> list[tuple]:
    """The rows of a client's statement, by the pipeline every SQL client shares."""
    kind, run = engine
    governed = await _pipeline.govern_statement(sql, "analyst")
    tree = lowered_to_physical(governed.tree.copy(), governed.ctx)
    if kind == "duckdb":
        tree = T.duckdb_lowered(tree, generated=False)
    return run(T.written(tree, kind))


def _viewed(engine: tuple[str, Runs], body: str) -> list[tuple]:
    """The rows of a view whose body reads ``s.dept``, to a reader its ``title`` is hidden from."""
    kind, run = engine
    governed = _governed(f'SELECT * FROM ({body}) AS "{VIEW_MARK}v"', _title_hidden())
    return run(
        sqlglot.transpile(governed, read="postgres", write="duckdb")[0]
        if kind == "duckdb"
        else governed
    )


def _is_the_row(found: object) -> bool:
    """Whether ``found`` is the text of the outer table's row as it is served."""
    return "1" in str(found) and str(found).count("***") == 2 and "own" not in str(found)


_FROM = " FROM s.people {c} JOIN s.acct a ON {c}.pay = a.held_by"
_JOINED = _FROM.replace("{c}", "c")
_ROW = "the row"

#: A value read by the name of the outer table ``c``, and what it is.
_VALUES = {
    "NATURAL RIGHT": (
        "SELECT CAST(c AS text) FROM (SELECT 'no' AS c) z NATURAL RIGHT JOIN (SELECT 'own' AS c) w",
        "own",
    ),
    "NATURAL FULL": (
        "SELECT CAST(c AS text) FROM (SELECT 'own' AS c) z NATURAL FULL JOIN (SELECT 'own' AS c) w",
        "own",
    ),
    "NATURAL RIGHT of an unnest": (
        "SELECT CAST(c AS text) FROM (SELECT unnest(ARRAY['no']) AS c) z "
        "NATURAL RIGHT JOIN (SELECT 'own' AS c) w",
        "own",
    ),
    "NATURAL RIGHT of two": (
        "SELECT CAST(c AS text) FROM (SELECT unnest(ARRAY['no']) AS c) z "
        "NATURAL RIGHT JOIN (SELECT unnest(ARRAY['own']) AS c) w",
        "own",
    ),
    "LATERAL in a nested join": (
        "SELECT q.x FROM unnest(ARRAY['own']) AS c, (SELECT 'y' AS k) y1 JOIN ((SELECT 'y' AS k) "
        "y2 JOIN LATERAL (SELECT CAST(c AS text) AS x) q ON true) USING (k)",
        "own",
    ),
    "LATERAL in a join nested twice": (
        "SELECT q.x FROM (SELECT 'own' AS c) z JOIN ((SELECT 1 AS k) y2 JOIN ((SELECT 1 AS k) y3 "
        "JOIN LATERAL (SELECT CAST(c AS text) AS x) q ON true) ON true) ON true",
        "own",
    ),
    "a subquery in a nested join": (
        "SELECT q.x FROM (SELECT 'own' AS c) z JOIN ((SELECT 1 AS k) y2 "
        "JOIN (SELECT CAST(c AS text) AS x) q ON true) ON true",
        _ROW,
    ),
    "a condition in a nested join": (
        "SELECT w.x FROM (SELECT 'own' AS c) z CROSS JOIN ((SELECT 1 AS k) y "
        "JOIN (SELECT 'own' AS x) w ON CAST(c AS text) LIKE '%***%')",
        "own",
    ),
    "a condition past a comma": (
        "SELECT w.x FROM (SELECT 'no' AS c) z, (SELECT 1 AS k) y "
        "JOIN (SELECT 'own' AS x) w ON CAST(c AS text) LIKE '%***%'",
        "own",
    ),
    "a nested join's item": (
        "SELECT CAST(c AS text) FROM (SELECT 1 AS k) z CROSS JOIN ((SELECT 1 AS d) y "
        "JOIN (SELECT unnest(ARRAY['own']) AS c) w ON true)",
        "own",
    ),
    "a renamed unnest": (
        "SELECT CAST(c AS text) FROM (SELECT unnest(ARRAY['own']) AS c, 2 AS p) z(q)",
        _ROW,
    ),
    "a renamed unnest before a star": (
        "SELECT CAST(c AS text) FROM (SELECT unnest(ARRAY['own']) AS c, * "
        "FROM (SELECT 3 AS d) y) z(q)",
        _ROW,
    ),
    "a CTE's renamed unnest": (
        "WITH z(q) AS (SELECT unnest(ARRAY['own']) AS c, 2 AS p) SELECT CAST(c AS text) FROM z",
        _ROW,
    ),
    "a CTE's unnest renamed where it is read": (
        "WITH z AS (SELECT unnest(ARRAY['own']) AS c, 2 AS p) SELECT CAST(c AS text) FROM z y(q)",
        _ROW,
    ),
    "an unnest past the list": (
        "SELECT CAST(c AS text) FROM (SELECT 1 AS p, unnest(ARRAY['own']) AS c) z(q)",
        "own",
    ),
    "an item past a renamed unnest": (
        "SELECT CAST(c AS text) FROM (SELECT unnest(ARRAY['no']) AS p, 'own' AS c) z(q)",
        "own",
    ),
    "a column of another letter case": (
        "SELECT CAST(c AS text) FROM (SELECT 'own' AS \"C\") z",
        _ROW,
    ),
    "an unnest of another letter case": (
        "SELECT CAST(c AS text) FROM (SELECT unnest(ARRAY['own']) AS \"C\") z",
        _ROW,
    ),
    "a function of several columns": (
        "SELECT CAST(c AS text) FROM unnest(ARRAY['own']) WITH ORDINALITY AS c",
        "own",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("read", _VALUES)
async def test_a_value_read_by_the_outer_table_s_name(engine, masked, read):  # noqa: F811
    query, value = _VALUES[read]
    ((found,),) = await _read(engine, f"SELECT ({query}) AS x{_JOINED}")
    assert _is_the_row(found) if value == _ROW else found == value, found


@pytest.mark.asyncio
async def test_no_row_is_chosen_by_a_column_of_another_letter_case(engine, masked):  # noqa: F811
    where = " WHERE 'k' IN (SELECT CAST(c AS text) FROM (SELECT 'own' AS \"C\") z)"
    assert await _read(engine, f"SELECT a.id{_JOINED}{where}") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "SELECT CAST(\"C\" AS text) FROM (SELECT 'own' AS c) z",
        'SELECT CAST("C" AS text) FROM generate_series(1, 1) AS c',
    ],
)
async def test_a_quoted_table_s_row_beside_a_column_in_lower_case(engine, masked, query):  # noqa: F811
    ((found,),) = await _read(engine, f"SELECT ({query}) AS x{_FROM.replace('{c}', '"C"')}")
    assert _is_the_row(found), found


@pytest.mark.asyncio
async def test_a_row_beside_a_governed_column_of_another_letter_case(engine, masked):  # noqa: F811
    sql = 'SELECT (SELECT CAST("ID" AS text) FROM s.people b) AS x'
    ((found,),) = await _read(engine, sql + _FROM.replace("{c}", '"ID"'))
    assert _is_the_row(found), found


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "beside", ["", ', (SELECT \'y\' AS "PAY") y1 JOIN (SELECT \'y\' AS "PAY") y2 USING ("PAY")']
)
async def test_a_table_called_as_its_own_column_in_another_letter_case(engine, masked, beside):  # noqa: F811
    """Its row has the columns the statement reads by no other name."""
    on = "(SELECT 1 AS p) z JOIN (SELECT 1 AS p1) w ON CAST(\"PAY\" AS text) LIKE '%***%***%'"
    where = f" WHERE EXISTS (SELECT 1 FROM {on}{beside})"
    assert await _read(engine, "SELECT a.id" + _FROM.replace("{c}", '"PAY"') + where) == [(7,)]


_JOINED_LATER = (
    "(SELECT 1 AS o) w JOIN (SELECT 1 AS o1) w1 ON (SELECT CAST({read} AS text)) LIKE '%aaa%' "
    "{side} JOIN (SELECT 1 AS o, 'y' AS {name}) w2 ON true"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("side", ["", "LEFT", "FULL"])
@pytest.mark.parametrize("join", ["{j}", "(SELECT 1 AS p) z, ({j})"])
@pytest.mark.parametrize("table, read", [('"C"', "c"), ("c", '"C"')])
async def test_a_condition_reads_no_item_joined_after_it(engine, masked, table, read, join, side):  # noqa: F811
    """Nor does it leave the name to an engine that finds the table in another letter case."""
    given = join.format(j=_JOINED_LATER.format(read=read, side=side, name="c"))
    with pytest.raises((duckdb.BinderException, psycopg.errors.UndefinedColumn)):
        await _read(engine, f"SELECT (SELECT 1 FROM {given}) AS x{_FROM.replace('{c}', table)}")


@pytest.mark.asyncio
@pytest.mark.parametrize("table, read", [('"C"', "c"), ("c", '"C"')])
async def test_no_row_is_read_by_its_table_s_name_in_another_letter_case(
    engine,
    masked,  # noqa: F811
    table,
    read,
):
    with pytest.raises((duckdb.BinderException, psycopg.errors.UndefinedColumn)):
        await _read(engine, f"SELECT CAST({read} AS text) AS x{_FROM.replace('{c}', table)}")


# --- a view's body, by the name of a column hidden from its reader -----------------------------------

_LATER = "(SELECT 'y' AS title) y1 JOIN (SELECT 'y' AS title) y2 USING (title)"
_ON_BOTH = {
    "NATURAL RIGHT": (
        "SELECT title FROM (SELECT 'no' AS title) z NATURAL RIGHT JOIN (SELECT 'own' AS title) w",
        "own",
    ),
    "NATURAL FULL": (
        "SELECT title FROM (SELECT 'own' AS title) z NATURAL FULL JOIN (SELECT 'own' AS title) w",
        "own",
    ),
    "LATERAL in a nested join": (
        "SELECT q.x FROM (SELECT 'own' AS title) z JOIN ((SELECT 1 AS k) y2 "
        "JOIN LATERAL (SELECT title AS x) q ON true) ON true",
        "own",
    ),
    "a renamed unnest": (
        "SELECT title FROM (SELECT unnest(ARRAY['own']) AS title, 2 AS p) z(q)",
        None,
    ),
    "a column of another letter case": (
        "SELECT max(title) FROM (SELECT 'own' AS \"TITLE\") z",
        None,
    ),
    "a listed column of another letter case": (
        "SELECT max(title) FROM (VALUES ('own')) z(\"TITLE\")",
        None,
    ),
    "an order by a column of another letter case": (
        "SELECT v.n FROM (VALUES (1), (2)) v(n), (VALUES ('own')) z(\"TITLE\") "
        "ORDER BY (SELECT length(title)) * v.n LIMIT 1",
        1,
    ),
    "a series": ("SELECT max(title) FROM generate_series(1, 2) AS title", 2),
    "a numbered series": (
        "SELECT max(title) FROM generate_series(1, 2) WITH ORDINALITY AS title",
        2,
    ),
    "a numbered series, by its other column too": (
        "SELECT max(title) FROM generate_series(1, 2) WITH ORDINALITY AS title "
        "WHERE title.ordinality < 2 AND title < 5",
        1,
    ),
    "a numbered series, starred": (
        "SELECT q.title FROM (SELECT * FROM generate_series(2, 2) WITH ORDINALITY AS title "
        "WHERE title = 2) q",
        2,
    ),
    "an unnest, starred by its name": (
        "SELECT q.title FROM (SELECT title.* FROM unnest(ARRAY['own']) AS title "
        "WHERE title = 'own') q",
        "own",
    ),
    "a numbered unnest": (
        "SELECT max(title) FROM unnest(ARRAY['a', 'own']) WITH ORDINALITY AS title",
        "own",
    ),
}
_ON_POSTGRES = {
    "object keys": (
        "SELECT title FROM (SELECT 1 AS p) z CROSS JOIN LATERAL jsonb_object_keys('{\"own\": 1}') "
        "AS title",
        "own",
    ),
    "repeat": ("SELECT title FROM repeat('x', 1) AS title", "x"),
    "repeat, before a USING": (
        f"SELECT q.x FROM repeat('x', 1) AS title, LATERAL (SELECT title AS x) q, {_LATER}",
        "x",
    ),
    "repeat, starred": (
        "SELECT q.title FROM (SELECT title.* FROM repeat('x', 1) AS title WHERE title = 'x') q",
        "x",
    ),
    "a function of several types": ("SELECT title FROM upper('x') AS title ORDER BY title", "X"),
    "a function of several types, starred": (
        "SELECT q.title FROM (SELECT * FROM upper('x') AS title WHERE title = 'X') q",
        "X",
    ),
    "a function of several types, starred by its name": (
        "SELECT q.title FROM (SELECT title.* FROM upper('x') AS title WHERE title = 'X') q",
        "X",
    ),
    "a function of several columns": (
        "SELECT CAST(title AS text) FROM json_each('{\"a\": 1}') AS title",
        "(a,1)",
    ),
}
_ON_DUCKDB = {
    "repeat": ("SELECT title FROM repeat('x', 1) AS title", "x"),
    "repeat, starred": (
        "SELECT q.title FROM (SELECT * FROM repeat('x', 1) AS title WHERE title = 'x') q",
        "x",
    ),
    "range": ("SELECT title FROM range(1) AS title", 0),
    "range, before a USING": (
        f"SELECT q.x FROM range(1) AS title, LATERAL (SELECT title AS x) q, {_LATER}",
        0,
    ),
    "range, starred": (
        "SELECT q.title FROM (SELECT * FROM range(3) AS title WHERE title > 1) q",
        2,
    ),
    "a function of several columns": (
        "SELECT title.key FROM json_each('{\"own\": 1}') AS title WHERE title IS NOT NULL",
        "own",
    ),
}


def _in_a_view(engine: tuple[str, Runs], query: str) -> object:
    ((found,),) = _viewed(engine, f"SELECT ({query}) AS a FROM s.dept x")
    return found


@pytest.mark.parametrize("item", _ON_BOTH)
def test_an_item_of_a_hidden_column_s_name(engine, item):
    query, value = _ON_BOTH[item]
    assert _in_a_view(engine, query) == value


@pytest.mark.parametrize("item", _ON_POSTGRES)
def test_a_function_of_a_hidden_column_s_name_on_postgres(postgreses, item):
    query, value = _ON_POSTGRES[item]
    assert _in_a_view(("postgres", postgreses), query) == value


@pytest.mark.parametrize("item", _ON_DUCKDB)
def test_a_function_of_a_hidden_column_s_name_on_duckdb(duckdbs, item):
    query, value = _ON_DUCKDB[item]
    assert _in_a_view(("duckdb", duckdbs), query) == value


_NESTED = "(SELECT 1 AS k) w CROSS JOIN ((SELECT 1 AS k2) y JOIN s.dept x ON true)"


def test_a_column_hidden_from_the_reader_is_not_shown_of_a_nested_join(engine):
    assert _viewed(engine, f"SELECT title, region FROM {_NESTED}") == [(None, "east")]
    # The relation holds no column its reader is not served, so the star has none to show.
    assert _viewed(engine, f"SELECT * FROM {_NESTED}") == [(1, 1, 1, "east", "here")]


@pytest.mark.parametrize(
    "function", ["repeat('x', 1)", "generate_series(1, 1)", "unnest(ARRAY['x'])"]
)
@pytest.mark.parametrize("items", ["s.dept x, {f} AS title", "{f} AS title, s.dept x"])
@pytest.mark.parametrize(
    "select",
    ["SELECT title FROM {i}", "SELECT q.v FROM {i}, LATERAL (SELECT CAST(title AS text) AS v) q"],
)
def test_a_function_beside_the_table_of_the_hidden_column(engine, select, items, function):
    """The name may be the hidden column's, which has no value here."""
    assert _viewed(engine, select.format(i=items.format(f=function))) == [(None,)]


def test_a_table_called_as_its_hidden_column(engine):
    """Its name is the column's, whatever nearer item has one of another letter case."""
    query = "SELECT max(CAST(title AS text)) FROM (SELECT 'own' AS \"TITLE\") z"
    assert _viewed(engine, f"SELECT ({query}) AS a FROM s.dept title") == [(None,)]


@pytest.mark.parametrize("side", ["", "LEFT", "FULL"])
def test_a_view_s_condition_reads_no_item_joined_after_it(engine, side):
    given = _JOINED_LATER.format(read='"TITLE"', side=side, name="title")
    with pytest.raises(PermissionError, match="V003"):
        _viewed(engine, f"SELECT (SELECT 1 FROM (SELECT 1 AS p) z, ({given})) AS a FROM s.dept x")


_BY_A_NEARER_ROW = (
    "(SELECT CAST({read} AS text)) LIKE '%aaa%', "
    "(SELECT 'y' AS {n}) y1 JOIN (SELECT 'y' AS {n}) y2 USING ({n})"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("of", ["(SELECT 1 AS p) {read}", "(SELECT 'own', 2) {read}(q, p)"])
@pytest.mark.parametrize("table, read", [("z", "c"), ('"C"', '"C"')])
async def test_a_condition_reads_a_nearer_item_s_row(engine, masked, of, table, read):  # noqa: F811
    """No relation has a column of the name, and the items that do are joined after the condition."""
    items = f"{of.format(read=read)} JOIN (SELECT 1 AS o) w ON {_BY_A_NEARER_ROW.format(read=read, n='c')}"
    sql = f"SELECT (SELECT w.o FROM {items}) AS x FROM s.people {table}"
    assert await _read(engine, sql) == [(None,)]


def test_a_view_s_condition_reads_a_nearer_item_s_row(engine):
    on = _BY_A_NEARER_ROW.format(read='"TITLE"', n="title")
    query = f"SELECT w.o FROM (SELECT 'own', 2) \"TITLE\"(q, p) JOIN (SELECT 1 AS o) w ON {on}"
    assert _in_a_view(engine, query) is None


@pytest.mark.parametrize("table", ["x", "title"])
@pytest.mark.parametrize("beside", ["(SELECT 1 AS k) z", "(SELECT v.* FROM (SELECT 1 AS k) v) z"])
def test_no_hidden_column_is_read_in_another_letter_case(engine, table, beside):
    """The items that have the name stand after the reference."""
    query = f'SELECT q.x FROM {beside}, LATERAL (SELECT CAST("TITLE" AS text) AS x) q, {_LATER}'
    with pytest.raises(PermissionError, match="V003"):
        _viewed(engine, f"SELECT ({query}) AS a FROM s.dept {table}")


def test_the_table_s_row_is_read_by_its_name_in_a_hidden_column_s_other_letter_case(engine):
    query = f'SELECT q.x FROM (SELECT 1 AS k) z, LATERAL (SELECT CAST("TITLE" AS text) AS x) q, {_LATER}'
    ((found,),) = _viewed(engine, f'SELECT ({query}) AS a FROM s.dept "TITLE"')
    assert "east" in found and "title" not in found


@pytest.mark.parametrize(
    "beside",
    ["(SELECT 1 AS k) z", "(SELECT 'own' AS \"TITLE\") z", '(SELECT \'own\' AS "TITLE") "X"'],
)
def test_a_hidden_column_is_no_value_in_an_argument_past_another_item(engine, beside):
    query = f"SELECT u FROM {beside}, unnest(ARRAY[CAST(title AS text)]) AS u, {_LATER}"
    assert _in_a_view(engine, query) is None


@pytest.mark.parametrize(
    "query, value",
    [
        ('SELECT "TITLE" FROM generate_series(1, 1) AS "TITLE"', 1),
        ('SELECT "TITLE" FROM (SELECT * FROM generate_series(1, 1) AS "TITLE") z', 1),
        (
            'WITH q AS (SELECT * FROM unnest(ARRAY[\'own\']) AS "TITLE") SELECT "TITLE" FROM q z',
            "own",
        ),
        (
            'SELECT q.x FROM unnest(ARRAY[\'own\']) AS "TITLE", LATERAL (SELECT "TITLE" AS x) q, '
            + _LATER,
            "own",
        ),
    ],
)
@pytest.mark.parametrize("table", ["x", "title", '"TITLE"'])
def test_an_item_of_the_name_as_written_is_read(engine, query, value, table):
    """In another letter case than the hidden column's: what an engine finds first is the item."""
    assert _viewed(engine, f"SELECT ({query}) AS a FROM s.dept {table}") == [(value,)]


@pytest.mark.parametrize("item", ["(SELECT 'a' AS \"X\") z", "unnest(ARRAY['a']) AS \"X\""])
def test_a_table_s_row_is_read_twice_beside_its_name_in_another_letter_case(engine, item):
    inner = "(SELECT CAST(x AS text) FROM (SELECT 1 AS p) z2)"
    found = _in_a_view(engine, f"SELECT concat(CAST(x AS text), {inner}) FROM {item}")
    assert isinstance(found, str) and found.count("east") == 2 and "title" not in found
