# Copyright (c) 2026 Kenneth Stott
# Canary: 69b4a68f-122e-4c09-8f2b-445bbd9b2626
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1528 (amended 2026-11-14): the owner of an environment who acts as one of the roles they hold
has exactly that role's rights, on every way in; what owning the environment confers is added only
when they act as every role they hold. A member holding one role acts as all of them by naming it.

HTTP's sign-in is held in test_auth_middleware_multitenancy, the environment routes in
test_env_routes_path_org and the UI in AuthContext.roles.test."""

# Requirements: REQ-1528

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from provisa.auth.models import AuthIdentity, RoleAssignment
from provisa.pgwire.client_statement import ClientStatement

pytestmark = pytest.mark.unit

_ORG = "acme"
_ENV = "dev"
_OWNER = "ada"
_ALL = "meta:analyst+viewer"
#: A right owning an environment confers, which neither role carries.
_OWNED = "create_view"


def _state(meta: bool = True) -> Any:
    from provisa.api.org_runtime import OrgRegistry
    from provisa.core.builtin_commands import declared

    (refresh,) = (f for f in declared() if f["name"] == "provisa.refresh_mv")
    refresh["visible_to"] = ["analyst", "viewer", _ALL]
    # A system command is reached by its grant and the meta domain (REQ-1008).
    reads = {"capabilities": ["catalog_read"], "domain_access": ["meta", "sales"]}
    roles = {r: {"id": r, "description": r, **reads} for r in ("analyst", "viewer")}
    # The surfaces are the held roles': a role with none (a control-plane role, or one reaching no
    # domain) is no member of what a sign-in naming none acts as.
    surfaces = dict.fromkeys(roles, object())
    roles[_ALL] = {
        "id": _ALL,
        "description": "both",
        "acting_chain": ["analyst", "viewer"],
        **reads,
    }
    return SimpleNamespace(
        org_id=_ORG,
        multitenancy=False,
        admin_db=object(),
        auth_config={"provider": "basic", "assignments_source": "provisa"},
        roles=roles,
        platform_roles={},
        surfaces=surfaces,
        meta_roles={_ALL: ("analyst", "viewer")},
        meta_qualifiers={},
        role_chains={},
        contexts={r: SimpleNamespace(tables={}) for r in roles},
        rls_contexts={},
        ruled_columns={},
        tracked_functions={refresh["name"]: refresh},
        tracked_webhooks={},
        undefined_commands={},
        user_attributes={},
        settings_overrides={"derived_roles": []},
        config=SimpleNamespace(derived_roles=[]),
        model_stamp="stamp",
        org_registry=OrgRegistry(),
    )


def _owner(**settled: Any) -> AuthIdentity:
    return AuthIdentity(user_id=_OWNER, email=None, display_name=None, roles=[], **settled)


@pytest.fixture
def owned(monkeypatch) -> Any:
    """``ada`` created ``dev`` and holds ``held`` there; the refresh command is admitted by
    ``create_view``, which only owning the environment gives her."""
    from provisa.api import data_change_commands
    from provisa.api.admin import materialize_right
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.core import env_authority
    from provisa.core.request_context import serving

    state = _state()
    case = SimpleNamespace(state=state, held=["analyst", "viewer"])

    async def _creator(_db, _org, _env):
        return _OWNER

    async def _read_held(_pool, identity, _source, _defaults):
        assert identity.user_id == _OWNER
        return [RoleAssignment(r, "*") for r in case.held]

    async def _refusal(identity, served, _mv):
        return None if _OWNED in _resolved_capabilities(identity, served) else f"no {_OWNED}"

    async def _refreshed(_state, _mv, **_kw):
        return {"success": True, "message": "refreshed"}

    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr(env_authority, "environment_owner", _creator)
    monkeypatch.setattr("provisa.auth.held_assignments.read_held", _read_held)
    monkeypatch.setattr(materialize_right, "refresh_refusal", _refusal)
    monkeypatch.setattr(data_change_commands, "refresh_view", _refreshed)
    monkeypatch.setattr("provisa.audit.pipeline.enqueue_audit", lambda *_a, **_k: None)
    with serving(_ORG, _ENV):
        yield case


async def _by_sql(state: Any, role: str) -> Any:
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    statement = ClientStatement("SELECT * FROM provisa.refresh_mv('mv1')")
    return await maybe_invoke_registered_function(statement, role, state)


async def _by_cypher(state: Any, role: str) -> Any:
    from provisa.api.data.action_exec import run_cypher_call
    from provisa.cypher.command_call import parse_command_call

    call = parse_command_call("CALL provisa.refresh_mv('mv1')", {})
    assert call is not None
    return await run_cypher_call(call, state, role)


async def _by_tool(state: Any, role: str) -> Any:
    from provisa.api.mcp import tool_commands

    return await tool_commands.call(state, role, "refresh_mv", {"mv_id": "mv1"})


#: The path a command takes on each wire: pgwire and Flight SQL run one function, Bolt another.
_WIRES = [("pgwire", _by_sql), ("flight", _by_sql), ("bolt", _by_cypher), ("mcp", _by_tool)]


async def _allowed(case: Any, wire: str, call: Any, role: str, identity: AuthIdentity) -> bool:
    """Whether the command, called over ``wire`` acting as ``role``, is let through."""
    from provisa.api.errors import ApiError
    from provisa.audit.context import audit_identity_scope
    from provisa.auth.derived_roles import principal_scope

    with audit_identity_scope(_OWNER, wire), principal_scope(case.state, identity, role):
        try:
            assert await call(case.state, role)
        except ApiError as refused:
            assert _OWNED in str(refused), refused
            return False
    return True


@pytest.mark.parametrize(("wire", "call"), _WIRES, ids=[w for w, _ in _WIRES])
@pytest.mark.parametrize(
    ("held", "role", "allowed"),
    [
        (["analyst", "viewer"], "viewer", False),
        (["analyst", "viewer"], "analyst", False),
        (["analyst", "viewer"], _ALL, True),
        (["viewer"], "viewer", True),
        # a control-plane role has no data surface, and is no part of what a sign-in acts as
        (["platform_admin", "viewer"], "viewer", True),
    ],
)
async def test_a_command_has_the_owners_rights_only_when_every_role_is_acted_as(
    owned, wire, call, held, role, allowed
):
    owned.held = held
    assert await _allowed(owned, wire, call, role, _owner()) is allowed


@pytest.mark.parametrize(("role", "allowed"), [("viewer", False), (_ALL, True)])
async def test_a_command_of_an_http_request_goes_by_the_role_it_runs_as(owned, role, allowed):
    """A route may name the role a command runs as in its path: the request acts as every role
    held, and the command as one."""
    identity = _owner(acting_roles=["analyst", "viewer"], acts_as_all=True)
    assert await _allowed(owned, "http", _by_sql, role, identity) is allowed


async def test_a_call_bound_with_no_credential_has_its_roles_rights_alone(owned):
    from provisa.api.data_change_commands import caller_request
    from provisa.audit.context import audit_identity_scope

    owned.held = ["viewer"]
    with audit_identity_scope(_OWNER, "pgwire"):
        request = await caller_request(owned.state, "viewer")
    assert request.state.identity.owner_rights == frozenset()


# -- what a call named, on each wire ---------------------------------------------------------------

#: A held role that reaches no domain: it has no data surface, so naming the viewer alone and
#: naming both act as the same one role.
_IDLE = "idle"


@pytest.fixture
def idle(owned):
    owned.state.roles[_IDLE] = {"id": _IDLE, "description": _IDLE, "capabilities": ["usage"]}
    owned.state.roles[_IDLE]["domain_access"] = []
    owned.held = ["viewer", _IDLE]
    return owned


async def _owns(state: Any, identity: AuthIdentity, role: str) -> bool:
    """Whether a command run as ``role``, for the principal bound here, has the owner's rights."""
    from provisa.api.data_change_commands import caller_request

    request = await caller_request(state, role)
    assert request.state.identity.env_capabilities
    return _OWNED in request.state.identity.owner_rights


