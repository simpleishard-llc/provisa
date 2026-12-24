# Copyright (c) 2026 Kenneth Stott
# Canary: 15f1bb0c-c244-444d-ac15-9e39b8eea926
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A cancelled text search leaves no statement running on a real database (REQ-2282, SEARCH STREAMS
BY DATABASE): the quick source's hits arrive, the search is closed while the slow source's
statement runs, and PostgreSQL's own list of statements no longer holds it."""

# Requirements: REQ-2282, REQ-1905

from __future__ import annotations

import asyncio
import tempfile
import time
from contextlib import aclosing

import pytest
from sqlglot import exp

from tests.integration.test_pg_direct_stream_deadline import _driver

pytestmark = [pytest.mark.integration]

pgserver = pytest.importorskip("pixeltable_pgserver")
psycopg = pytest.importorskip("psycopg")


@pytest.fixture(scope="module")
def pg_dsn():
    dsn = pgserver.get_server(tempfile.mkdtemp(prefix="provisa_search_cancel_")).get_uri()
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("CREATE VIEW quick_notes AS SELECT 1 AS id, 'a late payment' AS body")
        conn.execute(
            "CREATE VIEW slow_notes AS SELECT 1 AS id, 'a late payment' AS body "
            "WHERE pg_sleep(60)::text IS NOT NULL"
        )
    yield dsn


def _column(table: str, source: str):
    from provisa.vector.text_embedding import Companion
    from provisa.vector.text_search import SearchColumn

    return SearchColumn(
        companion=Companion(1, "sales", table, "body"),
        domain="sales",
        table=table,
        column="body",
        table_ref=exp.table_(table, quoted=True),
        column_sql=exp.column("body", quoted=True),
        key_sql=(exp.column("id", quoted=True),),
        state="faked",  # by keyword alone: no vector is read
        source=source,
    )


def _slow_statements(dsn: str) -> int:
    with psycopg.connect(dsn, autocommit=True) as conn:
        (count,) = conn.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE state = 'active' "
            "AND query LIKE '%slow_notes%' AND pid <> pg_backend_pid()"
        ).fetchone()
    return count


async def _until(dsn: str, count: int) -> None:
    ends = time.monotonic() + 10
    while (running := _slow_statements(dsn)) != count:
        assert time.monotonic() < ends, f"{running} statements running, not {count}"
        await asyncio.sleep(0.05)


async def test_a_cancelled_search_leaves_no_statement_running(pg_dsn):
    from provisa.executor.drivers.postgresql import PostgreSQLDriver
    from provisa.vector.text_search import stream
    from tests.bound_statements import authored

    drivers = {"quick": await _driver(pg_dsn), "slow": await _driver(pg_dsn)}

    async def read(sql: str) -> list[tuple]:
        driver = drivers["slow" if "slow_notes" in sql else "quick"]
        result = await driver.execute(authored(sql, "postgres", PostgreSQLDriver.bind_style))
        return [tuple(r) for r in result.rows]

    try:
        async with aclosing(
            stream(
                "late payment",
                [_column("slow_notes", "slow"), _column("quick_notes", "quick")],
                3,
                store=None,  # type: ignore[arg-type]  # no vector is read
                model_id="",
                question_vector=[],
                read=read,
                seconds=50,
                corrected={},  # both words are typed as the rows spell them
            )
        ) as sources:
            first = await anext(sources)
            assert first.source == "quick"
            assert [h["row_key"] for h in first.hits] == ["1"]
            await _until(pg_dsn, 1)
        await _until(pg_dsn, 0)
    finally:
        for driver in drivers.values():
            await driver.close()
