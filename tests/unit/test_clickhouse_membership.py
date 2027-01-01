# Copyright (c) 2026 Kenneth Stott
# Canary: 27851b3c-ae67-4343-95c7-ffaaa576960a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""IN and NOT IN on ClickHouse answer as PostgreSQL does where a value is null (embedded ClickHouse
beside the suite's PostgreSQL): in a statement, and in a row rule."""

# Requirements: REQ-039, REQ-913, REQ-2236

from __future__ import annotations

import asyncio
import re

import psycopg
import pytest
import sqlglot

import provisa.api.app as app_mod
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.federation.clickhouse_runtime import TYPED_PARAMETERS
from provisa.pgwire import _pipeline
from provisa.transpiler.transpile import lowered_statement, transpile
from tests.unit import test_governed_relation_source_name as source
from tests.unit.test_clickhouse_outer_joins import engine as engine  # noqa: F401 -- the fixture

_TRIPS = "(1, 10), (2, 20), (3, 5), (10, 2), (20, 1), (5, NULL)"
_ZONES = "(1, 'a'), (2, 'b'), (3, 'c')"

#: What is asked of each trip.
_ASKED = [
    "id NOT IN (SELECT t.fare FROM s.trips t)",
    "id NOT IN (SELECT t.fare FROM s.trips t WHERE t.fare IS NOT NULL)",
    "id NOT IN (SELECT t.fare FROM s.trips t WHERE 1 = 2)",
    "fare NOT IN (SELECT t.fare FROM s.trips t WHERE 1 = 2)",
    "fare NOT IN (SELECT t.id FROM s.trips t)",
    "id NOT IN (SELECT z.id FROM s.trips t LEFT JOIN s.zones z ON z.id = t.id)",
    "NOT (id = 3 OR id IN (SELECT t.fare FROM s.trips t))",
    "(id IN (SELECT t.fare FROM s.trips t)) IS NULL",
    "CASE WHEN id IN (SELECT t.fare FROM s.trips t) THEN false ELSE true END",
    "id NOT IN (SELECT t.fare FROM s.trips t UNION SELECT 1)",
    "id NOT IN (VALUES (1), (NULL))",
    "id NOT IN (VALUES (1), (2))",
    "id NOT IN (1, NULL)",
    "id NOT IN (1, 2)",
    "NOT (id IN (1, NULL))",
    "fare NOT IN (10, 20)",
    "(id, fare) NOT IN ((1, 10), (5, 3))",
    "(id, fare) NOT IN ((1, NULL), (5, 3))",
    "(id, id) NOT IN (SELECT t.id, t.id FROM s.trips t WHERE t.id < 3)",
    "(id, id) IN (SELECT t.id, t.id FROM s.trips t WHERE t.id < 3)",
    "id IN (SELECT t.id FROM s.trips t LEFT JOIN s.zones z ON z.id = t.id WHERE z.name IS NULL)",
    "id NOT IN (SELECT t.id FROM s.trips t LEFT JOIN s.zones z ON z.id = t.id"
    " WHERE z.name IS NULL)",
    "id = ANY (SELECT t.fare FROM s.trips t)",
    "id NOT IN (fare, 3)",
    "id NOT IN (3, fare)",
    "id NOT IN (NULLIF(1, 1), 3)",
    "id NOT IN ((SELECT NULL::int), 3)",
    "id NOT IN ((SELECT t.fare FROM s.trips t WHERE t.fare > 5))",
    "fare NOT IN (id, 3)",
    "(id IN (fare, 3)) IS NULL",
    "ROW(id, fare) NOT IN ((1, 10), (5, 3))",
    "ROW(id, id) NOT IN (SELECT t.id, t.id FROM s.trips t WHERE t.id < 3)",
    "(id, id) NOT IN (ROW(1, 1), ROW(2, 2))",
    "CASE false WHEN id IN (1, NULL) THEN true ELSE false END",
    "CASE WHEN id IN (fare, 3) THEN false ELSE true END",
    "NOT (id = ANY (SELECT t.fare FROM s.trips t))",
    "id NOT IN (VALUES (fare), (3))",
    "(id, fare) NOT IN (SELECT t.id, t.fare FROM s.trips t WHERE t.fare > 5)",
    "(id, 1) NOT IN (SELECT t.fare, 2 FROM s.trips t)",
    "(id, fare) NOT IN ((1, 10), (7, 3), (8, 3), (9, 3), (11, 3))",
    "(id, fare) NOT IN ((1, 10), (7, 3), (8, 3), (9, 3), (5, 3))",
    "((fare, id) IN ((10, 1), (7, 3), (8, 3), (9, 3), (3, 5))) IS NULL",
    "(id, fare) NOT IN ((1, 10), (7, 3), (8, 3), (9, 3), (11, 3), (5, NULL), (fare, 5))",
    "(id, fare, 1) NOT IN ((1, 10, 1), (2, 20, 2), (3, 3, 3), (4, 4, 4), (6, 6, 6), (7, 7, 7),"
    " (8, 8, 8), (9, 9, 9), (5, 8, 1))",
    "(id, fare, fare) NOT IN ((1, 10, 10), (2, 20, 2), (3, 3, 3), (4, 4, 4), (6, 6, 6),"
    " (7, 7, 7), (8, 8, 8), (9, 9, 9), (5, 8, 1))",
    "(id, fare, fare) NOT IN ((1, 10, 10), (2, 20, 2), (3, 3, 3), (4, 4, 4), (6, 6, 6),"
    " (7, 7, 7), (8, 8, 8), (9, 9, 9), (10, 8, 1))",
]

