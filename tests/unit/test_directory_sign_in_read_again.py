# Copyright (c) 2026 Kenneth Stott
# Canary: 7d0b8c52-3b0e-4f0c-9a6e-61c2f4b92440
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an open pgwire or Bolt connection and a running stream hold once their sign-in is read
again, by the provider they signed in with (REQ-2440, REQ-2404, REQ-812).

What is read again is what a new sign-in would be given now, no more and no less. An entry taken
away where it is held is gone: for Firebase and OIDC in the directory asked after their token, for
LDAP in its own, for a local account in its row. With the last one gone, the list Provisa holds for
the person or the role's default applies. A Firebase token that says other than the account holds
ends the sign-in."""

# Requirements: REQ-2440, REQ-2404, REQ-812, REQ-2219, REQ-1382

from __future__ import annotations

import asyncio
import base64
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.auth import directory_lookup, standing
from provisa.auth.ldap_directory import LdapDirectory
from provisa.auth.models import SignInAgain
from provisa.auth.wiring import build_auth_provider
from provisa.core.request_context import current_session_vars
from provisa.entitlements import runtime
from provisa.entitlements.lists import effective_lists, parse_idp_entitlements
from tests.unit.test_directory_lookup import (  # noqa: F401 -- the fixtures
    _ORDERS,
    _PAY,
    _config,
    idp,
    ldap,
    subscribing,
)
from tests.unit.test_wire_standing import (  # noqa: F401 -- the fixtures
    PASSWORD,
    WHO,
    Pgwire,
    _held,
    connect,
    plane,
)

_BOTH, _ONE = ("hr.pay", "sales.orders"), ("sales.orders",)


class _SignIn:
    """The person ``WHO``, an analyst, who signs in through one provider."""

    #: Firebase's: the claims of the token signed in with, and the account.
    token: dict[str, Any]
    record: SimpleNamespace

    def __init__(self, provider: str, plane, ldap, idp) -> None:  # noqa: F811
        self.provider, self._plane, self._ldap, self._idp = provider, plane, ldap, idp
        self.config = {**_config(provider), "default_role": "analyst", "role_mapping": []}
        self.config["firebase"] = {"project_id": "p"}
        searched = {**self.config["directory"]["ldap"], "user_id_attribute": "uid"}
        self.config["ldap"] = searched

    def holds(self, *groups: str) -> None:
        if self.provider == "basic":
            attributes = json.dumps({"groups": groups})
            self._plane.write(
                f"UPDATE public.local_users SET attributes = '{attributes}' WHERE id = '{WHO}'"
            )
            self._plane.watched()
        else:
            self._ldap.groups[WHO] = list(groups)

    @property
    def secret(self) -> str:
        """What the person signs in with: a token, or their password."""
        if self.provider == "oidc":
            return self._idp.token({"sub": WHO, "roles": ["analyst"]})
        return "a-firebase-id-token" if self.provider == "firebase" else PASSWORD

    async def signs_in(self):
        provider = build_auth_provider(self.config, admin_pool=self._plane.state.admin_db)
        if self.secret != PASSWORD:
            return await provider.token_validators["bearer"](self.secret)
        password = base64.b64encode(f"{WHO}:{PASSWORD}".encode()).decode()
        return await provider.token_validators["basic"](password)


@pytest.fixture(params=["firebase", "oidc", "ldap", "basic"])
def person(request, plane, ldap, idp, monkeypatch) -> _SignIn:  # noqa: F811
    from firebase_admin import auth as firebase_auth

    from provisa.auth.providers import firebase

    claims = {"roles": ["analyst"]}
    token = {"uid": WHO, "sub": WHO, "exp": int(time.time()) + 3600, **claims}
    record = SimpleNamespace(
        uid=WHO,
        email=None,
        email_verified=False,
        display_name=None,
        photo_url=None,
        phone_number=None,
        disabled=False,
        custom_claims=claims,
    )
    sdk = SimpleNamespace(
        verify_id_token=lambda _token: dict(token),
        get_user=lambda _uid: record,
        InvalidIdTokenError=firebase_auth.InvalidIdTokenError,
        ExpiredIdTokenError=firebase_auth.ExpiredIdTokenError,
        RevokedIdTokenError=firebase_auth.RevokedIdTokenError,
        UserDisabledError=firebase_auth.UserDisabledError,
        UserNotFoundError=firebase_auth.UserNotFoundError,
    )
    monkeypatch.setattr(firebase, "firebase_auth", sdk)
    monkeypatch.setattr(firebase, "firebase_admin", SimpleNamespace(_apps={"p": object()}))
    # The person's own bind, which LDAP's sign-in checks their password with.
    bound = SimpleNamespace(bound=True, unbind=lambda: None)
    monkeypatch.setattr(LdapDirectory, "_connect", lambda _self, _dn, _password: bound)
    person = _SignIn(request.param, plane, ldap, idp)
    person.token, person.record = token, record
    person.holds(_ORDERS, _PAY)
    return person


@pytest.fixture
def clock(monkeypatch):
    """The monotonic clock a standing and the directory lookup read, moved by the test."""
    now = [1000.0]
    moved: Any = SimpleNamespace(time=time.time, monotonic=lambda: now[0])
    monkeypatch.setattr(standing, "time", moved)
    monkeypatch.setattr(directory_lookup, "time", moved)
    return now


def _tables(identity) -> tuple[str, ...]:
    lists = parse_idp_entitlements(identity.raw_claims, identity.entitlements_claim)
    return tuple(sorted(lists.get("analyst", {}).get("tables", ())))


@pytest.mark.unbound
def test_an_open_connection_holds_what_its_person_holds(plane, person, connect, clock):  # noqa: F811
    plane.state.auth_config.update(person.config)
    plane.grant("analyst")
    plane.watched()
    connection = connect(person.secret)

    def held() -> tuple[str, ...]:
        clock[0] += 5
        assert connection.asks() == "served"
        session = connection.session
        signed_in = session if connect is Pgwire else session._sign_in
        return _tables(signed_in.identity)

    assert [held() for _ in range(3)] == [_BOTH] * 3
    person.holds(_ORDERS)
    assert [held() for _ in range(2)] == [_ONE] * 2
    person.holds()
    assert [held() for _ in range(2)] == [()] * 2
    assert person.provider != "basic" or person._ldap.asked == []


@pytest.mark.parametrize(
    ("person", "source"),
    [
        ("firebase", "claims"),
        ("firebase", "provisa"),
        ("oidc", "claims"),
        ("oidc", "provisa"),
        ("ldap", "claims"),
        ("ldap", "provisa"),
        ("basic", "claims"),
        ("basic", "provisa"),
    ],
    indirect=["person"],
)
async def test_a_running_stream_holds_what_its_person_holds(plane, person, subscribing, source):  # noqa: F811
    from provisa.auth.models import AuthProvider

    asked = 0
    ask_again = AuthProvider.ask_again

    async def counted(provider, identity):
        nonlocal asked
        asked += 1
        return await ask_again(provider, identity)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(AuthProvider, "ask_again", counted)
        response = await subscribing(
            source, {}, person.config, await person.signs_in(), plane.state.admin_db
        )
        frames = response.body_iterator.__aiter__()

        async def tables() -> tuple[str, ...]:
            frame = json.loads(str(await frames.__anext__()).removeprefix("data: "))
            return tuple(frame["data"]["tables"])

        async with asyncio.timeout(20):
            assert await tables() == _BOTH
            while asked < 3:
                assert await tables() == _BOTH
            person.holds(_ORDERS)
            while await tables() != _ONE:
                pass
            before = asked
            while asked < before + 2:
                assert await tables() == _ONE
            person.holds()
            while await tables() != ():
                pass
        await frames.aclose()


def _signed_in(connection) -> Any:
    session = connection.session
    return (session if isinstance(connection, Pgwire) else session._sign_in).identity


@pytest.mark.unbound
@pytest.mark.parametrize("without_it", ["the role's default", "the list Provisa holds"])
def test_with_the_last_entry_gone_the_next_list_in_rank_applies(
    plane,  # noqa: F811
    person,
    connect,  # noqa: F811
    clock,
    without_it,
):
    """On an open connection as at a new sign-in, one entry after the other."""
    plane.state.auth_config.update(person.config)
    plane.grant("analyst")
    plane.watched()
    defaults = {"tables": ["hr.staff"]}
    if without_it == "the list Provisa holds":
        plane.state.held_entitlements = _held("hr.leave")
    connection = connect(person.secret)

    def in_force(of) -> tuple[str, tuple[str, ...]]:
        identity = _signed_in(of)
        idp_lists = parse_idp_entitlements(identity.raw_claims, identity.entitlements_claim)
        held = runtime.held_of(plane.state, identity.user_id)
        tables = effective_lists("analyst", idp_lists, held, defaults)["tables"]
        return tables.origin, tuple(sorted(tables.identifiers))

    def now() -> tuple[str, tuple[str, ...]]:
        clock[0] += 60
        assert connection.asks() == "served"
        assert in_force(connection) == in_force(connect(person.secret))
        return in_force(connection)

    assert now() == ("idp", _BOTH)
    person.holds(_ORDERS)
    assert now() == ("idp", _ONE)
    person.holds()
    after = ("role", ("hr.staff",)) if "default" in without_it else ("provisa", ("hr.leave",))
    assert [now(), now()] == [after] * 2


async def test_a_directory_no_longer_configured_gives_no_list(ldap, idp):  # noqa: F811
    ldap.groups["alice"] = [_ORDERS]
    config = _config()
    token = idp.token({"sub": "alice", "roles": ["analyst"]})
    identity = await build_auth_provider(config).token_validators["bearer"](token)
    assert _tables(identity) == _ONE
    without = {name: value for name, value in config.items() if name != "directory"}
    assert _tables(await build_auth_provider(without).ask_again(identity)) == ()


# --- a Firebase token and the account's custom claims ---------------------------------------------

_firebase = pytest.mark.parametrize("person", ["firebase"], indirect=True)
_OUTDATED = "the account no longer holds what this connection signed in with; sign in again"
_READ = {
    "an attribute": {"area": "north"},
    "a Hasura attribute": {"https://hasura.io/jwt/claims": {"x-hasura-area": "north"}},
    "a list among its groups": {"groups": ["team", _PAY]},
    "nested lists": {"reach": {"analyst": {"tables": ["hr.pay"]}}},
    "a claim a role is mapped from": {"teams": ["fraud"]},
}


def _reads_claims(person: _SignIn) -> None:
    person.config["firebase"] = {"project_id": "p", "entitlements_claim": "reach"}
    rule = {"type": "contains", "claim": "teams", "value": "fraud", "role": "analyst"}
    person.config["role_mapping"] = [rule]


def _connected(plane, person, connect):  # noqa: F811
    plane.state.auth_config.update(person.config)
    plane.grant("analyst")
    plane.watched()
    return connect(person.secret)


def _told(connection) -> list[tuple]:
    """What the client is told by the next statement, which ends the connection."""
    if isinstance(connection, Pgwire):
        from provisa.pgwire.server import _SignedOut

        with pytest.raises(_SignedOut):
            connection.handler._admitted(connection.ctx)
        connection.syncs()
        return connection.errors
    assert not asyncio.run(connection.session._admitted())
    return connection.failures


@_firebase
@pytest.mark.unbound
@pytest.mark.parametrize("claims", _READ.values(), ids=_READ)
@pytest.mark.parametrize("had", [True, False], ids=["taken off since", "never on it"])
def test_a_claim_the_account_does_not_have_ends_the_connection(
    plane,  # noqa: F811
    person,
    connect,  # noqa: F811
    clock,
    claims,
    had,
):
    _reads_claims(person)
    person.token.update(claims)
    if had:
        person.record.custom_claims = {"roles": ["analyst"], **claims}
    connection = _connected(plane, person, connect)
    clock[0] += 5
    if had:
        assert connection.asks() == "served"
        person.record.custom_claims = {"roles": ["analyst"]}
        clock[0] += 5
    code = ("FATAL", "28000") if connect is Pgwire else ("Neo.ClientError.Security.TokenExpired",)
    assert _told(connection) == [(*code, _OUTDATED)]


_OTHER = {
    "a role": ({"roles": ["analyst"]}, {"roles": ["analyst", "steward"]}),
    "an attribute": ({"area": "north"}, {"area": "south"}),
    "an attribute the token has empty": ({"area": None}, {"area": "south"}),
    "a list the token has empty": ({"groups": []}, {"groups": [_PAY]}),
    "nested lists": (
        {"reach": {"analyst": {"tables": ["hr.pay"]}}},
        {"reach": {"analyst": {"tables": ["hr.pay", "sales.orders"]}}},
    ),
    "a claim a role is mapped from": ({"teams": ["fraud"]}, {"teams": ["fraud", "audit"]}),
}


@_firebase
@pytest.mark.unbound
@pytest.mark.parametrize(("said", "held"), _OTHER.values(), ids=_OTHER)
@pytest.mark.parametrize("same", [True, False], ids=["changed since", "never the same"])
def test_a_claim_the_account_has_otherwise_ends_the_connection(
    plane,  # noqa: F811
    person,
    connect,  # noqa: F811
    clock,
    said,
    held,
    same,
):
    _reads_claims(person)
    person.token.update(said)
    if same:
        person.record.custom_claims = {"roles": ["analyst"], **said}
    connection = _connected(plane, person, connect)
    if same:
        clock[0] += 5
        assert connection.asks() == "served"
    person.record.custom_claims = {"roles": ["analyst"], **held}
    clock[0] += 5
    assert [told[-1] for told in _told(connection)] == [_OUTDATED]


@_firebase
@pytest.mark.unbound
def test_a_role_claim_taken_off_the_account_ends_the_connection(plane, person, connect, clock):  # noqa: F811
    connection = _connected(plane, person, connect)
    person.record.custom_claims = None
    clock[0] += 5
    assert [told[-1] for told in _told(connection)] == [_OUTDATED]


@_firebase
@pytest.mark.unbound
def test_what_no_right_rests_on_ends_nothing(plane, person, connect, clock):  # noqa: F811
    """A claim Provisa reads for nothing, on the account otherwise or not at all, one Firebase
    issues itself, and one the account was given after the sign-in and has lost again."""
    _reads_claims(person)
    person.token.update(badges=["blue"], theme={"dark": True}, provider_id="anonymous")
    unread = {"roles": ["analyst"], "badges": ["red"]}
    person.token["firebase"] = {"sign_in_provider": "anonymous"}
    connection = _connected(plane, person, connect)
    given = {**unread, "area": "north"}
    for claims in (given, unread, given):
        person.record.custom_claims = claims
        clock[0] += 5
        assert connection.asks() == "served"
        assert _signed_in(connection).raw_claims.get("area") == claims.get("area")


#: Each claim of the profile, where the account has it.
_FIELDS = {
    "name": "display_name",
    "email": "email",
    "picture": "photo_url",
    "phone_number": "phone_number",
}


@_firebase
@pytest.mark.unbound
@pytest.mark.parametrize("claim", _FIELDS)
@pytest.mark.parametrize("now", ["ALL", None], ids=["the account's own", "none"])
@pytest.mark.parametrize("same", [True, False], ids=["changed since", "never the same"])
def test_a_profile_claim_the_account_has_otherwise_ends_the_connection(
    plane,  # noqa: F811
    person,
    connect,  # noqa: F811
    clock,
    claim,
    now,
    same,
):
    """A person sets their own profile: its value never stands in for the token's."""
    person.token[claim] = "north"
    if same:
        setattr(person.record, _FIELDS[claim], "north")
    connection = _connected(plane, person, connect)
    if same:
        clock[0] += 5
        assert connection.asks() == "served"
        assert _signed_in(connection).raw_claims[claim] == "north"
    setattr(person.record, _FIELDS[claim], now)
    clock[0] += 5
    assert [told[-1] for told in _told(connection)] == [_OUTDATED]


