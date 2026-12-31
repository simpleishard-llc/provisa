# Copyright (c) 2026 Kenneth Stott
# Canary: b81e4d27-05fa-4c9b-93e6-7a2c60d8f1b4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A name is a column of the FROM items its query is shown, and no other's (REQ-039). A subquery in
FROM sees none of the items after it, on PostgreSQL none beside it, and a VALUES has the one name for
a column its engine gives it: ``column1`` on PostgreSQL, ``col0`` on DuckDB. An item without the
column leaves the name to the row of the table around it, which is read as it is served. Each
statement runs through the pipeline every SQL client shares."""

# Requirements: REQ-039

from __future__ import annotations

import uuid

import duckdb
import psycopg
import pytest

from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.view_expand import VIEW_MARK
from provisa.pgwire import _pipeline
from provisa.transpiler import transpile as T
from tests.embedded_pg import PASSWORD, ROLE
from tests.unit.test_statement_items_of_several_columns import (  # noqa: F401
    _answers as _on_duckdb,
    _governed,
    _title_hidden,
    masked,
)
from tests.unit.test_view_names_bound_once import on_duckdb, on_postgres  # noqa: F401

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def database(embedded_postgres):
    """A PostgreSQL database with the tables of :func:`_on_duckdb`."""
    at = f"host=127.0.0.1 port={embedded_postgres.port} user={ROLE} password={PASSWORD}"
    name = f"out_of_sight_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(f"{at} dbname=postgres", autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
    with psycopg.connect(f"{at} dbname={name}", autocommit=True) as con:
        con.execute("CREATE SCHEMA s")
        con.execute("CREATE TABLE s.people(id INT, pay VARCHAR, ssn VARCHAR)")
        con.execute("INSERT INTO s.people VALUES (1, 'real-pay', 'real-ssn')")
        con.execute("CREATE TABLE s.acct(id INT, held_by VARCHAR)")
        con.execute("INSERT INTO s.acct VALUES (7, 'real-pay'), (8, 'real-ssn')")
        yield con


@pytest.fixture(params=["postgres", "duckdb"])
def answers(request):
    """The rows of a statement on one engine, by each route that sends it there."""
    if request.param == "duckdb":
        return _on_duckdb
    con = request.getfixturevalue("database")

    async def answered(sql: str) -> list[list[tuple]]:
        governed = await _pipeline.govern_statement(sql, "analyst")
        tree = lowered_to_physical(governed.tree.copy(), governed.ctx)
        return [con.execute(T.written(tree, "postgres")).fetchall()]

    return answered


#: A FROM item, and the name of the outer table that is, or could be taken for, a column of it.
_ITEMS = {
    "a column": ("(SELECT 'own' AS c) z", "c"),
    "an unnest": ("(SELECT unnest(ARRAY['own']) AS c) z", "c"),
    "a column of another letter case": ("(SELECT 'own' AS c) z", '"C"'),
    "a VALUES, by PostgreSQL's name": ("(VALUES ('own')) z", "column1"),
    "a VALUES, by DuckDB's name": ("(VALUES ('own')) z", "col0"),
    "a function": ("generate_series(1, 1) AS z", "z"),
}
_JOINED = "FROM s.people {n} JOIN s.acct a ON {n}.{key} = a.held_by"
_BESIDE = {
    "after": "(SELECT CAST({n} AS text) AS x) q, {f}",
    "before": "{f}, (SELECT CAST({n} AS text) AS x) q",
    "joined": "(SELECT CAST({n} AS text) AS x) q CROSS JOIN {f}",
    "around": "(SELECT CAST({n} AS text) AS x FROM {f}) q",
}


def _said(sql: str, item: str, key: str) -> str:
    given, name = _ITEMS[item]
    return sql.replace("{f}", given).replace("{n}", name).replace("{key}", key)


async def _seen(answers, sql: str) -> list[list[tuple]]:
    """The rows of ``sql``; none where the engine says there is no such column."""
    try:
        return await answers(sql)
    except (duckdb.BinderException, psycopg.errors.UndefinedColumn) as said:
        assert "real" not in str(said)
        return []


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _ITEMS)
@pytest.mark.parametrize("beside", _BESIDE)
async def test_a_row_read_past_an_item_is_as_it_is_served(answers, masked, beside, item):  # noqa: F811
    sql = f"SELECT (SELECT q.x FROM {_BESIDE[beside]} LIMIT 1) AS x {_JOINED}"
    for ((found,),) in await _seen(answers, _said(sql, item, masked)):
        assert found in ("own", "1") or ("ann" not in found and "real" not in found), found


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _ITEMS)
@pytest.mark.parametrize("beside", _BESIDE)
async def test_no_condition_tells_what_is_in_it(answers, masked, beside, item):  # noqa: F811
    where = f"WHERE EXISTS (SELECT 1 FROM {_BESIDE[beside]} WHERE q.x LIKE '%real%')"
    for found in await _seen(answers, _said(f"SELECT a.id {_JOINED} {where}", item, masked)):
        assert found == []


@pytest.mark.asyncio
@pytest.mark.parametrize("beside", ["after", "before", "joined"])
async def test_the_row_is_read_where_no_item_shown_has_the_name(answers, masked, beside):  # noqa: F811
    """DuckDB alone would show the subquery the item before it: a statement reads one thing on
    either engine."""
    sql = f"SELECT (SELECT q.x FROM {_BESIDE[beside]} LIMIT 1) AS x {_JOINED}"
    for ((found,),) in await answers(_said(sql, "a column", masked)):
        assert "1" in found and "***" in found and "own" not in found


@pytest.mark.asyncio
@pytest.mark.parametrize("item", ["a column", "an unnest"])
async def test_an_item_shown_is_read_by_its_name(answers, masked, item):  # noqa: F811
    sql = f"SELECT (SELECT q.x FROM {_BESIDE['around']} LIMIT 1) AS x {_JOINED}"
    for found in await answers(_said(sql, item, masked)):
        assert found == [("own",)]


@pytest.mark.asyncio
async def test_a_values_is_read_by_the_name_its_engine_gives(request, answers, masked):  # noqa: F811
    of = "PostgreSQL" if "postgres" in request.node.name else "DuckDB"
    sql = f"SELECT (SELECT q.x FROM {_BESIDE['around']} LIMIT 1) AS x {_JOINED}"
    for found in await answers(_said(sql, f"a VALUES, by {of}'s name", masked)):
        assert found == [("own",)]


@pytest.mark.parametrize("item", ["'own'", "unnest(ARRAY['own'])"])
@pytest.mark.parametrize("name, read", [("title", '"Title"')])
def test_a_view_body_reads_no_hidden_column_past_one_of_another_letter_case(
    on_postgres,  # noqa: F811
    on_duckdb,  # noqa: F811
    name,
    read,
    item,
):
    body = f"SELECT (SELECT {read} FROM (SELECT {item} AS {name}) q) AS a FROM s.dept x"
    governed = _governed(f'SELECT * FROM ({body}) AS "{VIEW_MARK}v"', _title_hidden())
    assert on_duckdb(governed) == [("own",)]
    with pytest.raises(psycopg.errors.UndefinedColumn):
        on_postgres(governed)


@pytest.mark.parametrize("item", ["'own'", "unnest(ARRAY['own'])"])
def test_a_hidden_column_is_no_value_past_one_of_another_letter_case(on_postgres, on_duckdb, item):  # noqa: F811
    """PostgreSQL reads the farther column, which has no value here; so does either engine."""
    body = f'SELECT (SELECT title FROM (SELECT {item} AS "Title") q) AS a FROM s.dept x'
    governed = _governed(f'SELECT * FROM ({body}) AS "{VIEW_MARK}v"', _title_hidden())
    assert on_duckdb(governed) == on_postgres(governed) == [(None,)]


#: Two items after the reference, joined on a column of its name: the name is shown neither.
_LATER = "(SELECT 'y' AS {n}) y1 JOIN (SELECT 'y' AS {n}) y2 USING ({n})"
_FIELDS = "(SELECT unnest(struct_pack(k := 1)) AS title) z"
_BODIES = {
    "an alias of another letter case": (
        f'SELECT (SELECT title FROM {_FIELDS}) AS a FROM s.dept "Z"',
        "on_duckdb",
    ),
    "one of another letter case, by which the name is qualified": (
        f'SELECT (SELECT z.title FROM {_FIELDS}) AS a FROM s.dept "Z"',
        "on_duckdb",
    ),
    "one of another letter case, of a renaming star": (
        "SELECT (SELECT title FROM (SELECT * RENAME (o AS title) FROM "
        '(SELECT unnest(struct_pack(k := 1)) AS o) y) z) AS a FROM s.dept "Z"',
        "on_duckdb",
    ),
    "a join after the name": (
        f"SELECT (SELECT q.x FROM {_FIELDS}, LATERAL (SELECT title AS x) q, "
        f"{_LATER.format(n='title')}) AS a FROM s.dept x",
        "on_duckdb",
    ),
    "a join after the name, on PostgreSQL": (
        "SELECT (SELECT q.x FROM (SELECT unnest(ARRAY['own']) AS title, 2 AS p) z(q), "
        f"LATERAL (SELECT title AS x) q, {_LATER.format(n='title')}) AS a FROM s.dept x",
        "on_postgres",
    ),
    "a join round the name": (
        f"SELECT (SELECT q.x FROM {_FIELDS}, (SELECT 'y' AS title) y1 JOIN "
        "((SELECT 'y' AS title) y2 JOIN LATERAL (SELECT title AS x) q ON true) USING (title)) "
        "AS a FROM s.dept x",
        "on_duckdb",
    ),
}


@pytest.mark.parametrize("body", _BODIES)
def test_a_view_body_reads_no_hidden_column_where_an_item_may_lack_it(request, body):
    """The item is known by a name of its own, and no join the name is not shown merges a column of
    it: the engine finds the column in the item, or says there is none."""
    said, engine = _BODIES[body]
    governed = _governed(f'SELECT * FROM ({said}) AS "{VIEW_MARK}v"', _title_hidden())
    try:
        found = request.getfixturevalue(engine)(governed)
    except (duckdb.BinderException, psycopg.errors.UndefinedColumn) as refused:
        assert "D-title" not in str(refused)
    else:
        assert "D-title" not in repr(found)


def test_a_join_the_name_is_shown_gives_it_its_column(on_postgres):  # noqa: F811
    body = (
        "SELECT (SELECT title FROM (SELECT unnest(ARRAY['own']) AS title) z "
        "JOIN (SELECT 'own' AS title) y USING (title)) AS a FROM s.dept x"
    )
    governed = _governed(f'SELECT * FROM ({body}) AS "{VIEW_MARK}v"', _title_hidden())
    assert on_postgres(governed) == [("own",)]


_ON = (
    "(SELECT 1 AS p) z JOIN (SELECT 1 AS p1) w ON CAST(c AS text) LIKE '%{said}%', "
    + _LATER.format(n="c")
)


@pytest.mark.asyncio
@pytest.mark.parametrize("said, rows", [("real", []), ("***", [(7,)])])
async def test_a_condition_of_a_join_reads_no_item_after_it(answers, masked, said, rows):  # noqa: F811
    sql = f"SELECT a.id {_JOINED} WHERE EXISTS (SELECT 1 FROM {_ON.format(said=said)})"
    for found in await answers(sql.replace("{n}", "c").replace("{key}", masked)):
        assert found == rows


#: A FROM item whose column goes by the name of the outer table, and could have its fields.
_NAMED_ALIKE = {
    "a document": """(SELECT '{"id": 5, "pay": "mine"}'::jsonb AS c) z""",
    "a text": "(SELECT 'own' AS c) z",
    "an unnest": "(SELECT unnest(ARRAY['own']) AS c) z",
    "none": "(SELECT 'own' AS d) z",
}
_PLACES = {
    "after it": "SELECT (SELECT q.x FROM {f}, (SELECT {r} AS x) q) AS x ",
    "before it": "SELECT (SELECT q.x FROM (SELECT {r} AS x) q, {f}) AS x ",
    "in a CTE": "SELECT (WITH q AS (SELECT {r} AS x) SELECT q.x FROM {f}, q) AS x ",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _NAMED_ALIKE)
@pytest.mark.parametrize("place", _PLACES)
@pytest.mark.parametrize(
    "read", ["CAST(c AS text)", "CAST(coalesce(c, c) AS text)", "CAST(to_json(c) AS text)"]
)
async def test_a_row_beside_an_item_named_alike_is_the_row(answers, masked, item, place, read):  # noqa: F811
    sql = _PLACES[place].replace("{f}", _NAMED_ALIKE[item]).replace("{r}", read) + _JOINED
    for ((found,),) in await answers(sql.replace("{n}", "c").replace("{key}", masked)):
        assert "1" in found and "***" in found
        assert "mine" not in found and "5" not in found and "real-pay" not in found


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _NAMED_ALIKE)
@pytest.mark.parametrize("place", _PLACES)
@pytest.mark.parametrize(
    "read, value", [("(c).pay", "***"), ("(c).id", 1), ("((c).pay) || 'x'", "***x")]
)
async def test_a_field_of_a_row_is_the_column(answers, masked, item, place, read, value):  # noqa: F811
    sql = _PLACES[place].replace("{f}", _NAMED_ALIKE[item]).replace("{r}", read) + _JOINED
    for found in await answers(sql.replace("{n}", "c").replace("{key}", masked)):
        assert found == [(value,)]


@pytest.mark.asyncio
async def test_a_field_of_a_row_keeps_its_name_and_its_rule(answers, masked):  # noqa: F811
    sql = f"SELECT q.pay, q.id FROM (SELECT (c).pay, (c).id {_JOINED}) q"
    for found in await answers(sql.replace("{n}", "c").replace("{key}", masked)):
        assert found == [("***", 1)]


@pytest.mark.parametrize("engine", ["on_duckdb", "on_postgres"])
def test_a_field_of_a_row_in_a_view_body_is_judged_as_the_column(request, engine):
    """A field of a structured column is read in turn; one that is hidden is never shown."""
    run = request.getfixturevalue(engine)

    def governed(read: str) -> str:
        body = f"SELECT (SELECT {read} FROM (SELECT 1 AS p) z) AS a FROM s.dept x"
        return _governed(f'SELECT * FROM ({body}) AS "{VIEW_MARK}v"', _title_hidden())

    assert run(governed("(x).region")) == [("D-region",)]
    assert run(governed("((x).addr).city")) == [("D-city",)]
    try:
        found = run(governed("(x).title"))
    except (duckdb.BinderException, psycopg.errors.UndefinedColumn) as refused:
        assert "D-title" not in str(refused)
    else:
        assert found == [(None,)]
