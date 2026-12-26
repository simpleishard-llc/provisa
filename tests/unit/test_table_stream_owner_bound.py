# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1e8d27-c4a3-4f96-a2d0-7e3f9c6b1a84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-812, REQ-2440: ``GET /data/subscribe/{table}`` is checked against its owner as the GraphQL
and Hasura streams are (``provisa.subscriptions.owner``): the owner losing the role it acts as
ends the stream with a last frame saying so, and its reads are made with the lists and attributes
the owner has at the last check -- for a table's change feed and for a live query alike."""

# Requirements: REQ-812, REQ-2440

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.auth.derived_roles import principal_session_vars
from provisa.auth.models import AuthIdentity, RoleAssignment
from provisa.core.request_context import (
    reset_current_org,
    reset_session_vars,
    set_current_org,
    set_session_vars,
)
from provisa.subscriptions import owner as owner_mod
from tests.role_state import RoleState
from tests.unit.test_subscription_owner_bound import _SIGNED_IN_BY

pytestmark = pytest.mark.unit

ORG = "acme"


class _Held:
    """The roles the control plane says the owner holds, changed by a test mid-run."""

    def __init__(self, *roles: str) -> None:
        self.roles = set(roles)

    async def __call__(self, state, identity, org_id):
        return [RoleAssignment(role_id=r, domain_id="*") for r in sorted(self.roles)]


class _Directory:
    """The provider of a sign-in whose groups and attributes a directory holds: asked again, it
    says the region the person has now."""

    rereads = False

    def __init__(self, region: str) -> None:
        self.region = region

    async def ask_again(self, identity: AuthIdentity) -> AuthIdentity:
        return replace(identity, raw_claims={"region": self.region})


class _Limiter:
    """The SSE slot limiter: records the slots given back."""

    def __init__(self) -> None:
        self.released: list[str] = []

    async def release(self, key: str) -> None:
        self.released.append(key)


class _Feed:
    """A change feed: each change the test puts, until the stream closes it."""

    def __init__(self) -> None:
        self.changes: asyncio.Queue = asyncio.Queue()
        self.opened = False
        self.closed = False

    async def watch(self, table):
        self.opened = True
        while True:
            yield await self.changes.get()

    async def close(self):
        self.closed = True


def _identity(directory: bool = False) -> AuthIdentity:
    identity = AuthIdentity(
        user_id="alice",
        email=None,
        display_name="alice",
        roles=["analyst"],
        raw_claims={"region": "us"},
    )
    return replace(identity, before_directory=identity) if directory else identity


def _request(identity: AuthIdentity):
    async def _still_there():
        return False

    return SimpleNamespace(
        state=SimpleNamespace(role="analyst", identity=identity, active_org_id=ORG),
        is_disconnected=_still_there,
    )


def _state(**extra: Any) -> RoleState:
    meta = SimpleNamespace(table_id=7, source_id="shop", domain_id="sales")
    return RoleState(
        tenant_db=object(),
        roles={"analyst": {}},
        view_context=SimpleNamespace(tables={"orders": meta}, pk_columns={7: ["id"]}),
        table_path_maps={},
        source_types={"shop": "mysql"},
        cdc_sources={"shop": SimpleNamespace(cdc=SimpleNamespace(schema_registry_url=None))},
        auth_config={**_SIGNED_IN_BY, "assignments_source": "provisa"},
        rate_limiter=_Limiter(),
        **extra,
    )


def _reads_made(monkeypatch) -> list[tuple[str, Any, list | None]]:
    """The governed reads the stream makes, each answered with the row its key names."""
    reads: list[tuple[str, Any, list | None]] = []

    async def _rows(sql, key, params=None):
        reads.append((sql, key, params))
        return [{"id": params[0]}] if params else []

    monkeypatch.setattr("provisa.live.governed.governed_rows", _rows)
    return reads