async def _pgwire(state: Any, identity: AuthIdentity, named: str | None) -> tuple[bool, str]:
    from provisa.auth.derived_roles import principal_scope
    from provisa.auth.held_assignments import sign_in
    from provisa.pgwire.server import _acting

    holds = await sign_in(state, identity, _ORG)
    role = _acting(state, (_ORG, _ENV), identity, holds, named)[0]
    with principal_scope(state, identity, role):
        return await _owns(state, identity, role), role


async def _bearer(state: Any, identity: AuthIdentity, named: str | None) -> tuple[bool, str]:
    """Flight SQL, gRPC and Airport: one function."""
    import asyncio

    from provisa.auth.bearer import authorize_role_or_probe
    from provisa.auth.derived_roles import principal_scope
    from provisa.core.request_context import serving

    def _authorized() -> str:
        with serving(_ORG, _ENV):
            return authorize_role_or_probe(
                state, identity, named, transport="flight", endpoint="t", run=asyncio.run
            )

    role = await asyncio.to_thread(_authorized)
    with principal_scope(state, identity, role):
        return await _owns(state, identity, role), role


async def _bolt(state: Any, identity: AuthIdentity, named: str | None) -> tuple[bool, str]:
    from provisa.auth.held_assignments import default_request
    from provisa.bolt.session import BoltSession

    session = BoltSession(None, (5, 4))  # type: ignore[arg-type]
    holds = await session._holds(state, identity, _ORG)
    assert holds is not None
    signed_in = session._sign_in
    signed_in.identity, signed_in.roles, signed_in.held = identity, holds.may_name, holds.held
    signed_in.org_id, signed_in.env = _ORG, _ENV
    default = default_request(state, identity, holds.may_name[0], holds.may_name)
    role = session._meta_role(state, named or default)
    with session._principal_scope(state, role, named):
        return await _owns(state, identity, role), role


