# Copyright (c) 2026 Kenneth Stott
# Canary: 6ec802c9-7387-4172-adf7-9274e39fec92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2398 on real servers: a JSON value compared with a jsonb constant keeps the same documents on
PostgreSQL, Trino and ClickHouse, by the groups of tests/unit/test_jsonb_equality.py."""

# Requirements: REQ-2398, REQ-2236

from __future__ import annotations

import os
from collections.abc import Callable

import psycopg2
import pytest

from provisa.transpiler.transpile import transpile
from tests.unit.test_jsonb_equality import GROUPS, LONG_DECIMALS, compared, numbered

pytestmark = [pytest.mark.integration]


def _literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _wrong(
    groups: list[list[str]], run: Callable[[str], list[tuple]]
) -> list[tuple[str, str, list[int]]]:
    """Each comparison that keeps other documents than its group says, and what it kept."""
    docs = numbered(groups)
    wrong = []
    for _, group, document in docs:
        for op in ("=", "<>"):
            want = [i for i, g, _ in docs if (g == group) == (op == "=")]
            got = sorted(row[0] for row in run(compared(document, op)))
            if got != want:
                wrong.append((op, document, got))
    return wrong


def test_the_groups_are_postgresqls(docker_postgres):
    con = psycopg2.connect(
        host=docker_postgres["host"],
        port=docker_postgres["port"],
        dbname=os.environ.get("PG_DATABASE", "provisa"),
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
    )
    groups = GROUPS + LONG_DECIMALS
    try:
        cur = con.cursor()
        cur.execute("CREATE TEMP TABLE docs (i integer, doc jsonb)")
        cur.executemany(
            "INSERT INTO docs VALUES (%s, %s)", [(i, text) for i, _, text in numbered(groups)]
        )
        cur.execute("INSERT INTO docs VALUES (-1, NULL)")

        def run(sql: str) -> list[tuple]:
            cur.execute(sql)
            return cur.fetchall()

        assert _wrong(groups, run) == []
    finally:
        con.close()


@pytest.mark.requires_trino
def test_on_trino(trino_conn):
    groups = GROUPS + LONG_DECIMALS
    rows = [f"({i}, JSON_PARSE({_literal(text)}))" for i, _, text in numbered(groups)]
    docs = f"WITH docs (i, doc) AS (VALUES {', '.join(rows)}, (-1, CAST(NULL AS JSON))) "

    def run(sql: str) -> list[tuple]:
        cursor = trino_conn.cursor()
        cursor.execute(docs + transpile(sql, "trino", generated=True))
        return cursor.fetchall()

    assert _wrong(groups, run) == []


@pytest.mark.requires_clickhouse
def test_on_clickhouse():
    import clickhouse_connect

    client = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        session_id="jsonb_equality",  # the temporary table is the session's
    )
    groups = GROUPS + LONG_DECIMALS
    client.command("CREATE TEMPORARY TABLE docs (i Int32, doc Nullable(String))")
    client.insert("docs", [[i, t] for i, _, t in numbered(groups)] + [[-1, None]])

    def run(sql: str) -> list[tuple]:
        return list(client.query(transpile(sql, "clickhouse", generated=True)).result_rows)

    assert _wrong(groups, run) == []
