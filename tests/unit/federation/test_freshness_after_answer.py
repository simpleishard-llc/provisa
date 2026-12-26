# Copyright (c) 2026 Kenneth Stott
# Canary: 2f6b0d1c-7c55-4c0f-9a43-5b8f1c9e7a24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404 (amended 2026-12-24, WITHOUT THE GUARANTEE THE CHECK FOLLOWS THE ANSWER) and REQ-860: a
read that finds its stored copy past its freshness is answered from it at once, on Python's path
and by the facts the compiled adapter asks alone; the worker's background reader re-reads the
record and asks for the refresh after, once for a burst, and again when asking failed. With the
freshness guarantee the check stays before the read."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from provisa._encoders import freshness
from provisa.core import request_deadline
from provisa.core.request_context import current_org
from provisa.federation import query_residency, replica_state, replica_state_view
from provisa.federation.query_residency import replica_rule
from provisa.federation.replica_state import ReplicaBuildFailed, RetryPolicy
from provisa.federation.replica_state_view import view_for
from tests.unit.test_query_residency import (
    STORE,
    _Backend,
    _built,
    _failed_rebuild,
    _key,
    _record,
    _residency,
    _source,
    _state,
    _table,
)
from tests.unit.test_replica_facts import plane, wiring  # noqa: F401 — fixtures

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

#: Well above what a read takes that waits for nothing, on a loaded host.
AT_ONCE_S = 5.0


class _Stalls:
    """The state store, which can stop answering: whoever asks for a connection then waits."""

    def __init__(self, db) -> None:
        self._db = db
        self.answers = asyncio.Event()
        self.answers.set()
        self.waiting = 0
        self.acquires = 0

    @contextlib.asynccontextmanager
    async def _conn(self):
        self.acquires += 1
        self.waiting += 1
        await self.answers.wait()
        self.waiting -= 1
        async with self._db.acquire() as conn:
            yield conn

    def acquire(self):
        return self._conn()


@contextlib.asynccontextmanager
async def _reader(state):
    """This worker's background reader, running."""
    task = asyncio.get_running_loop().create_task(replica_state_view.keep(state))
    await asyncio.sleep(0)
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@contextlib.contextmanager
def _between_passes(state, monkeypatch):
    """The background reader makes no pass meanwhile. It passes every ``TICK_S`` by its own clock,
    so on a loaded host one falls between two reads of a burst and asks, rightly, for the refresh
    of the first: what is asked for in here, a read asked for."""
    view, over = view_for(state), asyncio.Event()
    passes = view.reread

    async def held(state, *, everything):
        await over.wait()
        await passes(state, everything=everything)

    with monkeypatch.context() as patch:
        patch.setattr(view, "reread", held)
        try:
            yield
        finally:
            over.set()


async def _until(holds) -> None:
    ends = time.monotonic() + 20
    while not await holds():
        assert time.monotonic() < ends, "it never came to hold"
        await asyncio.sleep(0.02)


async def _soon_past(state, plane, table, monkeypatch) -> None:  # noqa: F811
    """A worker that read ``table``'s copy while it was fresh, and then its time went by with
    nothing read or published since: no read of Python's has seen it past its freshness."""
    await _built(plane, table, at=datetime.now(UTC) - timedelta(seconds=30))
    residency = await _residency(state, {table.source_id})
    assert residency.past_freshness == {} and residency.built == []
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 3600)


def _said_by_the_facts(state, table) -> int:
    """What the compiled adapter is told of a read of ``table``: it asks the facts alone."""
    [source] = [s for s in state.config.sources if s.id == table.source_id]
    return (
        view_for(state)
        .facts(current_org.get(None))
        .judge(
            _key(table),
            replica_rule(source, table, None),
            protected=False,
            store=STORE,
            now=time.time(),
        )[0]
    )


@pytest.fixture
def requests(monkeypatch) -> list[bool]:
    """Every build asked for since, by a read or by the background reader: whether that call made
    a request."""
    made: list[bool] = []
    real = replica_state.request_build

    async def counting(conn, key, reason, **kw):
        made.append(await real(conn, key, reason, **kw))
        return made[-1]

    after = replica_state.request_refreshes

    async def counting_after(conn, keys, *, retry):
        made.append(await after(conn, keys, retry=retry) > 0)
        return made[-1]

    monkeypatch.setattr(replica_state, "request_build", counting)
    monkeypatch.setattr(replica_state, "request_refreshes", counting_after)
    return made