async def _mcp(state: Any, identity: AuthIdentity, named: str | None) -> tuple[bool, str]:
    from provisa.api.admin.capabilities import has_capability_request
    from provisa.api.env_routing import _settle_owner
    from provisa.api.mcp import server
    from provisa.auth.derived_roles import principal_scope

    await _settle_owner(state, _ORG, _ENV, identity)
    session_role, may_name = await server._roles_for_identity(identity, state, _ORG, _ENV)
    bound = [
        (var, var.set(value))
        for var, value in (
            (server._request_identity, identity),
            (server._request_role, session_role),
            (server._request_may_name, may_name),
            (server._request_org_id, _ORG),
        )
    ]
    try:
        with principal_scope(state, identity, session_role):
            role = server._acting_role(named, state)
            owns = await _owns(state, identity, role)
            # The tool's own check, what admits the call and what it is told say the same.
            assert has_capability_request(server._capability_request(role), _OWNED) is owns
            assert (_OWNED in server.call_rights(state, named)) is owns
            assert (_OWNED in server.session_owned_rights(state, role)) is owns
            return owns, role
    finally:
        for var, token in reversed(bound):
            var.reset(token)


_SIGN_INS = [_pgwire, _bearer, _bolt, _mcp]


@pytest.fixture
def signing_in(monkeypatch):
    from provisa.audit.context import audit_identity_scope
    from provisa.security import role_probe

    async def _not_suspended(*_a):
        return False

    monkeypatch.setattr(role_probe, "suspended", _not_suspended)
    with audit_identity_scope(_OWNER, "wire"):
        yield


@pytest.mark.parametrize("sign_in", _SIGN_INS)
@pytest.mark.parametrize(
    ("named", "owns"), [(None, True), ("viewer", False), ("idle,viewer", True)]
)
async def test_a_held_role_that_reaches_no_domain_counts(idle, signing_in, sign_in, named, owns):
    """REQ-1528: as the admin routes and the UI count it. All three act as the viewer."""
    idle.state.auth_config["default_role"] = "viewer"
    if sign_in is _bolt and named == "idle,viewer":
        named = "viewer,idle"
        with pytest.raises(PermissionError):  # it is no database of the session's
            await sign_in(idle.state, _owner(), named)
        return
    assert await sign_in(idle.state, _owner(), named) == (owns, "viewer")


