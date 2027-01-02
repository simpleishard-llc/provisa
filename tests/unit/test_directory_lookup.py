# Copyright (c) 2026 Kenneth Stott
# Canary: b1c6e0d2-93f4-4c8e-a7d1-04be6f1a2440
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The groups of a validated token's subject, read from a directory (REQ-2440): how they map, how
long an answer holds, and what a directory that cannot answer does to a request.

The directory here answers at the LDAP connection; tests/integration/test_directory_lookup_ldap.py
asks a real one."""

# Requirements: REQ-2440, REQ-2404

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import threading
import time
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import jwt
import pytest

from provisa.auth import directory_lookup
from provisa.auth.ldap_directory import LdapDirectory, LdapUnreachable
from provisa.auth.models import DIRECTORY_NOT_ASKED, AuthIdentity, DirectoryUnreachable
from provisa.auth.role_mapping import resolve_assignments, resolve_role
from provisa.auth.throttle import login_throttle, reset_login_throttle, throttled
from provisa.auth.wiring import build_auth_provider
from provisa.entitlements.lists import parse_idp_entitlements
from tests.jwks_double import IdentityProvider

_PEOPLE, _GROUPS = "ou=people,dc=test", "ou=groups,dc=test"
_RULES = [{"type": "contains", "claim": "groups", "value": "fraud-analysts", "role": "analyst"}]


class _Ldap:
    """The directory's side of a service connection: who is in it, in which groups."""

    def __init__(self) -> None:
        self.groups: dict[str, list[str]] = {"alice": ["fraud-analysts"], "erin": ["org_admin"]}
        self.asked: list[str] = []
        self.failing: dict[str, str] = {}  # search base -> the result it ends with
        # name asked for -> the entry a match without regard to case or spacing finds
        self.matching: dict[str, str] = {}
        # What the service account is given of the entry a name matches; None: its uid.
        self.given: dict[str, list[bytes]] | None = None
        self.unreadable = False  # the group's name attribute is not the service account's to read
        self.down = False

    def connection(self):
        if self.down:
            raise LdapUnreachable("cn=svc,dc=test at ldap://directory.test could not be reached")
        return _Connection(self)


class _Connection:
    def __init__(self, ldap: _Ldap) -> None:
        self._ldap = ldap
        self.server = SimpleNamespace(schema=None)
        self.result: dict[str, Any] = {}
        self.response: list[dict] = []

    def search(self, *, search_base, search_filter, search_scope, attributes) -> None:
        del search_scope, attributes
        name = search_filter.split("=")[-1].rstrip(")") if search_base == _PEOPLE else None
        if name is not None:
            self._ldap.asked.append(name)
            uid = self._ldap.matching.get(name, name)
            found = [
                {
                    "dn": f"uid={uid},{_PEOPLE}",
                    "attributes": {"uid": [uid]},
                    "raw_attributes": {"uid": [uid.encode()]}
                    if self._ldap.given is None
                    else self._ldap.given,
                }
            ]
            found = found if uid in self._ldap.groups else []
        else:
            person = search_filter.split("uid=")[1].split(",")[0]
            found = [
                {
                    "dn": f"cn={g},{_GROUPS}",
                    "attributes": {"cn": [] if self._ldap.unreadable else [g]},
                    "raw_attributes": {},
                }
                for g in self._ldap.groups[person]
            ]
        failed = self._ldap.failing.get(search_base)
        self.result = {"result": 51 if failed else 0, "description": failed or "success"}
        self.response = [] if failed else [{"type": "searchResEntry", **e} for e in found]

    def unbind(self) -> None:
        pass


@pytest.fixture
def ldap(monkeypatch) -> _Ldap:
    held = _Ldap()
    monkeypatch.setattr(LdapDirectory, "_service_connection", lambda _directory: held.connection())
    directory_lookup.lookup_for.cache_clear()
    yield held
    directory_lookup.lookup_for.cache_clear()


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(
        directory_lookup, "time", SimpleNamespace(time=time.time, monotonic=lambda: now[0])
    )
    return now


@pytest.fixture
def idp(monkeypatch):
    from provisa.auth.providers import oauth

    document = {"issuer": "https://idp.test", "jwks_uri": "https://idp.test/jwks"}
    monkeypatch.setattr(oauth.OAuthProvider, "_discovery", lambda _self: document)
    return IdentityProvider(monkeypatch, issuer="https://idp.test", audience="provisa")


def _config(provider: str = "oidc", **directory) -> dict:
    return {
        "provider": provider,
        "oidc": {"discovery_url": "https://idp.test/discovery", "client_id": "provisa"},
        "directory": {
            "ldap": {
                "server_url": "ldap://directory.test",
                "bind_dn": "cn=svc,dc=test",
                "bind_password": "service-password",
                "user_base_dn": _PEOPLE,
                "user_filter": "(uid={username})",
                "group_base_dn": _GROUPS,
                "group_filter": "(member={user_dn})",
                "group_name_attribute": "cn",
            },
            **directory,
        },
        "role_mapping": _RULES,
        "default_role": "visitor",
    }


