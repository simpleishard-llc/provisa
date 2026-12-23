# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0c4b0e-6d47-4a59-9f7e-2b1d8c5e7a10
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Stored rows answer only the definition they were built from, whatever this process remembers.

What a view's stored rows were built from is held in memory by the process that built them, and
by the region's record (``mv_build_state.materialized_definition_version``). A save registers the
view anew and a restart forgets everything, so the record is what is asked then:

- a view kept by ``@change``, and one inheriting its versions, are rebuilt whole when the record
  names another definition, never added to;
- a view the event loop keeps with ``persist`` upsert or append is replaced whole then, and is
  never judged unchanged by the hash of another definition's rows;
- a copy another region keeps is read only while that region's record names the definition of
  now, which both regions compute alike;
- a worker that has not loaded a redefinition yet cannot claim, nor overwrite, the build of the
  definition of now."""

# ruff: noqa: F811 -- the fixtures imported below are requested by name

# Requirements: REQ-862, REQ-879, REQ-1921, REQ-1922, REQ-2109, REQ-2249, REQ-965

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import update

import tests.unit.test_bitemporal_inherit as inherit
import tests.unit.test_code_resolver_change as change
import tests.unit.test_region_views as region_views
from provisa.core.region_stores import HomeRegionUnavailable
from provisa.core.schema_org import mv_build_state
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from tests.helpers import build_through_a_stand_in_pipeline, hold_registered_tables
from tests.region_launch import EU_US
from tests.unit.test_code_resolver_change import calls, source  # noqa: F401 -- fixtures
from tests.unit.test_region_views import eu_state_db, node_in_us  # noqa: F401 -- fixtures
from tests.unit.test_view_builds_by_definition import org  # noqa: F401 -- fixtures
from tests.unit.test_withdrawn_view_build import model, rebuilt  # noqa: F401 -- fixtures

pytestmark = pytest.mark.unit


# --- a view kept by @change -----------------------------------------------------------------------


class _Store:
    """The store's two write faces over rows kept by key."""

    def __init__(self, key: list[str]) -> None:
        self.key, self.rows = key, []

    def _put(self, rows: list[dict]) -> None:
        keys = {tuple(r[k] for k in self.key) for r in rows}
        self.rows = [r for r in self.rows if tuple(r[k] for k in self.key) not in keys] + rows

    async def persist_mv_table(self, *, rows, persist, **_: Any) -> str:
        if persist == "replace":
            self.rows = list(rows)
        elif persist == "append":
            self.rows += list(rows)
        else:
            self._put(list(rows))
        return "landed"

    async def apply_cdc_events(self, *, events, **_: Any) -> dict:
        self._put([e.row for e in events])
        return {}


def _view_processor(db: Any, generate: Any, on_started: Any, told: list) -> Any:
    from provisa.events.processor import MVTableProcessor

    async def tell(changed):
        told.append(changed)

    return MVTableProcessor(
        "mv.t",
        change_signal="ttl",
        watermark_column=None,
        dependents_of=lambda n: [],
        db=db,
        name="box-1",
        generate=generate,
        on_refreshed=tell,
        on_started=on_started,
    )


def _loop(db: Any, mv: MVDefinition, generate: Any) -> Any:
    """One fire of the event loop's build of ``mv``: started, generated through the processor,
    marked in its registry and on the region's record."""
    from provisa.events.app_wiring import RegistryMarking

    registry = MVRegistry()
    registry.register(mv)
    marking = RegistryMarking(registry, db, db, engine=None)
    processor = _view_processor(db, generate, marking.started(mv), [])
    mark = marking(mv)

    async def fire(prior_hash: str | None = None) -> Any:
        made = await processor.handle([], prior_hash=prior_hash)
        await mark(made[:2] if made else None)
        return made

    return fire


def _restarted(mv: MVDefinition, sql: str) -> MVDefinition:
    """``mv`` as a save registers it anew, or a process that just started: nothing in memory says
    what its stored rows are of."""
    fresh = change._mv()
    fresh.view_schema = mv.view_schema
    fresh.semantic_sql = fresh.sql = sql
    return fresh


