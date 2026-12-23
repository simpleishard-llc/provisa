# Copyright (c) 2026 Kenneth Stott
# Canary: 1858433e-1f2c-4617-a79a-349404b58c6c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view the event loop refreshes is read as fresh.

The loop's refresh landed the view's rows in its store but never told the MV registry, which is
what a read asks whether a view is fresh: only refresh_mv marked it. So a view the loop kept current
stayed stale -- its status stale, no row count -- and every read of it went to its definition. A
committed refresh now tells the registry: a change marks it fresh (with its rows when a full
replace knows them), an unchanged recompute keeps it fresh, a failure marks it failed."""

# Requirements: REQ-543, REQ-941

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from tests.region_launch import EU_US

from provisa.events import queue
from provisa.events.app_wiring import RegistryMarking
from provisa.events.processor import MVTableProcessor
from provisa.mv.models import Definition


@asynccontextmanager
async def _db(control_plane):
    yield control_plane.org()


def _view(db, generate, told):
    async def tell(change):
        told.append(change)

    return MVTableProcessor(
        "mv.gold",
        change_signal="ttl",
        watermark_column=None,
        dependents_of=lambda n: [],
        db=db,
        name="box-1",
        generate=generate,
        on_refreshed=tell,
    )


async def _refresh(control_plane, generate) -> list:
    told: list = []
    async with _db(control_plane) as db, db.acquire() as conn:
        up = await queue.post_event(conn, source_table="mv.silver", event_type="replace")
        await queue.fan_out(conn, up, ["mv.gold"])
        await _view(db, generate, told).process_pending(conn)
    return told


@pytest.mark.asyncio
async def test_a_changed_view_tells_its_change(control_plane):
    async def generate(pending, **_kw):
        return ("replace", {"rows": 5, "landed": "store.gold"}, "h1")

    assert await _refresh(control_plane, generate) == [
        ("replace", {"rows": 5, "landed": "store.gold"})
    ]


@pytest.mark.asyncio
async def test_an_unchanged_view_tells_none(control_plane):
    async def generate(pending, **_kw):
        return None

    assert await _refresh(control_plane, generate) == [None]


@pytest.mark.asyncio
async def test_a_failed_view_tells_its_error(control_plane):
    async def generate(pending, **_kw):
        raise RuntimeError("the engine is gone")

    [(event_type, payload)] = await _refresh(control_plane, generate)
    assert event_type == "error" and "the engine is gone" in payload["error"]


#: What :func:`_gold` is defined as: no view's build, so no model says what it reads through.
_BUILT = Definition(None, None, None)


class _Registry:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def mark_refreshed(self, mv_id, row_count, built):
        self.calls.append(("refreshed", mv_id, row_count, built))

    def mark_unchanged(self, mv_id, built):
        self.calls.append(("unchanged", mv_id, built))

    def mark_refresh_failed(self, mv_id, error):
        self.calls.append(("failed", mv_id, error))


@pytest.mark.parametrize(
    ("change", "call"),
    [
        (("replace", {"rows": 5, "landed": "x"}), ("refreshed", "view-gold", 5, _BUILT)),
        (
            ("delta", {"rows": 2, "delta": [], "landed": "x"}),
            ("refreshed", "view-gold", None, _BUILT),
        ),
        (("replace", {"window_id": "w", "sealed": True}), ("refreshed", "view-gold", None, _BUILT)),
        (None, ("unchanged", "view-gold", _BUILT)),
        (("error", {"error": "boom"}), ("failed", "view-gold", "boom")),
    ],
    ids=["replace", "delta", "bitemporal-seal", "unchanged", "error"],
)
@pytest.mark.asyncio
async def test_the_registry_is_told_what_the_refresh_did(
    change, call, control_plane, region_launch
):
    """Only a full replace knows the view's whole row count; a delta's rows are the delta's."""

    region_launch(EU_US, requested="eu")
    registry = _Registry()
    marking = RegistryMarking(
        registry, control_plane.org(), control_plane.org(holds="state"), engine=None
    )
    mv = _gold()
    assert await marking.started(mv)() is False
    await marking(mv)(change)
    assert registry.calls == [call]


@pytest.mark.asyncio
async def test_a_view_marked_refreshed_is_read_as_fresh(control_plane, region_launch):
    from provisa.mv.models import MVStatus
    from provisa.mv.registry import MVRegistry

    registry = MVRegistry()
    mv = _gold()
    registry.register(mv)
    assert mv.status != MVStatus.FRESH
    region_launch(EU_US, requested="eu")
    marking = RegistryMarking(
        registry, control_plane.org(), control_plane.org(holds="state"), engine=None
    )
    await marking.started(mv)()
    await marking(mv)(("replace", {"rows": 5, "landed": "x"}))
    assert mv.status == MVStatus.FRESH and mv.row_count == 5
    assert registry.get_fresh() == [mv]


