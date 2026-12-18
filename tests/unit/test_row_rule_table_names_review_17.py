# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 6d05380f-81b1-4454-ba0f-8e41d707d4af
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Row-rule review 17: the write carried across sources by its keys holds each target column a
term it drops reads (REQ-1366, amended 2026-12-17; REQ-039). A column is the same column however
its unquoted name is spelled: PostgreSQL folds it, the save-time validator folds it
(``cte_utils.relation_gives``), and the federated key read resolves it. So the hold must find it
too, or a rule spelled ``REGION`` is dropped from the write by key with nothing held, and a row the
rule no longer admits is written."""

# Requirements: REQ-1366, REQ-039

from __future__ import annotations

import pytest

from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, _route, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_fix_16 import _planned
from tests.unit.test_row_rule_table_names_review_15 import elsewhere  # noqa: F401
from tests.unit.test_rule_tables_outside_the_surface import _writable

#: The review-16 rule, its target column written in capitals (unquoted: the column ``region``).
_ON_REGION = "REGION IN (SELECT CAST(amount AS VARCHAR) FROM sales.payments)"

_WRITES = {
    "update": "UPDATE sales.orders SET note = 'x' WHERE id > 0",
    "delete": "DELETE FROM sales.orders WHERE id > 0",
    # Keyed by stage 2 (its own WHERE reads another source in a subquery).
    "keyed update": (
        "UPDATE sales.orders SET note = 'x' WHERE note IN (SELECT 'a' FROM sales.payments)"
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize("op", list(_WRITES))
async def test_a_dropped_rule_term_holds_its_column_whatever_its_letter_case(
    elsewhere,  # noqa: F811
    op,
    by,
):
    _writable(elsewhere, _ON_REGION, by)
    plan, _seen, _capture = await _planned(elsewhere, _WRITES[op])
    assert plan.keyed_write is not None, plan.route_reason
    steps = plan.keyed_write[0]
    assert "payments" in steps.read.sql().lower()
    written = steps.write.sql(dialect="postgres")
    assert "payments" not in written.lower(), written
    assert steps.held == ["region"], (
        f"the rule's term reading orders.region (spelled REGION) was dropped from the write by key "
        f"with nothing held: held={steps.held}, write: {written}"
    )
    assert '"orders"."region" IS NOT DISTINCT FROM' in written, written


def test_kept_where_holds_a_column_named_in_another_case():
    """At the unit: a dropped term naming the target's ``region`` as ``REGION`` holds ``region``,
    by its registered name."""
    import sqlglot

    from provisa.pgwire.keyed_writes import kept_where, split

    steps = split(
        sqlglot.parse_one(
            "UPDATE orders SET note = 'x' WHERE id > 0 AND REGION IN (SELECT r FROM payments)",
            read="postgres",
        ),
        ["id"],
    )
    kept_where(steps, lambda t: "payments" not in t.sql().lower(), {"id", "region", "note"})
    assert steps.held == ["region"]
    written = steps.write.sql(dialect="postgres")
    assert '"orders"."region" IS NOT DISTINCT FROM' in written, written