@pytest.mark.parametrize("sign_in", _SIGN_INS)
@pytest.mark.parametrize(("named", "owns"), [(None, True), ("viewer", False)])
async def test_one_naming_none_acts_as_all_it_holds_though_mapped_to_another_role(
    owned, signing_in, sign_in, named, owns
):
    """Roles from claims: the claims name the analyst alone and are mapped to the default role,
    the viewer. Naming none has the owner's rights; picking the viewer has the viewer's."""
    owned.held = ["analyst"]
    owned.state.auth_config |= {"assignments_source": "claims", "default_role": "viewer"}
    identity = _owner()
    identity.roles = ["analyst"]
    assert await sign_in(owned.state, identity, named) == (owns, "viewer")


async def test_a_session_keeps_what_its_sign_in_settled(owned, signing_in):
    """A role given while a pgwire session is open is not one its sign-in chose to leave out."""
    from provisa.auth.derived_roles import principal_scope

    owned.held, identity = ["viewer"], _owner()
    owned.state.auth_config["default_role"] = "viewer"
    assert await _pgwire(owned.state, identity, None) == (True, "viewer")
    owned.held = ["analyst", "viewer"]
    with principal_scope(owned.state, identity, "viewer"):
        assert await _owns(owned.state, identity, "viewer")


async def test_a_token_naming_none_acts_as_one_scope(owned, signing_in, monkeypatch):
    from provisa.auth.held_assignments import settle_acting

    token = _owner(credential="pat", raw_claims={"pat": True, "scopes": ["analyst", "viewer"]})
    settle_acting(owned.state, token, "analyst", None, ["analyst", "viewer"])
    assert (token.acts_as, token.acts_as_all) == ("analyst", False)
    settle_acting(owned.state, token, _ALL, "analyst,viewer", ["analyst", "viewer"])
    assert (token.acts_as, token.acts_as_all) == (_ALL, True)


# -- MCP ------------------------------------------------------------------------------------------


@pytest.fixture
def session(owned):
    """An MCP session of the environment's owner, bound as the transport binds it."""
    from provisa.api.mcp import server

    def _open(*held: str, role: str) -> Any:
        identity = _owner(env_capabilities=frozenset({_OWNED}))
        for var, value in (
            (server._request_identity, identity),
            (server._request_role, role),
            (server._request_may_name, list(held)),
            (server._request_org_id, _ORG),
        ):
            tokens.append((var, var.set(value)))
        return owned.state

    tokens: list[Any] = []
    yield _open
    for var, token in reversed(tokens):
        var.reset(token)


_CALLS = [
    (("analyst", "viewer"), "viewer", False),
    (("analyst", "viewer"), _ALL, True),
    (("viewer",), "viewer", True),
]


@pytest.mark.parametrize(("held", "role", "owns"), _CALLS)
def test_an_mcp_tools_own_check_reads_the_role_the_call_acts_as(session, held, role, owns):
    from provisa.api.admin.capabilities import has_capability_request
    from provisa.api.mcp import server

    session(*held, role=role)
    request = server._capability_request(role)
    assert has_capability_request(request, _OWNED) is owns
    # A set's own rights are those of the roles it is made of.
    assert has_capability_request(request, "catalog_read")


@pytest.mark.parametrize(("held", "role", "owns"), _CALLS)
def test_describe_role_says_what_the_call_may_do(session, held, role, owns):
    from provisa.api import catalog_commands

    state = session(*held, role=role)
    said = catalog_commands.describe_role(state, role, set(held))["can_do"]
    assert (_OWNED in str(said)) is owns


@pytest.mark.parametrize(
    ("named", "admitted"),
    [
        (None, True),
        (" ", True),
        ("analyst,viewer", True),
        ("viewer", False),
        ("not_held", False),
    ],
)
def test_a_tool_offered_for_the_owners_rights_is_not_admitted_as_one_role(session, named, admitted):
    from provisa.api.mcp import server

    state = session("analyst", "viewer", role=_ALL)
    assert _OWNED in server.principal_rights(state)  # offered: every role, together
    assert (_OWNED in server.call_rights(state, named)) is admitted


# -- the reading itself ---------------------------------------------------------------------------


def test_owner_rights_are_refused_where_nothing_settled_the_roles():
    with pytest.raises(RuntimeError, match="acts as every role"):
        _ = _owner(env_capabilities=frozenset({_OWNED})).owner_rights
    assert _owner().owner_rights == frozenset()