def _gold():
    from provisa.mv.models import MVDefinition

    return MVDefinition(
        id="view-gold",
        source_tables=[],
        target_catalog="store",
        target_schema="mv_cache",
        sql="SELECT 1 AS x",
        refresh_interval=60,
    )


@pytest.mark.asyncio
async def test_a_build_the_loop_records_outlasts_the_regions_sweep(control_plane, region_launch):
    """The sweep each model reload runs over a region's state store removes a view's build row
    when the model holds no definition of that view (integrity.prune_state_parts). The loop
    recorded its build on the build row alone, so the next reload -- the other region's node
    starting -- removed it, and that region read the view's copy as not built. A view the loop
    builds is the model's as the coordinated refresh's is: its definition is held there."""
    from sqlalchemy import select

    from provisa.core.repositories.integrity import prune_state_parts
    from provisa.core.schema_org import mv_build_state
    from provisa.mv.registry import MVRegistry

    region_launch(EU_US, requested="eu")
    model, state = control_plane.org(), control_plane.org(holds="state")
    marking, mv = RegistryMarking(MVRegistry(), model, state, engine=None), _gold()
    await marking.started(mv)()
    await marking(mv)(("replace", {"rows": 5, "landed": "x"}))
    await prune_state_parts(model, state)
    async with state.acquire() as conn:
        rows = (await conn.execute_core(select(mv_build_state.c.mv_id))).fetchall()
    assert [r[0] for r in rows] == ["view-gold"]


@pytest.mark.asyncio
async def test_a_view_redefined_while_the_loop_builds_it_is_not_fresh(control_plane, region_launch):
    """The loop's build is marked as of the definition it started with; the next one finds the
    rows held are another definition's, and is told to build whole."""
    from provisa.mv.models import MVStatus
    from provisa.mv.registry import MVRegistry

    region_launch(EU_US, requested="eu")
    registry, mv = MVRegistry(), _gold()
    mv.semantic_sql = "SELECT 1 AS x"
    registry.register(mv)
    marking = RegistryMarking(
        registry, control_plane.org(), control_plane.org(holds="state"), engine=None
    )
    landed = ("replace", {"rows": 5, "landed": "x"})

    assert await marking.started(mv)() is False  # nothing is held yet
    mv.semantic_sql = "SELECT 2 AS x"
    await marking(mv)(landed)
    assert mv.status == MVStatus.STALE

    assert await marking.started(mv)() is True
    await marking(mv)(landed)
    assert mv.status == MVStatus.FRESH
    assert await marking.started(mv)() is False


@pytest.mark.parametrize("another", [True, False])
@pytest.mark.asyncio
async def test_rows_of_another_definition_are_built_whole_by_the_loop(control_plane, another):
    """The output gate compares what is built with what is held, as of one definition: it keeps
    no rows of another."""
    forced: list[bool] = []

    async def generate(pending, **kw):
        forced.append(kw["forced"])
        return None

    async with _db(control_plane) as db, db.acquire() as conn:
        up = await queue.post_event(conn, source_table="mv.silver", event_type="replace")
        await queue.fan_out(conn, up, ["mv.gold"])
        view = _view(db, generate, [])

        async def told() -> bool:
            return another

        view._on_started = told
        await view.process_pending(conn)
    assert forced == [another]


@pytest.mark.parametrize(
    "change",
    [("replace", {"rows": 5, "landed": "x"}), ("delta", {"rows": 2, "landed": "x"}), None],
    ids=["replace", "delta", "unchanged"],
)
@pytest.mark.asyncio
async def test_a_view_is_fresh_only_once_its_build_is_recorded(
    change, control_plane, region_launch, monkeypatch
):
    """REQ-1920: a read of a view's stored rows is answered from its record's completion time.
    The loop marked the registry fresh before it recorded the build, so a reader that listed the
    view fresh (provisioning's setup, run 51051256062) read it while the record held no completion
    time and was refused. The record is written first."""
    from provisa.mv import coordination

    order: list[str] = []
    recorded = coordination.record_build

    async def record_build(*args, **kwargs):
        await recorded(*args, **kwargs)
        order.append("recorded")

    monkeypatch.setattr(coordination, "record_build", record_build)

    class _Told(_Registry):
        def mark_refreshed(self, mv_id, row_count, built):
            order.append("fresh")

        def mark_unchanged(self, mv_id, built):
            order.append("fresh")

    region_launch(EU_US, requested="eu")
    marking = RegistryMarking(
        _Told(), control_plane.org(), control_plane.org(holds="state"), engine=None
    )
    mv = _gold()
    await marking.started(mv)()
    await marking(mv)(change)
    assert order == ["recorded", "fresh"]
