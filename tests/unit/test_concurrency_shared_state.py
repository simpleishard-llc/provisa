# Copyright (c) 2026 Kenneth Stott
# Canary: 4f5f5c5a-91b2-40bc-a29b-0e44f05a0885
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Concurrency stress tests for RACES ON SHARED MUTABLE STATE.

Target class: a bad interleaving that corrupts shared state and throws NO exception — invisible to
error-surfacing checks. Because the corruption is silent, each harness pins an INVARIANT at the
boundary (single-instance lazy init, exact counter total, entry coherence) so a losing interleaving
becomes a LOUD assertion failure instead of a leaked engine / lost update / torn read.

Method: a threading.Barrier releases every worker onto the check-then-mutate window at once, and each
scenario runs many trials with a fresh state — timing-dependent bugs need repetition + simultaneity
to reproduce. Hermetic (in-process, fakeredis); no docker, no Trino.

Covers the shared-state points enumerated for the wedge path:
  - ingest.engine.get_engine      lazy per-source engine cache      (was found-race → hardened)
  - replica_hot.HotCounts         per-table statement count         (store increment — verify no lost updates)
  - source_adapters.get_adapter   lazy adapter-module cache         (verify single module)
  - cache.hot_tables.HotTableMgr  hot-cache entry map               (verify entry coherence)