#: What is asked of each trip of bound values, $1 first.
_BOUND = [
    ("id NOT IN ($1, $2)", (1, 2)),
    ("id NOT IN ($1, $2)", (1, None)),
    ("id NOT IN ($1)", (None,)),
    ("(id IN ($1, 3)) IS NULL", (None,)),
    ("fare NOT IN ($1, $2)", (10, 20)),
    ("id NOT IN ($1, fare, NULLIF(1, 2))", (2,)),
    ("id NOT IN ($1::int, $2::int)", (1, None)),
    ("id NOT IN ($1::int + 1, 2 * 5, 3 - 1)", (None,)),
    ("id NOT IN ($1 + 1, 2 * 5, 3 - 1)", (4,)),
    ("id NOT IN (VALUES ($1::int), ($2::int))", (1, None)),
    ("(id, fare) NOT IN (($1, $2), ($3, $4))", (1, 10, 5, 3)),
    ("(id, fare) NOT IN (($1, $2), ($3, $4))", (1, 10, 2, None)),
    (
        "(id, fare) NOT IN (($1, $2), ($3, 3), ($4, 3), ($5, 3), ($6, 3))",
        (1, 10, 5, 7, 8, 9),
    ),
    (
        "(id, fare) NOT IN (($1, $2), ($3, 3), ($4, 3), ($5, 3), ($6, 3))",
        (1, 10, 6, 7, 8, 9),
    ),
    (
        "(id, fare) NOT IN (($1, $2), ($3, 3), ($4, 3), ($5, 3), ($6, 3))",
        (2, None, 6, 7, 8, 9),
    ),
    (
        "(id, fare) NOT IN (($1, 20), ($2, 3), ($3, 3), ($4, 3), ($5, 3))",
        (None, None, None, None, None),
    ),
    (
        "(id, fare, fare) NOT IN (" + ", ".join(f"(${i}, 8, 1)" for i in range(1, 10)) + ")",
        (1, 2, 3, 4, 5, 6, 7, 8, 9),
    ),
    (
        "(id, fare, fare) NOT IN (" + ", ".join(f"(${i}, 8, 1)" for i in range(1, 10)) + ")",
        (1, 2, 3, 4, None, 6, 7, 8, 9),
    ),
    (  # numbers of two kinds, which one array does not hold
        "(id, fare) NOT IN (" + ", ".join(f"(${i}, ${i + 1})" for i in range(1, 21, 2)) + ")",
        (1, 10, 2, 20.5, 3, 5.5, 10, 2, 11, 3, 12, 3, 13, 3, 5, 3.5, 8, 3.5, 9, 3.5),
    ),
    (  # a number and the text of one
        "(id, fare) NOT IN (" + ", ".join(f"(${i}, ${i + 1})" for i in range(1, 23, 2)) + ")",
        (1, "10", 2, 20, 3, "5", 10, 3, 11, 3, 12, "3", 13, 3, 5, "3", 8, 3, 9, "3", 7, "3"),
    ),
]

