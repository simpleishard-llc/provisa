# Copyright (c) 2026 Kenneth Stott
# Canary: 46942c82-cc59-4a21-b4e1-15ac40a8874c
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
from provisa.federation.replica_state_view import view_for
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
    NO_ROWS,
    NOW,
    ORG,
    _expired,
    _landed,
    _tolerant,
    plane,
    wiring,
)

pytestmark = pytest.mark.unit


async def _residency_of(state):
    from tests.unit.test_query_residency import _residency

    return await _residency(state, {"pets-db"})


@pytest.mark.asyncio
async def test_probe2_the_retry_another_read_published_keeps_the_warning(
    wiring,  # noqa: F811
    plane,  # noqa: F811
    monkeypatch,
):
    """N1. Read A finds the refresh FAILED and answers from the old copy with its warning; read B
    publishes the record with the retry requested. A permission comes with each record, so none of
    A's is left on B's: the old copy goes on being served with its warning because B's record
    allows it, as Python answers by it (REQ-2404, amended 2026-12-24)."""
    monkeypatch.setattr(
        "provisa.federation.replica_routing.live_while_building", lambda source, table, engine: True
    )
    wiring.hold = True  # the retry stays requested
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _expired(plane, pets)
    await _failed_rebuild(plane, pets)
    view, org = view_for(state), current_org.get(None)
    view.kept = True
    first = await _residency_of(state)
    _known, failed = view.known(org, _key(pets))
    assert failed.build_state == replica_state.FAILED and first.past_freshness
    async with plane.acquire() as conn:
        assert await replica_state.request_build(conn, _key(pets), replica_state.REASON_OPERATOR)
    retried = dataclasses.replace(failed, build_state=replica_state.REQUESTED)
    view.read(org, _key(pets), retried, by_read=False)
    for _ in range(3):
        await asyncio.sleep(0.15)
        await view.reread(state, everything=False)
    from_facts = await _residency_of(state)
    view.kept = False
    view.forget(org)  # Python decides
    by_python = await _residency_of(state)
    assert _key(pets) in by_python.replicas_read
    assert from_facts.replicas_read == by_python.replicas_read
    assert from_facts.past_freshness == by_python.past_freshness == first.past_freshness


def test_probe2_a_failed_copy_written_in_place_is_never_served():
    """N1. Read A is answered from the copy while its refresh is requested; another read then
    publishes the record of that build, failed after writing part of the copy in place. Such a
    copy is never served (ReplicaBuildFailed): the permission of A's record is gone with it."""
    key = ("src", "public", "t")
    view = _tolerant(key)
    rule = freshness.Rule.timed(60.0)

    def verdict() -> int:
        return view.judge(ORG, key, rule, protected=False, store=STORE, now=NOW)[0]

    view.read(ORG, key, _landed(key, age=600.0, state=replica_state.REQUESTED))
    assert verdict() == freshness.OLD
    failed = _landed(key, age=600.0, state=replica_state.FAILED)
    mixed = dataclasses.replace(failed, build_progress={"first": False, "wrote": True})
    assert mixed.written_in_place
    view.read(ORG, key, mixed, by_read=False)
    assert verdict() == freshness.PYTHON


class _Plane:
    @contextlib.asynccontextmanager
    async def _conn(self):
        yield NO_ROWS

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
