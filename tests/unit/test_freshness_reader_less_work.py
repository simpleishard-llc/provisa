# Copyright (c) 2026 Kenneth Stott
# Canary: 3ebfda1b-d96e-4919-a9e2-85f5fd7dccf5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: what a worker's background reader of the replica records does not do. A copy whose
refresh is asked for, running or failed is left to the pass that re-reads every record, once a
second, however often it is read; a record whose row has not changed is not built again; and
between a few records the reader gives way to the requests, holding no connection.

The passes are run one by one, and what each asked of the control plane is counted: no test here
goes by the clock."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, insert, update

from provisa._encoders import freshness
from provisa.core.request_context import current_org
from provisa.core.schema_org import replica_state as rows
from provisa.federation import replica_state, replica_state_view
from provisa.federation.replica_state_view import view_for
from tests.unit.test_query_residency import (
    STORE,
    _Backend,
    _built,
    _failed_rebuild,
    _key,
    _record,
    _source,
    _state,
    _table,
)
from tests.unit.test_replica_facts import plane, wiring  # noqa: F401 — fixtures

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

RULE = freshness.Rule.timed(60.0)
LONG_AGO = timedelta(seconds=600)


@pytest.fixture(autouse=True)
def a_pass_in_its_own_time(monkeypatch) -> None:
    """A pass is not cut on a loaded host: what its deadline does is held in test_replica_facts."""
    monkeypatch.setattr(replica_state_view, "READ_S", 600.0)


class _Counted:
    """The control plane, with how many connections were taken and how many are held."""

    def __init__(self, db) -> None:
        self._db = db
        self.taken = 0
        self.held = 0

    @contextlib.asynccontextmanager
    async def _conn(self):
        self.taken += 1
        self.held += 1
        try:
            async with self._db.acquire() as conn:
                yield conn
        finally:
            self.held -= 1

    def acquire(self):
        return self._conn()


class _Worker:
    """A worker whose reader runs a pass when the test says, and which has read ``tables``."""

    def __init__(self, plane, tables, **source) -> None:  # noqa: F811
        self.plane, self.tables = plane, tables
        self.source = _source("pets-db", **source)
        self.state = _state([self.source], tables, _Backend(), plane)
        self.db = self.state.tenant_db = _Counted(plane)
        self.view, self.org = view_for(self.state), current_org.get(None)
        self.view.kept = True

    def declare(self, table, source) -> None:
        self.view.model_declares(self.org, _key(table), source, table, platform="postgres", stamp=1)

    async def meets(self) -> None:
        """A read of Python's reads each record, as the first read of a replica does."""
        for table in self.tables:
            self.declare(table, self.source)
            self.view.read(self.org, _key(table), await _record(self.plane, table))

    def read(self, table) -> int:
        """What the facts answer a read of ``table`` with, alone."""
        return self.view.facts(self.org).judge(
            _key(table), RULE, protected=False, store=STORE, now=time.time()
        )[0]

    async def tick(self) -> int:
        """A pass of every 0.1 s: how many connections it took."""
        return await self._pass(everything=False)

    async def second(self) -> int:
        """The pass of once a second."""
        return await self._pass(everything=True)

    async def _pass(self, *, everything: bool) -> int:
        before = self.db.taken
        await self.view.reread(self.state, everything=everything)
        assert self.view._down == {}
        return self.db.taken - before

    def record(self, table):
        known, record = self.view.known(self.org, _key(table))
        assert known
        return record


@pytest.fixture
def records_built(monkeypatch) -> list:
    """The key of each record the reader built, in the order it did, a list for each statement."""
    built: list = []
    real = replica_state.read_many

    async def read_many(conn, keys):
        built.append(list(keys))
        return await real(conn, keys)

    monkeypatch.setattr(replica_state, "read_many", read_many)
    return built


async def _worker(plane, *names, age=LONG_AGO, **source) -> _Worker:  # noqa: F811
    tables = [_table("pets-db", name, cache_ttl=60) for name in names]
    for table in tables:
        await _built(plane, table, at=datetime.now(UTC) - age)
    return _Worker(plane, tables, **source)