_OUTER = "NOT EXISTS (SELECT 1 FROM s.zones z WHERE z.id = 1 AND {})"
#: Asked in a subquery of the row around it, by a VALUES.
_OF_THE_ROW_AROUND = [
    _OUTER.format("(trips.id IN (VALUES (trips.fare), (3))) IS NOT FALSE"),
    _OUTER.format("COALESCE(trips.id IN (VALUES (trips.fare), (3)), true)"),
    _OUTER.format("COALESCE(trips.fare NOT IN (VALUES (trips.fare), (3)), true)"),
    _OUTER.format("(trips.id NOT IN (VALUES (trips.fare), (3))) IS NULL"),
    _OUTER.format("((trips.id, 1) IN (VALUES (trips.fare, 1), (3, 1))) IS NOT FALSE"),
]


@pytest.fixture
def nulls(engine):  # noqa: F811 -- pytest's fixture request
    for statement in (
        "DROP TABLE s.trips",
        "DROP TABLE s.zones",
        "CREATE TABLE s.trips (id Int32, fare Nullable(Int32)) ENGINE = Memory",
        f"INSERT INTO s.trips VALUES {_TRIPS}",
        "CREATE TABLE s.zones (id Int32, name String) ENGINE = Memory",
        f"INSERT INTO s.zones VALUES {_ZONES}",
    ):
        engine._backend.command(statement)
    return engine


def _in_postgresql(embedded_postgres, sql: str) -> list[tuple]:
    with psycopg.connect(embedded_postgres.dsn()) as conn:
        conn.execute("CREATE SCHEMA s")
        conn.execute("CREATE TABLE s.trips (id int, fare int)")
        conn.execute(f"INSERT INTO s.trips VALUES {_TRIPS}")
        conn.execute("CREATE TABLE s.zones (id int, name text)")
        conn.execute(f"INSERT INTO s.zones VALUES {_ZONES}")
        rows = conn.execute(sql).fetchall()
        conn.rollback()
    return rows


def _written(monkeypatch, rule: str | None, sql: str) -> str:
    """``sql`` governed under ``rule`` and written for ClickHouse."""
    monkeypatch.setattr(app_mod, "state", source._served(rule, None), raising=False)
    governed = asyncio.run(_pipeline.govern_statement(sql, "analyst"))
    physical = lowered_to_physical(governed.tree.copy(), governed.ctx)
    return transpile(physical, "clickhouse", generated=False)


def _in_clickhouse(engine, text: str) -> list[tuple]:  # noqa: F811
    rows, _ = engine._backend.query(text)
    return [tuple(row) for row in rows]


@pytest.mark.parametrize("asked", _ASKED)
def test_a_statement_answers_postgresqls_rows(monkeypatch, embedded_postgres, nulls, asked):
    sql = f"SELECT id FROM s.trips WHERE {asked} ORDER BY id"
    expected = _in_postgresql(embedded_postgres, sql)
    assert _in_clickhouse(nulls, _written(monkeypatch, None, sql)) == expected


@pytest.mark.parametrize("asked", _ASKED)
def test_a_row_rule_admits_postgresqls_rows(monkeypatch, embedded_postgres, nulls, asked):
    expected = _in_postgresql(
        embedded_postgres, f"SELECT id FROM s.trips WHERE {asked} ORDER BY id"
    )
    text = _written(monkeypatch, asked, "SELECT id FROM s.trips ORDER BY id")
    assert _in_clickhouse(nulls, text) == expected


