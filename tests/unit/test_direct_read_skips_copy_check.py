# Copyright (c) 2026 Kenneth Stott
# Canary: 8a4e1c7d-52b9-4f06-9d3e-c61f0b7a2e95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1661, REQ-2403: a read its source answers reads no copy, so it neither builds, waits for nor
is refused for one, on an engine that reaches the source only by a copy. A read the engine answers
still is, one whose probe is past the delivery threshold (REQ-1224) included, and a table another
region is the home of is still held to that region's rules (REQ-1921)."""

# Requirements: REQ-1661, REQ-2403, REQ-1224, REQ-1909, REQ-1921

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from provisa.compiler.directives import NO_CACHE_HINT
from provisa.core.region_stores import ForeignRegion, HomeRegionUnavailable
from provisa.federation import live_concurrency, query_residency, registry_view
from provisa.federation.connector import Capability
from provisa.federation.model_answers import model_answers
from provisa.federation.query_residency import Residency
from provisa.transpiler.router import Route
from tests.region_launch import launch_state, restore_launch
from tests.sql_text import entry_statement
from tests.unit.test_buffered_auto_threshold import _ORDERS_TABLE_ID, buffered  # noqa: F401
from tests.unit.test_query_residency import _source, _state, _table

SQL = "SELECT o.id FROM sales.orders o"


class _Untouched:
    """A control plane no read may reach."""

    def __init__(self) -> None:
        self.acquires = 0

    def acquire(self):
        self.acquires += 1
        raise AssertionError("the read asked the control plane about a copy")


class _LandsAll:
    """An engine backend that reads every source from its copy."""

    dialect = "postgres"
    starts_apart = False

    def pending_lands(self, sources, *, is_stale, **_kw):
        return [s.id for s in sources if is_stale(s.id)]


@pytest.fixture
def copied(buffered, monkeypatch):  # noqa: F811
    """The pipeline over a source the engine reaches only by a copy, with no cache_ttl anywhere."""
    source = _source("pg", max_live_concurrency=None, pool_max=10)
    source.model_dump_json = lambda: "{}"
    orders = _table("pg", "orders", schema="sales", cache_ttl=None)
    orders.id = _ORDERS_TABLE_ID
    state, control = buffered.state, _Untouched()

    async def _sources(_state, conn=None):
        return [source]

    async def _tables(_state, conn=None, *, catalog=False):
        return [orders]

    monkeypatch.setattr(registry_view, "registered_sources", _sources)
    monkeypatch.setattr(registry_view, "registered_tables", _tables)
    engine = _state([source], [orders], _LandsAll(), control).federation_engine.engine
    engine.catalog_qualified = True
    state.config = SimpleNamespace(sources=[source], tables=[orders])
    state.model_db = state.tenant_db = control

    calls: Counter[str] = Counter()
    real = query_residency.ensure_resident

    async def _counted(*args, **kwargs):
        calls["ensure_resident"] += 1
        return await real(*args, **kwargs)

    monkeypatch.setattr(query_residency, "ensure_resident", _counted)

    async def run(route: str = "DIRECT", rows: int = 1, *, probed: bool = False):
        with buffered.use(route, lambda _sql, _params: [(i,) for i in range(rows)]):
            state.federation_engine.engine = engine
            state.federation_engine.connector_pushdown = lambda _source: Capability()
            plan = await buffered.mod._govern_and_route_compiled(
                entry_statement(SQL),
                "analyst",
                state=state,
                buffered=probed,
                cache_hint=NO_CACHE_HINT,
                sdl_joins=True,
            )
            return plan, await buffered.mod._execute_plan(plan, state)

    return SimpleNamespace(
        state=state, run=run, calls=calls, control=control, orders=orders, monkeypatch=monkeypatch
    )


async def test_a_direct_read_is_not_refused_for_a_copy_with_no_clock(copied):
    plan, result = await copied.run()
    assert plan.route == Route.DIRECT and result.rows == [(0,)]
    assert plan.replicas_read == {}
    assert copied.control.acquires == 0


