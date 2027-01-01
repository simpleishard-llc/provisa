# Copyright (c) 2026 Kenneth Stott
# Canary: 3a75d1d5-518f-4ee2-b253-69057e35ad3a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1915 / REQ-1916: every node that does background work builds replicas, within three
limits, and each requested replica is built once.

The control plane here is a SQLite file, where the locks are ``flock`` files; the same races on
PostgreSQL's advisory locks are in ``tests/integration/test_replica_build_locks_pg.py``.
"""

import asyncio
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from provisa.core import process_mode
from provisa.federation import replica_runner
from provisa.federation import replica_state as build_state
from provisa.federation.replica_locks import BuildLocks
from provisa.federation.replica_errors import WAITING_ENGINE, WAITING_SOURCE
from provisa.federation.replica_runner import (
    BuildOutcome,
    ReplicaRunner,
    engine_job_key,
)
from provisa.federation.replica_state import RetryPolicy

# PostgreSQL advisory locks are held server-wide, not per database: every xdist worker's control
# plane shares one server, so each worker process names an org and an engine of its own, or a
# replica lock or slot another worker's test holds reads here as taken.
ORG = f"org1{uuid.uuid4().hex[:8]}"
ENGINE = f"trino@engine-{uuid.uuid4().hex[:8]}:8080"


def _async(fn):
    """``fn`` as the coroutine function the runner awaits."""

    async def call(*args):
        return fn(*args)

    return call


def _key(n: int):
    return ("src", "public", f"t{n}")


@pytest.fixture
def found_mode():
    """Puts back the process mode the test found (REQ-1916) through ``set_mode``. ``monkeypatch``
    cannot: an autouse fixture of tests/conftest.py requests it first, so its undo runs after the
    lane's process-mode check."""
    mode = process_mode.mode()
    yield
    process_mode.set_mode(mode)


@pytest.fixture
def plane(control_plane):
    """A control plane, and a factory of independent connections to it."""
    yield control_plane.url, control_plane.org


class _Permits:
    """The live-read permit store's two calls, counting holders per key in memory."""

    def __init__(self) -> None:
        self.held: dict[str, set[str]] = {}
        self._n = 0

    @staticmethod
    def key(org_id, source_id):
        return f"{org_id}:{source_id}"

    def try_acquire(self, key, cap):
        holders = self.held.setdefault(key, set())
        if len(holders) >= cap:
            return None
        self._n += 1
        token = f"p{self._n}"
        holders.add(token)
        return token

    def release(self, key, token):
        self.held[key].discard(token)


class _Node:
    """One building node: its own host slots, its own control-plane connection, one runner."""

    def __init__(
        self,
        name,
        url,
        db,
        tmp_path,
        *,
        build,
        permits,
        per_node=1,
        engine_jobs=2,
        cap=None,
        engine=ENGINE,
        retry=60.0,
        kept=frozenset(),
        model_stamp=None,
        converge=None,
    ):
        self.tasks: list[asyncio.Task] = []
        self.locks = BuildLocks(url)
        self.locks._slots = tmp_path / f"slots-{name}"  # a host of its own
        self.runner = ReplicaRunner(
            db=db,
            org_id=ORG,
            locks=self.locks,
            engine_key=lambda: engine,
            build=build,
            source_cap=_async(lambda _key: cap),
            permits=permits,
            next_refresh_at=_async(lambda _key, _now: None),
            kept_for_good=_async(lambda key: key in kept),
            store=lambda: "store-a",
            retry=lambda: RetryPolicy(retry, 3600),
            builds_per_node=lambda: per_node,
            engine_jobs=lambda: engine_jobs,
            spawn=lambda coro, name: self.tasks.append(asyncio.ensure_future(coro)),
            model_stamp=model_stamp,
            converge=converge,
        )

    async def drain(self):
        while self.tasks:
            await asyncio.gather(*self.tasks[:])
            self.tasks = [t for t in self.tasks if not t.done()]


async def _request(db, *keys):
    async with db.acquire() as conn:
        for key in keys:
            assert await build_state.request_build(conn, key, build_state.REASON_MODEL)


async def _records(db):
    async with db.acquire() as conn:
        return {r.key: r for r in await build_state.read_all(conn)}


