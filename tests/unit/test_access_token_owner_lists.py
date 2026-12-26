# Copyright (c) 2026 Kenneth Stott
# Canary: 6d6935fe-5725-40e7-a84f-db890ac07af7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1263, REQ-2219: a personal access token carries its owner's entitlement lists as they are when
it is used, whichever provider signs the owner in and whichever transport the token comes by."""

# Requirements: REQ-1263, REQ-2219

from __future__ import annotations

import asyncio
import base64
import io
import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, Request
from sqlalchemy import insert, select
from starlette.testclient import TestClient

from provisa.auth import standing
from provisa.auth.middleware import AuthMiddleware
from provisa.auth.models import NO_END, DirectoryUnreachable, OwnerListsUnread
from provisa.auth.pat import PersonalAccessTokenStore, hash_token
from provisa.auth.wiring import build_auth_provider
from provisa.core.connection_loop import connection_loop
from provisa.core.schema_admin import local_users, user_sign_ins
from provisa.entitlements import runtime
from provisa.entitlements.lists import parse_idp_entitlements
from tests.jwks_double import rsa_key
from tests.unit.test_auth_providers import TestOAuthProviderClaims as _OAuth
from tests.unit.test_auth_providers import _signed
from tests.unit.test_wire_standing import WHO as PERSON
from tests.unit.test_wire_standing import Bolt, Pgwire
from tests.unit.test_wire_standing import plane as plane  # the fixture

ORG = "default"
WHO = "ada"
ORDERS = {"analyst": {"tables": ("sales.orders",)}}
CUSTOMERS = {"analyst": {"tables": ("sales.customers",)}}


def _flat(lists: dict) -> list[str]:
    return [f"provisa:{r}:{k}:{i}" for r, ks in lists.items() for k, ids in ks.items() for i in ids]


class _Oidc:
    """An owner an issuer's token signs in: nothing can be asked between sign-ins."""

    name = "oauth"

    def __init__(self, plane, monkeypatch) -> None:
        self.key = rsa_key()
        self.provider = _OAuth()._provider(monkeypatch, self.key)
        monkeypatch.setattr(
            "provisa.auth.wiring._construct_provider", lambda _config, _pool: self.provider
        )
        self.plane = plane
        self.at = int(time.time())  # what every sign-in of the test is timed from

    def signs_in(self, lists: dict, *, seconds: int = 300, issued: int = -60, **claims: Any) -> Any:
        token = _signed(
            self.key,
            {
                "sub": WHO,
                "iss": _OAuth.ISSUER,
                "aud": "provisa",
                "iat": self.at + issued,
                "exp": self.at + seconds,
                "groups": _flat(lists),
                **claims,
            },
        )
        provider = build_auth_provider({"provider": "oauth"}, admin_pool=self.plane.platform)
        return asyncio.run(provider.validate_credential(token))

    holds = signs_in


class _Ldap:
    """An owner a directory holds, searched by login name."""

    name = "ldap"

    def __init__(self, plane, monkeypatch, who: str = WHO) -> None:
        from provisa.auth.ldap_directory import LdapEntry
        from provisa.auth.providers.ldap import LdapAuthProvider

        settings = SimpleNamespace(
            user_id_attribute="uid", email_attribute=None, display_name_attribute=None
        )
        provider = LdapAuthProvider.__new__(LdapAuthProvider)
        provider._settings = settings  # type: ignore[assignment]
        self.provider, self.plane, self.lists, self.down = provider, plane, {}, False
        self.roles: list[str] = []  # the groups that are role names, beside the lists
        self.gone = False  # the entry no longer signs in

        def _lookup(username: str):
            if self.down:
                from ldap3.core.exceptions import LDAPSocketOpenError

                raise LDAPSocketOpenError("no route")
            if username != "ada.login" or self.gone:
                raise ValueError("Invalid credentials")
            entry = LdapEntry(dn=f"uid={who}", attributes={"uid": who}, raw_attributes={})
            return provider._identity(entry, username, [*self.roles, *_flat(self.lists)])

        provider._lookup_blocking = _lookup  # type: ignore[method-assign]
        provider._authenticate_blocking = lambda username, _p: _lookup(username)  # type: ignore[method-assign]
        monkeypatch.setattr(
            "provisa.auth.wiring._construct_provider", lambda _config, _pool: provider
        )

    def holds(self, lists: dict) -> None:
        self.lists = lists

    def signs_in(self, lists: dict) -> Any:
        self.holds(lists)
        provider = build_auth_provider({"provider": "ldap"}, admin_pool=self.plane.platform)
        password = base64.b64encode(b"ada.login:pw").decode()
        return asyncio.run(provider.token_validators["basic"](password))


class _Firebase:
    """An owner whose account the Admin SDK answers for by its id. Their ID token carries the
    account's claims and any of its own."""

    name = "firebase"

    def __init__(self, plane, monkeypatch) -> None:
        from provisa.auth.providers import firebase as module

        errors = pytest.importorskip("firebase_admin.auth")
        self.lists: dict = {}
        self.roles: list[str] = []
        self.plane = plane
        self.at = int(time.time())  # what every sign-in of the test is timed from
        self.down = self.disabled = False
        provider = module.FirebaseAuthProvider.__new__(module.FirebaseAuthProvider)
        provider._entitlements_claim = "lists"
        provider._project_id = "a-project"
        provider._mapped_claims = frozenset()
        self.provider = provider

        def _get_user(uid: str):
            if self.down:
                from firebase_admin.exceptions import UnavailableError

                raise UnavailableError("unavailable")
            return SimpleNamespace(
                uid=uid,
                email=None,
                email_verified=False,
                display_name=None,
                photo_url=None,
                phone_number=None,
                disabled=self.disabled,
                custom_claims=self._claims() or None,
            )

        monkeypatch.setattr(
            module,
            "firebase_auth",
            SimpleNamespace(
                UserNotFoundError=errors.UserNotFoundError,
                InvalidIdTokenError=errors.InvalidIdTokenError,
                ExpiredIdTokenError=errors.ExpiredIdTokenError,
                RevokedIdTokenError=errors.RevokedIdTokenError,
                UserDisabledError=errors.UserDisabledError,
                get_user=_get_user,
                verify_id_token=lambda _token: dict(self.id_token),
            ),
        )
        monkeypatch.setattr(
            "provisa.auth.wiring._construct_provider", lambda _config, _pool: provider
        )

    def holds(self, lists: dict) -> None:
        self.lists = lists

    def _claims(self) -> dict:
        nested = {r: {k: list(i) for k, i in ks.items()} for r, ks in self.lists.items()}
        return {
            **({"lists": nested} if nested else {}),
            **({"roles": self.roles} if self.roles else {}),
        }

    def signs_in(self, held: dict | None = None, *, issued: int = 0, **own: Any) -> Any:
        """Signs in, the account holding ``held`` when given; ``own``: the ID token's own claims,
        beside the account's or over them."""
        if held is not None:
            self.holds(held)
        self.id_token = {
            "uid": WHO,
            "iat": self.at + issued,
            "exp": self.at + 3600,
            **self._claims(),
            **own,
        }
        provider = build_auth_provider({"provider": "firebase"}, admin_pool=self.plane.platform)
        return asyncio.run(provider.validate_credential("an-id-token"))