@_firebase
async def test_an_address_verified_or_not_since_asks_for_a_new_sign_in(person):
    provider = build_auth_provider(person.config)
    for said in (True, False):
        person.token.update(email="a@x.test", email_verified=said)
        person.record.email, person.record.email_verified = "a@x.test", said
        signed_in = await provider.ask_again(await person.signs_in())
        assert (signed_in.email, signed_in.email_verified) == ("a@x.test", said)
        person.record.email_verified = not said
        with pytest.raises(SignInAgain):
            await provider.ask_again(signed_in)


@_firebase
async def test_the_profile_read_again_is_the_tokens(person):
    """What the account was given since is taken over, and lost again with it. A token may say of an
    account with no address that its address is not verified, as the account does."""
    person.token.update(email_verified=False, name="Old")
    person.record.display_name = "Old"
    provider = build_auth_provider(person.config)
    signed_in = await person.signs_in()
    now = await provider.ask_again(signed_in)
    assert (now.raw_claims, now.email, now.display_name) == (signed_in.raw_claims, None, "Old")
    person.record.email, person.record.phone_number = "new@x.test", "+1"
    now = await provider.ask_again(now)
    assert now.raw_claims == {
        **signed_in.raw_claims,
        "email": "new@x.test",
        "phone_number": "+1",
    }
    assert (now.email, now.email_verified) == ("new@x.test", False)
    person.record.email = None
    now = await provider.ask_again(now)
    assert "email" not in now.raw_claims and now.email is None


