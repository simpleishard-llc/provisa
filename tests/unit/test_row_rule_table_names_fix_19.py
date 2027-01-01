# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 01a1c568-e12a-4e94-8f7a-196248817c2a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Row-rule fix 19 (REQ-1366, amended 2026-12-17; REQ-039, REQ-2074).

A write's target alias written unquoted is the name PostgreSQL reads -- ``O`` is ``o`` -- so each
step that names the target by its alias, quoted (the rules qualified into the write, the key a write
by key matches, the columns it holds), names a relation of the statement. And a write carried across
sources by its keys returns the RETURNING list the statement asked for, each column of the rows it
writes served and masked as the wrapped form reads it."""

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

_CROSS = "id IN (SELECT id FROM sales.payments)"


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE sales.orders AS O SET note = 'x' WHERE O.id > 0",
        "DELETE FROM sales.orders AS O WHERE O.id > 0",
    ],
)
async def test_a_single_source_write_qualifies_its_rule_by_the_alias_postgresql_reads(
    two,  # noqa: F811
    sql,
    by,
):
    _writable(two, "region = 'eu'", by)
    plan, _seen, _capture = await _planned(two, sql)
    assert plan.keyed_write is None, plan.route_reason
    governed = plan.governed_tree.sql(dialect="postgres")
    assert '"O"' not in governed, governed
    assert '"o"."region" = ' in governed, governed


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE sales.orders AS O SET note = 'x' WHERE O.id > 0 AND O.region = 'eu'",
        "DELETE FROM sales.orders AS O WHERE O.id > 0",
    ],
)
async def test_a_write_by_key_names_the_target_by_the_alias_postgresql_reads(
    elsewhere,  # noqa: F811
    sql,
    by,
):
    _writable(elsewhere, _CROSS, by)
    plan, _seen, _capture = await _planned(elsewhere, sql)
    assert plan.keyed_write is not None, plan.route_reason
    two_steps = plan.keyed_write[0]
    assert two_steps.read is not None
    for step in (two_steps.read, two_steps.write):
        text = step.sql(dialect="postgres")
        assert '"O"' not in text, text
    assert '"o"."id"' in two_steps.read.sql(dialect="postgres")


def test_an_unquoted_capital_alias_folds_with_its_qualifiers_and_a_quoted_one_stays():
    gov = write_governance(
        {"sales.orders": (1, ["id", "region", "note"])}, rls={1: "region = 'eu'"}
    )
    folded = admitted("UPDATE sales.orders AS O SET note = 'x' WHERE O.id = 1", gov)
    # ``O.id`` unquoted is ``o.id`` on PostgreSQL; only a quoted ``"O"`` would name no relation.
    assert '"O"' not in folded and " AS o " in folded, folded
    assert '"o"."region" = ' in folded, folded
    kept = admitted('UPDATE sales.orders AS "Ord" SET note = \'x\' WHERE "Ord".id = 1', gov)
    assert '"Ord"."region" = ' in kept, kept


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize(
    ("returning", "names"),
    [
        ("*, (SELECT 1) AS one", ["id", "region", "note", "one"]),
        ("o.note || '!' AS n, (SELECT 1) AS one", ["n", "one"]),
        ("ID, (SELECT 1) AS one", ["id", "one"]),
    ],
)
async def test_a_write_by_key_returns_the_list_it_was_asked_for(
    elsewhere,  # noqa: F811
    returning,
    names,
    by,
):
    _writable(elsewhere, _CROSS, by)
    plan, _seen, _capture = await _planned(
        elsewhere, f"UPDATE sales.orders AS o SET note = 'x' WHERE o.id > 0 RETURNING {returning}"
    )
    assert plan.keyed_write is not None, plan.route_reason
    from provisa.pgwire.keyed_writes import answer

    steps = plan.keyed_write[0]
    held = {"id": 1, "region": "eu", "note": "x", "n": "x!", "one": 1}
    written = [tuple(held[name] for name in steps.returned)]
    assert answer(steps, written, None, None) == (names, [tuple(held[n] for n in names)])


@pytest.mark.asyncio
async def test_a_write_by_key_reading_a_column_it_does_not_return_is_refused(
    elsewhere,  # noqa: F811
):
    _writable(elsewhere, _CROSS, "grant rows")
    with pytest.raises(PermissionError, match="nope"):
        await _planned(
            elsewhere,
            "UPDATE sales.orders SET note = 'x' WHERE id > 0 RETURNING nope, (SELECT 1) AS one",
        )
