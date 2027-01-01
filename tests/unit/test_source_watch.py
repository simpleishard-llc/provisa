# Copyright (c) 2026 Kenneth Stott
# Canary: 21df78d5-3d22-445a-84de-9621ca460df0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A worker learns beside its requests that a source has moved, and the worker that moves what
they share waits until each other one has, or has stopped answering from it."""

# Requirements: REQ-1914, REQ-2404

from __future__ import annotations

import asyncio
import gc
import logging
import threading
import time
from datetime import timedelta
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import func, select, update

from provisa.core import source_version, source_watch
from provisa.core.db import init_schema
from provisa.core.org_forget import forget_org
from provisa.core.repositories import source as source_repo
from provisa.core.schema_org import source_watchers, sources
from provisa.core.source_watch import SourceWatch
from tests.pg_control_plane import SCHEMA_SQL

pytestmark = pytest.mark.source_watch

_ROWS = select(source_watchers.c.node_id, source_watchers.c.confirmed)


class _Model:
    """A worker's runtime: the sources its model was read with, and the versions it knows."""

    def __init__(self, *ids: str) -> None:
        self.runtime_sources = {sid: {} for sid in ids}
        self.known: dict[str, int] = {}

    def raise_source_versions(self, versions: Any) -> None:
        for sid, version in versions.items():
            self.known[sid] = max(version, self.known.get(sid, 0))


@pytest_asyncio.fixture
async def db(control_plane) -> Any:
    db = control_plane.org()
    async with db.acquire() as conn:
        for sid in ("crm", "erp"):
            await source_repo.save_row(
                conn,
                {"id": sid, "type": "postgresql", "host": "h", "port": 1, "database": "d"},
                update_columns=[],
            )
    return db


async def _move(db: Any, host: str = "elsewhere") -> int:
    """Store ``crm`` at ``host``; its version then."""
    async with db.acquire() as conn:
        await conn.execute_core(update(sources).where(sources.c.id == "crm").values(host=host))
        return (await source_version.read_on(conn))["crm"]


async def _recorded(db: Any) -> dict[str, int]:
    async with db.acquire() as conn:
        return dict((await conn.execute_core(_ROWS)).fetchall())


class _Clocks:
    """The watch's clocks: the real ones, run on by the test. How long a step takes (a full
    collection in a long-lived process) then decides nothing: a lease passes when the test says."""

    def __init__(self) -> None:
        self.ahead = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead

    def time(self) -> float:
        return time.time() + self.ahead


@pytest.fixture
def clocks(monkeypatch) -> _Clocks:
    run_on = _Clocks()
    monkeypatch.setattr(source_watch, "time", run_on)
    return run_on


async def _pass(db: Any, clocks: _Clocks, seconds: float) -> None:
    """``seconds`` go by, on the watch's clocks and on the control plane's: each row it holds was
    written that much earlier."""
    clocks.ahead += seconds
    async with db.acquire() as conn:
        await conn.execute_core(
            update(source_watchers).values(
                checked_at=source_watchers.c.checked_at - timedelta(seconds=seconds)
            )
        )


def _worker(db: Any, name: str) -> tuple[SourceWatch, _Model]:
    watch, model = SourceWatch(db, name), _Model("crm", "erp")
    assert watch.add(model)
    watch.check()
    assert watch.in_force()
    return watch, model


async def test_a_move_waits_until_the_other_worker_knows(db) -> None:
    mover, _ = _worker(db, "a")
    other, model = _worker(db, "b")
    before = dict(model.known)
    moved = await _move(db)
    waiting = asyncio.create_task(mover.until_known(moved))
    await asyncio.sleep(0.4)
    assert not waiting.done()
    assert model.known == before
    other.check()
    assert model.known == {"crm": moved, "erp": before["erp"]}
    await asyncio.wait_for(waiting, 2)
    assert set(await _recorded(db)) == {"a", "b"}
    # What is known already is waited for no more.
    started = time.monotonic()
    await mover.until_known(moved)
    assert time.monotonic() - started < 1