@_firebase
async def test_a_custom_claim_named_like_a_profile_field_stands_over_it(person):
    """As a new sign-in is given it: the account's own field says nothing beside it."""
    given = {"name": "north", "email": "north@x.test"}
    person.token.update(given)
    person.record.custom_claims = {"roles": ["analyst"], **given}
    person.record.display_name, person.record.email = "ALL", "all@x.test"
    now = await build_auth_provider(person.config).ask_again(await person.signs_in())
    assert (now.display_name, now.email) == ("north", "north@x.test")
    assert {name: now.raw_claims[name] for name in given} == given


def _disabled(person: _SignIn) -> None:
    """The person's account is disabled where it is held, and its record remains."""
    person.record.disabled = True
    person._ldap.given = {"uid": [WHO.encode()], "userAccountControl": [b"514"]}
    if person.provider == "basic":
        person._plane.write(f"UPDATE public.local_users SET is_active = false WHERE id = '{WHO}'")
        person._plane.watched()


_outside = pytest.mark.parametrize("person", ["firebase", "ldap"], indirect=True)


@_outside
@pytest.mark.unbound
def test_a_disabled_account_ends_the_connection(plane, person, connect, clock):  # noqa: F811
    connection = _connected(plane, person, connect)
    clock[0] += 5
    assert connection.asks() == "served"
    _disabled(person)
    clock[0] += 5
    assert len(_told(connection)) == 1


