# Copyright (c) 2026 Kenneth Stott
# Canary: c3a7b1e4-8f2d-4c95-b0e3-7d6a9f2c1b85
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""read_alone must apply the org search_path even when the connection is in
autocommit mode and the URL carries no embedded search_path option (REQ-828).

psycopg3 in autocommit mode runs each driver call as its own implicit
transaction.  SET LOCAL search_path issued before the SELECT would apply only
to its own implicit transaction and be gone before the SELECT runs.  The fix
(database.py _cancellable) must use a session-level SET when autocommit is on;
acquire() resets it on checkin so it never leaks to another checkout."""

# Requirements: REQ-828, REQ-2176

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from provisa.core.database import Database
from provisa.core.environments import org_schema
from provisa.core.schema_org import graph_sessions

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

_ORG = "default"


def _db_without_url_search_path(control_plane) -> tuple[Database, str]:
    """Return a Database whose URL carries NO embedded search_path option.

    control_plane.org() embeds -csearch_path in the URL so every connection is
    already scoped — masking the autocommit bug.  Here we use the plain engine
    URL so the ONLY source of scope is Database.search_path, applied by
    _cancellable() / transaction()."""
    schema = org_schema(_ORG)
    engine = control_plane.engine()
    return Database(engine, name="read-alone-test", search_path=schema, holds="state"), schema


async def test_read_alone_reaches_org_schema_without_url_search_path(control_plane):
    """read_alone must SELECT from the org schema even when the URL has no
    embedded search_path (the production configuration).

    Without the fix, SET LOCAL search_path issued in _cancellable() applies
    only to its own autocommit implicit transaction and is gone before the
    SELECT runs; the SELECT then queries public and raises
      relation "graph_sessions" does not exist."""
    db, _schema = _db_without_url_search_path(control_plane)
    async with db.acquire() as conn:
        rows = (await conn.read_alone(select(func.count()).select_from(graph_sessions))).all()
    assert rows == [(0,)]
