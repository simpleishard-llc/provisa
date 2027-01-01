# Copyright (c) 2026 SimpleIsHard LLC
# Canary: e94a07c5-1d62-4b38-9f7c-20b5d8e631fa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An unaliased call is a column of the name it is called by, as PostgreSQL names it, on every
engine: sqlglot reads ``now()`` as ``current_timestamp``, ``variance`` as ``var_samp`` and
``char_length`` as ``length``, and an engine names the column by what it is sent (REQ-2204). Trino:
tests/integration/test_called_name_columns_on_trino.py."""

# Requirements: REQ-2204

from __future__ import annotations

import json
from typing import LiteralString, cast

import chdb
import duckdb
import psycopg
import pytest
import sqlglot

from provisa.transpiler.transpile import transpile, transpile_to_duckdb
from tests.called_names import CALLS, SHAPES, expected, statement
from tests.unit.test_write_reads_governed import pg, shop  # noqa: F401


@pytest.fixture
def postgres(embedded_postgres):
    """A real PostgreSQL: a function that runs a statement as it is, its names and its rows."""
    with psycopg.connect(embedded_postgres.dsn()) as conn:

        def run(sql: str) -> tuple[list[str], list[tuple]]:
            cursor = conn.execute(cast(LiteralString, sql))
            if cursor.description is None:
                return [], []
            return [column.name for column in cursor.description], cursor.fetchall()

        yield run
        conn.rollback()


@pytest.fixture
def duck():
    with duckdb.connect() as conn:

        def run(sql: str) -> tuple[list[str], list[tuple]]:
            cursor = conn.execute(sql)
            return [column[0] for column in cursor.description or []], cursor.fetchall()

        yield run


def _clickhouse(sql: str) -> tuple[list[str], list[tuple]]:
    answered = json.loads(chdb.query(sql, "JSONCompact").bytes())
    return [column["name"] for column in answered["meta"]], [tuple(r) for r in answered["data"]]


def _written(sql: str, dialect: str) -> str:
    if dialect == "duckdb":
        return transpile_to_duckdb(sql, generated=False)
    return transpile(sql, dialect, generated=False)


@pytest.fixture(params=["postgres", "duckdb", "clickhouse"])
def engine(request):
    """A dialect, and a function that runs a statement written for it."""
    fixture = {"postgres": "postgres", "duckdb": "duck"}.get(request.param)
    run = request.getfixturevalue(fixture) if fixture else _clickhouse
    return request.param, lambda sql: run(_written(sql, request.param))


@pytest.mark.parametrize("call", list(CALLS))
@pytest.mark.parametrize("shape", list(SHAPES))
def test_postgresql_names_the_column_by_the_call(postgres, shape, call):
    assert postgres(statement(shape, call))[0] == expected(shape, call)


@pytest.mark.parametrize("call", list(CALLS))
@pytest.mark.parametrize("shape", list(SHAPES))
def test_an_engine_answers_the_column_by_the_name_of_the_call(engine, shape, call):
    _, run = engine
    names, rows = run(statement(shape, call))
    assert rows
    assert names == expected(shape, call)


@pytest.mark.parametrize("kind", ["TABLE", "VIEW"])
@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
@pytest.mark.parametrize("call", list(CALLS))
def test_a_table_and_a_view_have_the_column_by_the_name_of_the_call(
    postgres, duck, dialect, kind, call
):
    run = postgres if dialect == "postgres" else duck
    made = f"CREATE TEMPORARY {kind} made AS {statement('alone', call)}"
    run(_written(made, dialect))
    assert run("SELECT * FROM made")[0] == [CALLS[call]]


@pytest.mark.parametrize("call,name", [("now()", "now"), ("char_length(a)", "char_length")])
def test_a_returned_call_has_its_name(postgres, duck, call, name):
    for dialect, run in {"postgres": postgres, "duckdb": duck}.items():
        run("CREATE TEMPORARY TABLE kept (a text)")
        written = f"INSERT INTO kept (a) VALUES ('ab') RETURNING a, {call}"
        assert run(_written(written, dialect))[0] == ["a", name], dialect


#: A table with columns of the calls' names, and statements that read those columns beside a call.
_NAMED = "(SELECT 'ab' AS a, 5 AS char_length, 7 AS now UNION ALL SELECT 'cde', 3, 8) AS t"
_BESIDE = [
    "SELECT char_length(a) FROM {t} WHERE char_length = 5",
    "SELECT char_length(a), t.char_length + 1 AS q FROM {t} WHERE a = 'ab'",
    "SELECT char_length(a) FROM {t} GROUP BY a, char_length HAVING max(char_length) = 5",
    "SELECT a, char_length(a) FROM {t} ORDER BY char_length",
    "SELECT a, char_length(a) FROM {t} ORDER BY char_length + 0",
    "SELECT max(now) AS q FROM (SELECT now, now() FROM {t}) AS s(now, n)",
    "SELECT a, count(now()) FROM {t} WHERE now = 7 GROUP BY a",
]


@pytest.mark.parametrize("sql", _BESIDE)
def test_the_name_hides_no_column_the_statement_reads(postgres, engine, sql):
    said = sql.replace("{t}", _NAMED)
    _, run = engine
    assert run(said)[1] == postgres(said)[1]


@pytest.mark.parametrize("dialect", ["duckdb", "clickhouse", "trino", "mysql"])
def test_two_results_of_one_name_are_not_given_it(dialect):
    """A reader that keeps a row by its names would keep one of the two."""
    said = "SELECT variance(x), variance(y), char_length(a) FROM t"
    written = sqlglot.parse_one(_written(said, dialect), read=dialect)
    first, second, third = written.selects
    assert not first.alias and not second.alias
    assert third.alias == "char_length"


@pytest.mark.parametrize("dialect", ["duckdb", "oracle", "clickhouse", "trino"])
@pytest.mark.parametrize("items", ["now(), b AS now", "now(), b AS now, now()"])
def test_a_clock_is_not_named_as_another_result(dialect, items):
    """The writers of the keywords as calls name one too: by the keyword, never by the name given
    to another result."""
    written = sqlglot.parse_one(_written(f"SELECT {items} FROM t", dialect), read=dialect)
    assert [item.alias.lower() for item in written.selects].count("now") == 1


def test_a_name_inside_another_call_names_no_result():
    said = "SELECT greatest(now(), b), upper(a) FROM t WHERE c < now()"
    written = sqlglot.parse_one(transpile(said, "postgres", generated=False), read="postgres")
    assert [item.alias for item in written.selects] == ["", ""]


# --- through the pipeline, as a client that takes its names from the engine's result is answered


async def test_a_client_reads_the_column_by_the_name_of_the_call(shop):  # noqa: F811
    told = {}
    asked = {
        "now()": "now",
        "variance(id)": "variance",
        "var_samp(id)": "var_samp",
        "char_length(note)": "char_length",
        "character_length(note)": "character_length",
    }
    for call, name in asked.items():
        for sql in (
            f"SELECT {call} FROM shop.item",
            f"SELECT s.{name} FROM (SELECT {call} FROM shop.item) AS s",
            f"WITH s AS (SELECT {call} FROM shop.item) SELECT {name} FROM s",
            f"SELECT * FROM (SELECT {call} FROM shop.item) AS s",
            f"SELECT {call} FROM shop.item ORDER BY {name}",
        ):
            # A role served every column: one served some is refused a sort by the name of any
            # unaliased call (V003, stage2._names_an_output), whatever the engine is sent.
            role = "masked" if "ORDER BY" in sql else "reader"
            try:
                names, _ = await shop.run(sql, role)
            except Exception as refused:  # noqa: BLE001 -- told below, beside every other
                names = f"{type(refused).__name__}: {str(refused)[:120]}"
            if names != [name]:
                told[sql] = names
    assert told == {}
