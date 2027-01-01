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
filter, a grouping, a limit, a set operation, a derived table, an aggregate, a window, or no read
of them at all -- is answered as PostgreSQL answers it (lead decision 2026-12-19): its query is
read over the rows every write by key returns, never moved into each one's RETURNING and never
answered with the target's served set. One that reads a table besides those rows is refused by
name. And a list over a RETURNING the statement wrote with unaliased columns reads those columns
by their names."""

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


#: The rows two writes by key return: ``id`` and ``note`` of each row written.
_WRITTEN = [(2, "x"), (1, "x")]


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize(
    ("read", "answered"),
    [
        ("SELECT a.id FROM w AS a, w AS b ORDER BY a.id", [(1,), (1,), (2,), (2,)]),
        ("SELECT id FROM w WHERE note = 'y'", []),
        ("SELECT note FROM w GROUP BY note", [("x",)]),
        ("SELECT DISTINCT note FROM w", [("x",)]),
        ("SELECT id FROM w ORDER BY id", [(1,), (2,)]),
        ("SELECT id FROM w ORDER BY id LIMIT 1", [(1,)]),
        ("SELECT id FROM w UNION SELECT id FROM w ORDER BY id", [(1,), (2,)]),
        ("SELECT s.id FROM (SELECT * FROM w) AS s ORDER BY s.id", [(1,), (2,)]),
        ("SELECT 1 AS one", [(1,)]),
        ("SELECT count(*) AS n FROM w", [(2,)]),
        ("SELECT max(note) AS m FROM w", [("x",)]),
        ("SELECT id, row_number() OVER (ORDER BY id) AS r FROM w ORDER BY id", [(1, 1), (2, 2)]),
    ],
)
async def test_a_write_by_key_read_in_a_query_of_its_own_is_answered_over_every_row_written(
    elsewhere,  # noqa: F811
    read,
    answered,
    by,
):
    """The statement's query is read over the rows every write by key returned, as PostgreSQL
    reads it over the rows its one write returns; no write by key's RETURNING carries it."""
    from provisa.pgwire.keyed_writes import answer

    _writable(elsewhere, _CROSS, by)
    plan, _seen, _capture = await _planned(elsewhere, _WRAPPED + read)
    assert plan.keyed_write is not None, plan.route_reason
    steps = plan.keyed_write[0]
    assert steps.over is not None, steps.write.sql(dialect="postgres")
    assert steps.returned == ["id", "note"], steps.write.sql(dialect="postgres")
    _names, rows = answer(steps, list(_WRITTEN), None, None)
    assert rows == answered


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize(
    "read",
    [
        "SELECT w.id FROM w JOIN sales.orders AS o ON o.id = w.id",
        "SELECT id FROM w WHERE id IN (SELECT id FROM sales.orders)",
    ],
)
async def test_a_write_by_key_read_with_a_table_besides_its_rows_is_refused_by_name(
    elsewhere,  # noqa: F811
    read,
    by,
):
    """The rows written are all the query over them has to read: a table besides them is not
    here to read, so the statement is refused by name, never answered without it."""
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