@pytest.fixture(params=[_Oidc, _Ldap, _Firebase], ids=lambda kind: kind.name)
def owner(request, control_plane, monkeypatch):
    return request.param(control_plane, monkeypatch)


@pytest.fixture
def issuer(control_plane, monkeypatch) -> _Oidc:
    return _Oidc(control_plane, monkeypatch)


def _issue(plane, user_id: str = WHO, org_id: str = ORG) -> str:
    issued = PersonalAccessTokenStore(plane.platform).issue(
        user_id=user_id, org_id=org_id, name="ci", env_name="prod", scopes=["analyst"]
    )
    return asyncio.run(issued)[0]


def _issue_named(plane, name: str) -> str:
    issued = PersonalAccessTokenStore(plane.platform).issue(
        user_id=WHO, org_id=ORG, name=name, env_name="prod", scopes=["analyst"]
    )
    return asyncio.run(issued)[0]


def _uses(plane, provider: str, secret: str, source: str = "claims") -> Any:
    config = {"provider": provider, "assignments_source": source}
    built = build_auth_provider(config, admin_pool=plane.platform)
    return asyncio.run(built.validate_credential(secret))


def _lists(identity: Any) -> dict:
    return parse_idp_entitlements(identity.raw_claims, identity.entitlements_claim)


def test_a_token_carries_its_owners_lists_and_follows_them(control_plane, owner):
    secret = _issue(control_plane)
    owner.signs_in(ORDERS)
    identity = _uses(control_plane, owner.name, secret)
    assert _lists(identity) == ORDERS
    assert (identity.credential, identity.raw_claims["scopes"]) == ("pat", ["analyst"])
    # Held at once where the provider can be asked for all a sign-in would say; at the owner's next
    # sign-in where it cannot.
    if owner.name == "ldap":
        owner.holds(CUSTOMERS)
    elif owner.name == "oauth":
        owner.signs_in(CUSTOMERS, seconds=600, issued=-30)
    else:
        owner.signs_in(CUSTOMERS, issued=1)
    assert _lists(_uses(control_plane, owner.name, secret)) == CUSTOMERS


def test_an_empty_list_stays_an_empty_list(control_plane, issuer):
    issuer.signs_in({}, groups=["provisa:analyst:tables:"])
    assert _lists(_uses(control_plane, "oauth", _issue(control_plane))) == {
        "analyst": {"tables": ()}
    }


def test_an_owner_with_no_lists_gives_the_token_none(control_plane, owner):
    owner.signs_in({})
    assert _lists(_uses(control_plane, owner.name, _issue(control_plane))) == {}


@pytest.mark.parametrize("provider", ["basic", "simple"])
def test_an_account_of_the_deployments_own_is_read_by_its_id(control_plane, provider):
    pool = control_plane.platform
    if provider == "basic":
        config: dict = {"provider": "basic"}
        user_id = WHO

        async def _account() -> None:
            async with pool.acquire() as conn:
                await conn.execute_core(
                    insert(local_users).values(
                        id=WHO,
                        username="ada.login",
                        password_hash="x",
                        roles=[],
                        attributes={"groups": _flat(ORDERS)},
                    )
                )

        asyncio.run(_account())
    else:
        config = {
            "provider": "simple",
            "allow_simple_auth": True,
            "jwt_secret": "owner-lists-signing-key-of-32-bytes-or-more",
            "simple": {"users": [{"username": WHO, "password_hash": "x", "roles": _flat(ORDERS)}]},
        }
        from provisa.auth.simple_user_ids import SimpleUserIds

        user_id = asyncio.run(SimpleUserIds(pool).id_for(WHO))
    built = build_auth_provider(config, admin_pool=pool)
    identity = asyncio.run(built.validate_credential(_issue(control_plane, user_id)))
    assert _lists(identity) == ORDERS
    assert identity.proven_until is not None  # still kept between requests, as before
    with pytest.raises(ValueError, match="Invalid credentials"):
        asyncio.run(built.validate_credential(_issue(control_plane, "nobody")))


def test_a_token_is_refused_by_name_once_its_owners_sign_in_ends(control_plane, issuer):
    secret = _issue(control_plane)
    with pytest.raises(OwnerListsUnread, match="'ci'.*sign in again"):
        _uses(control_plane, "oauth", secret)
    issuer.signs_in(ORDERS)
    _ended(control_plane)
    with pytest.raises(OwnerListsUnread, match="'ci'.*sign in again"):
        _uses(control_plane, "oauth", secret)
    ends = issuer.signs_in(ORDERS).credential_ends
    assert _uses(control_plane, "oauth", secret).proven_until == ends


