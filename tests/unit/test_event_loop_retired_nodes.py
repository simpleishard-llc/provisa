# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1e7c3a-2d84-4f9e-b6a0-8c3f1d9e7a52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2249, REQ-1266: a view retired (or a table deleted) leaves the running event loop.

A code resolver's set kept by a ``@change`` function was retired with its input tables; its view's
build left the registry, but the event loop kept the view's processor and poll job, so every
cadence fired the build again and called ``kept_<n>_changes`` with ``pet_store.stores_<n>``, a
table the model no longer served (``functions.relation_table_not_logical``, nightly e2e core
2026-12-09)."""

# Requirements: REQ-2249, REQ-1266

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.events import app_wiring
from provisa.events.processor import poll_job_id

_ORG = "e2e"
_LOG = logging.getLogger(__name__)
_VIEW = "org_e2e_mv_cache.mv_kept_1"
_KEPT_VIEW = "org_e2e_mv_cache.mv_daily"
_TABLE = "e2e_python_1/default.stores_1"
_KEPT_TABLE = "crm/api.orders"


class _Scheduler:
    def __init__(self, ids: list[str]) -> None:
        self.jobs = set(ids)

    def get_job(self, job_id: str):
        return job_id if job_id in self.jobs else None

    def remove_job(self, job_id: str) -> None:
        self.jobs.remove(job_id)


def _mv(schema: str, table: str):
    return SimpleNamespace(target_schema=schema, target_table=table)


def _table(source_id: str, schema: str, table: str):
    return SimpleNamespace(source_id=source_id, schema_name=schema, table_name=table)


@pytest.fixture
def wired(monkeypatch):
    """A loop wired with two views and two tables, each with its poll job; the model now holds
    one of each: the other view was retired and the other table deleted."""
    nodes = [_VIEW, _KEPT_VIEW, _TABLE, _KEPT_TABLE]
    processors = [SimpleNamespace(node=n) for n in nodes]
    state = SimpleNamespace(
        event_loop_processors=processors,
        _scheduler=_Scheduler([poll_job_id(n, _ORG) for n in nodes]),
        poll_jobs_registered=set(nodes),
        mv_registry=SimpleNamespace(all=lambda: [_mv("org_e2e_mv_cache", "mv_daily")]),
    )

    async def _registered(_state):
        return [_table("crm", "api", "orders")]

    monkeypatch.setattr("provisa.federation.registry_view.registered_tables", _registered)
    token = set_current_org(_ORG)
    yield state, processors
    reset_current_org(token)


@pytest.mark.asyncio
async def test_a_retired_view_and_a_deleted_table_leave_the_loop(wired):
    state, processors = wired
    gone = await app_wiring.retire_unwired_nodes(state=state, log=_LOG)
    assert gone == [_VIEW, _TABLE]
    # The same list the tick job drains, holding only the nodes the model holds.
    assert state.event_loop_processors is processors
    assert [p.node for p in processors] == [_KEPT_VIEW, _KEPT_TABLE]
    assert state._scheduler.jobs == {poll_job_id(_KEPT_VIEW, _ORG), poll_job_id(_KEPT_TABLE, _ORG)}
    # Put back, a node is wired again by the next rebuild's wire_new_poll_jobs.
    assert state.poll_jobs_registered == {_KEPT_VIEW, _KEPT_TABLE}


@pytest.mark.asyncio
async def test_a_node_with_no_poll_job_leaves_the_loop(wired):
    state, processors = wired
    state._scheduler.jobs.discard(poll_job_id(_VIEW, _ORG))  # a push or cadence-less node
    assert await app_wiring.retire_unwired_nodes(state=state, log=_LOG) == [_VIEW, _TABLE]
    assert [p.node for p in processors] == [_KEPT_VIEW, _KEPT_TABLE]


@pytest.mark.asyncio
async def test_nothing_leaves_a_loop_whose_nodes_the_model_holds(wired, monkeypatch):
    state, processors = wired
    state.mv_registry = SimpleNamespace(
        all=lambda: [_mv("org_e2e_mv_cache", "mv_kept_1"), _mv("org_e2e_mv_cache", "mv_daily")]
    )

    async def _registered(_state):
        return [_table("e2e_python_1", "default", "stores_1"), _table("crm", "api", "orders")]

    monkeypatch.setattr("provisa.federation.registry_view.registered_tables", _registered)
    assert await app_wiring.retire_unwired_nodes(state=state, log=_LOG) == []
    assert len(processors) == 4
    assert len(state._scheduler.jobs) == 4


@pytest.mark.asyncio
async def test_a_runtime_never_wired_has_nothing_to_take_off():
    assert await app_wiring.retire_unwired_nodes(state=SimpleNamespace(), log=_LOG) == []
