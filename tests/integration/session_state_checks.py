# Copyright (c) 2027 Kenneth Stott
# Canary: c51c8358-c4a7-431f-86e2-4ecfcca5fed0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a source's pooled connection is given back as it was opened, and is lent again."""

from __future__ import annotations

from provisa.executor.drivers.postgresql import PostgreSQLDriver
from provisa.executor.pool import SourcePool


async def lent_as_it_was_opened(pools: SourcePool, source_id: str) -> None:
    """A setting a statement leaves is undone for the next, on the connections already open: the
    server takes every statement that undoes it."""
    pool = pools.now("a test")  # REQ-1914
    driver = pool.get(source_id)
    assert isinstance(driver, PostgreSQLDriver)

    async def one(sql: str) -> object:
        ((value,),) = (await pool.execute(source_id, pool.bound(source_id, sql, ()))).rows
        return value

    zone = "SELECT current_setting('TimeZone') AS z"
    opened = await one(zone)
    connections = driver._require_pool().get_stats()["connections_num"]
    for _ in range(5):
        left = await one("SELECT set_config('TimeZone', 'Asia/Tokyo', false) AS z")
        assert left == "Asia/Tokyo" != opened
        assert await one(zone) == opened
    assert driver._require_pool().get_stats()["connections_num"] == connections
