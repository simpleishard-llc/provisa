# Copyright (c) 2026 Kenneth Stott
# Canary: e47f5677-87b6-47f6-b6d0-fc8b9a506403
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1251: an org's administrator approves or denies a request to join it.

Approving seats the person with the least-privileged role; denying closes the request. Both record
who decided and when. A request is decided once, by an administrator of the org it was made to.
"""

# Requirements: REQ-1251

from __future__ import annotations

import asyncio
import datetime
import threading
from datetime import timezone
from typing import Any

import pytest
from sqlalchemy import delete, insert, select, text, update

from provisa.core.environments import PROD
from provisa.core.repositories import org_join_request as jr
from provisa.core.schema_admin import (
    environments,
    local_users,
    org_auto_join_optouts,
    org_join_requests,
    orgs,
    user_org_memberships,
    user_profiles,
)
from provisa.core.schema_org import admin_audit_log, user_role_assignments
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    ORG,
    deployment,
)
from tests.unit.test_org_admin_other_accounts import _ask, _said
from tests.unit.test_platform_rights_deployment_org import HOME, both  # noqa: F401 -- the fixture

JANE = "fb-jane"
TTL = datetime.timedelta(days=7)
NOT_FOUND = (404, "orgs.join_request_not_found")
DECIDED = (409, "orgs.join_request_decided")
EXPIRED = (409, "orgs.join_request_expired")
NOT_ADMIN = (403, "invites.user_management_in_org_required")


@pytest.fixture
async def world(both):  # noqa: F811
    """``boss`` administers ORG; ``ada`` is the platform administrator and a plain member of ORG."""
    async with both.platform.acquire() as conn:
        await conn.execute_core(update(orgs).values(open_to_requests=True))
        await conn.execute_core(
            insert(user_profiles).values(
                user_id=JANE, email="jane@example.test", provider="firebase"
            )
        )
    return both


async def _asked(world: Any, org_id: str = ORG, *, ago: datetime.timedelta | None = None) -> str:
    """Jane asks to join ``org_id``; the id of her request."""
    at = datetime.datetime.now(tz=timezone.utc) - (ago or datetime.timedelta())
    await jr.submit_join_request(world.platform, user_id=JANE, org_id=org_id, ttl=TTL, now=at)
    async with world.platform.acquire() as conn:
        found = await conn.execute_core(
            select(org_join_requests.c.id).where(
                org_join_requests.c.org_id == org_id, org_join_requests.c.status == jr.PENDING
            )
        )
        return found.scalar_one()


async def _decide(world: Any, request_id: str, act: str, *, by: str = "boss", org: str = ORG):
    path = f"/admin/orgs/{org}/join-requests/{request_id}/{act}"
    return await _ask(world.app, by, "POST", path, org=org)


async def _row(world: Any, request_id: str) -> Any:
    async with world.platform.acquire() as conn:
        found = await conn.execute_core(
            select(org_join_requests).where(org_join_requests.c.id == request_id)
        )
        return found.one()


async def _joined(world: Any, org_id: str = ORG) -> bool:
    async with world.platform.acquire() as conn:
        return await jr.is_member(conn, JANE, org_id)


async def _roles(world: Any) -> list[str]:
    granted = user_role_assignments.c
    async with world.stores[PROD].acquire() as conn:
        rows = await conn.execute_core(select(granted.role_id).where(granted.user_id == JANE))
        return sorted(r[0] for r in rows.fetchall())


async def _trail(world: Any) -> list[tuple[str, str]]:
    trail = admin_audit_log.c
    async with world.stores[PROD].acquire() as conn:
        rows = await conn.execute_core(
            select(trail.action, trail.actor_id).where(trail.subject_id == JANE)
        )
        return [tuple(r) for r in rows.fetchall()]


async def test_approving_seats_the_person_with_the_least_privileged_role(world):
    request_id = await _asked(world)
    before = datetime.datetime.now(tz=timezone.utc)
    answer = await _decide(world, request_id, "approve")
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"id": request_id, "user_id": JANE, "status": "approved"}
    row = await _row(world, request_id)
    assert (row.status, row.decided_by) == ("approved", "boss")
    assert before <= row.decided_at <= datetime.datetime.now(tz=timezone.utc)
    assert await _joined(world)
    assert await _roles(world) == ["viewer"]
    assert await _trail(world) == [("approve_join_request", "boss")]
    assert await jr.list_open_requests(world.platform, ORG) == []


def test_no_standard_member_role_holds_less_than_the_one_an_approval_gives():
    from provisa.core.db import STANDARD_ROLE_RIGHTS
    from provisa.security.rights import VIEWER_ROLE

    # Neither is a member's: one runs the platform, the other is a visitor with no account.
    members = set(STANDARD_ROLE_RIGHTS) - {"platform_admin", "public"}
    assert all(
        STANDARD_ROLE_RIGHTS[VIEWER_ROLE] <= STANDARD_ROLE_RIGHTS[role_id] for role_id in members
    )


async def test_denying_closes_the_request_and_admits_nobody(world):
    request_id = await _asked(world)
    answer = await _decide(world, request_id, "deny")
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"id": request_id, "user_id": JANE, "status": "denied"}
    row = await _row(world, request_id)
    assert (row.status, row.decided_by) == ("denied", "boss")
    assert row.decided_at is not None
    assert not await _joined(world)
    assert await _roles(world) == []
    assert await _trail(world) == [("deny_join_request", "boss")]


@pytest.mark.parametrize("first", ["approve", "deny"])
@pytest.mark.parametrize("second", ["approve", "deny"])
async def test_a_decided_request_is_not_decided_again(world, first, second):
    request_id = await _asked(world)
    assert (await _decide(world, request_id, first)).status_code == 200
    decided = await _row(world, request_id)
    assert _said(await _decide(world, request_id, second)) == DECIDED
    assert await _row(world, request_id) == decided
    assert await _joined(world) is (first == "approve")


async def test_of_two_decisions_at_once_one_stands(world):
    """The second waits for the first's transaction, then finds the request closed. Each runs on
    a thread of its own, as two requests do."""
    request_id = await _asked(world)
    first_wrote = threading.Event()

    async def _second_is_waiting() -> None:
        waiting = text(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        async with asyncio.timeout(30):
            while True:
                async with world.platform.acquire() as conn:
                    if (await conn.execute_core(waiting)).scalar_one():
                        return
                await asyncio.sleep(0.05)

    async def _first() -> str:
        async with world.platform.acquire() as conn, conn.transaction():
            who = await jr.decide_request(
                conn, request_id=request_id, org_id=ORG, status=jr.APPROVED, decided_by="boss"
            )
            first_wrote.set()
            await _second_is_waiting()
        return who

    async def _second() -> str:
        assert first_wrote.wait(30)
        async with world.platform.acquire() as conn, conn.transaction():
            return await jr.decide_request(
                conn, request_id=request_id, org_id=ORG, status=jr.DENIED, decided_by="kit"
            )

    first, second = await asyncio.gather(
        asyncio.to_thread(lambda: asyncio.run(_first())),
        asyncio.to_thread(lambda: asyncio.run(_second())),
        return_exceptions=True,
    )
    assert first == JANE
    assert isinstance(second, jr.JoinRequestDecided), repr(second)
    row = await _row(world, request_id)
    assert (row.status, row.decided_by) == (jr.APPROVED, "boss")


@pytest.mark.parametrize("act", ["approve", "deny"])
async def test_an_expired_request_is_refused(world, act):
    request_id = await _asked(world, ago=TTL)
    assert _said(await _decide(world, request_id, act)) == EXPIRED
    row = await _row(world, request_id)
    assert (row.decided_by, row.decided_at) == (None, None)
    assert not await _joined(world)


@pytest.mark.parametrize("act", ["approve", "deny"])
@pytest.mark.parametrize("by", ["lee", "ada"])
async def test_only_an_administrator_of_the_org_decides(world, act, by):
    """``lee`` is a member with no such right there; ``ada`` runs the platform."""
    async with world.stores[PROD].acquire() as conn:
        await conn.execute_core(
            update(user_role_assignments)
            .where(user_role_assignments.c.user_id == by)
            .values(role_id="analyst")
        )
    request_id = await _asked(world)
    assert _said(await _decide(world, request_id, act, by=by)) == NOT_ADMIN
    assert (await _row(world, request_id)).status == jr.PENDING
    assert not await _joined(world)


@pytest.mark.parametrize("act", ["approve", "deny"])
async def test_a_request_to_another_org_is_answered_as_none(world, act):
    elsewhere = await _asked(world, HOME)
    for request_id in (elsewhere, "no-such-request"):
        assert _said(await _decide(world, request_id, act)) == NOT_FOUND
    assert (await _row(world, elsewhere)).status == jr.PENDING
    assert not await _joined(world)
    assert not await _joined(world, HOME)


async def test_an_attempt_the_org_never_saw_is_answered_as_none(world):
    """A request refused when it was made is the requester's record (REQ-1250), not the org's."""
    await _asked(world)
    await jr.submit_join_request(world.platform, user_id=JANE, org_id=ORG, ttl=TTL)
    async with world.platform.acquire() as conn:
        refused = (
            await conn.execute_core(
                select(org_join_requests.c.id).where(org_join_requests.c.status == jr.REJECTED)
            )
        ).scalar_one()
    assert _said(await _decide(world, refused, "approve")) == NOT_FOUND


async def test_a_grant_that_fails_leaves_the_request_open(world, monkeypatch):
    from provisa.core import org_membership

    granting = org_membership.grant_org_role

    async def _fails(*_a, **_k):
        raise RuntimeError("the org's store went away")

    request_id = await _asked(world)
    monkeypatch.setattr(org_membership, "grant_org_role", _fails)
    assert (await _decide(world, request_id, "approve")).status_code == 500
    row = await _row(world, request_id)
    assert (row.status, row.decided_by, row.decided_at) == (jr.PENDING, None, None)
    assert not await _joined(world)
    monkeypatch.setattr(org_membership, "grant_org_role", granting)
    assert (await _decide(world, request_id, "approve")).status_code == 200
    assert await _roles(world) == ["viewer"]


async def test_someone_who_joined_since_asking_keeps_the_roles_they_hold(world):
    request_id = await _asked(world)
    async with world.platform.acquire() as conn:
        await conn.execute_core(insert(user_org_memberships).values(user_id=JANE, org_id=ORG))
    async with world.stores[PROD].acquire() as conn:
        await conn.execute_core(
            insert(user_role_assignments).values(user_id=JANE, role_id="developer", domain_id="*")
        )
    assert (await _decide(world, request_id, "approve")).status_code == 200
    assert (await _row(world, request_id)).status == "approved"
    assert await _roles(world) == ["developer"]


async def test_an_approval_outranks_an_earlier_departure(world):
    async with world.platform.acquire() as conn:
        await conn.execute_core(insert(org_auto_join_optouts).values(user_id=JANE, org_id=ORG))
    assert (await _decide(world, await _asked(world), "approve")).status_code == 200
    async with world.platform.acquire() as conn:
        left = await conn.execute_core(select(org_auto_join_optouts.c.user_id))
        assert left.fetchall() == []


async def test_an_approval_spends_the_trial_of_the_person_admitted(world, monkeypatch):
    from provisa.core import commerce

    spent = []

    async def _bind(_pool, org_id, email):
        spent.append((org_id, email))

    monkeypatch.setattr(commerce, "bind_member_to_org_trial", _bind)
    assert (await _decide(world, await _asked(world), "approve")).status_code == 200
    assert spent == [(ORG, "jane@example.test")]


async def test_a_removed_account_has_no_open_request_and_is_named_by_none(world):
    """REQ-1312: a request left open would seat an account that no longer exists."""
    from provisa.core.org_membership import remove_account, tombstone_id

    async def _store(org_id: str) -> Any:
        return world.stores[PROD]

    async def _remove(user_id: str) -> None:
        from provisa.api.app import state

        await remove_account(
            world.platform,
            state.platform_model_db,
            user_id,
            model_db_of=_store,
            record_db_of=_store,
        )

    denied = await _asked(world)
    assert (await _decide(world, denied, "deny", by="boss")).status_code == 200
    asked = await _asked(world)
    await _remove(JANE)
    for request_id in (denied, asked):
        assert (await _row(world, request_id)).user_id == tombstone_id(JANE)
    assert await jr.list_open_requests(world.platform, ORG) == []
    assert _said(await _decide(world, asked, "approve")) == EXPIRED

    async with world.platform.acquire() as conn:
        await conn.execute_core(
            update(org_join_requests)
            .where(org_join_requests.c.id == denied)
            .values(decided_by="lee")
        )
    await _remove("lee")
    assert (await _row(world, denied)).decided_by == tombstone_id("lee")


async def _signs_in(world: Any) -> None:
    """Jane can sign in, with the password every account of the deployment has."""
    async with world.platform.acquire() as conn:
        held = await conn.execute_core(
            select(local_users.c.password_hash).where(local_users.c.id == "lee")
        )
        await conn.execute_core(
            insert(local_users).values(id=JANE, username=JANE, password_hash=held.scalar_one())
        )


async def _comes_in_by_invitation(world: Any, env: str | None = None) -> None:
    """What redeeming an invitation writes; ``env`` is the environment it pins her to."""
    await _signs_in(world)
    async with world.platform.acquire() as conn:
        await conn.execute_core(
            insert(user_org_memberships).values(
                user_id=JANE, org_id=ORG, joined_via="invite", env_name=env
            )
        )
    if env is None:
        async with world.stores[PROD].acquire() as conn:
            await conn.execute_core(
                insert(user_role_assignments).values(user_id=JANE, role_id="analyst", domain_id="*")
            )


async def _opted_out(world: Any) -> bool:
    async with world.platform.acquire() as conn:
        rows = await conn.execute_core(
            select(org_auto_join_optouts.c.org_id).where(org_auto_join_optouts.c.user_id == JANE)
        )
        return [r[0] for r in rows.fetchall()] == [ORG]


async def _listed(world: Any) -> list[dict]:
    answer = await _ask(world.app, "boss", "GET", f"/admin/orgs/{ORG}/join-requests")
    assert answer.status_code == 200, answer.text
    return answer.json()


_DEPARTURES = {
    "leaves": (JANE, "POST", f"/admin/orgs/{ORG}/leave"),
    "is removed": ("boss", "DELETE", f"/admin/orgs/{ORG}/members/{JANE}"),
    "is removed through users": ("boss", "DELETE", f"/admin/users/{JANE}"),
}


@pytest.mark.parametrize("how", _DEPARTURES)
async def test_a_request_made_before_a_departure_seats_nobody(world, how):
    """She asked, came in by invitation, and is gone again: what she asked for then is over."""
    elsewhere = await _asked(world, HOME)
    request_id = await _asked(world)
    await _comes_in_by_invitation(world)
    by, method, path = _DEPARTURES[how]
    gone = await _ask(world.app, by, method, path)
    assert gone.status_code == 200, gone.text
    assert not await _joined(world)

    assert await _listed(world) == []
    assert _said(await _decide(world, request_id, "approve")) == EXPIRED
    assert not await _joined(world)
    assert await _roles(world) == []
    assert await _opted_out(world) is (how == "leaves")
    # Another org's request is not this org's to close.
    assert (await _row(world, elsewhere)).status == jr.PENDING


async def test_a_request_made_before_the_pinned_environment_was_retired_seats_nobody(
    world, monkeypatch
):
    from provisa.core import env_retire

    async def _nothing(*_a, **_k):
        return None

    monkeypatch.setattr("provisa.core.org_provisioning.deprovision_org", _nothing)
    monkeypatch.setattr(env_retire, "discard_file_sources", lambda *_a: 0)
    monkeypatch.setattr(env_retire, "_drop_store_schema", _nothing)
    monkeypatch.setattr("provisa.core.redis_location.redis_url", lambda: None)
    env = "sandbox_abc123def456"
    async with world.platform.acquire() as conn:
        await conn.execute_core(
            insert(environments).values(org_id=ORG, name=env, parent=PROD, data_mode="unbound")
        )
    elsewhere = await _asked(world, HOME)
    request_id = await _asked(world)
    await _comes_in_by_invitation(world, env)
    retired = await env_retire.retire_environment(
        world.platform, world.platform, ORG, env, drop_branch=False
    )
    assert retired["members_removed"] == [JANE]

    assert await _listed(world) == []
    assert _said(await _decide(world, request_id, "approve")) == EXPIRED
    assert not await _joined(world)
    assert await _roles(world) == []
    assert (await _row(world, elsewhere)).status == jr.PENDING


async def test_someone_who_left_and_asks_again_is_approved(world):
    await _asked(world)
    await _comes_in_by_invitation(world)
    left = await _ask(world.app, JANE, "POST", f"/admin/orgs/{ORG}/leave")
    assert left.status_code == 200, left.text
    assert await _opted_out(world)

    assert (await _decide(world, await _asked(world), "approve")).status_code == 200
    assert await _joined(world)
    assert await _roles(world) == ["viewer"]
    assert not await _opted_out(world)


async def test_removing_someone_who_is_no_member_leaves_their_request_open(world):
    """No membership ended, so nothing the person asked for did: denying is the administrator's
    way to close it."""
    request_id = await _asked(world)
    answer = await _ask(world.app, "boss", "DELETE", f"/admin/orgs/{ORG}/members/{JANE}")
    assert _said(answer) == (404, "orgs.membership_not_found")
    assert (await _row(world, request_id)).status == jr.PENDING


async def test_the_list_says_whether_the_address_was_verified(world):
    people = {"fb-real": True, "fb-ceo": False}
    async with world.platform.acquire() as conn:
        for user_id, verified in people.items():
            await conn.execute_core(
                insert(user_profiles).values(
                    user_id=user_id,
                    email=f"{user_id}@example.test",
                    email_verified=verified,
                    provider="firebase",
                )
            )
    for user_id in (*people, "fb-no-profile"):
        await jr.submit_join_request(world.platform, user_id=user_id, org_id=ORG, ttl=TTL)
    said = {r["user_id"]: r["email_verified"] for r in await _listed(world)}
    assert said == {"fb-real": True, "fb-ceo": False, "fb-no-profile": False}


async def test_a_deleted_sandbox_account_has_no_open_request_anywhere(world, monkeypatch):
    """REQ-1931: the sandbox was the account's one membership; its requests were to other orgs."""
    monkeypatch.setattr("provisa.api.sandbox_org.SANDBOX_ORG_ID", HOME)
    monkeypatch.setattr("provisa.auth.providers.firebase.delete_user", lambda _uid: None)
    request_id = await _asked(world)
    await _signs_in(world)
    async with world.platform.acquire() as conn:
        await conn.execute_core(insert(user_org_memberships).values(user_id=JANE, org_id=HOME))
    gone = await _ask(world.app, JANE, "DELETE", "/auth/sandbox-account", org=HOME)
    assert gone.status_code == 200, gone.text

    assert await _listed(world) == []
    assert _said(await _decide(world, request_id, "approve")) == EXPIRED
    assert not await _joined(world)
    assert await _roles(world) == []


async def test_a_requester_with_no_profile_is_given_no_role(world):
    """The role is written to the org's own store, which the decision's rollback does not reach."""
    request_id = await _asked(world)
    async with world.platform.acquire() as conn:
        await conn.execute_core(delete(user_profiles).where(user_profiles.c.user_id == JANE))
    assert (await _decide(world, request_id, "approve")).status_code == 500
    assert await _roles(world) == []
    assert not await _joined(world)
    assert (await _row(world, request_id)).status == jr.PENDING