def test_lists_that_cannot_be_read_refuse_the_token_by_name(control_plane, issuer):
    issuer.signs_in({}, groups=["provisa:analyst"])
    with pytest.raises(OwnerListsUnread, match="'ci'.*cannot be read"):
        _uses(control_plane, "oauth", _issue(control_plane))


def _ended(control_plane) -> None:
    """The kept sign-in's end has passed."""
    with control_plane.engine().begin() as conn:
        moved = conn.exec_driver_sql(
            "UPDATE public.user_sign_ins SET ends_at = now() - interval '1 second'"
        )
        assert moved.rowcount == 1


@pytest.mark.parametrize(
    ("source", "lists", "works"),
    [
        ("provisa", {}, True),
        ("provisa", ORDERS, False),
        ("provisa", {"analyst": {"tables": ()}}, False),  # a list of nothing is a list
        ("claims", {}, False),
        ("claims", ORDERS, False),
    ],
)
def test_a_sign_ins_end_ends_what_rests_on_it(control_plane, issuer, source, lists, works):
    groups = _flat(lists) or [f"provisa:{r}:{k}:" for r, ks in lists.items() for k in ks]
    issuer.signs_in(lists, groups=groups)
    secret = _issue(control_plane)
    assert _lists(_uses(control_plane, "oauth", secret, source)) == lists
    _ended(control_plane)
    if works:
        after = _uses(control_plane, "oauth", secret, source)
        assert _lists(after) == {}
        assert after.proven_until == NO_END  # the token's row says when it ends
    else:
        with pytest.raises(OwnerListsUnread, match="'ci'.*sign in again"):
            _uses(control_plane, "oauth", secret, source)


def test_an_owner_never_seen_signing_in_leaves_the_token_refused(control_plane, issuer):
    del issuer
    with pytest.raises(OwnerListsUnread, match="'ci'.*sign in again"):
        _uses(control_plane, "oauth", _issue(control_plane), "provisa")


@pytest.mark.parametrize("last_first", [False, True])
@pytest.mark.parametrize(("earlier", "last"), [(ORDERS, CUSTOMERS), ({}, ORDERS), (ORDERS, {})])
def test_the_last_sign_in_is_the_one_kept(control_plane, issuer, earlier, last, last_first):
    """The one issued last, whichever ends later and whichever is presented last."""
    presented = [
        lambda: issuer.signs_in(earlier, issued=-60, seconds=900),
        lambda: issuer.signs_in(last, issued=-30, seconds=60),
    ]
    for present in reversed(presented) if last_first else presented:
        present()
    assert _lists(_uses(control_plane, "oauth", _issue(control_plane), "provisa")) == last


@pytest.mark.parametrize("first", [ORDERS, {}])
def test_of_two_issued_together_the_one_with_lists_is_kept(control_plane, issuer, first):
    at = issuer.at - 60
    for lists in (first, {} if first else ORDERS):
        issuer.signs_in(lists, iat=at)
    assert _lists(_uses(control_plane, "oauth", _issue(control_plane), "provisa")) == ORDERS


def test_a_sign_in_that_does_not_say_when_it_was_issued_holds_until_it_ends(control_plane, issuer):
    issuer.signs_in({}, iat=None)
    secret = _issue(control_plane)
    assert _lists(_uses(control_plane, "oauth", secret, "provisa")) == {}
    _ended(control_plane)
    with pytest.raises(OwnerListsUnread, match="'ci'.*sign in again"):
        _uses(control_plane, "oauth", secret, "provisa")


@pytest.mark.parametrize("kind", [_Ldap, _Firebase], ids=lambda kind: kind.name)
def test_a_provider_that_cannot_be_asked_refuses_the_token_by_name(
    control_plane, monkeypatch, kind
):
    owner = kind(control_plane, monkeypatch)
    owner.signs_in(ORDERS)
    secret = _issue(control_plane)
    assert _uses(control_plane, owner.name, secret).proven_until is None  # asked at each use
    owner.down = True
    with pytest.raises(OwnerListsUnread, match="'ci'.*could not be asked"):
        _uses(control_plane, owner.name, secret)


NARROW = {"analyst": {"tables": ["sales.orders"]}}


def test_a_list_of_the_sign_ins_own_reaches_the_token_until_it_ends(control_plane, monkeypatch):
    owner = _Firebase(control_plane, monkeypatch)
    secret = _issue(control_plane)
    with pytest.raises(OwnerListsUnread, match="'ci'.*sign in again"):
        _uses(control_plane, "firebase", secret, "provisa")  # what it would say is not known
    session = owner.signs_in({}, lists=NARROW)
    assert _lists(session) == ORDERS
    for source in ("provisa", "claims"):
        assert _lists(_uses(control_plane, "firebase", secret, source)) == ORDERS
    _ended(control_plane)
    with pytest.raises(OwnerListsUnread, match="'ci'.*sign in again"):
        _uses(control_plane, "firebase", secret, "provisa")


def test_a_list_of_the_accounts_outlasts_the_sign_in(control_plane, monkeypatch):
    owner = _Firebase(control_plane, monkeypatch)
    owner.signs_in(ORDERS)
    _ended(control_plane)
    assert _lists(_uses(control_plane, "firebase", _issue(control_plane))) == ORDERS


def test_a_token_is_held_to_the_account_and_the_sign_in(control_plane, monkeypatch):
    both = {"analyst": {"tables": ("sales.orders", "sales.customers")}}
    owner = _Firebase(control_plane, monkeypatch)
    owner.signs_in(both, issued=-60)
    secret = _issue(control_plane)
    owner.holds(ORDERS)  # narrower at once
    assert _lists(_uses(control_plane, "firebase", secret)) == ORDERS
    owner.signs_in(issued=-50)
    owner.holds(both)  # wider with the owner's next sign-in, as for the owner
    with pytest.raises(OwnerListsUnread, match="'ci'.*sign in again"):
        _uses(control_plane, "firebase", secret)
    owner.signs_in(both, issued=-40, lists=NARROW)
    with pytest.raises(OwnerListsUnread, match="'ci'.*sign in again"):
        _uses(control_plane, "firebase", secret)


