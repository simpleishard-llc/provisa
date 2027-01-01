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

import psycopg
import pytest

import provisa.api.app as app_mod
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.pgwire import _pipeline
from provisa.transpiler.transpile import transpile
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


def test_a_row_beside_a_null_is_refused_by_name(monkeypatch, nulls):
    rule = "(id, fare) NOT IN (SELECT t.id, t.fare FROM s.trips t WHERE t.fare > 5)"
    with pytest.raises(Exception, match="has no answer here where a value of either is null"):
        _in_clickhouse(nulls, _written(monkeypatch, rule, "SELECT id FROM s.trips"))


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
