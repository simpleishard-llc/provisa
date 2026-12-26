# Copyright (c) 2026 Kenneth Stott
# Canary: 5d373b19-03a8-4d15-9012-4df5db03676c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-01): an entity view just registered gets its first build after the
schema build that registered it, through the materialized view machinery like any view -- on a
background worker, as the redefined views' rebuilds are (mv.view_rebuild.rebuild_redefined), so
the build's after-answer pass, a boot's included, never waits for it. A view is built once: a
run that finds its stored table standing, or another run building it, does not build it again."""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.entities import served, views
from provisa.mv.models import MVDefinition
from provisa.mv.registry import MVRegistry


def _view_mv(view: served.ServedTable) -> MVDefinition:
    return MVDefinition(
        id=view.mv_id,
        source_tables=[],
        target_catalog="mat_store",
        target_schema="views_store",
        target_table=f"store_{view.table_name}",
        sql="SELECT 1",
        view_schema=view.schema_name,
        view_table=view.table_name,
        entity_view=(view.kind, view.key),
    )


class _Store:
    """The entity store: a view's stored table stands once its build has written it."""

    def __init__(self) -> None:
        self.standing: set[str] = set()

    async def exists(self, view: served.ServedTable) -> bool:
        return view.mv_id in self.standing


@pytest.fixture
def org():
    token = set_current_org("org-entity-first-builds")
    yield
    reset_current_org(token)


@pytest.fixture
def entity_views(monkeypatch, org):
    """A runtime holding entity party's hub and its domain crm's link view, unbuilt. Each build
    the machinery runs is recorded in built and in the region's record, and writes the view's
    stored table, after a few turns of the loop (a build takes time)."""
    from datetime import UTC, datetime

    store = _Store()
    built: list[str] = []

    async def built_at(tenant_db, mv_ids):
        return {i: datetime.now(UTC) for i in mv_ids if i in built}

    monkeypatch.setattr("provisa.mv.coordination.built_at", built_at)

    async def _build(state, kind, key, view, book):
        for _ in range(5):
            await asyncio.sleep(0)
        built.append(view.mv_id)
        store.standing.add(view.mv_id)

    async def refresh_mv(engine, mv, registry, **kw):
        await views.build(state, *mv.entity_view)
        registry.mark_refreshed(mv.id, None, mv.definition)

    monkeypatch.setattr(views, "entity_store", lambda state, reason: store)
    monkeypatch.setattr(views, "_build", _build)
    monkeypatch.setattr("provisa.mv.refresh.refresh_mv", refresh_mv)
    registry = MVRegistry()
    for view in (served.link_table("crm"), served.hub_table("party")):
        registry.register(_view_mv(view))
    state = SimpleNamespace(
        model_db=None, tenant_db=None, mv_registry=registry, federation_engine=None
    )
    return SimpleNamespace(state=state, store=store, built=built)


async def test_a_second_run_builds_nothing_the_first_built(entity_views):
    state = entity_views.state
    first = await views.first_builds(state)
    assert sorted(first) == sorted(entity_views.built)
    assert len(first) == 2
    assert await views.first_builds(state) == []
    assert len(entity_views.built) == 2


async def test_a_run_started_while_another_builds_builds_nothing_again(entity_views):
    """A pass that starts while the one before it is still building its views (the builds are
    detached, so passes overlap) waits for that run and builds none of its views again."""
    state = entity_views.state
    one, two = await asyncio.gather(views.first_builds(state), views.first_builds(state))
    assert sorted(entity_views.built) == sorted(set(entity_views.built))
    assert len(entity_views.built) == 2
    assert sorted(one + two) == sorted(entity_views.built)


async def test_a_waiting_run_cancelled_leaves_the_run_it_waits_for(entity_views, monkeypatch):
    """A shutdown that cancels a run waiting for another's builds ends that wait alone: the run
    under way finishes and answers what it built, and the next waiter is answered too."""
    state = entity_views.state
    release = asyncio.Event()
    build = views._build

    async def held(*args):
        await release.wait()
        await build(*args)

    monkeypatch.setattr(views, "_build", held)
    running = asyncio.create_task(views.first_builds(state))
    await asyncio.sleep(0)
    cancelled = asyncio.create_task(views.first_builds(state))
    waiting = asyncio.create_task(views.first_builds(state))
    await asyncio.sleep(0)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    release.set()
    assert sorted(await running) == sorted(entity_views.built)
    assert len(entity_views.built) == 2
    assert await waiting == []