def test_an_owner_who_no_longer_signs_in_leaves_no_token(control_plane, monkeypatch):
    owner = _Firebase(control_plane, monkeypatch)
    owner.disabled = True
    with pytest.raises(ValueError, match="disabled"):
        _uses(control_plane, "firebase", _issue(control_plane))


def test_a_sandbox_visitors_token_is_its_whole_sign_in(control_plane, monkeypatch):
    from provisa.api.demo_sandbox import visitor_user_id
    from provisa.auth.models import AuthIdentity

    owner = _Firebase(control_plane, monkeypatch)
    owner.down = True  # no provider holds an account of theirs, so none is asked
    built = build_auth_provider({"provider": "firebase"}, admin_pool=control_plane.platform)
    token = AuthIdentity(
        user_id=visitor_user_id("sbx1"),
        email=None,
        display_name=None,
        roles=[],
        raw_claims={"scopes": ["sandbox"], "token_name": "sandbox"},
        active_org_id="sbx1",
        credential="pat",
        proven_until=1,
    )
    assert asyncio.run(built.with_owner_lists(token)) is token
    token.user_id = WHO  # a person signed in to their own sandbox has an account
    with pytest.raises(DirectoryUnreachable):
        asyncio.run(built.with_owner_lists(token))


def test_a_token_request_leaves_what_its_owners_sign_in_recorded(
    control_plane, issuer, monkeypatch
):
    recorded: list[str] = []

    async def _records(_pool, identity, *_changed) -> None:
        recorded.append(str(identity.credential))

    monkeypatch.setattr("provisa.auth.middleware._record_idp_attributes", _records)
    monkeypatch.setattr("provisa.auth.middleware._record_idp_entitlements", _records)
    session = issuer.signs_in(ORDERS)
    token = _uses(control_plane, "oauth", _issue(control_plane))
    middleware = AuthMiddleware(
        FastAPI(),
        provider=issuer.provider,
        default_role="analyst",
        db_pool=control_plane.org(ORG),
        admin_pool=control_plane.platform,
        assignments_source="provisa",
        default_org_id=ORG,
    )
    asyncio.run(middleware._upsert_profile(session))
    asyncio.run(middleware._upsert_profile(token))
    assert recorded == ["idp", "idp"]


@pytest.mark.parametrize("setting", ["_entitlements_claim", "_role_claim", "_discovery_url"])
def test_a_sign_in_read_under_other_settings_is_no_answer(control_plane, issuer, setting):
    issuer.signs_in({}, entitlements=NARROW)  # no setting names the claim yet
    secret = _issue(control_plane)
    assert _lists(_uses(control_plane, "oauth", secret, "provisa")) == {}
    setattr(issuer.provider, setting, "entitlements")
    with pytest.raises(OwnerListsUnread, match="'ci'.*sign in again"):
        _uses(control_plane, "oauth", secret, "provisa")
    at = issuer.at
    issuer.signs_in({}, entitlements=NARROW, iat=at - 90)  # an earlier one says nothing of the last
    with pytest.raises(OwnerListsUnread, match="'ci'.*sign in again"):
        _uses(control_plane, "oauth", secret, "provisa")
    issuer.signs_in({}, entitlements=NARROW, iat=at)
    expected = ORDERS if setting == "_entitlements_claim" else {}
    assert _lists(_uses(control_plane, "oauth", secret, "provisa")) == expected


@pytest.mark.parametrize("longer_first", [True, False])
def test_a_token_holds_while_an_alike_sign_in_of_its_owner_does(
    control_plane, issuer, longer_first
):
    longer = {"issued": -60, "seconds": 3000}
    shorter = {"issued": -30, "seconds": 60}
    presented = [longer, shorter] if longer_first else [shorter, longer]
    ends = max([issuer.signs_in(ORDERS, **when).credential_ends for when in presented])
    assert _uses(control_plane, "oauth", _issue(control_plane)).proven_until == ends


def test_an_earlier_sign_in_that_says_otherwise_does_not_extend_the_last(control_plane, issuer):
    issuer.signs_in(ORDERS, issued=-60, seconds=3000)
    ends = issuer.signs_in(CUSTOMERS, issued=-30, seconds=60).credential_ends
    issuer.signs_in(ORDERS, issued=-60, seconds=3000)
    identity = _uses(control_plane, "oauth", _issue(control_plane))
    assert (_lists(identity), identity.proven_until) == (CUSTOMERS, ends)


def _nothing_written_from_a_second_on(monkeypatch) -> None:
    """The clock moves a second on, and from then a sign-in that is written fails the test."""
    from provisa.core.database import Connection

    async def _written(*_a, **_k):
        raise AssertionError("written")

    monkeypatch.setattr(Connection, "upsert", _written)
    clock = time.time
    monkeypatch.setattr(time, "time", lambda: clock() + 1)


def test_the_same_sign_in_a_second_later_writes_nothing(control_plane, owner, monkeypatch):
    del control_plane
    owner.signs_in(ORDERS)
    _nothing_written_from_a_second_on(monkeypatch)
    owner.signs_in(ORDERS)


def test_a_sign_in_presented_again_writes_nothing(control_plane, issuer, monkeypatch):
    issuer.signs_in(ORDERS, issued=-60, seconds=3000)
    issuer.signs_in(ORDERS, issued=-30, seconds=60)
    _nothing_written_from_a_second_on(monkeypatch)
    issuer.signs_in(ORDERS, issued=-60, seconds=2990)
    issuer.signs_in(ORDERS, issued=-30, seconds=60)


@pytest.mark.parametrize("provider", ["oauth", "ldap", "firebase", "basic"])
@pytest.mark.parametrize("account", ["root", "platform-admin"])
def test_a_superusers_token_is_refused_by_what_is_true_of_it(
    control_plane, monkeypatch, provider, account
):
    if provider != "basic":
        kind = {"oauth": _Oidc, "ldap": _Ldap, "firebase": _Firebase}[provider]
        kind(control_plane, monkeypatch)
        if provider == "firebase":
            from provisa.auth.providers import firebase as module

            sdk: Any = module.firebase_auth

            def _unknown(_uid: str):
                raise sdk.UserNotFoundError("no such user")

            sdk.get_user = _unknown
    config = {"provider": provider, "superuser": {"username": "root", "password": "pw"}}
    built = build_auth_provider(config, admin_pool=control_plane.platform)
    with pytest.raises(OwnerListsUnread, match="'ci'.*superuser") as refused:
        asyncio.run(built.validate_credential(_issue(control_plane, account)))
    assert "sign in again" not in str(refused.value)


