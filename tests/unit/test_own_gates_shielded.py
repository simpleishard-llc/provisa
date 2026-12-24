# Copyright (c) 2026 Kenneth Stott
# Canary: 4e9b7c21-6d0a-4f58-b3e2-91c7a05d84f6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A request ended as it takes, or gives back, one of Provisa's own locks, slots or counts leaves
nothing of it taken (REQ-1905).

Each was taken before the ``try`` that gives it back, so a raise landing between the two kept it
for good: a pool one connection smaller, a gate with a reader that never leaves. Each test stops
the request's thread at that place, with the real code running, until the watchdog has acted
(tests/parked_request.py), and then asks what is still held. The last tests read the code: one that
takes such a thing outside ``request_deadline.shielded`` is refused by name."""

# Requirements: REQ-1882, REQ-1905

from __future__ import annotations

import ast
import asyncio
import gc
import itertools
import threading
import time
import weakref
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.core import request_deadline
from tests.parked_request import RETURN, Parked, Place, end_while

#: The work of a request, and what it would leave held: 0 or False when nothing is.
Made = tuple[Callable[[], object], Callable[[], object]]


def _under(cm: Callable[[], Any]) -> Callable[[], None]:
    def work() -> None:
        with cm():
            pass

    return work


def _on_a_loop(work: Callable[[], Coroutine[Any, Any, Any]]) -> Callable[[], None]:
    """``work`` on a loop that ends with it."""
    return lambda: asyncio.run(work())


def _entered(cm: Callable[[], Any]) -> Callable[[], None]:
    async def work() -> None:
        async with cm():
            pass

    return _on_a_loop(work)


# --- gates -----------------------------------------------------------------------------------


def _file_read(monkeypatch, tmp_path) -> Made:
    from provisa.federation.file_locks import ReadersWriterGate

    gate = ReadersWriterGate()
    return _under(gate.read), lambda: gate._readers


def _file_write(monkeypatch, tmp_path) -> Made:
    from provisa.federation.file_locks import ReadersWriterGate

    gate = ReadersWriterGate()
    return _under(gate.write), lambda: gate._writing


def _session_read(monkeypatch, tmp_path) -> Made:
    from provisa.api.graph_session_cache import _Gate

    gate = _Gate()
    return _under(gate.reading), lambda: gate._reading


def _sessions(which: str) -> Made:
    from provisa._encoders import http_graphql
    from provisa.api.graph_session_cache import Sessions

    sessions = object.__new__(Sessions)  # no control plane to listen to
    sessions._lock, sessions._gates = threading.Lock(), {}
    sessions._held, sessions._heard = {}, {}
    sessions.empty = http_graphql.Sessions()
    key = ("org", "someone")
    gate = sessions._gate(key)
    return _under(lambda: getattr(sessions, which)(key)), lambda: gate._writing or gate._waiting


def _session_write(monkeypatch, tmp_path) -> Made:
    return _sessions("writing")


def _session_sweep(monkeypatch, tmp_path) -> Made:
    return _sessions("writing_if_free")


def _mailbox(monkeypatch, tmp_path) -> Made:
    from provisa.microsoft365.graph import _MailboxGates

    gates = _MailboxGates()
    return _under(lambda: gates.of("a@example.test")), lambda: gates.in_flight("a@example.test")


# --- slots -----------------------------------------------------------------------------------


def _stream_slot(monkeypatch, tmp_path) -> Made:
    from provisa.api.flight.stream_slots import StreamSlots

    slots = StreamSlots(3)
    return lambda: slots.acquire(60)(), lambda: 3 - slots.free()


class _FakeRedisConnection:
    """What redis-py's client asks of a connection; its server answers every command."""

    host = port = db = None

    def __init__(self, **_: Any) -> None:
        from redis.backoff import NoBackoff
        from redis.retry import Retry

        self.pid = None
        self.retry = Retry(NoBackoff(), 0)
        self.unread = 0
        self.drops = 0

    def connect(self) -> None: ...

    def can_read(self, timeout: float = 0) -> bool:
        return self.unread > 0

    def disconnect(self, *_: Any, **__: Any) -> None:
        self.unread = 0
        self.drops += 1

    def should_reconnect(self) -> bool:
        return False

    def send_command(self, *_: Any, **__: Any) -> None:
        self.unread += 1

    def pack_commands(self, commands: Any) -> list[Any]:
        return list(commands)

    def send_packed_command(self, commands: list[Any], **_: Any) -> None:
        self.unread += len(commands)

    def read_response(self, *_: Any, **__: Any) -> bytes:
        self.unread -= 1
        return b"1"


def _redis_client() -> Any:
    from provisa.core.redis_factory import make_redis

    client = make_redis("redis://redis.test:1/0", decode_responses=False).client()
    client.connection_pool.connection_class = _FakeRedisConnection
    return client


def _pool_left(pool: Any) -> Callable[[], int]:
    """Slots and connections (the pool's queue holds one entry for each) not given back."""
    size = pool.max_connections
    return lambda: 2 * size - pool._slots._value - pool.pool.qsize()


def _redis_command(monkeypatch, tmp_path) -> Made:
    client = _redis_client()
    return lambda: client.execute_command("GET", "k"), _pool_left(client.connection_pool)


