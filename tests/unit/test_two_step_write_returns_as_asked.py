# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 269160e2-685a-4685-8c6e-263e6b5ac88d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A write led by WITH on a source that cannot run one is written in two steps (REQ-039), and,
not keyed, returns what the statement reads of the rows it writes (REQ-1366): a list over the
write's CTE is its RETURNING; a list over the CTE renamed by its alias is refused by name (V006)."""

# Requirements: REQ-039, REQ-1366

from __future__ import annotations

import pytest

from tests.unit.test_keyed_writes import _plan

_WRITE = "WITH w AS (UPDATE sales.orders SET region = 'east' WHERE id = 1 RETURNING id, region) "


@pytest.mark.asyncio
async def test_a_list_over_the_writes_cte_is_what_the_write_in_two_steps_returns():
    plan = await _plan(_WRITE + "SELECT id FROM w", two_steps=True, reads=[])
    assert plan is not None
    two = plan.keyed_write[0]
    assert two.read is None, "a write not keyed reads no keys"
    assert two.returned == ["id"], two.write.sql(dialect="postgres")


@pytest.mark.asyncio
async def test_a_list_over_the_writes_cte_renamed_by_its_alias_is_refused_by_name():
    with pytest.raises(PermissionError, match=r"\[V006\].*renaming their columns"):
        await _plan(_WRITE + "SELECT id FROM w AS x(region, id)", two_steps=True, reads=[])
