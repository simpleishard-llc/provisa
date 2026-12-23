# Copyright (c) 2026 Kenneth Stott
# Canary: 4f1c8a62-9d37-4b05-8e21-7a6d3c0b9e58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The authorization for the SQL an admin handler runs on the engine (REQ-1760, REQ-2302).

The handler is behind the admin gate (each one is proven gated by test_admin_routes_gated). A
catalog read carries the catalog-read authorization, so the engine refuses it if it reads
anything but the catalog; a maintenance statement (ANALYZE) carries the system's, pinned to the one
statement. Either is recorded with the acting admin — the authenticated user and the role they act
as — so the record shows who had it run."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from provisa.federation.execution_auth import catalog_read_auth, system_auth


@contextmanager
def _recorded(reason: str, sql: str, state: Any) -> Iterator[None]:
    """Record ``sql``, which the block runs, against the acting admin: before it runs; and at
    Guaranteed (REQ-2410) its start before it runs, and how it ended after. With no authenticated
    caller bound there is no admin to record, and the call is refused."""
    from provisa.audit.context import current_audit_identity
    from provisa.audit.pipeline import PendingAudit, enqueue_audit
    from provisa.audit.start import begin_started
    from provisa.core.request_context import current_acting_role

    identity = current_audit_identity()
    role = current_acting_role.get()
    if identity is None or not role:
        raise PermissionError(f"{reason}: engine SQL runs for an acting admin, and none is bound")
    pending = begin_started(
        PendingAudit(
            user_id=identity.user_id,
            surface=identity.surface,
            role_id=role,
            query_text=sql,
            language="sql",
            table_ids=[],
            started=time.monotonic(),
            model_stamp=state.model_stamp,
            enforced={"system": reason},
            kind="admin",
        ),
        state,
    )
    if pending.start is None:
        enqueue_audit(pending, 200, state, route="engine")
        yield
        return
    status = 500
    try:
        yield
        status = 200
    finally:
        enqueue_audit(pending, status, state, route="engine")


async def run_admin_catalog_sql(state: Any, engine: Any, sql: str, reason: str) -> Any:
    """Run an admin handler's catalog read ``sql`` (the engine's own SQL) on ``engine``, read once
    and written from its tree for the engine's driver (REQ-913)."""
    statement = engine.bound(engine.authored(sql), ())
    with _recorded(reason, statement.text, state):
        return await engine.execute_engine(statement, authorization=catalog_read_auth(reason))


async def run_admin_maintenance_sql(state: Any, engine: Any, sql: str, reason: str) -> Any:
    """Run an admin handler's maintenance ``sql`` (the engine's own SQL, ANALYZE) on ``engine``,
    as :func:`run_admin_catalog_sql` does but as the system's work, pinned to the statement."""
    statement = engine.bound(engine.authored(sql), ())
    with _recorded(reason, statement.text, state):
        return await engine.execute_engine(
            statement, authorization=system_auth(reason, statement.text)
        )