@pytest.mark.parametrize("groups", [["provisa:analyst:tables:sales.orders"], []])
def test_a_directorys_groups_of_the_owner_are_the_tokens_too(control_plane, issuer, groups):
    """REQ-2440: a directory asked for the groups of the issuer's subject."""
    from provisa.auth.directory_lookup import DirectoryLookup

    lookup = DirectoryLookup(SimpleNamespace(groups_of=lambda _subject: groups))  # type: ignore[arg-type]
    issuer.provider.directory = lookup
    session = issuer.signs_in({})
    token = _uses(control_plane, "oauth", _issue(control_plane), "provisa")
    assert _lists(token) == _lists(session) == (ORDERS if groups else {})
    assert token.directory_asked_at == session.directory_asked_at
    assert token.proven_until is not None
    assert token.proven_until <= time.time() + 5  # the directory's answer holds no longer
    _ended(control_plane)  # the token alone carried no list, so nothing of it ends
    again = _uses(control_plane, "oauth", _issue_named(control_plane, "cd"), "provisa")
    assert _lists(again) == _lists(session)


def test_what_a_removed_accounts_sign_in_said_goes_with_it(control_plane, issuer):
    from provisa.core.org_membership import remove_account

    issuer.signs_in(ORDERS)
    org = control_plane.org(ORG)

    async def _org(_org_id):
        return org

    async def _left() -> list:
        await remove_account(control_plane.platform, org, WHO, model_db_of=_org, record_db_of=_org)
        async with control_plane.platform.acquire() as conn:
            return (await conn.execute_core(select(user_sign_ins.c.user_id))).fetchall()

    assert asyncio.run(_left()) == []


def test_only_a_sign_in_that_says_something_new_moves_the_access_stamp(control_plane, issuer):
    """A kept principal and an open connection are resolved again when the stamp moves."""

    def _stamp() -> int:
        with control_plane.engine().begin() as conn:
            return conn.exec_driver_sql(
                "SELECT stamp FROM public.config_stamp WHERE kind = 'access'"
            ).scalar_one()

    issuer.signs_in(ORDERS, seconds=300)
    before = _stamp()
    issuer.signs_in(ORDERS, seconds=600, issued=-40)
    assert _stamp() == before
    issuer.signs_in(CUSTOMERS, seconds=900, issued=-20)
    assert _stamp() > before


# --- what is read ---------------------------------------------------------------------------------


def test_a_token_reads_what_its_owner_reads(control_plane, issuer, monkeypatch):
    from provisa.compiler.names_table import context_names
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.entitlements.mask import MaskCache
    from provisa.pgwire import _pipeline
    from tests.unit.test_req_913_one_parse import _state

    state = _state()
    for name, value in {
        "org_id": ORG,
        "user_attributes": {},
        "idp_entitlements": {},
        "held_entitlements": {},
        "role_owner_rows": {},
        "pg_source_enums": {},
        "entitlement_masks": MaskCache(),
        "data_product_refs": {},
        "agent_refs": (),
        "glossary_term_refs": {},
        "judgment_basis_ids": (),
        "meta_roles": {},
    }.items():
        setattr(state, name, value)
    state.roles["analyst"][runtime.OWN_DOMAIN_ACCESS] = ["*"]
    state.names_table = context_names(state.contexts["analyst"])
    monkeypatch.setattr("provisa.api.app.state", state)

    async def _reads(identity: Any, table: str) -> None:
        with runtime.entitlements_scope(identity):
            await _pipeline.govern_statement(f"SELECT t.id FROM sales.{table} t", "analyst")

    session = issuer.signs_in(ORDERS)
    token = _uses(control_plane, "oauth", _issue(control_plane))
    bound = set_current_org(ORG)
    try:
        for identity in (session, token):
            asyncio.run(_reads(identity, "orders"))
            with pytest.raises(Exception, match="outside this person's entitlements"):
                asyncio.run(_reads(identity, "customers"))
    finally:
        reset_current_org(bound)


# --- every transport ------------------------------------------------------------------------------


def _state_of(plane) -> SimpleNamespace:
    return SimpleNamespace(
        auth_config={"provider": "oauth", "default_role": "analyst", "role_mapping": []},
        auth_middleware_active=True,
        multitenancy=False,
        org_id=ORG,
        admin_db=plane.platform,
        roles={},
        platform_roles={},
        contexts={"analyst": object()},
        meta_qualifiers={},
    )


def _answer(state, secret: str, db_pool: Any = None) -> Any:
    app = FastAPI()
    app.add_middleware(
        AuthMiddleware,
        provider=build_auth_provider(state.auth_config, admin_pool=state.admin_db),
        default_role="analyst",
        default_org_id=ORG,
        assignments_source=state.auth_config.get("assignments_source", "claims"),
        default_assignments=state.auth_config.get("default_assignments", []),
        db_pool=db_pool,
        admin_pool=None if db_pool is None else state.admin_db,
    )

    @app.get("/x")
    async def _x(request: Request):  # noqa: ARG001  # the route's
        return {}

    return TestClient(app).get("/x", headers={"Authorization": f"Bearer {secret}"})


def _http(state, secret: str) -> str:
    answer = _answer(state, secret)
    assert answer.status_code == 401
    return answer.json()["detail"]