def _redis_pipeline(monkeypatch, tmp_path) -> Made:
    client = _redis_client()

    def work() -> None:
        with client.pipeline(transaction=False) as pipe:
            pipe.get("k")
            pipe.execute()

    return work, _pool_left(client.connection_pool)


# --- locks -----------------------------------------------------------------------------------


def _land(monkeypatch, tmp_path) -> Made:
    from provisa.federation.land_guard import LandGuard

    guard = LandGuard("a store")
    return lambda: guard._guarded(lambda: None, 60.0), guard._lock.locked


def _jdbc(monkeypatch, tmp_path) -> Made:
    from provisa.executor.drivers.jdbc_source import JdbcResultStream

    lock = threading.Lock()
    cursor = SimpleNamespace(
        execute=lambda *_: None, description=[("a",)], fetchmany=lambda _: [], close=lambda: None
    )
    conn = SimpleNamespace(cursor=lambda: cursor)

    async def work() -> None:
        await JdbcResultStream(conn, lock, ("SELECT 1",)).fetch(10)

    return _on_a_loop(work), lock.locked


def _trace_refresh(monkeypatch, tmp_path) -> Made:
    from provisa.core import trace_scope

    async def load(db: Any) -> Any:
        return trace_scope.TraceScopeSnapshot(windows=(), hint_roles=frozenset())

    monkeypatch.setattr(trace_scope, "load_snapshot", load)
    monkeypatch.setattr(trace_scope, "_held", None)
    db: Any = object()
    return _on_a_loop(lambda: trace_scope.current_snapshot(db)), trace_scope._refreshing.locked


def _entity(monkeypatch, tmp_path) -> Made:
    from provisa.api._entity_tables import held

    locks: dict[Any, threading.Lock] = {"hub": threading.Lock()}
    return _entered(lambda: held(locks, "hub")), locks["hub"].locked


def _file_left_locked(path: Path) -> Callable[[], bool]:
    from provisa.core.host_lock import FileLock

    def held() -> bool:
        probe = FileLock(path)
        taken = probe.try_acquire()
        probe.release()
        return not taken

    return held


def _readers_gate(monkeypatch, tmp_path) -> Made:
    from provisa.observability import native_traces

    root = str(tmp_path)
    return (
        _under(lambda: native_traces._readers_gate(root)),
        _file_left_locked(tmp_path / native_traces.READERS_GATE),
    )


def _read_lease(monkeypatch, tmp_path) -> Made:
    from provisa.observability import native_traces

    root = str(tmp_path)
    return _under(lambda: native_traces.reading(root)), lambda: native_traces._readers_active(root)


def _cross_loop(monkeypatch, tmp_path) -> Made:
    from provisa.core.connection_loop import CrossLoopLock

    lock = CrossLoopLock()
    return _entered(lambda: lock), lock.locked


def _row(monkeypatch, tmp_path) -> Made:
    from provisa.events import row_lock

    monkeypatch.setattr(row_lock, "_locks", {})
    return _entered(lambda: row_lock.row_lock("orders", (1,))), row_lock._registry_size


def _templates_ahead(monkeypatch, tmp_path) -> Made:
    from provisa.api import demo_templates
    from provisa.core import connection_loop

    async def build(pool: Any) -> None: ...

    def spawn(coro: Any, *, name: str) -> Any:
        # The pass, run where it stands: it gives the lock back as it ends.
        with pytest.raises(StopIteration):
            coro.send(None)
        return SimpleNamespace()

    monkeypatch.setattr(demo_templates, "build_ahead", build)
    monkeypatch.setattr(demo_templates, "seeding_release", lambda: False)
    monkeypatch.setattr(demo_templates, "from_image", lambda: False)
    monkeypatch.setattr(demo_templates, "bundled_demos", lambda: True)
    monkeypatch.setattr(demo_templates, "_build_tasks", SimpleNamespace(add=lambda _: None))
    monkeypatch.setattr(demo_templates, "_ahead_running", threading.Semaphore(1))
    monkeypatch.setattr(connection_loop, "spawn_background", spawn)
    running: Any = demo_templates._ahead_running
    return lambda: demo_templates.start_building_ahead(None), lambda: 1 - running._value


# --- counts ----------------------------------------------------------------------------------


def _cache_write(monkeypatch, tmp_path) -> Made:
    from provisa.cache import room

    redis = SimpleNamespace(embedded=True)
    return _entered(lambda: room.claim(redis, 7)), lambda: room._in_flight


def _nl_record(monkeypatch, tmp_path) -> Made:
    from provisa.nl import job

    async def nothing(*_: Any) -> None: ...

    store = object.__new__(job.RedisJobStore)
    store._redis = None  # type: ignore[assignment]
    monkeypatch.setattr(job, "_room", nothing)
    monkeypatch.setattr(store, "_write", nothing)
    record: Any = SimpleNamespace(to_dict=dict, job_id="j")
    return _on_a_loop(lambda: store.put(record)), lambda: job._in_flight


def _sandbox_open(monkeypatch, tmp_path) -> Made:
    from provisa.api import demo_sandbox

    return _under(demo_sandbox.an_open), lambda: demo_sandbox._opening


def _table_refresh(monkeypatch, tmp_path) -> Made:
    from provisa.core import refresh_gate

    monkeypatch.setattr(refresh_gate, "_under_way", 0)
    return _under(refresh_gate.refresh), lambda: refresh_gate._under_way


