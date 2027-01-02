# Copyright (c) 2026 Kenneth Stott
# Canary: b99ba248-1996-487f-bd55-d1ad4fdde089
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1383, REQ-2219: what a worker remembers of each person's sign-in is limited, and a person
whose record was dropped is recorded again at their next request with the rights their token
carries then."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from provisa.auth import middleware
from provisa.auth.models import AuthIdentity
from provisa.core.schema_org import effective_entitlements, entitlements
from provisa.entitlements import effective_store, pending, roles, runtime, store
from tests.unit.test_entitlement_lists import _ctx
from tests.unit.test_entitlements_api import _state

pytestmark = pytest.mark.asyncio

_LIMIT = 5
_STORES = ("_recorded_idp", "_recorded_idp_roles", "_recorded_idp_lists", "_attached_pending")
_BOTH = {"viewer": {"tables": ["finance.revenue", "sales.orders"]}}
_ORDERS = {"viewer": {"tables": ["sales.orders"]}}


def _clear() -> None:
    for name in _STORES:
        getattr(middleware, name).clear()


@pytest.fixture
def worker(control_plane, monkeypatch):
    """One worker's own stores, limited to ``_LIMIT`` people, and its sign-in hook."""
    state = _state(control_plane.org())
    state.admin_db = control_plane.platform
    state.auth_config = {"provider": "oidc", "assignments_source": "claims"}
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    monkeypatch.setattr(runtime, "_role_context", lambda _state, _role: _ctx())
    monkeypatch.setattr(middleware, "KEPT_USERS", _LIMIT, raising=False)
    hook = middleware.AuthMiddleware(
        None,
        provider=SimpleNamespace(provider_name="oidc"),  # pyright: ignore[reportArgumentType]
        db_pool=state.model_db,
        admin_pool=state.admin_db,
        assignments_source="claims",
    )
    _clear()
    yield SimpleNamespace(state=state, db=state.model_db, hook=hook)
    _clear()


async def _sign_in(worker, user: str, held: list[str], lists: dict) -> None:
    identity = AuthIdentity(
        user_id=user,
        email=f"{user}@acme.test",
        email_verified=True,
        display_name=None,
        roles=held,
        raw_claims={"entitlements": lists, "department": "ops"},
    )
    identity.entitlements_claim = "entitlements"
    await worker.hook._upsert_profile(identity)  # pyright: ignore[reportPrivateUsage]


def _remembered(name: str) -> set[str]:
    return {key[2] for key in getattr(middleware, name)}


async def _others_sign_in(worker) -> None:
    """More people than the limit, after which nothing of anyone before them is remembered."""
    for n in range(_LIMIT + 1):
        await _sign_in(worker, f"other-{n}", ["viewer"], {})


async def _rights(worker, user: str) -> SimpleNamespace:
    async with worker.db.acquire() as conn:
        rows = await effective_store.stored_rows(conn, user)
        return SimpleNamespace(
            roles=await roles.idp_roles(conn, user),
            stored_lists=(await store.load_idp(conn, user)).get(user),
            lists=worker.state.idp_entitlements.get(user),
            effective={key: (row.bits, row.expansion) for key, row in rows.items()},
        )


async def _appended(worker, user: str) -> tuple[int, int]:
    async with worker.db.acquire() as conn:
        counts = []
        for table in (entitlements, effective_entitlements):
            found = await conn.execute_core(
                select(func.count()).select_from(table).where(table.c.principal == user)
            )
            counts.append(found.scalar())
        return counts[0], counts[1]


async def test_more_people_than_the_limit_leave_each_store_within_it(worker):
    for n in range(_LIMIT * 2):
        await _sign_in(worker, f"u{n}", ["viewer"], _ORDERS)
    sizes = {name: len(getattr(middleware, name)) for name in _STORES}
    assert sizes == dict.fromkeys(_STORES, _LIMIT)
    last = {f"u{n}" for n in range(_LIMIT, _LIMIT * 2)}
    assert all(_remembered(name) == last for name in _STORES)


async def test_the_person_seen_longest_ago_is_dropped_first(worker):
    await _sign_in(worker, "daily", ["viewer"], _ORDERS)
    for n in range(_LIMIT * 2):
        await _sign_in(worker, f"once-{n}", ["viewer"], {})
        await _sign_in(worker, "daily", ["viewer"], _ORDERS)
    assert all("daily" in _remembered(name) for name in _STORES)


async def test_a_dropped_person_has_the_same_rights_at_the_next_request(worker):
    await _sign_in(worker, "ann", ["viewer", "analyst"], _BOTH)
    before, rows = await _rights(worker, "ann"), await _appended(worker, "ann")
    assert before.roles == [("analyst", "*"), ("viewer", "*")]
    assert before.lists == {"viewer": {"tables": ("finance.revenue", "sales.orders")}}
    assert ("analyst", "read") in before.effective

    await _others_sign_in(worker)
    assert all("ann" not in _remembered(name) for name in _STORES)
    await _sign_in(worker, "ann", ["viewer", "analyst"], _BOTH)

    assert all("ann" in _remembered(name) for name in _STORES)
    assert await _rights(worker, "ann") == before
    assert await _appended(worker, "ann") == rows


async def test_rights_taken_away_while_dropped_are_gone_at_the_next_request(worker):
    await _sign_in(worker, "ann", ["viewer", "analyst"], _BOTH)
    await _others_sign_in(worker)
    assert all("ann" not in _remembered(name) for name in _STORES)

    await _sign_in(worker, "ann", ["viewer"], _ORDERS)

    after = await _rights(worker, "ann")
    assert after.roles == [("viewer", "*")]
    assert after.lists == after.stored_lists == {"viewer": {"tables": ("sales.orders",)}}
    assert {role for role, _capability in after.effective} == {"viewer"}
    reads = after.effective[("viewer", "read")][1]
    assert "sales.orders" in reads
    assert "finance.revenue" not in reads


async def test_a_dropped_person_is_granted_what_waited_once(worker):
    async with worker.db.acquire() as conn:
        await pending.set_pending(
            conn,
            "ann@acme.test",
            "viewer",
            "tables",
            ["finance.revenue"],
            expires_at=None,
            set_by="admin",
            reason="joining",
        )
    await _sign_in(worker, "ann", ["viewer"], {})
    before, rows = await _rights(worker, "ann"), await _appended(worker, "ann")
    assert [h.identifiers for h in worker.state.held_entitlements["ann"].lists] == [
        ("finance.revenue",)
    ]

    await _others_sign_in(worker)
    assert "ann" not in _remembered("_attached_pending")
    await _sign_in(worker, "ann", ["viewer"], {})

    assert await _rights(worker, "ann") == before
    assert await _appended(worker, "ann") == rows


async def test_an_account_removed_or_an_org_deleted_is_still_forgotten(worker):
    await _sign_in(worker, "ann", ["viewer"], _ORDERS)
    await _sign_in(worker, "bob", ["viewer"], _ORDERS)
    middleware.forget_person_idp("ann")
    assert all(_remembered(name) == {"bob"} for name in _STORES[:3])
    for name in _STORES:
        kept = getattr(middleware, name)
        org_id = next(iter(kept))[0]
        getattr(middleware, f"_forget{name}")(org_id)
        assert len(kept) == 0