async def test_a_worker_says_it_knows_only_once_its_reads_are_refused(db, monkeypatch) -> None:
    _, model = _worker(db, "b")
    other = SourceWatch(db, "b")
    other.add(model)
    moved = await _move(db)
    said: list[int] = []

    def _raise(_versions: Any) -> None:
        with source_watch.connected(db) as conn:
            said.append(conn.execute(select(source_watchers.c.confirmed)).scalar_one())

    monkeypatch.setattr(model, "raise_source_versions", _raise)
    other.check()
    assert said[0] < moved
    assert (await _recorded(db))["b"] >= moved


async def test_a_worker_that_does_not_answer_is_waited_for_until_what_it_knows_ends(
    db, clocks, caplog
) -> None:
    mover, _ = _worker(db, "a")
    other, model = _worker(db, "b")
    moved = await _move(db)
    with caplog.at_level(logging.WARNING, source_watch.__name__):
        waiting = asyncio.create_task(mover.until_known(moved))
        await asyncio.sleep(0.3)
        assert not waiting.done()
        await _pass(db, clocks, source_watch.LEASE_S)
        await asyncio.wait_for(waiting, 10)
    assert not other.in_force()
    assert "1 worker(s)" in caplog.text
    assert set(await _recorded(db)) == {"a"}
    assert model.known["crm"] < moved
    # It comes back knowing, or not at all.
    other.check()
    assert other.in_force() and model.known["crm"] == moved
    assert (await _recorded(db))["b"] >= moved


async def test_the_wait_for_a_worker_ends_a_lease_after_it_last_read_however_late_it_is_begun(
    db, clocks
) -> None:
    mover, _ = _worker(db, "a")
    read = clocks.monotonic()
    other, _ = _worker(db, "b")
    moved = await _move(db)
    # Given up by its caller, and begun again half a lease later: what was waited for already
    # counts, and the wait ends a lease after the read, not a lease after it was begun again.
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(mover.until_known(moved), 0.3)
    await _pass(db, clocks, source_watch.LEASE_S / 2)
    again_waited = asyncio.create_task(mover.until_known(moved))
    await asyncio.sleep(0.3)
    assert not again_waited.done()
    await _pass(db, clocks, source_watch.LEASE_S / 2)
    await asyncio.wait_for(again_waited, 10)
    assert clocks.monotonic() - read < source_watch.LEASE_S * 1.5
    assert not other.in_force()
    # One that was gone already is waited for no more.
    other.check()
    again = await _move(db, "further")
    await _pass(db, clocks, source_watch.LEASE_S + 0.1)
    started = clocks.monotonic()
    await asyncio.wait_for(mover.until_known(again), 10)
    assert clocks.monotonic() - started < source_watch.LEASE_S / 2


async def test_a_worker_counts_on_what_it_read_only_for_as_long_as_its_row_says(db, clocks) -> None:
    """Its row is written a few times in a lease, not at every read."""
    watch, _ = _worker(db, "b")

    async def _says() -> Any:
        async with db.acquire() as conn:
            return (await conn.execute_core(select(source_watchers.c.checked_at))).scalar_one()

    first, until = await _says(), watch._until
    watch.check()
    assert (await _says(), watch._until) == (first, until)
    await _pass(db, clocks, source_watch.LEASE_S / source_watch._WRITES + 0.1)
    watch.check()
    later, after = await _says(), watch._until
    assert later > first and after[0] > until[0]
    # Never longer than the row says, by the control plane's clock.
    async with db.acquire() as conn:
        now = (await conn.execute_core(select(func.clock_timestamp()))).scalar_one()
    left = after[0] - clocks.monotonic()
    assert left <= source_watch.LEASE_S - (now - later).total_seconds()


