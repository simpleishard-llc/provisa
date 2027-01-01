# Copyright (c) 2026 Kenneth Stott
# Canary: 2b57f365-f88b-4db1-8911-9666ba8bf0a6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Whether a PostgreSQL engine's copies, and what this worker knows of their indexes, are as the
start of a server ends with them (``tests.settled_main``)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from provisa.core import config_stamp, source_indexes
from provisa.federation import replica_state


async def copies_settled(state: Any) -> bool:
    """No copy of the bound org is being built or indexed, and this worker has read the indexes as
    recorded, here where it had not: its watcher would read them later, which ends the kept reads
    of those tables (``source_indexes.read_copies``)."""
    if state.federation_engine.dialect != "postgres":
        return True  # its reads are stated by no copy's indexes
    runtime = state._active_runtime()
    held = replica_state.replica_state
    async with runtime.tenant_db.acquire() as conn:
        copies = (
            await conn.execute_core(
                select(held.c.build_state, held.c.index_state).where(held.c.retired_at.is_(None))
            )
        ).fetchall()
    building = (replica_state.REQUESTED, replica_state.BUILDING)
    for copy in copies:
        if copy.build_state in building:
            return False
        if copy.index_state is not None and replica_state._left(copy.index_state):
            return False
    stored = (await config_stamp.read(runtime.tenant_db))[config_stamp.INDEXES]
    if runtime.index_stamp != stored:
        await source_indexes.read_copies(state)
    return runtime.index_stamp is not None and runtime.index_stamp >= stored