async def test_a_view_whose_refresh_built_nothing_is_not_counted_as_built(
    entity_views, monkeypatch
):
    """A refresh that returns with nothing built (refused by the machinery) is no first build
    run: the view is not among the ids, and the next run tries it again."""
    from provisa.mv import refresh

    state = entity_views.state
    hub = served.hub_table("party").mv_id
    links = served.link_table("crm").mv_id
    machinery = refresh.refresh_mv

    async def refuses_the_hub(engine, mv, registry, **kw):
        if mv.id != hub:
            await machinery(engine, mv, registry, **kw)

    monkeypatch.setattr(refresh, "refresh_mv", refuses_the_hub)
    assert await views.first_builds(state) == [links]
    assert entity_views.built == [links]
    monkeypatch.setattr(refresh, "refresh_mv", machinery)
    assert await views.first_builds(state) == [hub]
    assert entity_views.built == [links, hub]


async def test_a_view_whose_table_stands_without_a_recorded_build_is_built(entity_views):
    """The text scanner writes a link table's mentions into its stored table before the view's
    first build reaches it: the table stands, but no build of the view is recorded, and a read of
    it is refused until one is (REQ-1920). The first builds build it."""
    state = entity_views.state
    links = served.link_table("crm")
    entity_views.store.standing.add(links.mv_id)
    ran = await views.first_builds(state)
    assert links.mv_id in ran
    assert sorted(entity_views.built) == sorted([links.mv_id, served.hub_table("party").mv_id])


async def test_a_view_redefined_since_its_rows_were_built_is_built_again(entity_views):
    """A sandbox's entity views are carried in built from its template (REQ-2006). A later
    model build that defines one otherwise than its rows were built (``app_rebuild``) marks it
    stale; the redefined views' rebuilds leave a view the entity machinery owns to it
    (``view_rebuild._store_alone``), and a build already recorded was not built again: the retail
    sandbox's hub, values and link views stayed stale (demo bundles run 51065305689)."""
    from provisa.mv.models import Definition, MVStatus

    state = entity_views.state
    await views.first_builds(state)
    hub = state.mv_registry.get(served.hub_table("party").mv_id)
    hub.built = Definition(hub.view, "SELECT 0", None)
    hub.status = MVStatus.STALE
    assert hub.built_for_another
    assert await views.first_builds(state) == [hub.id]
    assert entity_views.built.count(hub.id) == 2


async def test_a_view_left_stale_with_its_own_rows_is_built_again(entity_views):
    """A sandbox's entity views are carried in fresh with the template's record (REQ-2006). A
    later model build of the sandbox that gives one SQL other than its first model's marks it
    stale (``app_rebuild``: not what its rows were built for); the record, which holds the
    template's build of the view as it is defined now, then settles its rows as the view's own
    (``view_rebuild.settle``). Not built for another, a completed build was not built again, and
    nothing else builds a stale entity view: the retail sandbox's hub, values and link views stayed
    'stale' with no error (demo bundles run 51095894163)."""
    from provisa.mv.models import MVStatus

    state = entity_views.state
    await views.first_builds(state)
    hub = state.mv_registry.get(served.hub_table("party").mv_id)
    assert hub.status == MVStatus.FRESH
    hub.status = MVStatus.STALE
    hub.built = hub.settled = hub.definition
    assert hub.holds_its_own and not hub.built_for_another
    assert await views.first_builds(state) == [hub.id]
    assert entity_views.built.count(hub.id) == 2
    assert hub.status == MVStatus.FRESH


async def test_a_view_whose_refresh_failed_is_left_to_its_refresh(entity_views):
    """A stale view whose last build failed is named with its error and retried by its entity's
    refresh, not by every build's pass."""
    from provisa.mv.models import MVStatus

    state = entity_views.state
    await views.first_builds(state)
    hub = state.mv_registry.get(served.hub_table("party").mv_id)
    state.mv_registry.mark_refresh_failed(hub.id, "no such table: parties")
    assert hub.status == MVStatus.STALE
    assert await views.first_builds(state) == []