async def _signs_in(idp, claims: dict, config: dict | None = None) -> AuthIdentity:
    """As a transport does: a provider of its own, and the credential's validator."""
    provider = build_auth_provider(config or _config())
    return await provider.token_validators["bearer"](idp.token(claims))


# --- mapping ------------------------------------------------------------------------------------


async def test_a_directory_group_maps_to_its_role(ldap, idp):
    identity = await _signs_in(idp, {"sub": "alice"})
    assert resolve_role(identity, _RULES, "visitor") == "analyst"
    assert identity.user_id == "alice"


async def test_the_directorys_groups_map_as_the_tokens_own_do(ldap, idp):
    ldap.groups["alice"] = ["fraud-analysts", "provisa:analyst:tables:sales.orders"]
    looked_up = await _signs_in(idp, {"sub": "alice"})
    ldap.groups["alice"] = []
    directory_lookup.lookup_for.cache_clear()
    carried = await _signs_in(
        idp, {"sub": "alice", "groups": ["fraud-analysts", "provisa:analyst:tables:sales.orders"]}
    )

    def mapped(identity):
        return (
            resolve_role(identity, _RULES, "visitor"),
            resolve_assignments(identity),
            parse_idp_entitlements(identity.raw_claims, identity.entitlements_claim),
        )

    assert mapped(looked_up) == mapped(carried)
    assert mapped(looked_up)[2] == {"analyst": {"tables": ("sales.orders",)}}


@pytest.mark.parametrize(
    ("own", "joined"),
    [
        (["staff"], ["staff", "fraud-analysts"]),
        (["fraud-analysts"], ["fraud-analysts"]),
        # One string stays what the token said: a rule comparing it, and the session attribute it
        # is, read the same whether or not the directory found a group.
        ("staff", "staff"),
        (None, ["fraud-analysts"]),
    ],
)
async def test_what_the_token_carries_stands_beside_the_directorys(ldap, idp, own, joined):
    identity = await _signs_in(idp, {"sub": "alice", "groups": own, "roles": ["steward"]})
    assert identity.raw_claims["groups"] == joined
    assert identity.roles == ["steward"]
    assert resolve_role(identity, _RULES, "visitor") == "analyst"


_STRING_RULES = [
    {"type": "exact", "claim": "groups", "value": "contractors", "role": "restricted"},
    *_RULES,
]


@pytest.mark.parametrize(
    ("said", "subject", "role"),
    [
        ("contractors", "alice", "restricted"),
        ("contractors", "erin", "restricted"),
        ("fraud-analysts", "erin", "visitor"),  # a contains rule reads a list, and this is none
        ("staff", "alice", "analyst"),  # by the directory's group, read beside the claim
    ],
)
async def test_a_groups_claim_of_one_string_means_what_it_does_without_a_directory(
    ldap, idp, said, subject, role
):
    from provisa.auth.attributes import idp_attributes

    identity = await _signs_in(idp, {"sub": subject, "groups": said})
    assert resolve_role(identity, _STRING_RULES, "visitor") == role
    assert idp_attributes(identity.raw_claims)["groups"] == said


_LIST_RULES = [
    {"type": "exact", "claim": "groups", "value": ["contractors"], "role": "restricted"},
    *_RULES,
]


@pytest.mark.parametrize(
    ("said", "subject", "role"),
    [
        (["contractors"], "alice", "restricted"),
        (["contractors"], "nobody", "restricted"),
        (["staff"], "alice", "analyst"),  # by the directory's group, which a contains rule reads
        (None, "alice", "analyst"),
        ([], "alice", "analyst"),
    ],
)
async def test_an_exact_rule_on_a_list_compares_with_the_tokens_own(ldap, idp, said, subject, role):
    identity = await _signs_in(idp, {"sub": subject, "groups": said})
    assert resolve_role(identity, _LIST_RULES, "visitor") == role


async def test_an_exact_rule_does_not_compare_with_the_directorys_groups(ldap, idp):
    rules = [{"type": "exact", "claim": "groups", "value": ["fraud-analysts"], "role": "analyst"}]
    assert resolve_role(await _signs_in(idp, {"sub": "alice"}), rules, "visitor") == "visitor"