def _seams(monkeypatch, state, held: _Held, provider: _Directory | None = None) -> None:
    from provisa.api.data import subscribe as sub

    async def _slot(_state, _role):
        return "rl:sse:acme:analyst"

    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr("provisa.live.governed.table_ref", lambda _m: '"sales"."orders"')
    monkeypatch.setattr(sub, "_resolve_provider_type", lambda *a: "debezium")
    monkeypatch.setattr(sub, "_build_provider_config", lambda *a: {})
    monkeypatch.setattr(sub, "_acquire_sse_slot", _slot)
    monkeypatch.setattr("provisa.api.request_timeout.outlive_deadline", lambda: None)
    monkeypatch.setattr("provisa.auth.held_assignments.held_assignments", held)
    if provider is not None:
        monkeypatch.setattr("provisa.auth.wiring.build_auth_provider", lambda *a, **k: provider)


async def _open(request, query_id: str | None = None):
    """Open the stream as the auth middleware leaves a request: its org and the session values its
    person binds."""
    from provisa.api.data.subscribe import subscribe

    org = set_current_org(ORG)
    bound = set_session_vars(principal_session_vars("alice", {"region": "us"}, "analyst"))
    try:
        return await subscribe("orders", request, None, query_id)
    finally:
        reset_session_vars(bound)
        reset_current_org(org)


def _stream_error(frame: str) -> dict:
    event, data = frame.rstrip("\n").split("\n")
    assert event == "event: stream_error"
    return json.loads(data.removeprefix("data: "))


def _row(frame: str) -> dict:
    return json.loads(frame.removeprefix("data: ").strip())


# --- a table's change feed ------------------------------------------------------------------------


async def test_a_quiet_table_stream_ends_when_its_owner_loses_the_role(monkeypatch):
    monkeypatch.setattr(owner_mod, "RECHECK", 0.05)
    state, held, feed = _state(), _Held("analyst"), _Feed()
    _seams(monkeypatch, state, held)
    reads = _reads_made(monkeypatch)
    monkeypatch.setattr("provisa.subscriptions.registry.get_provider", lambda *a: feed)

    response = await _open(_request(_identity()))
    frames = response.body_iterator.__aiter__()
    assert await frames.__anext__() == ": connected\n\n"
    feed.changes.put_nowait(SimpleNamespace(operation="insert", row={"id": 1}))
    assert _row(await frames.__anext__()) == {"op": "INSERT", "row": {"id": 1}}
    held.roles.clear()
    async with asyncio.timeout(5):
        last = await frames.__anext__()
        with pytest.raises(StopAsyncIteration):
            await frames.__anext__()

    body = _stream_error(last)
    assert body["code"] == "subscribe.owner_role_lost"
    assert body["params"] == {"roles": "analyst"}
    assert feed.closed
    assert state.rate_limiter.released == ["rl:sse:acme:analyst"]
    assert [params for _sql, _key, params in reads] == [None, [1]]


async def test_a_change_after_the_role_is_lost_is_never_read(monkeypatch):
    monkeypatch.setattr(owner_mod, "RECHECK", 0.0)
    state, held, feed = _state(), _Held("analyst"), _Feed()
    _seams(monkeypatch, state, held)
    reads = _reads_made(monkeypatch)
    monkeypatch.setattr("provisa.subscriptions.registry.get_provider", lambda *a: feed)

    response = await _open(_request(_identity()))
    frames = response.body_iterator.__aiter__()
    assert await frames.__anext__() == ": connected\n\n"
    held.roles.clear()
    feed.changes.put_nowait(SimpleNamespace(operation="insert", row={"id": 2}))
    async with asyncio.timeout(5):
        last = await frames.__anext__()
        with pytest.raises(StopAsyncIteration):
            await frames.__anext__()
    assert _stream_error(last)["code"] == "subscribe.owner_role_lost"
    assert [params for _sql, _key, params in reads] == [None]  # id 2 was never read back
    # Nothing is left open once the stream has ended: the check may end it before the feed is
    # first asked.
    assert feed.closed or not feed.opened


