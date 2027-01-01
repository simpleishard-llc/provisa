# Copyright (c) 2026 Kenneth Stott
# Canary: eee00dba-47fd-4fb4-b777-331936fa3b98
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The read of the rows an agent's write touches is the source's own (REQ-2471, review 2 R3).

It went through the ordinary read path, which may answer from rows held hot (REQ-232), a fresh
materialized view (REQ-849) or a replica within its freshness (REQ-1915), while the write goes to
the source. Read live, it is routed past all three and past every route kept for its shape; a
table served only from its replica is refused, and so is a plan that says a copy answered it.
"""

# Requirements: REQ-2471

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot

from provisa.core import read_live
from provisa.core.read_live import ReadNotLive, reading_live, refuse_a_copy
from provisa.pgwire import _pipeline
from tests.unit.test_req_913_one_parse import planning  # noqa: F401

READ = "SELECT * FROM sales.orders WHERE amount > 10"


def test_a_view_that_answers_a_read_answers_no_read_live(monkeypatch):
    import provisa.mv.view_reinject as view_reinject

    answered = object()
    monkeypatch.setattr(view_reinject, "reinject", lambda *_a, **_k: answered)
    state = SimpleNamespace(mv_registry=SimpleNamespace(get_fresh=lambda: []))
    monkeypatch.setattr("provisa.mv.load_window.readable_now", lambda views, _state: views)
    monkeypatch.setattr("provisa.mv.exactness.held_on", lambda *_a: {})
    tree = sqlglot.parse_one(READ, read="postgres")
    assert _pipeline._view_answering(tree, None, state, is_mutation=False) is answered
    with reading_live():
        assert _pipeline._view_answering(tree, None, state, is_mutation=False) is None


async def test_a_read_live_is_routed_past_every_route_kept_for_its_shape(planning, monkeypatch):  # noqa: F811
    decided: list[bool] = []
    real = _pipeline._optimize_and_route

    async def decide(*args: Any, **kwargs: Any):
        decided.append(read_live.live())
        return await real(*args, **kwargs)

    monkeypatch.setattr(_pipeline, "_optimize_and_route", decide)
    await _pipeline._govern_and_route(READ, "analyst")
    await _pipeline._govern_and_route(READ, "analyst")
    assert decided == [False]  # the repeat reads the route kept for its shape
    with reading_live():
        await _pipeline._govern_and_route(READ, "analyst")
    assert decided == [False, True]


async def test_a_read_live_asks_no_rows_held_hot(planning, monkeypatch):  # noqa: F811
    from provisa.cache.hot_tables import Answering

    asked: list[Any] = []

    async def confirm(_engine, ids):
        if tuple(ids):
            asked.append(ids)
        return Answering("here", 1, {})  # type: ignore[arg-type]

    planning.hot_manager = SimpleNamespace(
        entries_for=lambda ids: asked.append(ids) or {},
        held_for_the_engine=lambda ids: False,
        of_every_read=lambda ids: set(),
        confirm=confirm,
        promotable_of=lambda ids, by_engine: (),
        generation=1,
        auto_threshold=100,
    )
    await _pipeline._govern_and_route(READ, "analyst")
    assert asked
    asked.clear()
    with reading_live():
        await _pipeline._govern_and_route(READ, "analyst")
    assert asked == []


async def test_a_table_served_only_from_its_replica_is_not_read_live(planning, monkeypatch):  # noqa: F811
    monkeypatch.setattr(
        "provisa.federation.registry_view.operator_floor",
        lambda _state, _ids: {"sales-pg": "load_protected"},
    )
    with reading_live(), pytest.raises(ReadNotLive, match="sales-pg \\(load_protected\\)"):
        await _pipeline._govern_and_route(READ, "analyst")


def _plan(**over: Any) -> Any:
    fields = {
        "held_read": {},
        "views_read": {},
        "replicas_read": {},
        "answered_in": None,
        "cache_hit": None,
    }
    return SimpleNamespace(**{**fields, **over})


@pytest.mark.parametrize(
    ("over", "said"),
    [
        ({"held_read": {("pg", "sales", "orders"): 1}}, "rows held hot of pg.sales.orders"),
        ({"views_read": {"mv_orders": 1}}, "the stored view mv_orders"),
        ({"replicas_read": {("pg", "sales", "orders"): 1}}, "the replica of pg.sales.orders"),
        ({"answered_in": "eu"}, "region eu"),
        ({"cache_hit": (None, None)}, "the response cache"),
    ],
)
def test_a_plan_a_copy_answered_is_refused(over, said):
    with pytest.raises(ReadNotLive, match=said):
        refuse_a_copy(_plan(**over), None)
    refuse_a_copy(_plan(), None)


async def test_run_sql_live_reads_live_and_refuses_a_copy(monkeypatch):
    from provisa.api.mcp import tools as mcp_tools
    from provisa.executor.result import QueryResult

    seen: list[tuple[bool, Any]] = []

    async def batch(sql, role, state, **kw):  # type: ignore[no-untyped-def]
        seen.append((read_live.live(), kw.get("answered")))
        return QueryResult(rows=[], column_names=["id"])

    monkeypatch.setattr(_pipeline, "execute_sql_batch", batch)
    monkeypatch.setattr(mcp_tools, "require_role", lambda *_a: None)
    await mcp_tools.run_sql(SimpleNamespace(), "analyst", READ, live=True)
    await mcp_tools.run_sql(SimpleNamespace(), "analyst", READ)
    assert seen == [(True, refuse_a_copy), (False, None)]


def test_the_key_is_the_registered_tables_as_the_roles_governance_reads_it(planning):  # noqa: F811
    """Review 2 R2, with nothing stood in: the key a write is held to is read from the registered
    tables and the role's own governance context, and a table with none is refused by name."""
    from provisa.agents.approvals import Action
    from provisa.api.mcp import standing_approval
    from tests.unit.test_req_913_one_parse import ORDERS

    for table in planning.tables:
        for column in table["columns"]:
            column["is_primary_key"] = table["id"] == ORDERS and column["column_name"] == "id"
    checked = standing_approval._checked(
        planning, "analyst", Action(sql="UPDATE sales.orders SET amount = 1 WHERE amount > 10")
    )
    assert [name for name, _type in checked.key] == ["id"]
    with pytest.raises(standing_approval.RowsNotKept, match="has no registered key"):
        standing_approval._checked(
            planning, "analyst", Action(sql="DELETE FROM sales.customers WHERE region = 'EU'")
        )


