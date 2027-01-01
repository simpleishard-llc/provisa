# Copyright (c) 2026 Kenneth Stott
# Canary: a642e61e-657b-43e0-8b18-d86a81885a8c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2403 small-query fix 5: the load window, residency and engine wake are answered once per
model version, not per request.

Every read asks whether a view it names is outside its load window (REQ-2066), whether a replica
it reads must be built first (REQ-1661) and whether its engine can be provisioned (REQ-1448). Each
answer depends on the model, the replica routes, the engine or the deployment's settings, not on
the request; asked per request they cost about 0.25 ms of a 4.4 ms small read (the gap analysis
of 2026-12-11). The latency tests compare two timings taken in the same run: the check against a
model of one table and against a model of thousands. Answered per request the second grows with
the model; answered once per version they are the same work. Each change to what an answer
depends on is seen by the next read.
"""

# Requirements: REQ-2403, REQ-2066, REQ-1661, REQ-1448

from __future__ import annotations

import asyncio
import os
import statistics
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from provisa.audit.context import audit_identity_scope
from provisa.federation import k8s_provisioner
from provisa.federation.connector import Mechanism
from provisa.federation.query_residency import Residency, ensure_resident
from provisa.federation.replica_address import ReplicaRoutes
from provisa.mv import load_window as lw

_BIG = 3000
# The large model may cost at most this many times the one-table model per read: answered once
# per version both are a handful of lookups; answered per read the large one is a pass over
# thousands of rows, two orders of magnitude past it.
_RATIO_BUDGET = 2.0
_ROUNDS = 300


def _median_us(fn, rounds: int = _ROUNDS) -> float:
    samples = []
    for _ in range(rounds):
        start = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - start)
    return statistics.median(samples) * 1e6


def _us(fn) -> float:
    start = time.perf_counter()
    fn()
    return (time.perf_counter() - start) * 1e6


def _ratio(small, big) -> tuple[float, float, float]:
    """Median µs of ``small`` and of ``big``, and how many times ``small`` ``big`` costs: the median
    over pairs of reads taken one right after the other, so a machine that slows during the
    measurement slows both reads of every pair but the one it falls in."""
    small(), big()  # the first read of a version answers it
    pairs = [(_us(small), _us(big)) for _ in range(_ROUNDS)]
    return (
        statistics.median(s for s, _ in pairs),
        statistics.median(b for _, b in pairs),
        statistics.median(b / s for s, b in pairs),
    )


class _Machine:
    """A clock for ``time.perf_counter`` on a machine that slows once, for good, after ``slows_at``
    reads: another test worker starting, a shared host's CPU taken."""

    def __init__(self, slows_at: int, slowdown: float) -> None:
        self._now = 0.0
        self._reads = 0
        self._slows_at = slows_at
        self._slowdown = slowdown

    def read(self, work: float):
        def run() -> None:
            self._reads += 1
            self._now += work * (self._slowdown if self._reads > self._slows_at else 1.0)

        return run

    def perf_counter(self) -> float:
        return self._now


@pytest.mark.parametrize("work", [1.0, 3.0])
def test_a_machine_that_slows_meanwhile_does_not_change_the_comparison(monkeypatch, work):
    """Two reads of the same work compare as the same, and one of three times the work as three
    times, whenever in the measurement the machine slows. 2.33 is the slowdown of run 49139687756:
    both reads make the same calls, and it reported 12.7 us against 29.6 us."""
    for slows_at in range(2 * _ROUNDS + 3):
        machine = _Machine(slows_at, 2.33)
        monkeypatch.setattr(time, "perf_counter", machine.perf_counter)
        ratio = _ratio(machine.read(1.0), machine.read(work))[-1]
        assert ratio == pytest.approx(work), f"the machine slowed after {slows_at} reads"


# ── Load window (REQ-2066) ──────────────────────────────────────────────────────────────────────


def _view(i: int, window: str | None = "02:00-04:00") -> dict:
    return {
        "id": i,
        "schema_name": "sales",
        "table_name": f"view_daily_{i}",
        "view_sql": "SELECT 1",
        "off_peak_window": window,
        "off_peak_tz": "UTC",
    }


def _model(n: int, *views: dict, stored: set[str] | None = None) -> SimpleNamespace:
    rows = [{"id": 10_000 + i, "schema_name": "sales", "table_name": f"t{i}"} for i in range(n)]
    rows.extend(views)
    names = (
        {f"view-{v['schema_name']}.{v['table_name']}" for v in views} if stored is None else stored
    )
    registry = {name: object() for name in names}
    return SimpleNamespace(
        tables=rows,
        view_sql_map={f"sales.{v['table_name']}": "SELECT 1" for v in views},
        mv_registry=SimpleNamespace(get=lambda key: registry.get(key)),
        registry=registry,
    )