def _bolt(state, secret: str) -> str:
    from provisa.bolt.session import BoltSession

    failures: list[tuple[str, str]] = []
    session: Any = BoltSession(SimpleNamespace(), (5, 4))  # type: ignore[arg-type]
    session.send_failure = lambda code, message: failures.append((code, message))
    logon = {"scheme": "bearer", "principal": "", "credentials": secret}
    asyncio.run(session.handle_logon([logon]))
    [(code, message)] = failures
    assert code == "Neo.ClientError.Security.Unauthorized"
    return message


def _pgwire(state, secret: str) -> str:
    from provisa.core.egress import CountingWriter
    from provisa.pgwire.server import ProvisaHandler, ProvisaSession

    errors: list[tuple[str, str, str]] = []
    handler: Any = object.__new__(ProvisaHandler)
    handler._meter = handler.wfile = CountingWriter(io.BytesIO(), None)
    handler._send_pg_error = lambda *error: errors.append(error)
    ctx: Any = SimpleNamespace(params={"user": WHO}, session=ProvisaSession())
    handler.handle_md5_password(ctx, secret.encode() + b"\x00")
    [(severity, sqlstate, message)] = errors
    assert (severity, sqlstate) == ("FATAL", "28000")
    return message


def _bearer(validate) -> str:
    from provisa.auth.bearer import CREDENTIAL_ERRORS, credential_refusal

    with pytest.raises(CREDENTIAL_ERRORS) as refused:
        asyncio.run(validate)
    return credential_refusal(refused.value)


def _mcp(state, secret: str) -> str:
    from provisa.api.mcp.server import _validate_mcp_token

    return _bearer(_validate_mcp_token(secret, state))


def _flight(state, secret: str) -> str:
    from provisa.api.flight.server import _validate_flight_credential

    return _bearer(_validate_flight_credential(state, secret))


def _grpc(state, secret: str) -> str:
    from provisa.grpc.auth import validate_grpc_credential

    return _bearer(validate_grpc_credential(state, secret))


def _airport(state, secret: str) -> str:
    from provisa.auth.bearer import validate_bearer_credential

    return _bearer(validate_bearer_credential(state, secret, "an airport client"))


@pytest.mark.usefixtures("no_access_stamps")
@pytest.mark.parametrize("surface", [_http, _bolt, _pgwire, _mcp, _flight, _grpc, _airport])
def test_every_transport_says_why_a_token_is_refused(control_plane, issuer, monkeypatch, surface):
    del issuer  # the owner has not signed in
    state = _state_of(control_plane)
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr("provisa.pgwire.server.state", state)
    with connection_loop():
        said = surface(state, _issue(control_plane))
    assert "'ci'" in said
    assert "sign in again" in said


# --- an open connection -----------------------------------------------------------------------------


def test_an_open_connection_resolves_its_token_again(control_plane, issuer):
    """What a pgwire or Bolt connection asks before a statement (provisa.auth.standing)."""
    secret = _issue(control_plane)
    state = _state_of(control_plane)
    ends = issuer.signs_in(ORDERS).credential_ends
    signed_in = _uses(control_plane, "oauth", secret)
    assert signed_in.credential_id == hash_token(secret)

    open_one = standing.Standing()
    open_one.presented(signed_in)
    assert open_one.holds()
    open_one._again_at = int(time.time())  # its owner's sign-in has ended
    assert not open_one.holds()
    assert (signed_in.proven_until, signed_in.credential_ends) == (ends, None)

    issuer.signs_in(CUSTOMERS, seconds=600, issued=-40)
    assert _lists(asyncio.run(standing._identity_now(state, signed_in))) == CUSTOMERS
    issuer.signs_in({}, seconds=900, issued=-20, groups=["provisa:analyst"])
    with pytest.raises(standing.SignInEnded, match="'ci'"):
        asyncio.run(standing._identity_now(state, signed_in))


@pytest.fixture
def automation(plane, issuer):
    """The deployment ``plane`` signing people in by ``issuer``, its person holding analyst by a
    grant of Provisa's."""
    plane.state.auth_config["provider"] = "oauth"
    plane.grant("analyst")
    return plane


@pytest.mark.parametrize("surface", ["http", "pgwire", "bolt"])
def test_a_token_that_rests_on_no_sign_in_outlasts_it(automation, control_plane, issuer, surface):
    issuer.signs_in({}, sub=PERSON)
    secret = automation.token("analyst")
    _ended(control_plane)
    if surface == "http":
        answer = _answer(automation.state, secret, automation.model)
        assert answer.status_code == 200, answer.text
    else:
        connection = {"pgwire": Pgwire, "bolt": Bolt}[surface](secret)
        assert connection.acts_as == "analyst"
        assert connection.asks() == "served"


@pytest.mark.parametrize("surface", [_http, _pgwire, _bolt])
@pytest.mark.parametrize(("source", "lists"), [("provisa", ORDERS), ("claims", {})])
def test_a_token_that_rests_on_a_sign_in_ends_with_it(
    automation, control_plane, issuer, surface, source, lists
):
    automation.state.auth_config["assignments_source"] = source
    issuer.signs_in(lists, sub=PERSON)
    secret = automation.token("analyst")
    _ended(control_plane)
    said = surface(automation.state, secret)
    assert "'ci'" in said
    assert "sign in again" in said


def test_an_open_connection_takes_the_lists_of_a_later_sign_in(automation, control_plane, issuer):
    issuer.signs_in({}, sub=PERSON)
    connection = Pgwire(automation.token("analyst"))
    _ended(control_plane)
    automation.watched()
    assert connection.asks() == "served"
    assert _lists(connection.session.identity) == {}
    issuer.signs_in(ORDERS, issued=-30, sub=PERSON)
    automation.watched()
    assert connection.asks() == "served"
    assert _lists(connection.session.identity) == ORDERS


# --- roles the sign-in supplies -------------------------------------------------------------------


@pytest.fixture
def supplied(automation):
    """``automation`` with its roles the sign-in's own claims."""
    automation.state.auth_config.update(assignments_source="claims", default_role="steward")
    return automation


