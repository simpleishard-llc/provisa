# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 67e07720-3de3-4d26-affe-ef4475ab1e04
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Row-rule review 20 (REQ-1366, amended 2026-12-17; REQ-039; REQ-2074).

Probes of fix 20 and of the write admission the branch relies on: a list over a write's CTE whose
relation renames its columns, a write in two steps on a source that cannot run a write led by WITH
read in a query of its own, and an ON CONFLICT DO UPDATE that sets its columns as a list."""

# Requirements: REQ-1366, REQ-039, REQ-2074

from __future__ import annotations

import pytest
import sqlglot.expressions as exp

from provisa.security.mutation_authz import ColumnNotWritable
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, _route, pipeline  # noqa: F401
from tests.unit.test_keyed_writes import _plan
from tests.unit.test_row_rule_table_names_fix_16 import _planned
from tests.unit.test_row_rule_table_names_review_15 import elsewhere  # noqa: F401
from tests.unit.test_rule_tables_outside_the_surface import _writable
from tests.write_governance import admitted, write_governance

_CROSS = "id IN (SELECT id FROM sales.payments)"
_WRAPPED = "WITH w AS (UPDATE sales.orders SET note = 'x' WHERE id > 0 RETURNING id, note) "


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
async def test_a_list_over_the_writes_cte_renamed_by_its_alias_reads_the_renamed_columns(
    elsewhere,  # noqa: F811
    by,
):
    """``FROM w AS x(note, id)`` renames w's columns by position: ``id`` is w's second column,
    ``note``. The write by key returns that, or the statement is refused by name -- never w's
    ``id`` under the name ``id``."""
    _writable(elsewhere, _CROSS, by)
    try:
        plan, _seen, _capture = await _planned(
            elsewhere, _WRAPPED + "SELECT id FROM w AS x(note, id)"
        )
    except PermissionError as refused:
        assert "[V006]" in str(refused), refused
        return
    returning = plan.keyed_write[0].write.args["returning"]
    (item,) = returning.expressions
    read = [c.name for c in item.find_all(exp.Column)]
    assert read == ["note"], returning.sql(dialect="postgres")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "read",
    [
        "SELECT count(*) AS n FROM w",
        "SELECT id FROM w WHERE region = 'nowhere'",
        "SELECT id FROM w LIMIT 0",
    ],
)
async def test_a_write_in_two_steps_read_in_a_query_of_its_own_is_never_answered_with_its_rows(
    read,
):
    """A source that cannot run a write led by WITH writes in two steps. A statement reading the
    rows written in a query of its own is answered as asked or refused by name -- never answered
    with the rows the write returns, the outer query dropped."""
    sql = (
        "WITH w AS (UPDATE sales.orders SET region = 'east' WHERE id = 1 RETURNING id, region) "
        + read
    )
    try:
        plan = await _plan(sql, two_steps=True, reads=[])
    except PermissionError as refused:
        assert "[V006]" in str(refused), refused
        return
    assert plan is not None, "a write led by WITH on a two-step source is written in two steps"
    two_steps = plan.keyed_write[0]
    returning = two_steps.write.args.get("returning")
    asked = [e.alias_or_name for e in returning.expressions] if returning is not None else []
    assert asked != ["id", "region"], (
        f"answered with the rows written: {two_steps.write.sql(dialect='postgres')}"
    )


def _conflict_gov():
    gov = write_governance({"sales.orders": (1, ["id", "region", "note"])})
    gov.write_grants[1]["insert"]["columns"] = ["id", "note"]
    gov.write_grants[1]["update"]["columns"] = ["note"]
    return gov


@pytest.mark.parametrize(
    "conflict",
    [
        "SET region = 'us'",
        "SET (region) = ROW('us')",
        "SET (note, region) = ('y', 'us')",
    ],
)
def test_an_on_conflict_update_writes_only_the_columns_its_update_grant_names(conflict):
    """The update grant names ``note`` alone: an ON CONFLICT DO UPDATE setting ``region`` is
    refused, however its SET is written -- a column list included."""
    sql = (
        f"INSERT INTO sales.orders (id, note) VALUES (1, 'x') ON CONFLICT (id) DO UPDATE {conflict}"
    )
    with pytest.raises(ColumnNotWritable, match="region"):
        written = admitted(sql, _conflict_gov())
        pytest.fail(f"admitted: {written}")