async def test_an_entitlement_entry_sent_as_one_string_stays_no_list(ldap, idp):
    entry = "provisa:analyst:tables:sales.orders"
    identity = await _signs_in(idp, {"sub": "erin", "groups": entry})
    assert parse_idp_entitlements(identity.raw_claims, None) == {}
    ldap.groups["alice"] = [entry]
    identity = await _signs_in(idp, {"sub": "alice", "groups": "staff"})
    assert parse_idp_entitlements(identity.raw_claims, None) == {
        "analyst": {"tables": ("sales.orders",)}
    }


@pytest.mark.parametrize("subject", ["erin", "nobody"])
async def test_the_lookups_own_claim_is_not_a_tokens_to_send(ldap, idp, subject):
    sent = {"sub": subject, "groups": "staff", "provisa_directory_groups": ["fraud-analysts"]}
    assert resolve_role(await _signs_in(idp, sent), _RULES, "visitor") == "visitor"
    config = _config()
    del config["directory"]
    assert resolve_role(await _signs_in(idp, sent, config), _RULES, "visitor") == "visitor"


# --- the entry is the subject's own ----------------------------------------------------------------


@pytest.mark.parametrize("subject", ["Alice", "ALICE", " alice", "alice ", "ａｌｉｃｅ"])
async def test_an_entry_whose_own_name_is_not_the_subject_exactly_refuses(
    ldap, idp, subject, caplog
):
    """It may be the same person, who would lose a narrowing, or another, whose groups these are."""
    ldap.matching[subject] = "alice"
    with pytest.raises(DirectoryUnreachable) as refused:
        await _signs_in(idp, {"sub": subject, "roles": ["analyst"]})
    assert ldap.asked == [subject]
    assert str(refused.value) == DIRECTORY_NOT_ASKED
    assert "user_filter matched an entry" in caplog.text and "own uid is not" in caplog.text


@pytest.mark.parametrize(
    ("user_filter", "given"),
    [
        ("(uid={username})", {}),  # the service account may search it, and not read it
        ("(uid={username})", {"uid": []}),
        ("(userid={username})", {"uid": [b"alice"]}),  # an alias: the entry gives the name
        ("(0.9.2342.19200300.100.1.1={username})", {"uid": [b"alice"]}),
    ],
    ids=["not-readable", "empty", "alias", "oid"],
)
async def test_an_entry_whose_own_name_is_not_given_refuses(ldap, idp, user_filter, given, caplog):
    config = _config()
    config["directory"]["ldap"]["user_filter"] = user_filter
    ldap.given = given
    with pytest.raises(DirectoryUnreachable, match=DIRECTORY_NOT_ASKED):
        await _signs_in(idp, {"sub": "alice", "roles": ["analyst"]}, config)
    assert "gives the service account no" in caplog.text


async def test_no_entry_at_all_is_no_group(ldap, idp):
    identity = await _signs_in(idp, {"sub": "nobody", "roles": ["analyst"]})
    assert ldap.asked == ["nobody"]
    assert "groups" not in identity.raw_claims
    assert identity.roles == ["analyst"]


@pytest.mark.parametrize(
    ("user_filter", "own", "named"),
    [
        ("(uid={username})", {"uid": [b"alice"]}, True),
        ("(uid={username})", {"uid": [b"al", b"alice"]}, True),  # any of its values
        ("(uid={username})", {"uid": [b"Alice"]}, False),
        ("(uid={username})", {}, False),
        ("(&(objectClass=person)(uid={username}))", {"uid": [b"alice"]}, True),
        ("(|(uid={username})(mail={username}))", {"uid": [b"x"], "mail": [b"alice"]}, True),
        ("(uid:caseExactMatch:={username})", {"uid": [b"alice"]}, True),
        ("(upn={username}@example.com)", {"upn": [b"alice@example.com"]}, True),
        ("(upn={username}@example.com)", {"upn": [b"alice@Example.com"]}, False),
    ],
)
def test_the_value_compared_is_the_one_the_filter_names(user_filter, own, named):
    from provisa.auth.ldap_directory import LdapEntry

    ldap = {**_config()["directory"]["ldap"], "user_filter": user_filter}
    compared = directory_lookup.DirectoryLdapSettings(**ldap).compared
    assert LdapEntry("uid=alice", {}, own).is_named("alice", compared) is named


@pytest.mark.parametrize("user_filter", ["(uid=*{username}*)", "(uid={username}*)"])
def test_a_filter_that_compares_no_whole_value_is_refused(user_filter):
    config = _config()
    config["directory"]["ldap"]["user_filter"] = user_filter
    with pytest.raises(ValueError, match="user_filter must compare an attribute"):
        build_auth_provider(config)


@pytest.mark.parametrize("subject", ["erin", "nobody"])
async def test_a_user_in_no_mapped_group_gets_no_role_from_the_directory(ldap, idp, subject):
    """erin's group is named like a role of the deployment's: a name alone grants nothing."""
    identity = await _signs_in(idp, {"sub": subject})
    assert resolve_role(identity, _RULES, "visitor") == "visitor"
    assert resolve_assignments(identity) == []