def _roles(plane, identity: Any) -> list[str]:
    """What ``identity`` may act as in the org; none when it is refused."""
    from provisa.auth.held_assignments import sign_in_roles
    from provisa.core.request_context import reset_current_org, set_current_org

    async def _held() -> list[str]:
        try:
            return (await sign_in_roles(plane.state, identity, ORG))[1]
        except PermissionError:
            return []

    bound = set_current_org(ORG)
    try:
        return asyncio.run(_held())
    finally:
        reset_current_org(bound)


def _says(issuer, *roles: str, issued: int, seconds: int = 300) -> str:
    """A token of the issuer's that names ``roles``."""
    claims = {"sub": PERSON, "iss": _OAuth.ISSUER, "aud": "provisa", "roles": list(roles)}
    claims |= {"groups": [], "iat": issuer.at + issued, "exp": issuer.at + seconds}
    return _signed(issuer.key, claims)


def test_a_token_acts_by_the_roles_of_its_owners_last_sign_in(supplied, control_plane, issuer):
    issuer.signs_in({}, sub=PERSON, roles=["analyst"])
    secret = supplied.token("analyst")
    assert _roles(supplied, _uses(control_plane, "oauth", secret)) == ["analyst"]
    assert Pgwire(secret).acts_as == "analyst"
    assert _answer(supplied.state, secret, supplied.model).status_code == 200
    issuer.signs_in({}, sub=PERSON, roles=[], issued=-30)
    assert _roles(supplied, _uses(control_plane, "oauth", secret)) == []


@pytest.mark.parametrize("wire", [Pgwire, Bolt])
def test_a_sign_in_over_the_wire_says_which_roles_are_held(supplied, control_plane, issuer, wire):
    Pgwire(_says(issuer, "analyst", issued=-60))
    secret = supplied.token("analyst")
    assert _roles(supplied, _uses(control_plane, "oauth", secret)) == ["analyst"]
    wire(_says(issuer, issued=-5))
    assert _roles(supplied, _uses(control_plane, "oauth", secret)) == []
    # The earlier one, presented again, brings nothing back.
    wire(_says(issuer, "analyst", issued=-60, seconds=900))
    assert _roles(supplied, _uses(control_plane, "oauth", secret)) == []


def test_sign_ins_on_two_servers_leave_the_last_ones_roles(supplied, control_plane, issuer):
    secret = supplied.token("analyst")
    for roles, issued in (([], -60), (["analyst"], -50), ([], -40)):
        issuer.signs_in({}, sub=PERSON, roles=roles, issued=issued)
    assert _roles(supplied, _uses(control_plane, "oauth", secret)) == []


def test_a_changed_setting_leaves_the_last_sign_in_the_last(supplied, control_plane, issuer):
    at = issuer.at
    issuer.signs_in({}, sub=PERSON, roles=["analyst"], iat=at - 60, seconds=3000)
    issuer.signs_in({}, sub=PERSON, roles=[], iat=at - 30)
    secret = supplied.token("analyst")
    issuer.provider._entitlements_claim = "entitlements"
    issuer.signs_in({}, sub=PERSON, roles=["analyst"], iat=at - 60, seconds=3000)
    with pytest.raises(OwnerListsUnread, match="'ci'.*sign in again"):
        _uses(control_plane, "oauth", secret)
    issuer.signs_in({}, sub=PERSON, roles=[], iat=at - 30)  # the last one, read again
    assert _roles(supplied, _uses(control_plane, "oauth", secret)) == []


def test_an_open_connection_follows_its_owners_roles(supplied, control_plane, issuer):
    issuer.signs_in({}, sub=PERSON, roles=["analyst"])
    connection = Pgwire(supplied.token("analyst"))
    supplied.watched()
    assert connection.asks() == "served"
    issuer.signs_in({}, sub=PERSON, roles=[], issued=-30)
    supplied.watched()
    assert connection.asks() == "ended"


def test_a_directorys_answer_says_which_roles_are_held(supplied, control_plane, monkeypatch):
    owner = _Ldap(control_plane, monkeypatch)
    owner.signs_in({})
    groups = [["analyst"]]

    from provisa.auth.ldap_directory import LdapEntry

    entry = LdapEntry(dn=f"uid={WHO}", attributes={"uid": WHO}, raw_attributes={})
    owner.provider._lookup_blocking = lambda username: owner.provider._identity(
        entry, username, groups[0]
    )
    secret = _issue(control_plane)
    assert _roles(supplied, _uses(control_plane, "ldap", secret)) == ["analyst"]
    groups[0] = []
    assert _roles(supplied, _uses(control_plane, "ldap", secret)) == []


def test_a_role_is_held_by_both_the_account_and_the_sign_in(supplied, control_plane, monkeypatch):
    owner = _Firebase(control_plane, monkeypatch)
    secret = _issue(control_plane)
    owner.roles = ["analyst"]
    owner.signs_in({}, issued=-60)
    assert _roles(supplied, _uses(control_plane, "firebase", secret)) == ["analyst"]
    owner.signs_in({}, issued=-50, roles=[])
    assert _roles(supplied, _uses(control_plane, "firebase", secret)) == []
    owner.signs_in({}, issued=-40, roles=["analyst"])
    owner.roles = []
    assert _roles(supplied, _uses(control_plane, "firebase", secret)) == []


# --- what runs on after the request ---------------------------------------------------------------


def _stream(plane, identity: Any) -> str:
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.subscriptions import owner as started

    async def _checked() -> str:
        try:
            await started.ensure_held(plane.state, started.Owner(identity, ORG, ("analyst",)))
        except started.OwnerRightEnded as ended:
            return type(ended).__name__
        return "goes on"

    bound = set_current_org(ORG)
    try:
        return asyncio.run(_checked())
    finally:
        reset_current_org(bound)


def test_a_stream_follows_the_token_it_was_started_with(supplied, control_plane, issuer):
    issuer.signs_in({}, sub=PERSON, roles=["analyst"])
    token = _uses(control_plane, "oauth", supplied.token("analyst"))
    assert _stream(supplied, token) == "goes on"
    _ended(control_plane)
    assert _stream(supplied, token) == "OwnerSignInExpired"
    issuer.signs_in({}, sub=PERSON, roles=[], issued=-30)
    assert _stream(supplied, token) == "OwnerRoleLost"


