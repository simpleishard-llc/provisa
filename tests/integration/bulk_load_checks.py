# Copyright (c) 2026 Kenneth Stott
# Canary: 4a2eaada-5bcd-452d-bde2-116c4c90e4fb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-586: a bulk load into a real source, through the pool its COPY ... FROM STDIN writes with."""

from __future__ import annotations

import pytest

from provisa.executor.drivers.row_load import RowsMayRemain
from provisa.executor.pool import SourceHandles, SourcePool


async def _count(pool: SourceHandles, source_id: str, named: str) -> int:
    counted = pool.bound(source_id, f"SELECT COUNT(*) AS n FROM {named}", ())
    ((count,),) = (await pool.execute(source_id, counted)).rows
    return int(count)


async def load_and_fail(
    pools: SourcePool,
    source_id: str,
    schema: str,
    table: str,
    columns: tuple[str, str],
    bad: list,
    *,
    whole: bool = True,
    count: int = 2500,
) -> None:
    """Load ``count`` rows with ``bad``, one the source refuses, last; then the same rows without
    it. ``whole``: the failed load leaves none behind, and its error is the source's own. Else the
    error says that rows may remain. The second load shows the connection is fit for use."""
    pool = pools.now("a test")  # REQ-1914: statements are sent through the sources' handles
    named = f'"{schema}"."{table}"'
    rows = [[str(n), f"r{n}"] for n in range(100, 100 + count)]
    before = await _count(pool, source_id, named)
    with pytest.raises(Exception) as failed:
        await pool.load(source_id, schema, table, columns, [*rows, bad])
    if whole:
        assert not isinstance(failed.value, RowsMayRemain)
        assert await _count(pool, source_id, named) == before
    else:
        assert isinstance(failed.value, RowsMayRemain)
        assert "may remain" in str(failed.value)
        return
    await pool.load(source_id, schema, table, columns, [*rows, ["99999", None]])
    assert await _count(pool, source_id, named) == before + count + 1
    last = pool.bound(
        source_id, f'SELECT "{columns[1]}" FROM {named} WHERE "{columns[0]}" IN (100, 99999)', ()
    )
    found = {row[0] for row in (await pool.execute(source_id, last)).rows}
    assert found == {"r100", None}