# --- the cache ----------------------------------------------------------------------------------


async def test_a_second_request_within_the_cache_time_does_not_ask_again(ldap, idp, clock):
    await _signs_in(idp, {"sub": "alice"})
    ldap.groups["alice"] = []
    clock[0] += 4.9
    assert (await _signs_in(idp, {"sub": "alice"})).raw_claims["groups"] == ["fraud-analysts"]
    assert ldap.asked == ["alice"]
    clock[0] += 0.1
    assert "groups" not in (await _signs_in(idp, {"sub": "alice"})).raw_claims
    assert ldap.asked == ["alice", "alice"]


async def test_one_users_answer_is_never_anothers(ldap, idp, clock):
    await _signs_in(idp, {"sub": "alice"})
    assert (await _signs_in(idp, {"sub": "erin"})).raw_claims["groups"] == ["org_admin"]


async def test_the_compiled_path_keeps_a_principal_no_longer_than_the_answer(ldap, idp):
    identity = await _signs_in(idp, {"sub": "alice"})
    assert identity.proven_until is not None
    assert identity.proven_until <= time.time() + 5
    assert identity.credential_ends is not None
    assert identity.credential_ends > time.time() + 200  # the token's own end stands


async def test_the_subjects_remembered_are_bounded(ldap, idp, monkeypatch):
    monkeypatch.setattr(directory_lookup, "MAX_KEPT", 1)
    for subject in ("alice", "erin", "alice"):
        await _signs_in(idp, {"sub": subject})
    assert ldap.asked == ["alice", "erin", "alice"]


async def test_an_answer_asked_for_earlier_does_not_replace_a_later_one(ldap, clock):
    lookup = directory_lookup.DirectoryLookup(SimpleNamespace(groups_of=None))  # type: ignore[arg-type]
    lookup._keep("alice", directory_lookup._Answer((), 1010.0))
    lookup._keep("alice", directory_lookup._Answer(("fraud-analysts",), 1009.0))
    held = lookup._kept("alice")
    assert held is not None and held.groups == ()


# --- requests at once -----------------------------------------------------------------------------


class _Slow:
    """A directory that answers once told to, and counts who asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.failing = False
        self.answers = threading.Event()

    def groups_of(self, subject: str) -> list[str]:
        self.asked.append(subject)
        assert self.answers.wait(10)
        if self.failing:
            raise LdapUnreachable("busy")
        return ["fraud-analysts"]


@pytest.fixture
def slow():
    directory = _Slow()
    yield directory
    directory.answers.set()


def _person(subject: str = "alice") -> AuthIdentity:
    return AuthIdentity(user_id=subject, email=None, display_name=None, roles=[])


def _requests(lookup, *budgets: float | None) -> list[concurrent.futures.Future]:
    """One request for alice per budget, each on its own thread and loop, as a transport's are."""
    from provisa.core.connection_loop import connection_loop, run_on_connection_loop
    from provisa.core import request_deadline

    def request(budget: float | None):
        with connection_loop():
            if budget is None:
                return run_on_connection_loop(lookup.applied(_person())).raw_claims
            with request_deadline.within(budget):
                return run_on_connection_loop(lookup.applied(_person())).raw_claims

    pool = concurrent.futures.ThreadPoolExecutor(len(budgets))
    made = [pool.submit(request, budget) for budget in budgets]
    pool.shutdown(wait=False)
    return made


async def test_requests_at_once_on_one_loop_ask_once(slow):
    lookup = directory_lookup.DirectoryLookup(slow)
    asyncio.get_running_loop().call_later(0.2, slow.answers.set)
    held = await asyncio.gather(
        *(lookup.applied(_person(), ask_again=again) for again in (False, True) * 4)
    )
    assert [i.raw_claims["groups"] for i in held] == [["fraud-analysts"]] * 8
    assert slow.asked == ["alice"]


def test_requests_at_once_on_their_own_threads_ask_once(slow):
    lookup = directory_lookup.DirectoryLookup(slow)
    made = _requests(lookup, *[None] * 8)
    time.sleep(0.3)
    slow.answers.set()
    assert [m.result(10) for m in made] == [{"groups": ["fraud-analysts"]}] * 8
    assert slow.asked == ["alice"]


def test_a_failure_refuses_every_request_that_waited_and_no_later_one(slow):
    lookup = directory_lookup.DirectoryLookup(slow)
    slow.failing = True
    made = _requests(lookup, *[None] * 3)
    time.sleep(0.3)
    slow.answers.set()
    for m in made:
        with pytest.raises(DirectoryUnreachable, match=DIRECTORY_NOT_ASKED):
            m.result(10)
    assert slow.asked == ["alice"]
    slow.failing = False
    (later,) = _requests(lookup, None)
    assert later.result(10) == {"groups": ["fraud-analysts"]}