async def test_a_view_of_another_definition_whose_refresh_failed_is_left_to_its_refresh(
    entity_views,
):
    """A view whose rows are of another definition and whose rebuild then failed is retried by
    its entity's refresh, not by every build's pass: the swap lane's Trino engine failed each
    entity hub's build (a merge into a table with no primary key), and every after-answer pass
    built all three again until the runner was shut down (runs 51126112072, 51144770815)."""
    from provisa.mv.models import Definition, MVStatus

    state = entity_views.state
    await views.first_builds(state)
    hub = state.mv_registry.get(served.hub_table("party").mv_id)
    hub.built = Definition(hub.view, "SELECT 0", None)
    state.mv_registry.mark_refresh_failed(hub.id, "can not perform merge without primary keys")
    assert hub.built_for_another and hub.status == MVStatus.STALE
    assert await views.first_builds(state) == []
    assert entity_views.built.count(hub.id) == 1


async def test_with_no_entity_view_registered_nothing_is_started(org):
    state = SimpleNamespace(
        model_db=None, tenant_db=None, mv_registry=MVRegistry(), federation_engine=None
    )
    assert views.start_first_builds(state) is None


async def test_the_build_pass_does_not_wait_for_the_first_builds(monkeypatch, org):
    """The after-answer pass's view rebuilds step (a boot's, which /health waits on) starts the
    entity views' first builds and returns while they run; they run to the end detached."""
    from provisa.api import app, rebuild_trace
    from provisa.mv import transform_view_rules, view_rebuild
    from provisa.reference_library import domain_tables

    release = threading.Event()
    started = threading.Event()
    ended = threading.Event()

    async def held_first_builds(state):
        started.set()
        await asyncio.to_thread(release.wait, 30)
        ended.set()
        return []

    async def nothing(state):
        return []

    monkeypatch.setattr(view_rebuild, "rebuild_redefined", nothing)
    monkeypatch.setattr(transform_view_rules, "rebuild_for_rules", nothing)
    monkeypatch.setattr(domain_tables, "first_builds", nothing)
    monkeypatch.setattr(views, "first_builds", held_first_builds)
    monkeypatch.setattr(views, "_registered_builds", lambda state: [object()])

    steps = app._after_answer_steps(
        runtime=SimpleNamespace(role_build_inputs=None, org_id="org-entity-first-builds"),
        env="prod",
        announce=False,
        checked={},
        names=None,
        build=None,
    )
    try:
        await asyncio.wait_for(steps[rebuild_trace.VIEW_REBUILDS](), timeout=10)
        assert await asyncio.to_thread(started.wait, 10)
        assert not ended.is_set()
    finally:
        release.set()
    assert await asyncio.to_thread(ended.wait, 10)


@pytest.mark.parametrize(
    ("org_id", "from_image", "starts"),
    [
        ("sbxtplhasuramigration", True, False),
        ("sbxtplhasuramigration", False, True),
        ("sbxf137deb38634", True, True),
    ],
    ids=["imported-template", "template-prepared-here", "sandbox"],
)
async def test_an_imported_templates_runtime_build_starts_no_entity_view_build(
    monkeypatch, org_id, from_image, starts
):
    """The first open of a demo carrying a replica builds the imported template's runtime, whose
    registry holds each entity view stale: the template's record says they are built, and the open
    copies it next. Built again by that runtime's after-answer pass, a view was 'refreshing' as
    the open read its record and the visitor was answered 500 (hasuramigration:
    entity_links__crm, integration run 51322966846). A tier that prepares its templates itself
    rebuilds their model, records and all, so there the pass still builds them (REQ-2006)."""
    from provisa.api import app, demo_templates, rebuild_trace
    from provisa.mv import transform_view_rules, view_rebuild
    from provisa.reference_library import domain_tables

    async def nothing(state):
        return []

    started: list[object] = []
    monkeypatch.setattr(view_rebuild, "rebuild_redefined", nothing)
    monkeypatch.setattr(transform_view_rules, "rebuild_for_rules", nothing)
    monkeypatch.setattr(domain_tables, "first_builds", nothing)
    monkeypatch.setattr(views, "start_first_builds", started.append)
    monkeypatch.setattr(demo_templates, "from_image", lambda: from_image)

    steps = app._after_answer_steps(
        runtime=SimpleNamespace(role_build_inputs=None, org_id=org_id),
        env="prod",
        announce=False,
        checked={},
        names=None,
        build=None,
    )
    token = set_current_org(org_id)
    try:
        await steps[rebuild_trace.VIEW_REBUILDS]()
    finally:
        reset_current_org(token)
    assert bool(started) is starts


