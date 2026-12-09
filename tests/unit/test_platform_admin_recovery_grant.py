# Copyright (c) 2026 Kenneth Stott
# Canary: 9104be3e-7831-4ae5-87c0-916a9960ff7d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1303: when an org's administrators are unreachable, recovery runs through the platform_admin
by an explicit, audited operation. The platform_admin grants org_admin in any org to a named member;
the grant writes an entry naming the platform_admin and the grantee into THAT org's trail, and the
platform_admin gains nothing in the org. The platform_admin revokes org_admin the same way, audited
identically. A caller who is not a platform_admin and does not administer the org is refused both.
No org carries a break-glass key or recovery code."""

# Requirements: REQ-1303

from __future__ import annotations

import types
from typing import cast

import pytest
from fastapi import Request

import provisa.api.app as appmod
import provisa.api.effective_rows as effective_rows
import provisa.core.org_membership as org_membership
from provisa.api.admin import invites_router as inv
from provisa.api.admin import orgs_router
from provisa.api.errors import ApiError
from provisa.core.db import STANDARD_ROLE_RIGHTS
from provisa.core.schema_admin import orgs
from provisa.security.rights import ORG_ADMIN_ROLE

ORPHANED = "acme"
OTHER = "globex"
PLATFORM_ADMIN = "pat"
GRANTEE = "bob"

_ROLES = {
    ORG_ADMIN_ROLE: {
        "capabilities": sorted(STANDARD_ROLE_RIGHTS[ORG_ADMIN_ROLE]),
        "domain_access": ["*"],
    },
    "analyst": {"capabilities": ["usage", "query_development"], "domain_access": ["*"]},
    "platform_admin": {"capabilities": ["platform_settings", "cross_org"], "domain_access": []},
}


def _request(user_id: str, *roles: str, active_org: str | None) -> Request:
    identity = types.SimpleNamespace(user_id=user_id, roles=list(roles), acting_roles=list(roles))
    return cast(
        Request,
        types.SimpleNamespace(
            state=types.SimpleNamespace(identity=identity, active_org_id=active_org)
        ),
    )


class _Result:
    def __init__(self, row, rowcount: int = 0):
        self._row = row
        self.rowcount = rowcount

    def fetchone(self):
        return self._row


class _Db:
    """A store whose every statement answers ``row`` (and ``rowcount``)."""

    def __init__(self, name: str, row=None, rowcount: int = 0):
        self.name = name
        self.row = row
        self.rowcount = rowcount
        self.statements: list = []

    def acquire(self):
        db = self

        class _Conn:
            async def execute_core(self, stmt):
                db.statements.append(stmt)
                return _Result(db.row, db.rowcount)

        class _Ctx:
            async def __aenter__(self):
                return _Conn()

            async def __aexit__(self, *exc):
                return False

        return _Ctx()


@pytest.fixture
def world(monkeypatch):
    """The admin plane (the org exists; the caller's membership row answers like any row), each
    org's model store, and a recorder of every grant and trail entry."""
    admin = _Db("admin", row=(ORPHANED,))
    models = {ORPHANED: _Db(ORPHANED, rowcount=1), OTHER: _Db(OTHER, rowcount=1)}
    seen = types.SimpleNamespace(grants=[], trail=[], last_admin_checks=[], models=models)

    async def model_db(org_id: str):
        return models[org_id]

    async def grant(_admin_pool, model, user_id, org_id, *, joined_via):
        seen.grants.append((model.name, user_id, org_id))

    async def record(model, *, org_id, action, actor_id, subject_id, detail):
        seen.trail.append(
            {
                "store": model.name,
                "org_id": org_id,
                "action": action,
                "actor_id": actor_id,
                "subject_id": subject_id,
                "detail": detail,
            }
        )

    async def not_last(model, user_id, org_id):
        seen.last_admin_checks.append((model.name, user_id, org_id))

    async def record_people(_org_id, _people):
        return None

    monkeypatch.setattr(appmod.state, "roles", _ROLES, raising=False)
    monkeypatch.setattr(inv, "_pool", lambda _request: admin)
    monkeypatch.setattr(orgs_router, "_admin_pool", lambda: admin)
    monkeypatch.setattr(orgs_router, "_org_model_db", model_db)
    monkeypatch.setattr(org_membership, "grant_org_admin", grant)
    monkeypatch.setattr(org_membership, "record_admin_action", record)
    monkeypatch.setattr(org_membership, "assert_not_last_org_admin", not_last)
    monkeypatch.setattr(effective_rows, "record_people", record_people)
    return seen


def _platform_admin() -> Request:
    # Bound to no org of the ones acted on: the platform admin is control-plane only (REQ-1327).
    return _request(PLATFORM_ADMIN, "platform_admin", active_org=None)


async def test_the_platform_admin_grants_org_admin_audited_in_that_org(world):
    answer = await orgs_router.grant_org_admin_role(ORPHANED, GRANTEE, _platform_admin())

    assert answer == {"org_id": ORPHANED, "user_id": GRANTEE, "role_id": ORG_ADMIN_ROLE}
    # The named member holds org_admin, in the org's own store; nobody else was granted anything.
    assert world.grants == [(ORPHANED, GRANTEE, ORPHANED)]
    # The platform admin does not gain org_admin (or anything) there.
    assert all(user != PLATFORM_ADMIN for _store, user, _org in world.grants)
    # One entry, in THAT org's trail, naming the platform admin and the grantee.
    assert world.trail == [
        {
            "store": ORPHANED,
            "org_id": ORPHANED,
            "action": "grant_org_admin",
            "actor_id": PLATFORM_ADMIN,
            "subject_id": GRANTEE,
            "detail": {"org_id": ORPHANED, "role_id": ORG_ADMIN_ROLE},
        }
    ]


async def test_the_platform_admin_revokes_org_admin_audited_identically(world):
    answer = await orgs_router.revoke_org_admin_role(ORPHANED, GRANTEE, _platform_admin())

    assert answer == {
        "revoked": {"org_id": ORPHANED, "user_id": GRANTEE, "role_id": ORG_ADMIN_ROLE}
    }
    # The grantee's org_admin assignment is deleted from that org's own store.
    deletes = [s.compile().params for s in world.models[ORPHANED].statements]
    assert [sorted(p.values()) for p in deletes] == [sorted([GRANTEE, ORG_ADMIN_ROLE])], deletes
    assert world.models[OTHER].statements == []
    # Subject only to the last-org_admin invariant (REQ-1302), asked of that org's store.
    assert world.last_admin_checks == [(ORPHANED, GRANTEE, ORPHANED)]
    assert world.trail == [
        {
            "store": ORPHANED,
            "org_id": ORPHANED,
            "action": "revoke_org_admin",
            "actor_id": PLATFORM_ADMIN,
            "subject_id": GRANTEE,
            "detail": {"org_id": ORPHANED, "role_id": ORG_ADMIN_ROLE},
        }
    ]


async def test_the_platform_admin_cannot_grant_themselves(world):
    with pytest.raises(ApiError) as err:
        await orgs_router.grant_org_admin_role(ORPHANED, PLATFORM_ADMIN, _platform_admin())
    assert err.value.status_code == 403
    assert world.grants == [] and world.trail == []


@pytest.mark.parametrize(
    "act", [orgs_router.grant_org_admin_role, orgs_router.revoke_org_admin_role]
)
async def test_a_caller_who_does_not_administer_the_org_is_refused(world, act):
    # An org_admin of ANOTHER org, acting there, holds every right of org_admin -- in globex.
    outsider = _request("olga", ORG_ADMIN_ROLE, active_org=OTHER)
    with pytest.raises(ApiError) as err:
        await act(ORPHANED, GRANTEE, outsider)
    assert err.value.status_code == 403
    assert world.grants == [] and world.trail == []


@pytest.mark.parametrize(
    "act", [orgs_router.grant_org_admin_role, orgs_router.revoke_org_admin_role]
)
async def test_an_ordinary_member_is_refused(world, act):
    member = _request("mel", "analyst", active_org=ORPHANED)
    with pytest.raises(ApiError) as err:
        await act(ORPHANED, GRANTEE, member)
    assert err.value.status_code == 403
    assert world.grants == [] and world.trail == []


def test_no_org_carries_a_break_glass_key_or_recovery_code():
    # Recovery is the audited grant above, never a secret the org was meant to keep.
    secrets = [
        c
        for c in orgs.c.keys()
        if any(word in c for word in ("break_glass", "recovery", "rescue", "escrow"))
    ]
    assert secrets == []
    routes = [getattr(r, "path", "") for r in orgs_router.router.routes]
    assert not [p for p in routes if "recovery" in p or "break" in p], routes
