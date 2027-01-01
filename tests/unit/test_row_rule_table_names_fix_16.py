# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2a8c61-93e4-4b7f-a0c6-1e8f4b3d9a27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A write whose statement or row rules read a table of another source (REQ-1366, amended
2026-12-17): an UPDATE or DELETE is carried by the key-read path -- its keys read as a governed,
federated read, then written by key on the target, whose WHERE keeps only the terms the target's
source can read -- and the router never sends a write reading several sources to one of them."""

# Requirements: REQ-1366, REQ-031, REQ-039

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, _route, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_15 import elsewhere  # noqa: F401
from tests.unit.test_rule_tables_outside_the_surface import _writable

_RULE = "id IN (SELECT id FROM sales.payments)"

_WRITES = {
    "update": "UPDATE sales.orders SET note = 'x' WHERE id > 0",
    "delete": "DELETE FROM sales.orders WHERE id > 0",
}


async def _planned(p, sql: str):
    """The plan of ``sql`` on the raw path, and the governed statement of every routing."""
    seen: list[tuple] = []

    async def _capture(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs):
        seen.append((kwargs["governed_tree"], gov_ctx, ctx, kwargs["is_mutation"]))
        return await _route(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs)

    with patch.object(p.mod, "_optimize_and_route", AsyncMock(side_effect=_capture)):
        plan = await p.mod._govern_and_route(sql, "analyst")
        return plan, seen, _capture


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize("op", list(_WRITES))
async def test_the_keys_are_read_across_sources_and_written_by_key_on_the_target(
    elsewhere,  # noqa: F811
    op,
    by,
):
    """The key read reads ``other``'s ``payments`` (federated, not a write); the write by key reads
    only ``pg``, the target's source, and routes there alone."""
    from provisa.compiler.stage2 import extract_sources

    _writable(elsewhere, _RULE, by)
    plan, seen, capture = await _planned(elsewhere, _WRITES[op])
    assert plan.keyed_write is not None, plan.route_reason
    steps, _read_plan, route_write = plan.keyed_write
    assert steps.read is not None
    tree, gov_ctx, ctx, is_mutation = seen[-1]
    assert not is_mutation
    assert extract_sources(tree, gov_ctx, ctx) == {"pg", "other"}
    assert "payments" not in steps.write.sql(dialect="postgres").lower(), steps.write.sql()

    from provisa.pgwire.keyed_writes import writes

    statement, values = writes(steps, [(1, "x")] if op == "update" else [(1,)])[0]
    with patch.object(elsewhere.mod, "_optimize_and_route", AsyncMock(side_effect=capture)):
        await route_write(statement, values)
    tree, gov_ctx, ctx, is_mutation = seen[-1]
    assert is_mutation
    assert extract_sources(tree, gov_ctx, ctx) == {"pg"}


@pytest.mark.asyncio
async def test_a_write_reading_one_source_is_not_carried_by_its_keys(elsewhere):  # noqa: F811
    """A write whose rule reads only its own source is sent whole, as before."""
    _writable(elsewhere, "id > 0", "grant rows")
    plan, _seen, _capture = await _planned(elsewhere, _WRITES["update"])
    assert plan.keyed_write is None


@pytest.mark.asyncio
async def test_a_write_without_a_key_reading_another_source_is_refused_naming_none_of_its_rule(
    elsewhere,  # noqa: F811
):
    """With no registered key the write cannot be carried by its keys: refused, never sent to one
    source. The source its row rule reads is not named to the caller (REQ-039)."""
    _writable(elsewhere, _RULE, "grant rows")
    elsewhere.state.contexts["analyst"].pk_columns.pop(1)
    with pytest.raises(PermissionError, match="another source through a row rule") as refused:
        await _planned(elsewhere, _WRITES["delete"])
    told = str(refused.value).replace("another source through a row rule", "")
    assert "other" not in told, refused.value


def test_the_router_refuses_a_write_reading_several_sources():
    """A write reaching the router while it reads two sources is refused by name: the router never
    picks one of them."""
    import sqlglot

    from provisa.transpiler.router import decide_route

    sql = "DELETE FROM orders WHERE id IN (SELECT id FROM payments)"
    with pytest.raises(PermissionError, match="other, pg"):
        decide_route(
            sources={"pg", "other"},
            source_types={"pg": "postgresql", "other": "postgresql"},
            source_dialects={"pg": "postgres", "other": "postgres"},
            statement=sql,
            tree=sqlglot.parse_one(sql, read="postgres"),
            is_mutation=True,
            operator_floor={},
        )


def test_a_rule_naming_payments_stays_out_of_the_by_key_write_only():
    """``kept_where`` drops only the terms the target cannot read."""
    import sqlglot

    from provisa.pgwire.keyed_writes import kept_where, split

    tree = sqlglot.parse_one(
        "DELETE FROM orders WHERE id > 0 AND id IN (SELECT id FROM payments)", read="postgres"
    )
    steps = split(tree, ["id"])
    assert "payments" in steps.read.sql().lower()
    kept_where(steps, lambda term: "payments" not in term.sql().lower(), {"id", "note"})
    # The dropped term reads only the key, which the write by key matches: nothing is held.
    assert steps.write.sql(dialect="postgres") == "DELETE FROM orders WHERE id > 0"


def test_an_insert_select_whose_rule_reads_another_source_is_written_in_two_steps():
    """The INSERT ... SELECT's own tables are of the target's source; a rule in its SELECT reads
    ``support.tickets`` of source ``pg``. ``_two_step_write`` counts the rule's table: the rows are
    read first, as a federated read, then inserted on the target."""
    from provisa.pgwire import _pipeline
    from tests.unit.test_two_step_insert import _governed

    sql = (
        'INSERT INTO "kb"."docs" ("id", "title") SELECT "n"."id", "n"."title" '
        'FROM "kb"."notes" AS "n" WHERE "n"."id" IN (SELECT "ticket_id" FROM "support"."tickets")'
    )
    governed = _governed(sql, table_ids=(1, 3))
    governed.gov_ctx.table_map = {"kb.docs": 1, "support.tickets": 2, "kb.notes": 3}
    carried = _pipeline._two_step_write(governed, 1, None)
    assert carried is not None
    assert carried.target_source == "qdrant"