async def _write(plane, table, **values) -> None:  # noqa: F811
    async with plane.acquire() as conn:
        await conn.execute_core(
            update(rows).where(rows.c.table_name == table.table_name).values(**values)
        )


async def test_a_copy_whose_refresh_is_coming_is_left_to_the_pass_of_once_a_second(
    wiring,  # noqa: F811
    plane,  # noqa: F811
):
    wiring.hold = True
    worker = await _worker(plane, "pets")
    [pets] = worker.tables
    await worker.meets()
    assert worker.read(pets) == freshness.OLD
    assert await worker.tick() > 0 and wiring.kicks == 1  # its refresh is asked for
    for _ in range(5):  # from then on it costs nothing, though every read finds it old
        assert worker.read(pets) == freshness.OLD
        assert await worker.tick() == 0
    assert await worker.second() > 0
    assert worker.record(pets).build_state == replica_state.REQUESTED
    assert worker.read(pets) == freshness.OLD
    assert await worker.tick() == 0
    # The refresh lands: the next pass of once a second shows it.
    await wiring.run()
    assert await worker.tick() == 0 and worker.read(pets) == freshness.OLD
    await worker.second()
    assert worker.read(pets) == freshness.FRESH
    assert wiring.kicks == 1


async def test_a_copy_whose_refresh_failed_is_left_to_that_pass_too(
    wiring,  # noqa: F811
    plane,  # noqa: F811
):
    worker = await _worker(plane, "pets")
    [pets] = worker.tables
    await _failed_rebuild(plane, pets)
    await worker.meets()
    for _ in range(3):
        assert worker.read(pets) == freshness.OLD_WARNED
        assert await worker.tick() == 0
    # Its retry is due: that pass asks for it.
    await _write(plane, pets, failed_at=datetime.now(UTC) - timedelta(days=30))
    await worker.second()
    if (await _record(plane, pets)).build_state == replica_state.FAILED:
        await worker.second()  # the pass before published that it is due
    assert (await _record(plane, pets)).build_state == replica_state.REQUESTED


async def test_a_refresh_owed_while_another_was_coming_is_asked_for_though_nobody_reads_since(
    wiring,  # noqa: F811
    plane,  # noqa: F811
):
    """Held as requested, the copy was read old; meanwhile that build had ended, and its copy is
    past its freshness too. The read is owed a refresh none has asked for."""
    wiring.hold = True
    worker = await _worker(plane, "pets")
    [pets] = worker.tables
    async with plane.acquire() as conn:
        assert await replica_state.request_build(conn, _key(pets), "read")
    await worker.meets()
    assert worker.read(pets) == freshness.OLD
    await _write(
        plane, pets, build_state="idle", completed_at=datetime.now(UTC) - timedelta(seconds=90)
    )
    assert await worker.tick() == 0
    await worker.second()
    await worker.tick()
    assert (await _record(plane, pets)).build_state == replica_state.REQUESTED
    assert wiring.kicks == 1


async def test_a_record_that_has_not_changed_is_not_built_again(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    records_built,
):
    worker = await _worker(plane, "pets", "owners", age=timedelta(0))
    pets, owners = worker.tables
    await worker.meets()
    await worker.second()  # compares their rows for the first time
    records_built.clear()
    before = worker.record(pets)
    for _ in range(3):
        began = time.monotonic()
        assert await worker.second() == 1  # one statement for them all
        # Read again all the same: a read that waits for a build goes by how long ago that was.
        assert worker.view.age(worker.org, _key(pets)) <= time.monotonic() - began
    assert records_built == []
    assert worker.record(pets) is before
    # Any column that changes is seen, and that record alone is built.
    for values in ({"waiting_on": "a build"}, {"waiting_on": None}, {"rows_copied": 7}):
        await _write(plane, owners, **values)
        await worker.second()
        assert records_built == [[_key(owners)]]
        assert worker.record(owners) == await _record(plane, owners)
        records_built.clear()


