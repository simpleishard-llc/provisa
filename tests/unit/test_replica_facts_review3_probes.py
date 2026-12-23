# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b1d2e-8a47-4c19-b5e0-7d92c4a1e3f8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Probes of the third review of the replica facts (REQ-2404). Each test pins one interleaving or
one clock, and states the answer the read gave before the facts answered it."""

from __future__ import annotations

import asyncio
import dataclasses
import time
import types

import pytest

from provisa._encoders import freshness
from provisa.core.request_context import current_org
from provisa.federation import replica_state, replica_state_view
from provisa.federation.replica_state import RetryPolicy
from provisa.federation.replica_state_view import ReplicaStateView, view_for
from tests.unit.test_query_residency import (
    STORE,
    _Backend,
    _failed_rebuild,
    _key,
    _residency,
    _source,
    _state,
    _table,
)
from tests.unit.test_replica_facts import (  # noqa: F401 — fixtures
    NOW,
    ORG,
    _expired,
    _landed,
    plane,
    wiring,
)

pytestmark = pytest.mark.unit

_real_grant = ReplicaStateView._grant


def _racing_grant(view: ReplicaStateView, org_of):
    """``ReplicaStateView._grant`` with read B's publish of the retry landing after the Python
    identity check of ``grant_old_on`` passed and before the crate's grant: the one window the
    crate's compare of ``read_at`` alone closes."""

    def racing(table, key, held, *, warn, now):
        record = held[0]
        if record is not None and record.build_state == replica_state.FAILED:
            retried = dataclasses.replace(record, build_state=replica_state.REQUESTED)
            view.read(org_of(), key, retried)
        _real_grant(table, key, held, warn=warn, now=now)

    return staticmethod(racing)


@pytest.mark.asyncio
async def test_probe3_a_publish_inside_the_grant_gets_no_permission(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
):
    """N1, through the read path. Read A judged FAILED and answers from the old copy with its
    warning. After ``grant_old_on`` found A's record held, and before the crate grants, read B
    publishes the retry. The crate refuses the grant, the reader has nothing to extend, and a
    busy table read live while it builds is read live, as Python reads it."""
    monkeypatch.setattr(
        "provisa.federation.replica_routing.live_while_building", lambda source, table, engine: True
    )
    wiring.hold = True  # the retry stays requested
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _expired(plane, pets)
    await _failed_rebuild(plane, pets)
    view = view_for(state)
    calls: list[int] = []
    racing = _racing_grant(view, lambda: current_org.get(None))

    def counted(table, key, held, *, warn, now):
        calls.append(1)
        racing.__func__(table, key, held, warn=warn, now=now)

    monkeypatch.setattr(ReplicaStateView, "_grant", staticmethod(counted))
    first = await _residency(state, {"pets-db"})
    monkeypatch.setattr(ReplicaStateView, "_grant", staticmethod(_real_grant))
    assert calls == [1]  # the race was run: the identity check passed, the crate was asked
    assert first.past_freshness
    assert view._table(current_org.get(None)).old(_key(pets)) is None
    async with plane.acquire() as conn:
        assert await replica_state.request_build(conn, _key(pets), replica_state.REASON_OPERATOR)
    for _ in range(3):
        await asyncio.sleep(0.15)
        await view.reread(state, everything=False)
    from_facts = await _residency(state, {"pets-db"})
    view.forget(current_org.get(None))
    by_python = await _residency(state, {"pets-db"})
    assert _key(pets) not in by_python.replicas_read
    assert from_facts.replicas_read.keys() == by_python.replicas_read.keys()
    assert from_facts.past_freshness == by_python.past_freshness


def test_probe3_with_a_coarse_monotonic_clock_a_grant_lands_on_another_entry(monkeypatch):
    """N1 on a clock of 15.6 ms ticks (``time.monotonic`` is GetTickCount64 on Windows under
    Python 3.12, which pyproject pins). Two publishes within one tick carry the same ``read_at``,
    and the crate takes them for one entry: read A's warned grant, given on FAILED, lands on read
    B's REQUESTED entry, and a busy table read live while it builds is served old with a
    warning until the permission lapses. The same equality lets the reader's compare-and-set
    (N3) replace a waiting read's newer entry."""
    tick = time.monotonic()
    clock = types.SimpleNamespace(time=time.time, monotonic=lambda: tick)
    monkeypatch.setattr(replica_state_view, "time", clock)
    view = ReplicaStateView()
    key = ("src", "public", "t")
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    view.read(ORG, key, failed)  # read A's publish, under the lock
    racing = _racing_grant(view, lambda: ORG).__func__
    monkeypatch.setattr(ReplicaStateView, "_grant", staticmethod(racing))
    view.grant_old_on(ORG, key, failed, warn=True, now=time.time())
    _known, held = view.known(ORG, key)
    assert held.build_state == replica_state.REQUESTED  # B's entry is the one held
    assert view._table(ORG).old(key) is None
    verdict, _record = view.judge(
        ORG, key, freshness.Rule.timed(60.0), protected=False, store=STORE, now=time.time()
    )
    assert verdict == freshness.PYTHON


@pytest.mark.asyncio
async def test_probe3_a_warned_permission_outlives_the_retry_wait(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
):
    """Read A finds the refresh FAILED in its retry wait and answers from the old copy with its
    warning; the permission is warned, given on FAILED. The wait then passes. Main's next read
    asks for the retry (``request_build`` with the policy) and, for a busy table read live while
    it builds, reads live. The facts keep the record FAILED in view: the reader finds the state
    unchanged and extends the permission every pass, so reads are served the old copy with the
    warning and none asks for the retry, until a runner with room claims the failed row itself
    (the runner here, like a saturated one, takes nothing)."""
    monkeypatch.setattr(
        "provisa.federation.replica_routing.live_while_building", lambda source, table, engine: True
    )
    monkeypatch.setattr(replica_state, "retry_policy", lambda: RetryPolicy(0.5, 0.5))
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _expired(plane, pets)
    await _failed_rebuild(plane, pets)
    view = view_for(state)
    first = await _residency(state, {"pets-db"})
    assert first.past_freshness  # in the retry wait: the old copy, warned, on main and branch
    old = view._table(current_org.get(None)).old(_key(pets))
    assert old is not None and old[1:] == (True, replica_state.FAILED)
    for _ in range(8):  # 0.8 s: past the 0.5 s retry wait
        await asyncio.sleep(0.1)
        await view.reread(state, everything=False)
    from_facts = await _residency(state, {"pets-db"})
    view.forget(current_org.get(None))
    by_python = await _residency(state, {"pets-db"})
    assert _key(pets) not in by_python.replicas_read  # main: the retry asked for, read live
    assert from_facts.replicas_read.keys() == by_python.replicas_read.keys()
    assert from_facts.past_freshness == by_python.past_freshness
