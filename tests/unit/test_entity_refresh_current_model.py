# Copyright (c) 2026 Kenneth Stott
# Canary: 3b8e1f64-7c2a-4d95-a0e6-58f1c9d24b37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: an entity refresh replaces the stored rows of a view the model redefined only on a
worker holding the model as stored (``mv.refresh``: model_current). The refresh's own writes to the
model -- each view's build record, seeded on its first build -- are made before any view is
built, and the worker is brought to the model as stored after them, so no view's build is refused
for a write the same refresh made."""

# Requirements: REQ-2281

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

from provisa.core.request_context import current_org


class _Conn:
    @contextlib.asynccontextmanager
    async def transaction(self):
        yield


@contextlib.asynccontextmanager
async def _acquire():
    yield _Conn()


@pytest.fixture
def refresh(monkeypatch):
    """refresh_entities over entity ``party`` in domain d1: its link, hub and values views
    registered as shared materialized views; each step it takes recorded in order."""
    from provisa.api import _entity_tables, app
    from provisa.entities import plans, served, views
    from provisa.mv import coordination
    from provisa.mv.models import MVDefinition
    from provisa.mv.registry import MVRegistry

    token = current_org.set("acme")
    steps: list[tuple] = []
    plan = SimpleNamespace(entity=SimpleNamespace(name="party"), domains={"d1"})

    async def load_plans(_conn, _ref):
        return [plan]

    async def unchanged(_conn) -> bool:
        return False

    async def rebuild(**kwargs) -> bool:
        steps.append(("rebuild", kwargs))
        return False

    async def ensure_mv_row(_model, _state, mv) -> None:
        steps.append(("seed", mv.id))

    async def refresh_mv(_state, mv) -> bool:
        steps.append(("build", mv.id))
        return True

    class _Store:
        async def exists(self, _view) -> bool:
            return True

    registry = MVRegistry()
    views_of = [served.link_table("d1"), served.hub_table("party"), served.values_table("party")]
    for view in views_of:
        registry.register(
            MVDefinition(
                id=view.mv_id,
                source_tables=[],
                target_catalog="store",
                target_schema="views",
                target_table=f"store_{view.table_name}",
                sql="SELECT 1",
                entity_view=(view.kind, view.key),
            )
        )
    state = SimpleNamespace(
        model_db=SimpleNamespace(acquire=_acquire),
        tenant_db=object(),
        federation_engine=object(),
        mv_registry=registry,
    )
    monkeypatch.setattr(app, "state", state, raising=False)
    monkeypatch.setattr(app, "_rebuild_schemas", rebuild)
    monkeypatch.setattr(plans, "load_plans", load_plans)
    monkeypatch.setattr(views, "sync", unchanged)
    monkeypatch.setattr(views, "_refresh", refresh_mv)
    monkeypatch.setattr(views, "entity_store", lambda _s, _r: _Store())
    monkeypatch.setattr(coordination, "ensure_mv_row", ensure_mv_row)
    golden: list[tuple[set[str], set[str]]] = []

    async def build_golden_records(names, *, refreshed=()) -> None:
        golden.append((set(names), set(refreshed)))

    monkeypatch.setattr(_entity_tables, "build_golden_records", build_golden_records)
    yield SimpleNamespace(
        tables=_entity_tables, steps=steps, ids=[v.mv_id for v in views_of], golden=golden
    )
    _entity_tables._BOOKS.pop(_entity_tables.bound(), None)
    current_org.reset(token)


async def test_every_build_record_is_seeded_and_the_worker_made_current_before_any_build(refresh):
    await refresh.tables.refresh_entities({"party"}, edges=False)
    steps = refresh.steps
    first_build = next(i for i, s in enumerate(steps) if s[0] == "build")
    before = steps[:first_build]
    # Each registered view's record is seeded, so no build writes the model.
    assert sorted(s[1] for s in before if s[0] == "seed") == sorted(refresh.ids)
    # After the last seed, the worker loads the model as stored -- a reload, announced by the
    # change that made it -- before the first build.
    last_seed = max(i for i, s in enumerate(before) if s[0] == "seed")
    assert ("rebuild", {"announce": False, "if_stale": True}) in before[last_seed:]
    assert not any(s[0] == "seed" for s in steps[first_build:])
    assert sorted(s[1] for s in steps if s[0] == "build") == sorted(refresh.ids)


async def test_a_hub_already_built_still_has_its_entitys_golden_records_looked_at(refresh):
    """REQ-2281: the event loop may have built the hub before the refresh: nothing is built first
    here, and the views adopting its records are named to be built where they never were."""
    await refresh.tables.refresh_entities({"party"}, edges=False)
    assert refresh.golden == [(set(), {"party"})]


async def test_no_record_is_seeded_without_a_state_store(refresh):
    from provisa.api import app

    app.state.tenant_db = None
    await refresh.tables.refresh_entities({"party"}, edges=False)
    assert not any(s[0] == "seed" for s in refresh.steps)


async def test_a_templates_entities_are_built_on_the_model_its_seeds_stored(refresh, monkeypatch):
    """A demo template's entities are built twice, again once its documents load: a view they
    redefined has rows to replace, refused on a worker behind the model its own seeds moved."""
    from provisa.api import demo_templates
    from provisa.entities import views

    async def first_builds(_state) -> list[str]:
        return []

    monkeypatch.setattr(views, "first_builds", first_builds)
    config = SimpleNamespace(glossary_terms=[SimpleNamespace(name="party", entity=object())])
    await demo_templates.build_entities(config, "sbxtplshop")
    steps = refresh.steps
    reload = steps.index(("rebuild", {"announce": False, "if_stale": True}))
    assert sorted(s[1] for s in steps[:reload] if s[0] == "seed") == sorted(refresh.ids)
    assert sorted(s[1] for s in steps[reload:] if s[0] == "build") == sorted(refresh.ids)
    assert not any(s[0] == "build" for s in steps[:reload])


async def test_a_view_refused_for_a_change_stored_meanwhile_is_built_on_the_model_reloaded(
    refresh, monkeypatch
):
    """A detached write to the model (a column's type first recorded, REQ-2320) lands after the
    worker was made current: the hub's refresh is refused, the model loaded and the hub, as that
    model registers it, built."""
    import dataclasses

    from provisa.api import app
    from provisa.entities import views
    from provisa.mv.refresh import MODEL_BEHIND

    registry, hub = app.state.mv_registry, refresh.ids[1]
    behind, built = [True], []

    async def refresh_mv(_state, mv) -> bool:
        if mv.id == hub and behind[0]:
            registry.mark_refresh_failed(mv.id, MODEL_BEHIND)
            return False
        built.append(mv)
        return True

    async def rebuild(**kwargs) -> bool:
        refresh.steps.append(("rebuild", kwargs))
        if registry.get(hub).last_error is None and refresh.steps.count(refresh.steps[-1]) > 1:
            registry.register(dataclasses.replace(registry.get(hub), sql="SELECT 2"))
            behind[0] = False
        return False

    monkeypatch.setattr(views, "_refresh", refresh_mv)
    monkeypatch.setattr(app, "_rebuild_schemas", rebuild)
    await refresh.tables.refresh_entities({"party"}, edges=False)
    assert [mv.id for mv in built] == refresh.ids
    assert built[1].sql == "SELECT 2"
    reload = ("rebuild", {"announce": False, "if_stale": True})
    assert [s for s in refresh.steps if s[0] == "rebuild"] == [reload, reload]
