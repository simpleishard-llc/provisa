# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2e9a41-3b5d-4f86-a0e1-9d4b6c2f8e17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An acquire scopes its connection to the org's search path and resets it on release.

search_path is applied transaction-locally (SET LOCAL) at the start of every server
transaction rather than as a session-level statement (REQ-828): with PgBouncer in
transaction mode the session-level SET would be wiped by DISCARD ALL before the caller's
first transaction begins.  SET LOCAL is issued once per transaction(), and once per
standalone statement via _cancellable() — both run while the server connection is held.

A read made on every request (REQ-2176's graph-session row) reads outside any transaction:
it is sent alone, in autocommit, one round trip.  The connection is back in its transactional
mode for every other statement."""

# Requirements: REQ-2176

from __future__ import annotations

import pytest
from sqlalchemy import event, func, select

from provisa.core.schema_org import graph_sessions

pytestmark = [pytest.mark.asyncio(loop_scope="session")]


@pytest.fixture
def sent(control_plane):
    """The org handle and every statement sent on it, with whether autocommit was on for it."""
    db = control_plane.org(holds="state")
    statements: list[tuple[str, bool]] = []

    def seen(conn, _cursor, statement, _params, _context, _many):
        statements.append((statement, conn.connection.driver_connection.autocommit))

    event.listen(db.engine, "before_cursor_execute", seen)
    yield db, statements
    event.remove(db.engine, "before_cursor_execute", seen)


async def test_the_search_path_is_applied_and_reset_on_release(sent):
    """search_path is applied as SET LOCAL (non-autocommit) inside every server transaction,
    and the connection's session search_path is reset on release (RESET search_path, autocommit)
    so the next acquire starts from the role's default."""
    db, statements = sent
    async with db.acquire() as conn:
        assert await conn.fetchval("SELECT current_schema()") == db.search_path
    # SET LOCAL is transaction-scoped, NOT sent as an autocommit session statement (REQ-828).
    assert (f'SET search_path TO "{db.search_path}"', True) not in statements
    assert (f'SET LOCAL search_path TO "{db.search_path}"', False) in statements
    # The session search_path is still reset on release so the pool starts clean next time.
    assert ("RESET search_path", True) in statements


async def test_a_read_alone_is_sent_in_autocommit_and_the_next_statement_is_not(sent):
    db, statements = sent
    async with db.acquire() as conn:
        rows = (await conn.read_alone(select(func.count()).select_from(graph_sessions))).all()
        assert rows == [(0,)]
        statements.clear()
        async with conn.transaction():
            assert await conn.fetchval("SELECT 1") == 1
            assert conn._sc.connection.driver_connection.info.transaction_status.name == "INTRANS"
    # transaction() issues SET LOCAL search_path first (REQ-828), then the user SQL.
    # Both are non-autocommit: they share the same implicit server transaction.
    assert statements[0] == (f'SET LOCAL search_path TO "{db.search_path}"', False)
    assert statements[1] == ("SELECT 1", False)


async def test_a_read_alone_inside_a_transaction_is_refused(sent):
    db, _statements = sent
    async with db.acquire() as conn:
        async with conn.transaction():
            with pytest.raises(AssertionError, match="outside a transaction"):
                await conn.read_alone(select(func.count()).select_from(graph_sessions))