def _discovery(monkeypatch, tmp_path) -> Made:
    from provisa.federation.pgwire_replica import ConnectorReplica

    replica = object.__new__(ConnectorReplica)
    replica._server_lock, replica._start_lock = threading.RLock(), threading.Lock()
    replica._retired, replica._discovery_reads = False, 0
    replica._request_waiting_until = 0.0
    return _under(replica.discovery_read), lambda: replica._discovery_reads


def _code_worker(monkeypatch, tmp_path) -> Made:
    from provisa.codesource.worker import Worker

    worker = object.__new__(Worker)
    worker._leases, worker._held, worker._retired = threading.Condition(), 0, False
    return _under(worker.held), lambda: worker._held


class _Permits:
    def __init__(self) -> None:
        self.taken: set[str] = set()
        self._tokens = itertools.count()

    def try_acquire(self, key: str, cap: int) -> str:
        token = str(next(self._tokens))
        self.taken.add(token)
        return token

    def release(self, key: str, token: str) -> None:
        self.taken.discard(token)


def _live_permit(monkeypatch, tmp_path) -> Made:
    from provisa.federation.live_concurrency import acquire

    store: Any = _Permits()
    return _under(lambda: acquire(store, "org", [("a", 2), ("b", 2)])), lambda: len(store.taken)


class _Limiter:
    def __init__(self) -> None:
        self.taken = 0

    async def acquire(self, key: str, cap: int) -> bool:
        self.taken += 1
        return True

    async def release(self, key: str) -> None:
        self.taken -= 1


def _flight_role(monkeypatch, tmp_path) -> Made:
    from provisa.api.flight.server import ProvisaFlightServer
    from provisa.core.connection_loop import connection_loop

    limiter: Any = _Limiter()
    server: Any = SimpleNamespace(_execute_query=lambda request: None)

    def work() -> None:
        with connection_loop():
            ProvisaFlightServer._execute_with_role_cap(server, {}, limiter, "analyst", 2)

    return work, lambda: limiter.taken


def _sse_slot(monkeypatch, tmp_path) -> Made:
    from provisa.api.data import subscribe
    from provisa.core import request_context

    limiter = _Limiter()
    state = SimpleNamespace(
        rate_limiter=limiter, roles={"analyst": {"rate_limit": {"max_sse_subscriptions": 2}}}
    )
    monkeypatch.setattr(request_context, "require_current_org", lambda: "org")

    async def work() -> None:
        slot = await subscribe._acquire_sse_slot(state, "analyst")
        try:
            pass
        finally:
            assert slot is not None
            await limiter.release(slot)

    return _on_a_loop(work), lambda: limiter.taken


def _function_pull(monkeypatch, tmp_path) -> Made:
    import pyarrow as pa

    from provisa.codehost.residual import _Kept

    table = pa.table({"a": [1, 2]})
    kept = _Kept(table.to_reader(), [])
    return lambda: list(kept._each()), lambda: kept._pulls


_HOLD_TAKEN = ("core/request_deadline.py", "holding", "held = taken is not False")
_HOLD_LEFT = ("core/request_deadline.py", "holding", "give_back()")

_PASS_STARTED = '_build_tasks.add(spawn_background(_run(), name="demo-templates-ahead"))'

