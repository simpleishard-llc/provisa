# Copyright (c) 2026 SimpleIsHard LLC
# Canary: c721eb46-1d2a-4e66-bdca-455ff4abceb6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The RETURNING of an UPDATE ... FROM or DELETE ... USING reading a table of another source
(REQ-1366, REQ-039). The write is carried by its keys, read as a federated read; what RETURNING
reads of the other table is read with them, and answered for each row the write by key writes."""

# Requirements: REQ-1366, REQ-039

from __future__ import annotations

import pytest

from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, _route, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_fix_16 import _planned
from tests.unit.test_row_rule_table_names_review_15 import elsewhere  # noqa: F401
from tests.unit.test_rule_tables_outside_the_surface import _writable

_ALL = "id > 0"
_WRITES = {
    "update from": (
        "UPDATE sales.orders AS o SET note = 'x' FROM sales.payments AS p WHERE o.id = p.id "
        "RETURNING o.id, p.amount"
    ),
    "delete using": (
        "DELETE FROM sales.orders AS o USING sales.payments AS p WHERE o.id = p.id "
        "RETURNING o.id, p.amount"
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize("sql", list(_WRITES.values()), ids=list(_WRITES))
async def test_returning_reads_the_other_sources_table_through_the_key_read(
    elsewhere,  # noqa: F811
    sql,
    by,
):
    import sqlglot.expressions as exp

    from provisa.pgwire.keyed_writes import answer, writes

    _writable(elsewhere, _ALL, by)
    plan, _seen, _capture = await _planned(elsewhere, sql)
    assert plan.keyed_write is not None, plan.route_reason
    steps = plan.keyed_write[0]
    assert steps.read is not None and steps.brought, steps.write.sql(dialect="postgres")
    # The key read's rows: the key, an UPDATE's new value, what RETURNING reads beside (its key
    # match, then each value), then each value a write by key holds. Orders 1 and 2 are read; the
    # write by key writes order 2 alone (order 1 changed meanwhile).
    sets = len(steps.columns) if isinstance(steps.write, exp.Update) else 0

    def keyed(key: int) -> tuple:
        brought = [key if name.startswith("k") else 10 * key for name in steps.brought]
        return (key, *(["x"] * sets), *brought, *([None] * len(steps.held)))

    keys = [keyed(1), keyed(2)]
    assert writes(steps, keys)
    assert steps.over is not None
    written = [tuple(2 if c == "id" or c.endswith("w0") else "x" for c in steps.over.columns)]
    assert answer(steps, written, None, keys) == (["id", "amount"], [(2, 20)])
