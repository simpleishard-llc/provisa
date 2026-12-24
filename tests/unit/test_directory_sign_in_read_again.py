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

Each person keeps the entitlement lists they signed in with, however often they are read again, and
loses one where it is held once it is taken away there: for Firebase and OIDC in the directory asked
after their token, for LDAP in its own, for a local account in its row."""

# Requirements: REQ-2440, REQ-2404, REQ-812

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
from provisa.auth.wiring import build_auth_provider
from provisa.entitlements.lists import parse_idp_entitlements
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
    connect,
    plane,
)

_BOTH, _ONE = ("hr.pay", "sales.orders"), ("sales.orders",)


class _SignIn:
    """The person ``WHO``, an analyst, who signs in through one provider."""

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
    assert person.provider != "basic" or person._ldap.asked == []


@pytest.mark.parametrize(
    ("person", "source"),
    [
        ("firebase", "claims"),
        ("firebase", "provisa"),
        ("oidc", "claims"),
        ("oidc", "provisa"),
        ("ldap", "claims"),
        ("basic", "claims"),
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
        await frames.aclose()