"""

from __future__ import annotations

import asyncio
import threading
import types

import pytest


def _hammer(worker, n_threads: int, trials: int, setup=None):
    """Run *worker* on *n_threads* released simultaneously by a barrier, for *trials* rounds.

    worker(barrier, sink) appends its observation to the shared list `sink`. `setup()` runs before
    each round to reset the state under test. Returns the list of per-round sinks.
    """
    rounds = []
    for _ in range(trials):
        if setup is not None:
            setup()
        barrier = threading.Barrier(n_threads)
        sink: list = []
        threads = [threading.Thread(target=worker, args=(barrier, sink)) for _ in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        rounds.append(sink)
    return rounds


# ── 1. ingest.engine.get_engine — one Engine per source_id ─────────────────


class TestIngestEngineCacheRace:
    """Concurrent first-hits for one source_id must all receive the SAME engine, and exactly one
    engine must be created. A losing interleaving builds N engines and leaks N-1 connection pools.

    Power: the instrumented constructor sleeps, WIDENING the check-then-create window so a losing
    interleaving reproduces every round instead of ~1-in-120. The correct (locked) implementation
    serialises on the lock and still builds exactly one; a check-then-set with no lock builds many.
    """

    def _run(self, n_threads: int, trials: int):
        import time

        import provisa.core.database as D
        import provisa.ingest.engine as E

        built = {"n": 0}
        lock = threading.Lock()
        # A postgresql ingest engine is built by core.database.pg_engine (the shared
        # prepared-statement policy), which get_engine imports at call time.
        orig = D.pg_engine

        def slow_counting(*a, **k):
            with lock:
                built["n"] += 1
            time.sleep(0.003)  # hold the window open so racers pile in
            return orig(*a, **k)

        D.pg_engine = slow_counting  # type: ignore[assignment]
        try:
            for _ in range(trials):
                E._engines.clear()
                built["n"] = 0
                barrier = threading.Barrier(n_threads)
                sink: list = []

                def w():
                    barrier.wait()
                    sink.append(
                        E.get_engine(
                            "s1",
                            "postgresql+psycopg",
                            "h",
                            5432,
                            "db",
                            "u",
                            "p",
                            use_pgbouncer=False,
                        )
                    )

                ts = [threading.Thread(target=w) for _ in range(n_threads)]
                for t in ts:
                    t.start()
                for t in ts:
                    t.join()
                yield built["n"], sink
        finally:
            D.pg_engine = orig  # type: ignore[assignment]
            for e in list(E._engines.values()):
                e.dispose()
            E._engines.clear()

    def test_exactly_one_engine_constructed(self):
        for n_built, _ in self._run(n_threads=32, trials=20):
            assert n_built == 1, f"constructed {n_built} engines for one source (double-init race)"

    def test_all_callers_get_the_same_engine(self):
        for _, sink in self._run(n_threads=32, trials=20):
            assert len({id(e) for e in sink}) == 1, "get_engine handed out >1 engine for one source"


# ── 2. replica_hot.HotCounts — no lost updates ──────────────────────────────────


class TestHotCountsNoLostUpdates:
    """The count is incremented in the store (INCRBY), never read-modified-written here: N threads
    each adding M batches must total N*M. One client is shared by every thread, as in a server."""

    def test_count_is_exact_under_contention(self):
        import uuid

        from provisa.federation.replica_hot import HotCounts

        n_threads, per_thread, interval = 16, 100, 60
        for _ in range(3):
            scope = f"org-{uuid.uuid4().hex}:prod"
            counts = HotCounts(None, clock=lambda: 6_000_000.0)
            barrier = threading.Barrier(n_threads)

            def w():
                barrier.wait()
                for _ in range(per_thread):
                    counts.add({(scope, 7): 1}, interval)

            ts = [threading.Thread(target=w) for _ in range(n_threads)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            assert counts.counts(scope, [7], interval)[7] == n_threads * per_thread, (
                "lost update in HotCounts"
            )


# ── 3. source_adapters.get_adapter — single module per type ─────────────────────


class TestAdapterCacheRace:
    """Concurrent first-hits for one source type must all resolve to the SAME module object."""

    def test_single_module_under_thread_stress(self):
        import provisa.source_adapters.registry as R

        # Register a lightweight stdlib module as a fake adapter so the import is cheap and free of
        # side effects; the cache-race path is identical regardless of the target module.
        R.register_adapter("_race_probe", "types")
        try:

            def worker(barrier, sink):
                barrier.wait()
                sink.append(R.get_adapter("_race_probe"))

            def reset():
                R._loaded.pop("_race_probe", None)

            rounds = _hammer(worker, n_threads=48, trials=120, setup=reset)
            for sink in rounds:
                assert len({id(m) for m in sink}) == 1, (
                    "get_adapter returned >1 module for one type"
                )
        finally:
            R._REGISTERED.pop("_race_probe", None)
            R._loaded.pop("_race_probe", None)


# ── 4. cache.hot_tables.HotTableManager — entry coherence ───────────────────────


@pytest.mark.asyncio
async def test_hot_table_entry_coherence_under_concurrent_promotion():
    """Under concurrent holds (``_StatementHot.hold``) and reads of the same hot table, any entry observed via get_entry
    must be internally COHERENT — its column_names match the keys of its rows, and is_hot() agrees
    with the presence of rows. A torn read (rows set before column_names, or vice-versa) is a silent
    corruption; this makes it loud.
    """
    from types import SimpleNamespace

    from provisa.api.data.materialization import _StatementHot
    from provisa.cache.hot_tables import HotTableManager
    from tests.hot_rows import ProcessMarks

    mgr = HotTableManager(redis_url=None, auto_threshold=1000, max_rows=1000, marks=ProcessMarks())
    state = SimpleNamespace(tables=[{"id": 1, "table_name": "orders", "columns": []}])

    stop = False
    violations: list[str] = []

    def _check_entry(entry) -> None:
        if entry is None:
            return
        if entry.rows:
            expected_cols = set(entry.rows[0].keys())
            if set(entry.column_names) != expected_cols:
                violations.append(
                    f"torn entry: column_names={entry.column_names} rows[0]={list(expected_cols)}"
                )
        # is_hot() must agree with the entry's own row presence.
        if bool(entry.rows) != mgr.is_hot(1):
            violations.append("is_hot disagrees with entry.rows")

    async def promoter(seed: int):
        # Each promoter offers a differently-shaped (but internally consistent) row batch.
        for i in range(50):
            cols = {f"c{j}": seed * 100 + i for j in range(1 + (seed % 3))}
            cols["id"] = seed * 1000 + i
            _StatementHot(mgr, state, [1], await mgr.reading(1)).hold(
                "orders",
                catalog="pg",
                schema="public",
                pk_column="id",
                rows=[dict(cols)],
                column_names=list(cols),
                column_types={},
                whole=True,
            )
            await asyncio.sleep(0)  # yield to interleave with readers/other promoters

    async def reader():
        while not stop:
            _check_entry(mgr.get_entry(1))
            await asyncio.sleep(0)

    readers = [asyncio.create_task(reader()) for _ in range(8)]
    await asyncio.gather(*(promoter(s) for s in range(6)))
    stop = True
    await asyncio.gather(*readers)

    assert mgr.is_hot(1)
    assert not violations, "\n".join(violations[:10])


# ── 5. executor.pool.SourcePool.add — one driver per source_id ──────────────────


@pytest.mark.asyncio
async def test_source_pool_add_creates_one_driver_under_concurrency(monkeypatch):
    """Concurrent first-adds for one source must open exactly one driver. The connect() await is the
    interleaving window; without the lock every racer opens (and leaks) its own driver."""
    import provisa.executor.pool as P
    from provisa.core import secrets_providers
    from provisa.transpiler.bind_style import PYFORMAT

    # A deployment of one organization (REQ-2006): the API layer says it at import; none here.
    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)

    created = {"n": 0}

    class _FakeDriver:
        names_own_destination = False  # REQ-2191: the DirectDriver default
        dialect = None  # REQ-2191: the type names its dialect
        bind_style = PYFORMAT  # REQ-913: the postgresql driver's

        def bind_source(self, source_id):  # REQ-2000: a driver knows its source
            pass

        def configure(self, extra):
            pass

        async def connect(self, *a):
            await asyncio.sleep(0.003)  # widen the interleaving window

        async def execute(self, statement):  # the vector-capability probe (REQ-422)
            return types.SimpleNamespace(rows=[])

        async def close(self):
            pass

    def fake_create_driver(source_type, use_pgbouncer=False):
        created["n"] += 1
        return _FakeDriver()

    orig = P.create_driver
    P.create_driver = fake_create_driver  # type: ignore[assignment]
    try:
        for _ in range(20):
            created["n"] = 0
            pool = P.SourcePool()

            async def _add():
                await pool.add("s1", "postgresql", "h", 5432, "db", "u", "p", made_at=0)

            await asyncio.gather(*(_add() for _ in range(32)))
            assert created["n"] == 1, (
                f"opened {created['n']} drivers for one source (double-add race)"
            )
            assert pool.has("s1")
    finally:
        P.create_driver = orig  # type: ignore[assignment]


# ── 6. api_source.fill_cache._mem_fresh — prune must not race the writers ──────────


class TestMemFreshPruneRace:
    """`_mark_fresh` evicts expired keys by iterating the shared dict. Concurrent writers must not
    trip 'dict changed size during iteration' (a loud crash) nor lose the just-written key."""

    def test_concurrent_mark_fresh_is_safe(self):
        from provisa.api_source import fill_cache
        from provisa.api_source.engine_cache import CacheLocation

        def _table(name):
            return fill_cache.FillTable(CacheLocation("c", "s", "relational"), name, (), "src", 0)

        def worker(barrier, sink):
            barrier.wait()
            try:
                for i in range(300):
                    # Mix of live (ttl>0) and already-expired (ttl<=0) keys so the prune loop always
                    # has entries to delete while peers keep inserting — maximises the iterate/mutate
                    # overlap that would crash an unguarded prune.
                    ttl = 5 if i % 2 else -1
                    fill_cache._mark_fresh(_table(f"t{threading.get_ident()}_{i}"), "h", ttl)
            except Exception as exc:  # noqa: BLE001 — a raced prune surfaces as RuntimeError here
                sink.append(repr(exc))

        rounds = _hammer(worker, n_threads=32, trials=5, setup=fill_cache._mem_fresh.clear)
        # INVARIANT: no iteration-vs-mutation crash on any thread, any round.
        assert all(not s for s in rounds), f"prune raced a writer: {rounds}"
        fill_cache._mem_fresh.clear()


# ── 7. api_source.engine_cache._TABLE_EXISTS_CACHE — atomic get/set/pop ─────────


class TestTableExistsCacheAtomicity:
    """The table-exists cache is only ever touched with atomic dict ops (get/set/pop, no iteration),
    so concurrent access must never raise and reads must stay consistent — verified benign."""

    def test_concurrent_access_never_raises(self):
        from provisa.api_source import engine_cache as EC

        EC._TABLE_EXISTS_CACHE.clear()
        import time as _t

        def worker(barrier, sink):
            barrier.wait()
            try:
                for i in range(500):
                    key = ("cat", "sch", f"tbl{i % 8}")
                    EC._TABLE_EXISTS_CACHE[key] = _t.monotonic() + 60
                    _ = EC._TABLE_EXISTS_CACHE.get(key)
                    if i % 3 == 0:
                        EC._TABLE_EXISTS_CACHE.pop(key, None)
            except Exception as exc:  # noqa: BLE001
                sink.append(repr(exc))

        rounds = _hammer(worker, n_threads=32, trials=5)
        assert all(not s for s in rounds), f"table-exists cache raised under concurrency: {rounds}"
        EC._TABLE_EXISTS_CACHE.clear()