#: Where each is stopped: just taken, and about to be given back.
_SITES: list[tuple[Callable[..., Made], str, str, Place]] = [
    (_file_read, "file_locks", "ReadersWriterGate.acquire_read", RETURN),
    (_file_read, "file_locks", "ReadersWriterGate.release_read", 1),
    (_file_write, *_HOLD_TAKEN),
    (_file_write, *_HOLD_LEFT),
    (_session_read, *_HOLD_TAKEN),
    (_session_read, *_HOLD_LEFT),
    (_session_write, "graph_session_cache", "_Gate._enter_writing", RETURN),
    (_session_write, "graph_session_cache", "_Gate._leave_writing", 1),
    (_session_sweep, "graph_session_cache", "_Gate._enter_writing", RETURN),
    (_session_sweep, "graph_session_cache", "_Gate._leave_writing", 1),
    (_mailbox, *_HOLD_TAKEN),
    (_mailbox, *_HOLD_LEFT),
    (_stream_slot, "threading", "Semaphore.acquire", RETURN),
    (_stream_slot, "stream_slots", "StreamSlots.acquire", RETURN),
    (_stream_slot, "threading", "BoundedSemaphore.release", 1),
    (_redis_command, "threading", "Semaphore.acquire", RETURN),
    (_redis_command, "redis/connection", "BlockingConnectionPool.get_connection", RETURN),
    (_redis_command, "redis/client", "Redis._execute_command", "start_time = time.monotonic()"),
    (_redis_command, "redis/connection", "BlockingConnectionPool.release", 1),
    (_redis_command, "threading", "BoundedSemaphore.release", 1),
    (_redis_pipeline, "redis/connection", "BlockingConnectionPool.get_connection", RETURN),
    (_redis_pipeline, "redis/connection", "BlockingConnectionPool.release", 1),
    (_land, *_HOLD_TAKEN),
    (_land, *_HOLD_LEFT),
    (_jdbc, "jdbc_source", "JdbcResultStream.__init__", "self._lock = lock"),
    (_jdbc, "jdbc_source", "JdbcResultStream.__init__", RETURN),
    (_jdbc, "jdbc_source", "JdbcResultStream._release", "if cursor is not None:"),
    (_trace_refresh, *_HOLD_TAKEN),
    (_trace_refresh, *_HOLD_LEFT),
    (_entity, "_entity_tables", "_Held.__aenter__", "if self._taken:"),
    (_entity, "_entity_tables", "_Held._give_back", "self._lock.release()"),
    (_readers_gate, "host_lock", "FileLock.acquire", "self._fd = fd"),
    (_readers_gate, "host_lock", "FileLock.acquire", RETURN),
    (_readers_gate, "host_lock", "FileLock.release", 1),
    (_read_lease, "native_traces", "ReadLease.engage", "self._lease = lease"),
    (_read_lease, "native_traces", "ReadLease.disengage", 2),
    (_cross_loop, "connection_loop", "CrossLoopLock._take_or_wait", RETURN),
    (_cross_loop, "connection_loop", "CrossLoopLock.acquire", "if fut is None:"),
    (_cross_loop, "connection_loop", "CrossLoopLock.release", "self._held = False"),
    (_row, "row_lock", "_RowLockHandle._share", RETURN),
    (_row, "row_lock", "_RowLockHandle._give_back", 1),
    (_templates_ahead, "demo_templates", "start_building_ahead", _PASS_STARTED),
    (_cache_write, "cache/room", "_count", RETURN),
    (_cache_write, "cache/room", "_Claim.__aenter__", "self._counted = True"),
    (_cache_write, "cache/room", "_Claim._give_back", "_count(-self._size)"),
    (_nl_record, "nl/job", "_count", RETURN),
    (_nl_record, *_HOLD_LEFT),
    (_sandbox_open, "demo_sandbox", "_open_begins", RETURN),
    (_sandbox_open, "demo_sandbox", "_open_ends", 1),
    (_table_refresh, *_HOLD_TAKEN),
    (_table_refresh, *_HOLD_LEFT),
    (_discovery, *_HOLD_TAKEN),
    (_discovery, *_HOLD_LEFT),
    (_code_worker, "codesource/worker", "Worker._hold", RETURN),
    (_code_worker, "codesource/worker", "Worker._release", 1),
    (_live_permit, "test_own_gates", "_Permits.try_acquire", RETURN),
    (_live_permit, "test_own_gates", "_Permits.release", 1),
    (_flight_role, "test_own_gates", "_Limiter.acquire", RETURN),
    (_flight_role, "test_own_gates", "_Limiter.release", 1),
    (_sse_slot, "test_own_gates", "_Limiter.acquire", RETURN),
    (_function_pull, "codehost/residual", "_Kept._each", "batch = next(rows, None)"),
]


@pytest.mark.parametrize(
    ("made", "file", "function", "place"),
    _SITES,
    ids=[f"{m.__name__[1:]}-{f}-{p}" for m, _, f, p in _SITES],
)
def test_a_deadline_that_passes_as_it_is_taken_or_given_back_leaves_nothing_taken(
    made, file: str, function: str, place: Place, monkeypatch, tmp_path
):
    work, left = made(monkeypatch, tmp_path)
    parked = Parked(file, function, place)
    seen = end_while(work, parked, monkeypatch, lambda: {"left": left()})
    assert parked.at is not None, "the work never reached the line"
    assert not seen["left"], f"left taken by a request ended at {parked.at}"
    assert isinstance(seen["error"], TimeoutError) and "ran on" not in seen


_DOOR = ("contextlib", "_GeneratorContextManager.__enter__", RETURN)
_DOORS: list[tuple[Callable[..., Made], str, str, Place]] = [
    (_file_read, *_DOOR),
    (_session_read, *_DOOR),
    (_mailbox, *_DOOR),
    (_table_refresh, *_DOOR),
    (_land, *_DOOR),
    (_entity, "_entity_tables", "_Held.__aenter__", RETURN),
    (_entity, "_entity_tables", "_Held.__aexit__", 1),
    (_cache_write, "cache/room", "_Claim.__aenter__", RETURN),
    (_cache_write, "cache/room", "_Claim.__aexit__", 1),
    (_row, "row_lock", "_RowLockHandle.__aenter__", RETURN),
    (_row, "row_lock", "_RowLockHandle.__aexit__", 1),
    (_live_permit, "live_concurrency", "acquire", RETURN),
    (_live_permit, "live_concurrency", "LivePermits.__exit__", 1),
    (_stream_slot, "stream_slots", "_HeldSlot.__call__", 1),
]


@pytest.mark.parametrize(("made", "file", "function", "place"), _DOORS)
def test_a_deadline_that_passes_in_the_door_of_the_block_leaves_nothing_taken(
    made, file, function, place, monkeypatch, tmp_path
):
    """Between the taking and its caller's block, or the block and the giving back: what holds it
    is dropped as the request's scope ends, and gives back what it took."""
    work, left = made(monkeypatch, tmp_path)
    parked = Parked(file, function, place)
    seen = end_while(work, parked, monkeypatch, lambda: {"left": left()})
    assert parked.at is not None
    assert not seen["left"] and isinstance(seen["error"], TimeoutError)