async def test_one_worker_at_a_time_is_in_a_block_of_one_name(db) -> None:
    mover, other = SourceWatch(db, "a"), SourceWatch(db, "b")
    entered, leave, order = threading.Event(), threading.Event(), []

    def _first() -> None:
        with mover.one_at_a_time("shop"):
            entered.set()
            leave.wait(10)
            order.append("first")

    def _second() -> None:
        with other.one_at_a_time("shop"):
            order.append("second")

    threads = [threading.Thread(target=_first), threading.Thread(target=_second)]
    threads[0].start()
    assert entered.wait(10)
    threads[1].start()
    with other.one_at_a_time("crm"):  # another's is free
        order.append("crm")
    await asyncio.sleep(0.3)
    assert order == ["crm"]
    leave.set()
    for thread in threads:
        thread.join(10)
    assert order == ["crm", "first", "second"]


async def test_a_worker_removed_as_it_records_what_it_knows_does_not_count_on_it(
    db, monkeypatch
) -> None:
    other, model = _worker(db, "b")
    other._until = (0.0, 0.0)
    moved = await _move(db)
    mover = SourceWatch(db, "a")

    def _removed(versions: Any) -> None:
        _Model.raise_source_versions(model, versions)
        SourceWatch(db, "b").leave()

    with monkeypatch.context() as patched:
        patched.setattr(model, "raise_source_versions", _removed)
        other.check()
    assert not other.in_force()
    await mover.until_known(moved)
    other.check()
    assert other.in_force() and model.known["crm"] == moved


async def test_a_worker_that_starts_as_a_source_moves_is_waited_for_or_reads_the_move(
    db, monkeypatch
) -> None:
    """Its row is there before it reads the versions."""
    rows: list[dict[str, int]] = []
    reads = source_version.read_sync

    def _read(conn: Any, known: Any) -> dict[str, int]:
        with source_watch.connected(db) as beside:
            rows.append(dict(beside.execute(_ROWS).fetchall()))
        return reads(conn, known)

    monkeypatch.setattr(source_version, "read_sync", _read)
    _worker(db, "b")
    assert rows == [{"b": -1}]


async def test_a_worker_whose_control_plane_fails_stops_counting_and_comes_back(
    db, monkeypatch, clocks, caplog
) -> None:
    watch, model = _worker(db, "b")

    def _down(_conn: Any, _due: bool) -> bool:
        raise ConnectionError("gone")

    with caplog.at_level(logging.INFO, source_watch.__name__):
        with monkeypatch.context() as down:
            down.setattr(watch, "_take_up", _down)
            assert watch.poll()
            assert watch.in_force()  # for as long as what it read counts
            await _pass(db, clocks, source_watch.LEASE_S + 0.1)
            assert watch.poll()
            assert not watch.in_force()
        moved = await _move(db)
        assert watch.poll()
    assert watch.in_force() and model.known["crm"] == moved
    assert [r.levelname for r in caplog.records] == ["ERROR", "INFO"]


async def test_what_is_known_does_not_outlast_a_sleep_of_the_machine(db, monkeypatch) -> None:
    watch, _ = _worker(db, "b")
    now = time.time()
    monkeypatch.setattr(source_watch.time, "time", lambda: now + source_watch.LEASE_S + 1)
    assert not watch.in_force()


async def test_a_source_removed_is_newer_than_every_model_that_read_it(db) -> None:
    watch, model = _worker(db, "b")
    last = model.known["crm"]
    async with db.acquire() as conn:
        await source_repo.discard(conn, "crm")
    watch.check()
    assert model.known["crm"] > last


async def test_a_replaced_model_is_told_while_it_answers_and_holds_up_no_one_after(
    db, clocks
) -> None:
    watch, replaced = _worker(db, "b")
    serving = _Model("crm", "erp")
    assert watch.add(serving) and not watch.add(serving)
    watch.retire(replaced)
    moved = await _move(db)
    assert watch.poll()
    assert replaced.known["crm"] == serving.known["crm"] == moved
    del replaced
    gc.collect()
    assert len(watch._in_use()) == 1
    watch.retire(serving)
    assert watch.poll()  # what it knows counts still: its row stays
    assert set(await _recorded(db)) == {"b"}
    await _pass(db, clocks, source_watch.LEASE_S + 0.1)
    assert not watch.poll()
    assert await _recorded(db) == {}