@pytest.mark.parametrize("how", ["in this process", "after a save or a restart"])
async def test_a_view_kept_by_change_and_redefined_is_rebuilt_whole(
    control_plane,
    calls,
    region_launch,
    monkeypatch,
    how,
):
    from provisa.mv import change_refresh
    from provisa.mv import refresh as refresh_mod

    region_launch(EU_US, requested="eu")
    monkeypatch.setattr(refresh_mod, "started_definition", lambda mv: mv.definition)
    db = control_plane.org()
    state, store = change._state(db), _Store(["store_id", "region_id"])
    mv = change._mv()
    mv.view_schema = "views"
    calls.answers.append([change._row(1, 10, 5), change._row(2, 20, 7)])
    await _loop(db, mv, change_refresh.change_generate(state, store, mv))()

    redefined = "SELECT * FROM match_stores('open_stores', 'regions') AS m"
    if how == "in this process":
        mv.semantic_sql = mv.sql = redefined
    else:
        mv = _restarted(mv, redefined)
    calls.answers.append([change._row(3, 30, 9)])
    await _loop(db, mv, change_refresh.change_generate(state, store, mv))()

    assert calls.made[1]["args"]["since"] is None  # whole: the old cursor is not passed
    assert [r["store_id"] for r in store.rows] == [3]
    assert mv.status == MVStatus.FRESH


# --- a view inheriting its versions ---------------------------------------------------------------


@pytest.mark.parametrize("how", ["in this process", "after a save or a restart"])
async def test_a_view_inheriting_its_versions_and_redefined_is_rebuilt_whole(
    control_plane, region_launch, monkeypatch, how
):
    from provisa.mv.coordination import record_build
    from provisa.mv.refresh import refresh_mv

    region_launch(EU_US, requested="eu")
    hold_registered_tables(monkeypatch, "fin.payments")
    build_through_a_stand_in_pipeline(monkeypatch)
    ledger = control_plane.org()
    world = inherit.World(monkeypatch)
    await refresh_mv(world.engine, world.mv, world.registry, ledger=ledger)
    # The region's record of that build, as the fleet's commit or the event loop writes it.
    assert world.mv.built is not None
    await record_build(ledger, world.mv.id, definition_version=world.mv.built.version)
    assert len(world.read()) == 3

    store_b = inherit.VIEW_SQL.replace("GROUP BY", "WHERE store = 'B' GROUP BY")
    if how == "in this process":
        world.mv.sql = world.mv.semantic_sql = store_b
    else:
        old = world.mv
        world.registry = MVRegistry()
        world.mv = MVDefinition(
            id=old.id,
            source_tables=[],
            target_catalog="memory",
            target_schema="mvs",
            sql=store_b,
            semantic_sql=store_b,
            bitemporal=inherit.inherited_spec(store_b, [inherit._row()]),
        )
        world.registry.register(world.mv)
    await refresh_mv(world.engine, world.mv, world.registry, ledger=ledger)

    assert world.mv.status == MVStatus.FRESH, world.mv.last_error
    assert sorted(world.read()) == [("B", "2026-10-01", 50)]


# --- a view the event loop keeps with persist upsert or append ------------------------------------


def _persisted(persist: str, sql: str) -> MVDefinition:
    return MVDefinition(
        id="view-views.t",
        source_tables=[],
        target_catalog="c",
        target_schema="s",
        view_table="t",
        view_schema="views",
        sql=sql,
        semantic_sql=sql,
        persist=persist,
        primary_key=["id"],
    )


_ROWS = {"D1": [{"id": 1, "r": "east"}, {"id": 2, "r": "west"}], "D2": [{"id": 2, "r": "west"}]}


def _persist_generate(store: _Store, persist: str, mv_of: Any) -> Any:
    from provisa.events.handlers import make_mv_generate

    async def run():
        return list(_ROWS[mv_of().semantic_sql])

    return make_mv_generate(
        store,
        schema="s",
        table="t",
        columns=[("id", "int"), ("r", "text")],
        run_query=run,
        persist=persist,
        pk_columns=["id"],
    )


