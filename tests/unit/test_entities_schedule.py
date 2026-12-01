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

from provisa.api import _entity_tables
from provisa.core.request_context import active_env, require_current_org
from provisa.entities.schedule import entities_fed_by, register_refresh_job

_DECLARED = [
    {"entity": "party", "source_id": "pg", "schema_name": "public", "table_name": "customers"},
    {"entity": "party", "source_id": "pg", "schema_name": "public", "table_name": "accounts"},
    {"entity": "product", "source_id": "pg", "schema_name": "public", "table_name": "customers"},
    {"entity": "place", "source_id": "pg", "schema_name": "geo", "table_name": "customers"},
]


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
    await _entity_tables.refresh_fed_by(("pg", "public", "customers"))
    await _entity_tables.refresh_fed_by(("pg", "public", "orders"))
    await _entity_tables.refresh_fed_by(("pg", "gleif", "level2"))
    assert refreshed == [({"party", "product"}, False), (set(), True)]


def test_a_reported_table_change_asks_for_the_entity_refresh(monkeypatch):
    from provisa.scheduler import table_triggers

    spawned: list[str] = []

    def spawn(coro, *, name=None):
        spawned.append(name)
        coro.close()

    monkeypatch.setattr(table_triggers, "spawn_background", spawn)
    table_triggers.table_changed(object(), ("pg", "public", "customers"))
    assert "entities:changed:pg.public.customers" in spawned
