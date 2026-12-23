# Copyright (c) 2026 Kenneth Stott
# Canary: ec9503d4-226f-4c46-8a7b-e62498f097e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo template builds the entities its demo declares before it is ready, and every sandbox of it
is given them (REQ-2006, REQ-2281). They were built by the entities' interval alone, 300 s after a
runtime started, so a new sandbox of the realcustomers demo refused its tour's entity step as
reading no registered table."""

# Requirements: REQ-2006, REQ-2281

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

from provisa.api import _entity_tables, demo_replicas, demo_sandbox, demo_templates
from provisa.core import org_files
from provisa.core.request_context import require_current_org, reset_current_org, set_current_org
from provisa.entities import views
from provisa.entities.runner import EntityRefreshFailed, ScanStatus

pytestmark = pytest.mark.unit

_TEMPLATE, _SANDBOX = "sbxtplshop", "sbx1234"


def _config(*entities: str):
    terms = [SimpleNamespace(name=name, entity=object()) for name in entities]
    plain = SimpleNamespace(name="invoice", entity=None)
    return SimpleNamespace(sources=[], tables=[], glossary_terms=[plain, *terms])


@pytest.fixture
def books(monkeypatch) -> dict:
    monkeypatch.setattr(_entity_tables, "_BOOKS", held := {})
    return held


@pytest.fixture(autouse=True)
def first_builds(monkeypatch) -> list[tuple[str, str]]:
    """Each first-builds pass, as (the org bound, what the scan book held of 'customer' then)."""
    ran: list[tuple[str, str]] = []

    async def _first_builds(state) -> list[str]:
        held = _entity_tables.scan_book().statuses.get("customer")
        ran.append((require_current_org(), held.state if held else "none"))
        return []

    monkeypatch.setattr(views, "first_builds", _first_builds)
    return ran


def _refresh(monkeypatch, refresh) -> None:
    """The template's entity views refreshed by ``refresh``
    (``_entity_tables.refresh_entities``)."""
    monkeypatch.setattr(_entity_tables, "refresh_entities", refresh)


async def test_a_templates_entities_are_built_bound_to_it(monkeypatch, books, first_builds):
    bound: list[tuple[str, set[str] | None, bool]] = []

    async def refresh(names, *, edges) -> bool:
        bound.append((require_current_org(), names, edges))
        for name in ("customer", "document"):
            _entity_tables.scan_book().statuses[name] = ScanStatus("built")
        return False

    _refresh(monkeypatch, refresh)
    assert await demo_templates.build_entities(_config("Customer", "document"), _TEMPLATE) == []
    # Its declared entities and every edge view, through the view machinery, then each entity
    # view that still does not stand (a built-in text entity's).
    assert bound == [(_TEMPLATE, {"customer", "document"}, True)]
    assert first_builds == [(_TEMPLATE, "built")]


async def test_a_templates_other_entity_views_are_built_after_its_entities(
    monkeypatch, books, first_builds
):
    """A domain's link view that only the demo's documents reach (a text target) belongs to no
    entity's refresh. Built by nothing in the template, its sandbox was refused as the template's
    record held no build of it (hasuramigration: entity_links__store, run 51074014586)."""

    async def refresh(names, *, edges) -> bool:
        _entity_tables.scan_book().statuses["customer"] = ScanStatus("built")
        return False

    _refresh(monkeypatch, refresh)
    assert await demo_templates.build_entities(_config("customer"), _TEMPLATE) == []
    assert first_builds == [(_TEMPLATE, "built")]


async def test_a_demo_that_declares_no_entity_builds_none(monkeypatch, books):
    async def refresh(names, *, edges) -> bool:
        raise AssertionError("nothing to build")

    _refresh(monkeypatch, refresh)
    assert await demo_templates.build_entities(_config(), _TEMPLATE) == []


async def test_an_entity_that_cannot_be_built_is_named_with_why(monkeypatch, books):
    async def refresh(names, *, edges) -> bool:
        raise EntityRefreshFailed("customer", "no such table: customers")

    _refresh(monkeypatch, refresh)
    assert await demo_templates.build_entities(_config("customer"), _TEMPLATE) == [
        "refresh of entity 'customer' failed: no such table: customers"
    ]


async def test_an_entity_the_refresh_left_unbuilt_is_named(monkeypatch, books):
    async def refresh(names, *, edges) -> bool:
        _entity_tables.scan_book().statuses["customer"] = ScanStatus("built")
        return False

    _refresh(monkeypatch, refresh)
    config = _config("customer", "document")
    assert await demo_templates.build_entities(config, _TEMPLATE) == ["document: never"]


def _store(org_id: str) -> Path:
    org_files.folder(org_id).mkdir(parents=True)
    return Path(demo_replicas._store_path(org_id))


def _seeded(monkeypatch, config) -> None:
    """The template's seed is ``config``: a copy reads it for the entity build stage tables it
    leaves out (demo_region_seed.entity_build_tables), and no demo is published here."""

    def template_seed(org_id: str):
        assert org_id == _TEMPLATE
        return config

    monkeypatch.setattr(demo_templates, "template_seed", template_seed)


async def test_a_sandbox_of_a_demo_with_no_replica_is_given_its_templates_entities(
    monkeypatch, tmp_path
):
    """The realcustomers demo reads every source live, so its template's store was not copied."""
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path))
    _seeded(monkeypatch, _config("customer"))
    monkeypatch.setattr("provisa.api.demo_region_seed.regional", lambda: False)
    schema = demo_replicas._replicas_schema(_TEMPLATE)
    hub, other = "__derived____entities__customer", "ops__main__unrecorded"
    with duckdb.connect(str(_store(_TEMPLATE))) as con:
        con.execute(f'CREATE SCHEMA "{schema}"')
        con.execute(f'CREATE TABLE "{schema}"."{hub}" AS SELECT \'Acme\' AS display_name')
        con.execute(f'CREATE TABLE "{schema}"."{other}" AS SELECT 1 AS id')
    _store(_SANDBOX)
    build = {"mv_id": "view-entity_views.entity_hub__customer_0a1b2c3d", "status": "fresh"}
    asked: list[tuple[str, str]] = []

    async def carry_entity_view_builds(template_org: str, org_id: str) -> list[dict]:
        asked.append((template_org, org_id))
        return [build]

    monkeypatch.setattr(demo_replicas, "carry_entity_view_builds", carry_entity_view_builds)
    carried = await demo_sandbox.carry_landed_data(_TEMPLATE, _SANDBOX, _config("customer"), "shop")
    given = demo_replicas._replicas_schema(_SANDBOX)
    assert demo_replicas._held_rows(_SANDBOX, [hub, other], given) == {hub: 1}
    # Each with its template's record of its build: a read of a hub is refused without it.
    assert asked == [(_TEMPLATE, _SANDBOX)]
    assert carried == [build]