async def test_with_the_control_plane_stalled_the_tolerant_read_answers_and_the_guaranteed_waits(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
):
    feed = _table("feed-db", "orders", cache_ttl=60)
    pets = _table("pets-db", "pets", cache_ttl=60)
    guaranteed = _source("feed-db", freshness_gate=True, cache_ttl=60)
    state = _state([guaranteed, _source("pets-db")], [feed, pets], _Backend(), plane)
    db = state.tenant_db = _Stalls(plane)
    await _built(plane, feed, at=datetime.now(UTC) - timedelta(seconds=30))
    async with _reader(state):
        await _residency(state, {"feed-db"}, frozenset({feed.id}))
        await _soon_past(state, plane, pets, monkeypatch)
        built = (await _record(plane, pets)).completed_at
        db.answers.clear()
        assert _said_by_the_facts(state, pets) == freshness.OLD
        for _ in range(3):
            read = await asyncio.wait_for(
                _residency(state, {"pets-db"}, frozenset({pets.id})), AT_ONCE_S
            )
            assert read.replicas_read == {_key(pets): built}
            assert len(read.by_facts) == 1  # and the compiled adapter may keep it
        assert _said_by_the_facts(state, feed) == freshness.PYTHON
        waits = asyncio.create_task(_residency(state, {"feed-db"}, frozenset({feed.id})))
        done, _ = await asyncio.wait({waits}, timeout=1.0)
        assert not done and db.waiting
        assert (await _record(plane, pets)).build_state == replica_state.IDLE
        db.answers.set()
        assert (await asyncio.wait_for(waits, 20)).built == [("feed-db", "orders")]

        async def refreshed():
            return _key(pets) in wiring.built

        await _until(refreshed)


async def test_a_burst_asks_once_and_after_it_was_answered(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
    requests,
):
    wiring.hold = True  # the refresh is still running throughout
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    async with _reader(state):
        await _soon_past(state, plane, pets, monkeypatch)
        requests.clear()
        with _between_passes(state, monkeypatch):
            burst = await asyncio.gather(*[_residency(state, {"pets-db"}) for _ in range(16)])
            assert all(read.past_freshness == {} and read.replicas_read for read in burst)
            assert requests == []

        async def asked():
            return requests == [True] and wiring.kicks == 1

        await _until(asked)
        # While it is pending the old copy goes on being served, however long, and is asked for
        # no more.
        ends = time.monotonic() + 1.0
        while time.monotonic() < ends:
            await _residency(state, {"pets-db"})
            assert _said_by_the_facts(state, pets) == freshness.OLD
            await asyncio.sleep(0.02)
        assert requests == [True] and wiring.kicks == 1
        await wiring.run()

        async def fresh():
            _held, record = view_for(state).known(current_org.get(None), _key(pets))
            return record.build_state == replica_state.IDLE

        await _until(fresh)


async def test_a_burst_the_reader_passes_in_the_middle_of_asks_once(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
    requests,
):
    """The refresh is asked for after the first reads were answered and before the last were: the
    last are answered from the old copy all the same, and ask for nothing more."""
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    view = view_for(state)
    view.kept = True  # its passes are made here, where the test has them fall
    await _soon_past(state, plane, pets, monkeypatch)
    requests.clear()
    burst = await asyncio.gather(*[_residency(state, {"pets-db"}) for _ in range(8)])
    assert requests == []
    await view.reread(state, everything=False)
    assert requests == [True] and wiring.kicks == 1
    burst += await asyncio.gather(*[_residency(state, {"pets-db"}) for _ in range(8)])
    assert all(read.past_freshness == {} and read.replicas_read for read in burst)
    await view.reread(state, everything=False)
    assert requests == [True] and wiring.kicks == 1


async def test_a_read_the_compiled_adapter_answered_is_asked_for_too(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
):
    """No read reaches Python: the facts themselves remember that they answered from an old copy."""
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    async with _reader(state):
        await _soon_past(state, plane, pets, monkeypatch)
        assert _said_by_the_facts(state, pets) == freshness.OLD

        async def refreshed():
            return wiring.built == [_key(pets)]

        await _until(refreshed)