async def test_the_worker_is_told_by_its_own_thread_and_leaves_when_it_stops(
    db, monkeypatch
) -> None:
    monkeypatch.setattr(source_watch, "POLL_S", 0.05)
    model = _Model("crm", "erp")
    watch = source_watch.watch(model, db)
    assert source_watch.watch(model, db) is watch
    assert watch.in_force() and model.known["crm"] > 0
    moved = await _move(db)
    ends = time.monotonic() + 10
    while model.known["crm"] < moved and time.monotonic() < ends:
        await asyncio.sleep(0.05)
    assert model.known["crm"] == moved
    source_watch.stop()
    assert await _recorded(db) == {}
    assert not watch.in_force()
    source_watch.reopen()  # a later start in this process (a lifespan run again)
    assert source_watch.watch(model, db).in_force()


async def test_a_worker_that_has_stopped_watching_starts_no_watch_until_it_starts_again(
    db, monkeypatch
) -> None:
    """REQ-1914, REQ-1316: a build still running after the stop (a config reload the background
    work had not yet ended) started a polling thread that nothing stopped: it held a connection to
    the control plane after the shutdown (integration run 52054923516)."""
    monkeypatch.setattr(source_watch, "POLL_S", 0.05)
    source_watch.stop()
    try:
        with pytest.raises(source_watch.WatchStopped):
            source_watch.watch(_Model("crm", "erp"), db)
        assert source_watch._watches == {} and source_watch._threads == {}
        assert not [t for t in threading.enumerate() if t.name == "source-watch" and t.is_alive()]
        assert await _recorded(db) == {}
    finally:
        source_watch.reopen()
    watch = source_watch.watch(_Model("crm", "erp"), db)
    assert watch.in_force()
    # A start that reopens a watching not stopped leaves its thread stoppable.
    source_watch.reopen()
    source_watch.stop()
    assert not watch.in_force()
    assert not [t for t in threading.enumerate() if t.name == "source-watch" and t.is_alive()]


async def test_a_deleted_orgs_environments_are_watched_no_more(
    control_plane, monkeypatch, clocks, caplog
) -> None:
    """REQ-2006: every demo sandbox reaped logged "the sources of org_sbx... cannot be checked for
    changes": its watch outlived its schema (Docker Image run 51394797013)."""
    monkeypatch.setattr(source_watch, "POLL_S", 0.05)
    deleted, kept = control_plane.org("sbxgone"), control_plane.org("sbxkept")
    gone, stays = _Model(), _Model()
    for org_id, plane in (("sbxgone", deleted), ("sbxkept", kept)):
        await init_schema(plane, SCHEMA_SQL, org_id=org_id)
    watch = source_watch.watch(gone, deleted)
    source_watch.watch(stays, kept)
    try:
        # As destroy_org does: its runtime is retired, its schemas go, and what is held for it.
        watch.retire(gone)
        async with deleted.acquire() as conn:
            await conn.execute("DROP SCHEMA org_sbxgone CASCADE")
        forget_org("sbxgone")
        clocks.ahead += source_watch.LEASE_S + 1  # what it knew stops counting
        ends = time.monotonic() + 10
        while not source_watch.watch(stays, kept).in_force() and time.monotonic() < ends:
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)  # several polls more
        assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []
        assert set(await _recorded(kept)) == {source_watch.NODE_ID}
    finally:
        await asyncio.to_thread(source_watch.stop)


async def test_a_failover_of_a_minute_refuses_nothing_and_a_dead_worker_costs_one_wait() -> None:
    assert source_watch.LEASE_S == 90.0
    assert source_watch.POLL_S == 1.0