async def test_a_build_whose_source_moved_on_runs_again_until_its_source_is_read(
    entity_views, monkeypatch
):
    """REQ-2475: a restart registers a GraphQL source anew, and the party reading it was refused
    until its rows were read again. Nothing asked for the build after that, so the entity stayed
    failed. Whatever asked for the refused build, it is run again on the model as stored."""
    from provisa.api._entity_tables import scan_book
    from provisa.entities.runner import EntityRefreshFailed
    from provisa.federation.backend import SourceNotAttached

    state, build = entity_views.state, views._build
    read_again: list[bool] = []

    async def moved(state, kind, key, view, book):
        if len(read_again) < 2:
            try:
                raise SourceNotAttached("duckdb", "staff", "graphql.employees", "x", moved_on=True)
            except SourceNotAttached as exc:
                raise EntityRefreshFailed("party", str(exc)) from exc
        await build(state, kind, key, view, book)

    async def refresh_mv(engine, mv, registry, **kw):
        try:
            await views.build(state, *mv.entity_view)
        except EntityRefreshFailed as exc:
            registry.mark_refresh_failed(mv.id, str(exc))
        else:
            registry.mark_refreshed(mv.id, None, mv.definition)

    async def _rebuild_schemas(**kw):
        assert kw == {"announce": False, "if_stale": True}
        read_again.append(True)

    started: list[object] = []
    monkeypatch.setattr(views, "_build", moved)
    monkeypatch.setattr("provisa.mv.refresh.refresh_mv", refresh_mv)
    monkeypatch.setattr("provisa.api.app._rebuild_schemas", _rebuild_schemas)
    monkeypatch.setattr(views, "start_first_builds", started.append)
    monkeypatch.setattr(views, "MOVED_ON_POLL_S", 0)
    await views.first_builds(state)
    assert len(read_again) == 2
    assert sorted(entity_views.built) == sorted(mv.id for mv in state.mv_registry.all())
    assert scan_book().moved_on == set()
    assert started == [state]  # one run asks for every such build


async def test_a_build_refused_for_any_other_reason_is_not_run_again(entity_views, monkeypatch):
    from provisa.api._entity_tables import scan_book
    from provisa.federation.backend import SourceNotAttached

    asked: list[str] = []

    async def unreachable(state, kind, key, view, book):
        asked.append(view.mv_id)
        raise SourceNotAttached("duckdb", "staff", "graphql.employees", "no route to host")

    async def refresh_mv(engine, mv, registry, **kw):
        try:
            await views.build(entity_views.state, *mv.entity_view)
        except SourceNotAttached as exc:
            registry.mark_refresh_failed(mv.id, str(exc))

    monkeypatch.setattr(views, "_build", unreachable)
    monkeypatch.setattr("provisa.mv.refresh.refresh_mv", refresh_mv)
    await views.first_builds(entity_views.state)
    assert len(asked) == 2
    assert scan_book().moved_on == set()


async def test_a_waiting_build_the_machinery_refuses_ends_the_wait(entity_views, monkeypatch):
    """A view refused before its build (an input it may not read whole) never runs the build that
    would take it off the waiting ones: the run ends, and does not hold up the org's later runs."""
    from provisa.api._entity_tables import scan_book
    from provisa.federation.backend import SourceNotAttached

    asked: list[str] = []

    async def moved(state, kind, key, view, book):
        raise SourceNotAttached("duckdb", "staff", "graphql.employees", "x", moved_on=True)

    async def refresh_mv(engine, mv, registry, **kw):
        asked.append(mv.id)
        if asked.count(mv.id) > 1:
            registry.mark_refresh_failed(mv.id, "its input is not readable whole")
            return
        try:
            await views.build(entity_views.state, *mv.entity_view)
        except SourceNotAttached as exc:
            registry.mark_refresh_failed(mv.id, str(exc))

    async def _rebuild_schemas(**kw):
        return None

    monkeypatch.setattr(views, "_build", moved)
    monkeypatch.setattr("provisa.mv.refresh.refresh_mv", refresh_mv)
    monkeypatch.setattr("provisa.api.app._rebuild_schemas", _rebuild_schemas)
    monkeypatch.setattr(views, "start_first_builds", lambda state: None)
    monkeypatch.setattr(views, "MOVED_ON_POLL_S", 0)
    await asyncio.wait_for(views.first_builds(entity_views.state), 20)
    assert len(asked) == 4
    assert scan_book().moved_on == set()
