# Copyright (c) 2026 Kenneth Stott
# Canary: 1b7e4f92-6c3a-4d85-9e2f-8a0d5c7b3f61
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-1877: a repeated plain pgwire read is served from its kept plan.

After the direct path's per-statement work was kept (test_direct_read_repeat_work), a warm direct
request still governed and routed its already-kept statement on a run of the connection's loop.
A repeat is now given a copy of the plan kept for it on the connection's own thread: no
governance, no routing, no run of the loop; its audit record is its own. Any change to the model,
the role's rights, the governance settings or the hot tier is planned in full again. Counted, not
timed."""

# Requirements: REQ-2404, REQ-1877, REQ-074

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from provisa.audit.context import audit_identity_scope
from provisa.core import model_epochs
from provisa.core.source_indexes import SourceIndexes
from provisa.pgwire import _pipeline, governed_plan, served_plan
from provisa.pgwire.client_statement import ClientStatement
from provisa.transpiler.router import Route
from tests.unit.test_req_913_one_parse import _state

POINT_LOOKUP = "SELECT o.id, o.amount FROM sales.orders o WHERE o.id = 12345"


@pytest.fixture
def planning(monkeypatch) -> Iterator[object]:
    """The one-parse test's stand-in state (a Postgres source, a row rule and a mask) served as the
    app's."""
    import provisa.api.app as app_mod

    state = _state()
    # As the real state of an org that grants no person a list of their own (REQ-2219) and names
    # no source enum (REQ-2171).
    state.idp_entitlements, state.role_owner_rows, state.pg_source_enums = {}, {}, {}
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    yield state


def _slot(state: object, text: str = POINT_LOOKUP, params: list | None = None):
    return served_plan.slot(state, "analyst", text, params, [0], None)


async def _planned(state: object, text: str = POINT_LOOKUP, params: list | None = None):
    """The request planned in full, as the connection does on a miss, and kept."""
    kept_at = _slot(state, text, params)
    assert served_plan.served(kept_at, "u-1", text) is None
    with audit_identity_scope("u-1", "pgwire"):
        plan = await _pipeline.govern_pgwire_plan(
            ClientStatement(text), "analyst", params, [0], deliver=None
        )
    served_plan.keep(kept_at, plan, state)
    return plan


class _Counted:
    """Every call of the pipeline's governing and routing entries."""

    def __init__(self, monkeypatch) -> None:
        self.calls: list[str] = []
        for name in ("govern_statement", "route_governed", "_govern_and_route"):
            real = getattr(_pipeline, name)
            monkeypatch.setattr(_pipeline, name, self._counting(name, real))

    def _counting(self, name, real):  # type: ignore[no-untyped-def]
        async def counted(*args, **kwargs):  # type: ignore[no-untyped-def]
            self.calls.append(name)
            return await real(*args, **kwargs)

        return counted


async def test_a_repeat_is_served_without_governing_or_routing(planning, monkeypatch):
    first = await _planned(planning)
    assert first.route == Route.DIRECT
    counted = _Counted(monkeypatch)
    again = served_plan.served(_slot(planning), "u-2", POINT_LOOKUP)
    third = served_plan.served(_slot(planning), "u-3", POINT_LOOKUP)
    assert again is not None and third is not None
    assert counted.calls == []
    for plan in (again, third):
        assert plan.route == Route.DIRECT
        assert plan.sql == first.sql and plan.source_id == first.source_id
        assert plan.read_table_ids == first.read_table_ids
        _pipeline.require_governed_plan(plan)  # its stamp is the pipeline's
    # Each request is its own: its stamp, its audit record and its lists.
    assert len({first.stamp, again.stamp, third.stamp}) == 3
    assert again is not first and again is not third


async def test_a_served_repeat_is_audited_as_its_own_request(planning):
    first = await _planned(planning)
    again = served_plan.served(_slot(planning), "u-2", "the text as said")
    assert first.audit is not None and again is not None and again.audit is not None
    assert again.audit is not first.audit
    assert again.audit.user_id == "u-2" and again.audit.surface == "pgwire"
    assert again.audit.role_id == first.audit.role_id == "analyst"
    assert again.audit.table_ids == first.audit.table_ids
    assert again.audit.table_ids is not first.audit.table_ids
    assert again.audit.enforced == first.audit.enforced
    assert again.span_attrs is not None and again.span_attrs is not first.span_attrs
    assert not again.audit_written and again.audit_deferred is None


