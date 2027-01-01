# Copyright (c) 2026 Kenneth Stott
# Canary: 9c4d27e1-5b80-4f3a-a6e2-7d18f0b3c952
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Bolt sign-in acts only as a role its identity holds, as every other transport's does
(REQ-120, amended 2026-11-01; REQ-802), and its cross-org right is judged from what the principal
holds, not from the session's role set (REQ-1337).

Where Provisa holds the assignments, a Bolt HELLO (4.x) or LOGON (5.x) whose identity holds no role
is refused by name, as pgwire, Flight, gRPC and Airport refuse it, not answered "Invalid
credentials": the credential was valid."""

# Requirements: REQ-120, REQ-802, REQ-1337

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.auth import held_assignments
from provisa.auth.models import AuthIdentity, AuthProvider, RoleAssignment
from provisa.bolt.session import BoltSession, State

_USER = "grace"
_ORG = "default"
_SESSION = "signed-in-session"
_UNAUTHORIZED = "Neo.ClientError.Security.Unauthorized"


class _Provider(AuthProvider):
    """An identity provider whose one bearer token signs the user in with the role claims given."""

    provider_name = "oidc"

    def __init__(self, claims: list[str]) -> None:
        self._claims = claims

    async def validate_token(self, token: str) -> AuthIdentity:
        if token != _SESSION:
            raise ValueError("unknown token")
        return AuthIdentity(user_id=_USER, email=None, display_name=None, roles=list(self._claims))


def _state(source: str, *, multitenancy: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        auth_config={
            "provider": "oidc",
            "role_mapping": [],
            "default_role": "analyst",
            "assignments_source": source,
            "default_assignments": [],
        },
        auth_middleware_active=True,
        multitenancy=multitenancy,
        org_id=_ORG,
        admin_db=None,
        roles={},
        platform_roles={"platform_admin": {"capabilities": ["cross_org"]}},
        contexts={"analyst": object(), "org_admin": object(), "steward": object()},
        user_attributes={},
        settings_overrides={"derived_roles": []},
        meta_roles={},
        meta_qualifiers={},
        held_entitlements={},
    )


@pytest.fixture
def holdings(monkeypatch) -> dict[str, list[str]]:
    """The roles the user is assigned in the control plane; the sign-in carries the claims given."""
    held: dict[str, list[str]] = {_USER: []}

    async def _assigned(db_pool, identity, default_assignments):  # noqa: ARG001  # the reader's
        return [RoleAssignment(r, "*") for r in held.get(identity.user_id, [])]

    monkeypatch.setattr(held_assignments, "read_assignments", _assigned)
    monkeypatch.setattr(
        "provisa.auth.wiring.build_auth_provider",
        lambda auth_config, admin_pool=None: _Provider([]),  # noqa: ARG005  # the builder's
    )
    return held


def _serve(monkeypatch, state: Any) -> None:
    import provisa.api.app as app_module

    monkeypatch.setattr(app_module, "state", state)


class _Recorded(BoltSession):
    """A session whose replies are recorded instead of written."""

    def __init__(self, version: tuple[int, int]) -> None:
        super().__init__(SimpleNamespace(), version)  # type: ignore[arg-type]
        self.failures: list[tuple[str, str]] = []
        self.successes: list[dict] = []

    def send_failure(self, code: str, message: str) -> None:
        self.failures.append((code, message))

    def send_success(self, meta: dict | None = None) -> None:
        self.successes.append(meta or {})


_BEARER = {"scheme": "bearer", "principal": "", "credentials": _SESSION}


def _hello(session: _Recorded) -> None:
    asyncio.run(session.handle_hello([dict(_BEARER, user_agent="neo4j-python/4.4")]))


def _logon(session: _Recorded) -> None:
    asyncio.run(session.handle_logon([dict(_BEARER)]))


_SIGN_INS = {"hello-4.4": ((4, 4), _hello), "logon-5.4": ((5, 4), _logon)}


