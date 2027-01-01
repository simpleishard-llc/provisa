# Copyright (c) 2026 Kenneth Stott
# Canary: c0eaea29-82ac-4ab2-9911-34d5813cb2e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: a bound list answers a comparison with ANY and ALL on the servers that compare with no list:
MySQL and SQL Server, read as direct sources, and Trino, read as the engine (REQ-2168, REQ-2236).

One statement, as ``x IN $list`` of Cypher is written, answers every list bound to it: numbers, text,
dates and times, an empty list, one holding a null, one of only a null and a null list, and each
negated."""

# Requirements: REQ-2168, REQ-2236

from __future__ import annotations

import os
from datetime import UTC, date, datetime
from typing import Any

import pytest

from provisa.executor.pool import SourcePool
from provisa.executor.trino_flight import render_param
from provisa.transpiler import bind_style, bound_lists
from provisa.transpiler.transpile import lowered_statement

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_ROWS = """(
    SELECT 1 AS id, CAST('Midtown' AS varchar(20)) AS zone, CAST('2024-01-01' AS date) AS day,
      CAST('2024-01-01 01:17:43.123456' AS timestamp(6)) AS at,
      CAST('2023-12-31 22:57:55+00:00' AS timestamptz) AS since
    UNION ALL SELECT 2, NULL, NULL, NULL, NULL
    UNION ALL SELECT 3, 'Harlem', CAST('1999-12-31' AS date),
      CAST('1999-12-31 00:00:00' AS timestamp(6)), CAST('1999-12-31 00:00:00+00:00' AS timestamptz)
) AS t"""

_MOST = bound_lists.MOST_BOUND["tsql"]

#: What is compared, the list, and the ids of the rows it keeps and, negated, keeps.
_LISTS: list[tuple[str, list[Any] | None, list[int], list[int]]] = [
    ("t.id = ANY($1)", [1, 3], [1, 3], [2]),
    ("t.id = ANY($1)", [], [], [1, 2, 3]),
    ("t.id = ANY($1)", [1, None], [1], []),
    ("t.id = ANY($1)", [None], [], []),
    ("t.id = ANY($1)", None, [], []),
    ("t.zone = ANY($1)", ["Midtown", "O'Hare"], [1], [3]),
    ("t.zone = ANY($1)", ["Harlem", None], [3], []),
    ("t.day = ANY($1::date[])", ["2024-01-01"], [1], [3]),
    ("t.day = ANY($1::date[])", ["1999-12-31", None], [3], []),
    ("t.at = ANY($1::timestamp[])", ["2024-01-01 01:17:43.123456"], [1], [3]),
    ("t.at = ANY($1::timestamp[])", ["2024-01-01T01:17:43.123456"], [1], [3]),
    ("t.at = ANY($1::timestamp[])", [datetime(2024, 1, 1, 1, 17, 43, 123456), None], [1], []),
    ("t.at = ANY($1::timestamp[])", [], [], [1, 2, 3]),
    ("t.since = ANY($1::timestamptz[])", ["2023-12-31T22:57:55+00:00"], [1], [3]),
    ("t.since = ANY($1::timestamptz[])", ["2023-12-31T17:57:55-05:00"], [1], [3]),
    ("t.since = ANY($1::timestamptz[])", ["2023-12-31T22:57:55Z"], [1], [3]),
    (
        "t.since = ANY($1::timestamptz[])",
        [datetime(2023, 12, 31, 22, 57, 55, tzinfo=UTC)],
        [1],
        [3],
    ),
    ("t.day = ANY($1::date[])", [date(2024, 1, 1)], [1], [3]),
    ("t.id = ANY($1)", [1, 2.5], [1], [2, 3]),
    ("t.id <> ALL($1)", [1], [2, 3], [1]),
    ("t.id > ANY($1)", [1, 2], [2, 3], [1]),
    # As many values as SQL Server's driver binds, bound; more, written (REQ-2168).
    ("t.id = ANY($1)", [*range(4, 3 + _MOST), 1], [1], [2, 3]),
    ("t.id = ANY($1)", [*range(4, 4 + _MOST), 1, None], [1], []),
    ("t.zone = ANY($1)", [*(f"z{i}" for i in range(2100)), "東京", "it's", "Midtown"], [1], [3]),
]


def _asked(test: str) -> tuple[str, str]:
    read = f"SELECT t.id FROM {_ROWS} WHERE "
    return f"{read}({test}) ORDER BY t.id", f"{read}NOT ({test}) ORDER BY t.id"


async def _wrong(answer: Any) -> list[tuple]:
    """Each list of ``_LISTS`` that ``answer`` (a statement and its list to ids) answers otherwise."""
    wrong = []
    for test, listed, kept, negated in _LISTS:
        for sql, expected in zip(_asked(test), (kept, negated), strict=True):
            answered = await answer(sql, listed)
            if answered != expected:
                wrong.append((sql.rpartition("WHERE ")[2], listed, expected, answered))
    return wrong


async def _of_source(source_type: str, port: str, database: str, user: str, password: str) -> None:
    pool = SourcePool()
    await pool.add(
        source_id="lists",
        source_type=source_type,
        host="localhost",
        port=int(os.environ[port]),
        database=database,
        user=user,
        password=password,
        made_at=0,
    )

    async def answer(sql: str, listed: list[Any] | None) -> list[int]:
        read = await pool.now("a test").execute("lists", pool.bound("lists", sql, [listed]))
        return [int(row[0]) for row in read.rows]

    try:
        assert not await _wrong(answer)
    finally:
        await pool.close_all()


@pytest.mark.requires_mysql
async def test_mysql_answers_a_bound_list():
    await _of_source("mysql", "MYSQL_PORT", "provisa", "root", "provisa")


@pytest.mark.requires_mariadb
async def test_mariadb_answers_a_bound_list():
    await _of_source("mariadb", "MARIADB_PORT", "provisa", "root", "provisa")


@pytest.mark.requires_sqlserver
async def test_sql_server_answers_a_bound_list():
    await _of_source("sqlserver", "SQLSERVER_PORT", "master", "sa", "Provisa_2026!")


@pytest.mark.requires_trino
@pytest.mark.parametrize("immediate", [False, True], ids=["bound", "execute immediate"])
async def test_trino_answers_a_bound_list(trino_conn, immediate):
    async def answer(sql: str, listed: list[Any] | None) -> list[int]:
        statement = lowered_statement(sql, "trino", generated=True)
        cursor = trino_conn.cursor()
        if immediate:
            said = statement.bound(
                bind_style.trino_execute_immediate(render_param),
                [listed],
                wrap=bind_style.execute_immediate,
            )
            cursor.execute(said.text)
        else:
            said = statement.bound(bind_style.QMARK, [listed])
            cursor.execute(said.text, list(said.values))
        return [row[0] for row in cursor.fetchall()]

    assert not await _wrong(answer)
