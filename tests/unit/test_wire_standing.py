# Copyright (c) 2026 Kenneth Stott
# Canary: 02d8e5b8-caef-4261-8893-b0cc247dc4f8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.


"""A pgwire or Bolt connection holds its sign-in against the control plane before each statement
(provisa/auth/standing.py, REQ-2404).

Each test signs a person in to a control plane of its own, writes a change as another worker would,
lets this worker's watcher read once, and asks for the next statement."""

# Requirements: REQ-2404, REQ-1263, REQ-2266

from __future__ import annotations

import asyncio
import io
import time
from types import SimpleNamespace
from typing import Any

import bcrypt
import pytest
from sqlalchemy.exc import OperationalError

from provisa.auth import access_watch, held_assignments, standing
from provisa.auth.models import AuthIdentity
from provisa.auth.pat import PersonalAccessTokenStore
from provisa.core.connection_loop import connection_loop
from provisa.core.request_context import require_current_org
from provisa.security.role_probe import NOT_PERMITTED

#: No org is bound outside a connection's own work, as in a server.
pytestmark = pytest.mark.unbound

ORG = "default"
WHO = "grace"
PASSWORD = "wire-standing-password"


class _State(SimpleNamespace):
    """Its compiled contexts are an org's, as the application state's are: refused with none bound."""

    @property
    def contexts(self) -> dict[str, object]:
        require_current_org()
        return {"analyst": object(), "steward": object()}


class Plane:
    """A control plane, its person, and the application state a connection is served by."""

    def __init__(self, control_plane) -> None:
        self._engine = control_plane.engine()
        self.model = control_plane.org(ORG)
        self.state = _State(
            auth_config={
                "provider": "basic",
                "jwt_secret": "wire-standing-signing-key-not-a-secret",
                "role_mapping": [],
                "default_role": "analyst",
                "assignments_source": "provisa",
                "default_assignments": [],
            },
            auth_middleware_active=True,
            auth_reconfig_generation=0,
            multitenancy=False,
            org_id=ORG,
            admin_db=control_plane.platform,
            platform_model_db=self.model,
            roles={},
            platform_roles={},
            user_attributes={},
            settings_overrides={"derived_roles": []},
            meta_roles={},
            meta_qualifiers={},
        )
        hashed = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode()
        self.write(
            "INSERT INTO roles (id) VALUES ('analyst'), ('steward') ON CONFLICT DO NOTHING",
            "INSERT INTO public.local_users (id, username, password_hash, email, roles, attributes) "
            f"VALUES ('{WHO}', '{WHO}', '{hashed}', '{WHO}@wire.test', '[]', '{{}}')",
            "INSERT INTO public.user_org_memberships (user_id, org_id) "
            f"VALUES ('{WHO}', '{ORG}') ON CONFLICT DO NOTHING",
        )

    def write(self, *statements: str) -> None:
        with self._engine.begin() as conn:
            conn.exec_driver_sql(f"SET LOCAL search_path TO org_{ORG}, public")
            for statement in statements:
                conn.exec_driver_sql(statement)

    def grant(self, *roles: str, until: str = "NULL") -> None:
        for role in roles:
            self.write(
                "INSERT INTO user_role_assignments (user_id, role_id, domain_id, expires_at) "
                f"VALUES ('{WHO}', '{role}', '*', {until})"
            )

    def revoke(self, role: str) -> None:
        self.write(f"DELETE FROM user_role_assignments WHERE role_id = '{role}'")

    def token(self, *scopes: str) -> str:
        issued = PersonalAccessTokenStore(self.state.admin_db).issue(
            user_id=WHO, org_id=ORG, name="ci", env_name="prod", scopes=list(scopes)
        )
        return asyncio.run(issued)[0]

    def watched(self) -> None:
        """One round of this worker's watcher."""
        conns: dict = {}
        watch = access_watch.of(self.state)
        watch._tick(conns)
        assert not watch._failing
        access_watch._close(conns)


@pytest.fixture
def plane(control_plane, monkeypatch):
    plane = Plane(control_plane)
    read = held_assignments.read_assignments

    async def _from_the_org(_pool, identity, default_assignments):
        return await read(plane.model, identity, default_assignments)

    monkeypatch.setattr(held_assignments, "read_assignments", _from_the_org)
    monkeypatch.setattr("provisa.api.app.state", plane.state)
    monkeypatch.setattr("provisa.pgwire.server.state", plane.state)
    # A meta-role is built by id: no deployment is loaded to build it from.
    monkeypatch.setattr(
        "provisa.security.meta_role.ensure_meta_role",
        lambda _state, members, qualifiers=(): "+".join(sorted({*members, *qualifiers})),
    )
    with connection_loop():
        yield plane


