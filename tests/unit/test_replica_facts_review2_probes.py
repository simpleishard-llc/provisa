# Copyright (c) 2026 Kenneth Stott
# Canary: 12a57355-03ec-489d-b7fd-d1b5297678cb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Probes of the second review of the replica facts (REQ-2404). Each test pins one interleaving of
a read, another read and the background reader, and states the answer the read gave before the
facts answered it."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses

import pytest
from sqlalchemy.exc import ProgrammingError

from provisa._encoders import freshness
from provisa.core.request_context import current_org, reset_current_org, set_current_org
from provisa.federation import replica_state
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
    plane,
    wiring,
)

pytestmark = pytest.mark.unit


async def _residency_of(state):
    from tests.unit.test_query_residency import _residency

    return await _residency(state, {"pets-db"})


@pytest.mark.asyncio
async def test_probe2_a_warned_grant_lands_on_the_retry_another_read_published(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
):
    """N1. Read A finds the refresh FAILED and answers from the old copy with its warning; it
    grants the permission after it has left the replica's lock. Before the grant lands, read B
    (or the reader) publishes the record with the retry requested. The grant attaches to B's
    entry, and the reader extends it on every pass while the retry stays requested: a busy,
    live-attached table is served old with a warning, where main reads it live."""
    monkeypatch.setattr(
        "provisa.federation.replica_routing.live_while_building", lambda source, table, engine: True
    )
    wiring.hold = True  # the retry stays requested
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _expired(plane, pets)
    await _failed_rebuild(plane, pets)
    view = view_for(state)
    real_grant = view.grant_old_on
    granted: list[object] = []

    def racing(org_id, key, record, *, warn, now):
        granted.append(record)
        if record is not None and record.build_state == replica_state.FAILED:
            # Read B publishes the retry, last_error kept until a build completes.
            retried = dataclasses.replace(record, build_state=replica_state.REQUESTED)
            view.read(org_id, key, retried, by_read=False)
        real_grant(org_id, key, record, warn=warn, now=now)

    view.grant_old_on = racing  # type: ignore[method-assign]
    first = await _residency_of(state)
    view.grant_old_on = real_grant  # type: ignore[method-assign]
    # The race was run: read A's grant, on the FAILED record it judged, came after B's publish.
    assert [r.build_state for r in granted] == [replica_state.FAILED]
    assert first.past_freshness  # FAILED: the old copy with its warning, on main and branch
    async with plane.acquire() as conn:
        assert await replica_state.request_build(conn, _key(pets), replica_state.REASON_OPERATOR)
    # Three reader passes, 0.45 s in all: well past the OLD_S the grant gave.
    for _ in range(3):
        await asyncio.sleep(0.15)
        await view.reread(state, everything=False)
    from_facts = await _residency_of(state)
    view.forget(current_org.get(None))  # Python decides, as on main
    by_python = await _residency_of(state)
    assert _key(pets) not in by_python.replicas_read  # main: read live while the retry runs
    assert from_facts.replicas_read.keys() == by_python.replicas_read.keys()
    assert from_facts.past_freshness == by_python.past_freshness


def test_probe2_an_unwarned_grant_lands_on_a_failed_copy_written_in_place():
    """N1. Read A finds the refresh requested and answers from the copy while it runs; before
    its grant lands, another read publishes the record of that build, failed after writing part
    of the copy in place. Main never serves that copy (ReplicaBuildFailed); the facts serve it,
    with no warning."""
    view = ReplicaStateView()
    key = ("src", "public", "t")
    requested = _landed(key, age=600.0, state=replica_state.REQUESTED)
    view.read(ORG, key, requested)  # read A's publish, under the lock
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    mixed = dataclasses.replace(failed, build_progress={"first": False, "wrote": True})
    assert mixed.written_in_place
    view.read(ORG, key, mixed, by_read=False)  # another read's publish lands first
    view.grant_old_on(ORG, key, requested, warn=False, now=NOW)  # read A's grant, after the lock
    verdict, _held = view.judge(
        ORG, key, freshness.Rule.timed(60.0), protected=False, store=STORE, now=NOW
    )
    assert verdict == freshness.PYTHON


class _Plane:
    @contextlib.asynccontextmanager
    async def _conn(self):
        yield object()

    def acquire(self):
        return self._conn()


@pytest.mark.asyncio
async def test_probe2_one_org_environment_failing_starves_the_others(monkeypatch):
    """N2. A pass in which one org environment's re-read raises anything other than a gone
    runtime or an unreachable control plane ends there: every org environment after it is
    re-read by no pass while the error lasts."""
    monkeypatch.setattr("provisa.federation.replica_builds.store_identity", lambda state: STORE)
    state = type("S", (), {"tenant_db": _Plane()})()
    view = view_for(state)
    key = ("src", "public", "t")
    for org in ("org-broken", "org-fine"):
        token = set_current_org(org)
        try:
            view.read(org, key, _landed(key, age=1.0))
        finally:
            reset_current_org(token)
    read_for: list[str | None] = []

    async def read_many(conn, keys):
        org = current_org.get(None)
        if org == "org-broken":
            raise ProgrammingError("SELECT", {}, Exception('relation "replica_state" missing'))
        read_for.append(org)
        return {}

    monkeypatch.setattr(replica_state, "read_many", read_many)
    with contextlib.suppress(ProgrammingError):
        await view.reread(state, everything=True)
    assert read_for == ["org-fine"]


@pytest.mark.asyncio
async def test_probe2_an_unlocked_publish_between_the_readers_check_and_its_own(monkeypatch):
    """N3. A waiting read publishes what it reads without the replica's lock
    (query_residency.py:1312). Landing after the reader checked the entry is still the one it
    listed, and before the reader publishes, the newer record is replaced by the reader's
    older one."""
    monkeypatch.setattr("provisa.federation.replica_builds.store_identity", lambda state: STORE)
    state = type("S", (), {"tenant_db": _Plane()})()
    view = view_for(state)
    key = ("src", "public", "t")
    older = _landed(key, age=600.0, state=replica_state.REQUESTED)
    newer = _landed(key, age=0.0)
    view.read(None, key, older)

    async def read_many(conn, keys):
        return {key: older}

    monkeypatch.setattr(replica_state, "read_many", read_many)
    real_read = view.read

    def racing(org_id, k, record, **kw):
        if kw.get("by_read") is False:
            real_read(org_id, k, newer)  # the waiting read's publish lands here
        real_read(org_id, k, record, **kw)

    view.read = racing  # type: ignore[method-assign]
    await view.reread(state, everything=True)
    view.read = real_read  # type: ignore[method-assign]
    _known, record = view.known(None, key)
    assert record is newer
