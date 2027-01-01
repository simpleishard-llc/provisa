# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 6fd17954-8061-4ed1-aba8-5d5cb8677c6c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Row-rule review 18 (REQ-1366, amended 2026-12-17; REQ-039, REQ-2074).

A rule column is the same column however it is spelled -- unquoted in capitals, or by its
published name -- where the rule is qualified into the write's WHERE (fix 18), so it must be the
same column where the check reads the row an UPDATE leaves too. Otherwise an UPDATE that moves a
row out of the role's check is admitted: the WHERE finds the row by the rule, the check is never
evaluated against the new value, and the row is written outside the rule.

And a RETURNING reading another source on a write carried across sources by its keys is refused by
name (fix 18) when it reads that source through a CTE of the statement too; one that reads only the
target returns the list it asked for."""

# Requirements: REQ-1366, REQ-039, REQ-2074

from __future__ import annotations

import pytest

from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, _route, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_fix_16 import _planned
from tests.unit.test_row_rule_table_names_review_15 import elsewhere  # noqa: F401
from tests.unit.test_rule_tables_outside_the_surface import _writable
from tests.write_governance import admitted, write_governance


def _governance(rule: str, check: str | None = None):
    gov = write_governance({"sales.orders": (1, ["id", "region", "note"])}, rls={1: rule})
    gov.published = {1: {"order_region": "region"}}
    if check is not None:
        gov.write_grants[1]["update"]["check"] = check
    return gov


@pytest.mark.parametrize("rule", ["REGION = 'eu'", "Region = 'eu'", "order_region = 'eu'"])
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE sales.orders SET region = 'us' WHERE id = 1",
        "UPDATE sales.orders SET order_region = 'us' WHERE id = 1",
    ],
)
def test_an_update_leaving_the_read_rule_is_refused_however_the_rule_spells_the_column(rule, sql):
    """The role's read rule is its update grant's check (REQ-2074): spelled in capitals or by the
    published name, it still refuses a new value outside it, as ``region = 'eu'`` does."""
    gov = _governance(rule)
    with pytest.raises(PermissionError, match="outside role"):
        out = admitted(sql, gov)
        pytest.fail(f"the row leaves the rule {rule!r} and was admitted: {out}")


@pytest.mark.parametrize("check", ["REGION = 'eu'", "order_region = 'eu'"])
def test_an_update_leaving_the_grant_check_is_refused_however_the_check_spells_the_column(check):
    gov = _governance("TRUE", check)
    with pytest.raises(PermissionError, match="outside role"):
        out = admitted("UPDATE sales.orders SET region = 'us' WHERE id = 1", gov)
        pytest.fail(f"the row leaves the check {check!r} and was admitted: {out}")


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
async def test_a_returning_reading_another_source_through_a_cte_is_refused_by_name(
    elsewhere,  # noqa: F811
    by,
):
    _writable(elsewhere, "id IN (SELECT id FROM sales.payments)", by)
    with pytest.raises(PermissionError, match=r"RETURNING .* reads source\(s\) other"):
        plan, _seen, _capture = await _planned(
            elsewhere,
            "WITH c AS (SELECT amount FROM sales.payments) "
            "UPDATE sales.orders SET note = 'x' WHERE id > 0 "
            "RETURNING id, (SELECT max(amount) FROM c) AS top",
        )
        pytest.fail(f"answered with columns {plan.keyed_write[0].returned}")


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
async def test_a_returning_reading_only_the_target_returns_its_own_list(
    elsewhere,  # noqa: F811
    by,
):
    _writable(elsewhere, "id IN (SELECT id FROM sales.payments)", by)
    plan, _seen, _capture = await _planned(
        elsewhere,
        "UPDATE sales.orders SET note = 'x' WHERE id > 0 RETURNING id, (SELECT 1) AS one",
    )
    assert plan.keyed_write is not None, plan.route_reason
    from provisa.pgwire.keyed_writes import answer

    steps = plan.keyed_write[0]
    written = [tuple(1 if name == "id" else "x" for name in steps.returned)]
    assert answer(steps, written, None, None) == (["id", "one"], [(1, 1)])
