# Copyright (c) 2026 Kenneth Stott
# Canary: 0f41aa30-499d-401a-82f0-c406d92a6ab1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: CockroachDB as a named source read through the direct SourcePool (REQ-1097).

CockroachDB is Postgres wire-compatible, so it reuses the asyncpg direct driver
(_make_pg). The harness auto-provisions the cockroachdb container (requires_cockroachdb
marker -> docker-compose.test.yml). Seeds a table, reads it back through the pool.
"""

from __future__ import annotations

import os

import asyncpg
import pytest

from provisa.executor.pool import SourcePool

pytestmark = [pytest.mark.integration, pytest.mark.requires_cockroachdb, pytest.mark.asyncio]

_SID = "e2e-cockroachdb"


async def _seed(sql_statements: list[str]) -> None:
    # Seed via a direct connection (asyncpg autocommits by default) — the read driver
    # never commits (read path).
    conn = await asyncpg.connect(
        host="localhost",
        port=int(os.environ["COCKROACHDB_PORT"]),
        database="defaultdb",
        user="root",
        password="",
    )
    try:
        for stmt in sql_statements:
            await conn.execute(stmt)
    finally:
        await conn.close()


@pytest.fixture
async def pool():
    await _seed(
        [
            "DROP TABLE IF EXISTS widgets",
            "CREATE TABLE widgets (id INT PRIMARY KEY, name STRING)",
            "INSERT INTO widgets VALUES (1,'a'),(2,'b'),(3,'c')",
        ]
    )
    p = SourcePool()
    await p.add(
        source_id=_SID,
        source_type="cockroachdb",
        host="localhost",
        port=int(os.environ["COCKROACHDB_PORT"]),
        database="defaultdb",
        user="root",
        password="",
        made_at=0,
    )
    try:
        yield p
    finally:
        await p.close_all()
        await _seed(["DROP TABLE IF EXISTS widgets"])


async def test_cockroachdb_source_reads_through_pool(pool):
    # REQ-950/REQ-1755: a wire-compatible RDB uses its base wire's SQLGlot dialect.
    assert pool.dialect_for(_SID) == "postgres"
    result = await pool.now("a test").execute(
        _SID, pool.bound(_SID, "SELECT id, name FROM widgets ORDER BY id", ())
    )
    assert result.column_names == ["id", "name"]
    assert result.rows == [(1, "a"), (2, "b"), (3, "c")]


async def test_cockroachdb_bulk_load_is_whole_or_not_at_all(pool):  # REQ-586
    from tests.integration.bulk_load_checks import load_and_fail

    await load_and_fail(pool, _SID, "public", "widgets", ("id", "name"), ["not a number", "x"])


async def test_a_cockroachdb_function_is_called_as_the_command_registers_it(pool):  # REQ-870
    from tests.integration.source_function_checks import CREATED, DROPPED, call_source_functions

    await _seed([*DROPPED, *CREATED])
    try:
        await call_source_functions(pool, _SID)
    finally:
        await _seed(DROPPED)


async def test_cockroachdb_connection_is_lent_as_it_was_opened(pool):  # REQ-2404
    from tests.integration.session_state_checks import lent_as_it_was_opened

    await lent_as_it_was_opened(pool, _SID)
