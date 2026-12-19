# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 269160e2-685a-4685-8c6e-263e6b5ac88d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A write led by WITH on a source that cannot run one is written in two steps (REQ-039), and
answers a list over the write's CTE as PostgreSQL does (lead decision 2026-12-19): the columns
asked for, and, renamed by its alias (``FROM w AS x(a, b)``), the renamed columns."""

# Requirements: REQ-039, REQ-1366

from __future__ import annotations

import pytest
import sqlglot.expressions as exp

from tests.unit.test_keyed_writes import _plan

_WRITE = "WITH w AS (UPDATE sales.orders SET region = 'east' WHERE id = 1 RETURNING id, region) "


def _returned(plan) -> list[tuple[str, list[str]]]:
    """Each item the write returns: its name and the columns it reads."""
    returning = plan.keyed_write[0].write.args["returning"]
    return [
        (e.alias_or_name, [c.name for c in e.find_all(exp.Column)]) for e in returning.expressions
    ]


@pytest.mark.asyncio
async def test_a_list_over_the_writes_cte_renamed_by_its_alias_reads_the_renamed_columns():
    # ``x(region, id)``: w's first column, id, is read as region; its second, region, as id.
    plan = await _plan(_WRITE + "SELECT id FROM w AS x(region, id)", two_steps=True, reads=[])
    assert _returned(plan) == [("id", ["region"])]
    assert plan.keyed_write[0].over is None


@pytest.mark.asyncio
async def test_a_list_over_the_writes_cte_renamed_in_part_reads_the_rest_by_name():
    plan = await _plan(_WRITE + "SELECT x.n, region FROM w AS x(n)", two_steps=True, reads=[])
    assert _returned(plan) == [("n", ["id"]), ("region", ["region"])]


@pytest.mark.asyncio
async def test_a_plain_list_returns_only_the_columns_asked():
    plan = await _plan(_WRITE + "SELECT id FROM w", two_steps=True, reads=[])
    assert _returned(plan) == [("id", ["id"])]
    assert plan.keyed_write[0].over is None


@pytest.mark.asyncio
async def test_a_renamed_alias_naming_more_columns_than_returned_is_refused_by_name():
    with pytest.raises(PermissionError, match=r"\[V006\]"):
        await _plan(_WRITE + "SELECT a FROM w AS x(a, b, c)", two_steps=True, reads=[])
