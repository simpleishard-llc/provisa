# Copyright (c) 2026 Kenneth Stott
# Canary: 12a57355-03ec-489d-b7fd-d1b5297678cb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Regression tests from the review of the replica facts (REQ-2404). Each test states what the
read did before the facts answered it: the facts must give the same answer, and the background
reader must outlive an org environment whose runtime is gone."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time

import pytest

from provisa._encoders import freshness
from provisa.core.request_context import (
    current_org,
    reset_current_env,
    reset_current_org,
    set_current_env,
    set_current_org,
)
from provisa.core.runtime_gone import RuntimeNotBuilt
from provisa.federation import replica_state, replica_state_view
from provisa.federation.query_residency import replica_rule
from provisa.federation.replica_state_view import ReplicaStateView, view_for
from tests.unit.test_query_residency import (
    STORE,
    _Backend,
    _failed_rebuild,
    _key,
    _source,
    _state,
    _table,
)
from tests.unit.test_replica_facts import (  # noqa: F401 — fixtures
    NOW,
    ORG,
    _expired,
    _landed,
    _old_rule,
    _tolerant,
    plane,
    wiring,
)

pytestmark = pytest.mark.unit


def test_probe_fits_published_before_convergence_marks_the_copy_unfitting():
    """F1. Convergence (another thread) marks the copy as not answering the model between the
    moment ``read`` computes ``fits`` and the moment it publishes. Main judged ``serves`` at each
    read, so the copy is not fresh; the facts must not say FRESH."""
    view = ReplicaStateView()
    key = ("src", "public", "t")
    record = _landed(key, age=1.0, definition="d1")
    real_serves = view.serves

    def racing(org_id, k, rec):
        answer = real_serves(org_id, k, rec)
        view.await_definition(org_id, k, "d2")  # convergence lands here
        return answer

    view.serves = racing  # type: ignore[method-assign]
    view.read(ORG, key, record)
    view.serves = real_serves  # type: ignore[method-assign]
    source = _source("src")
    table = _table("src", "t", cache_ttl=60)
    rule = replica_rule(source, table, None)
    verdict, _held = view.judge(ORG, key, rule, protected=False, store=STORE, now=NOW)
    main_fresh = _old_rule(
        source,
        table,
        record,
        store=STORE,
        serves=view.serves(ORG, key, record),
        protected=False,
        role=None,
        now=NOW,
    )
    assert main_fresh is False
    assert verdict != freshness.FRESH


@pytest.mark.asyncio
async def test_probe_reader_pass_survives_a_dropped_runtime(monkeypatch):
    """F2. An org environment whose runtime was dropped (engine wake, environment change, org
    deletion) while its replicas were read in the last minute. The sibling keepers survive a
    failed pass; the reader's pass must not raise."""

    class _Gone:
        def acquire(self):
            raise RuntimeNotBuilt("org-gone", "staging", "dropped")

    monkeypatch.setattr("provisa.federation.replica_builds.store_identity", lambda state: STORE)
    state = type("S", (), {"tenant_db": _Gone()})()
    view = view_for(state)
    key = ("src", "public", "t")
    tokens = set_current_org("org-gone"), set_current_env("staging")
    try:
        view.read("org-gone", key, _landed(key, age=1.0))
    finally:
        reset_current_env(tokens[1])
        reset_current_org(tokens[0])
    await view.reread(state, everything=True)


@pytest.mark.asyncio
async def test_probe_reader_task_keeps_running_after_a_dropped_runtime(monkeypatch):
    """F2. The long-lived reader is still running after one org environment's runtime is gone:
    every other org environment in the worker depends on it."""

    class _Gone:
        def acquire(self):
            raise RuntimeNotBuilt("org-gone", "staging", "dropped")

    monkeypatch.setattr("provisa.federation.replica_builds.store_identity", lambda state: STORE)
    monkeypatch.setattr(replica_state_view, "TICK_S", 0.01)
    monkeypatch.setattr(replica_state_view, "EVERY_TICKS", 1)
    state = type("S", (), {"tenant_db": _Gone()})()
    view = view_for(state)
    key = ("src", "public", "t")
    tokens = set_current_org("org-gone"), set_current_env("staging")
    try:
        view.read("org-gone", key, _landed(key, age=1.0))
    finally:
        reset_current_env(tokens[1])
        reset_current_org(tokens[0])
    reader = asyncio.get_running_loop().create_task(replica_state_view.keep(state))
    try:
        await asyncio.sleep(0.2)
        assert not reader.done(), reader.exception() if reader.done() else None
    finally:
        reader.cancel()


@pytest.mark.asyncio
async def test_probe_live_while_building_table_after_a_failed_refresh(wiring, plane, monkeypatch):  # noqa: F811
    """F3. A busy (promoted, live-attached) table whose refresh failed: answered from the old
    copy with a warning while FAILED, and still once its retry is requested (last_error kept until a
    build completes): its statement is addressed to that copy (REQ-2404, amended 2026-12-24). The
    facts must give the answer Python gives."""
    monkeypatch.setattr(
        "provisa.federation.replica_routing.live_while_building", lambda source, table, engine: True
    )
    wiring.hold = True  # the retry stays requested
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _expired(plane, pets)
    await _failed_rebuild(plane, pets)
    view = view_for(state)
    view.kept = True
    first = await _residency_of(state)
    assert first.past_freshness  # FAILED: the old copy with its warning
    async with plane.acquire() as conn:
        assert await replica_state.request_build(conn, _key(pets), replica_state.REASON_OPERATOR)
    await view.reread(state, everything=False)  # the background reader's pass
    from_facts = await _residency_of(state)
    view.kept = False
    view.forget(current_org.get(None))  # Python decides
    by_python = await _residency_of(state)
    assert _key(pets) in by_python.replicas_read
    assert from_facts.replicas_read.keys() == by_python.replicas_read.keys()
    assert from_facts.past_freshness == by_python.past_freshness


