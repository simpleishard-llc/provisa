# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0b7c2a-6f41-4d8e-9a37-2c1d8b4f90e6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2293: deleting an org writes a platform audit entry naming the org, the actor and the time.

The org's own administrative trail is dropped with its schema, so the entry goes to the platform's
trail: the deployment org's model store (state.platform_model_db). It is written once the org is
gone; a delete that is refused records nothing.
"""

# Requirements: REQ-2293, REQ-1312

from __future__ import annotations

import types
from contextlib import asynccontextmanager
from typing import cast

import pytest
from fastapi import Request

import provisa.api.app as appmod
from provisa.api.admin import invites_router
from provisa.api.admin import orgs_router
from provisa.api.errors import ApiError
from provisa.core import org_membership

ORG = "acme"
PLATFORM_ORG = "root"


def _request(user_id: str) -> Request:
    identity = types.SimpleNamespace(user_id=user_id, roles=[], acting_roles=[])
    return cast(Request, types.SimpleNamespace(state=types.SimpleNamespace(identity=identity)))


class _OrgRowConn:
    async def execute_core(self, _stmt):
        return types.SimpleNamespace(fetchone=lambda: (ORG, "ready", "Acme Corp"))


class _AdminPool:
    @asynccontextmanager
    async def acquire(self):
        yield _OrgRowConn()


@pytest.fixture
def trail(monkeypatch):
    """What reaches the administrative trail, and the order of the destroy and the write."""
    events: list[tuple] = []
    platform_db = object()

    async def _gate(_request, _org_id):
        return None

    async def _destroy(org_id: str) -> None:
        events.append(("destroy", org_id))

    async def _record(model_db, **entry):
        events.append(("record", model_db, entry))

    monkeypatch.setattr(invites_router, "_require_org_admin_rights", _gate)
    monkeypatch.setattr(orgs_router, "_admin_pool", lambda: _AdminPool())
    monkeypatch.setattr(orgs_router, "destroy_org", _destroy)
    monkeypatch.setattr(org_membership, "record_admin_action", _record)
    monkeypatch.setattr(appmod.state, "org_id", PLATFORM_ORG, raising=False)
    monkeypatch.setattr(
        type(appmod.state), "platform_model_db", property(lambda _self: platform_db)
    )
    return types.SimpleNamespace(events=events, platform_db=platform_db)


async def test_deleting_an_org_records_it_on_the_platform_trail(trail):
    await orgs_router.delete_org(ORG, _request("alice"), confirm=ORG)

    assert trail.events == [
        ("destroy", ORG),
        (
            "record",
            trail.platform_db,
            {
                "org_id": PLATFORM_ORG,
                "action": "delete_org",
                "actor_id": "alice",
                "subject_id": ORG,
                "detail": {"org_id": ORG, "org_name": "Acme Corp"},
            },
        ),
    ]


async def test_a_refused_delete_records_nothing(trail, monkeypatch):
    async def _refuse(org_id: str) -> None:
        raise ApiError(409, "orgs.region_store_unreachable", "unreachable")

    monkeypatch.setattr(orgs_router, "destroy_org", _refuse)
    with pytest.raises(ApiError):
        await orgs_router.delete_org(ORG, _request("alice"), confirm=ORG)
    assert trail.events == []


async def test_an_unconfirmed_delete_records_nothing(trail):
    with pytest.raises(ApiError):
        await orgs_router.delete_org(ORG, _request("alice"), confirm=None)
    assert trail.events == []