_ACTS_AS_ANALYST = {"area": "north", "user_id": WHO, "role": "analyst", "acting_roles": "analyst"}


@pytest.fixture
def frames_of(plane, subscribing, monkeypatch):  # noqa: F811
    """The frames of a stream opened for a person, each telling the area its read compares."""
    from provisa.auth.derived_roles import session_vars_scope

    async def _area(*_args, **_kwargs):
        return {"data": {"vars": current_session_vars.get()}}

    monkeypatch.setattr("provisa.api.data.endpoint._handle_query", _area)

    async def opened(person: _SignIn, source: str):
        with session_vars_scope(_ACTS_AS_ANALYST):  # as the middleware binds them
            response = await subscribing(
                source, {}, person.config, await person.signs_in(), plane.state.admin_db
            )
        frames = response.body_iterator.__aiter__()

        async def frame() -> dict:
            return json.loads(str(await frames.__anext__()).removeprefix("data: "))

        return frame

    return opened


@_firebase
@pytest.mark.parametrize("source", ["claims", "provisa"])
async def test_a_running_stream_compares_the_attributes_its_person_has(person, frames_of, source):
    """The account was given the attribute after the sign-in: no token says other than it."""
    person.record.custom_claims = {"roles": ["analyst"], "area": "north"}
    frame = await frames_of(person, source)
    async with asyncio.timeout(20):
        assert (await frame())["data"]["vars"] == _ACTS_AS_ANALYST
        person.record.custom_claims = {"roles": ["analyst"], "area": "south"}
        while (now := (await frame())["data"]["vars"])["area"] == "north":
            pass
    assert {name: now[name] for name in _ACTS_AS_ANALYST} == {**_ACTS_AS_ANALYST, "area": "south"}