async def test_a_table_streams_next_read_is_made_as_its_owner_reads_now(monkeypatch):
    """The directory now gives the person another region: the next change is read back with it."""
    monkeypatch.setattr(owner_mod, "RECHECK", 0.0)
    state, held, feed, directory = _state(), _Held("analyst"), _Feed(), _Directory("us")
    _seams(monkeypatch, state, held, directory)
    reads = _reads_made(monkeypatch)
    monkeypatch.setattr("provisa.subscriptions.registry.get_provider", lambda *a: feed)

    response = await _open(_request(_identity(directory=True)))
    frames = response.body_iterator.__aiter__()
    assert await frames.__anext__() == ": connected\n\n"
    feed.changes.put_nowait(SimpleNamespace(operation="insert", row={"id": 1}))
    await frames.__anext__()
    directory.region = "eu"
    feed.changes.put_nowait(SimpleNamespace(operation="insert", row={"id": 2}))
    async with asyncio.timeout(5):
        await frames.__anext__()
    await response.body_iterator.aclose()

    regions = [dict(key.session_vars)["region"] for _sql, key, params in reads if params]
    assert regions == ["us", "eu"]
    assert feed.closed


# --- a live query ---------------------------------------------------------------------------------


def _engine():
    from provisa.live.engine import LiveEngine
    from tests.unit.live_engine_doubles import spec

    engine = LiveEngine(
        tenant_db=None,
        org_id=ORG,
        scheduler=SimpleNamespace(add_job=lambda *a, **k: None, remove_job=lambda *a: None),
    )
    engine.reconcile([spec("pg.orders")])
    return engine


async def test_a_live_query_stream_ends_when_its_owner_loses_the_role(monkeypatch):
    monkeypatch.setattr(owner_mod, "RECHECK", 0.05)
    engine = _engine()
    state, held = _state(live_engine=engine), _Held("analyst")
    _seams(monkeypatch, state, held)
    _reads_made(monkeypatch)

    response = await _open(_request(_identity()), "pg.orders")
    frames = response.body_iterator.__aiter__()
    [group] = engine._groups.values()
    await group.output.send([{"id": 1}])
    assert _row(await frames.__anext__()) == {"id": 1}
    held.roles.clear()
    async with asyncio.timeout(5):
        last = await frames.__anext__()
        with pytest.raises(StopAsyncIteration):
            await frames.__anext__()

    body = _stream_error(last)
    assert body["code"] == "subscribe.owner_role_lost"
    assert body["params"] == {"roles": "analyst"}
    assert engine._groups == {}  # the subscriber left the poll, which stopped with it
    assert state.rate_limiter.released == ["rl:sse:acme:analyst"]


async def test_a_live_query_moves_to_the_poll_of_what_its_owner_reads_now(monkeypatch):
    """Asked again with nothing changed, the subscriber stays on its poll. Given another region,
    it moves to the poll of the key it reads as now, and what the old poll sent is not
    delivered."""
    monkeypatch.setattr(owner_mod, "RECHECK", 0.0)
    engine = _engine()
    state, held, directory = _state(live_engine=engine), _Held("analyst"), _Directory("us")
    _seams(monkeypatch, state, held, directory)
    _reads_made(monkeypatch)

    response = await _open(_request(_identity(directory=True)), "pg.orders")
    frames = response.body_iterator.__aiter__()
    [(first_type, first)] = engine._groups.items()
    await first.output.send([{"id": 1}])
    assert _row(await frames.__anext__()) == {"id": 1}
    assert list(engine._groups) == [first_type]  # the same key: no move

    directory.region = "eu"
    await first.output.send([{"id": 2, "region": "us"}])  # polled as the key read as before

    async def _moved_poll_sends() -> None:
        while list(engine._groups) == [first_type]:
            await asyncio.sleep(0.01)
        [moved] = engine._groups.values()
        await moved.output.send([{"id": 3, "region": "eu"}])

    sender = asyncio.create_task(_moved_poll_sends())
    async with asyncio.timeout(5):
        assert _row(await frames.__anext__()) == {"id": 3, "region": "eu"}
    await sender
    [moved] = engine._groups.values()
    assert dict(moved.key.session_vars)["region"] == "eu"
    assert dict(first.key.session_vars)["region"] == "us"

    await response.body_iterator.aclose()
    assert engine._groups == {}  # the poll it is on now is the one it left at the end
    assert state.rate_limiter.released == ["rl:sse:acme:analyst"]
