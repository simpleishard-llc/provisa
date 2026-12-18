# Copyright (c) 2026 Kenneth Stott
# Canary: 574ff1db-9ec4-48a6-92dc-bd98e83f7950
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Row-rule review 16: an UPDATE or DELETE carried across sources by its keys (REQ-1366, amended
2026-12-17; REQ-039). The two steps are not one transaction, and the key read is a read: it may be
answered from a fresh copy of the target. So the write by key, which drops each term reading
another source, must still hold every row it writes to what the key read judged, and never write
a row twice."""

# Requirements: REQ-1366, REQ-039

from __future__ import annotations

import pytest

from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, _route, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_fix_16 import _planned
from tests.unit.test_row_rule_table_names_review_15 import elsewhere  # noqa: F401
from tests.unit.test_rule_tables_outside_the_surface import _writable

#: A rule reading a column of the target that is not its key, against a table of source ``other``.
_ON_REGION = "region IN (SELECT CAST(amount AS VARCHAR) FROM sales.payments)"

_WRITES = {
    "update": "UPDATE sales.orders SET note = 'x' WHERE id > 0",
    "delete": "DELETE FROM sales.orders WHERE id > 0",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize("op", list(_WRITES))
async def test_the_write_by_key_holds_the_target_columns_a_dropped_rule_reads(
    elsewhere,  # noqa: F811
    op,
    by,
):
    """The rule reads ``orders.region`` against ``payments`` of source ``other``. The key read
    applies it; the write by key drops it, since ``pg`` cannot read ``payments``. Between the
    steps the row's region can change (a concurrent write, or a key read answered from a copy of
    ``orders`` fresh under its TTL), so the write by key must still hold ``region`` to what the
    key read judged: otherwise it writes a row the rule no longer admits."""
    _writable(elsewhere, _ON_REGION, by)
    plan, _seen, _capture = await _planned(elsewhere, _WRITES[op])
    assert plan.keyed_write is not None, plan.route_reason
    steps = plan.keyed_write[0]
    assert "payments" in steps.read.sql().lower()
    written = steps.write.sql(dialect="postgres").lower()
    assert "payments" not in written, written
    assert "region" in written, (
        f"the write by key re-checks nothing of the dropped rule's target column: {written}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
async def test_a_write_carried_by_its_keys_never_changes_its_key(elsewhere, by):  # noqa: F811
    """Written by key in batches, a row whose key one statement changes can be matched again by a
    later one (or fail half written on a unique key): the WITH-led keyed path refuses it
    (``keyed_writes._keyed``), and so must the path that carries a write across sources."""
    _writable(elsewhere, "id IN (SELECT id FROM sales.payments)", by)
    with pytest.raises(PermissionError, match="key"):
        await _planned(elsewhere, "UPDATE sales.orders SET id = id + 100 WHERE id > 0")