@_firebase
@pytest.mark.parametrize("source", ["claims", "provisa"])
@pytest.mark.parametrize("held", [{}, {"area": "south"}], ids=["not at all", "otherwise"])
async def test_a_claim_the_account_does_not_have_as_said_ends_the_stream(
    person, frames_of, source, held
):
    person.token["area"] = "north"
    person.record.custom_claims = {"roles": ["analyst"], **held}
    frame = await frames_of(person, source)
    async with asyncio.timeout(20):
        while "errors" not in (last := await frame()):
            pass
    assert last["errors"][0]["extensions"]["code"] == "subscribe.owner_sign_in_expired"


@_firebase
@pytest.mark.parametrize("source", ["claims", "provisa"])
@pytest.mark.parametrize("claim", _FIELDS)
async def test_a_profile_claim_the_account_has_otherwise_ends_the_stream(
    person, frames_of, source, claim
):
    person.token[claim] = "north"
    setattr(person.record, _FIELDS[claim], "ALL")
    frame = await frames_of(person, source)
    async with asyncio.timeout(20):
        while "errors" not in (last := await frame()):
            pass
    assert last["errors"][0]["extensions"]["code"] == "subscribe.owner_sign_in_expired"


_EVERY_SIGN_IN_AND_SOURCE = pytest.mark.parametrize(
    ("person", "source"),
    [
        (person, source)
        for person in ("firebase", "ldap", "basic")
        for source in ("claims", "provisa")
    ],
    indirect=["person"],
)