@pytest.mark.parametrize("persist", ["replace", "upsert", "append"])
@pytest.mark.parametrize("how", ["in this process", "after a save or a restart"])
async def test_a_view_the_loop_keeps_is_replaced_whole_when_redefined(
    control_plane, region_launch, monkeypatch, how, persist
):
    from provisa.mv import refresh as refresh_mod

    region_launch(EU_US, requested="eu")
    monkeypatch.setattr(refresh_mod, "started_definition", lambda mv: mv.definition)
    db, store = control_plane.org(), _Store(["id"])
    held = [_persisted(persist, "D1")]
    fire = _loop(db, held[0], _persist_generate(store, persist, lambda: held[0]))
    first = await fire()
    assert store.rows == _ROWS["D1"]

    if how == "in this process":
        held[0].semantic_sql = "D2"
    else:
        held[0] = _persisted(persist, "D2")
        fire = _loop(db, held[0], _persist_generate(store, persist, lambda: held[0]))
    await fire(prior_hash=first[2])

    assert store.rows == _ROWS["D2"]
    assert held[0].status == MVStatus.FRESH


async def test_rows_of_another_definition_are_never_judged_unchanged_by_the_last_hash(
    control_plane, region_launch, monkeypatch
):
    """The store holds D2's rows while the loop's last hash is D1's: the view defined as D1 again
    is rebuilt, not marked fresh over D2's rows."""
    from provisa.mv import refresh as refresh_mod

    region_launch(EU_US, requested="eu")
    monkeypatch.setattr(refresh_mod, "started_definition", lambda mv: mv.definition)
    db, store = control_plane.org(), _Store(["id"])
    held = [_persisted("upsert", "D1")]
    first = await _loop(db, held[0], _persist_generate(store, "upsert", lambda: held[0]))()
    held[0] = _persisted("upsert", "D2")
    await _loop(db, held[0], _persist_generate(store, "upsert", lambda: held[0]))()
    assert store.rows == _ROWS["D2"]

    held[0] = _persisted("upsert", "D1")
    made = await _loop(db, held[0], _persist_generate(store, "upsert", lambda: held[0]))(
        prior_hash=first[2]
    )

    assert made is not None  # landed, not judged unchanged
    assert store.rows == _ROWS["D1"]


async def test_a_view_never_built_is_built_as_ever(control_plane, region_launch, monkeypatch):
    """Nothing is held yet: the first build is told nothing of another definition."""
    from provisa.events.app_wiring import RegistryMarking
    from provisa.mv import refresh as refresh_mod

    region_launch(EU_US, requested="eu")
    monkeypatch.setattr(refresh_mod, "started_definition", lambda mv: mv.definition)
    db = control_plane.org()
    mv = _persisted("upsert", "D1")
    registry = MVRegistry()
    registry.register(mv)
    assert await RegistryMarking(registry, db, db, engine=None).started(mv)() is False


# --- a copy another region keeps ------------------------------------------------------------------


async def _record(db: Any, version: str | None) -> None:
    async with db.acquire() as conn:
        await conn.execute_core(
            update(mv_build_state).values(materialized_definition_version=version)
        )


@pytest.mark.parametrize("held", ["of another definition", "building:"])
async def test_a_copy_another_region_keeps_of_another_definition_is_refused_by_name(
    eu_state_db,
    monkeypatch,
    node_in_us,
    held,
):
    from provisa.federation.query_residency import read_home_views

    backend = region_views._Backend()
    state = region_views._state(eu_state_db, backend, monkeypatch)
    await region_views._built(eu_state_db, datetime(2026, 10, 5, tzinfo=UTC))
    (mv,) = state.mv_registry.all()
    await _record(eu_state_db, held + mv.definition.version if held == "building:" else held)

    with pytest.raises(HomeRegionUnavailable, match="holds rows of another definition") as refused:
        await read_home_views(state, backend, [42])
    assert refused.value.params == {"table": "eu_sales", "region": "eu"}
    assert backend.attached == []