async def test_a_served_repeats_record_is_of_its_own_answer(planning):
    """REQ-1174: the bytes a client is sent from a kept plan are on the repeat's record."""
    from provisa.audit.context import audit_identity_scope
    from provisa.usage.delivery import Answer

    await _planned(planning)
    answer = Answer()
    with audit_identity_scope("u-2", "pgwire", answer):
        again = served_plan.served(_slot(planning), "u-2", "the text as said")
    assert again is not None and again.audit is not None
    assert again.audit.answer is answer


async def test_the_kept_plan_is_not_the_request_plan(planning):
    """The miss's plan goes on to its terminal, which records what the run did on it; the kept
    copy is not changed by that."""
    first = await _planned(planning)
    first.row_count, first.audit_written = 7, True
    first.warnings.append("cut")
    again = served_plan.served(_slot(planning), "u-2", POINT_LOOKUP)
    assert again is not None
    assert again.row_count is None and not again.audit_written and again.warnings == []


async def test_another_value_or_text_is_planned_in_full(planning):
    await _planned(planning)
    assert served_plan.served(_slot(planning, params=[1]), "u-1", POINT_LOOKUP) is None
    other = POINT_LOOKUP.replace("12345", "7")
    assert served_plan.served(_slot(planning, other), "u-1", other) is None
    # And another result format.
    kept_at = served_plan.slot(planning, "analyst", POINT_LOOKUP, None, [1], None)
    assert served_plan.served(kept_at, "u-1", POINT_LOOKUP) is None


def _hot_place(*, every_read: bool):  # type: ignore[no-untyped-def]
    """A place of the hot tier that has just been given a table's rows."""
    from provisa.cache.hot_tables import HotTableCandidate, HotTableEntry, _Place

    place = _Place(stamp=1)
    place.candidates[1] = HotTableCandidate(
        1, "orders", "id", "pg", "public", {}, every_read=every_read
    )
    place.put(HotTableEntry(1, "orders", "pg", "public", "id", [{"id": 1}]))
    return place


async def test_any_change_a_plan_rests_on_plans_it_in_full_again(planning):
    await _planned(planning)
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is not None
    # The hot tier (and everything else model_epochs stands for): its rows change.
    place = _hot_place(every_read=True)
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is None
    await _planned(planning)
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is not None
    place.empty()
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is None


async def test_rows_held_for_the_engine_leave_a_direct_read_its_plan(planning):
    """REQ-236: a statement sent straight to its source is given no rows held for the engine's
    reads alone, so their change plans nothing again."""
    await _planned(planning)
    place = _hot_place(every_read=False)
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is not None
    place.empty()
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is not None


async def test_a_new_model_plans_in_full_again(planning):
    await _planned(planning)
    planning.schema_version += 1
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is None


async def test_a_change_of_rights_plans_in_full_again(planning):
    await _planned(planning)
    # The role's record replaced, as a rights change replaces it: the plan was decided on the old.
    planning.roles["analyst"] = {**planning.roles["analyst"], "domain_access": ["sales"]}
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is None


async def test_a_change_of_governance_settings_plans_in_full_again(planning, monkeypatch):
    await _planned(planning)
    monkeypatch.setattr("provisa.core.limits.default_row_limit", lambda: 17)
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is None


async def test_the_epoch_moving_plans_in_full_again(planning):
    await _planned(planning)
    model_epochs.moved()
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is None


async def test_a_change_of_what_is_known_of_its_source_plans_in_full_again(planning):
    """REQ-2404: of its own source alone (``source_indexes.turns``)."""
    planning.source_indexes = SourceIndexes()
    plan = await _planned(planning)
    planning.source_indexes = SourceIndexes(turns={"another": 1})
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is not None
    planning.source_indexes = SourceIndexes(turns={"another": 1, plan.source_id: 1})
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is None


async def test_a_plan_its_source_changed_under_is_not_served(planning):
    """Planned as what is known of its source changed, it may be by what was known before."""
    planning.source_indexes = SourceIndexes()
    kept_at = _slot(planning)
    with audit_identity_scope("u-1", "pgwire"):
        plan = await _pipeline.govern_pgwire_plan(
            ClientStatement(POINT_LOOKUP), "analyst", None, [0], deliver=None
        )
    planning.source_indexes = SourceIndexes(turns={plan.source_id: 1})
    served_plan.keep(kept_at, plan, planning)
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is None