def test_a_request_that_ends_takes_the_answer_from_no_other(slow):
    lookup = directory_lookup.DirectoryLookup(slow)
    (first,) = _requests(lookup, 0.3)
    while not slow.asked:
        time.sleep(0.01)
    (second,) = _requests(lookup, None)
    began = time.monotonic()
    with pytest.raises(TimeoutError, match="0.3s budget"):
        first.result(5)
    assert time.monotonic() - began < 3
    slow.answers.set()
    assert second.result(10) == {"groups": ["fraud-analysts"]}
    assert slow.asked == ["alice"]


async def test_a_request_cancelled_takes_the_answer_from_no_other(slow):
    lookup = directory_lookup.DirectoryLookup(slow)
    first, second = (asyncio.ensure_future(lookup.applied(_person())) for _ in range(2))
    await asyncio.sleep(0.1)
    first.cancel()
    await asyncio.wait({first})
    slow.answers.set()
    assert (await second).raw_claims == {"groups": ["fraud-analysts"]}
    assert slow.asked == ["alice"]


async def test_a_request_cancelled_before_the_directory_is_asked_takes_it_from_no_other(
    slow, monkeypatch
):
    may_start = threading.Event()

    class _Late(threading.Thread):
        def run(self) -> None:
            assert may_start.wait(10)
            super().run()

    late = SimpleNamespace(Thread=_Late, Lock=threading.Lock)
    monkeypatch.setattr(directory_lookup, "threading", late)
    slow.answers.set()
    lookup = directory_lookup.DirectoryLookup(slow)
    first, second = (asyncio.ensure_future(lookup.applied(_person())) for _ in range(2))
    await asyncio.sleep(0.05)
    first.cancel()
    await asyncio.wait({first})
    await asyncio.sleep(0.05)
    may_start.set()
    async with asyncio.timeout(5):
        assert (await second).raw_claims == {"groups": ["fraud-analysts"]}
    assert slow.asked == ["alice"]


async def test_an_asking_whose_answer_no_longer_holds_serves_no_later_request(slow, clock):
    lookup = directory_lookup.DirectoryLookup(slow)
    first = asyncio.ensure_future(lookup.applied(_person()))
    await asyncio.sleep(0.1)
    clock[0] += 5
    second = asyncio.ensure_future(lookup.applied(_person()))
    await asyncio.sleep(0.1)
    slow.answers.set()
    assert [(await i).directory_asked_at for i in (first, second)] == [1000.0, 1005.0]
    assert slow.asked == ["alice", "alice"]


# --- a directory that cannot answer -------------------------------------------------------------


def _breaks(ldap: _Ldap, how: str) -> None:
    if how == "down":
        ldap.down = True
    elif how == "group name":
        ldap.unreadable = True
    else:
        ldap.failing[{"users": _PEOPLE, "groups": _GROUPS}[how]] = "busy"


@pytest.mark.parametrize("how", ["down", "users", "groups", "group name"])
async def test_a_directory_that_cannot_answer_refuses_the_sign_in(ldap, idp, how):
    _breaks(ldap, how)
    with pytest.raises(DirectoryUnreachable) as refused:
        await _signs_in(idp, {"sub": "alice"})
    assert str(refused.value) == DIRECTORY_NOT_ASKED  # which server, and how, is for the log


async def test_a_failure_is_not_remembered(ldap, idp):
    ldap.down = True
    with pytest.raises(DirectoryUnreachable):
        await _signs_in(idp, {"sub": "alice"})
    ldap.down = False
    assert (await _signs_in(idp, {"sub": "alice"})).raw_claims["groups"] == ["fraud-analysts"]


async def test_an_outage_locks_nobody_out(ldap, idp):
    reset_login_throttle()
    ldap.down = True
    validate = build_auth_provider(_config()).token_validators["bearer"]
    token = idp.token({"sub": "alice"})
    for _ in range(20):
        with pytest.raises(DirectoryUnreachable):
            await throttled(validate, token, principal=None)
    ldap.down = False
    assert (await throttled(validate, token, principal=None)).user_id == "alice"
    assert login_throttle() is not None


async def test_a_token_refused_is_never_looked_up(ldap, idp):
    with pytest.raises(jwt.PyJWTError):
        await _signs_in(idp, {"sub": "alice", "aud": "another-client"})
    assert ldap.asked == []


def _http(state, token):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from provisa.auth.middleware import AuthMiddleware

    app = FastAPI()
    app.add_middleware(
        AuthMiddleware,
        provider=build_auth_provider(state.auth_config),
        mapping_rules=_RULES,
        default_role="visitor",
        default_org_id="default",
    )
    answer = TestClient(app).get("/anything", headers={"Authorization": f"Bearer {token}"})
    return answer.status_code, answer.json()["detail"]