@pytest.mark.parametrize("sign_in", _SIGN_INS)
def test_a_sign_in_holding_no_role_is_refused_by_name(sign_in, monkeypatch, holdings):
    """It was answered "Invalid credentials for principal ''"."""
    _serve(monkeypatch, _state("provisa"))
    version, sign = _SIGN_INS[sign_in]
    session = _Recorded(version)
    sign(session)
    assert session.failures == [(_UNAUTHORIZED, f"'{_USER}' holds no role in this organization")]
    assert session._sign_in.role_id is None


@pytest.mark.parametrize("sign_in", _SIGN_INS)
def test_a_sign_in_holding_a_role_acts_as_it(sign_in, monkeypatch, holdings):
    holdings[_USER] = ["steward"]
    _serve(monkeypatch, _state("provisa"))
    version, sign = _SIGN_INS[sign_in]
    session = _Recorded(version)
    sign(session)
    assert session.failures == []
    assert (session._sign_in.role_id, session._sign_in.roles) == ("steward", ["steward"])


@pytest.mark.parametrize("sign_in", _SIGN_INS)
def test_a_bad_credential_is_still_invalid_credentials(sign_in, monkeypatch, holdings):
    _serve(monkeypatch, _state("provisa"))
    version, _sign = _SIGN_INS[sign_in]
    session = _Recorded(version)
    bad = {"scheme": "bearer", "principal": "", "credentials": "forged"}
    if version[0] < 5:
        asyncio.run(session.handle_hello([bad]))
    else:
        asyncio.run(session.handle_logon([bad]))
    assert session.failures == [(_UNAUTHORIZED, "Invalid credentials for principal ''")]


# --- the cross-org right, judged from what is held ------------------------------------------------


@pytest.fixture
def judged(monkeypatch) -> list[bool]:
    """What the session's org resolution was told about the cross-org right."""
    told: list[bool] = []

    async def _resolve(state, *, can_act_any_org=False, **kw):  # noqa: ARG001  # the resolver's
        told.append(can_act_any_org)
        return _ORG

    async def _built(org_id, env=None):  # noqa: ARG001  # the builder's
        return None

    monkeypatch.setattr("provisa.api.org_resolve.resolve_session_org", _resolve)
    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", _built)
    return told


def _bind_org(monkeypatch, state: Any, session_roles: list[str], claims: list[str]) -> None:
    _serve(monkeypatch, state)
    session = _Recorded((5, 4))
    session._sign_in.user_id = _USER
    session._sign_in.roles = session_roles
    session._sign_in.identity = AuthIdentity(
        user_id=_USER, email=None, display_name=None, roles=claims
    )
    asyncio.run(session._ensure_org())


def test_a_cross_org_role_in_the_session_the_principal_does_not_hold_crosses_no_org(
    monkeypatch, holdings, judged
):
    """The session's role set and the credential name platform_admin; the control plane assigns
    analyst alone."""
    holdings[_USER] = ["analyst"]
    state = _state("provisa", multitenancy=True)
    _bind_org(monkeypatch, state, ["platform_admin"], ["platform_admin"])
    assert judged == [False]


def test_a_held_cross_org_role_crosses_orgs_though_the_session_does_not_name_it(
    monkeypatch, holdings, judged
):
    """platform_admin has no data context, so it is never among a session's selectable roles."""
    holdings[_USER] = ["platform_admin", "analyst"]
    state = _state("provisa", multitenancy=True)
    _bind_org(monkeypatch, state, ["analyst"], [])
    assert judged == [True]


def test_where_roles_are_claims_the_claims_are_what_is_held(monkeypatch, holdings, judged):
    state = _state("claims", multitenancy=True)
    _bind_org(monkeypatch, state, ["analyst"], ["platform_admin"])
    assert judged == [True]


# --- the org the first RUN names ------------------------------------------------------------------