async def _request_under(db, key, stamp):
    async with db.acquire() as conn:
        await build_state.request_build(conn, key, build_state.REASON_DEFINITION, model_stamp=stamp)


async def test_a_build_asked_for_under_a_newer_model_waits_for_a_node_that_has_loaded_it(
    plane, tmp_path
):
    """A node behind would land the columns the asker already found wanting."""
    url, connect = plane
    db, key = connect(), _key(0)
    built: list[str] = []

    def build_as(name):
        async def build(key, progress):
            built.append(name)
            return BuildOutcome(rows_copied=1, method="stream_batches")

        return build

    loaded = {"behind": 10, "level": 11}
    nodes = {
        name: _Node(
            name,
            url,
            db,
            tmp_path,
            build=build_as(name),
            permits=_Permits(),
            model_stamp=lambda name=name: loaded[name],
        )
        for name in loaded
    }
    await _request_under(db, key, 11)
    assert await nodes["behind"].runner.run_pass() == 0
    assert await nodes["level"].runner.run_pass() == 1
    await nodes["level"].drain()
    await _request_under(db, key, 12)
    assert await nodes["level"].runner.run_pass() == 0
    loaded["behind"] = 12  # it loads that model, and builds
    assert await nodes["behind"].runner.run_pass() == 1
    await nodes["behind"].drain()
    assert built == ["level", "behind"]


async def test_a_completed_build_is_recorded_as_of_the_model_it_was_made_under(plane, tmp_path):
    """A refresh asked for under no newer model, made by a node ahead of the asker: the copy is
    of that node's model, and the workers behind it judge it so."""
    url, connect = plane
    db, key = connect(), _key(0)

    async def build(key, progress):
        return BuildOutcome(rows_copied=1, method="stream_batches")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits(), model_stamp=lambda: 12)
    await _request_under(db, key, 10)
    await node.runner.run_pass()
    await node.drain()
    assert (await _records(db))[key].model_stamp == 12


async def test_a_model_loaded_while_a_build_runs_is_converged_to_once_the_build_is_recorded(
    plane, tmp_path
):
    """The new model's own convergence found the build running, so it could ask for none; with a
    table that never expires nobody would ask again."""
    url, connect = plane
    db, keys = connect(), [_key(0), _key(1)]
    loaded = [10]
    recorded: list[str] = []

    async def build(key, progress):
        if key == keys[0]:
            loaded[0] = 11
        return BuildOutcome(rows_copied=1, method="stream_batches")

    async def converge():
        recorded.extend(r.build_state for k, r in (await _records(db)).items() if k == keys[0])

    node = _Node(
        "a",
        url,
        db,
        tmp_path,
        build=build,
        permits=_Permits(),
        model_stamp=lambda: loaded[0],
        converge=converge,
    )
    for key in keys:
        await _request_under(db, key, 10)
        await node.runner.run_pass()
        await node.drain()
    assert recorded == [build_state.IDLE]  # after the first build; the second saw no change


async def test_two_runners_build_each_requested_replica_once_and_both_build(plane, tmp_path):
    url, connect = plane
    db_a, db_b = connect(), connect()
    keys = [_key(n) for n in range(6)]
    await _request(db_a, *keys)

    built: list[tuple[str, tuple]] = []
    both_building = asyncio.Event()
    in_flight: set[str] = set()

    def build_as(name):
        async def build(key, progress):
            in_flight.add(name)
            if len(in_flight) == 2:
                both_building.set()
            # The first build of each node holds until the other node is mid-build too.
            await asyncio.wait_for(both_building.wait(), 5)
            await progress(1)
            built.append((name, key))
            in_flight.discard(name)
            return BuildOutcome(rows_copied=1, method="stream_batches")

        return build

    permits = _Permits()
    a = _Node("a", url, db_a, tmp_path, build=build_as("a"), permits=permits)
    b = _Node("b", url, db_b, tmp_path, build=build_as("b"), permits=permits)
    assert await a.runner.run_pass() == 1  # one slot on node a
    assert await b.runner.run_pass() == 1
    await asyncio.gather(a.drain(), b.drain())

    assert sorted(key for _name, key in built) == sorted(keys)  # each exactly once
    assert {name for name, _key in built} == {"a", "b"}  # both nodes built some
    records = await _records(db_a)
    assert all(r.build_state == build_state.IDLE and r.exists for r in records.values())
    assert all(r.rows_copied == 1 and r.build_method == "stream_batches" for r in records.values())