def test_a_read_live_reuses_no_landed_rows_of_an_api_table():
    from provisa.api.data.materialization import landing_ttl

    table = {"cache_ttl": 300, "source_id": "api", "table_name": "orders"}
    assert landing_ttl(table, SimpleNamespace()) == 300
    with reading_live():
        assert landing_ttl(table, SimpleNamespace()) == 0  # read for this statement alone


async def test_a_read_live_of_a_table_replicated_row_by_row_is_refused(monkeypatch):
    from provisa.federation import query_residency

    async def row_level(_state, _tree):  # type: ignore[no-untyped-def]
        return True

    monkeypatch.setattr(query_residency, "_reads_row_level", row_level)
    monkeypatch.setattr(query_residency, "answers_in_force", lambda _state: None)
    plan = SimpleNamespace(physical_tree=None, pk_bounds=(), role_id="analyst")
    with reading_live(), pytest.raises(ReadNotLive, match="row cache"):
        await query_residency.prepare_engine_residency(SimpleNamespace(), plan)


async def test_a_read_live_the_model_answers_of_a_table_replicated_row_by_row_is_refused(
    monkeypatch,
):
    """Review 3: the check came after the early return taken when the model answers the plan."""
    from provisa.federation import query_residency

    async def row_level(_state, _tree):  # type: ignore[no-untyped-def]
        return True

    async def noted(_state, _plan):  # type: ignore[no-untyped-def]
        return None

    answers = SimpleNamespace(asks_residency=lambda _plan: False)
    monkeypatch.setattr(query_residency, "_reads_row_level", row_level)
    monkeypatch.setattr(query_residency, "answers_in_force", lambda _state: answers)
    monkeypatch.setattr(query_residency, "note_stored_views", noted)
    plan = SimpleNamespace(physical_tree=None, pk_bounds=(), role_id="analyst")
    with reading_live(), pytest.raises(ReadNotLive, match="row cache"):
        await query_residency.prepare_engine_residency(SimpleNamespace(), plan)