class Pgwire:
    """A pgwire connection."""

    def __init__(self, secret: str = PASSWORD, named: str | None = None) -> None:
        from provisa.core.egress import CountingWriter
        from provisa.pgwire.server import ProvisaHandler, ProvisaSession

        self.errors: list[tuple[str, str, str]] = []
        handler: Any = object.__new__(ProvisaHandler)
        handler._meter = handler.wfile = CountingWriter(io.BytesIO(), None)
        handler._send_pg_error = lambda *error: self.errors.append(error)
        handler._open_request = lambda: None
        handler.send_authentication_ok = lambda: None
        handler.handle_post_auth = lambda ctx: None  # noqa: ARG005  # the handler's
        self.handler, self.session = handler, ProvisaSession()
        self.released = 0
        self.ctx: Any = SimpleNamespace(
            params={"user": WHO, **({"provisa.role": named} if named else {})},
            session=self.session,
            has_error=False,
            mark_error=lambda: None,
            release_results=self._release,
        )
        handler.handle_md5_password(self.ctx, secret.encode() + b"\x00")
        assert self.errors == []

    def _release(self) -> None:
        self.released += 1

    @property
    def acts_as(self) -> str | None:
        return self.session.role_id

    def asks(self) -> str:
        """What the next statement meets: "served", "refused" (the connection stays) or
        "ended"."""
        from provisa.pgwire.server import _SignedOut

        self.errors.clear()
        try:
            served = self.handler._admitted(self.ctx)
        except _SignedOut as ended:
            assert self.errors == [("FATAL", "42501", NOT_PERMITTED)]
            self.handler.send_error(ended, self.ctx)  # as the connection's loop does: says no more
            assert len(self.errors) == 1
            return "ended"
        if served:
            assert self.errors == []
            return "served"
        assert [e[:2] for e in self.errors] == [("ERROR", "57P03")]
        return "refused"


class Bolt:
    """A Bolt connection."""

    def __init__(self, secret: str = PASSWORD, named: str | None = None) -> None:
        from provisa.bolt.session import BoltSession

        self.failures: list[tuple[str, str]] = []
        session: Any = BoltSession(SimpleNamespace(), (5, 4))  # type: ignore[arg-type]
        session.send_failure = lambda code, message: self.failures.append((code, message))
        session.send_success = lambda meta=None: None  # noqa: ARG005  # the session's
        self.session, self._named = session, named
        bearer = secret != PASSWORD
        logon = {
            "scheme": "bearer" if bearer else "basic",
            "principal": "" if bearer else WHO,
            "credentials": secret,
        }
        asyncio.run(session.handle_logon([logon]))
        assert self.failures == []

    @property
    def acts_as(self) -> str | None:
        resolved = self.session._resolve_db(self._named and f"provisa_{self._named}")
        return "+".join(sorted(resolved[0].split(",")))

    def asks(self) -> str:
        from provisa.bolt.session import State
        from provisa.security.meta_role import RoleNotHeld

        self.failures.clear()

        async def _run() -> bool:
            if not await self.session._admitted():
                return False
            try:
                self.session._resolve_db(self._named and f"provisa_{self._named}")
            except RoleNotHeld as refused:
                await self.session._probed(refused, None)
                return False
            return True

        if asyncio.run(_run()):
            assert self.failures == []
            return "served"
        [(code, message)] = self.failures
        if self.session.state is State.DEFUNCT:
            assert (code, message) == ("Neo.ClientError.Security.Forbidden", NOT_PERMITTED)
            return "ended"
        assert code == "Neo.TransientError.General.DatabaseUnavailable"
        return "refused"


@pytest.fixture(params=[Pgwire, Bolt], ids=["pgwire", "bolt"])
def connect(request):
    return request.param


def test_a_statement_with_nothing_changed_asks_no_database(plane, connect, monkeypatch):
    plane.grant("analyst")
    connection = connect()
    monkeypatch.setattr(access_watch.AccessWatch, "_read", _never)
    monkeypatch.setattr(standing, "again", _never)
    assert [connection.asks() for _ in range(3)] == ["served"] * 3


def _never(*_args, **_kwargs):
    raise AssertionError("the control plane was asked")


def test_one_of_two_grants_revoked_narrows_the_connection(plane, connect):
    plane.grant("analyst", "steward")
    connection = connect()
    assert connection.acts_as == "analyst+steward"
    plane.revoke("steward")
    plane.watched()
    assert connection.asks() == "served"
    assert connection.acts_as == "analyst"