def test_a_redis_connection_cut_before_its_reply_was_read_is_not_handed_on_with_it(monkeypatch):
    client = _redis_client()
    pool = client.connection_pool
    parked = Parked("test_own_gates", "_FakeRedisConnection.read_response", 1)
    left = _pool_left(pool)
    seen = end_while(
        lambda: client.execute_command("GET", "k"), parked, monkeypatch, lambda: {"left": left()}
    )
    assert parked.at is not None and not seen["left"]
    (connection,) = pool._connections
    assert connection.drops >= 1 and connection.unread == 0


def test_a_cache_write_ended_in_the_door_of_its_block_gives_its_room_back_at_once(monkeypatch):
    """On a loop that serves other requests and runs nothing more for this one."""
    from provisa.cache import room

    redis = SimpleNamespace(embedded=True)
    entering = type(room.claim(redis, 7)).__aenter__.__code__
    loop = asyncio.new_event_loop()

    async def write() -> None:
        async with room.claim(redis, 7):
            pass

    parked = Parked(entering.co_filename, entering.co_qualname, RETURN)
    work = lambda: loop.run_until_complete(write())  # noqa: E731
    try:
        seen = end_while(work, parked, monkeypatch, lambda: {"left": room._in_flight})
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()
    assert parked.at is not None
    assert seen["left"] == 0 and isinstance(seen["error"], TimeoutError)


# --- the engine's catalogue gate and a result's hold on it -----------------------------------


def _duckdb_runtime() -> Any:
    import duckdb

    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime, _CatalogGate

    rt = object.__new__(DuckDBFederationRuntime)
    rt._con = duckdb.connect()
    rt._catalog_gate = _CatalogGate()
    rt._prepared = lambda statement, **_: ("SELECT 1 AS a", None, False)  # type: ignore[method-assign]
    rt._cursors, rt._cursors_lock = weakref.WeakSet(), threading.RLock()
    rt._streams, rt._streams_lock = set(), threading.Lock()
    rt._closed = False
    return rt


def _drain(read: str, rt: Any) -> object:
    if read == "run_sync":
        return rt.run_sync(None).rows
    return list(rt.run_arrow_stream(None)[1])


@pytest.mark.parametrize("read", ["run_sync", "run_arrow_stream"])
@pytest.mark.parametrize(
    ("function", "place"),
    [
        ("_CatalogGate.acquire_read", RETURN),
        ("_OpenStream.__init__", 1),
        ("_OpenStream.__init__", RETURN),
        ("DuckDBFederationRuntime._open_stream", RETURN),
        ("_OpenStream.ends_with", RETURN),
        ("DuckDBFederationRuntime.{read}", RETURN),
        ("_OpenStream.batches", 1),
        ("DuckDBFederationRuntime._stream_ended", 1),
    ],
)
def test_a_read_its_deadline_ends_leaves_the_engines_catalogue_free(
    read, function, place, monkeypatch
):
    """A reader left counted held off for good every change that waits for the engine's reads to
    end: a file source written to, a source dropped."""
    rt = _duckdb_runtime()
    parked = Parked("duckdb_runtime", function.format(read=read), place)
    left = lambda: {"readers": rt._catalog_gate._readers, "streams": len(rt._streams)}  # noqa: E731
    seen = end_while(lambda: _drain(read, rt), parked, monkeypatch, left)
    assert parked.at is not None
    assert (seen["readers"], seen["streams"]) == (0, 0), parked.at
    assert isinstance(seen["error"], TimeoutError)


@pytest.mark.parametrize("read", ["run_sync", "run_arrow_stream", "run_arrow", "describe_sync"])
@pytest.mark.parametrize(
    ("file", "function", "place"),
    [
        ("runtime_support", "open_cursor", RETURN),
        ("duckdb_runtime", "DuckDBFederationRuntime._open_cursor", "self._cursors.add(cur)"),
        ("duckdb_runtime", "DuckDBFederationRuntime._open_cursor", RETURN),
        ("duckdb_runtime", "DuckDBFederationRuntime._close_cursor", 1),
        ("runtime_support", "close_cursor", 1),
    ],
)
def test_a_cursor_opened_for_a_read_its_deadline_ends_is_closed(
    read, file, function, place, monkeypatch
):
    """Opened, and its reader or its stream not there yet to close it: one left open is a DuckDB
    connection the engine keeps, and interrupts at its close, for as long as it runs."""
    import duckdb

    from provisa.federation import duckdb_runtime
    from tests.bound_statements import duck

    rt = duckdb_runtime.DuckDBFederationRuntime()
    opened: list[weakref.ref[Any]] = []

    class Noting:
        """The engine's connection, whose cursors are noted."""

        def __init__(self, con: Any) -> None:
            self._con = con

        def __getattr__(self, name: str) -> Any:
            return getattr(self._con, name)

        def cursor(self) -> Any:
            cur = self._con.cursor()
            opened.append(weakref.ref(cur))
            return cur

    rt._con = Noting(rt._con)  # type: ignore[assignment]

    def is_open(cur: Any) -> bool:
        try:
            cur.execute("SELECT 1")
        except duckdb.ConnectionException:
            return False
        return True

    def work() -> None:
        got = getattr(rt, read)(duck("SELECT 1 AS a"))
        if read == "run_sync":
            assert len(got.rows) == 1
        elif read == "run_arrow_stream":
            list(got[1])

    def left() -> dict:
        alive = [cur for ref in opened if (cur := ref()) is not None]
        return {
            "open": sum(map(is_open, alive)),
            "kept": len(rt._cursors),
            "readers": rt._catalog_gate._readers,
        }

    parked = Parked(file, function, place)
    seen = end_while(work, parked, monkeypatch, left)
    assert parked.at is not None and opened
    assert (seen["open"], seen["kept"], seen["readers"]) == (0, 0, 0), parked.at
    assert isinstance(seen["error"], TimeoutError)
    rt.close()