@pytest.fixture
def at(monkeypatch):
    def _set(hour: int) -> None:
        stamp = datetime(2026, 12, 11, hour, tzinfo=timezone.utc).timestamp()
        monkeypatch.setattr(lw.time, "time", lambda: stamp)

    return _set


def test_a_users_read_judges_the_load_window_once_per_model_version(at):
    at(3)  # inside 02:00-04:00: the windowed view is open, so the whole check runs and answers
    view = _view(1)
    small, big = _model(1, view), _model(_BIG, view)
    sql = 'SELECT * FROM "sales"."t0"'
    mvs = [SimpleNamespace(id="view-sales.view_daily_1"), SimpleNamespace(id="view-other")]

    def check(state):
        def run():
            lw.refuse_named_outside_window(state, sql)
            lw.readable_now(mvs, state)

        return run

    with audit_identity_scope("ada", "http"):
        small_us, big_us, ratio = _ratio(check(small), check(big))
    print(f"load window: {small_us:.1f} us at 1 table, {big_us:.1f} us at {_BIG}")
    assert ratio <= _RATIO_BUDGET, (
        f"the load-window check costs {big_us:.1f} us per read against {_BIG} tables and "
        f"{small_us:.1f} us against 1: it is judged per read, not per model version"
    )


def test_a_window_change_is_refused_at_once(at):
    at(5)  # outside 02:00-04:00
    sql = 'SELECT * FROM "sales"."view_daily_1"'
    state = _model(50, _view(1, window=None))
    with audit_identity_scope("ada", "http"):
        lw.refuse_named_outside_window(state, sql)  # no window: answered
        # The model changes: the view now has a window, closed now. The next read is refused.
        state.tables = [*state.tables[:-1], _view(1)]
        with pytest.raises(lw.ViewOutsideLoadWindow):
            lw.refuse_named_outside_window(state, sql)
        assert lw.readable_now([SimpleNamespace(id="view-sales.view_daily_1")], state) == []
        # And back: the window removed, the next read is answered.
        state.tables = [*state.tables[:-1], _view(1, window=None)]
        lw.refuse_named_outside_window(state, sql)


def test_a_view_stored_after_the_model_loaded_is_refused_at_once(at):
    """Whether a windowed view is stored changes without the model: it is asked on every read."""
    at(5)
    sql = 'SELECT * FROM "sales"."view_daily_1"'
    state = _model(50, _view(1), stored=set())
    with audit_identity_scope("ada", "http"):
        lw.refuse_named_outside_window(state, sql)  # not stored: read through its SQL
        state.registry["view-sales.view_daily_1"] = object()
        with pytest.raises(lw.ViewOutsideLoadWindow):
            lw.refuse_named_outside_window(state, sql)
        del state.registry["view-sales.view_daily_1"]
        lw.refuse_named_outside_window(state, sql)


# ── Residency (REQ-1661) ────────────────────────────────────────────────────────────────────────


def _source(sid: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=sid,
        type=SimpleNamespace(value="postgresql"),
        change_signal="ttl",
        cache_ttl=300,
        freshness_gate=False,
        replicate=None,
        load_protected=False,
        region=None,
    )


def _table(i: int, sid: str, source_id: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=i,
        source_id=source_id or sid,
        schema_name="public",
        table_name=f"trips_{i}",
        row_materialize=False,
        read_wait=None,
        freshness_gate=None,
        probe_type=None,
        columns=[],
        cache_ttl=300,
        role_ttl={},
        change_signal=None,
        replicate=None,
        load_protected=None,
        region=None,
    )


class _Backend:
    dialect = "postgres"

    def __init__(self) -> None:
        self.asked = 0

    def pending_lands(self, sources, **_kw):
        self.asked += 1
        return []


def _registry_state(n: int) -> SimpleNamespace:
    """A model of ``n`` tables of one PostgreSQL source the engine reads in place, as the
    registry caches hold it: the same list objects until the model changes."""
    engine = SimpleNamespace(
        engine=SimpleNamespace(
            backend=_Backend(),
            name="duckdb",
            native_store="duckdb",
            connectors={
                "postgresql": SimpleNamespace(
                    reads_in_place=True, reach_modes=frozenset({Mechanism.ATTACH_R})
                )
            },
            replica_store_backend=lambda: "duckdb",
        )
    )
    return SimpleNamespace(
        federation_engine=engine,
        config=SimpleNamespace(),
        model_db=object(),
        tenant_db=object(),
        replica_routes=ReplicaRoutes(),
        mv_registry=SimpleNamespace(get=lambda key: None),
        registered_sources=[_source("pg")],
        registered_tables=[_table(i, "pg") for i in range(1, n + 1)],
    )