def test_a_role_granted_since_is_held_too(plane, connect):
    plane.grant("analyst")
    connection = connect()
    plane.grant("steward")
    plane.watched()
    assert connection.asks() == "served"
    assert connection.acts_as == "analyst+steward"


@pytest.mark.parametrize(
    "change",
    [
        f"DELETE FROM user_role_assignments WHERE user_id = '{WHO}'",
        f"UPDATE public.local_users SET is_active = false WHERE id = '{WHO}'",
        f"DELETE FROM public.local_users WHERE id = '{WHO}'",
    ],
    ids=["its grant", "its account disabled", "its account deleted"],
)
def test_a_connection_whose_sign_in_is_gone_ends(plane, connect, change):
    plane.grant("analyst")
    connection = connect()
    plane.write(change)
    plane.watched()
    assert connection.asks() == "ended"


def test_the_role_a_connection_named_ends_it(plane, connect, _role_probe_events):
    """It holds another. Losing a role it held is no probe for one it never had."""
    plane.grant("analyst", "steward")
    connection = connect(named="steward")
    assert connection.acts_as == "steward"
    plane.revoke("steward")
    plane.watched()
    assert connection.asks() == "ended"
    assert _role_probe_events == []


@pytest.mark.parametrize("gone", ["the token", "the role"])
def test_a_personal_access_token_ends_its_connection(plane, connect, gone):
    plane.grant("analyst", "steward")
    connection = connect(plane.token("steward"))
    plane.watched()
    assert connection.asks() == "served"
    if gone == "the token":
        plane.write("UPDATE public.personal_access_tokens SET revoked_at = now()")
    else:
        plane.revoke("steward")
    plane.watched()
    assert connection.asks() == "ended"


def test_a_grant_ends_on_its_own_with_no_write(plane, connect):
    plane.grant("analyst", until="now() + interval '3 seconds'")
    connection = connect()
    assert connection.asks() == "served"
    time.sleep(4)
    assert connection.asks() == "ended"


def test_a_worker_that_cannot_confirm_refuses_and_keeps_the_connection(plane, connect, monkeypatch):
    plane.grant("analyst")
    connection = connect()
    watch = access_watch.of(plane.state)
    with monkeypatch.context() as outage:

        def _unconfirmed(_planes):
            raise access_watch.Unconfirmed

        outage.setattr(watch, "reading", _unconfirmed)
        assert connection.asks() == "refused"
    assert connection.asks() == "served"


def test_a_sign_in_that_cannot_be_read_again_refuses_and_keeps_the_connection(
    plane, connect, monkeypatch
):
    plane.grant("analyst", "steward")
    connection = connect()
    plane.revoke("steward")
    plane.watched()

    async def _unreachable(*_args):
        raise OperationalError("SELECT", {}, Exception("no server"))

    with monkeypatch.context() as down:
        down.setattr(standing, "_identity_now", _unreachable)
        assert connection.asks() == "refused"
    assert connection.asks() == "served"
    assert connection.acts_as == "analyst"


def test_a_change_made_while_it_signed_in_is_seen(plane, connect, monkeypatch):
    """The stamps are taken before the credential is checked."""
    plane.grant("analyst", "steward")
    sign_in = held_assignments.sign_in

    async def _and_then_revoked(state, identity, org_id):
        holds = await sign_in(state, identity, org_id)
        plane.revoke("steward")
        return holds

    with monkeypatch.context() as racing:
        racing.setattr(held_assignments, "sign_in", _and_then_revoked)
        connection = connect()
    assert connection.acts_as == "analyst+steward"
    plane.watched()
    assert connection.asks() == "served"
    assert connection.acts_as == "analyst"


def test_a_pgwire_connection_drops_what_it_prepared_as_other_roles(plane):
    plane.grant("analyst", "steward")
    connection = Pgwire()
    plane.write("UPDATE public.local_users SET display_name = 'Grace H.'")
    plane.watched()
    assert (connection.asks(), connection.released) == ("served", 0)  # the same roles
    plane.revoke("steward")
    plane.watched()
    assert (connection.asks(), connection.released) == ("served", 1)


def test_a_membership_removed_ends_the_sign_in(plane):
    plane.state.multitenancy = True
    plane.grant("analyst")
    identity = AuthIdentity(
        user_id=WHO, email=None, display_name=None, roles=[], raw_claims={"username": WHO}
    )

    def _again():
        return asyncio.run(
            standing.again(plane.state, identity, org_id=ORG, roles_in=ORG, transport="pgwire")
        )

    assert _again().sign_in.may_name == ["analyst"]
    plane.write(f"DELETE FROM public.user_org_memberships WHERE user_id = '{WHO}'")
    with pytest.raises(standing.SignInEnded):
        _again()