@pytest.mark.parametrize("held", ["of now", None], ids=["its own", "copied in with its record"])
async def test_a_copy_another_region_keeps_of_the_definition_of_now_is_read(
    eu_state_db,
    monkeypatch,
    node_in_us,
    held,
):
    from provisa.federation.query_residency import HomeView, read_home_views

    backend = region_views._Backend()
    state = region_views._state(eu_state_db, backend, monkeypatch)
    built_at = datetime(2026, 10, 5, tzinfo=UTC)
    await region_views._built(eu_state_db, built_at)
    (mv,) = state.mv_registry.all()
    await _record(eu_state_db, None if held is None else mv.definition.version)

    assert await read_home_views(state, backend, [42]) == [HomeView("eu", mv.name, built_at)]


# --- a worker on an older model -------------------------------------------------------------------


async def _build_stamp(db: Any) -> int:
    from provisa.core import config_stamp

    return (await config_stamp.read(db))[config_stamp.BUILD]


async def test_a_worker_that_has_not_loaded_a_redefinition_cannot_overwrite_its_build(
    org,
    monkeypatch,
    region_launch,
):
    """Worker A has loaded the redefined view and built it; worker B still holds the model it had
    before, and its refresh neither claims the view nor writes its old rows."""
    from provisa.api.app import state
    from provisa.lineage import InputVersion
    from provisa.mv.refresh import refresh_mv
    from tests.unit.test_view_builds_by_definition import ALL, WEST

    region_launch(EU_US, requested="eu")

    async def signals(_engine, tables):
        return [InputVersion("5", "watermark") for _ in tables]

    monkeypatch.setattr("provisa.mv.input_signals.gather_input_signals", signals)
    loaded: dict[str, int] = {}
    runtime = state._active_runtime()
    monkeypatch.setattr(runtime, "build_stamp", runtime.build_stamp)
    stores = {"store": org.model, "ledger": org.model}

    async def refresh(worker: str) -> MVDefinition:
        runtime.build_stamp = loaded[worker]
        held = held_by[worker]
        state.mv_registry, state.view_sql_map = held
        mv = org.mv("views.t")
        await refresh_mv(org.engine, mv, state.mv_registry, writer=worker, **stores)
        return mv

    held_by: dict[str, Any] = {}
    await org.save("views.t", ALL)
    await org.build()
    loaded["A"] = loaded["B"] = await _build_stamp(org.model)
    held_by["A"] = (state.mv_registry, state.view_sql_map)
    assert (await refresh("A")).status == MVStatus.FRESH
    # B, a second worker, loads the same model.
    state.mv_registry, state.view_sql_map = MVRegistry(), {}
    await org.build()
    held_by["B"] = (state.mv_registry, state.view_sql_map)

    await org.save("views.t", WEST)
    state.mv_registry, state.view_sql_map = held_by["A"]
    await org.build()
    held_by["A"] = (state.mv_registry, state.view_sql_map)
    loaded["A"] = await _build_stamp(org.model)
    a = await refresh("A")
    assert (a.status, org.rows("views.t")) == (MVStatus.FRESH, [(2, "west")])

    b = await refresh("B")
    assert b.status != MVStatus.FRESH
    assert org.rows("views.t") == [(2, "west")]
    async with org.model.acquire() as conn:
        (recorded,) = (
            await conn.execute_core(mv_build_state.select().where(mv_build_state.c.mv_id == a.id))
        ).fetchall()
    assert recorded.materialized_definition_version == a.definition.version


async def test_a_claim_never_replaces_another_definitions_build_it_was_not_told_of(control_plane):
    from provisa.mv.coordination import claim_refresh, commit_refresh, ensure_build_row

    db = control_plane.org()
    mv = _persisted("replace", "D1")
    await ensure_build_row(db, mv)
    assert await claim_refresh(db, mv.id, "A", "v1", definition_version="d2")
    assert await commit_refresh(
        db, mv.id, "A", row_count=1, input_version="v1", definition_version="d2", snapshot_id=None
    )
    assert not await claim_refresh(db, mv.id, "B", "v1", definition_version="d1")
    assert not await claim_refresh(db, mv.id, "B", "v1", definition_version="d1", replaces="d0")
    assert await claim_refresh(db, mv.id, "B", "v1", definition_version="d1", replaces="d2")
