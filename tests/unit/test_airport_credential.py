# Copyright (c) 2026 Kenneth Stott
# Canary: 9e2b7d46-1a83-4c5f-b6d0-4f7a3c8e1b92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The airport Flight service authenticates its callers (REQ-1263, REQ-273, REQ-1120).

The call's ``authorization: Bearer`` header used to BE the role: whatever name it carried was the
role the call read and wrote as. With authentication on it is a credential — validated like every
other transport's — and the role comes from the validated identity; a role the identity does not
hold is refused. A deployment with no auth provider keeps the bearer-names-the-role behaviour.
"""

# Requirements: REQ-1263, REQ-273, REQ-1120

from __future__ import annotations

import types

import pyarrow.flight as flight
import pytest

from provisa.api.airport.server import ProvisaAirportServer
from provisa.auth.models import AuthIdentity
from tests.role_state import RoleState

_AUTH_CONFIG = {"provider": "oidc", "default_role": "seller", "role_mapping": []}
_ROLES = ("seller", "hr_reader", "org_admin")


class _Call:
    """A call's context: the headers it arrived with, as the server's middleware keeps them."""

    def __init__(self, bearer: str | None = None, role: str | None = None):
        headers: dict[str, list[str]] = {}
        if bearer is not None:
            headers["authorization"] = [f"Bearer {bearer}"]
        if role is not None:
            headers["x-provisa-role"] = [role]
        self._headers = headers

    def get_middleware(self, key: str):
        assert key == "headers"
        return types.SimpleNamespace(headers=self._headers)


@pytest.fixture(autouse=True)
def _call_bindings_end_with_the_test():
    """A served call binds its principal, session variables and entitlements in the context of
    its own Flight RPC thread. These tests call the handler on the test's thread instead, so what
    a call binds is put back when the test ends rather than carried into the next test."""
    from provisa.api.airport.query import _call_principal
    from provisa.core.request_context import current_session_vars
    from provisa.entitlements import runtime as entitlements

    principal = _call_principal.set(_call_principal.get())
    session_vars = current_session_vars.set(current_session_vars.get())
    bound_entitlements = entitlements._current.set(entitlements._current.get())  # REQ-2219
    yield
    entitlements._current.reset(bound_entitlements)
    current_session_vars.reset(session_vars)
    _call_principal.reset(principal)


def _identity(roles: list[str]) -> AuthIdentity:
    return AuthIdentity(
        user_id="u-1",
        email=None,
        display_name=None,
        roles=roles,
        raw_claims={},
        active_org_id=None,
    )


def _server(monkeypatch, *, auth: bool, middleware_only: bool = False) -> ProvisaAirportServer:
    srv = ProvisaAirportServer.__new__(ProvisaAirportServer)
    srv._state = RoleState(
        auth_config=_AUTH_CONFIG if auth and not middleware_only else None,
        auth_middleware_active=auth,
        admin_db=None,
        contexts={r: object() for r in _ROLES},
        roles={r: {"id": r} for r in _ROLES},
    )
    validated: list[str] = []

    async def _validate(state, token, surface):  # noqa: ARG001  # mirrors the real validator
        validated.append(token)
        if token == "sam-token":
            return _identity(["seller"])
        if token == "both-token":
            return _identity(["seller", "hr_reader"])
        raise ValueError("no such credential")

    monkeypatch.setattr("provisa.auth.bearer.validate_bearer_credential", _validate)
    monkeypatch.setattr(
        "provisa.core.connection_loop.run_on_connection_loop",
        lambda coro, **kwargs: __import__("asyncio").run(coro),
    )
    monkeypatch.setattr(
        "provisa.security.meta_role.ensure_meta_role",
        lambda state, members: "meta:" + "+".join(sorted(set(members))),
    )
    srv._validated = validated  # type: ignore[attr-defined]
    return srv


# --- authentication on -----------------------------------------------------------------------------


def test_a_role_name_is_not_a_credential(monkeypatch):
    srv = _server(monkeypatch, auth=True)
    for named in _ROLES:
        with pytest.raises(flight.FlightUnauthenticatedError, match="credential rejected"):
            srv._role(_Call(bearer=named))
    assert srv._validated == list(_ROLES), "each bearer went to the credential validator"


def test_a_call_without_a_credential_is_refused_whatever_the_default_role(monkeypatch):
    monkeypatch.setenv("PROVISA_AIRPORT_DEFAULT_ROLE", "org_admin")
    srv = _server(monkeypatch, auth=True)
    with pytest.raises(flight.FlightUnauthenticatedError, match="credential is required"):
        srv._role(_Call())
    with pytest.raises(flight.FlightUnauthenticatedError, match="credential is required"):
        srv._role(_Call(role="org_admin"))


def test_the_role_comes_from_the_validated_identity(monkeypatch):
    srv = _server(monkeypatch, auth=True)
    assert srv._role(_Call(bearer="sam-token")) == "seller"
    assert srv._role(_Call(bearer="both-token", role="hr_reader")) == "hr_reader"
    # A set of held roles acts as its meta-role; it has no surface in this fixture, which is
    # the ordinary answer for a role with none.
    with pytest.raises(flight.FlightServerError, match="meta:hr_reader\\+seller.*no data surface"):
        srv._role(_Call(bearer="both-token", role="seller,hr_reader"))


def test_a_role_the_identity_does_not_hold_is_refused_saying_nothing_of_it(monkeypatch):
    # REQ-2076: naming a role not held is a security event; the caller learns nothing of the role.
    srv = _server(monkeypatch, auth=True)
    for requested in ("org_admin", "seller,org_admin"):
        with pytest.raises(flight.FlightUnauthorizedError, match="^airport: not permitted$"):
            srv._role(_Call(bearer="sam-token", role=requested))
    with pytest.raises(flight.FlightUnauthorizedError, match="is not a role"):
        srv._role(_Call(bearer="sam-token", role="meta:hr_reader+seller"))


def test_a_live_auth_layer_with_no_config_fails_closed(monkeypatch):
    srv = _server(monkeypatch, auth=True, middleware_only=True)
    with pytest.raises(flight.FlightServerError, match="auth_config not configured"):
        srv._role(_Call(bearer="org_admin"))


# --- no auth provider: as before ------------------------------------------------------------------


def test_with_no_auth_provider_the_bearer_names_the_role(monkeypatch):
    monkeypatch.delenv("PROVISA_AIRPORT_DEFAULT_ROLE", raising=False)
    srv = _server(monkeypatch, auth=False)
    assert srv._role(_Call(bearer="hr_reader")) == "hr_reader"
    assert srv._validated == [], "there is no credential to validate"
    with pytest.raises(flight.FlightServerError, match="unknown role"):
        srv._role(_Call(bearer="ghost"))
    with pytest.raises(flight.FlightServerError, match="no role"):
        srv._role(_Call())
    monkeypatch.setenv("PROVISA_AIRPORT_DEFAULT_ROLE", "seller")
    assert srv._role(_Call()) == "seller"


# --- every RPC goes through the rule: reads, catalog, writes --------------------------------------


def _rpcs(srv):
    """Each RPC the service answers, called as a client naming a role would call it."""
    descriptor = flight.FlightDescriptor.for_path("sales", "orders")
    ticket = flight.Ticket(b'{"schema": "sales", "table": "orders"}')

    def _exchange(call):
        # DoExchange carries the DML: INSERT, UPDATE and DELETE all arrive here.
        return srv.do_exchange(call, descriptor, reader=None, writer=None)

    return {
        "do_get (scan)": lambda call: srv.do_get(call, ticket),
        "get_flight_info": lambda call: srv.get_flight_info(call, descriptor),
        "do_action list_schemas (catalog)": lambda call: list(
            srv.do_action(call, flight.Action("list_schemas", b""))
        ),
        "do_action endpoints": lambda call: list(
            srv.do_action(call, flight.Action("endpoints", b""))
        ),
        "do_exchange (insert/update/delete)": _exchange,
    }


@pytest.fixture
def secured(monkeypatch):
    srv = _server(monkeypatch, auth=True)
    srv._state.multitenancy = False
    srv._state.org_id = "default"
    reached: list[str] = []
    # Anything past the credential rule would resolve the role's catalog first.
    monkeypatch.setattr(
        srv, "_catalog_for_role", lambda role_id: reached.append(role_id) or [], raising=False
    )
    srv._reached = reached  # type: ignore[attr-defined]
    return srv


@pytest.mark.parametrize(
    "rpc",
    [
        "do_get (scan)",
        "get_flight_info",
        "do_action list_schemas (catalog)",
        "do_action endpoints",
        "do_exchange (insert/update/delete)",
    ],
)
@pytest.mark.parametrize(
    "call",
    [_Call(bearer="org_admin"), _Call(), _Call(role="org_admin"), _Call(bearer="forged")],
    ids=["a role name as the bearer", "no header", "a role header alone", "a forged credential"],
)
def test_no_rpc_serves_a_call_that_presents_no_valid_credential(secured, rpc, call):
    with pytest.raises(flight.FlightUnauthenticatedError):
        _rpcs(secured)[rpc](call)
    assert secured._reached == [], "nothing was resolved for the caller"


@pytest.mark.parametrize(
    "rpc",
    ["do_get (scan)", "get_flight_info", "do_exchange (insert/update/delete)"],
)
def test_a_valid_credential_cannot_read_or_write_as_a_role_it_does_not_hold(secured, rpc):
    with pytest.raises(flight.FlightUnauthorizedError, match="not permitted"):  # REQ-2076
        _rpcs(secured)[rpc](_Call(bearer="sam-token", role="org_admin"))
    assert secured._reached == []


def test_a_provider_that_takes_no_bearer_credential_is_unauthenticated_with_the_reason(monkeypatch):
    srv = _server(monkeypatch, auth=True)

    async def _validate(state, token, surface):  # noqa: ARG001
        raise PermissionError("auth provider 'basic' accepts no bearer credential")

    monkeypatch.setattr("provisa.auth.bearer.validate_bearer_credential", _validate)
    with pytest.raises(flight.FlightUnauthenticatedError, match="accepts no bearer credential"):
        srv._role(_Call(bearer="anything"))


# --- who the audit row names (REQ-074) -------------------------------------------------------------


def _audited_as(monkeypatch, srv, call) -> tuple[str, str]:
    """(role the statement is governed as, user its audit identity names) for one scan."""
    from provisa.api.airport import query
    from provisa.audit.context import current_audit_identity

    seen: dict[str, str] = {}

    async def _govern(sql, role_id, state, *, session_vars, deliver):  # noqa: ARG001
        identity = current_audit_identity()
        assert identity is not None and identity.surface == "airport"
        seen.update(role=role_id, user=identity.user_id)
        return "plan"

    monkeypatch.setattr("provisa.pgwire._pipeline.govern_batch_final_plan", _govern)
    monkeypatch.setattr("provisa.pgwire._pipeline.require_governed_plan", lambda plan: None)
    monkeypatch.setattr(
        query, "run_on_connection_loop", lambda coro, **kwargs: __import__("asyncio").run(coro)
    )
    role = srv._role(call)
    assert query._plan_for_scan(srv._state, "SELECT 1", role, answer=None) == "plan"
    return seen["role"], seen["user"]


def test_the_audit_row_names_the_signed_in_user_not_the_role(monkeypatch):
    """The role was recorded as the user: an audit trail could not tell two users of one role
    apart."""
    srv = _server(monkeypatch, auth=True)
    assert _audited_as(monkeypatch, srv, _Call(bearer="sam-token")) == ("seller", "u-1")
    assert _audited_as(monkeypatch, srv, _Call(bearer="both-token", role="hr_reader")) == (
        "hr_reader",
        "u-1",
    )


def test_with_no_auth_provider_the_named_role_is_the_principal(monkeypatch):
    srv = _server(monkeypatch, auth=False)
    assert _audited_as(monkeypatch, srv, _Call(bearer="seller")) == ("seller", "seller")


def test_a_statement_run_before_the_caller_is_decided_is_a_defect():
    import contextvars

    from provisa.api.airport import query

    with pytest.raises(RuntimeError, match="before the call's principal was bound"):
        contextvars.Context().run(query._principal)