async def test_a_completed_build_keeps_the_token_it_was_built_from_and_the_next_replaces_it(
    plane, tmp_path
):
    """REQ-855: the token is the standing copy's, so a build that gives none clears it."""
    url, connect = plane
    db = connect()
    tokens = ["100", None]

    async def build(key, progress):
        return BuildOutcome(rows_copied=1, method="stream_batches", source_token=tokens[len(kept)])

    kept: list[str | None] = []
    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits())
    for _ in tokens:
        await _request(db, _key(1))
        await node.runner.run_pass()
        await node.drain()
        kept.append((await _records(db))[_key(1)].source_token)
    assert kept == tokens


async def _replica_stamp(db) -> int:
    async with db.acquire() as conn:
        rows = await conn.fetch("SELECT stamp FROM config_stamp WHERE kind = 'replica'")
    return int(rows[0]["stamp"])


async def test_the_first_build_of_a_table_kept_for_good_is_announced(plane, tmp_path):
    """REQ-2031: a table whose cache_ttl never expires is read from its replica from the moment
    its first build lands, never from its source again. The runner says which tables are kept,
    and that first landing advances the replica-state stamp, so every process republishes its
    routes (``ReplicaRoutes.kept_for_good``) instead of reading the source live for good. A
    table that is not kept, and a later build of a kept one, are not announced."""
    url, connect = plane
    db = connect()
    kept, other = _key(0), _key(1)

    async def build(key, progress):
        return BuildOutcome(rows_copied=1, method="stream_batches")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits(), kept=frozenset({kept}))
    before = await _replica_stamp(db)
    await _request(db, other)
    assert await node.runner.run_pass() == 1
    await node.drain()
    assert await _replica_stamp(db) == before
    await _request(db, kept)
    assert await node.runner.run_pass() == 1
    await node.drain()
    assert await _replica_stamp(db) == before + 1
    async with db.acquire() as conn:
        await build_state.request_build(conn, kept, build_state.REASON_OPERATOR)
    assert await node.runner.run_pass() == 1
    await node.drain()
    assert await _replica_stamp(db) == before + 1


async def test_a_runner_at_its_node_limit_claims_nothing_more(plane, tmp_path):
    url, connect = plane
    db = connect()
    await _request(db, _key(0), _key(1), _key(2))
    release = asyncio.Event()

    async def build(key, progress):
        await release.wait()
        return BuildOutcome(rows_copied=0, method="stream_batches")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits(), per_node=2, engine_jobs=5)
    assert await node.runner.run_pass() == 2
    await asyncio.sleep(0)
    assert await node.runner.run_pass() == 0  # both of the host's slots are held
    states = [r.build_state for r in (await _records(db)).values()]
    assert sorted(states) == ["building", "building", "requested"]
    release.set()
    await node.drain()
    assert all(r.build_state == build_state.IDLE for r in (await _records(db)).values())


async def test_a_source_at_its_cap_leaves_the_build_requested_and_the_replica_unlocked(
    plane, tmp_path
):
    url, connect = plane
    db = connect()
    await _request(db, _key(0))
    permits = _Permits()
    assert permits.try_acquire(permits.key(ORG, "src"), 1)  # a live read holds the one permit

    async def build(key, progress):
        raise AssertionError("a build must not start without its source permit")

    node = _Node("a", url, db, tmp_path, build=build, permits=permits, cap=1)
    assert await node.runner.run_pass() == 0
    record = (await _records(db))[_key(0)]
    assert (record.build_state, record.waiting_on) == (build_state.REQUESTED, WAITING_SOURCE)
    # Nothing is held while it waits: another runner takes the replica's lock, the engine's
    # slot and this host's slot at once.
    other = BuildLocks(url).claim()
    try:
        assert other.try_replica(ORG, _key(0))
        assert other.try_engine_slot(ENGINE, 1)
    finally:
        other.close()
    slot = node.locks.try_node_slot(1)
    assert slot is not None
    slot.release()


