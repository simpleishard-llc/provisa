# Copyright (c) 2026 Kenneth Stott
# Canary: 322949da-9771-4c05-b644-fa4fdc2ba0bf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The background reader's statements on the replica records are one statement each, however many
replicas a pass is about (REQ-2149, REQ-2404).

The control plane's engine keeps each statement it has compiled, by its shape. Written with a test
for each replica, the reader's had a shape for every number of replicas read lately, up to
``READ_BATCH`` of them, and a worker kept each one: more objects the more replicas it read."""

# Requirements: REQ-2149, REQ-2404

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.federation import replica_state
from provisa.federation.replica_state import RetryPolicy, replica_key

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class _Conn:
    """A control-plane connection to a ``dialect`` store that keeps each statement it is given."""

    def __init__(self, dialect: str) -> None:
        self.capabilities = SimpleNamespace(dialect=dialect)
        self.statements: list = []

    async def execute_core(self, statement):
        self.statements.append(statement)
        return SimpleNamespace(fetchall=lambda: [], rowcount=0)


def _keys(count: int) -> list:
    return [replica_key("src", "public", f"t{n}", for_region=None) for n in range(count)]


def _shapes(statements: list) -> set:
    """What an engine keeps a compiled statement by."""
    return {statement._generate_cache_key().key for statement in statements}


@pytest.mark.parametrize("dialect", ["postgresql", "sqlite"])
async def test_rereading_any_number_of_records_is_one_statement(dialect):
    conn = _Conn(dialect)
    for count in (1, 2, 3, 50):
        await replica_state.read_many(conn, _keys(count))
    assert len(conn.statements) == 4
    assert len(_shapes(conn.statements)) == 1


@pytest.mark.parametrize("dialect", ["postgresql", "sqlite"])
async def test_asking_for_any_number_of_refreshes_is_one_statement(dialect):
    conn = _Conn(dialect)
    for count in (1, 2, 3, 50):
        await replica_state.request_refreshes(
            conn, _keys(count), retry=RetryPolicy(interval=30, ceiling=600)
        )
    assert len(conn.statements) == 4
    assert len(_shapes(conn.statements)) == 1