def _pgwire(state, token):
    from unittest.mock import patch

    from provisa.core.connection_loop import connection_loop
    from provisa.pgwire.server import ProvisaHandler, ProvisaSession

    said: list[tuple] = []
    handler = object.__new__(ProvisaHandler)
    handler._send_pg_error = lambda severity, code, text: said.append((code, text))  # type: ignore[method-assign]
    ctx: Any = SimpleNamespace(params={"user": "alice"}, session=ProvisaSession())
    with connection_loop(), patch("provisa.pgwire.server.state", state):
        handler.handle_md5_password(ctx, token.encode() + b"\x00")
    (only,) = said
    return only


def _bolt(state, token, message="logon", version=(5, 4)):
    from unittest.mock import patch

    from provisa.bolt.session import BoltSession

    session = object.__new__(BoltSession)
    said: list[tuple] = []
    session.bolt_version = version  # type: ignore[misc]
    session.send_failure = lambda code, text: said.append((code, text))  # type: ignore[method-assign]
    session.send_success = lambda *_a: said.append(("signed in", ""))  # type: ignore[method-assign]
    session._forget_sign_in = lambda: None  # type: ignore[method-assign]
    session._assert_peer_binding = lambda _principal: None  # type: ignore[method-assign]
    meta = {"scheme": "bearer", "principal": "", "credentials": token}
    with patch("provisa.api.app.state", state):
        asyncio.run(getattr(session, f"handle_{message}")([meta]))
    (only,) = said
    return only


def _bolt_hello(state, token):
    return _bolt(state, token, "hello", (4, 4))


def _grpc(state, token):
    from provisa.grpc.auth import _authenticate
    from provisa.usage.delivery import Answer

    said: list[tuple] = []
    context = SimpleNamespace(abort=lambda code, text: said.append((code.name, text)))
    with pytest.raises(DirectoryUnreachable):
        _authenticate(
            SimpleNamespace(run=asyncio.run), context, state, token, None, None, "m", Answer()
        )
    (only,) = said
    return only


def _flight(state, token):
    import pyarrow.flight as flight

    from provisa.api.flight.server import ProvisaFlightServer

    server: Any = SimpleNamespace(_state=state, _auth_active=lambda: True, _run_on_loop=asyncio.run)
    with pytest.raises(flight.FlightUnavailableError) as refused:
        ProvisaFlightServer._authenticate(server, token)
    return "unavailable", str(refused.value)


def _airport(state, token):
    import pyarrow.flight as flight

    from provisa.api.airport.server import ProvisaAirportServer
    from provisa.core.connection_loop import connection_loop

    server: Any = SimpleNamespace(_state=state)
    with connection_loop(), pytest.raises(flight.FlightUnavailableError) as refused:
        ProvisaAirportServer._authenticated_role(server, token, None)
    return "unavailable", str(refused.value)


def _mcp(state, token):
    from provisa.api.mcp.server import _wrap_role_auth

    sent: list[dict] = []

    async def _never(*_a) -> None:
        raise AssertionError("a refused call reached the tools")

    async def _receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _send(message: dict) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "path": "/mcp",
        "headers": [(b"authorization", b"Bearer " + token.encode())],
        "query_string": b"",
    }
    asyncio.run(_wrap_role_auth(_never, state, require_token=True)(scope, _receive, _send))
    return sent[0]["status"], sent[1]["body"].decode()


@pytest.mark.parametrize(
    ("surface", "code"),
    [
        (_http, 503),
        (_pgwire, "57P03"),
        (_bolt, "Neo.TransientError.General.DatabaseUnavailable"),
        (_bolt_hello, "Neo.TransientError.General.DatabaseUnavailable"),
        (_grpc, "UNAVAILABLE"),
        (_flight, "unavailable"),
        (_airport, "unavailable"),
        (_mcp, 503),
    ],
)
def test_every_transport_refuses_by_name_and_names_no_server(ldap, idp, surface, code):
    ldap.down = True
    state = SimpleNamespace(
        auth_config=_config(),
        auth_middleware_active=True,
        admin_db=None,
        contexts={"visitor": object()},
        multitenancy=False,
        org_id="default",
    )
    said_code, said = surface(state, idp.token({"sub": "alice"}))
    assert said_code == code
    assert DIRECTORY_NOT_ASKED in said
    assert "directory.test" not in said and "cn=svc" not in said


# --- a sign-in that lives on ----------------------------------------------------------------------


