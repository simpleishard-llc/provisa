# Copyright (c) 2026 Kenneth Stott
# Canary: c2a94d0e-17b6-4f35-9d58-6e3b0f8a7d41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A CTE read through a column alias list gives, on ClickHouse (chdb), the columns PostgreSQL
gives: the listed ones first, then its others under their own names (REQ-263, REQ-1676)."""

# Requirements: REQ-263, REQ-1676

from __future__ import annotations

import json

import pytest
import sqlglot
from chdb.session import Session

import provisa.api.app as app_mod
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.pgwire import _pipeline
from provisa.transpiler.clickhouse_column_lists import outputs_named, placed
from provisa.transpiler.function_macros import RowRefused
from tests.unit import test_governed_relation_source_name as source
from tests.unit import test_rule_column_list_names as names
from tests.unit import test_rule_column_lists as lists

_W = "WITH w AS (SELECT id, fare FROM s.trips)"
#: Each statement by the rows and, where it is a ``*``, the names PostgreSQL gives.
_STATEMENTS = [
    (f"{_W} SELECT * FROM w AS x(id) ORDER BY id LIMIT 2", ["id", "fare"], [[1, 10], [2, 20]]),
    (f"{_W} SELECT * FROM w AS x(i) ORDER BY i LIMIT 2", ["i", "fare"], [[1, 10], [2, 20]]),
    (f"{_W} SELECT x.id, x.fare FROM w AS x(id) WHERE x.fare > 15", ["id", "fare"], [[2, 20]]),
    (f"{_W} SELECT * FROM w AS x(fare, id) WHERE id > 15", ["fare", "id"], [[2, 20]]),
    (
        f"{_W} SELECT u.id FROM s.trips u WHERE EXISTS"
        " (SELECT 1 FROM w AS x(id) WHERE x.id = 2 AND fare = 20) ORDER BY u.id",
        ["id"],
        [[1], [2], [3], [10], [20]],
    ),
    (
        "WITH w AS (SELECT * FROM s.trips), v AS (SELECT * FROM w AS y(a))"
        " SELECT * FROM v AS x(b) WHERE fare > 15",
        ["b", "fare"],
        [[2, 20]],
    ),
    (
        "WITH w(a, b) AS (SELECT id, fare FROM s.trips) SELECT * FROM w AS x(k) WHERE b > 15",
        ["k", "b"],
        [[2, 20]],
    ),
    (
        "WITH w AS (SELECT * FROM s.trips JOIN s.zones USING (id))"
        " SELECT * FROM w AS x(k) WHERE name = 'b'",
        ["k", "fare", "name"],
        [[2, 20, "b"]],
    ),
    (
        "WITH w AS (SELECT id, max(fare) FROM s.trips GROUP BY id)"
        " SELECT * FROM w AS x(k) WHERE max > 15",
        ["k", "max"],
        [[2, 20]],
    ),
    (
        "WITH w(k) AS (SELECT id, fare FROM s.trips) SELECT * FROM w WHERE fare > 15",
        ["k", "fare"],
        [[2, 20]],
    ),
    # A derived table, and a name the list gives a column that another past it has.
    (
        "SELECT * FROM (SELECT id, fare FROM s.trips) AS x(k) WHERE fare > 15",
        ["k", "fare"],
        [[2, 20]],
    ),
    (f"{_W} SELECT count(*) AS n FROM w AS x(fare)", ["n"], [[5]]),
]


@pytest.fixture(scope="module")
def clickhouse():
    with Session() as engine:
        try:
            for statement in ["CREATE DATABASE s ENGINE = Memory", *names._CLICKHOUSE]:
                engine.query(statement)
            yield engine
        finally:
            engine.query("DROP DATABASE IF EXISTS s")


@pytest.mark.asyncio
@pytest.mark.parametrize(("sql", "columns", "rows"), _STATEMENTS)
async def test_a_short_list_leaves_the_columns_after_it(
    monkeypatch, clickhouse, sql, columns, rows
):
    given = await _given(monkeypatch, clickhouse, sql)
    assert given == (columns, rows)


@pytest.mark.asyncio
async def test_a_masked_column_after_a_short_list_keeps_its_mask_and_its_name(
    monkeypatch, clickhouse
):
    sql = f"{_W} SELECT * FROM w AS x(k) ORDER BY k LIMIT 1"
    given = await _given(monkeypatch, clickhouse, sql, source._MASK)
    assert given == (["k", "fare"], [[1, None]])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "facts",
    [
        {"subtype_columns": {("s", "trips"): {"fare": "inet"}}},
        {"epoch_columns": {("s", "trips"): {"fare": ("ms", "timestamp")}}},
    ],
)
async def test_a_marked_column_after_a_short_list_keeps_its_name(monkeypatch, facts):
    kind = "varchar" if "subtype_columns" in facts else "timestamp"
    columns = [("id", "integer"), ("fare", kind)]
    sql = f"{_W} SELECT x.k, x.fare FROM w AS x(k)"
    physical = await lists._physical(monkeypatch, "id > 0", columns, facts, sql)
    text = source.transpile.transpile(physical, "clickhouse", generated=False)
    (read,) = [
        select
        for select in sqlglot.parse_one(text, read="clickhouse").find_all(sqlglot.exp.Select)
        if select.selects
        and select.selects[0].alias == "k"
        and select.find_ancestor(sqlglot.exp.Subquery)
    ]
    assert read.named_selects == ["k", "fare"]


async def _given(monkeypatch, clickhouse, sql: str, mask=None) -> tuple[list[str], list[list]]:
    """The names and rows of ``sql``, governed, on ClickHouse."""
    zones = [("id", "integer"), ("name", "varchar")]
    monkeypatch.setattr(source, "_REGISTERED", {"trips": names._TRIPS, "zones": zones})
    monkeypatch.setattr(app_mod, "state", source._served("id > 0", mask), raising=False)
    governed = await _pipeline.govern_statement(sql, "analyst")
    physical = lowered_to_physical(governed.tree.copy(), governed.ctx)
    text = source.transpile.transpile(physical, "clickhouse", generated=False)
    given = json.loads(clickhouse.query(text, "JSONCompact").bytes())
    return [column["name"] for column in given["meta"]], given["data"]


@pytest.mark.parametrize(
    "body",
    [
        "SELECT * FROM s.trips",
        "SELECT * FROM (SELECT 1 AS a, 2 AS k) AS l JOIN (SELECT 2 AS k) AS r USING (k)",
        "SELECT * FROM (SELECT 1 AS a, 2 AS k) AS l NATURAL JOIN (SELECT 2 AS k) AS r",
    ],
)
def test_a_list_over_columns_that_cannot_be_counted_is_refused(body):
    tree = sqlglot.parse_one(f"WITH w AS ({body}) SELECT x.i FROM w AS x(i)", read="postgres")
    with pytest.raises(RowRefused, match="cannot be counted"):
        placed(tree)


def test_a_list_that_leaves_two_columns_one_name_is_refused():
    """ClickHouse reads the two as one column; PostgreSQL keeps both."""
    tree = sqlglot.parse_one(
        "WITH w(k) AS (SELECT 1 AS a, 2 AS i, 'x' AS i) SELECT * FROM w", read="postgres"
    )
    with pytest.raises(RowRefused, match="two columns named 'i'"):
        placed(tree)


_JOINED = "FROM s.trips t JOIN s.zones z ON z.id = t.id"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "columns", "rows"),
    [
        (f"SELECT v.id FROM (SELECT z.id {_JOINED}) v WHERE v.id = 2", ["id"], [[2]]),
        (
            f"WITH v AS (SELECT z.*, t.fare {_JOINED}) SELECT v.id, v.name, v.fare FROM v"
            " WHERE v.id = 2",
            ["id", "name", "fare"],
            [[2, "b", 20]],
        ),
        (
            "SELECT v.id FROM (SELECT t.id FROM s.trips t LEFT JOIN s.zones z USING (id)) v"
            " WHERE v.id = 2",
            ["id"],
            [[2]],
        ),
        (
            f"SELECT v.id FROM (SELECT z.id {_JOINED} UNION ALL SELECT 7) v WHERE v.id > 6",
            ["id"],
            [[7]],
        ),
    ],
)
async def test_a_column_of_a_join_is_read_by_its_own_name(
    monkeypatch, clickhouse, sql, columns, rows
):
    assert await _given(monkeypatch, clickhouse, sql) == (columns, rows)


@pytest.mark.parametrize(
    "sql",
    [
        # Two outputs of one name, which nothing can read; the merged column of an outer join.
        f"SELECT * FROM (SELECT z.id, t.id {_JOINED}) AS v",
        "SELECT * FROM (SELECT z.id, id AS k FROM s.t AS t LEFT JOIN s.z AS z USING (id)) AS v",
        f"SELECT z.id {_JOINED}",
    ],
)
def test_an_output_a_name_could_not_tell_apart_is_left(sql):
    tree = sqlglot.parse_one(sql, read="postgres")
    assert outputs_named(tree.copy()) == tree
