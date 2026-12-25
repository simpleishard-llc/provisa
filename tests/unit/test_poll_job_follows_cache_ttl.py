# Copyright (c) 2026 Kenneth Stott
# Canary: 3e9a1c57-6b2d-4f80-9d14-a7c5e2b8f063
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1730, REQ-1907, REQ-1914: a cache_ttl changed while the server runs moves the poll job that
is already running.

updateTableCache stored the new interval and every worker built its model again, but the pass after
the build skipped each node it had wired before, so the job kept its old interval until the server
was started again."""

# Requirements: REQ-1730, REQ-1907, REQ-1914, REQ-2031

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.events import app_wiring
from provisa.events.processor import poll_job_id
from provisa.federation import registry_view
from provisa.federation.engine import build_engine

_ORG = "acme"
_NODE = "api/default.events"
_KEY = ("api", "default", "events")
_LOG = logging.getLogger(__name__)


@pytest.fixture
async def loop(monkeypatch):
    """A running event loop with one polled table, ``api.default.events``, wired every 300 s."""
    column = SimpleNamespace(
        name="id",
        data_type="bigint",
        is_primary_key=True,
        native_filter_type=None,
        embedding=False,
    )
    source = SimpleNamespace(
        id="api", type=SimpleNamespace(value="grpc_remote"), change_signal="ttl", cache_ttl=None
    )
    table = SimpleNamespace(
        source_id="api",
        schema_name="default",
        table_name="events",
        change_signal=None,
        watermark_column=None,
        live=None,
        log=None,
        columns=[column],
        cache_ttl=300,
        landing_filter=None,
    )

    async def _sources(_state: Any) -> list[Any]:
        return [source]

    async def _tables(_state: Any) -> list[Any]:
        return [table]

    monkeypatch.setattr(registry_view, "registered_sources", _sources)
    monkeypatch.setattr(registry_view, "registered_tables", _tables)
    monkeypatch.setattr(app_wiring, "build_adapter_loaders", lambda *_a: {})
    monkeypatch.setattr(app_wiring, "build_keyed_adapter_loaders", lambda *_a: {})
    monkeypatch.setattr(app_wiring, "_lineage", lambda *_a: {})  # no view reads the table
    monkeypatch.setattr(app_wiring, "make_source_probe", lambda *_a: lambda _src, _tbl: None)
    engine = build_engine("duckdb")
    scheduler = AsyncIOScheduler()
    scheduler.start(paused=True)
    state = SimpleNamespace(
        tenant_db=object(),
        config=object(),
        mv_registry=None,
        federation_engine=SimpleNamespace(
            engine=engine,
            materialize_store_dsn=lambda: "postgresql://store/data",
            replica_address=lambda **_kw: SimpleNamespace(schema="r", table="t"),
        ),
        _scheduler=scheduler,
        event_loop_processors=[],
        poll_jobs_registered=set(),
        replica_nodes=None,
    )
    token = set_current_org(_ORG)
    try:
        assert await app_wiring.wire_new_poll_jobs(state=state, log=_LOG) == 1
        yield SimpleNamespace(state=state, source=source, table=table, scheduler=scheduler)
    finally:
        reset_current_org(token)
        scheduler.shutdown(wait=False)


def _interval(loop: Any) -> float | None:
    job = loop.scheduler.get_job(poll_job_id(_NODE, _ORG))
    return None if job is None else job.trigger.interval.total_seconds()


async def _after_a_model_build(loop: Any) -> int:
    return await app_wiring.wire_new_poll_jobs(state=loop.state, log=_LOG)


async def test_a_changed_cache_ttl_moves_the_running_job(loop):
    [processor] = loop.state.event_loop_processors
    loop.table.cache_ttl = 60
    assert await _after_a_model_build(loop) == 1
    assert _interval(loop) == 60
    # The same node, not a second one beside it: its pending work is drained once.
    assert loop.state.event_loop_processors == [processor]


async def test_a_table_that_inherits_its_sources_cache_ttl_follows_it(loop):
    loop.table.cache_ttl, loop.source.cache_ttl = None, 300
    assert await _after_a_model_build(loop) == 0  # the same interval, now its source's
    loop.source.cache_ttl = 90
    assert await _after_a_model_build(loop) == 1
    assert _interval(loop) == 90


async def test_an_unchanged_job_keeps_its_clock(loop):
    job = loop.scheduler.get_job(poll_job_id(_NODE, _ORG))
    assert await _after_a_model_build(loop) == 0
    assert loop.scheduler.get_job(poll_job_id(_NODE, _ORG)) is job


async def test_a_table_with_no_cache_ttl_any_more_is_polled_no_more_and_again_once_it_has(loop):
    [processor] = loop.state.event_loop_processors
    loop.table.cache_ttl = None
    await _after_a_model_build(loop)
    assert _interval(loop) is None
    assert loop.state.event_loop_processors == [processor]  # what is posted to it is drained
    loop.table.cache_ttl = 120
    assert await _after_a_model_build(loop) == 1
    assert _interval(loop) == 120
    assert loop.state.event_loop_processors == [processor]


async def test_a_table_that_now_never_expires_leaves_the_loop(loop):
    drained = loop.state.event_loop_processors
    assert _KEY in loop.state.replica_nodes
    loop.table.cache_ttl = -1
    await _after_a_model_build(loop)
    assert _interval(loop) is None
    assert loop.state.event_loop_processors is drained and drained == []
    assert _NODE not in loop.state.poll_jobs_registered
    assert _KEY not in loop.state.replica_nodes
    loop.table.cache_ttl = 300
    assert await _after_a_model_build(loop) == 1
    assert (_interval(loop), len(drained)) == (300, 1)


async def test_a_push_node_is_given_no_poll_job(loop):
    loop.scheduler.remove_job(poll_job_id(_NODE, _ORG))
    loop.table.change_signal = "kafka"
    loop.table.cache_ttl = 60
    assert await _after_a_model_build(loop) == 0
    assert _interval(loop) is None