async def test_a_read_the_engine_answers_is_still_refused_for_it(copied):
    with pytest.raises(Exception, match="cache_ttl"):
        await copied.run("ENGINE")


async def test_a_repeated_direct_read_makes_no_check(copied, monkeypatch):
    """The model says a read of the table waits on its copy; a direct one asks nothing of it."""
    await copied.run()
    answers = await model_answers(copied.state)
    assert answers.judged == {_ORDERS_TABLE_ID}
    monkeypatch.setattr("provisa.pgwire._pipeline.answers_in_force", lambda _state: answers)
    copied.calls.clear()
    for _ in range(3):
        assert (await copied.run())[1].rows == [(0,)]
    assert copied.calls == Counter(), dict(copied.calls)
    assert copied.control.acquires == 0


@pytest.fixture
def landing(copied, monkeypatch):
    """What a probed read did, in order: its permits taken and given back, its copy made resident
    and its answer landed."""
    import provisa.executor.redirect as redirect

    did: list[str] = []
    read = {("pg", "sales", "orders"): datetime(2026, 12, 1, tzinfo=UTC)}

    @contextmanager
    def _permits(_state, _plan):
        did.append("permit")
        try:
            yield
        finally:
            did.append("released")

    async def _resident(_state, _sources, *, from_source, **_kw):
        if from_source:
            return Residency()
        did.append("resident")
        return Residency(replicas_read=read)

    async def _materialize(_state, tree, _delivery, _params, *, authorization):
        did.append("landed")
        assert tree is not None and authorization is not None
        return {"sink": "object-store", "redirect_url": "http://x", "row_count": None}

    monkeypatch.setattr(live_concurrency, "acquire_plan_permits", _permits)
    monkeypatch.setattr(query_residency, "ensure_resident", _resident)
    monkeypatch.setattr(redirect, "run_materialize", _materialize)
    return SimpleNamespace(did=did, read=read)


async def test_a_probe_that_fits_asks_nothing_of_the_copy(copied, landing):
    plan, result = await copied.run(rows=5, probed=True)
    assert len(result.rows) == 5 and result.redirect is None
    assert landing.did == ["permit", "released"] and plan.replicas_read == {}


async def test_a_probe_past_the_threshold_waits_for_the_copy_holding_no_permit(copied, landing):
    """The engine lands it, reading the copy. The copy's build needs a permit of the source, which
    may have but one: the read holds none while it waits."""
    plan, result = await copied.run(rows=6, probed=True)
    assert plan.route == Route.DIRECT and result.rows == [] and result.redirect is not None
    assert landing.did == ["permit", "released", "resident", "permit", "landed", "released"]
    assert plan.replicas_read == landing.read


@pytest.mark.parametrize(
    ("home_engine", "by_key", "refused"),
    [("snowflake", True, True), ("duckdb", False, False)],
    ids=["the home keeps rows by key", "the home reads the source in place"],
)
async def test_a_direct_read_is_still_held_to_the_home_region_of_its_table(
    copied, home_engine, by_key, refused
):
    """A table whose home keeps only the rows its own reads fetched by key is read nowhere else.
    One whose home keeps no copy is read at its source from every region: that this region's engine
    could not read the source in place decides nothing of a read its driver answers."""
    from provisa.core import process_region

    launched = launch_state()
    try:
        process_region.bind_launch(
            {
                "regions": [
                    {"id": r, "description": f"The {r} region", "purposes": ["residency"]}
                    for r in ("eu", "us")
                ]
            },
            requested="us",
        )
        copied.orders.region, copied.orders.row_materialize = "eu", by_key
        copied.state.foreign_regions = {
            "eu": ForeignRegion(
                "eu", "postgresql://eu/db", None, home_engine, "postgresql://eu/db", "replicas"
            )
        }
        if refused:
            with pytest.raises(HomeRegionUnavailable):
                await copied.run()
        else:
            assert (await copied.run())[1].rows == [(0,)]
    finally:
        restore_launch(launched)