@pytest.fixture
def ran(monkeypatch) -> list[tuple[str, str]]:
    """Each RUN that reached execution: the org it was bound to and the role it acts as."""
    from provisa.bolt import session as bolt_session
    from provisa.core.request_context import current_org

    reached: list[tuple[str, str]] = []
    held = {
        ("grace", "default"): ["org_admin"],
        ("grace", "acme"): ["analyst"],
        ("heidi", "acme"): ["steward"],
    }

    async def _assigned(db_pool, identity, default_assignments):  # noqa: ARG001  # the reader's
        named = held.get((identity.user_id, current_org.get()), [])
        return [RoleAssignment(r, "*") for r in named]

    async def _org_roles(org_id, roles_now=None):  # noqa: ARG001  # the reader's
        return {r: {"capabilities": []} for r in ("analyst", "org_admin", "steward")}

    async def _resolve(state, *, requested_org=None, **kw):  # noqa: ARG001  # the resolver's
        assert requested_org is not None
        return requested_org

    async def _nothing(*_a, **_k):
        return None

    async def _executed(cypher, parameters, role_id, **kw):  # noqa: ARG001  # the executor's
        reached.append((current_org.get() or "", role_id))
        return ["id"], [[1]], None

    @contextlib.asynccontextmanager
    async def _graph_session(self, app_state, *, writes):  # noqa: ARG001  # the session's
        yield None

    class _ByName(_Provider):
        async def validate_token(self, token: str) -> AuthIdentity:
            return AuthIdentity(user_id=token, email=None, display_name=None, roles=[])

    async def _orgs(self):  # noqa: ARG001  # the session's
        return ["acme", "default"]

    monkeypatch.setattr(held_assignments, "read_assignments", _assigned)
    monkeypatch.setattr(held_assignments, "org_roles", _org_roles)
    monkeypatch.setattr(
        "provisa.auth.wiring.build_auth_provider",
        lambda auth_config, admin_pool=None: _ByName([]),  # noqa: ARG005  # the builder's
    )
    monkeypatch.setattr("provisa.api.org_resolve.resolve_session_org", _resolve)
    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", _nothing)
    monkeypatch.setattr("provisa.security.role_probe.suspended", _nothing)
    monkeypatch.setattr("provisa.executor.redirect.delivery_from_request", lambda **_k: None)
    monkeypatch.setattr(bolt_session, "_execute_cypher", _executed)
    monkeypatch.setattr(BoltSession, "_graph_session", _graph_session)
    monkeypatch.setattr(BoltSession, "_member_orgs", _orgs)
    monkeypatch.setattr(
        BoltSession, "_principal_scope", lambda self, state, role, named: contextlib.nullcontext()
    )
    state = _state("provisa", multitenancy=True)
    state.config = None
    state.org_registry = {}  # no org's model is built: a failure's text names no table
    _serve(monkeypatch, state)
    return reached


async def _sign_in(session: _Recorded, user: str) -> None:
    await session.handle_logon([dict(_BEARER, credentials=user)])


async def _run(session: _Recorded, database: str) -> None:
    await session.handle_run(["MATCH (n:Orders) RETURN n.id AS id", {}, {"db": database}])
    session.handle_reset()  # the request ends: its records are not pulled


async def test_a_member_of_one_organization_signs_in_and_reads_there(ran):
    """What heidi holds she holds in acme, and the deployment's own org gives her no role."""
    session = _Recorded((5, 4))
    await _sign_in(session, "heidi")
    await _run(session, "acme.provisa_steward")
    assert session.failures == []
    assert ran == [("acme", "steward")]


async def test_a_role_is_held_in_the_organization_it_was_given_in(ran):
    session = _Recorded((5, 4))
    await _sign_in(session, "grace")
    await _run(session, "acme.provisa_org_admin")
    assert ran == []
    assert [code for code, _ in session.failures] == ["Neo.ClientError.Security.Forbidden"]

    session = _Recorded((5, 4))
    await _sign_in(session, "grace")
    await _run(session, "acme.provisa_analyst")
    assert (session.failures, session._sign_in.roles) == ([], ["analyst"])
    assert ran == [("acme", "analyst")]


async def test_one_holding_no_role_in_the_organization_named_is_refused_by_name(ran):
    session = _Recorded((5, 4))
    await _sign_in(session, "heidi")
    await _run(session, "default.provisa_steward")
    assert ran == []
    assert session.failures == [(_UNAUTHORIZED, "'heidi' holds no role in this organization")]


