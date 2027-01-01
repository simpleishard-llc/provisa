# Copyright (c) 2026 Kenneth Stott
# Canary: 7b1d3c62-5e0f-4c2a-8f57-2a9e6d40b815
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Row rules with column alias lists, generated from a seed (``rule_list_generator``): each keeps
the rows PostgreSQL keeps by it over a table of the registered columns alone, on DuckDB,
ClickHouse (chdb) and PostgreSQL over a table that holds one more, or is refused by name. Two
rows are alike in the registered columns and differ in the other
(REQ-039, REQ-263, REQ-1676)."""

# Requirements: REQ-039, REQ-263, REQ-1676

from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import closing

import duckdb
import psycopg
import pytest
from chdb.session import Session

from provisa.compiler.rls import RuleNameUnanswered
from provisa.transpiler.function_macros import RowRefused
from tests.embedded_pg import own_database
from tests.unit import test_governed_relation_source_name as source
from tests.unit import test_rule_column_list_names as names
from tests.unit import test_rule_column_lists as lists
from tests.unit.rule_list_generator import Rules

_SEEDS = [1, 2, 3, 4]
#: Of each seed: the rules generated, and at least how many are read on the engines.
_GENERATED = 1000
_READ = 80

_REGISTERED_ALONE = f"""
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, fare INT);
CREATE TABLE s.zones(id INT, name VARCHAR);
INSERT INTO s.trips VALUES (1, 10), (2, 20), (3, 5), (10, 2), (20, 1), (2, 20);
INSERT INTO s.zones VALUES {names._ZONE_ROWS};
"""

#: The ids a rule keeps; None where the engine has no form of it.
Answer = list[int] | None


#: ``join_use_nulls`` as Provisa sends it (REQ-912). The other gives min() of no rows
#: PostgreSQL's answer, so that the names alone are compared.
_SETTINGS = "join_use_nulls = 1, aggregate_functions_null_for_empty = 1"


#: How ClickHouse declines a form it does not run, whatever the names in it.
_NO_FORM = (
    "NOT_IMPLEMENTED",
    "NOT_FOUND_COLUMN_IN_BLOCK",
    "UNION_ALL_RESULT_STRUCTURES_MISMATCH",
    "INVALID_JOIN_ON_EXPRESSION",
    "NO_COMMON_TYPE",
)


#: Rules DuckDB does not bind, by the names it gives: the second of two columns called ``i`` is
#: ``i_1`` to it, and an output PostgreSQL calls ``?column?`` goes by its text.
_NOT_BOUND_ON_DUCKDB = {
    "EXISTS (WITH w AS (SELECT 'b' AS i, i AS fare, t.i::int FROM (VALUES (2, 20), (3, 5)) AS"
    " t(i, f) WHERE f < 5) SELECT name::int FROM w AS x(f, name) WHERE x.i > 1 ORDER BY x.i, 1"
    " LIMIT 3)",
    "id NOT IN (WITH w AS (SELECT * FROM (VALUES (2, 20), (3, 5)) AS x(fare, name) CROSS JOIN"
    " (VALUES (2, 20), (3, 5)) AS q(k, i), s.trips AS z WHERE q.i = id) SELECT fare FROM w AS"
    " x(id) JOIN s.trips AS u(f) USING (fare) WHERE fare > 1 UNION SELECT 2)",
    "fare >= (WITH w AS (SELECT trips.f, 'b' FROM (VALUES (2, 20), (3, 5)) AS trips(name, f)"
    " WHERE name = trips.name) SELECT min(o.fare) FROM (SELECT * FROM s.trips AS z JOIN (SELECT *"
    " FROM w AS t(max) CROSS JOIN s.trips AS z(max, f) WHERE t.max < 2) AS t(fare) USING (fare))"
    " AS o)",
}


def _compared_on_clickhouse(rules: Rules, rule: str, expected: Answer) -> bool:
    """Whether ``rule`` is of a form whose rows on ClickHouse follow from how a list's names are
    read, which is what is compared here."""
    null_in = rule.startswith("id NOT IN") and expected == []
    skips = "VALUES" in rule and re.search(r"OFFSET [1-9]", rule) is not None
    return not (rules.carries_row or null_in or skips)


def _answered(connection: psycopg.Connection, sql: str) -> Answer:
    return [row[0] for row in connection.execute(sql).fetchall()]


@pytest.fixture(scope="module")
def reference(embedded_postgres):
    with own_database(embedded_postgres, "rule_generated_reference") as database:
        with psycopg.connect(embedded_postgres.dsn(database), autocommit=True) as con:
            con.execute(_REGISTERED_ALONE)
            yield con


@pytest.fixture(scope="module")
def engines(embedded_postgres):
    """Each engine by its dialect, over the physical tables."""
    with (
        own_database(embedded_postgres, "rule_generated") as database,
        psycopg.connect(embedded_postgres.dsn(database), autocommit=True) as postgres,
        closing(duckdb.connect()) as duck,
        Session() as clickhouse,
    ):
        postgres.execute(names._DDL + names._TWICE)
        duck.execute(names._DDL + names._TWICE)

        def on_clickhouse(physical) -> Answer:
            try:
                text = source.transpile.transpile(physical, "clickhouse", generated=False)
            except RowRefused:
                return None
            try:
                said = clickhouse.query(f"{text} SETTINGS {_SETTINGS}", "TabSeparated").bytes()
            except RuntimeError as refused:
                if any(f"({code})" in str(refused) for code in _NO_FORM):
                    return None
                raise
            return [int(n) for n in said.decode().split()]

        def on_duckdb(physical) -> Answer:
            return [r[0] for r in duck.execute(source._written(physical, "duckdb")).fetchall()]

        try:
            for statement in [
                "CREATE DATABASE s ENGINE = Memory",
                *names._CLICKHOUSE,
                names._TWICE,
            ]:
                clickhouse.query(statement)
            yield {
                "duckdb": on_duckdb,
                "clickhouse": on_clickhouse,
                "postgres": lambda physical: _answered(
                    postgres, source._written(physical, "postgres")
                ),
            }
        finally:
            clickhouse.query("DROP DATABASE IF EXISTS s")


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", _SEEDS)
async def test_a_generated_rule_keeps_the_rows_postgresql_keeps(
    monkeypatch, reference, engines: dict[str, Callable[..., Answer]], seed
):
    rules = Rules(seed)
    read, wrong = 0, []
    for _ in range(_GENERATED):
        rule = rules.rule()
        if not rules.listed:
            continue
        try:
            expected = _answered(reference, f"SELECT id FROM s.trips WHERE {rule} ORDER BY id")
        except psycopg.Error:
            continue  # no rule to PostgreSQL
        try:
            physical = await lists._physical(monkeypatch, rule, names._TRIPS)
        except RuleNameUnanswered:
            continue
        compared = ["postgres"] if rule in _NOT_BOUND_ON_DUCKDB else ["postgres", "duckdb"]
        if _compared_on_clickhouse(rules, rule, expected):
            compared.append("clickhouse")
        given: dict[str, Answer | str] = {}
        for engine in compared:
            try:
                given[engine] = engines[engine](physical.copy())
            except (duckdb.Error, psycopg.Error, RuntimeError) as failed:
                given[engine] = str(failed)
        wrong += [
            (e, rule, expected, one) for e, one in given.items() if one not in (expected, None)
        ]
        read += len(given) == len(engines) and None not in given.values()
    assert wrong == []
    assert read >= _READ
