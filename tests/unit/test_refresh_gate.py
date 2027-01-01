# Copyright (c) 2026 Kenneth Stott
# Canary: bfcc2a73-d960-450a-aa9d-5dcd65ffdcc2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A process that is stopping starts no refresh (REQ-2006, REQ-1914).

The 521 demo image (2026-12-24) held the provisioning demo's template with order_margins recorded
as failed: a refresh its event loop started as the template's tier stopped was refused its sources
(SourcesUnconfirmed), the watch of them having ended first."""

# Requirements: REQ-2006, REQ-1914

from __future__ import annotations

import threading
import time
from datetime import date

import pytest

from provisa.core import refresh_gate
from provisa.events import queue
from provisa.events.processor import MVTableProcessor
from provisa.mv.models import MVDefinition
from provisa.mv.refresh import SealedBuildNotDone, refresh_mv
from provisa.mv.registry import MVRegistry

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _reopened():
    yield
    refresh_gate.reopen()


@pytest.mark.asyncio
async def test_the_event_loop_leaves_a_views_refresh_to_the_next_process(control_plane):
    told: list = []
    built: list = []

    async def generate(pending, **_kw):
        built.append(pending)
        return ("replace", {"rows": 5, "landed": "store.gold"}, "h1")

    async def tell(change):
        told.append(change)

    db = control_plane.org()
    view = MVTableProcessor(
        "mv.gold",
        change_signal="ttl",
        watermark_column=None,
        dependents_of=lambda _n: [],
        db=db,
        name="box-1",
        generate=generate,
        on_refreshed=tell,
    )
    async with db.acquire() as conn:
        up = await queue.post_event(conn, source_table="mv.silver", event_type="replace")
        await queue.fan_out(conn, up, ["mv.gold"])
        refresh_gate.close()
        assert await view.process_pending(conn) is None
        assert (built, told) == ([], [])  # not built, and not recorded as failed
        assert await queue.peek_pending(conn, dependent_table="mv.gold")  # nor lost
        refresh_gate.reopen()
        assert await view.process_pending(conn) is not None
    assert len(built) == 1
    assert [change[0] for change in told] == ["replace"]


@pytest.mark.asyncio
async def test_a_views_refresh_is_neither_started_nor_recorded():
    mv = MVDefinition(
        id="view-gold",
        source_tables=[],
        target_catalog="store",
        target_schema="mv_cache",
        sql="SELECT 1 AS x",
    )
    registry = MVRegistry()
    registry.register(mv)
    before = (mv.status, mv.last_error, mv.last_refresh_at)
    refresh_gate.close()
    await refresh_mv(object(), mv, registry)  # an engine it asks nothing of
    assert (mv.status, mv.last_error, mv.last_refresh_at) == before
    with pytest.raises(SealedBuildNotDone, match="the server is stopping"):
        await refresh_mv(object(), mv, registry, window=date(2026, 12, 24))


def test_the_stop_waits_for_the_refresh_under_way():
    started, end, ended = threading.Event(), threading.Event(), []

    def under_way() -> None:
        with refresh_gate.refresh() as admitted:
            assert admitted
            started.set()
            end.wait(10)
            ended.append(time.monotonic())

    worker = threading.Thread(target=under_way)
    worker.start()
    assert started.wait(10)
    threading.Timer(0.2, end.set).start()
    refresh_gate.close(10)
    assert ended
    worker.join(10)
    with refresh_gate.refresh() as admitted:
        assert not admitted


def test_a_refresh_that_does_not_end_holds_the_stop_no_longer_than_its_bound(caplog):
    with refresh_gate.refresh():
        refresh_gate.close(0.05)
    assert "1 refresh(es) did not end" in caplog.text


def test_the_application_stops_refreshing_before_it_stops_watching_its_sources():
    import inspect

    import provisa.api.app as app_mod

    source = inspect.getsource(app_mod.lifespan)
    assert source.index("yield") < source.index("refresh_gate.close")
    assert source.index("refresh_gate.close") < source.index("source_watch.stop")
    assert source.index("source_watch.stop") < source.index("refresh_gate.reopen()")
    # REQ-1316: watching starts again only once the engines and databases have closed, so a build
    # still running in the shutdown starts no watch that holds a connection after it.
    assert source.index("admin_db.close()") < source.rindex("source_watch.reopen()")