async def test_a_session_signed_in_again_resolves_its_own_organization(ran):
    session = _Recorded((5, 4))
    await _sign_in(session, "heidi")
    await _run(session, "acme.provisa_steward")
    session.handle_logoff()
    await _sign_in(session, "grace")
    await _run(session, "default.provisa_org_admin")
    assert session.failures == []
    assert ran == [("acme", "steward"), ("default", "org_admin")]


# --- one connection, one sign-in after another ----------------------------------------------------


class _Wire(_Recorded):
    """A session whose records are recorded too."""

    def __init__(self, version: tuple[int, int]) -> None:
        super().__init__(version)
        self.records: list[list[Any]] = []

    def send_records(self, rows: list[list[Any]], start: int, count: int) -> tuple[int, int]:
        sent = rows[start : start + count]
        self.records += sent
        return len(sent), 0

    def send_failure(self, code: str, message: str) -> None:
        super().send_failure(code, message)
        self.state = State.FAILED
        self._end_all_requests()


@pytest.fixture
def members(monkeypatch, ran) -> list[tuple[str, str]]:
    """``ran``, with each org opened to its members alone and a token opening only its own org:
    grace belongs to acme and default, heidi to beta (``beta:heidi`` is heidi's beta token)."""
    from provisa.api.org_resolve import OrgResolutionError

    belongs = {"grace": ["acme", "default"], "heidi": ["beta"], "ivan": ["acme", "beta"]}

    async def _resolve(
        state,  # noqa: ARG001  # the resolver's
        *,
        user_id,
        requested_org=None,
        credential_org=None,
        **kw,  # noqa: ARG001  # the resolver's
    ):
        org = requested_org or credential_org
        if credential_org is not None and org != credential_org:
            raise OrgResolutionError("the credential is for another org")
        if org not in belongs[user_id]:
            raise OrgResolutionError("not a member of the org")
        return org

    class _Tokens(_Provider):
        async def validate_token(self, token: str) -> AuthIdentity:
            org, _, user = token.rpartition(":")
            if user not in belongs:
                raise ValueError("unknown token")
            return AuthIdentity(
                user_id=user, email=None, display_name=None, roles=[], active_org_id=org or None
            )

    async def _assigned(db_pool, identity, default_assignments):  # noqa: ARG001  # the reader's
        return [RoleAssignment("steward", "*")]

    async def _echoed(cypher, parameters, role_id, **kw):  # noqa: ARG001  # the executor's
        from provisa.core.request_context import current_org

        ran.append((current_org.get() or "", role_id))
        return ["id"], [[cypher]], None

    monkeypatch.setattr("provisa.api.org_resolve.resolve_session_org", _resolve)
    monkeypatch.setattr(held_assignments, "read_assignments", _assigned)
    monkeypatch.setattr("provisa.bolt.session._execute_cypher", _echoed)
    monkeypatch.setattr(
        "provisa.auth.wiring.build_auth_provider",
        lambda auth_config, admin_pool=None: _Tokens([]),  # noqa: ARG005  # the builder's
    )
    return ran


async def _by_logon(session: _Recorded, token: str) -> None:
    await session.handle_logon([dict(_BEARER, credentials=token)])


async def _by_logoff_and_logon(session: _Recorded, token: str) -> None:
    session.handle_logoff()
    await _by_logon(session, token)


async def _by_hello(session: _Recorded, token: str) -> None:
    await session.handle_hello([dict(_BEARER, credentials=token)])


_AGAIN = {
    "logon": ((5, 4), _by_logon, _by_logon),
    "logoff-logon": ((5, 4), _by_logon, _by_logoff_and_logon),
    "hello-4.4": ((4, 4), _by_hello, _by_hello),
}


@pytest.mark.parametrize("again", _AGAIN)
@pytest.mark.parametrize("token", ["heidi", "beta:heidi", "beta:ivan"])
async def test_each_sign_in_opens_only_its_own_organization(again, token, members):
    version, first, second = _AGAIN[again]
    session = _Wire(version)
    await first(session, "grace")
    await _run(session, "acme.provisa_steward")
    await second(session, token)
    assert session.failures == []
    await _run(session, "acme.provisa_steward")
    assert [code for code, _ in session.failures] == ["Neo.ClientError.Security.Forbidden"]
    await _run(session, "beta.provisa_steward")
    assert members == [("acme", "steward"), ("beta", "steward")]


