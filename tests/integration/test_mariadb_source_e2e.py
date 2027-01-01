# Copyright (c) 2026 Kenneth Stott
# Canary: f394f5ad-d16f-4261-ac73-27f95dd04d47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: MariaDB as a named source read through the direct SourcePool (REQ-1097).

MariaDB is MySQL wire-compatible, so it reuses the aiomysql direct driver. The
harness auto-provisions the mariadb container (requires_mariadb marker →
docker-compose.test.yml). Seeds a table, reads it back through the pool.
"""

from __future__ import annotations

import os

import aiomysql  # pyright: ignore[reportMissingImports]
import pytest

from provisa.executor.pool import SourcePool

pytestmark = [pytest.mark.integration, pytest.mark.requires_mariadb, pytest.mark.asyncio]

_SID = "e2e-mariadb"


async def _seed(sql_statements: list[str]) -> None:
    # Seed via a direct autocommit connection — the read driver never commits (read path).
    conn = await aiomysql.connect(
        host="localhost",
        port=int(os.environ["MARIADB_PORT"]),
        db="provisa",
        user="root",
        password="provisa",
        autocommit=True,
    )
    try:
        async with conn.cursor() as cur:
            for stmt in sql_statements:
                await cur.execute(stmt)
    finally:
        conn.close()


@pytest.fixture
async def pool():
    await _seed(
        [
            "DROP TABLE IF EXISTS widgets",
            "CREATE TABLE widgets (id INT PRIMARY KEY, name VARCHAR(64))",
            "INSERT INTO widgets VALUES (1,'a'),(2,'b'),(3,'c')",
        ]
    )
    p = SourcePool()
    await p.add(
        source_id=_SID,
        source_type="mariadb",
        host="localhost",
        port=int(os.environ["MARIADB_PORT"]),
        database="provisa",
        user="root",
        password="provisa",
        made_at=0,
    )
    try:
        yield p
    finally:
        await p.close_all()
        await _seed(["DROP TABLE IF EXISTS widgets"])


async def test_mariadb_source_reads_through_pool(pool):
    assert pool.dialect_for(_SID) == "mysql"
    result = await pool.now("a test").execute(
        _SID, pool.bound(_SID, "SELECT id, name FROM widgets ORDER BY id", ())
    )
    assert result.column_names == ["id", "name"]
    assert result.rows == [(1, "a"), (2, "b"), (3, "c")]


async def test_mariadb_bulk_load_is_whole_or_not_at_all(pool):  # REQ-586
    from tests.integration.bulk_load_checks import load_and_fail

    await load_and_fail(pool, _SID, "provisa", "widgets", ("id", "name"), ["not a number", "x"])


async def test_a_bulk_load_of_a_table_with_no_transactions_says_rows_may_remain(pool):  # REQ-586
    from tests.integration.bulk_load_checks import load_and_fail

    await _seed(["ALTER TABLE widgets ENGINE=MyISAM"])
    await load_and_fail(
        pool, _SID, "provisa", "widgets", ("id", "name"), ["not a number", "x"], whole=False
    )


async def test_a_bulk_load_with_no_strict_mode_refuses_what_a_row_alone_is_refused(pool):
    """REQ-586: with no strict mode MySQL takes a NULL for a NOT NULL column in the second row of
    a statement, as an empty string, and refuses it in a statement of its own."""
    await _seed(["ALTER TABLE widgets MODIFY name VARCHAR(64) NOT NULL"])
    # The pool's idle connections are a stack: the load is lent the one given back here.
    handles = pool.now("a test")
    with handles.get(_SID)._borrow() as lent:
        lent.query(b"SET SESSION sql_mode = ''")
    with pytest.raises(Exception, match='null value in column "name"'):
        await handles.load(_SID, "provisa", "widgets", ("id", "name"), [["7", "a"], ["8", None]])
    result = await handles.execute(_SID, pool.bound(_SID, "SELECT COUNT(*) FROM widgets", ()))
    assert result.rows == [(3,)]
