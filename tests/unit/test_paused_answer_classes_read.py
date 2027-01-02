# Copyright (c) 2026 Kenneth Stott
# Canary: 8c1e4f72-3b9a-4d56-a0e7-6f25d9b41c83
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent's paused answer that read an ontology Class through a GRAPH_TABLE, or a view saved
again while the answer was being made, goes on only while the role reads them as it did."""

# Requirements: REQ-2469, REQ-2515

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from provisa.agents import paused
from provisa.agents.paused import _of_those_read, _reads_the_same
from provisa.api.mcp import standing_approval, tools as mcp_tools
from provisa.audit.context import TablesRead, _tables_read, noting_tables_read
from provisa.gql import pgq
from provisa.mv.models import MVStatus
from provisa.pgwire import _pipeline, governed_plan
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.bind_style import DOLLAR
from tests.bound_statements import handed
from tests.sql_text import lower_to_catalog_physical
from tests.unit.graph_table_model import CUSTOMERS, ORDERS, PARTY, PEOPLE, ROLE
from tests.unit.test_agents_chat_page import (  # noqa: F401 - fixtures
    _a_configured_vendor_key,
    data,
    model,
)
from tests.unit.test_agents_paused_answer import (  # noqa: F401 - fixtures
    _REAL_READING_OF,
    CHOICE,
    QUESTION,
    _goes_on,
    _resumed,
    desk,
)
from tests.unit.test_buffered_auto_threshold import _decision, _Source
from tests.unit.test_graph_table_class_over_view import CLIENTS, serve  # noqa: F401 - a fixture
from tests.unit.test_graph_table_rows import _graph

OF_A_TABLE = _graph("(n IS party)<-[IS placed_by]-(o IS orders) COLUMNS (n.name, o.id)")
OF_A_VIEW = _graph("(n IS party)<-[IS held_by]-(o IS orders) COLUMNS (n.name, o.id)")
TABLES = {"grounded": (CUSTOMERS, PEOPLE)}
STORED = {"stored": MVStatus.FRESH}
RULE = {"rules": {PARTY: "name <> 'Bo'"}}
MASK = {
    "masks": {
        (PARTY, ROLE): {"name": (MaskingRule(mask_type=MaskType.constant, value="***"), "varchar")}
    }
}


async def _noted(sql: str) -> TablesRead:
    """What is noted of ``sql``, governed, as a terminal is about to run its plan."""

    async def route(governed, **_how):
        read = _pipeline._read_by(governed.table_ids, governed.tree, governed.gov_ctx)
        return SimpleNamespace(
            table_ids=governed.table_ids,
            read_table_ids=read,
            refuse_moved=lambda: None,
            stamp=_pipeline._mint_stamp(),
            audit=None,
        )

    async def capped(plan, _state):
        return plan

    read = TablesRead()
    with (
        patch.object(_pipeline, "route_governed", new=route),
        patch.object(_pipeline, "_capped", new=capped),
        noting_tables_read(read),
    ):
        _pipeline.require_governed_plan(await _pipeline._govern_and_route(sql, ROLE))
    return read


@pytest.mark.parametrize(
    ("sql", "before", "change"),
    [
        (OF_A_TABLE, TABLES, RULE),
        (OF_A_TABLE, {**TABLES, "rules": {PARTY: "name <> 'Cy'"}}, RULE),
        (OF_A_TABLE, TABLES, MASK),
        (OF_A_VIEW, {}, RULE),
        (OF_A_VIEW, STORED, RULE),
    ],
    ids=["a table", "another rule", "a mask", "a view", "a stored view"],
)
async def test_a_change_to_a_class_a_pattern_named(
    serve,  # noqa: F811
    monkeypatch,
    sql,
    before,
    change,
):
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    state = serve(**before)
    reading = standing_approval.reading_of(state, ROLE)
    with patch.object(pgq, "rewrite", wraps=pgq.rewrite) as written_out:
        reads = (await _noted(sql), await _noted(sql))
    assert written_out.call_count == 1, "the second is of the statement kept of the first"
    for read in reads:
        assert PARTY in read.ids and not read.any_table
        kept = _of_those_read(reading, read)
        assert _reads_the_same(kept, standing_approval.reading_of(serve(**before), ROLE).read_as)
        after = standing_approval.reading_of(serve(**{**before, **change}), ROLE)
        assert not _reads_the_same(kept, after.read_as)
        serve(**before)


class _Without:
    """A person's entitlements that hold every table but ``table``."""

    full = False

    def __init__(self, table: int | None) -> None:
        self.table = table

    def knows_table(self, _table):
        return True

    def has_table(self, table):
        return table != self.table

    def has_column(self, table, _column):
        return table != self.table

    def knows_relationship(self, _key):
        return False