async def test_the_engine_job_cap_holds_across_nodes_and_a_dead_builder_frees_its_slot(
    plane, tmp_path
):
    url, connect = plane
    db_a, db_b = connect(), connect()
    await _request(db_a, _key(0), _key(1))
    running = 0
    most = 0
    release = asyncio.Event()

    async def build(key, progress):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await release.wait()
        running -= 1
        return BuildOutcome(rows_copied=0, method="engine_statement")

    permits = _Permits()
    a = _Node("a", url, db_a, tmp_path, build=build, permits=permits, engine_jobs=1)
    b = _Node("b", url, db_b, tmp_path, build=build, permits=permits, engine_jobs=1)
    assert await a.runner.run_pass() == 1
    await asyncio.sleep(0)
    assert await b.runner.run_pass() == 0  # the engine's one slot is taken by node a
    waiting = [r for r in (await _records(db_b)).values() if r.build_state == "requested"]
    assert [r.waiting_on for r in waiting] == [WAITING_ENGINE]

    release.set()
    await a.drain()  # node a finishes, frees the slot, and takes the second build itself
    assert most == 1
    assert all(
        r.build_state == build_state.IDLE and r.exists for r in (await _records(db_a)).values()
    )

    # A builder that dies: its claim's locks go with its session. PostgreSQL frees a session's
    # advisory locks once it has ended the backend, which it does after the client's socket
    # closes, not before close() returns; once that session is gone, the slot is free.
    dead = BuildLocks(url).claim()
    assert dead.try_engine_slot(ENGINE, 1)
    pid = _backend_pid(dead)
    survivor = BuildLocks(url).claim()
    try:
        assert not survivor.try_engine_slot(ENGINE, 1)
        dead.close()  # what the operating system does to a dead process's open files
        await _session_ended(url, pid)
        assert survivor.try_engine_slot(ENGINE, 1)
    finally:
        survivor.close()


def _backend_pid(claim) -> int:
    """The server process of the session a claim holds its locks on."""
    from sqlalchemy import text

    return claim._conn.execute(text("SELECT pg_backend_pid()")).scalar()  # noqa: SLF001


async def _session_ended(url: str, pid: int) -> None:
    """Return once the control plane no longer runs backend ``pid``; fail after 10s."""
    from sqlalchemy import text

    from provisa.core.database import control_plane_lock_engine

    engine = control_plane_lock_engine(url)
    try:
        # Autocommit: a transaction reads pg_stat_activity once and keeps that snapshot.
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            for _ in range(200):
                alive = conn.execute(
                    text("SELECT count(*) FROM pg_stat_activity WHERE pid = :pid"), {"pid": pid}
                ).scalar()
                if not alive:
                    return
                await asyncio.sleep(0.05)
        raise AssertionError(f"backend {pid} still running 10s after its client closed")
    finally:
        engine.dispose()


async def test_a_row_left_building_by_a_dead_builder_is_rebuilt(plane, tmp_path):
    url, connect = plane
    db = connect()
    await _request(db, _key(0))
    async with db.acquire() as conn:
        assert await build_state.claim(
            conn, _key(0), holder="gone:1", retry=RetryPolicy(60, 3600), now=datetime.now(UTC)
        )

    async def build(key, progress):
        return BuildOutcome(rows_copied=7, method="stream_batches", content_hash="h")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits())
    assert await node.runner.run_pass() == 1  # nobody holds the replica's lock
    await node.drain()
    record = (await _records(db))[_key(0)]
    assert (record.build_state, record.rows_copied, record.content_hash) == ("idle", 7, "h")


async def test_what_a_build_had_to_say_is_recorded_with_its_completion(plane, tmp_path):
    from provisa.federation.data_replicator import BuildNote

    url, connect = plane
    db = connect()
    await _request(db, _key(0))
    note = BuildNote("replication.unreadable_messages", {"count": 1, "ids": ["m9"], "more": 0})

    async def build(key, progress):
        return BuildOutcome(rows_copied=4, method="stream_batches", content_hash="h", notes=(note,))

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits())
    assert await node.runner.run_pass() == 1
    await node.drain()
    record = (await _records(db))[_key(0)]
    assert record.build_state == "idle"
    assert record.build_notes == [{"code": note.code, "params": note.params}]


