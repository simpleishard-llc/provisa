# Copyright (c) 2026 Kenneth Stott
# Canary: 3c5e0a7d-91f2-4b6e-8d14-2a7f60c9e512
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A running stream reads its owner's sign-in again wherever the roles are held, as an open
pgwire or Bolt connection does (REQ-2440, REQ-812, REQ-2404).

``auth.assignments_source: provisa`` with no ``auth.directory`` is what a multi-tenant deployment
runs: a provider that can be asked (LDAP, Firebase) is asked on the interval an open connection
asks it on, and one that cannot be asked ends the stream. A token that cannot be asked (OIDC) ends
the stream when it ends, and the org's present attributes for the person are compared meanwhile. A
role the sign-in's claims are mapped to holds as it holds for a new sign-in."""

# Requirements: REQ-2440, REQ-812, REQ-2404, REQ-1382, REQ-120

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.auth.models import DIRECTORY_NOT_ASKED, RoleAssignment
from provisa.subscriptions import owner as owner_mod
from tests.unit.test_directory_lookup import (  # noqa: F401 -- the fixtures
    _ORDERS,
    _PAY,
    idp,
    ldap,
    subscribing,
)
from tests.unit.test_directory_sign_in_read_again import (  # noqa: F401 -- the fixtures
    _ACTS_AS_ANALYST,
    _BOTH,
    _ONE,
    _disabled,
    _SignIn,
    frames_of,
    person,  # noqa: F811
)
from tests.unit.test_wire_standing import WHO, plane  # noqa: F401 -- the fixtures

_outside = pytest.mark.parametrize("person", ["firebase", "ldap"], indirect=True)
_oidc = pytest.mark.parametrize("person", ["oidc"], indirect=True)


def _without_directory(who: _SignIn) -> None:
    """No ``auth.directory``: the provider alone says what the person holds."""
    del who.config["directory"]


async def _opened(subscribing, who: _SignIn, plane):  # noqa: F811
    response = await subscribing(
        "provisa", {}, who.config, await who.signs_in(), plane.state.admin_db
    )
    frames = response.body_iterator.__aiter__()

    async def frame() -> dict:
        return json.loads(str(await frames.__anext__()).removeprefix("data: "))

    return frame, frames


async def _ended(frame) -> dict:
    async with asyncio.timeout(10):
        while "errors" not in (last := await frame()):
            pass
    return last["errors"][0]


# --- the provider that can be asked is asked -----------------------------------------------------


def _holds_lists(who: _SignIn, *groups: str) -> None:
    """The person's groups where the provider holds them: Firebase's in the account's custom
    claims, given after the sign-in (a claim its token carries otherwise ends the stream), LDAP's
    in the directory."""
    if who.provider == "firebase":
        who.record.custom_claims = {"roles": ["analyst"], "groups": list(groups)}
    else:
        who.holds(*groups)


@_outside
async def test_a_list_taken_away_reaches_the_running_stream(
    plane,  # noqa: F811
    person,  # noqa: F811
    subscribing,  # noqa: F811
):
    _without_directory(person)
    frame, frames = await _opened(subscribing, person, plane)
    async with asyncio.timeout(10):
        _holds_lists(person, _ORDERS, _PAY)
        while (await frame())["data"]["tables"] != list(_BOTH):
            pass
        _holds_lists(person, _ORDERS)
        while (await frame())["data"]["tables"] != list(_ONE):
            pass
    await frames.aclose()


@_outside
async def test_an_account_that_no_longer_signs_in_ends_the_running_stream(
    plane,  # noqa: F811
    person,  # noqa: F811
    subscribing,  # noqa: F811
):
    _without_directory(person)
    frame, _ = await _opened(subscribing, person, plane)
    _disabled(person)
    assert (await _ended(frame))["extensions"]["code"] == "subscribe.owner_role_lost"


@_outside
async def test_a_provider_that_cannot_be_asked_ends_the_running_stream(
    plane,  # noqa: F811
    person,  # noqa: F811
    subscribing,  # noqa: F811
    monkeypatch,
):
    from firebase_admin import exceptions as firebase_errors

    from provisa.auth.providers import firebase

    _without_directory(person)
    frame, _ = await _opened(subscribing, person, plane)

    def outage(_uid):
        raise firebase_errors.UnavailableError("the service is unavailable")

    monkeypatch.setattr(firebase.firebase_auth, "get_user", outage)
    person._ldap.down = True
    error = await _ended(frame)
    assert error["extensions"]["code"] == "subscribe.owner_not_asked"
    assert error["message"] == f"The subscription ended: {DIRECTORY_NOT_ASKED}"