async def test_a_request_that_fails_is_made_again_though_nobody_reads_since(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
):
    """Not forgotten when the org environment has gone idle meanwhile, nor when the model was
    loaded again and its facts dropped."""
    monkeypatch.setattr(replica_state_view, "DOWN_FIRST_S", 0.02)
    monkeypatch.setattr(replica_state_view, "DOWN_MAX_S", 0.02)
    tried: list[bool] = []
    real = replica_state.request_refreshes

    async def failing(conn, keys, *, retry):
        tried.append(len(tried) >= 3)
        if not tried[-1]:
            raise ConnectionRefusedError("control plane down")
        return await real(conn, keys, retry=retry)

    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    async with _reader(state):
        await _soon_past(state, plane, pets, monkeypatch)
        monkeypatch.setattr(replica_state, "request_refreshes", failing)
        await _residency(state, {"pets-db"})

        async def once():
            return bool(tried)

        await _until(once)
        monkeypatch.setattr(replica_state_view, "RECENT_S", -1.0)  # nobody reads it any more
        view_for(state).forget(current_org.get(None))

        async def refreshed():
            return wiring.built == [_key(pets)]

        await _until(refreshed)
    assert tried == [False, False, False, True]


async def test_however_many_copies_expire_at_once_the_refresh_of_each_is_asked_for(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
    caplog,
):
    """More than one step of the reader's may take is no outage: each statement and each request
    has a time of its own, and what is done stays done.

    What a statement takes is charged to the time it was given, not waited out: a loaded host
    then takes none of it that the test counts on."""
    monkeypatch.setattr(replica_state_view, "READ_BATCH", 2)
    monkeypatch.setattr(replica_state_view, "READ_S", 60.0)
    wiring.hold = True
    real_read, real_ask = replica_state.read_many, replica_state.request_refreshes
    asked: list = []

    def takes_most_of_its_time() -> None:
        given = request_deadline.current()
        assert given is not None
        given.expires -= 0.6 * replica_state_view.READ_S  # no two of them fit in the time of one
        given.check()

    async def slow_read(conn, keys):
        takes_most_of_its_time()
        return await real_read(conn, keys)

    async def slow_ask(conn, keys, *, retry):
        takes_most_of_its_time()
        asked.extend(keys)
        return await real_ask(conn, keys, retry=retry)

    tables = [_table("pets-db", f"pets_{i}", cache_ttl=60) for i in range(8)]
    state = _state([_source("pets-db")], tables, _Backend(), plane)
    for table in tables:
        await _built(plane, table, at=datetime.now(UTC) - timedelta(seconds=600))
    monkeypatch.setattr(replica_state, "read_many", slow_read)
    monkeypatch.setattr(replica_state, "request_refreshes", slow_ask)
    view = view_for(state)
    view.kept = True
    read = await _residency(state, {"pets-db"})
    assert len(read.replicas_read) == 8 and asked == []
    await view.reread(state, everything=False)
    assert sorted(asked) == sorted(_key(table) for table in tables)
    for table in tables:
        record = await _record(plane, table)
        assert (record.build_state, record.requested_reason) == ("requested", "read")
    assert view._down == {} and "unreachable" not in caplog.text and wiring.kicks == 1


async def test_a_failed_refresh_whose_retry_is_due_is_answered_with_its_warning_and_then_retried(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
    requests,
):
    monkeypatch.setattr(replica_state, "retry_policy", lambda: RetryPolicy(60, 60))
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    at = datetime.now(UTC) - timedelta(seconds=600)
    await _built(plane, pets, at=at)
    await _failed_rebuild(plane, pets)
    wiring.hold = True
    db = state.tenant_db = _Stalls(plane)
    requests.clear()
    async with _reader(state):
        first = await _residency(state, {"pets-db"})
        assert first.past_freshness.keys() == {_key(pets)}
        await asyncio.sleep(0.5)  # in the retry wait nothing is asked for
        assert requests == []
        db.answers.clear()
        real = time.time
        monkeypatch.setattr(time, "time", lambda: real() + 120)  # the wait is over
        assert _said_by_the_facts(state, pets) == freshness.OLD_WARNED
        again = await asyncio.wait_for(_residency(state, {"pets-db"}), AT_ONCE_S)
        assert again.past_freshness == first.past_freshness and requests == []
        db.answers.set()

        async def asked():
            return len(requests) > 0

        await _until(asked)