async def test_a_failed_build_is_recorded_and_frees_what_it_held(plane, tmp_path):
    url, connect = plane
    db = connect()
    await _request(db, _key(0))
    permits = _Permits()

    async def build(key, progress):
        raise RuntimeError("source refused the connection")

    node = _Node("a", url, db, tmp_path, build=build, permits=permits, cap=1)
    assert await node.runner.run_pass() == 1
    await node.drain()
    record = (await _records(db))[_key(0)]
    assert record.build_state == build_state.FAILED
    assert record.last_error == "source refused the connection" and record.failed_at is not None
    assert not record.exists
    assert permits.held[permits.key(ORG, "src")] == set()
    assert node.locks.try_node_slot(1) is not None
    # A driver's own error has no code: the UI shows its text.
    assert (record.last_error_code, record.last_error_params, record.failed_attempts) == (
        None,
        None,
        1,
    )


async def test_a_build_that_keeps_failing_is_retried_and_says_how_often_and_why(plane, tmp_path):
    """REQ-1350: a failure whose cause Provisa names is recorded with its code and params.
    The runner tries a failed build again once the retry interval has passed; each failure in
    a row is counted, so a replica that never builds does not fail in silence, and a build
    that completes puts the count back to none."""
    from provisa.federation.replica_spool import ReplicaSpoolFull

    url, connect = plane
    db = connect()
    await _request(db, _key(0))
    outcomes: list = [ReplicaSpoolFull("src.t0", 3_000, 2_000), RuntimeError("boom"), None]

    async def build(key, progress):
        failure = outcomes.pop(0)
        if failure is not None:
            raise failure
        return BuildOutcome(rows_copied=1, method="stream_batches")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits(), retry=0.0)
    assert await node.runner.run_pass() == 1
    await node.drain()  # each ended build looks for the next: the failed one is due at once
    record = (await _records(db))[_key(0)]
    assert outcomes == [] and record.build_state == build_state.IDLE and record.exists
    assert (record.failed_attempts, record.last_error, record.last_error_code) == (0, None, None)

    await _request(db, _key(1))
    outcomes[:] = [ReplicaSpoolFull("src.t1", 3_000, 2_000)]
    held = _Node("b", url, db, tmp_path, build=build, permits=_Permits())  # retry in 60 s
    assert await held.runner.run_pass() == 1
    await held.drain()
    record = (await _records(db))[_key(1)]
    assert (record.build_state, record.failed_attempts) == (build_state.FAILED, 1)
    assert record.last_error_code == "replication.spool_full"
    assert record.last_error_params == {"table": "src.t1", "needed": 3_000, "limit": 2_000}
    assert "over the limit of 2,000" in record.last_error


async def test_a_refresh_that_is_due_is_claimed_like_a_request(plane, tmp_path):
    url, connect = plane
    db = connect()
    await _request(db, _key(0))
    now = datetime.now(UTC)
    async with db.acquire() as conn:
        await build_state.record_completed(
            conn,
            _key(0),
            rows_copied=1,
            method="stream_batches",
            content_hash=None,
            store="store-a",
            next_refresh_at=now - timedelta(seconds=1),
            now=now - timedelta(minutes=5),
            kept_for_good=False,
        )
    built = []

    async def build(key, progress):
        built.append(key)
        return BuildOutcome(rows_copied=2, method="stream_batches")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits())
    assert await node.runner.run_pass() == 1
    await node.drain()
    assert built == [_key(0)]
    assert (await _records(db))[_key(0)].next_refresh_at is None


async def test_a_query_process_builds_nothing(plane, tmp_path, found_mode):
    url, connect = plane
    db = connect()
    await _request(db, _key(0))
    process_mode.set_mode(process_mode.QUERY)

    async def build(key, progress):
        raise AssertionError("a query process runs no build")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits())
    assert await node.runner.run_pass() == 0
    assert (await _records(db))[_key(0)].build_state == build_state.REQUESTED


def test_a_process_is_every_until_its_launch_says_otherwise(found_mode):
    assert process_mode.mode() == process_mode.EVERY and process_mode.runs_background_work()
    process_mode.set_mode(process_mode.COORDINATOR)
    assert process_mode.runs_background_work()
    process_mode.set_mode(process_mode.QUERY)
    assert not process_mode.runs_background_work()
    with pytest.raises(ValueError, match="unknown process mode"):
        process_mode.set_mode("both")


