# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b0d52-7c1e-4a98-b5d4-08e92a7c61bf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a name reads in, and beside, the items of a FROM (REQ-039): a function's argument, a row read
by its table's name, and a column a join written later has too. Each statement runs on two databases
that differ in their private values alone, and must answer the same on both."""

# Requirements: REQ-039, REQ-603

from __future__ import annotations

import pytest

from tests.unit.test_answers_beside_a_private_column import (  # noqa: F401
    _in_a_view,
    _is_the_row,
    _read,
    _viewed,
    duckdbs,
    engine,
    postgreses,
)
from tests.unit.test_statement_items_of_several_columns import masked  # noqa: F401

pytestmark = pytest.mark.unit


# --- a view's body: a function's argument reads no column hidden from the reader ----------------------

_LIKE = "LIKE '%aaa%'"
_ARGUMENTS = {
    "bare": ("u FROM unnest(ARRAY[title]) AS u", None),
    "qualified": ("u FROM unnest(ARRAY[x.title]) AS u", None),
    "past another item": ("u FROM (SELECT 1 AS o) z, unnest(ARRAY[title]) AS u", None),
    "cast": ("u FROM unnest(ARRAY[CAST(title AS text)]) AS u", None),
    "split": ("max(u) FROM unnest(string_to_array(title, '-')) AS u", None),
    "a choice": (f"u FROM unnest(ARRAY[CASE WHEN title {_LIKE} THEN 1 ELSE 2 END]) AS u", 2),
    "numbered": ("t.u FROM unnest(ARRAY[title]) WITH ORDINALITY AS t(u, n)", None),
    "LATERAL": (
        "q.w FROM (SELECT 1 AS p) z LEFT JOIN LATERAL unnest(ARRAY[title]) q(w) ON true",
        None,
    ),
    "a nested join": (
        "t.u FROM (SELECT 1 AS o) z JOIN ((SELECT 1 AS o) y "
        "JOIN LATERAL unnest(ARRAY[title]) AS t(u) ON true) ON true",
        None,
    ),
    "a CTE": (
        "q.w FROM (WITH c AS (SELECT u AS w FROM unnest(ARRAY[title]) AS u) SELECT w FROM c) q",
        None,
    ),
    "VALUES": ("q.w FROM (VALUES (title)) q(w)", None),
    "a count": (
        f"count(*) FROM generate_series(1, CASE WHEN title {_LIKE} THEN 3 ELSE 1 END) AS u",
        1,
    ),
    "a filtered count": (f"count(u) FROM unnest(ARRAY[title]) AS u WHERE u {_LIKE}", 0),
    "an aggregate": ("string_agg(u, ',' ORDER BY u) FROM unnest(ARRAY[title]) AS u", None),
}


@pytest.mark.parametrize("item", _ARGUMENTS)
def test_a_function_s_argument_has_no_value_of_a_hidden_column(engine, item):  # noqa: F811
    query, value = _ARGUMENTS[item]
    assert _in_a_view(engine, f"SELECT {query}") == value


def test_nor_by_the_table_s_own_name(engine):  # noqa: F811
    body = "SELECT (SELECT u FROM unnest(ARRAY[title.title]) AS u) AS a FROM s.dept title"
    assert _viewed(engine, body) == [(None,)]


@pytest.mark.parametrize(
    "item",
    [
        ", unnest(ARRAY[x.title]) AS q(w)",
        " CROSS JOIN LATERAL unnest(ARRAY[title]) AS q(w)",
        " CROSS JOIN LATERAL (VALUES (title)) q(w)",
    ],
)
def test_nor_beside_the_table(engine, item):  # noqa: F811
    assert _viewed(engine, f"SELECT x.region, q.w FROM s.dept x{item}") == [("east", None)]


def test_an_argument_reads_a_served_column(engine):  # noqa: F811
    assert _in_a_view(engine, "SELECT u FROM unnest(ARRAY[region]) AS u") == "east"


@pytest.mark.parametrize(
    "clause",
    [
        "WHERE EXISTS (SELECT 1 FROM unnest(ARRAY[{t}]) AS u WHERE u LIKE '%-title')",
        "JOIN (SELECT 1 AS o) o ON (SELECT count(u) FROM unnest(ARRAY[{t}]) AS u) = 1",
        "ORDER BY (SELECT max(u) FROM unnest(ARRAY[{t}]) AS u)",
    ],
)
@pytest.mark.parametrize("read", ["title", "x.title"])
def test_the_view_s_own_conditions_read_it_as_stored(engine, clause, read):  # noqa: F811
    body = f"SELECT x.region FROM s.dept x {clause.format(t=read)}"
    assert _viewed(engine, body) == [("east",)]


# --- a row read twice by its table's name, beside an item of that name in another letter case ---------

_TWICE = "concat(CAST({n} AS text), '|', (SELECT CAST({n} AS text) FROM (SELECT 1 AS p) z2))"
_OF_THE_NAME = {
    "a derived table": "(SELECT 'own' AS {n}) z",
    "an unnest": "unnest(ARRAY['own']) AS {n}",
    "a function of several columns": "json_each('{{\"k\": 1}}') AS {n}",
}


@pytest.mark.parametrize("item", _OF_THE_NAME)
def test_a_row_read_twice_is_the_table_s_both_times(engine, item):  # noqa: F811
    query = f"SELECT {_TWICE.format(n='"TITLE"')} FROM {_OF_THE_NAME[item].format(n='title')}"
    ((found,),) = _viewed(engine, f'SELECT ({query}) AS a FROM s.dept "TITLE"')
    one, other = found.split("|")
    assert one == other and "east" in one and "title" not in one


@pytest.mark.parametrize("name", ["title", '"TITLE"'])
def test_a_function_s_row_is_read_by_its_alias_as_written(engine, name):  # noqa: F811
    item = _OF_THE_NAME["a function of several columns"].format(n=name)
    ((found,),) = _viewed(
        engine, f"SELECT (SELECT {_TWICE.format(n=name)} FROM {item}) AS a FROM s.dept {name}"
    )
    one, other = found.split("|")
    assert one == other and "k" in one and "east" not in one


@pytest.mark.asyncio
@pytest.mark.parametrize("item", ["a derived table", "an unnest"])
@pytest.mark.parametrize("name", ["PAY", "ID", "C"])
async def test_a_client_reads_the_table_s_row_both_times(engine, masked, item, name):  # noqa: F811
    query = (
        f"SELECT {_TWICE.format(n=f'"{name}"')} FROM {_OF_THE_NAME[item].format(n=name.lower())}"
    )
    sql = f'SELECT ({query}) AS x FROM s.people "{name}" JOIN s.acct a ON "{name}".pay = a.held_by'
    ((found,),) = await _read(engine, sql)
    one, other = found.split("|")
    assert one == other and _is_the_row(one)


# --- a name a join has too, in another letter case -----------------------------------------------------


@pytest.mark.parametrize(
    "item, value", [("generate_series(5, 5)", "5"), ("unnest(ARRAY['own'])", "own")]
)
@pytest.mark.parametrize("read, joined", [("title", '"TITLE"'), ('"TITLE"', "title")])
@pytest.mark.parametrize("table", ["x", "title", '"TITLE"'])
def test_a_lateral_in_a_nested_join_reads_the_item_of_its_letter_case(
    engine,  # noqa: F811
    item,
    value,
    read,
    joined,
    table,
):
    query = (
        f"SELECT q.x FROM {item} AS {read}, (SELECT 'y' AS {joined}) y1 JOIN ((SELECT 'y' AS {joined}) "
        f"y2 JOIN LATERAL (SELECT CAST({read} AS text) AS x) q ON true) USING ({joined})"
    )
    assert _viewed(engine, f"SELECT ({query}) AS a FROM s.dept {table}") == [(value,)]


# --- a row read by its table's name beside a join written later, or a column of another case -----------

_LATER = "(SELECT 'y' AS c) y1 JOIN (SELECT 'y' AS c) y2 USING (c)"
_ROWS = {
    "a column of another letter case": (
        '(SELECT CAST("ID" AS text) FROM s.people b LIMIT 1)',
        '"ID"',
    ),
    "a later USING": (
        f"(SELECT q.x FROM (SELECT 1 AS p) z, LATERAL (SELECT CAST(c AS text) AS x) q, {_LATER})",
        "c",
    ),
    "a later NATURAL": (
        "(SELECT q.x FROM (SELECT 1 AS p) z, LATERAL (SELECT CAST(c AS text) AS x) q, "
        "(SELECT 'y' AS c) y1 NATURAL JOIN (SELECT 'y' AS c) y2)",
        "c",
    ),
    "a function's argument": (
        f"(SELECT u FROM unnest(ARRAY[CAST(c AS text)]) AS u, {_LATER})",
        "c",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("read", _ROWS)
async def test_a_row_is_its_served_columns(engine, masked, read):  # noqa: F811
    query, name = _ROWS[read]
    sql = f"SELECT {query} AS x FROM s.people {name} JOIN s.acct a ON {name}.pay = a.held_by"
    ((found,),) = await _read(engine, sql)
    assert _is_the_row(found), found


@pytest.mark.asyncio
async def test_no_row_is_chosen_by_one_s_stored_columns(engine, masked):  # noqa: F811
    on = f"(SELECT 1 AS p) z JOIN (SELECT 1 AS p1) w ON CAST(c AS text) {_LIKE}"
    sql = (
        "SELECT a.id FROM s.people c JOIN s.acct a ON c.pay = a.held_by "
        f"WHERE EXISTS (SELECT 1 FROM {on}, {_LATER})"
    )
    assert await _read(engine, sql) == []


@pytest.mark.parametrize("name", ['"TITLE"', "title"])
def test_a_hidden_column_is_not_shown_by_a_later_using(engine, name):  # noqa: F811
    later = f"(SELECT 'y' AS {name}) y1 JOIN (SELECT 'y' AS {name}) y2 USING ({name})"
    query = f"SELECT q.x FROM (SELECT 1 AS p) z, LATERAL (SELECT title AS x) q, {later}"
    assert _in_a_view(engine, query) is None


@pytest.mark.parametrize(
    "query",
    [
        "SELECT CAST(\"TITLE\" AS text) FROM (VALUES ('x')) z",
        'SELECT q.x FROM (SELECT 1 AS p) z, LATERAL (SELECT "TITLE" AS x) q, '
        '(SELECT \'y\' AS "TITLE") y1 JOIN (SELECT \'y\' AS "TITLE") y2 USING ("TITLE")',
    ],
)
def test_a_hidden_column_in_another_letter_case_is_refused(engine, query):  # noqa: F811
    with pytest.raises(PermissionError, match="V003"):
        _in_a_view(engine, query)