@pytest.mark.parametrize("person", ["firebase"], indirect=True)
async def test_an_attribute_given_the_account_reaches_the_running_stream(
    plane,  # noqa: F811
    person,  # noqa: F811
    frames_of,  # noqa: F811
):
    """Given after the sign-in: no token says other than the account."""
    _without_directory(person)
    person.record.custom_claims = {"roles": ["analyst"], "area": "north"}
    frame = await frames_of(person, "provisa")
    async with asyncio.timeout(10):
        assert (await frame())["data"]["vars"] == _ACTS_AS_ANALYST
        person.record.custom_claims = {"roles": ["analyst"], "area": "south"}
        while (await frame())["data"]["vars"]["area"] == "north":
            pass


def test_a_stream_asks_again_on_the_interval_an_open_connection_does():
    from provisa.auth import standing

    assert owner_mod.RECHECK == standing._ASK_AGAIN_S


# --- a token that cannot be asked ends with itself -----------------------------------------------


@_oidc
@pytest.mark.parametrize("directory", [True, False], ids=["with a directory", "without one"])
async def test_a_running_stream_ends_with_its_token(
    plane,  # noqa: F811
    person,  # noqa: F811
    subscribing,  # noqa: F811
    monkeypatch,
    directory,
):
    if not directory:
        _without_directory(person)
    identity = await person.signs_in()
    frame, _ = await _opened(subscribing, person, plane)
    assert "data" in await frame()
    ended = identity.credential_ends
    assert ended is not None  # the token's own end
    monkeypatch.setattr(owner_mod, "_now", lambda: float(ended + 60))
    assert (await _ended(frame))["extensions"]["code"] == "subscribe.owner_sign_in_expired"


def _state(config: dict, attributes: dict[str, str], *held: str) -> Any:
    async def assignments(_state, _identity, _org_id):
        return [RoleAssignment(role_id=r, domain_id="*") for r in held]

    return SimpleNamespace(
        auth_config=config,
        admin_db=None,
        multitenancy=False,
        roles={},
        user_attributes={WHO: attributes},
        settings_overrides={},
        config=None,
        held=assignments,
    )


async def _holds(state, owner, reads=None) -> bool:
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr("provisa.auth.held_assignments.held_assignments", state.held)
        return await owner_mod.holds(state, owner, reads)


def _owner(identity, role: str = "analyst"):
    request = SimpleNamespace(state=SimpleNamespace(identity=identity, active_org_id=None))
    return owner_mod.owner_of(request, SimpleNamespace(meta_qualifiers={}), role)


@_oidc
async def test_without_a_directory_the_org_attributes_now_are_compared(person):  # noqa: F811
    from provisa.auth.derived_roles import session_vars_scope
    from provisa.entitlements.runtime import entitlements_scope

    _without_directory(person)
    state = _state({**person.config, "assignments_source": "provisa"}, {"area": "north"}, "analyst")
    identity = await person.signs_in()
    with session_vars_scope(_ACTS_AS_ANALYST), entitlements_scope(identity):
        owner, reads = _owner(identity), owner_mod.ReadsAs()
    state.user_attributes = {WHO: {"area": "south"}}
    assert await _holds(state, owner, reads)
    with reads.scope():
        from provisa.core.request_context import current_session_vars

        assert current_session_vars.get()["area"] == "south"


# --- a role the claims are mapped to ----------------------------------------------------------------


@_oidc
async def test_a_role_only_the_mapping_gives_holds_while_the_mapping_gives_it(person):  # noqa: F811
    """Claims mode: the role a new sign-in's claims map to is held, as on every transport."""
    _without_directory(person)
    rule = {"type": "contains", "claim": "teams", "value": "fraud", "role": "analyst"}
    config = {
        **person.config,
        "assignments_source": "claims",
        "role_mapping": [rule],
        "default_role": "visitor",
    }
    state = _state(config, {})
    identity = await person.signs_in()
    identity.raw_claims["teams"] = ["fraud"]
    owner = _owner(identity)
    assert await _holds(state, owner)
    identity.raw_claims["teams"] = []
    assert not await _holds(state, owner)


@_oidc
async def test_where_provisa_holds_the_roles_a_mapped_role_not_held_holds_nothing(person):  # noqa: F811
    _without_directory(person)
    state = _state({**person.config, "assignments_source": "provisa"}, {}, "viewer")
    owner = _owner(await person.signs_in())
    assert not await _holds(state, owner)