def test_the_engine_key_has_no_org_and_names_the_host_of_an_embedded_engine():
    import socket

    assert engine_job_key("trino", "engine:8080") == "trino@engine:8080"
    assert engine_job_key("duckdb", None) == f"duckdb@{socket.gethostname()}"


@pytest.mark.unbound
async def test_a_pass_builds_in_its_own_org_whoever_started_it(plane, tmp_path):
    """REQ-1266: the scheduled pass and a read's kick may run with no org bound; the pass binds
    its runner's org, and the builds it spawns run in it."""
    from provisa.core.request_context import current_org

    url, connect = plane
    db = connect()
    await _request(db, _key(0))
    seen: list[str | None] = []

    async def build(key, progress):
        seen.append(current_org.get())
        return BuildOutcome(rows_copied=0, method="stream_batches")

    node = _Node("solo", url, db, tmp_path, build=build, permits=_Permits())
    assert current_org.get() is None
    assert await node.runner.run_pass() == 1
    await node.drain()
    assert seen == [ORG]
    assert current_org.get() is None


async def test_a_stopped_runner_starts_no_build(plane, tmp_path):
    """Process shutdown stops the runner before the engine closes: a pass after it claims and
    starts nothing, and the requested build stays requested for the next start."""
    url, connect = plane
    db = connect()
    await _request(db, _key(0))
    built: list = []

    async def build(key, progress):
        built.append(key)
        return BuildOutcome(rows_copied=0, method="stream_batches")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits())
    node.runner.stop()
    assert await node.runner.run_pass() == 0
    await node.drain()
    assert built == []
    assert [r.build_state for r in (await _records(db)).values()] == [build_state.REQUESTED]


async def test_a_build_finishing_after_the_stop_chains_into_no_further_build(plane, tmp_path):
    """A build still running at shutdown ends as it ends; the pass it would chain into does not
    start the next requested build."""
    url, connect = plane
    db = connect()
    await _request(db, _key(0), _key(1))
    release = asyncio.Event()
    built: list = []

    async def build(key, progress):
        await release.wait()
        built.append(key)
        return BuildOutcome(rows_copied=0, method="stream_batches")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits(), per_node=1)
    assert await node.runner.run_pass() == 1
    node.runner.stop()
    release.set()
    await node.drain()
    assert len(built) == 1
    states = sorted(r.build_state for r in (await _records(db)).values())
    assert states == [build_state.IDLE, build_state.REQUESTED]


def _holds(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == replica_runner.__name__]


async def test_a_build_held_for_a_node_slot_says_so_once(plane, tmp_path, caplog):
    """A requested build left waiting says why, once, where the server log shows it (WARNING)."""
    url, connect = plane
    db = connect()
    await _request(db, _key(0), _key(1))
    release = asyncio.Event()

    async def build(key, progress):
        await release.wait()
        return BuildOutcome(rows_copied=0, method="stream_batches")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits(), per_node=1)
    with caplog.at_level(logging.WARNING, logger=replica_runner.__name__):
        assert await node.runner.run_pass() == 1
        await asyncio.sleep(0)
        assert _holds(caplog) == []  # a pass that started a build is not one held
        assert await node.runner.run_pass() == 0
        assert await node.runner.run_pass() == 0
    assert _holds(caplog) == [
        f"replica builds of org {ORG} wait for a build slot on this node: all 1 are in use"
    ]
    release.set()
    await node.drain()


async def test_a_build_held_for_its_source_permit_says_so_once(plane, tmp_path, caplog):
    url, connect = plane
    db = connect()
    await _request(db, _key(0))
    permits = _Permits()
    assert permits.try_acquire(permits.key(ORG, "src"), 1)

    async def build(key, progress):
        raise AssertionError("a build must not start without its source permit")

    node = _Node("a", url, db, tmp_path, build=build, permits=permits, cap=1)
    with caplog.at_level(logging.WARNING, logger=replica_runner.__name__):
        assert await node.runner.run_pass() == 0
        assert await node.runner.run_pass() == 0
    assert _holds(caplog) == [
        f"replica src.public.t0 of org {ORG} waits for a read permit of source src: all 1 are "
        "in use"
    ]