async def test_the_retry_of_a_failed_refresh_is_asked_for_once_it_is_due(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
):
    monkeypatch.setattr(replica_state, "retry_policy", lambda: RetryPolicy(1, 1))
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=600))
    await _failed_rebuild(plane, pets)
    async with _reader(state):

        async def retried():
            read = await _residency(state, {"pets-db"})
            assert read.past_freshness.keys() == {_key(pets)}
            return (await _record(plane, pets)).build_state == replica_state.REQUESTED

        await _until(retried)


async def test_a_table_that_never_expires_is_never_asked_for(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    requests,
    monkeypatch,
):
    """REQ-2031: its failed build is the model's to try again; a read answers from its copy."""
    monkeypatch.setattr(replica_state, "retry_policy", lambda: RetryPolicy(0, 0))
    pets = _table("pets-db", "pets", cache_ttl=-1)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets)
    await _failed_rebuild(plane, pets)
    requests.clear()
    async with _reader(state):
        for _ in range(10):
            read = await _residency(state, {"pets-db"})
            assert read.past_freshness.keys() == {_key(pets)}
            await asyncio.sleep(0.05)
    assert requests == []


async def test_a_worker_that_first_meets_an_old_copy_reads_its_record_and_asks_after(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
    requests,
):
    """It cannot know that there is a copy before it has read the record; it waits for no more."""
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=600))
    requests.clear()
    async with _reader(state):
        with _between_passes(state, monkeypatch):
            read = await _residency(state, {"pets-db"})
            assert read.replicas_read and requests == []

        async def asked():
            return requests == [True]

        await _until(asked)


async def test_with_no_reader_running_python_asks_before_it_answers(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    requests,
    monkeypatch,
):
    """An old copy is never served with nobody to ask for its refresh: before the reader runs, and
    once it has stopped, the facts leave every read past its freshness to Python."""
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    async with _reader(state):
        await _soon_past(state, plane, pets, monkeypatch)
        assert _said_by_the_facts(state, pets) == freshness.OLD
    requests.clear()
    assert _said_by_the_facts(state, pets) == freshness.PYTHON
    read = await _residency(state, {"pets-db"})
    assert read.replicas_read and len(requests) == 1
    assert _said_by_the_facts(state, pets) == freshness.PYTHON


async def test_a_copy_that_cannot_answer_is_still_refused_or_built_first(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
):
    """One written in part by a refresh that failed, and one that lacks what the model asks."""
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    async with _reader(state):
        await _soon_past(state, plane, pets, monkeypatch)
        view, org = view_for(state), current_org.get(None)
        view.await_definition(org, _key(pets), "wanted")
        assert _said_by_the_facts(state, pets) == freshness.PYTHON
        view.read(org, _key(pets), await _record(plane, pets))
        assert _said_by_the_facts(state, pets) == freshness.PYTHON
        view.await_definition(org, _key(pets), None)
        await _failed_rebuild(plane, pets)
        failed = await _record(plane, pets)
        mixed = dataclasses.replace(failed, build_progress={"first": False, "wrote": True})
        view.read(org, _key(pets), mixed)
        assert _said_by_the_facts(state, pets) == freshness.PYTHON


async def test_a_feed_whose_refresh_failed_is_refused_before_the_reader_saw_the_failure(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
):
    """REQ-860, REQ-1661: a feed's failed fetch refuses its reads from the moment it is recorded.
    The facts of this worker are older than the failure, and no pass of its reader has run since."""
    feed = _table("feed-rss", "feed_items", cache_ttl=60)
    rss = _source("feed-rss", type=SimpleNamespace(value="rss"))
    state = _state([rss], [feed], _Backend(), plane)
    view_for(state).kept = True  # the reader runs, and makes no pass during this test
    await _soon_past(state, plane, feed, monkeypatch)
    # Before any refresh failed, the copy answers while the refresh the read asks for runs.
    before = await _residency(state, {"feed-rss"})
    assert _key(feed) in before.replicas_read and before.built == []
    await _failed_rebuild(plane, feed)
    known = view_for(state).known(current_org.get(None), _key(feed))[1]
    assert known.last_error is None
    await asyncio.sleep(query_residency._BUILD_POLL_S)
    assert _said_by_the_facts(state, feed) == freshness.PYTHON
    with pytest.raises(ReplicaBuildFailed, match="adapter down"):
        await _residency(state, {"feed-rss"})