async def test_a_demo_declaring_no_entity_carries_no_entity_build(monkeypatch):
    async def carry_entity_view_builds(template_org: str, org_id: str) -> list[dict]:
        raise AssertionError("no entity to carry")

    monkeypatch.setattr("provisa.api.demo_region_seed.regional", lambda: False)
    monkeypatch.setattr(demo_replicas, "carry_entity_view_builds", carry_entity_view_builds)
    assert await demo_sandbox.carry_landed_data(_TEMPLATE, _SANDBOX, _config(), "shop") == []


async def test_a_template_holding_none_of_its_entities_opens_no_sandbox(monkeypatch, tmp_path):
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path))
    _seeded(monkeypatch, _config("customer"))
    monkeypatch.setattr("provisa.api.demo_region_seed.regional", lambda: False)
    with duckdb.connect(str(_store(_TEMPLATE))):
        pass
    _store(_SANDBOX)
    with pytest.raises(RuntimeError, match="sbxtplshop holds none of its demo's entities"):
        await demo_sandbox.carry_landed_data(_TEMPLATE, _SANDBOX, _config("customer"), "shop")


async def test_an_entity_another_build_is_building_is_read_once_that_build_finishes(
    monkeypatch, books
):
    """The template's after-answer pass or a watcher rebuild was building customer when the
    template read its status, so realcustomers failed as ``customer: running`` (e2e-core
    demo-tour-walk). The status read is the finished build's."""
    import asyncio

    from provisa.api._entity_tables import ENTITY_LOCKS, bound, held

    building = asyncio.Event()
    finish = asyncio.Event()
    others: list[asyncio.Task] = []

    async def other_build() -> None:
        async with held(ENTITY_LOCKS, (*bound(), "customer")):
            book = _entity_tables.scan_book()
            book.statuses["customer"] = ScanStatus("running")
            building.set()
            await finish.wait()
            book.statuses["customer"] = ScanStatus("built")

    async def refresh(names, *, edges) -> bool:
        _entity_tables.scan_book().statuses["customer"] = ScanStatus("built")
        others.append(asyncio.create_task(other_build()))
        await building.wait()
        asyncio.get_running_loop().call_later(0.2, finish.set)
        return False

    _refresh(monkeypatch, refresh)
    assert await demo_templates.build_entities(_config("customer"), _TEMPLATE) == []
    await others[0]


async def test_an_entity_another_build_is_running_is_judged_once_that_build_ends(
    monkeypatch, books
):
    """The template's event loop builds an entity view on its own (entities.views.generate), under
    the entity's lock. A preparation that read the entity's status while that build ran failed the
    template as 'trader: running' (release 520 run 50559333286)."""
    running, finish = asyncio.Event(), asyncio.Event()

    async def other_build() -> None:
        token = set_current_org(_TEMPLATE)
        try:
            lock = (*_entity_tables.bound(), "customer")
            async with _entity_tables.held(_entity_tables.ENTITY_LOCKS, lock):
                _entity_tables.scan_book().statuses["customer"] = ScanStatus("running")
                running.set()
                await finish.wait()
                _entity_tables.scan_book().statuses["customer"] = ScanStatus("built")
        finally:
            reset_current_org(token)

    async def refresh(names, *, edges) -> bool:
        # The preparation's own refresh lost the view's claim to the build under way.
        await running.wait()
        asyncio.get_running_loop().call_later(0.2, finish.set)
        return False

    _refresh(monkeypatch, refresh)
    other = asyncio.create_task(other_build())
    assert await demo_templates.build_entities(_config("customer"), _TEMPLATE) == []
    await other


def test_a_view_the_template_holds_unbuilt_is_named_with_what_its_record_holds():
    """A sandbox was refused naming its template's link view as not built (hasuramigration, run
    51051256062) and nothing of why: no record, a build under way, or a build that failed. Each is
    named with what the record holds; a view built is not named."""
    from datetime import UTC, datetime

    from provisa.api.demo_replicas import not_built

    until = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    rows = [
        {"mv_id": "built", "status": "fresh", "lease_until": None, "last_error": None},
        {"mv_id": "building", "status": "refreshing", "lease_until": until, "last_error": None},
        {"mv_id": "failed", "status": "stale", "lease_until": None, "last_error": "boom"},
    ]
    assert not_built(["built", "building", "failed", "absent"], rows) == [
        "absent (no record)",
        f"building (refreshing, its claim held until {until})",
        "failed (stale: boom)",
    ]