def _bound(engine, sql: str, values: tuple) -> list[tuple]:  # noqa: F811
    """What ClickHouse answers of ``sql`` with ``values`` bound."""
    lowered = lowered_statement(
        sqlglot.parse_one(sql, read="postgres"), "clickhouse", generated=False
    )
    bound = lowered.bound(TYPED_PARAMETERS, values)
    params = {f"p{n}": value for n, value in enumerate(bound.values, start=1)}
    return [tuple(row) for row in engine._backend.query(bound.text, params)[0]]


@pytest.mark.parametrize(("asked", "values"), _BOUND)
def test_bound_values_answer_postgresqls_rows(embedded_postgres, nulls, asked, values):
    sql = f"SELECT id FROM s.trips WHERE {asked} ORDER BY id"
    written = re.sub(
        r"\$(\d+)", lambda n: str("NULL" if (v := values[int(n[1]) - 1]) is None else v), sql
    )
    assert _bound(nulls, sql, values) == _in_postgresql(embedded_postgres, written)


@pytest.mark.parametrize("rule", _OF_THE_ROW_AROUND)
def test_values_of_the_row_around_are_refused_by_the_engine(monkeypatch, nulls, rule):
    with pytest.raises(Exception, match="UNKNOWN_IDENTIFIER"):
        _in_clickhouse(nulls, _written(monkeypatch, rule, "SELECT id FROM s.trips"))


def test_values_of_the_subquerys_own_row_are_compared(monkeypatch, embedded_postgres, nulls):
    asked = "EXISTS (SELECT 1 FROM s.trips t WHERE t.id = 2 AND t.id NOT IN (VALUES (t.fare), (3)))"
    sql = f"SELECT id FROM s.trips WHERE {asked} ORDER BY id"
    expected = _in_postgresql(embedded_postgres, sql)
    assert _in_clickhouse(nulls, _written(monkeypatch, None, sql)) == expected


_COUNT = "SELECT COUNT(*) FROM s.trips WHERE {} NOT IN ({})"


@pytest.mark.parametrize(("last", "count"), [(3, 5), (None, 0)])
def test_a_list_of_12000_bound_values_is_answered(nulls, last, count):
    listed = ", ".join(f"${n}" for n in range(1, 12001))
    values = (*range(100, 12099), last)
    assert _bound(nulls, _COUNT.format("id", listed), values) == [(count,)]


def test_a_list_of_8000_reckoned_values_is_answered(nulls):
    listed = ", ".join(f"{n} + 1" for n in range(10, 8010))
    # All but 20, and 1, which the last is.
    assert _bound(nulls, _COUNT.format("id", f"{listed}, NULLIF(1, 2)"), ()) == [(4,)]


def test_a_list_of_8000_written_rows_is_answered(nulls):
    listed = ", ".join(f"({n}, 10)" for n in range(1, 8001))
    # Those of 2, 3, 10 and 20; of the null fare it is unknown.
    assert _bound(nulls, _COUNT.format("(id, fare)", listed), ()) == [(4,)]


@pytest.mark.parametrize(("last", "count"), [(10, 4), (None, 3)])
def test_a_list_of_4000_bound_rows_is_answered(nulls, last, count):
    listed = ", ".join(f"(${n}, ${n + 1})" for n in range(1, 8001, 2))
    values = tuple(v for n in range(4000) for v in (n + 4 if n else 1, 10))
    values = (*values[:-2], 3, last)
    assert _bound(nulls, _COUNT.format("(id, fare)", listed), values) == [(count,)]


@pytest.mark.parametrize(
    "rows",
    ["SELECT trips.fare FROM s.zones z", "SELECT t.fare FROM s.trips t WHERE t.id = trips.id"],
)
def test_rows_that_read_the_row_around_are_refused_by_the_engine(monkeypatch, nulls, rows):
    with pytest.raises(Exception, match="not supported as IN function arguments"):
        _in_clickhouse(
            nulls, _written(monkeypatch, f"id NOT IN ({rows})", "SELECT id FROM s.trips")
        )


def test_a_filters_own_in_is_as_it_is_said(monkeypatch):
    text = _written(
        monkeypatch, None, "SELECT id FROM s.trips WHERE id IN (SELECT t.fare FROM s.trips t)"
    )
    assert "CASE" not in text
