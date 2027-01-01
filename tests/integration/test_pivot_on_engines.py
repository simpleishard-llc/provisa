# Copyright (c) 2026 Kenneth Stott
# Canary: 0f6d2b83-41c7-4e95-b0a8-24742474c9e1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2474: a PIVOT and an UNPIVOT answer the same rows whichever engine runs them. Each statement
is replaced by the plain SQL it stands for and written for the engine, as the pipeline does; that a
role's rights are the same through either spelling is tests/unit/test_pivot_rewrite.py's."""

# Requirements: REQ-2474

from __future__ import annotations

import os
from typing import Any

import duckdb
import pytest

from provisa.compiler.pivot import rewrite
from provisa.transpiler.transpile import transpile
from tests.sql_text import statement_tree

pytestmark = [pytest.mark.integration]

_VALUES = (
    "WITH held AS (SELECT 1 AS hub_key, 'email' AS key_space, 'a@x' AS value, 2024 AS yr "
    "UNION ALL SELECT 1, 'phone', '111', 2025 UNION ALL SELECT 2, 'email', 'b@x', 2024 "
    "UNION ALL SELECT 2, 'email', 'c@x', 2025 UNION ALL SELECT 3, 'fax', '999', 2024) "
)
_PEOPLE = (
    "WITH people AS (SELECT 1 AS id, 'a@x' AS email, '111' AS phone "
    "UNION ALL SELECT 2, 'b@x', CAST(NULL AS TEXT) "
    "UNION ALL SELECT 3, CAST(NULL AS TEXT), CAST(NULL AS TEXT)) "
)

#: Each statement and its rows, in one order.
_ANSWERS: dict[str, tuple[str, list[tuple]]] = {
    "values into columns": (
        _VALUES + "SELECT * FROM (SELECT hub_key, key_space, value FROM held) AS v "
        'PIVOT (MAX(value) FOR key_space IN ("email", "phone")) AS g',
        [(1, "a@x", "111"), (2, "c@x", None), (3, None, None)],
    ),
    "a listed name converted to a number": (
        _VALUES + "SELECT * FROM (SELECT hub_key, yr, value FROM held) AS v "
        'PIVOT (COUNT(*) FOR yr IN ("2024", "2025")) AS g ',
        [
            (1, "111", 0, 1),
            (1, "a@x", 1, 0),
            (2, "b@x", 1, 0),
            (2, "c@x", 0, 1),
            (3, "999", 1, 0),
        ],
    ),
    "a distinct count, with no column left to group by": (
        _VALUES + "SELECT * FROM (SELECT key_space, value FROM held) AS v "
        'PIVOT (COUNT(DISTINCT value) FOR key_space IN ("email", "fax", "none")) AS g',
        [(3, 1, 0)],
    ),
    "an aggregate given only the rows of its name": (
        _VALUES
        + "SELECT * FROM (SELECT hub_key, key_space, value FROM held WHERE hub_key < 3) AS v "
        'PIVOT (ARRAY_AGG(value ORDER BY value) FOR key_space IN ("email")) AS g',
        [(1, ["a@x"]), (2, ["b@x", "c@x"])],
    ),
    "columns into rows": (
        _PEOPLE + 'SELECT * FROM people UNPIVOT (value FOR kind IN ("email", "phone")) AS u',
        [(1, "111", "phone"), (1, "a@x", "email"), (2, "b@x", "email")],
    ),
}


def _written(name: str, dialect: str) -> str:
    tree = statement_tree(_ANSWERS[name][0])
    assert rewrite(tree, lambda _table: None)
    return transpile(tree, dialect, generated=False)


def _in_order(rows: list[Any]) -> list[tuple]:
    return sorted((tuple(row) for row in rows), key=lambda r: tuple((v is None, v) for v in r))


@pytest.mark.parametrize("name", list(_ANSWERS))
def test_a_pivot_on_duckdb(name):
    rows = duckdb.connect().execute(_written(name, "duckdb")).fetchall()
    assert _in_order(rows) == _ANSWERS[name][1]


@pytest.mark.parametrize("name", list(_ANSWERS))
def test_a_pivot_on_postgresql(docker_postgres, pg_dsn, name):
    import psycopg2

    con = psycopg2.connect(pg_dsn)
    try:
        with con.cursor() as cursor:
            cursor.execute(_written(name, "postgres"))
            assert _in_order(cursor.fetchall()) == _ANSWERS[name][1]
    finally:
        con.close()


@pytest.mark.requires_trino
@pytest.mark.parametrize("name", list(_ANSWERS))
def test_a_pivot_on_trino(trino_conn, name):
    cursor = trino_conn.cursor()
    cursor.execute(_written(name, "trino"))
    assert _in_order(cursor.fetchall()) == _ANSWERS[name][1]


@pytest.mark.requires_clickhouse
def test_a_pivot_on_clickhouse():
    """One test over every statement: requires_clickhouse boots the engine for each test."""
    import clickhouse_connect

    client = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
    )
    answers = {
        name: _in_order(list(client.query(_written(name, "clickhouse")).result_rows))
        for name in _ANSWERS
    }
    assert answers == {name: rows for name, (_sql, rows) in _ANSWERS.items()}
