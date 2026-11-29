# Copyright (c) 2026 Kenneth Stott
# Canary: 0b8e4f27-3c61-4a9d-9e52-7d1f6a2c8b93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 on a real PostgreSQL: a control-plane advisory lock another session holds is waited for
only up to a bound, then refused by name with the holder the server lists; a block's lock ends with
the block; and the server names the sessions of this host doing work, which keep a VM from
suspending.

On cloud-dev, 2026-11-29, the sandbox VM suspended itself holding the org-schemas lock in a frozen
session, and the coordinator's boot waited on it for fifteen minutes."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import os
import random

import pytest
import sqlalchemy as sa

from provisa import vm_resume
from provisa.core.database import (
    AdvisoryLockTimeout,
    Database,
    control_plane_lock_connection,
    create_engine_from_url,
)

pytestmark = [pytest.mark.integration]

_URL = (
    f"postgresql+psycopg://{os.environ.get('PG_USER', 'provisa')}"
    f":{os.environ.get('PG_PASSWORD', 'provisa')}"
    f"@{os.environ.get('PG_HOST', 'localhost')}:{os.environ.get('PG_PORT', '5432')}"
    f"/{os.environ.get('PG_DATABASE', 'provisa')}"
)


@pytest.fixture
def engine():
    eng = create_engine_from_url(_URL)
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture
def key():
    return random.randint(1 << 40, 1 << 62)


@pytest.fixture
def frozen(engine, key):
    """Another node's session holding ``key`` and doing nothing more: its backend pid."""
    with control_plane_lock_connection(engine) as conn:
        conn.execute(sa.text(f"SELECT pg_advisory_lock({key})"))
        yield conn.execute(sa.text("SELECT pg_backend_pid()")).scalar()


def _holders(engine, key) -> list[int]:
    unsigned = key & 0xFFFFFFFFFFFFFFFF
    with engine.connect() as conn:
        return [
            row[0]
            for row in conn.execute(
                sa.text(
                    "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND objsubid = 1"
                    " AND classid = CAST(:hi AS oid) AND objid = CAST(:lo AS oid)"
                ),
                {"hi": unsigned >> 32, "lo": unsigned & 0xFFFFFFFF},
            )
        ]


def test_a_session_lock_is_refused_past_its_bound_naming_the_holder(engine, key, frozen):
    db = Database(engine, "test")

    async def _take():
        async with db.acquire() as conn:
            async with conn.advisory_lock(key, wait_s=0.5):
                raise AssertionError("taken while another session holds it")

    with pytest.raises(AdvisoryLockTimeout) as refused:
        asyncio.run(_take())
    assert f"pid {frozen} " in str(refused.value)
    assert _holders(engine, key) == [frozen]  # the waiter left nothing behind


def test_a_transaction_lock_is_refused_past_its_bound_naming_the_holder(engine, key, frozen):
    db = Database(engine, "test")

    async def _take():
        async with db.acquire() as conn:
            async with conn.transaction():
                await conn.advisory_xact_lock(key, wait_s=0.5)

    with pytest.raises(AdvisoryLockTimeout) as refused:
        asyncio.run(_take())
    assert f"pid {frozen} " in str(refused.value)


def test_a_transaction_lock_leaves_the_transactions_own_lock_timeout(engine, key):
    db = Database(engine, "test")

    async def _take():
        async with db.acquire() as conn:
            async with conn.transaction():
                before = await conn.fetchval("SHOW lock_timeout")
                await conn.advisory_xact_lock(key, wait_s=0.5)
                return before, await conn.fetchval("SHOW lock_timeout")

    before, after = asyncio.run(_take())
    assert after == before
    assert _holders(engine, key) == []  # released with its transaction


def test_a_polled_lock_is_refused_past_its_bound_naming_the_holder(engine, key, frozen):
    db = Database(engine, "test")

    async def _take():
        async with db.advisory_lock(key, wait_s=0.5):
            raise AssertionError("taken while another session holds it")

    with pytest.raises(AdvisoryLockTimeout) as refused:
        asyncio.run(_take())
    assert f"pid {frozen} " in str(refused.value)


def test_a_blocks_lock_ends_with_the_block(engine, key):
    db = Database(engine, "test")
    inside: list[list[int]] = []

    async def _take():
        async with db.acquire() as conn:
            async with conn.advisory_lock(key):
                inside.append(_holders(engine, key))

    asyncio.run(_take())
    assert len(inside[0]) == 1
    assert _holders(engine, key) == []


def test_a_session_of_this_host_holding_a_blocks_lock_keeps_the_vm_up(engine, key, frozen):
    busy = vm_resume.quiesce([engine])
    assert any(line.startswith(f"pid {frozen} ") for line in busy), busy