async def test_a_deployment_that_decides_per_request_serves_none(planning, monkeypatch):
    await _planned(planning)
    planning.approval_hook = object()  # REQ-203: each statement is asked for
    assert _slot(planning) is None
    planning.approval_hook = None
    assert _slot(planning) is not None
    # REQ-1448: a provisioned shard is woken before each statement is planned.
    monkeypatch.setattr("provisa.federation.k8s_provisioner.provisioning_available", lambda: True)
    assert _slot(planning) is None


async def test_an_engine_that_starts_apart_still_serves_a_direct_read(planning, monkeypatch):
    """Outside provisioning, an engine whose coordinator is a process of its own (Trino) has its
    catalogs reissued after a restart before a statement it runs is planned. A kept DIRECT read
    runs nothing on it."""
    monkeypatch.setattr("provisa.federation.model_answers.wakes_engine", lambda _state: True)
    await _planned(planning)
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is not None


def _plan(**kw):  # type: ignore[no-untyped-def]
    """A plain DIRECT read's plan, as the pipeline mints one."""
    fields = dict(
        route=Route.DIRECT,
        sql="SELECT 1",
        source_id="sales-pg",
        dialect="postgres",
        role_id="analyst",
        direct=object(),
        audit_again=lambda: (None, None),
        stamp=_pipeline._mint_stamp(),
        approval_asked=False,
        shared=True,
    )
    fields.update(kw)
    return _pipeline._Plan(**fields)


@pytest.mark.parametrize(
    "more",
    [
        {"route": Route.ENGINE},
        {"writes_tables": True},
        {"cache_opt_in": True},
        {"materialize": object()},
        {"scratch": ("t",)},
        {"replicas_read": {("s", "p", "t"): None}},
        {"pk_bounds": (object(),)},
        {"live_caps": (("sales-pg", 1),)},
        {"optimizations": ("hot-table inline: x",)},
        {"reads_session": True},
        {"audit_again": None},
        {"approval_asked": True},
        {"shared": False},
    ],
)
def test_only_a_plain_read_is_kept(planning, more):
    assert served_plan._keeps(_plan(), planning)
    assert not served_plan._keeps(_plan(**more), planning)


# -- the connection ------------------------------------------------------------------------------


def _counting_loop(monkeypatch) -> list[object]:
    """Every run of the connection's loop."""
    from provisa.core.connection_loop import ConnectionLoop

    real = ConnectionLoop.run
    runs: list[object] = []

    def run(self, coro, *args, **kwargs):  # type: ignore[no-untyped-def]
        runs.append(coro)
        return real(self, coro, *args, **kwargs)

    monkeypatch.setattr(ConnectionLoop, "run", run)
    return runs


def test_a_repeat_on_the_connection_takes_no_run_of_its_loop(planning, monkeypatch):
    from provisa.core.connection_loop import connection_loop
    from provisa.executor.result import QueryResult
    from provisa.pgwire.server import ProvisaSession

    planning.source_pools = SimpleNamespace(
        **vars(planning.source_pools),
        supports_stream=lambda _sid: True,
        dialect_for=lambda _sid: "postgres",
    )
    streamed: list[object] = []

    def serve_stream(plan, state, **_kw):  # type: ignore[no-untyped-def]
        streamed.append(plan)
        return QueryResult(rows=[], column_names=["id", "amount"])

    monkeypatch.setattr(_pipeline, "serve_stream_through_cache", serve_stream)
    monkeypatch.setattr(ProvisaSession, "_finalize_audit", lambda *_a, **_kw: None)
    governed: list[str] = []
    real_govern = _pipeline.govern_statement

    async def govern(*args, **kwargs):  # type: ignore[no-untyped-def]
        governed.append(args[0])
        return await real_govern(*args, **kwargs)

    monkeypatch.setattr(_pipeline, "govern_statement", govern)
    runs = _counting_loop(monkeypatch)
    with connection_loop():
        sess = ProvisaSession()
        sess.role_id = "analyst"
        sess.user_id = "u-1"
        try:
            sess.execute_sql(POINT_LOOKUP, None, [0])
            assert len(governed) == 1 and len(runs) == 1  # planned in full on its loop
            sess.execute_sql(POINT_LOOKUP, None, [0])
            sess.execute_sql(POINT_LOOKUP, None, [0])
        finally:
            sess.close()
    assert len(governed) == 1 and len(runs) == 1, (governed, runs)
    assert len(streamed) == 3
    assert all(p.route == Route.DIRECT for p in streamed)
    assert len({p.stamp for p in streamed}) == 3
    assert streamed[1].audit is not None and streamed[1].audit.user_id == "u-1"
    assert streamed[1].audit is not streamed[0].audit
