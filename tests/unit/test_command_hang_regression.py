# Copyright (c) 2026 Kenneth Stott
# Canary: 7a3b1c2d-4e5f-6a7b-8c9d-0e1f2a3b4c5d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Regression: acquire() + multiple fetch() on the request thread must not hang.

GET /data/rest/meta/commands/provisa.list_schemas spun forever (2026-12-03).
The route calls _build_catalog_tables_async which opens one acquire() context
and runs four fetch() calls inside it.  Each fetch() goes through _cancellable(),
which (after b6db7770bf) issues exec_driver_sql('SET LOCAL search_path ...') before
the actual statement.

This test reproduces the scenario on the request thread machinery (run_on_request_thread):
it runs acquire() + four fetch() calls on a request thread and asserts that the
coroutine completes rather than hanging.

A hang here would surface as the anyio timeout expiring.  The timeout is tight
(5 s) because a healthy route answers in milliseconds; a hanging one never answers."""

# Requirements: REQ-828, REQ-1929

from __future__ import annotations

import asyncio

import pytest

from provisa.core.database import Database
from provisa.core.environments import org_schema
from provisa.core.request_thread import RequestThreadPool, run_on_request_thread

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

_ORG = "default"

# A healthy request thread completes in <<1 s; 5 s is a generous budget that still
# catches a hang before the CI job times out.
_TIMEOUT = 5.0


def _db_with_search_path(control_plane) -> Database:
    """A Database backed by the control-plane engine with the org search_path set.

    Uses the plain (no -csearch_path URL option) engine so the ONLY source of
    scope is Database.search_path, applied by _cancellable() per statement —
    exactly as the production model_db works."""
    schema = org_schema(_ORG)
    engine = control_plane.engine()
    return Database(engine, name="hang-regression-test", search_path=schema, holds="state")


async def test_acquire_plus_four_fetches_on_request_thread_does_not_hang(control_plane):
    """acquire() + 4 fetch() calls on a request thread must complete, not hang.

    This is the exact pattern _build_catalog_tables_async uses: one acquire()
    context, four fetch() calls inside it, each going through _cancellable()
    which issues SET LOCAL search_path before the actual statement.

    Without the fix (or with a broken _cancellable / _session_statement
    interaction), the connection is left in an inconsistent state after the
    first few fetches and the RESET search_path in the acquire() finally block
    either blocks or the subsequent pool checkout deadlocks."""
    db = _db_with_search_path(control_plane)
    pool = RequestThreadPool(max_threads=2)

    async def _work() -> list:
        async with db.acquire() as conn:
            r1 = await conn.fetch(
                "SELECT id, domain_id, table_name FROM registered_tables "
                "WHERE NOT withdrawn AND NOT retired LIMIT 10"
            )
            r2 = await conn.fetch(
                "SELECT tc.table_id, tc.column_name FROM table_columns tc "
                "WHERE NOT tc.retired LIMIT 10"
            )
            r3 = await conn.fetch(
                "SELECT source_table_id FROM relationships "
                "WHERE target_table_id IS NOT NULL AND NOT retired LIMIT 10"
            )
            r4 = await conn.fetch("SELECT tag_id, object_type FROM tag_assignments LIMIT 10")
        return [r1, r2, r3, r4]

    result = await asyncio.wait_for(
        run_on_request_thread(_work, pool=pool),
        timeout=_TIMEOUT,
    )
    # Four lists of rows — the exact check is that we got here without hanging.
    assert len(result) == 4


async def test_repeated_acquire_cycles_on_request_thread_do_not_hang(control_plane):
    """Multiple acquire() cycles on the same pool do not accumulate state that hangs.

    If the connection is returned to the pool with an unexpected SA transaction
    state after the first acquire, the second checkout finds it in a dirty state
    and the SET LOCAL search_path / RESET search_path sequence deadlocks."""
    db = _db_with_search_path(control_plane)
    pool = RequestThreadPool(max_threads=2)

    async def _work() -> None:
        for _ in range(3):
            async with db.acquire() as conn:
                await conn.fetch("SELECT 1")
                await conn.fetch("SELECT 2")

    await asyncio.wait_for(
        run_on_request_thread(_work, pool=pool),
        timeout=_TIMEOUT,
    )