async def test_an_open_connection_asks_again_and_loses_a_group_taken_away(ldap, idp, clock):
    from provisa.auth import standing

    identity = await _signs_in(idp, {"sub": "alice", "groups": ["staff"]})
    state = SimpleNamespace(auth_config=_config(), admin_db=None)
    ldap.groups["alice"] = []
    # Within the cache time: an open connection is held to the directory, not to its last answer.
    now = await standing._identity_now(state, identity)
    assert now.raw_claims["groups"] == ["staff"]
    assert (now.credential, now.credential_ends) == ("idp", identity.credential_ends)
    ldap.down = True
    with pytest.raises(DirectoryUnreachable):
        await standing._identity_now(state, now)


async def test_a_connection_holds_no_group_of_a_directory_no_longer_configured(ldap, idp):
    from provisa.auth import standing

    identity = await _signs_in(idp, {"sub": "alice"})
    config = _config()
    del config["directory"]
    now = await standing._identity_now(SimpleNamespace(auth_config=config, admin_db=None), identity)
    assert "groups" not in now.raw_claims


def test_a_connections_standing_is_held_to_the_directory(ldap, monkeypatch):
    from provisa.auth import standing

    now = [1000.0]
    monkeypatch.setattr(standing, "time", SimpleNamespace(time=time.time, monotonic=lambda: now[0]))
    held = standing.begin(SimpleNamespace(auth_config=_config(), admin_db=None))
    held.presented(AuthIdentity(user_id="alice", email=None, display_name=None, roles=[]))
    assert held.holds()
    now[0] += 5
    assert not held.holds()


async def test_a_kept_answers_age_counts_toward_an_open_connections_limit(
    ldap, idp, clock, monkeypatch
):
    from provisa.auth import standing

    monkeypatch.setattr(standing, "time", directory_lookup.time)
    state = SimpleNamespace(auth_config=_config(), admin_db=None)
    await _signs_in(idp, {"sub": "alice"})  # another request's, at 1000.0
    ldap.groups["alice"] = []
    clock[0] = 1004.0
    held = standing.begin(state)
    held.presented(await _signs_in(idp, {"sub": "alice"}))
    assert ldap.asked == ["alice"]  # the kept answer
    clock[0] = 1004.9
    assert held.holds()
    clock[0] = 1005.0
    assert not held.holds()


async def test_the_break_glass_account_is_no_entry_of_the_directorys(ldap, idp):
    provider = build_auth_provider(_config())
    superuser = AuthIdentity(
        user_id="alice", email=None, display_name=None, roles=[], raw_claims={"superuser": True}
    )
    assert await provider.ask_again(superuser) is superuser
    assert ldap.asked == []


_ORDERS, _PAY = "provisa:analyst:tables:sales.orders", "provisa:analyst:tables:hr.pay"


class _Feed:
    """A change every few milliseconds, for as long as it is watched."""

    async def watch(self, _table):
        while True:
            await asyncio.sleep(0.01)
            yield {"op": "insert"}

    async def close(self) -> None:
        pass


async def _lists_read_under(*_args, **_kwargs):
    from provisa.entitlements.runtime import bound_request

    person = bound_request()
    assert person is not None
    return {"data": {"tables": sorted(person.idp.get("analyst", {}).get("tables", ()))}}


@pytest.fixture
def subscribing(ldap, idp, monkeypatch, tmp_path):
    """Opens the subscription of alice, who acts as analyst; what follows is the test's."""
    from unittest.mock import MagicMock

    from provisa.core.database import Database, create_engine_from_url
    from provisa.core.platform_state import sinks
    from provisa.core.schema_admin import running_sinks
    from provisa.entitlements.runtime import bind_entitlements
    from provisa.subscriptions import owner as owner_mod
    from tests.unit import test_subscription_owner_bound as streams

    engine = create_engine_from_url(f"sqlite:///{tmp_path / 'ps.db'}", pool_size=5, max_overflow=0)
    running_sinks.create(engine)
    state, ctx = streams._state(Database(engine, name="platform-state", holds="platform_state"))
    state.admin_db, state.multitenancy = None, False
    monkeypatch.setattr(owner_mod, "RECHECK", 0.05)
    monkeypatch.setattr(sinks, "HEARTBEAT", timedelta(seconds=0.05))
    monkeypatch.setattr("provisa.subscriptions.registry.get_provider", lambda *_a, **_k: _Feed())
    monkeypatch.setattr("provisa.api.data.endpoint._handle_query", _lists_read_under)
    monkeypatch.setattr("provisa.compiler.parser.parse_query", MagicMock())
    monkeypatch.setattr("provisa.auth.held_assignments.held_assignments", streams._Held("analyst"))
    monkeypatch.setattr("provisa.api.request_timeout.outlive_deadline", lambda: None)

    async def opened(source: str, headers: dict, config=None, identity=None, admin_db=None):
        """``identity``, signed in under ``config``, in place of alice by her OIDC token."""
        state.auth_config = {**(config or _config()), "assignments_source": source}
        state.admin_db = admin_db
        request = streams._request(headers)
        if identity is None:
            ldap.groups["alice"] = ["fraud-analysts", _ORDERS, _PAY]
            identity = await _signs_in(
                idp, {"sub": "alice", "roles": ["analyst"]}, state.auth_config
            )
        request.state.identity = identity
        # As the middleware binds them, for as long as the response is sent.
        bind_entitlements(request.state.identity)
        return await streams._subscribe(state, ctx, request)

    return opened