async def _residency_of(state):
    from tests.unit.test_query_residency import _residency

    return await _residency(state, {"pets-db"})


class _Plane:
    """A control plane whose connections the test's ``read_many`` answers; counts its acquires."""

    def __init__(self) -> None:
        self.acquires = 0

    @contextlib.asynccontextmanager
    async def _conn(self):
        yield object()

    def acquire(self):
        self.acquires += 1
        return self._conn()


class _DownPlane(_Plane):
    def acquire(self):
        self.acquires += 1
        raise ConnectionRefusedError("control plane down")


def _reader_state(cp: _Plane, monkeypatch):
    monkeypatch.setattr("provisa.federation.replica_builds.store_identity", lambda state: STORE)
    return type("S", (), {"tenant_db": cp})()


def test_a_permission_does_not_lapse_with_the_age_of_its_record():
    """L2, as amended 2026-12-24 (REQ-2404): a read answered from the old copy is owed its refresh,
    which the background reader asks for, so the permission has no end to reckon: it stands however
    long ago the record was read, and each read under it is remembered."""
    key = ("src", "public", "t")
    view = _tolerant(key)
    rule = freshness.Rule.timed(60.0)
    taken = time.monotonic() - 3600.0
    requested = _landed(key, age=600.0, state=replica_state.REQUESTED)
    view.read(ORG, key, requested, read_at=taken)
    for now in (NOW, NOW + 0.1, NOW + 3600.0):
        assert view.judge(ORG, key, rule, protected=False, store=STORE, now=now)[0] == freshness.OLD
        assert view.facts(ORG).take_past() == [(list(key), rule)]


@pytest.mark.asyncio
async def test_the_reader_leaves_an_entry_a_read_published_after_it_listed_it(monkeypatch):
    """L1. A read publishes a newer record while the reader's statement runs: the reader's older
    record does not replace it."""
    cp = _Plane()
    state = _reader_state(cp, monkeypatch)
    key = ("src", "public", "t")
    view = _tolerant(key, org=None)
    older = _landed(key, age=600.0, state=replica_state.REQUESTED)
    newer = _landed(key, age=0.0)
    view.read(None, key, older)
    rule = freshness.Rule.timed(60.0)
    table = view.facts(None)
    assert table.judge(key, rule, protected=False, store=STORE, now=NOW)[0] == freshness.OLD

    async def read_many(conn, keys):
        view.read(None, key, newer)  # a request's re-read lands while the reader's runs
        return {key: older}

    monkeypatch.setattr(replica_state, "read_many", read_many)
    await view.reread(state, everything=False)
    known, record = view.known(None, key)
    assert known and record is newer
    assert table.judge(key, rule, protected=False, store=STORE, now=NOW)[0] == freshness.FRESH


@pytest.mark.asyncio
async def test_the_reader_bounds_each_statement_and_drops_an_idle_org_environment(monkeypatch):
    """L4. However many replicas were read, one statement names at most READ_BATCH of them; an
    org environment none of whose replicas was read in RECENT_S is dropped."""
    cp = _Plane()
    state = _reader_state(cp, monkeypatch)
    view = view_for(state)
    keys = [("src", "public", f"t{i}") for i in range(2 * replica_state_view.READ_BATCH + 50)]
    for key in keys:
        view.read(None, key, _landed(key, age=1.0))
    asked: list[int] = []

    async def read_many(conn, batch):
        asked.append(len(batch))
        return {}

    monkeypatch.setattr(replica_state, "read_many", read_many)
    await view.reread(state, everything=True)
    assert sum(asked) == len(keys)
    assert max(asked) <= replica_state_view.READ_BATCH
    assert view.scopes()
    monkeypatch.setattr(replica_state_view, "RECENT_S", -1.0)  # nothing read since
    await view.reread(state, everything=True)
    assert view.scopes() == []


@pytest.mark.asyncio
async def test_with_the_control_plane_down_the_reader_backs_off_and_says_so_once(
    monkeypatch, caplog
):
    """L3. An unreachable control plane is said once per outage, not every pass, and is not
    asked again every tick; when it answers again, that is said too."""
    cp = _DownPlane()
    state = _reader_state(cp, monkeypatch)
    view = view_for(state)
    key = ("src", "public", "t")
    view.read(None, key, _landed(key, age=1.0))
    caplog.set_level(logging.INFO, logger=replica_state_view.__name__)
    for _ in range(5):
        await view.reread(state, everything=True)
    assert cp.acquires == 1  # the next try waits DOWN_FIRST_S
    unreachable = [r for r in caplog.records if "unreachable" in r.getMessage()]
    assert len(unreachable) == 1
    monkeypatch.setattr(replica_state_view, "DOWN_FIRST_S", 0.0)
    view._down.clear()
    for _ in range(3):
        await view.reread(state, everything=True)
    assert len([r for r in caplog.records if "unreachable" in r.getMessage()]) == 2
    state.tenant_db = _Plane()

    async def read_many(conn, keys):
        return {}

    monkeypatch.setattr(replica_state, "read_many", read_many)
    view._down[(None, None)] = (0.0, 0.0)  # the wait is over
    await view.reread(state, everything=True)
    assert any("answers" in r.getMessage() for r in caplog.records)