def test_a_stream_ends_with_its_token_owners_account(plane, control_plane, monkeypatch):
    owner = _Firebase(control_plane, monkeypatch)
    plane.state.auth_config["provider"] = "firebase"
    plane.grant("analyst")
    secret = plane.token("analyst")
    owner.signs_in({}, uid=PERSON)
    token = _uses(control_plane, "firebase", secret, "provisa")
    assert _stream(plane, token) == "goes on"
    owner.disabled = True
    assert _stream(plane, token) == "OwnerRoleLost"


def test_a_services_call_asks_about_the_tokens_owner(plane, control_plane, monkeypatch):
    from provisa.codesource import developer_services
    from provisa.core.request_context import reset_current_org, set_current_org

    owner = _Firebase(control_plane, monkeypatch)
    plane.state.auth_config["provider"] = "firebase"
    secret = _issue(control_plane)
    refused: list[tuple[str, str]] = []

    async def _audited(_state, _org_id, reason, token_owner) -> None:
        refused.append((reason, token_owner.user_id))

    async def _env(*_a, **_k) -> str:
        return "prod"

    monkeypatch.setattr(developer_services, "_audit_refused", _audited)
    monkeypatch.setattr("provisa.api.env_routing.resolve_selected_env", _env)

    def _identified() -> str:
        bound = set_current_org(ORG)
        try:
            return asyncio.run(developer_services.identify(plane.state, ORG, secret))[0].user_id
        finally:
            reset_current_org(bound)

    owner.signs_in({})
    assert _identified() == WHO
    owner.disabled = True
    with pytest.raises(developer_services.ServiceRefused):
        _identified()
    assert refused == [("owner_not_confirmed", WHO)]


# A stream started with a token: its owner's sign-in, account, lists and roles as they are now.


def _streamed(plane, token: Any, then) -> tuple[str, dict]:
    """What the check of a stream started with ``token`` says once ``then`` has happened, and
    the lists its next read is narrowed by."""
    from provisa.auth.derived_roles import session_vars_scope
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.subscriptions import owner as started

    with session_vars_scope({"role": "analyst"}), runtime.entitlements_scope(token):
        reads = started.ReadsAs()
    running = started.Owner(token, ORG, ("analyst",))

    async def _checked() -> str:
        try:
            await started.ensure_held(plane.state, running, reads)
        except started.OwnerRightEnded as ended:
            return type(ended).__name__
        return "goes on"

    bound = set_current_org(ORG)
    try:
        assert asyncio.run(_checked()) == "goes on"
        then()
        said = asyncio.run(_checked())
    finally:
        reset_current_org(bound)
    with reads.scope():
        request = runtime.bound_request()
    assert request is not None
    return said, request.idp


_BOTH = {"analyst": {"tables": ("sales.customers", "sales.orders")}}


def _owner_of(kind, plane, control_plane, monkeypatch, source: str):
    """``plane``'s person, signed in by ``kind`` with ``_BOTH`` and holding analyst where
    ``source`` holds the roles; the token they started a stream with."""
    plane.state.auth_config.update(provider=kind.name, assignments_source=source)
    plane.grant("analyst")
    if kind is _Ldap:
        owner = _Ldap(control_plane, monkeypatch, who=PERSON)
        owner.roles = ["analyst"]
        owner.signs_in(_BOTH)
    elif kind is _Firebase:
        owner = _Firebase(control_plane, monkeypatch)
        owner.roles = ["analyst"]
        owner.signs_in(_BOTH, issued=-60, uid=PERSON)
    else:
        owner = _Oidc(control_plane, monkeypatch)
        owner.signs_in(_BOTH, sub=PERSON, roles=["analyst"])
    token = _uses(control_plane, kind.name, plane.token("analyst"), source)
    assert _lists(token) == _BOTH
    return owner, token


_KINDS = pytest.mark.parametrize("kind", [_Oidc, _Ldap, _Firebase], ids=lambda kind: kind.name)
_SOURCES = pytest.mark.parametrize("source", ["claims", "provisa"])


@_KINDS
@_SOURCES
def test_a_token_stream_reads_with_its_owners_lists_now(
    plane, control_plane, monkeypatch, kind, source
):
    owner, token = _owner_of(kind, plane, control_plane, monkeypatch, source)

    def narrowed() -> None:
        if kind is _Oidc:
            owner.signs_in(ORDERS, sub=PERSON, roles=["analyst"], issued=-30)
        else:
            owner.holds(ORDERS)

    assert _streamed(plane, token, narrowed) == ("goes on", ORDERS)


@pytest.mark.parametrize("kind", [_Ldap, _Firebase], ids=lambda kind: kind.name)
@_SOURCES
def test_a_token_stream_ends_with_its_owners_account(
    plane, control_plane, monkeypatch, kind, source
):
    owner, token = _owner_of(kind, plane, control_plane, monkeypatch, source)

    def disabled() -> None:
        if kind is _Ldap:
            owner.gone = True
        else:
            owner.disabled = True

    assert _streamed(plane, token, disabled)[0] == "OwnerRoleLost"


@_SOURCES
def test_a_token_stream_ends_with_its_owners_sign_in(plane, control_plane, monkeypatch, source):
    """Its owner's sign-in carried lists: with it ended nothing says what the token may read."""
    token = _owner_of(_Oidc, plane, control_plane, monkeypatch, source)[1]
    assert _streamed(plane, token, lambda: _ended(control_plane))[0] == "OwnerSignInExpired"


@_KINDS
def test_a_token_stream_ends_with_its_owners_role_claim(plane, control_plane, monkeypatch, kind):
    owner, token = _owner_of(kind, plane, control_plane, monkeypatch, "claims")

    def taken() -> None:
        if kind is _Oidc:
            owner.signs_in(_BOTH, sub=PERSON, roles=[], issued=-30)
        else:
            owner.roles = []

    assert _streamed(plane, token, taken)[0] == "OwnerRoleLost"