async def test_a_build_held_for_the_engine_says_so_once(plane, tmp_path, caplog):
    url, connect = plane
    db_a, db_b = connect(), connect()
    await _request(db_a, _key(0), _key(1))
    release = asyncio.Event()

    async def build(key, progress):
        await release.wait()
        return BuildOutcome(rows_copied=0, method="engine_statement")

    permits = _Permits()
    a = _Node("a", url, db_a, tmp_path, build=build, permits=permits, engine_jobs=1)
    b = _Node("b", url, db_b, tmp_path, build=build, permits=permits, engine_jobs=1)
    assert await a.runner.run_pass() == 1
    await asyncio.sleep(0)
    with caplog.at_level(logging.WARNING, logger=replica_runner.__name__):
        assert await b.runner.run_pass() == 0
        assert await b.runner.run_pass() == 0
    [held] = _holds(caplog)
    assert held.startswith(
        f"replica builds of org {ORG} wait for a job slot on engine {ENGINE}: all 1 are in use"
    )
    release.set()
    await a.drain()


async def test_the_heap_freezes_once_at_the_first_pass_with_no_build_left(
    plane, tmp_path, monkeypatch
):
    """REQ-1911: boot's builds leave long-lived objects (model rows, compiled plans, imports) a
    full collection would walk on every request's behalf; the first pass that starts no build
    while none of the runner's builds still run moves them to the permanent generation, once."""
    url, connect = plane
    db = connect()
    await _request(db, _key(0))
    frozen: list[int] = []
    monkeypatch.setattr(replica_runner, "_boot_builds_frozen", False)
    monkeypatch.setattr(replica_runner.gc, "freeze", lambda: frozen.append(1))
    release = asyncio.Event()

    async def build(key, progress):
        await asyncio.wait_for(release.wait(), 5)
        return BuildOutcome(rows_copied=1, method="stream_batches")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits(), per_node=2)
    assert await node.runner.run_pass() == 1
    assert await node.runner.run_pass() == 0  # nothing to start, but the build still runs
    assert frozen == []
    release.set()
    await node.drain()  # the build's own chained pass still counts it as running
    assert frozen == []
    assert await node.runner.run_pass() == 0
    assert frozen == [1]
    assert await node.runner.run_pass() == 0
    assert frozen == [1]  # once per process


def _builds(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == f"{replica_runner.__name__}.builds" and r.levelno == logging.WARNING
    ]


async def test_each_build_says_where_the_server_log_shows_it_when_it_starts_and_ends(
    plane, tmp_path, caplog
):
    """A build holds its node's slot from start to end: what held the slot while others waited
    (run 40186596223) is named by its start and end, at WARNING, with how long it took."""
    url, connect = plane
    db = connect()
    await _request(db, _key(0))

    async def build(key, progress):
        return BuildOutcome(rows_copied=4, method="stream_batches")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits())
    with caplog.at_level(logging.WARNING, logger=f"{replica_runner.__name__}.builds"):
        assert await node.runner.run_pass() == 1
        await node.drain()
    name = ".".join(_key(0))
    started, ended = _builds(caplog)
    assert started == f"replica build of {name} started (org {ORG})"
    assert re.fullmatch(rf"replica build of {re.escape(name)} built 4 rows in \d+\.\d s", ended)


async def test_a_failed_build_says_it_ended_failed_and_how_long_it_held_the_slot(
    plane, tmp_path, caplog
):
    url, connect = plane
    db = connect()
    await _request(db, _key(0))

    async def build(key, progress):
        raise RuntimeError("source refused the connection")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits())
    with caplog.at_level(logging.WARNING, logger=f"{replica_runner.__name__}.builds"):
        assert await node.runner.run_pass() == 1
        await node.drain()
    name = ".".join(_key(0))
    started, ended = _builds(caplog)
    assert started == f"replica build of {name} started (org {ORG})"
    assert re.fullmatch(rf"replica build of {re.escape(name)} failed in \d+\.\d s", ended)


# -- REQ-2031: a build a read waits on is taken before builds nobody awaits ---------------------


async def _request_at(db, key, at):
    async with db.acquire() as conn:
        assert await build_state.request_build(conn, key, build_state.REASON_MODEL, now=at)


async def _await(db, key, at):
    async with db.acquire() as conn:
        await build_state.mark_awaited(conn, [key], at=at)


async def _awaited_keys(db) -> set:
    async with db.acquire() as conn:
        rows = await conn.fetch(
            "SELECT source_id, schema_name, table_name FROM replica_state "
            "WHERE awaited_at IS NOT NULL"
        )
    return {(r["source_id"], r["schema_name"], r["table_name"]) for r in rows}