@pytest.mark.parametrize("again", _AGAIN)
async def test_each_sign_in_starts_with_no_open_result(again, members):
    version, first, second = _AGAIN[again]
    session = _Wire(version)
    await first(session, "grace")
    session.handle_begin([{"db": "acme.provisa_steward"}])
    await session.handle_run(["MATCH (n) RETURN 1", {}, {}])
    await session.handle_run(["MATCH (n) RETURN 2", {}, {}])
    open_requests = [session._sign_in.deadline, session._sign_in.set_aside[0].deadline]
    await second(session, "heidi")
    assert all(d is not None and d._stopped for d in open_requests)
    session.handle_begin([{"db": "beta.provisa_steward"}])
    await session.handle_run(["MATCH (n) RETURN 3", {}, {}])
    session.handle_pull([{"n": -1}])
    assert session.records == [["MATCH (n) RETURN 3"]]
    session.handle_pull([{"n": -1, "qid": 0}])
    assert session.records == [["MATCH (n) RETURN 3"]]


async def test_nothing_is_answered_after_a_logoff(members):
    session = _Wire((5, 4))
    await _by_logon(session, "grace")
    await session.handle_run(["MATCH (n) RETURN 1", {}, {"db": "acme.provisa_steward"}])
    session.handle_logoff()
    session.handle_pull([{"n": -1}])
    assert session.records == []
    assert [code for code, _ in session.failures] == ["Neo.ClientError.Request.Invalid"]


async def test_a_transaction_database_is_its_own_sign_ins(members):
    session = _Wire((5, 4))
    await _by_logon(session, "grace")
    session.handle_begin([{"db": "acme.provisa_steward"}])
    await _by_logoff_and_logon(session, "grace")
    await session.handle_run(["MATCH (n) RETURN 1", {}, {}])
    assert members == []


@pytest.mark.parametrize("again", ["logon", "hello-4.4"])
async def test_a_refused_sign_in_leaves_nobody_signed_in(again, members):
    version, first, second = _AGAIN[again]
    session = _Wire(version)
    await first(session, "grace")
    await second(session, "unknown")
    session.handle_reset()
    assert session.state is State.AUTHENTICATION
    await _run(session, "acme.provisa_steward")
    assert members == []
    assert session.failures[-1] == (_UNAUTHORIZED, "Not authenticated")


def test_a_connection_keeps_only_its_wire_outside_the_sign_in():
    """A field added to the session belongs to the sign-in, which is replaced whole, unless it is
    the connection's own. ``client_address`` is: HELLO names where the connection was made to, and
    a LOGOFF and LOGON on it send no other (#450)."""
    session = BoltSession(None, (5, 4))  # type: ignore[arg-type]
    own = {"writer", "bolt_version", "client_address", "state"}
    assert set(vars(session)) == own | {"_sign_in"}


# --- through the message loop ---------------------------------------------------------------------


class _Socket:
    """The connection's write side: what the server put on the wire."""

    def __init__(self) -> None:
        self.sent = bytearray()

    def write(self, data: bytes) -> None:
        self.sent += data

    async def drain(self) -> None:
        pass

    def tags(self) -> list[int]:
        """The tag of each message written, in order."""
        import struct

        tags: list[int] = []
        message = b""
        at = 0
        while at < len(self.sent):
            (size,) = struct.unpack("!H", bytes(self.sent[at : at + 2]))
            at += 2
            if size == 0:
                tags.append(message[1])
                message = b""
                continue
            message += bytes(self.sent[at : at + size])
            at += size
        return tags


