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
import time
import types

import pytest

from provisa._encoders import freshness
from provisa.core.request_context import current_org
from provisa.federation import replica_state, replica_state_view
from provisa.federation.replica_state import RetryPolicy
from provisa.federation.replica_state_view import view_for
from tests.unit.test_query_residency import (
    STORE,
    _Backend,
    _built,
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
    _tolerant,
    plane,
    wiring,
)

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_probe3_a_refresh_that_completes_as_an_old_copy_is_read_is_not_asked_for_again(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
):
    """N1, through the read path. A read is answered from the old copy, and is owed its refresh;
    before the background reader's pass another node's build completes, and another read publishes
    it. The pass goes by the record as it is then: nothing is asked for."""
    asked: list[object] = []
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _expired(plane, pets)
    view, org = view_for(state), current_org.get(None)
    view.kept = True
    old = await _residency(state, {"pets-db"})
    await _built(plane, pets)  # another node
    async with plane.acquire() as conn:
        view.read(org, _key(pets), await replica_state.read(conn, _key(pets)))
    monkeypatch.setattr(replica_state, "request_refreshes", lambda *a, **kw: asked.append(a))
    await view.reread(state, everything=False)
    assert asked == [] and wiring.kicks == 0
    new = await _residency(state, {"pets-db"})
    assert new.replicas_read[_key(pets)] > old.replicas_read[_key(pets)]


def test_probe3_with_a_coarse_monotonic_clock_a_publish_replaces_no_other_entry(monkeypatch):
    """N1 on a clock of 15.6 ms ticks (``time.monotonic`` is GetTickCount64 on Windows under
    Python 3.12, which pyproject pins). Two publishes within one tick carry the same ``read_at``;
    the crate tells them apart by their number, so the reader's compare-and-set (N3) does not put
    the failed build it listed, and its warning, in place of the completed one a read published."""
    tick = time.monotonic()
    clock = types.SimpleNamespace(time=time.time, monotonic=lambda: tick)
    monkeypatch.setattr(replica_state_view, "time", clock)
    key = ("src", "public", "t")
    view = _tolerant(key)
    rule = freshness.Rule.timed(60.0)
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    view.read(ORG, key, failed)
    listed = view.facts(ORG).known(key)[2]
    view.read(ORG, key, _landed(key, age=600.0))
    view.read(ORG, key, failed, by_read=False, if_seq=listed)
    _known, held = view.known(ORG, key)
    assert held.build_state == replica_state.IDLE
    verdict, _record = view.judge(ORG, key, rule, protected=False, store=STORE, now=NOW)
    assert verdict == freshness.OLD


@pytest.mark.asyncio
async def test_probe3_the_retry_is_asked_for_when_its_wait_is_over(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
):
    """Read A finds the refresh FAILED in its retry wait and answers from the old copy with its
    warning. The wait then passes: the reads after it are answered so too, and the background
    reader asks for the retry, though no runner with room claims the failed row itself (the runner
    here, like a saturated one, takes nothing)."""
    monkeypatch.setattr(replica_state, "retry_policy", lambda: RetryPolicy(0.5, 0.5))
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _expired(plane, pets)
    await _failed_rebuild(plane, pets)
    view = view_for(state)
    view.kept = True
    first = await _residency(state, {"pets-db"})
    assert first.past_freshness and view.facts(current_org.get(None)).old(_key(pets)) is True
    for _ in range(8):  # 0.8 s: past the 0.5 s retry wait
        await asyncio.sleep(0.1)
        await view.reread(state, everything=True)  # the pass that sees to failed refreshes
        assert (await _residency(state, {"pets-db"})).past_freshness == first.past_freshness
    _known, record = view.known(current_org.get(None), _key(pets))
    assert record.build_state == replica_state.REQUESTED and wiring.kicks == 1
    view.kept = False
    view.forget(current_org.get(None))
    by_python = await _residency(state, {"pets-db"})
    assert by_python.past_freshness == first.past_freshness
