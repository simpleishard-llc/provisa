# Copyright (c) 2026 SimpleIsHard LLC
# Canary: e3378d92-9660-4fa8-8d77-f5382106536e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Row-rule review 19 (REQ-1366, amended 2026-12-17; REQ-039).

A write carried across sources by its keys returns the RETURNING list the statement asked for, read
over the rows it writes (fix 19). A statement that reads those rows in a query of its own -- a
join, a filter, a grouping, a limit, a set operation, a derived table, or no read of them at all --
is not that list: the maintainer's decision is that it is refused by name, never answered with the
target's served set. A list the write by key cannot return row by row (an aggregate, a window) is
refused by name too, not moved into each write by key's RETURNING. And a list over a RETURNING
the statement wrote with unaliased columns reads those columns by their names."""

# Requirements: REQ-1366, REQ-039

from __future__ import annotations

import pytest

from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, _route, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_fix_16 import _planned
from tests.unit.test_row_rule_table_names_review_15 import elsewhere  # noqa: F401
from tests.unit.test_rule_tables_outside_the_surface import _writable

_CROSS = "id IN (SELECT id FROM sales.payments)"
_WRAPPED = "WITH w AS (UPDATE sales.orders SET note = 'x' WHERE id > 0 RETURNING id, note) "


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize(
    "read",
    [
        "SELECT w.id FROM w JOIN sales.orders AS o ON o.id = w.id",
        "SELECT a.id FROM w AS a, w AS b",
        "SELECT id FROM w WHERE note = 'y'",
        "SELECT id FROM w WHERE id IN (SELECT id FROM sales.orders)",
        "SELECT note FROM w GROUP BY note",
        "SELECT DISTINCT note FROM w",
        "SELECT id FROM w ORDER BY id",
        "SELECT id FROM w LIMIT 1",
        "SELECT id FROM w UNION SELECT id FROM w",
        "SELECT s.id FROM (SELECT * FROM w) AS s",
        "SELECT 1 AS one",
    ],
)
async def test_a_write_by_key_read_in_a_query_of_its_own_is_refused_by_name(
    elsewhere,  # noqa: F811
    read,
    by,
):
    _writable(elsewhere, _CROSS, by)
    with pytest.raises(PermissionError, match=r"\[V006\]"):
        plan, _seen, _capture = await _planned(elsewhere, _WRAPPED + read)
        steps = plan.keyed_write[0] if plan.keyed_write else None
        pytest.fail(
            f"answered with columns {steps.returned if steps else None}: "
            f"{steps.write.sql(dialect='postgres') if steps else plan.sql}"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize(
    "read",
    [
        "SELECT count(*) AS n FROM w",
        "SELECT max(note) AS m FROM w",
        "SELECT row_number() OVER () AS r FROM w",
    ],
)
async def test_a_list_no_write_by_key_returns_row_by_row_is_refused_by_name(
    elsewhere,  # noqa: F811
    read,
    by,
):
    """Each write by key writes one key's rows; an aggregate or window over its RETURNING is not
    the statement's answer over every row written (and PostgreSQL refuses either in RETURNING)."""
    _writable(elsewhere, _CROSS, by)
    with pytest.raises(PermissionError, match=r"\[V006\]"):
        plan, _seen, _capture = await _planned(elsewhere, _WRAPPED + read)
        steps = plan.keyed_write[0]
        pytest.fail(f"answered: {steps.write.sql(dialect='postgres')}")


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
async def test_a_list_over_unaliased_returned_columns_is_returned(
    elsewhere,  # noqa: F811
    by,
):
    """The list over the write's CTE alone is what fix 19 returns. A RETURNING the statement wrote
    names its served, unmasked columns without an alias (``RETURNING id, note``): each is still the
    column of its name, not refused as unserved (V003)."""
    _writable(elsewhere, _CROSS, by)
    plan, _seen, _capture = await _planned(elsewhere, _WRAPPED + "SELECT w.id, note FROM w")
    assert plan.keyed_write is not None, plan.route_reason
    assert plan.keyed_write[0].returned == ["id", "note"], plan.keyed_write[0].returned