async def _served(version: tuple[int, int], *sent: bytes) -> _Socket:
    """Each message sent, in order, through the server's own message loop on one connection."""
    from provisa.bolt import server
    from provisa.bolt.framing import write_message

    socket = _Socket()
    wire = _Socket()
    for message in sent:
        write_message(wire, message)
    wire.write(b"\x00\x00")  # an empty message: the loop ends
    reader = asyncio.StreamReader()
    reader.feed_data(bytes(wire.sent))
    reader.feed_eof()
    session = BoltSession(socket, version)  # type: ignore[arg-type]
    try:
        await server._serve(session, reader, socket)  # type: ignore[arg-type]
    finally:
        session.close()
    return socket


def _message(tag: int, *fields: Any) -> bytes:
    from provisa.bolt.packstream import pack_message

    return pack_message(tag, *fields)


def _undecodable(tag: int) -> bytes:
    """A message of the tag given whose one field is no PackStream value."""
    return bytes([0xB1, tag, 0xEF])


_RUN_IN_ACME = ["MATCH (n) RETURN 1", {}, {"db": "acme.provisa_steward"}]


@pytest.mark.parametrize("version", [(5, 4), (4, 4)])
async def test_an_undecodable_sign_in_leaves_nobody_signed_in(version, members):
    """A HELLO or LOGON that cannot be read is a sign-in: whoever was signed in is not, and
    nothing more is answered until RESET."""
    from provisa.bolt import messages as msg

    if version == (5, 4):
        first = [_message(msg.HELLO, {}), _message(msg.LOGON, dict(_BEARER, credentials="grace"))]
        again = _undecodable(msg.LOGON)
    else:
        first = [_message(msg.HELLO, dict(_BEARER, credentials="grace"))]
        again = _undecodable(msg.HELLO)
    socket = await _served(
        version,
        *first,
        _message(msg.RUN, *_RUN_IN_ACME),
        _message(msg.PULL, {"n": -1}),
        again,
        _message(msg.RUN, *_RUN_IN_ACME),
        _message(msg.PULL, {"n": -1}),
        _message(msg.RESET),
        _message(msg.RUN, *_RUN_IN_ACME),
    )
    assert members == [("acme", "steward")]
    sign_in = [msg.SUCCESS] * len(first)
    assert socket.tags() == [
        *sign_in,
        msg.SUCCESS,  # RUN
        msg.RECORD,
        msg.SUCCESS,  # PULL
        msg.FAILURE,  # the sign-in that could not be read
        msg.IGNORED,
        msg.IGNORED,
        msg.SUCCESS,  # RESET
        msg.FAILURE,  # nobody is signed in
    ]


async def test_an_undecodable_message_is_answered_as_any_failure(members):
    """A message that cannot be read fails the session: what follows is ignored until RESET."""
    from provisa.bolt import messages as msg

    socket = await _served(
        (5, 4),
        _message(msg.HELLO, {}),
        _message(msg.LOGON, dict(_BEARER, credentials="grace")),
        _undecodable(msg.RUN),
        _message(msg.RUN, *_RUN_IN_ACME),
        _message(msg.RESET),
        _message(msg.RUN, *_RUN_IN_ACME),
        _message(msg.PULL, {"n": -1}),
    )
    assert members == [("acme", "steward")]
    assert socket.tags() == [
        msg.SUCCESS,
        msg.SUCCESS,
        msg.FAILURE,  # the RUN that could not be read
        msg.IGNORED,
        msg.SUCCESS,  # RESET
        msg.SUCCESS,  # RUN
        msg.RECORD,
        msg.SUCCESS,  # PULL
    ]


async def test_a_reset_ends_the_transactions_database(members):
    """RESET ends the transaction, and with it the database its BEGIN named: a later RUN that names
    none does not run there."""
    from provisa.bolt import messages as msg

    socket = await _served(
        (5, 4),
        _message(msg.HELLO, {}),
        _message(msg.LOGON, dict(_BEARER, credentials="grace")),
        _message(msg.BEGIN, {"db": "acme.provisa_steward"}),
        _message(msg.RESET),
        _message(msg.RUN, "MATCH (n) RETURN 1", {}, {}),
        _message(msg.PULL, {"n": -1}),
    )
    assert members == []
    assert socket.tags()[-2:] == [msg.FAILURE, msg.IGNORED]