@pytest.mark.parametrize("read", ["run_sync", "run_arrow_stream"])
def test_a_result_dropped_unread_gives_its_read_back(read):
    rt = _duckdb_runtime()
    result = getattr(rt, read)(None)
    assert rt._catalog_gate._readers == 1
    del result
    gc.collect()
    assert rt._catalog_gate._readers == 0 and rt._streams == set()


# --- waiting for a turn ----------------------------------------------------------------------


def _busy_file_gate() -> tuple[Callable[[], Any], Callable[[], object]]:
    from provisa.federation.file_locks import ReadersWriterGate

    gate = ReadersWriterGate()
    gate._readers = 1
    return gate.write, lambda: gate._writing


def _busy_session() -> tuple[Callable[[], Any], Callable[[], object]]:
    from provisa.api.graph_session_cache import _Gate

    gate = _Gate()
    gate._reading = 1
    write = lambda: request_deadline.holding(  # noqa: E731
        lambda: gate._enter_writing(True), gate._leave_writing
    )
    return write, lambda: gate._writing or gate._waiting


def _busy_mailbox() -> tuple[Callable[[], Any], Callable[[], object]]:
    from provisa.microsoft365.graph import MAILBOX_CONCURRENCY, _MailboxGates

    gates = _MailboxGates()
    gates._in_flight["m"] = MAILBOX_CONCURRENCY
    return lambda: gates.of("m"), lambda: gates.in_flight("m") - MAILBOX_CONCURRENCY


_BUSY = [_busy_file_gate, _busy_session, _busy_mailbox]


@pytest.mark.parametrize("busy", _BUSY)
def test_a_wait_for_a_turn_ends_with_the_deadline(busy):
    """The wait is inside the shield, where the watchdog raises nothing: it ends itself."""
    enter, left = busy()
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        with request_deadline.within(0.2):
            with enter():
                raise AssertionError("it was not its turn")
    assert time.monotonic() - started < 10
    assert not left()


@pytest.mark.parametrize("busy", _BUSY)
def test_a_wait_for_a_turn_ends_when_the_request_is_ended_early(busy):
    enter, left = busy()
    with pytest.raises(TimeoutError, match="request cancelled: the client left"):
        with request_deadline.within(300.0) as dl:
            threading.Timer(0.1, dl.expire, ["the client left"]).start()
            with enter():
                raise AssertionError("it was not its turn")
    assert not left()


def test_a_write_that_gives_up_its_turn_lets_the_reads_behind_it_go_on():
    from provisa.api.graph_session_cache import _Gate

    gate = _Gate()
    read = threading.Event()

    def later() -> None:
        with gate.reading():
            read.set()

    with gate.reading():
        with pytest.raises(TimeoutError), request_deadline.within(0.3):
            reader = threading.Timer(0.1, later)
            reader.start()
            gate._enter_writing(True)
        assert read.wait(30)
    reader.join(30)


def test_a_jdbc_statement_waits_for_the_connection_no_longer_than_its_deadline():
    from provisa.executor.drivers.jdbc_source import JdbcResultStream

    lock = threading.Lock()
    with lock:
        with pytest.raises(TimeoutError), request_deadline.within(0.2):
            JdbcResultStream(None, lock, ())
        assert lock.locked()  # another's: not given back here


def _busy_redis() -> tuple[Callable[[], Any], Callable[[], None], Callable[[], object]]:
    pool = _redis_client().connection_pool
    held = [pool.get_connection() for _ in range(pool.max_connections)]
    left = _pool_left(pool)
    return pool.get_connection, lambda: pool.release(held.pop()), lambda: left() - 2 * len(held)


def _busy_jdbc() -> tuple[Callable[[], Any], Callable[[], None], Callable[[], object]]:
    from provisa.executor.drivers.jdbc_source import JdbcResultStream

    lock = threading.Lock()
    lock.acquire()
    cursor = SimpleNamespace(execute=lambda *_: None, description=[("a",)], close=lambda: None)
    conn = SimpleNamespace(cursor=lambda: cursor)
    busy = [True]

    def free() -> None:
        busy.clear()
        lock.release()

    return lambda: JdbcResultStream(conn, lock, ()), free, lambda: lock.locked() != bool(busy)


def _busy_pool() -> tuple[Callable[[], Any], Callable[[], None], Callable[[], object]]:
    from sqlalchemy import create_engine
    from sqlalchemy.pool import QueuePool

    from provisa.core.database import _PoolGate

    gate = _PoolGate(create_engine("sqlite://", poolclass=QueuePool, pool_size=1, max_overflow=0))
    gate._lock.acquire()
    busy = [True]

    def free() -> None:
        busy.clear()
        gate._lock.release()

    def enter() -> None:
        with gate.slot():
            pass

    return enter, free, lambda: 1 - gate._lock._value != len(busy)


