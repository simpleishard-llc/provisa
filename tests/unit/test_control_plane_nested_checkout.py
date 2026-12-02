# Copyright (c) 2026 Kenneth Stott
# Canary: cbd5fd34-65c3-411c-a2be-7d37fe398cdd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1900, REQ-2006: a checkout taken while a control-plane connection is already held goes
through the pool gate, or reuses the held connection.

On a pool of 2 with both connections held, a nested checkout from the engine itself skipped the
gate: it waited on SQLAlchemy's own pool and failed with "QueuePool limit ... timeout", and two
holders each taking one deadlocked the pool. Work that belongs to the holder's transaction now runs
on the held connection; a separate checkout waits on the gate and is refused as ``PoolBusy``.
"""

# Requirements: REQ-1900, REQ-2006

from __future__ import annotations

import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.pool import QueuePool

from provisa.core import database, deployment_settings
from provisa.core.org_registry_view import reconcile_grant_columns


def _pool_of_two(tmp_path: Path) -> database.Database:
    # pool_timeout bounds SQLAlchemy's own wait, which only an ungated checkout reaches.
    engine = create_engine(
        f"sqlite:///{tmp_path / 'plane.db'}",
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=1,
        pool_timeout=1,
    )
    return database.Database(engine, "model")


async def test_a_nested_reconcile_reuses_the_held_connection(tmp_path: Path) -> None:
    db = _pool_of_two(tmp_path)
    async with db.acquire(), db.acquire() as held:
        started = time.monotonic()
        await reconcile_grant_columns(held, ["main"])
        assert time.monotonic() - started < 1
    with db.engine.connect() as check:
        assert "user_role_assignments" in inspect(check).get_table_names()


async def test_a_nested_separate_checkout_waits_on_the_gate(tmp_path: Path) -> None:
    db = _pool_of_two(tmp_path)
    async with db.acquire(), db.acquire():
        with database.checkout_wait(0.2), pytest.raises(database.PoolBusy):
            deployment_settings.write(db, {"k": 1}, updated_by="test")