@pytest.fixture
def registry(monkeypatch):
    """The registry as its caches serve it (registry_view): one list per model version."""

    async def _sources(state, conn=None):
        return state.registered_sources

    async def _tables(state, conn=None, *, catalog=False):
        return state.registered_tables

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _sources)
    monkeypatch.setattr("provisa.federation.registry_view.registered_tables", _tables)


def _resident(state, table_ids=(1,)) -> Residency:
    return asyncio.run(ensure_resident(state, {"pg"}, reader_role="analyst", table_ids=table_ids))


def test_a_live_read_is_judged_once_per_registry_version(registry):
    small, big = _registry_state(1), _registry_state(_BIG)
    loop = asyncio.new_event_loop()
    try:

        def check(state):
            def run():
                loop.run_until_complete(
                    ensure_resident(state, {"pg"}, reader_role="analyst", table_ids=(1,))
                )

            return run

        small_us, big_us, ratio = _ratio(check(small), check(big))
    finally:
        loop.close()
    print(f"residency: {small_us:.1f} us at 1 table, {big_us:.1f} us at {_BIG}")
    assert ratio <= _RATIO_BUDGET, (
        f"ensure_resident costs {big_us:.1f} us per read against {_BIG} tables and "
        f"{small_us:.1f} us against 1: a live read is judged per read, not per registry version"
    )


def test_a_floor_set_after_a_live_read_is_judged_by_the_next_read(registry):
    state = _registry_state(3)
    backend = state.federation_engine.engine.backend
    assert _resident(state) == Residency()
    assert _resident(state) == Residency()
    assert backend.asked == 0  # read live in place: the plan is never asked
    # The operator floors the table onto its replica: the routes are replaced, and the next read
    # asks the residency plan about it.
    state.replica_routes = ReplicaRoutes(floored={1: ("pg", "replicate")})
    _resident(state)
    assert backend.asked == 1


def test_a_new_registry_version_is_judged_by_the_next_read(registry):
    state = _registry_state(3)
    backend = state.federation_engine.engine.backend
    assert _resident(state) == Residency()
    # The model changes: the source's type is now one the engine cannot read in place.
    moved = _source("pg")
    moved.type = SimpleNamespace(value="sqlite")
    state.registered_sources = [moved]
    _resident(state)
    assert backend.asked == 1


def test_a_read_of_a_view_is_judged_on_every_read(registry, monkeypatch):
    """Where a view is read from is the view registry's answer, which changes without the model."""
    from provisa.core.models import DERIVED_SOURCE_ID

    state = _registry_state(3)
    state.registered_tables = [*state.registered_tables, _table(99, "pg", DERIVED_SOURCE_ID)]
    asked: list[str] = []
    state.mv_registry = SimpleNamespace(get=lambda key: asked.append(key))
    for _ in range(3):
        _resident(state, table_ids=(1, 99))
    assert len(asked) == 3


# ── Engine wake (REQ-1448) ──────────────────────────────────────────────────────────────────────

# With no cluster settings, asking whether an engine can be provisioned may cost at most this
# many environment reads: it is asked on every read's wake, several times per read.
_ENV_READ_BUDGET = 7.0


def test_a_deployment_that_cannot_provision_answers_the_wake_cheaply(monkeypatch):
    for name in (*k8s_provisioner._PROVISIONER_ENV.values(), "PROVISA_SANDBOX_TIER"):
        monkeypatch.delenv(name, raising=False)
    assert k8s_provisioner.provisioning_available() is False
    read_us = _median_us(lambda: [os.environ.get("PROVISA_SANDBOX_TIER") for _ in range(100)])
    ask_us = _median_us(lambda: [k8s_provisioner.provisioning_available() for _ in range(100)])
    print(f"provisioning_available: {ask_us / 100:.2f} us; one env read {read_us / 100:.2f} us")
    assert ask_us <= read_us * _ENV_READ_BUDGET, (
        f"provisioning_available costs {ask_us / read_us:.1f} environment reads with no cluster "
        "settings"
    )


def test_provisioning_is_available_exactly_when_every_setting_is_set(monkeypatch):
    names = list(k8s_provisioner._PROVISIONER_ENV.values())
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "false")
    for name in names:
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("PROVISA_ENGINE_CLUSTER_MODE", "standard")
    assert k8s_provisioner.provisioning_available() is True
    monkeypatch.setenv("PROVISA_ENGINE_CLUSTER_MODE", "neither")
    assert k8s_provisioner.provisioning_available() is False
    monkeypatch.setenv("PROVISA_ENGINE_CLUSTER_MODE", "autopilot")
    for name in names:
        monkeypatch.delenv(name)
        assert k8s_provisioner.provisioning_available() is False
        monkeypatch.setenv(name, "x")
    assert k8s_provisioner.provisioning_available() is True