_BUSY_SLOTS = [_busy_redis, _busy_jdbc, _busy_pool]


@pytest.mark.parametrize("busy", _BUSY_SLOTS)
def test_a_wait_for_a_slot_ends_at_once_when_the_request_is_ended_early(busy):
    """Its client left: the wait is inside the shield, and looks for it itself."""
    enter, free, left = busy()
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="request cancelled: the client left"):
        with request_deadline.within(45.0) as dl:
            threading.Timer(0.1, dl.expire, ["the client left"]).start()
            enter()
    assert time.monotonic() - started < 10
    assert not left()
    free()
    enter()


@pytest.mark.parametrize("busy", _BUSY_SLOTS)
def test_a_wait_for_a_slot_ends_when_the_slot_is_freed(busy):
    """Several slices into the wait."""
    enter, free, _ = busy()
    threading.Timer(0.6, free).start()
    with request_deadline.within(45.0):
        enter()


def test_a_turn_is_taken_within_its_wait_or_not_at_all():
    lock = threading.Lock()
    assert request_deadline.take_turn(lock, 0.0) and lock.locked()
    assert not request_deadline.take_turn(lock, 0.05)  # outside a request
    with request_deadline.within(45.0):
        started = time.monotonic()
        assert not request_deadline.take_turn(lock, 0.4)
        assert 0.35 <= time.monotonic() - started < 10
    threading.Timer(0.1, lock.release).start()
    assert request_deadline.take_turn(lock, None)  # as long as it takes


def test_what_a_take_refused_is_not_given_back():
    given: list[str] = []
    with request_deadline.holding(lambda: False, lambda: given.append("back")) as taken:
        assert taken is False
    assert given == []
    with request_deadline.holding(lambda: 0, lambda: given.append("back")) as taken:
        assert taken == 0
    assert given == ["back"]


# --- the code rule ---------------------------------------------------------------------------

_PROVISA = Path(request_deadline.__file__).resolve().parents[1]

_TAKES = {"acquire", "try_acquire", "acquire_read", "acquire_write", "take_turn"}

#: Where one is taken outside the shield, and why no request's deadline can leave it taken.
_NOT_A_REQUESTS = {
    # A signal, not a lock: taken as it is made, given back by the lane's answer, held by no one.
    "audit/start.py:Start.__init__": "made taken; the lane's answer releases it",
    "api/flight/server.py:ProvisaFlightServer._acquire_stream_slot": "hands on the slot "
    "StreamSlots.acquire took in the shield, which gives itself back when dropped",
    "api/flight/stream_slots.py:StreamSlots.slot": "the same slot, held for a block",
    "api/org_runtime.py:ActiveOrgPool.acquire": "makes the org pool's async block; takes nothing",
    "api_source/oauth_store.py:_RefreshLock.acquire": "calls try_acquire, whose connection holds "
    "the lock and is closed by the block that made the lock object",
    "codehost/front.py:Lifecycle.health": "the code's own container: no request of Provisa's runs",
    "codehost/front.py:Worker._answer": "the code's own container: no request of Provisa's runs",
    "codesource/pgwire_sidecar.py:_Bridge._send_rows": "a credit the sidecar grants a call, on the "
    "call's own thread; it is spent, never given back",
    "core/request_deadline.py:Deadline._at_expiry": "the watchdog's own thread",
    "core/request_deadline.py:take_turn": "the taking itself, for a caller inside the shield: each "
    "call of it is held to this rule",
    "federation/replica_locks.py:BuildLocks.try_node_slot": "a build's slot, on the replica "
    "runner's background thread",
    "federation/replica_runner.py:": "the replica runner's background thread",
    "observability/native_traces.py:_readers_active": "a compaction pass, on a background thread",
    "observability/native_traces.py:compact": "a compaction pass, on a background thread",
    "observability/native_traces.py:prune_days": "the sandbox supervisor's pass",
    "pgwire/server.py:ProvisaSession._advisory_value": "a session's advisory lock, held past the "
    "statement and given back as the session ends",
    "runtime_deps/maven_bundles.py:_shared_store": "a download, off the request's thread",
    "runtime_deps/pgwire_bundles.py:BundleResolver._fetch": "a download, off the request's thread",
    "runtime_deps/stage_pgwire_bundles.py:_seed_store": "an image's build",
}

#: Counts kept up and down outside the shield, and why no request's deadline can leave one up.
_COUNTS_NOT_A_REQUESTS = {
    "api/demo_templates.py:TemplateBuilds": "workers of the build pass, on threads of their own",
    "codehost/residual.py:_Kept": "counted inside the try that uncounts it; the module runs in the "
    "code's container too, without Provisa's deadline",
    "federation/duckdb_runtime.py:_CatalogGate": "called inside the shield, by the read() of the "
    "gate it extends",
    "core/connection_loop.py:_BackgroundPool": "the background threads waiting for work",
    "core/request_thread.py:RequestThreadPool": "taken on the accepting loop, before the request "
    "and its deadline, and given back after both",
    "core/sync_pool.py:BlockingPool": "called inside the shield: by connection() and by each "
    "borrower of getconn",
}


