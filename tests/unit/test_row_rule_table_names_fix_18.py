# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 0afdd928-3627-44f6-928c-5e286f18f0af
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Row-rule fix 18 (REQ-1366, amended 2026-12-17; REQ-039): a rule column is the same column however
its unquoted name is spelled, as PostgreSQL and the save-time validator read it. Qualified to the
row, ``REGION`` stays the column ``region`` (not ``"REGION"``), so a write on one source does not
fail; and a RETURNING that reads another source on a write carried across sources by its keys is
refused by name, not answered with the target's served columns."""

# Requirements: REQ-1366, REQ-039

from __future__ import annotations

import pytest

from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, _route, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_fix_16 import _planned
from tests.unit.test_row_rule_table_names_review_15 import elsewhere  # noqa: F401
from tests.unit.test_rule_tables_outside_the_surface import _writable


def test_qualified_filter_keeps_an_unquoted_column_its_registered_name():
    from provisa.compiler.rls import qualified_filter, read_rule

    rule = read_rule("REGION = 'eu' AND Note IS NOT NULL")
    sql = qualified_filter(rule, "orders", {"region": "text", "note": "text"}).sql("postgres")
    assert '"orders"."region" = ' in sql, sql
    assert '"orders"."note" IS NOT NULL' in sql, sql
    assert "REGION" not in sql and "Note" not in sql, sql


def test_qualified_filter_keeps_a_quoted_column_as_written_when_registered():
    from provisa.compiler.rls import qualified_filter, read_rule

    rule = read_rule("\"Region\" = 'eu'")
    sql = qualified_filter(rule, "orders", {"Region": "text", "note": "text"}).sql("postgres")
    assert '"orders"."Region" = ' in sql, sql


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize(
    "sql",
    ["UPDATE sales.orders SET note = 'x' WHERE id > 0", "DELETE FROM sales.orders WHERE id > 0"],
)
async def test_a_single_source_write_reads_the_rule_column_by_its_registered_name(
    two,  # noqa: F811
    sql,
    by,
):
    _writable(two, "REGION = 'eu'", by)
    plan, _seen, _capture = await _planned(two, sql)
    assert plan.keyed_write is None, plan.route_reason
    governed = plan.governed_tree.sql(dialect="postgres")
    assert '"REGION"' not in governed, governed
    assert '"orders"."region" = ' in governed, governed


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE sales.orders SET note = 'x' WHERE id > 0 "
        "RETURNING id, (SELECT max(amount) FROM sales.payments) AS top",
        "DELETE FROM sales.orders WHERE id > 0 "
        "RETURNING (SELECT max(amount) FROM sales.payments) AS top",
    ],
)
async def test_a_returning_reading_another_source_is_refused_by_name(
    elsewhere,  # noqa: F811
    sql,
    by,
):
    _writable(elsewhere, "id IN (SELECT id FROM sales.payments)", by)
    with pytest.raises(PermissionError, match=r"RETURNING .* reads source\(s\) other"):
        await _planned(elsewhere, sql)
