# Copyright (c) 2026 Kenneth Stott
# Canary: 3a9e6d17-0c52-4f8b-a7e4-96b1d2c5f830
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 HUB AND LINKS: hubs and links are refreshed like a materialized view, incrementally
from change signals -- a change reported for a tagged table refreshes the entities it feeds, and
the scheduler that keeps the views refreshes every entity on the views' cadence; each refresh
rebuilds only the domains whose input token moved (``runner.refresh_plan``)."""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio

import pytest

from provisa.api import _entity_tables
from provisa.core.request_context import (
    active_env,
    require_current_org,
    reset_current_org,
    set_current_org,
)
from provisa.entities.schedule import entities_fed_by, register_refresh_job

_DECLARED = [
    {"entity": "party", "source_id": "pg", "schema_name": "public", "table_name": "customers"},
    {"entity": "party", "source_id": "pg", "schema_name": "public", "table_name": "accounts"},
    {"entity": "product", "source_id": "pg", "schema_name": "public", "table_name": "customers"},
    {"entity": "place", "source_id": "pg", "schema_name": "geo", "table_name": "customers"},
]


@pytest.fixture(autouse=True)
def _no_start_holding(monkeypatch):
    """No first build is held by a start another test of this process began
    (``app_startup._start_background_tasks``)."""
    from provisa.entities import schedule

    monkeypatch.setattr(schedule, "_HELD", None)


def test_a_tables_change_names_each_entity_one_of_its_columns_feeds():
    assert entities_fed_by(_DECLARED, ("pg", "public", "customers")) == {"party", "product"}
    assert entities_fed_by(_DECLARED, ("pg", "public", "orders")) == set()


class _Scheduler:
    def __init__(self) -> None:
        self.jobs: dict[str, tuple[object, object]] = {}

    def add_job(self, func, *, trigger, id, replace_existing):  # noqa: A002 - APScheduler's name
        assert replace_existing is True
        self.jobs[id] = (func, trigger)


def test_the_refresh_job_runs_on_the_views_scheduler_bound_to_its_org_environment():
    scheduler = _Scheduler()
    seen: list[tuple[str, str]] = []

    async def refresh() -> None:
        seen.append((require_current_org(), active_env()))

    register_refresh_job(scheduler, wiring=("acme", "dev"), seconds=300, refresh=refresh)
    [(job_id, (func, trigger))] = scheduler.jobs.items()
    assert job_id == "entities:refresh:org_acme:env_dev"
    assert trigger.interval.total_seconds() == 300
    asyncio.run(func())
    assert seen == [("acme", "dev")]
    # Registering again replaces the job: one per org environment.
    register_refresh_job(scheduler, wiring=("acme", "dev"), seconds=60, refresh=refresh)
    assert len(scheduler.jobs) == 1


def _wired(monkeypatch, org_id: str, *, demo: bool, seed: bool) -> list[str]:
    """The jobs an org's event loop registers for its entities, as its runtime is wired."""
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.events.app_wiring import _register_entity_refresh

    monkeypatch.setenv("PROVISA_DEMO", "true" if demo else "false")
    jobs: list[str] = []

    class _Jobs:
        def add_job(self, func, *, id, **_how):  # noqa: A002 - APScheduler's name
            jobs.append(id)

    token = set_current_org(org_id)
    try:
        _register_entity_refresh(_Jobs(), seconds=300, seed=seed)
    finally:
        reset_current_org(token)
    return jobs


def test_a_demos_entities_are_built_as_it_starts(monkeypatch):
    """A demo's tour reads its entities minutes after the start, before the interval first fires."""
    cadence, first = "entities:refresh:org_acme:env_prod", "entities:first:org_acme:env_prod"
    assert _wired(monkeypatch, "acme", demo=True, seed=True) == [cadence, first]
    # Wired again on a running runtime (a new view's poll job): nothing starts.
    assert _wired(monkeypatch, "acme", demo=True, seed=False) == [cadence]
    assert _wired(monkeypatch, "acme", demo=False, seed=True) == [cadence]


def test_a_demo_templates_entities_are_built_by_its_preparation_alone(monkeypatch):
    """A refresh beside an open would rewrite the tables the sandbox is being copied from."""
    assert _wired(monkeypatch, "sbxtplshop", demo=False, seed=True) == []


async def test_a_first_build_that_fails_is_tried_again_before_the_interval(monkeypatch):
    """A source still landing as the demo starts fails the first build; the next one builds."""
    from provisa.entities import schedule

    monkeypatch.setattr(schedule, "FIRST_BUILD_RETRY_S", 0.0)
    built: list[tuple[str, str]] = []
    tries = 0

    async def refresh() -> None:
        nonlocal tries
        tries += 1
        if tries == 1:
            raise RuntimeError("the source is still landing")
        built.append((require_current_org(), active_env()))

    jobs: list = []

    class _Jobs:
        def add_job(self, func, *, id, replace_existing, misfire_grace_time):  # noqa: A002
            assert replace_existing is True and misfire_grace_time is None
            jobs.append(func)

    schedule.register_first_build(_Jobs(), wiring=("acme", "dev"), seconds=300, refresh=refresh)
    await jobs[0]()
    assert (tries, built) == (2, [("acme", "dev")])