async def test_a_control_plane_that_does_not_answer_holds_up_no_environment_of_another(
    db, monkeypatch, clocks
) -> None:
    from sqlalchemy import create_engine

    from provisa.core.database import Database

    monkeypatch.setattr(source_watch, "POLL_S", 0.05)
    monkeypatch.setattr(source_watch, "_STOP_S", 0.5)
    stalled, healthy = _Model("crm", "erp"), _Model("crm", "erp")
    # The same store through an engine of its own: another control plane, to this worker.
    beside = Database(create_engine(db.engine.url), name="beside", search_path=db.search_path)
    silent = source_watch.watch(stalled, beside)
    answering = threading.Event()
    takes_up = silent._take_up

    def _stalls(conn: Any, due: bool) -> bool:
        answering.wait(30)
        return takes_up(conn, due)

    monkeypatch.setattr(silent, "_take_up", _stalls)
    try:
        await asyncio.sleep(0.2)
        watch = source_watch.watch(healthy, db)
        checks = [0]
        checked = watch.check

        def _counted() -> None:
            checked()
            checks[0] += 1

        monkeypatch.setattr(watch, "check", _counted)
        # A lease and a half, a step at a time: after each, the healthy environment's thread
        # checks it again while the other's stalls.
        for _ in range(30):
            seen = checks[0]
            clocks.ahead += source_watch.LEASE_S / 20
            ends = time.monotonic() + 10
            while checks[0] < seen + 2 and time.monotonic() < ends:  # one begun after the step
                await asyncio.sleep(0.01)
            assert watch.in_force()
        assert not silent.in_force()
        # Nor does it hold up the worker's stop: the other environment's record goes.
        started = time.monotonic()
        await asyncio.to_thread(source_watch.stop)
        assert time.monotonic() - started < 5
        assert not watch.in_force()
    finally:
        answering.set()


async def test_the_versions_as_stored_are_read_whatever_the_worker_knows(db) -> None:
    watch, model = _worker(db, "b")
    moved = await _move(db)
    assert (await watch.stored_versions(["crm"]))["crm"] == moved > model.known["crm"]


async def test_an_api_sources_address_is_a_place_of_its_source(db) -> None:
    from provisa.core.schema_org import api_sources

    async def _api(**values: Any) -> int:
        async with db.acquire() as conn:
            await conn.upsert(
                api_sources,
                {"id": "crm", "type": "neo4j", **values},
                index_elements=["id"],
                update_columns=list(values),
            )
            return (await source_version.read_on(conn))["crm"]

    first = await _api(base_url="http://a")
    assert await _api(base_url="http://a") == first
    # REQ-1895 (amended 2026-12-16): its credential is part of its place too.
    credential = await _api(auth=b"{}")
    assert credential > first
    assert await _api(base_url="http://b") > credential


# -- a take-up waits for the governed writes already admitted (REQ-1895) -------------------------


def _governed_write(runtime: Any, read_at: int) -> tuple[threading.Thread, dict[str, Any]]:
    """A governed write of ``crm`` under a model read at ``read_at``, run on a thread: admitted
    (asked once it holds the attach still) and then held until ``end`` is set. ``ran_at`` says
    whether, when it ran, another worker could have moved the shared server."""
    from provisa.api.org_runtime import SourcesRead
    from provisa.federation.execution_auth import GovernedPlanAuth, asked_before_kept, kept_write
    from provisa.federation.file_locks import ReadersWriterGate
    from provisa.federation.pg_runtime import PgFederationRuntime

    auth = GovernedPlanAuth(
        "stamp",
        sources_read=SourcesRead(runtime, read_at),
        sources=frozenset({"crm"}),
        writes=True,
    )
    pg = PgFederationRuntime.__new__(PgFederationRuntime)
    pg._attach_gate = ReadersWriterGate()  # noqa: SLF001  # pyright: ignore[reportAttributeAccessIssue]
    held: dict[str, Any] = {
        "admitted": threading.Event(),
        "end": threading.Event(),
        "moved": threading.Event(),
        "ran_at": [],
    }

    def _write() -> None:
        with asked_before_kept(auth):
            with pg._write_held(kept_write()):  # noqa: SLF001
                held["admitted"].set()
                # Planning, a lock wait: not yet at the remote. It ends when the test says, not
                # when a slow step has used up a few seconds.
                held["end"].wait(120)
                held["ran_at"].append("new place" if held["moved"].is_set() else "old place")

    writer = threading.Thread(target=_write)
    writer.start()
    assert held["admitted"].wait(5)
    return writer, held