@pytest.mark.parametrize("source", ["claims", "provisa"])
async def test_a_running_stream_loses_a_list_the_directory_took_away(ldap, subscribing, source):
    import json

    response = await subscribing(source, {})
    frames = response.body_iterator.__aiter__()

    async def tables() -> list[str]:
        return json.loads(str(await frames.__anext__()).removeprefix("data: "))["data"]["tables"]

    assert await tables() == ["hr.pay", "sales.orders"]
    assert await tables() == ["hr.pay", "sales.orders"]
    ldap.groups["alice"].remove(_PAY)
    async with asyncio.timeout(5):
        while await tables() != ["sales.orders"]:
            pass
        assert await tables() == ["sales.orders"]
    await frames.aclose()


async def test_a_running_sink_loses_a_list_the_directory_took_away(ldap, subscribing, monkeypatch):
    from unittest.mock import MagicMock

    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "broker1:9092")
    spawned: list = []
    published: asyncio.Queue = asyncio.Queue()
    producer = MagicMock()

    async def publish(_topic, rows, **_kwargs):
        published.put_nowait(rows[0]["tables"])

    producer.publish_rows = publish
    monkeypatch.setattr("provisa.kafka.sink.KafkaProducer", lambda **_k: producer)
    monkeypatch.setattr(
        "provisa.core.connection_loop.spawn_long_lived",
        lambda c, *, name=None: spawned.append((c, contextvars.copy_context())),
    )
    await subscribing("claims", {"x-provisa-sink": "kafka://broker1:9092/orders-topic"})
    ((loop, context),) = spawned
    sink = asyncio.get_running_loop().create_task(loop, context=context)
    async with asyncio.timeout(5):
        assert await published.get() == ["hr.pay", "sales.orders"]
        ldap.groups["alice"].remove(_PAY)
        while await published.get() != ["sales.orders"]:
            pass
    sink.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sink


async def test_a_subscriptions_owner_is_read_from_the_directory_again(ldap, idp):
    from provisa.subscriptions import owner as owner_mod

    config = _config()
    identity = await _signs_in(idp, {"sub": "alice"}, config)
    ldap.groups["alice"] = []
    held = owner_mod.Owner(identity=identity, org_id=None, roles=("analyst",))
    now = await owner_mod._sign_in_now(SimpleNamespace(auth_config=config, admin_db=None), held)
    assert "groups" not in now.raw_claims


# --- configuration --------------------------------------------------------------------------------


def test_no_directory_configured_asks_none():
    config = _config()
    del config["directory"]
    assert build_auth_provider(config).directory is None


@pytest.mark.parametrize(
    ("directory", "named"),
    [
        ({"ldap": None}, "ldap block, which is missing"),
        ({"scim": {}}, "not scim"),
        ({"ldap": {"server_url": "ldap://directory.test"}}, "auth.directory.ldap"),
    ],
)
def test_a_directory_block_that_cannot_be_used_is_refused_by_name(directory, named):
    with pytest.raises(ValueError, match=named):
        build_auth_provider(_config(**directory))


def test_a_directory_without_group_settings_is_refused():
    config = _config()
    for key in ("group_base_dn", "group_filter", "group_name_attribute"):
        del config["directory"]["ldap"][key]
    with pytest.raises(ValueError, match="group_base_dn"):
        build_auth_provider(config)


def test_a_provider_that_validates_no_issuers_token_asks_no_directory():
    """The block outlives a change of provider made in the settings: it must not keep the
    deployment, its break-glass account included, from being signed in to."""
    config = _config("ldap")
    config["ldap"] = {**config["directory"]["ldap"], "user_id_attribute": "uid"}
    assert build_auth_provider(config).directory is None


def test_the_bind_password_is_read_from_its_secret_and_never_shown(monkeypatch):
    monkeypatch.setenv("DIRECTORY_TEST_PASSWORD", "from-the-environment")
    config = _config()
    config["directory"]["ldap"]["bind_password"] = "${env:DIRECTORY_TEST_PASSWORD}"
    lookup = build_auth_provider(config).directory
    assert lookup is not None
    settings = lookup._directory._settings
    assert settings.bind_password == "from-the-environment"
    assert "from-the-environment" not in repr(settings)