async def test_a_class_taken_from_the_persons_entitlements(serve, monkeypatch):  # noqa: F811
    real, held = governed_plan.governance_reader, {"mask": _Without(None)}

    def reader(*args, **how):
        governance = real(*args, **how)
        return lambda: replace(governance(), entitlement_mask=held["mask"])

    monkeypatch.setattr(governed_plan, "governance_reader", reader)
    state = serve(**TABLES)
    reading = standing_approval.reading_of(state, ROLE)
    kept = _of_those_read(reading, await _noted(OF_A_TABLE))
    assert _reads_the_same(kept, standing_approval.reading_of(state, ROLE).read_as)
    held["mask"] = _Without(PARTY)
    assert not _reads_the_same(kept, standing_approval.reading_of(state, ROLE).read_as)


async def test_the_class_is_told_apart_from_the_tables_it_is_routed_by(
    serve,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    state = serve(**TABLES)
    state.source_dialects = {"pg": "postgres"}
    state.source_pools = handed(
        SimpleNamespace(source_ids=["pg"], bind_style=lambda _s: DOLLAR, has=lambda s: s == "pg")
    )
    state.federation_engine = _Source(lambda sql, params: [])
    read = TablesRead()
    decided = AsyncMock(side_effect=_decision("DIRECT"))
    with patch.object(_pipeline, "_optimize_and_route", new=decided), noting_tables_read(read):
        plan = await _pipeline._govern_and_route(OF_A_TABLE, ROLE)
        _pipeline.require_governed_plan(plan)
    assert plan.classes_read == (PARTY,)
    assert set(plan.read_table_ids) == {CUSTOMERS, ORDERS}
    assert (plan.views_expanded, plan.views_read) == ((), {})
    assert read == TablesRead({CUSTOMERS, ORDERS, PARTY})


async def test_a_conversation_ends_when_its_class_is_read_otherwise(
    serve,  # noqa: F811
    model,  # noqa: F811
    data,  # noqa: F811
    desk,  # noqa: F811
    monkeypatch,
):
    now = SimpleNamespace(state=serve(**TABLES))
    monkeypatch.setattr(
        standing_approval, "reading_of", lambda _s, _r: _REAL_READING_OF(now.state, ROLE)
    )
    answered = mcp_tools.run_sql

    async def run_sql(state, role, sql, **given):
        # The rows are the stand-in's; what the answer notes is this statement's, governed.
        plan_read = await _noted(sql)
        into = _tables_read.get()
        assert into is not None
        into.ids |= plan_read.ids
        into.any_table |= plan_read.any_table
        return await answered(state, role, sql, **given)

    monkeypatch.setattr(mcp_tools, "run_sql", run_sql)
    model.script([("run_sql", {"sql": OF_A_TABLE})], [CHOICE])
    talk = [QUESTION, *_resumed(await desk.say([QUESTION]))]
    assert await _goes_on(model, desk, talk)
    now.state = serve(**TABLES, **RULE)
    begun = model.script("The north leads.")
    with pytest.raises(paused.NotKept):
        await desk.say(talk)
    assert begun == {}, "no model is asked"


@pytest.mark.parametrize("stored", [None, MVStatus.FRESH], ids=["expanded", "stored"])
async def test_a_view_saved_over_another_table_while_the_answer_is_made(
    serve,  # noqa: F811
    stored,
):
    def saved_again(state):
        over_people = lower_to_catalog_physical(
            "SELECT id, name, 'x' AS region, id AS cust_code FROM hr.people", state.contexts[ROLE]
        )
        state.view_sql_map = {**state.view_sql_map, "sales.clients": over_people}
        state.schema_version += 1  # as the build that puts it in force does
        return state

    state = serve(stored=stored)
    reading = standing_approval.reading_of(state, ROLE)
    assert not reading.moved()
    saved_again(state)
    assert reading.moved()
    read = await _noted("SELECT name FROM sales.clients")
    assert CLIENTS in read.ids and not read.any_table
    kept = _of_those_read(reading, read)
    after = saved_again(serve(stored=stored, rules={PEOPLE: "name <> 'Di'"}))
    assert not _reads_the_same(kept, standing_approval.reading_of(after, ROLE).read_as)
