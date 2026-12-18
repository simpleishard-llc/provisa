# Copyright (c) 2026 Kenneth Stott
# Canary: c344d159-493d-4e93-a937-a59336fb6edc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: SQL Server as a named source read through the direct SourcePool (REQ-1097).

The harness auto-provisions the sqlserver container (requires_sqlserver marker →
docker-compose.test.yml). Seeds a table, reads it back through the pool.
"""

from __future__ import annotations

import os

import pytest

from provisa.executor.pool import SourcePool

# pyodbc links libodbc (unixODBC) at import; on a host without it the import raises. Use
# importorskip so an absent unixODBC yields a clean module skip, never a collection error
# that breaks the whole suite.
pyodbc = pytest.importorskip("pyodbc", reason="pyodbc/unixODBC not available")

pytestmark = [pytest.mark.integration, pytest.mark.requires_sqlserver, pytest.mark.asyncio]

_SID = "e2e-sqlserver"


def _seed(sql_statements: list[str]) -> None:
    # Seed via a direct autocommit connection — the read driver never commits (read path).
    conn = pyodbc.connect(
        "DRIVER={ODBC Driver 18 for SQL Server};"
        f"SERVER=localhost,{os.environ['SQLSERVER_PORT']};"
        "UID=sa;PWD=Provisa_2026!;Encrypt=yes;TrustServerCertificate=yes",
        autocommit=True,
    )
    try:
        cur = conn.cursor()
        for stmt in sql_statements:
            cur.execute(stmt)
    finally:
        conn.close()


@pytest.fixture
async def pool():
    _seed(
        [
            "IF OBJECT_ID('widgets', 'U') IS NOT NULL DROP TABLE widgets",
            "CREATE TABLE widgets (id INT PRIMARY KEY, name NVARCHAR(64))",
            "INSERT INTO widgets VALUES (1,'a'),(2,'b'),(3,'c')",
        ]
    )
    p = SourcePool()
    await p.add(
        source_id=_SID,
        source_type="sqlserver",
        host="localhost",
        port=int(os.environ["SQLSERVER_PORT"]),
        database="master",
        user="sa",
        password="Provisa_2026!",
        made_at=0,
    )
    try:
        yield p
    finally:
        await p.close_all()
        _seed(["IF OBJECT_ID('widgets', 'U') IS NOT NULL DROP TABLE widgets"])


async def test_sqlserver_source_reads_through_pool(pool):
    assert pool.dialect_for(_SID) == "tsql"
    result = await pool.now("a test").execute(
        _SID, pool.bound(_SID, "SELECT id, name FROM widgets ORDER BY id", ())
    )
    assert result.column_names == ["id", "name"]
    assert result.rows == [(1, "a"), (2, "b"), (3, "c")]


async def test_sqlserver_bulk_load_is_whole_or_not_at_all(pool):  # REQ-586
    from tests.integration.bulk_load_checks import load_and_fail

    await load_and_fail(pool, _SID, "dbo", "widgets", ("id", "name"), ["not a number", "x"])