def _org_worker(db: Any, name: str) -> tuple[SourceWatch, Any]:
    from provisa.api.org_runtime import OrgRuntime

    runtime = OrgRuntime(org_id="default")
    runtime.runtime_sources = {"crm": {}, "erp": {}}
    watch = SourceWatch(db, name)
    assert watch.add(runtime)
    watch.check()
    return watch, runtime


async def test_a_write_admitted_before_the_take_up_never_runs_after_another_workers_move(
    db,
) -> None:
    """Review 7: the worker that saved moves the shared server once until_known returns; a write
    this worker admitted under the old version must have ended by then."""
    mover, _ = _worker(db, "a")
    other, runtime = _org_worker(db, "b")
    writer, held = _governed_write(runtime, runtime.source_versions_now["crm"])
    moved = await _move(db)

    async def _then_move() -> None:
        await mover.until_known(moved)
        held["moved"].set()  # the saving worker changes the shared server

    waiting = asyncio.create_task(_then_move())
    other.check()  # takes up the move: its later reads and writes are refused
    assert runtime.source_versions_now["crm"] == moved
    await asyncio.sleep(0.4)
    assert not waiting.done(), "the move began while a write admitted before it ran"
    assert (await _recorded(db))["b"] < moved
    held["end"].set()
    writer.join(5)
    other.check()
    await asyncio.wait_for(waiting, 2)
    assert held["ran_at"] == ["old place"], f"old-model write ran at {held['ran_at']}"
    assert (await _recorded(db))["b"] >= moved


async def test_a_worker_waiting_for_its_writes_keeps_its_row(db, clocks) -> None:
    """A write longer than a lease does not get the worker's row removed: it is written still,
    at the stamp it knew before."""
    mover, _ = _worker(db, "a")
    other, runtime = _org_worker(db, "b")
    writer, held = _governed_write(runtime, runtime.source_versions_now["crm"])
    before = (await _recorded(db))["b"]
    moved = await _move(db)
    waiting = asyncio.create_task(mover.until_known(moved))
    try:
        for _ in range(10):  # two leases, polled as the watching thread does
            assert other.poll()
            await _pass(db, clocks, source_watch.LEASE_S / 5)
            await asyncio.sleep(0.1)
        assert not waiting.done()
        assert (await _recorded(db)).get("b") == before, "the waiting worker's row was removed"
        assert other.in_force()
    finally:
        held["end"].set()
        writer.join(5)
    other.check()
    await asyncio.wait_for(waiting, 2)


async def test_writes_begun_after_the_take_up_do_not_hold_it_back(db) -> None:
    """Only the writes running when the move was taken up are waited for: one asked after it is
    asked under the new version, and a stream of them cannot starve the record."""
    other, runtime = _org_worker(db, "b")
    first, first_held = _governed_write(runtime, runtime.source_versions_now["crm"])
    moved = await _move(db)
    other.check()
    assert (await _recorded(db))["b"] < moved
    later, later_held = _governed_write(runtime, moved)  # under the new version
    try:
        first_held["end"].set()
        first.join(5)
        other.check()
        assert (await _recorded(db))["b"] >= moved
    finally:
        later_held["end"].set()
        later.join(5)