class _Module:
    """One module's takings and counts, and whether each is inside the shield."""

    def __init__(self, name: str, source: str) -> None:
        self.name = name
        self.parent: dict[ast.AST, ast.AST] = {}
        self.tree = ast.parse(source)
        self.nodes = list(ast.walk(self.tree))
        for node in self.nodes:
            for child in ast.iter_child_nodes(node):
                self.parent[child] = node
        # The functions handed to, or called in, a section the deadline does not interrupt.
        self.shielded_names = {
            part.attr if isinstance(part, ast.Attribute) else part.id
            for node in self.nodes
            if self._is_section(node)
            for part in ast.walk(node)
            if isinstance(part, ast.Attribute | ast.Name)
        }

    @staticmethod
    def _is_section(node: ast.AST) -> bool:
        if isinstance(node, ast.Call):
            return ast.unparse(node.func).split(".")[-1] == "holding"
        return isinstance(node, ast.With) and any(
            ast.unparse(item.context_expr).endswith("shield.lock") for item in node.items
        )

    def above(self, node: ast.AST) -> Iterator[ast.AST]:
        while node in self.parent:
            node = self.parent[node]
            yield node

    def function(self, node: ast.AST) -> str:
        named = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        return ".".join(reversed([n.name for n in self.above(node) if isinstance(n, named)]))

    def is_shielded(self, node: ast.AST) -> bool:
        """In such a section itself, or in a function one of this module's sections runs."""
        for up in self.above(node):
            if self._is_section(up):
                return True
            if isinstance(up, ast.FunctionDef | ast.AsyncFunctionDef):
                return up.name in self.shielded_names
        return False

    def takings(self) -> Iterator[str]:
        for node in self.nodes:
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            # Awaited or entered, it is an async pool's connection or a class's own section.
            entered = isinstance(self.parent[node], ast.withitem | ast.Await)
            if node.func.attr in _TAKES and not entered and not self.is_shielded(node):
                yield f"{self.name}:{self.function(node)}"

    def counts(self) -> Iterator[str]:
        ways: dict[str, dict[type, list[ast.AST]]] = {}
        shared = {n for d in self.nodes if isinstance(d, ast.Global) for n in d.names}
        for node in self.nodes:
            if isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add | ast.Sub):
                target = node.target
                if isinstance(target, ast.Name) and target.id not in shared:
                    continue
                if any(isinstance(up, ast.With) for up in self.above(node)):
                    ways.setdefault(ast.unparse(target), {}).setdefault(type(node.op), []).append(
                        node
                    )
        for both in ways.values():
            if len(both) == 2:
                for node in itertools.chain(*both.values()):
                    if not self.is_shielded(node):
                        yield f"{self.name}:{self.function(node).split('.')[0]}"


def _modules() -> Iterator[_Module]:
    for path in sorted(_PROVISA.rglob("*.py")):
        yield _Module(path.relative_to(_PROVISA).as_posix(), path.read_text())


def test_every_lock_slot_and_count_of_our_own_is_taken_and_given_back_in_the_shield():
    takings: set[str] = set()
    counts: set[str] = set()
    for module in _modules():
        takings.update(module.takings())
        counts.update(module.counts())
    known = {site for site in takings if any(_covers(k, site) for k in _NOT_A_REQUESTS)}
    fix = "take it with request_deadline.holding (or inside its shield), as database._PoolGate does"
    assert takings - known == set(), fix
    assert counts - set(_COUNTS_NOT_A_REQUESTS) == set(), fix
    # A reason kept for a site that is gone would cover the next one written there.
    assert {k for k in _NOT_A_REQUESTS if not any(_covers(k, s) for s in takings)} == set()
    assert set(_COUNTS_NOT_A_REQUESTS) - counts == set()


def _covers(known: str, site: str) -> bool:
    return site.startswith(known) if known.endswith(":") else site == known


_UNSHIELDED = """
import threading
class Gate:
    def take(self):
        self._slots.acquire(timeout=1)
        try:
            work()
        finally:
            self._slots.release()
    def count(self):
        with self._lock:
            self._readers += 1
        try:
            work()
        finally:
            with self._lock:
                self._readers -= 1
"""

_SHIELDED = """
class Gate:
    def take(self):
        with request_deadline.holding(lambda: self._slots.acquire(timeout=1), self._slots.release):
            work()
    def again(self):
        with shield.lock:
            shield.settle()
            held = self._slots.acquire()
    def count(self):
        return request_deadline.holding(self._up, self._down)
    def _up(self):
        with self._lock:
            self._readers += 1
    def _down(self):
        with self._lock:
            self._readers -= 1
"""


def test_the_rule_names_a_wait_for_a_turn_outside_the_shield():
    waiting = _UNSHIELDED.replace(
        "self._slots.acquire(timeout=1)", "request_deadline.take_turn(self._slots, 1)"
    )
    assert set(_Module("m.py", waiting).takings()) == {"m.py:Gate.take"}


def test_the_rule_names_one_outside_the_shield_and_passes_one_inside():
    outside = _Module("m.py", _UNSHIELDED)
    assert set(outside.takings()) == {"m.py:Gate.take"}
    assert set(outside.counts()) == {"m.py:Gate"}
    inside = _Module("m.py", _SHIELDED)
    assert set(inside.takings()) == set() and set(inside.counts()) == set()


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