async def test_a_first_build_that_never_succeeds_ends_with_the_interval(monkeypatch):
    from provisa.entities import schedule

    tries: list[int] = []

    async def refresh() -> None:
        tries.append(1)
        raise RuntimeError("no such table")

    jobs: list = []

    class _Jobs:
        def add_job(self, func, **_how):
            jobs.append(func)

    schedule.register_first_build(_Jobs(), wiring=("acme", "dev"), seconds=0, refresh=refresh)
    await jobs[0]()
    assert len(tries) == 1


async def test_a_change_to_a_tagged_table_refreshes_the_entities_it_feeds(monkeypatch):
    refreshed: list[tuple[set[str] | None, bool | None]] = []

    async def declared() -> list[dict]:
        return _DECLARED

    async def declarations() -> list[dict]:
        # REQ-2281 (amended 2026-11-30): a table declared to state edges.
        return [{"id": 4, "source_id": "pg", "schema_name": "gleif", "table_name": "level2"}]

    async def refresh(names=None, *, edges=None) -> bool:
        refreshed.append((names, edges))
        return False

    monkeypatch.setattr(_entity_tables, "_declared", declared)
    monkeypatch.setattr(_entity_tables, "_declarations", declarations)
    monkeypatch.setattr(_entity_tables, "refresh_entities", refresh)
    token = set_current_org("acme")
    try:
        await _entity_tables.refresh_fed_by(("pg", "public", "customers"))
        await _entity_tables.refresh_fed_by(("pg", "public", "orders"))
        await _entity_tables.refresh_fed_by(("pg", "gleif", "level2"))
    finally:
        reset_current_org(token)
    assert refreshed == [({"party", "product"}, False), (set(), True)]


async def test_a_change_to_a_demo_templates_table_refreshes_none_of_its_entities(monkeypatch):
    """A demo template's entities are built by its preparation alone (demo_templates.
    build_entities), as its refresh job is never registered (app_wiring._register_entity_refresh).
    Demo bundles run 51082948472 (provisioning): its live landing changed a grounded table of the
    template, the refresh it started held the product hub's claim, and the sandbox opened then
    was refused as the template's record held the hub 'refreshing'. Run 51082965638
    (hasuramigration): such a refresh registered the store domain's link view, which the demo's
    documents declare after the template's entities were built, and the sandbox was refused as
    the template's record held no build of it."""
    refreshed: list[set[str] | None] = []

    async def declared() -> list[dict]:
        return _DECLARED

    async def declarations() -> list[dict]:
        return []

    async def refresh(names=None, *, edges=None) -> bool:
        refreshed.append(names)
        return False

    monkeypatch.setattr(_entity_tables, "_declared", declared)
    monkeypatch.setattr(_entity_tables, "_declarations", declarations)
    monkeypatch.setattr(_entity_tables, "refresh_entities", refresh)
    token = set_current_org("sbxtplprovisioning")
    try:
        await _entity_tables.refresh_fed_by(("pg", "public", "customers"))
    finally:
        reset_current_org(token)
    assert refreshed == []


def test_a_reported_table_change_asks_for_the_entity_refresh(monkeypatch):
    from provisa.scheduler import table_triggers

    spawned: list[str] = []

    def spawn(coro, *, name=None):
        spawned.append(name)
        coro.close()

    monkeypatch.setattr(table_triggers, "spawn_background", spawn)
    table_triggers.table_changed(object(), ("pg", "public", "customers"))
    assert "entities:changed:pg.public.customers" in spawned


def test_a_first_build_held_by_the_start_is_added_once_the_worker_reports_ready():
    """The default demo's first build ran beside its start's own work and slowed /ready; the start
    holds it until the worker reports ready. A runtime built after that is built at once."""
    from provisa.api import app_startup
    from provisa.entities import schedule

    jobs: list = []

    class _Jobs:
        def add_job(self, func, **_how):
            jobs.append(func)

    async def refresh() -> None:
        return None

    schedule.hold_first_builds()
    try:
        schedule.register_first_build(_Jobs(), wiring=("acme", "dev"), seconds=300, refresh=refresh)
        assert jobs == []
    finally:
        app_startup._start_after_ready()
    assert len(jobs) == 1
    schedule.register_first_build(_Jobs(), wiring=("acme", "prod"), seconds=300, refresh=refresh)
    assert len(jobs) == 2