def _no_directory(person: _SignIn) -> None:
    """No directory is asked after the sign-in: the provider alone says what the person holds."""
    del person.config["directory"]


async def _last_code(frame) -> str:
    async with asyncio.timeout(20):
        while "errors" not in (last := await frame()):
            pass
    return last["errors"][0]["extensions"]["code"]


@_EVERY_SIGN_IN_AND_SOURCE
@pytest.mark.parametrize("directory", [True, False], ids=["a directory", "no directory"])
async def test_an_account_that_no_longer_signs_in_ends_the_stream(
    person, frames_of, source, directory
):
    if not directory:
        _no_directory(person)
    frame = await frames_of(person, source)
    _disabled(person)
    assert await _last_code(frame) == "subscribe.owner_role_lost"


_down = pytest.mark.parametrize("person", ["firebase", "ldap"], indirect=True)


def _unreachable(person: _SignIn) -> None:
    """Where the person's account is held cannot be asked."""
    from firebase_admin.exceptions import UnavailableError

    from provisa.auth.providers import firebase

    def _unavailable(_uid):
        raise UnavailableError("unavailable")

    firebase.firebase_auth.get_user = _unavailable
    person._ldap.down = True


@_down
@pytest.mark.parametrize("source", ["claims", "provisa"])
async def test_an_outage_ends_the_stream_wherever_the_roles_are_held(person, frames_of, source):
    frame = await frames_of(person, source)
    assert "data" in await frame()
    _unreachable(person)
    async with asyncio.timeout(20):
        while "errors" not in (last := await frame()):
            pass
    [error] = last["errors"]
    # As where the roles are the sign-in's claims: the stream is not served on what was read before.
    unreachable = {"ldap": "LdapUnreachable", "firebase": "DirectoryUnreachable"}[person.provider]
    assert (error["message"], error["extensions"]["type"]) == ("Internal server error", unreachable)


@_firebase
@pytest.mark.parametrize(("region", "held"), [("eu", True), ("us", False)])
async def test_a_stream_acts_as_a_derived_role_while_its_attribute_gives_it(person, region, held):
    """However long it runs: a reload of the model drops a meta-role no request named lately."""
    from provisa.auth.derived_roles import session_vars_scope
    from provisa.entitlements.runtime import entitlements_scope
    from provisa.security.rights import META_PREFIX
    from provisa.subscriptions.owner import ReadsAs, holds, owner_of

    acting = f"{META_PREFIX}analyst+region+region__eu"
    state: Any = SimpleNamespace(
        auth_config={**person.config, "assignments_source": "claims"},
        admin_db=None,
        multitenancy=False,
        org_id="default",
        config=None,
        roles={},
        platform_roles={},
        user_attributes={WHO: {"region": "eu"}},
        settings_overrides={"derived_roles": [{"attribute": "region", "description": "Region"}]},
        meta_roles={acting: ("analyst",)},
        meta_qualifiers={acting: ("region", "region__eu")},
    )
    identity = await person.signs_in()
    request = SimpleNamespace(state=SimpleNamespace(identity=identity, active_org_id=None))
    with session_vars_scope({"role": acting, "region": "eu"}), entitlements_scope(identity):
        owner, reads = owner_of(request, state, acting), ReadsAs()
    state.meta_roles, state.meta_qualifiers = {}, {}
    state.user_attributes = {WHO: {"region": region}}
    assert await holds(state, owner, reads) is held