async def test_a_record_removed_and_one_of_a_calling_region_are_told_apart(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    records_built,
):
    """REQ-1921: a table's own replica and the one a calling region reads are two records."""
    worker = await _worker(plane, "pets", age=timedelta(0))
    [pets] = worker.tables
    await worker.meets()
    own = _key(pets)
    theirs = (*own, "eu")
    record = dataclasses.replace(worker.record(pets), key=theirs)
    async with plane.acquire() as conn:
        await conn.execute_core(
            insert(rows).values(
                source_id=own[0],
                schema_name=own[1],
                table_name=own[2],
                for_region="eu",
                completed_at=record.completed_at,
                built_store=STORE,
            )
        )
    worker.view.read(worker.org, theirs, record)
    await worker.second()
    records_built.clear()
    async with plane.acquire() as conn:
        await conn.execute_core(delete(rows).where(rows.c.for_region == "eu"))
    await worker.second()
    assert records_built == [[theirs]]
    assert worker.view.known(worker.org, theirs) == (True, None)
    assert worker.record(pets) is not None
    records_built.clear()
    await worker.second()
    assert records_built == []  # it is still not there


async def test_a_change_of_the_model_publishes_a_record_again_though_its_row_did_not_change(
    wiring,  # noqa: F811
    plane,  # noqa: F811
):
    worker = await _worker(plane, "pets")
    [pets] = worker.tables
    await worker.meets()
    await worker.second()
    assert worker.view.facts(worker.org).old(_key(pets)) is False
    worker.declare(pets, _source("pets-db", freshness_gate=True))
    await worker.second()
    assert worker.view.facts(worker.org).old(_key(pets)) is None
    assert worker.read(pets) == freshness.PYTHON


@contextlib.contextmanager
def _another_thread_gives_way(worker: _Worker):
    """A thread with an event loop of its own that calls ``asyncio.sleep(0)`` throughout, as the
    audit writer's does. Yields the event it sets once it has while the reader held a connection."""
    done, while_held = threading.Event(), threading.Event()

    async def give_way() -> None:
        while not done.is_set():
            held = worker.db.held
            await asyncio.sleep(0)
            if held:
                while_held.set()

    thread = threading.Thread(target=lambda: asyncio.run(give_way()))
    thread.start()
    try:
        yield while_held
    finally:
        done.set()
        thread.join()


async def test_the_reader_gives_way_to_requests_between_a_few_records_and_holds_no_connection(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    records_built,
    monkeypatch,
):
    wiring.hold = True
    monkeypatch.setattr(replica_state_view, "GIVE_WAY_EVERY", 3)
    worker = await _worker(plane, *(f"pets_{i}" for i in range(8)))
    await worker.meets()
    for table in worker.tables:
        assert worker.read(table) == freshness.OLD
    gave_way = []
    this_pass = asyncio.current_task()

    async def sleep(seconds):
        if asyncio.current_task() is this_pass:
            gave_way.append((seconds, worker.db.held))
        await asyncio.sleep(seconds)

    # In the reader's module alone, which uses no more of asyncio: replaced in asyncio itself, it
    # would record the sleeps of every other thread's loop as the reader's.
    monkeypatch.setattr(replica_state_view, "asyncio", SimpleNamespace(sleep=sleep))
    with _another_thread_gives_way(worker) as while_held:
        read_many = replica_state.read_many

        async def once_the_other_has(conn, keys):
            assert while_held.wait(30)
            return await read_many(conn, keys)

        monkeypatch.setattr(replica_state, "read_many", once_the_other_has)
        await worker.tick()
    assert [len(keys) for keys in records_built] == [8]  # in one statement, three at a time
    assert gave_way == [(replica_state_view.GIVE_WAY_S, 0)] * 3
    for table in worker.tables:
        assert (await _record(plane, table)).build_state == replica_state.REQUESTED
    assert wiring.kicks == 1
