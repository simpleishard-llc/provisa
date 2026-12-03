# Copyright (c) 2026 Kenneth Stott
# Canary: a4f9b2e1-7c3d-4f86-b0a2-9e5c8d3f1a74
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PgBouncer transaction-pooling: search_path set as a session-level statement in acquire()
is wiped by DISCARD ALL before the caller's first transaction begins.  Every transaction and
every standalone statement must reach the org schema even when the connection's session-level
search_path has been reset between acquire() and the work."""

# Requirements: REQ-828 (control-plane store behind PgBouncer in transaction mode)

from __future__ import annotations

import pytest

from provisa.core.database import Database
from provisa.core.environments import org_schema

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

_ORG = "default"


def _db_without_url_search_path(control_plane) -> tuple[Database, str]:
    """Return a Database whose URL carries NO search_path option.

    control_plane.org() embeds the schema in the connection URL
    (``?options=-csearch_path=...``), which means every new connection is
    already scoped — masking the PgBouncer reset.  Here we use the plain URL
    so the only source of scope is Database.search_path, which _session_statement
    sets as a session-level statement.  DISCARD ALL (simulated below) wipes it."""
    schema = org_schema(_ORG)
    engine = control_plane.engine()  # plain URL, no -csearch_path option
    return Database(engine, name="pgbouncer-test", search_path=schema), schema


async def test_transaction_sees_org_schema_after_pgbouncer_session_reset(control_plane):
    """conn.transaction() must set search_path inside the transaction.

    Without the fix, search_path reset between acquire() and transaction() leaves
    the connection pointing at the role's default schema (public), and an unqualified
    UPDATE / SELECT on an org-schema table raises
      relation "pgbouncer_probe" does not exist."""
    db, schema = _db_without_url_search_path(control_plane)

    with control_plane.engine().begin() as raw:
        raw.exec_driver_sql(f'CREATE TABLE IF NOT EXISTS "{schema}".pgbouncer_probe (val integer)')
        raw.exec_driver_sql(f'DELETE FROM "{schema}".pgbouncer_probe')
        raw.exec_driver_sql(f'INSERT INTO "{schema}".pgbouncer_probe VALUES (42)')

    async with db.acquire() as conn:
        # Simulate PgBouncer's server_reset_query = DISCARD ALL:
        # The session-level SET search_path issued by acquire() is wiped here,
        # exactly as PgBouncer resets the server connection after releasing it.
        conn._sc.exec_driver_sql("RESET search_path")
        conn._sc.commit()

        # This transaction must still reach the org schema despite the reset above.
        async with conn.transaction():
            rows = await conn.fetch("SELECT val FROM pgbouncer_probe")

    assert [dict(r) for r in rows] == [{"val": 42}]


async def test_standalone_statement_sees_org_schema_after_pgbouncer_session_reset(control_plane):
    """A standalone fetchval outside transaction() must also reach the org schema
    even when the session search_path was reset (simulating PgBouncer DISCARD ALL)."""
    db, schema = _db_without_url_search_path(control_plane)

    with control_plane.engine().begin() as raw:
        raw.exec_driver_sql(f'CREATE TABLE IF NOT EXISTS "{schema}".pgbouncer_probe (val integer)')

    async with db.acquire() as conn:
        # Simulate PgBouncer's server_reset_query = DISCARD ALL
        conn._sc.exec_driver_sql("RESET search_path")
        conn._sc.commit()

        # Standalone statement (outside explicit transaction) must still see the org schema.
        result = await conn.fetchval("SELECT count(*) FROM pgbouncer_probe")

    assert isinstance(result, int)