def _in_order(monkeypatch):
    """The runner's shuffle of unawaited candidates made the identity: the order a build is
    taken in is then the order the runner was given, and a test of it is deterministic."""
    monkeypatch.setattr(replica_runner.random, "shuffle", lambda _keys: None)


async def test_an_awaited_build_is_taken_next_without_interrupting_the_running_one(
    plane, tmp_path, monkeypatch
):
    """REQ-2031: with one build slot and several requested builds nobody awaits, a build a read
    waits on is the next one taken -- after the build already running ends, never instead of
    it -- although every other request is older than its own."""
    _in_order(monkeypatch)
    url, connect = plane
    db = connect()
    base = datetime.now(UTC) - timedelta(minutes=10)
    queued = [_key(n) for n in range(6)]
    for n, key in enumerate(queued):
        await _request_at(db, key, base + timedelta(seconds=n))
    awaited = _key(99)

    started: list[tuple] = []
    release = asyncio.Event()

    async def build(key, progress):
        started.append(key)
        if len(started) == 1:
            await asyncio.wait_for(release.wait(), 5)
        return BuildOutcome(rows_copied=1, method="stream_batches")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits(), per_node=1)
    assert await node.runner.run_pass() == 1  # an unawaited build holds the one slot
    await asyncio.sleep(0)
    running = started[0]
    assert running != awaited

    await _request_at(db, awaited, base + timedelta(minutes=5))  # the newest request
    await _await(db, awaited, base + timedelta(minutes=5))
    assert await node.runner.run_pass() == 0  # the running build is not interrupted
    assert started == [running]

    release.set()
    await node.drain()  # each ending build chains into the next pass
    assert started[1] == awaited
    assert sorted(started[2:]) == sorted(k for k in queued if k != running)
    assert awaited not in await _awaited_keys(db)  # its landing ends the wait


async def test_awaited_builds_are_taken_in_the_order_their_reads_began_waiting(
    plane, tmp_path, monkeypatch
):
    """REQ-2031: among builds reads wait on, the one waited on longest is taken first, whatever
    order the builds were requested in; the builds nobody awaits come after them all."""
    _in_order(monkeypatch)
    url, connect = plane
    db = connect()
    base = datetime.now(UTC) - timedelta(minutes=10)
    queued = [_key(n) for n in range(4)]
    for n, key in enumerate(queued):
        await _request_at(db, key, base + timedelta(seconds=n))
    first, second, third = _key(10), _key(11), _key(12)
    # Requested newest-awaited first: a request's age does not order the awaited.
    await _request_at(db, third, base + timedelta(minutes=1))
    await _request_at(db, second, base + timedelta(minutes=2))
    await _request_at(db, first, base + timedelta(minutes=3))
    await _await(db, first, base + timedelta(minutes=4))
    await _await(db, second, base + timedelta(minutes=5))
    await _await(db, third, base + timedelta(minutes=6))
    await _await(db, first, base + timedelta(minutes=7))  # a second wait keeps the first's time

    built: list[tuple] = []

    async def build(key, progress):
        built.append(key)
        return BuildOutcome(rows_copied=1, method="stream_batches")

    node = _Node("a", url, db, tmp_path, build=build, permits=_Permits(), per_node=1)
    while await node.runner.run_pass():
        await node.drain()

    assert built[:3] == [first, second, third]
    assert sorted(built[3:]) == sorted(queued)
    assert await _awaited_keys(db) == set()


async def test_a_build_nobody_waits_on_is_not_marked_awaited_when_idle(plane, tmp_path):
    """REQ-2031: only a requested or running build is marked awaited; a replica with no build
    coming carries no mark that would later put its refresh ahead of others."""
    _url, connect = plane
    db = connect()
    key = _key(0)

    async def build(key, progress):
        return BuildOutcome(rows_copied=1, method="stream_batches")

    node = _Node("a", _url, db, tmp_path, build=build, permits=_Permits())
    await _request(db, key)
    assert await node.runner.run_pass() == 1
    await node.drain()
    await _await(db, key, datetime.now(UTC))  # idle now: nothing to wait on
    assert await _awaited_keys(db) == set()
