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
import datetime
import io
import itertools
import struct
import time
from types import SimpleNamespace
from typing import Any

import bcrypt
import jwt
import pytest
from sqlalchemy.exc import OperationalError

from provisa.api import model_reload
from provisa.auth import access_watch, held_assignments, standing
from provisa.auth.models import AuthIdentity, AuthProvider
from provisa.auth.pat import PersonalAccessTokenStore
from provisa.core import config_stamp, request_deadline
from provisa.core.connection_loop import connection_loop
from provisa.core.request_context import require_current_org
from provisa.entitlements.lists import ExpiryRule, HeldEntitlements, HeldList
from provisa.security.role_probe import NOT_PERMITTED

#: No org is bound outside a connection's own work, as in a server.
pytestmark = pytest.mark.unbound

ORG = "default"
OTHER = "acme"
WHO = "grace"
PASSWORD = "wire-standing-password"
EXPIRED = "the credential this connection signed in with has expired; sign in again"


class _State(SimpleNamespace):
    """Its compiled contexts are an org's, as the application state's are: refused with none bound."""

    loaded = ("analyst", "steward")

    @property
    def contexts(self) -> dict[str, object]:
        require_current_org()
        return dict.fromkeys(self.loaded, object())

    @property
    def roles(self) -> dict[str, dict]:
        require_current_org()
        return {role: {"capabilities": []} for role in self.loaded}


class Plane:
    """A control plane, its person, and the application state a connection is served by."""

    def __init__(self, control_plane) -> None:
        self._engine = control_plane.engine()
        self._org = control_plane.org
        self.model = control_plane.org(ORG)
        self.models = {ORG: self.model}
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
            platform_roles={},
            user_attributes={},
            settings_overrides={"derived_roles": []},
            meta_roles={},
            meta_qualifiers={},
            org_registry={},
            held_entitlements={},
        )
        hashed = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode()
        self.write(
            "INSERT INTO roles (id) VALUES ('analyst'), ('steward') ON CONFLICT DO NOTHING",
            "INSERT INTO public.local_users (id, username, password_hash, email, roles, attributes) "
            f"VALUES ('{WHO}', '{WHO}', '{hashed}', '{WHO}@wire.test', '[]', '{{}}')",
            "INSERT INTO public.user_org_memberships (user_id, org_id) "
            f"VALUES ('{WHO}', '{ORG}') ON CONFLICT DO NOTHING",
        )

    def another_org(self) -> None:
        """The org ``OTHER``, with the person a member of it."""
        from provisa.core.db import init_schema
        from tests.pg_control_plane import SCHEMA_SQL

        self.models[OTHER] = self._org(OTHER)
        asyncio.run(init_schema(self._org(OTHER), SCHEMA_SQL, org_id=OTHER))
        self.write(
            "INSERT INTO roles (id) VALUES ('analyst'), ('steward') ON CONFLICT DO NOTHING",
            f"INSERT INTO public.orgs (id, name) VALUES ('{OTHER}', '{OTHER}')",
            "INSERT INTO public.user_org_memberships (user_id, org_id) "
            f"VALUES ('{WHO}', '{OTHER}')",
            org=OTHER,
        )

    def write(self, *statements: str, org: str = ORG) -> None:
        with self._engine.begin() as conn:
            conn.exec_driver_sql(f"SET LOCAL search_path TO org_{org}, public")
            for statement in statements:
                conn.exec_driver_sql(statement)

    def grant(self, *roles: str, until: str = "NULL", org: str = ORG) -> None:
        for role in roles:
            self.write(
                "INSERT INTO user_role_assignments (user_id, role_id, domain_id, expires_at) "
                f"VALUES ('{WHO}', '{role}', '*', {until})",
                org=org,
            )

    def revoke(self, role: str, org: str = ORG) -> None:
        self.write(f"DELETE FROM user_role_assignments WHERE role_id = '{role}'", org=org)

    def token(self, *scopes: str, seconds: int | None = None) -> str:
        ends = None
        if seconds is not None:
            ends = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=seconds)
        issued = PersonalAccessTokenStore(self.state.admin_db).issue(
            user_id=WHO,
            org_id=ORG,
            name="ci",
            env_name="prod",
            scopes=list(scopes),
            expires_at=ends,
        )
        return asyncio.run(issued)[0]

    def session_token(self, seconds: int) -> str:
        """A session token as ``/auth/login`` gives one, ending ``seconds`` from now."""
        claims = {"sub": WHO, "username": WHO, "exp": int(time.time()) + seconds}
        return jwt.encode(claims, self.state.auth_config["jwt_secret"], algorithm="HS256")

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
        return await read(plane.models[require_current_org()], identity, default_assignments)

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


class _Rows:
    """Five rows of one column, read as they are sent."""

    result_format = None

    def __init__(self) -> None:
        self.left = iter(range(1, 6))

    def has_results(self) -> bool:
        return True

    def column_count(self) -> int:
        return 1

    def close(self) -> None:
        self.left = iter(())


class Pgwire:
    """A pgwire connection."""

    def __init__(self, secret: str = PASSWORD, named: str | None = None) -> None:
        from buenavista.postgres import BVContext
        from provisa.core.egress import CountingWriter
        from provisa.pgwire.server import ProvisaHandler, ProvisaSession

        self.errors: list[tuple[str, str, str]] = []
        self.rows: list[int] = []
        handler: Any = object.__new__(ProvisaHandler)
        handler._meter = handler.wfile = CountingWriter(io.BytesIO(), None)
        handler._send_pg_error = lambda *error: self.errors.append(error)
        handler._request = SimpleNamespace(open=lambda: None, close=lambda: None)
        handler._shield = request_deadline.shielded()
        handler._deadline = handler._session = None
        handler.send_authentication_ok = lambda: None
        handler.handle_post_auth = lambda ctx: None  # noqa: ARG005  # the handler's
        handler.send_row_description = lambda result: None  # noqa: ARG005  # the handler's
        handler.send_data_rows = self._send_rows
        self.handler = handler
        self.session: Any = ProvisaSession()
        self.session.execute_sql = lambda *_args, **_kwargs: _Rows()
        self.released = 0
        params = {"user": WHO, **({"provisa.role": named} if named else {})}
        self.ctx: Any = BVContext(self.session, None, params)
        release = self.ctx.release_results
        self.ctx.release_results = lambda: (self._release(), release())
        handler.handle_md5_password(self.ctx, secret.encode() + b"\x00")
        assert self.errors == []

    def _release(self) -> None:
        self.released += 1

    def _send_rows(self, result, limit: int = 0) -> int:
        rows = list(itertools.islice(result.left, limit or None))
        self.rows += rows
        return len(rows)

    def binds(self, portal: str = "p") -> None:
        """Parse and Bind a read of five rows."""
        name = portal.encode() + b"\x00"
        self.handler.handle_parse(self.ctx, name + b"SELECT id FROM sales.t\x00" + b"\x00\x00")
        self.handler.handle_bind(self.ctx, name + name + struct.pack("!hhh", 0, 0, 0))

    def fetches(self, count: int, portal: str = "p") -> list[int]:
        """The rows one Execute of ``portal`` is sent."""
        self.rows.clear()
        self.errors.clear()
        execute = portal.encode() + b"\x00" + struct.pack("!i", count)
        self.handler.handle_execute(self.ctx, execute)
        return list(self.rows)

    def syncs(self) -> None:
        self.handler.send_ready_for_query(self.ctx)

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
            [(severity, sqlstate, message)] = self.errors
            assert severity == "FATAL"
            self.handler.send_error(ended, self.ctx)  # as the connection's loop does: says no more
            assert len(self.errors) == 1
            if sqlstate == "28000":
                assert message == EXPIRED
                return "expired"
            assert (sqlstate, message) == ("42501", NOT_PERMITTED)
            return "ended"
        finally:
            self.syncs()
        if served:
            assert self.errors == []
            return "served"
        [(severity, sqlstate, message)] = self.errors
        assert severity == "ERROR"
        if sqlstate == "57014":
            assert "limits.request_timeouts.pgwire" in message
            return "timed out"
        assert sqlstate == "57P03"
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
        if code == "Neo.ClientError.Security.TokenExpired":
            assert (message, self.session.state) == (EXPIRED, State.DEFUNCT)
            return "expired"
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


def test_a_pgwire_connection_lets_go_of_what_it_described_as_other_roles(plane):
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


def test_rows_asked_for_after_the_request_ended_are_a_new_request(plane):
    plane.grant("analyst")
    connection = Pgwire()
    connection.binds()
    assert connection.fetches(2) == [1, 2]
    plane.write(f"UPDATE public.local_users SET is_active = false WHERE id = '{WHO}'")
    plane.watched()
    assert connection.fetches(2) == [3, 4]  # the same request: it finishes as it began
    connection.syncs()
    from provisa.pgwire.server import _SignedOut

    with pytest.raises(_SignedOut):
        connection.fetches(2)
    assert (connection.rows, connection.errors) == ([], [("FATAL", "42501", NOT_PERMITTED)])
    connection.syncs()


def test_a_result_goes_on_over_requests_while_the_roles_are_the_same(plane):
    plane.grant("analyst")
    connection = Pgwire()
    connection.binds()
    assert connection.fetches(2) == [1, 2]
    connection.syncs()
    plane.write("UPDATE public.local_users SET display_name = 'Grace H.'")
    plane.watched()
    assert connection.fetches(0) == [3, 4, 5]
    connection.syncs()


def test_a_result_being_read_when_the_roles_change_ends_by_name(plane):
    plane.grant("analyst", "steward")
    connection = Pgwire()
    connection.binds()
    assert connection.fetches(2) == [1, 2]
    connection.syncs()
    plane.revoke("steward")
    plane.watched()
    ended = (
        "ERROR",
        "55000",
        'portal "p" ended when the roles, lists or attributes this connection acts under '
        "changed; "
        "run its statement again",
    )
    for _ in range(2):
        assert connection.fetches(2) == []
        [error] = connection.errors
        assert error[:3] == ended
        connection.syncs()
    connection.handler.handle_describe(connection.ctx, b"Pp\x00")
    assert connection.errors[-1][:3] == ended
    connection.syncs()
    connection.binds()
    assert connection.fetches(2) == [1, 2]
    connection.syncs()
    assert connection.acts_as == "analyst"


def test_a_cursor_being_read_when_the_roles_change_ends_by_name(plane):
    plane.grant("analyst", "steward")
    connection = Pgwire()
    connection.session.cursors["c"] = SimpleNamespace(query_result=_Rows())
    plane.revoke("steward")
    plane.watched()
    assert connection.asks() == "served"

    def fetch() -> tuple[str, str]:
        connection.errors.clear()
        connection.handler._handle_fetch_move(connection.ctx, "FETCH 2 FROM c")
        connection.syncs()
        [error] = connection.errors
        return error[1], error[2]

    assert fetch() == (
        "55000",
        'cursor "c" ended when the roles, lists or attributes this connection acts under '
        "changed; "
        "run its statement again",
    )
    connection.handler._handle_close_cursor(connection.ctx, "CLOSE c")
    assert fetch()[0] == "34000"


def _bolt_reading_two_of_five(
    plane, monkeypatch, *roles: str, begins: bool = True
) -> tuple[Bolt, list[list]]:
    """A Bolt session holding ``roles``, in a transaction where it ``begins`` one, that has read two of a result's five
    rows; the records it is sent from here on."""
    from tests.unit.test_bolt_show_databases import _held_in_memory

    plane.grant(*roles)
    connection = Bolt()
    session = connection.session
    records: list[list] = []
    session._graph_session = _held_in_memory()
    session._send = lambda data, meter=None: 0  # noqa: ARG005  # the session's

    async def _five(*_args, **_kwargs):
        return ["n"], [[n] for n in range(1, 6)], None

    monkeypatch.setattr("provisa.bolt.session._execute_cypher", _five)
    monkeypatch.setattr(
        "provisa.bolt.session.pack_message",
        lambda tag, *fields: records.append([tag, *fields]) or b"",
    )
    if begins:
        session.handle_begin([{}])
    asyncio.run(session.handle_run(["MATCH (n) RETURN n", {}, {}]))
    session.handle_pull([{"n": 2}])
    assert connection.failures == []
    records.clear()
    return connection, records


def test_a_bolt_result_being_read_when_the_roles_change_ends_by_name(plane, monkeypatch):
    connection, _records = _bolt_reading_two_of_five(plane, monkeypatch, "analyst", "steward")
    session = connection.session
    plane.revoke("steward")
    plane.watched()
    asyncio.run(session.handle_run(["MATCH (n) RETURN n", {}, {}]))
    assert connection.failures == []
    session.handle_pull([{"n": 2, "qid": 0}])
    assert connection.failures == [
        (
            "Neo.ClientError.Transaction.Terminated",
            "the result ended when the roles, lists or attributes this session acts under changed; "
            "run the statement again",
        )
    ]
    session.handle_reset()


def test_a_bolt_result_being_read_when_a_role_is_added_goes_on(plane, monkeypatch):
    """A role granted while a result is half read takes none of the roles it was read as."""
    from provisa.bolt import messages as msg

    connection, records = _bolt_reading_two_of_five(plane, monkeypatch, "analyst")
    session = connection.session
    plane.grant("steward")
    plane.watched()
    asyncio.run(session.handle_run(["MATCH (n) RETURN n", {}, {}]))
    assert connection.failures == []
    records.clear()
    session.handle_pull([{"n": -1, "qid": 0}])
    assert connection.failures == []
    assert [fields for tag, *fields in records if tag == msg.RECORD] == [[[3]], [[4]], [[5]]]
    session.handle_reset()


# --- the entitlement lists a person acts under (REQ-2219, REQ-2440) ------------------------------


def _held(*tables: str, ends: datetime.datetime | None = None) -> dict[str, HeldEntitlements]:
    rules = () if ends is None else (ExpiryRule("analyst", ends, {"read": ("sales.orders",)}),)
    return {WHO: HeldEntitlements((HeldList("analyst", "tables", tables),), rules)}


def _account(plane, *tables: str) -> None:
    groups = ", ".join(f'"provisa:analyst:tables:{table}"' for table in tables)
    plane.write(
        f"""UPDATE public.local_users SET attributes = '{{"groups": [{groups}]}}'"""
        f" WHERE id = '{WHO}'"
    )
    plane.watched()


def _recorded(plane, area: str) -> None:
    plane.write(
        f"""UPDATE public.local_users SET attributes = '{{"area": "{area}"}}' WHERE id = '{WHO}'"""
    )
    plane.watched()


@pytest.fixture(
    params=[
        "the account's",
        "Provisa's",
        "an ended entry",
        "the account's attribute",
        "the org's attribute",
    ]
)
def lists_change(request, plane):
    """The person's lists or attributes, held before a connection signs in; called, they are
    others."""
    plane.grant("analyst")
    if request.param == "the account's attribute":
        _recorded(plane, "north")
        return lambda: _recorded(plane, "south")
    if request.param == "the org's attribute":
        plane.state.user_attributes = {WHO: {"area": "north"}}

        def _loaded() -> None:
            plane.state.user_attributes = {WHO: {"area": "south"}}

        return _loaded
    if request.param == "the account's":
        _account(plane, "sales.orders", "hr.pay")
        return lambda: _account(plane, "sales.orders")
    if request.param == "Provisa's":
        plane.state.held_entitlements = _held("sales.orders", "hr.pay")

        def _saved() -> None:
            plane.state.held_entitlements = _held("sales.orders")

        return _saved
    ends = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=6)
    plane.state.held_entitlements = _held("sales.orders", "hr.pay", ends=ends)

    def _passes() -> None:
        time.sleep(max(0.0, (ends - datetime.datetime.now(datetime.UTC)).total_seconds()) + 0.1)

    return _passes


def test_a_pgwire_connection_lets_go_of_what_it_read_under_other_lists(plane, lists_change):
    connection = Pgwire()
    connection.binds()
    assert connection.fetches(2) == [1, 2]
    connection.syncs()
    connection.session.cursors["c"] = SimpleNamespace(query_result=_Rows())
    assert (connection.asks(), connection.released) == ("served", 0)
    lists_change()
    assert connection.fetches(2) == []
    [error] = connection.errors
    assert error[:3] == (
        "ERROR",
        "55000",
        'portal "p" ended when the roles, lists or attributes this connection acts under '
        "changed; "
        "run its statement again",
    )
    connection.syncs()
    assert (connection.released, connection.session.ended_cursors) == (1, {"c"})
    connection.binds()
    assert connection.fetches(2) == [1, 2]
    connection.syncs()
    assert (connection.asks(), connection.released) == ("served", 1)


def _pulls(connection: Bolt, **meta: int) -> None:
    from provisa.bolt import messages as msg
    from provisa.bolt.server import _dispatch

    message = msg.BoltMessage(tag=msg.PULL, fields=[meta])
    asyncio.run(_dispatch(connection.session, message))


@pytest.mark.parametrize(
    ("in_transaction", "named"),
    [(True, {"qid": 0}), (True, {}), (False, {})],
    ids=["by its qid", "the last of a transaction", "auto-commit"],
)
def test_a_bolt_result_read_under_other_lists_ends_by_name(
    plane, monkeypatch, lists_change, in_transaction, named
):
    connection, records = _bolt_reading_two_of_five(plane, monkeypatch, begins=in_transaction)
    _pulls(connection, n=1)
    assert (connection.failures, len(records)) == ([], 1)
    records.clear()
    lists_change()
    _pulls(connection, n=-1, **named)
    assert connection.failures == [
        (
            "Neo.ClientError.Transaction.Terminated",
            "the result ended when the roles, lists or attributes this session acts under changed; "
            "run the statement again",
        )
    ]
    assert records == []


def test_a_bolt_result_whose_role_is_revoked_is_not_pulled_on(plane, monkeypatch):
    connection, records = _bolt_reading_two_of_five(plane, monkeypatch, "analyst", "steward")
    plane.revoke("steward")
    plane.watched()
    _pulls(connection, n=-1)
    assert [code for code, _ in connection.failures] == ["Neo.ClientError.Transaction.Terminated"]
    assert records == []


def test_a_run_ends_the_result_set_aside_under_other_lists_and_answers(
    plane, monkeypatch, lists_change
):
    connection, records = _bolt_reading_two_of_five(plane, monkeypatch)
    lists_change()
    asyncio.run(connection.session.handle_run(["MATCH (n) RETURN n", {}, {}]))
    _pulls(connection, n=-1)
    assert (connection.failures, len(records)) == ([], 5)
    asyncio.run(connection.session.handle_run(["MATCH (n) RETURN n", {}, {}]))
    _pulls(connection, n=-1, qid=0)
    assert [code for code, _ in connection.failures] == ["Neo.ClientError.Transaction.Terminated"]
    connection.session.handle_reset()


def test_results_go_on_when_the_same_lists_are_loaded_again(plane, monkeypatch):
    plane.state.held_entitlements = _held("sales.orders", "hr.pay")
    plane.state.user_attributes = {WHO: {"area": "north"}}
    connection, records = _bolt_reading_two_of_five(plane, monkeypatch, "analyst")
    other = Pgwire()
    other.binds()
    assert other.fetches(2) == [1, 2]
    other.syncs()
    plane.state.held_entitlements = _held("hr.pay", "sales.orders")
    plane.state.user_attributes = {WHO: {"area": "north"}}
    plane.write("UPDATE public.local_users SET display_name = 'Grace H.'")
    plane.watched()
    _pulls(connection, n=-1)
    assert (connection.failures, len(records)) == ([], 3)
    assert other.fetches(0) == [3, 4, 5]
    other.syncs()


def test_a_token_read_again_as_its_account_is_no_change_of_the_person(plane):
    """What a token says of itself (when it was issued, when it ends) is no attribute of the
    person's: the account read again says none of it."""
    from provisa.auth.providers.simple import SimpleAuthProvider
    from provisa.core.request_context import serving

    async def _id_for(username: str) -> str:
        return username

    hashed = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode()
    users = [{"username": WHO, "password_hash": hashed, "roles": ["analyst"]}]
    provider = SimpleAuthProvider(
        users, "a-signing-key-of-the-tests-not-a-secret", SimpleNamespace(id_for=_id_for)
    )

    async def _signs_in_and_is_read_again() -> tuple[AuthIdentity, AuthIdentity]:
        signed_in = await provider.validate_token(await provider.login(WHO, PASSWORD))
        return signed_in, await provider.ask_again(signed_in)

    signed_in, again = asyncio.run(_signs_in_and_is_read_again())
    assert "exp" in signed_in.raw_claims and "exp" not in again.raw_claims
    reach = standing.ReachInForce()
    with serving(ORG, "prod"):
        assert not reach.moved(plane.state, signed_in, ["analyst"])
        assert not reach.moved(plane.state, again, ["analyst"])
        plane.state.user_attributes = {WHO: {"area": "north"}}
        assert reach.moved(plane.state, again, ["analyst"])


def test_lists_that_cannot_be_read_end_what_was_read_under_others(plane):
    plane.grant("analyst")
    _account(plane, "sales.orders")
    connection = Pgwire()
    connection.binds()
    assert connection.fetches(2) == [1, 2]
    connection.syncs()
    plane.write(
        """UPDATE public.local_users SET attributes = '{"groups": ["provisa:analyst"]}'"""
        f" WHERE id = '{WHO}'"
    )
    plane.watched()
    assert connection.fetches(2) == []
    assert [error[1] for error in connection.errors] == ["55000"]
    connection.syncs()


def test_the_org_the_roles_were_read_in_is_the_one_watched(plane, connect):
    """``default_org_id`` names another org than the one this deployment's connections open."""
    plane.another_org()
    plane.state.config = SimpleNamespace(default_org_id=OTHER)
    plane.grant("analyst", "steward")
    connection = connect()
    plane.revoke("steward")
    plane.watched()
    assert connection.asks() == "served"
    assert connection.acts_as == "analyst"


@pytest.fixture
def behind(plane, monkeypatch):
    """This worker holds no role ``steward``: another process made it since the last load. What
    loading the model again does is the test's to say."""
    plane.state.loaded = ("analyst",)
    stored = asyncio.run(config_stamp.read(plane.model))[config_stamp.MODEL]
    runtime = SimpleNamespace(model_db=plane.model, model_stamp=stored - 1, view_context=None)
    plane.state.org_registry = {ORG: runtime}
    plane.grant("analyst")

    def _loads(after: float | None) -> None:
        async def _load(_runtime) -> None:
            if after is not None:
                await asyncio.sleep(after)
                plane.state.loaded = ("analyst", "steward")
                stamps = await config_stamp.read(plane.model)
                runtime.model_stamp = stamps[config_stamp.MODEL]

        monkeypatch.setattr(model_reload, "_load_again", _load)

    return _loads


def _moved(plane) -> None:
    plane.write(f"UPDATE user_role_assignments SET role_id = 'steward' WHERE user_id = '{WHO}'")
    plane.watched()


def test_a_person_moved_to_a_role_this_worker_has_not_loaded_is_served(plane, connect, behind):
    connection = connect()
    behind(0.0)
    _moved(plane)
    assert connection.asks() == "served"
    assert connection.acts_as == "steward"


def test_a_role_still_being_loaded_refuses_and_keeps_the_connection(
    plane, connect, behind, monkeypatch
):
    connection = connect()
    behind(1.5)
    monkeypatch.setattr(standing, "_LOAD_WAIT_S", 0.2)
    _moved(plane)
    assert connection.asks() == "refused"
    time.sleep(2)
    assert connection.asks() == "served"
    assert connection.acts_as == "steward"


def test_a_model_that_cannot_be_loaded_refuses_and_keeps_the_connection(plane, connect, behind):
    connection = connect()
    behind(None)
    _moved(plane)
    assert [connection.asks() for _ in range(2)] == ["refused"] * 2


def test_a_role_the_model_does_not_define_ends_the_connection(plane, connect, behind):
    connection = connect()
    behind(0.0)
    plane.write(
        "INSERT INTO roles (id) VALUES ('nobody')",
        f"UPDATE user_role_assignments SET role_id = 'nobody' WHERE user_id = '{WHO}'",
    )
    plane.watched()
    assert connection.asks() == "ended"


def test_a_slow_control_plane_refuses_the_statement_and_keeps_the_connection(
    plane, connect, monkeypatch
):
    """The accounts are locked by another transaction: the read of one waits for it."""
    plane.grant("analyst", "steward")
    connection = connect()
    plane.revoke("steward")
    plane.watched()
    with monkeypatch.context() as slow, plane._engine.begin() as holder:
        holder.exec_driver_sql("LOCK TABLE public.local_users IN ACCESS EXCLUSIVE MODE")
        slow.setattr("provisa.core.limits.request_timeout_for", lambda _transport: 1.0)
        began = time.monotonic()
        assert connection.asks() == ("timed out" if connect is Pgwire else "refused")
        assert time.monotonic() - began < 10
    assert connection.asks() == "served"
    assert connection.acts_as == "analyst"


@pytest.mark.parametrize(
    ("connect", "credential"),
    # The basic provider's pgwire clients send a password or a personal access token.
    [(Pgwire, "a personal token"), (Bolt, "a personal token"), (Bolt, "a session token")],
)
@pytest.mark.parametrize("read_again", [False, True], ids=["unchanged", "read again"])
def test_a_connection_ends_with_the_credential_it_signed_in_with(
    plane, connect, credential, read_again
):
    plane.grant("analyst")
    personal = credential == "a personal token"
    connection = connect(plane.token("analyst", seconds=4) if personal else plane.session_token(4))
    if read_again:
        plane.write("UPDATE public.local_users SET display_name = 'Grace H.'")
        plane.watched()
    assert connection.asks() == "served"
    time.sleep(5)
    assert connection.asks() == "expired"


def test_a_pgwire_connection_ends_with_its_providers_token(plane, monkeypatch):
    class _Issuer:
        provider_name = "oidc"

        async def validate_token(self, _token: str) -> AuthIdentity:
            ends = int(time.time()) + 3
            return AuthIdentity(
                user_id=WHO, email=None, display_name=None, roles=[], credential_ends=ends
            )

    monkeypatch.setattr(
        "provisa.auth.wiring.build_auth_provider",
        lambda auth_config, admin_pool=None: _Issuer(),  # noqa: ARG005  # the builder's
    )
    plane.state.auth_config["provider"] = "oidc"
    plane.grant("analyst")
    connection = Pgwire("an issuer's token")
    assert connection.asks() == "served"
    time.sleep(4)
    assert connection.asks() == "expired"


def test_a_password_has_no_end(plane, connect):
    plane.grant("analyst")
    connection = connect()
    sign_in = connection.session._sign_in if connect is Bolt else connection.session
    assert sign_in.standing._credential_ends is None


def test_a_credential_ends_where_there_is_no_control_plane():
    began = standing.begin(SimpleNamespace(admin_db=None, auth_config={"provider": "basic"}))
    identity = AuthIdentity(
        user_id=WHO, email=None, display_name=None, roles=[], credential_ends=int(time.time()) + 2
    )
    began.presented(identity)
    assert began.holds()
    time.sleep(3)
    with pytest.raises(standing.SignInExpired, match=EXPIRED):
        began.holds()


class _AccountGone:
    """A provider that can be asked again, whose account for the person no longer signs in."""

    rereads = True

    def __init__(self) -> None:
        self.asked = 0

    async def ask_again(self, identity: AuthIdentity) -> AuthIdentity:
        self.asked += 1
        raise ValueError("Invalid credentials")


def _asked_of(monkeypatch, provider: _AccountGone) -> SimpleNamespace:
    monkeypatch.setattr(
        "provisa.auth.wiring.build_auth_provider",
        lambda auth_config, admin_pool=None: provider,  # noqa: ARG005  # the builder's
    )
    return SimpleNamespace(
        admin_db=None,
        auth_config={"provider": "basic", "superuser": {"username": "root", "password": "secret"}},
    )


@pytest.mark.parametrize("user_id", ["platform-admin", "root"], ids=["break-glass", "superuser"])
def test_the_deployments_own_account_is_asked_of_no_provider(user_id, monkeypatch):
    """The configured superuser and the break-glass account are no provider's, as a stream's owner
    is read again (provisa.subscriptions.owner)."""
    provider = _AccountGone()
    state = _asked_of(monkeypatch, provider)
    identity = _own_sign_in(user_id)
    assert asyncio.run(standing._identity_now(state, identity)) is identity
    assert provider.asked == 0


_SUPERUSER = {"username": "root", "password": "secret"}
_SESSION_SECRET = "a-session-secret-of-thirty-two-bytes!"


def _own_sign_in(user_id: str) -> AuthIdentity:
    """A browser session of the deployment's own account, as provisa.auth.superuser signs it in."""
    from provisa.auth import superuser

    if user_id == superuser.BREAKGLASS_USERNAME:
        held = {
            "hash": bcrypt.hashpw(b"a-changed-password", bcrypt.gensalt(4)).decode(),
            "rotate": False,
        }
        token = superuser.issue_breakglass_session(
            user_id, "a-changed-password", held, _SESSION_SECRET
        )
        identity = superuser.validate_breakglass_session(token, held, _SESSION_SECRET)
    else:
        token = superuser.issue_superuser_session("root", "secret", _SUPERUSER, _SESSION_SECRET)
        identity = superuser.validate_superuser_session(token, _SUPERUSER, _SESSION_SECRET)
    assert identity is not None
    return identity


@pytest.mark.parametrize("user_id", ["platform-admin", "root"], ids=["break-glass", "superuser"])
def test_a_connection_of_the_deployments_own_session_ends_with_its_session(user_id, monkeypatch):
    """The deployment's own account is asked of no provider, but its session ends when its token
    does, and so does a connection signed in with it."""
    identity = _own_sign_in(user_id)
    began = standing.Standing()
    began.presented(identity)
    assert began.holds()
    assert identity.credential_ends is not None
    monkeypatch.setattr(time, "time", lambda: float(identity.credential_ends))
    with pytest.raises(standing.SignInExpired):
        began.holds()


@pytest.mark.parametrize(
    "superuser", [None, {"username": "admin", "password": "other"}], ids=["removed", "renamed"]
)
def test_a_connection_of_a_superuser_no_longer_configured_ends(superuser, monkeypatch):
    """A session of the configured superuser holds while that account is the configured one:
    removed or renamed in the configuration, its connection ends, and no provider is asked."""
    provider = _AccountGone()
    monkeypatch.setattr(
        "provisa.auth.wiring.build_auth_provider",
        lambda auth_config, admin_pool=None: provider,  # noqa: ARG005  # the builder's
    )
    state = SimpleNamespace(
        admin_db=None, auth_config={"provider": "basic", "superuser": superuser}
    )
    with pytest.raises(standing.SignInEnded):
        asyncio.run(standing._identity_now(state, _own_sign_in("root")))
    assert provider.asked == 0


@pytest.mark.parametrize("user_id", ["platform-admin", "root"], ids=["break-glass", "superuser"])
def test_a_provider_token_named_and_claimed_as_the_deployments_own_is_asked_again(
    user_id, monkeypatch
):
    """An identity provider's token for a subject of the deployment's own account's name, carrying
    a claim named superuser, is the provider's: the directory its groups came of is asked again."""
    provider = _AccountGone()
    provider.rereads = False
    monkeypatch.setattr(
        "provisa.auth.wiring.build_auth_provider",
        lambda auth_config, admin_pool=None: provider,  # noqa: ARG005  # the builder's
    )
    state = SimpleNamespace(
        admin_db=None,
        auth_config={"provider": "oidc", "superuser": _SUPERUSER, "directory": {"kind": "ldap"}},
    )
    token = AuthIdentity(
        user_id=user_id,
        email=None,
        display_name=None,
        roles=[],
        raw_claims={"sub": user_id, "superuser": True},
        credential="idp",
        credential_ends=10**10,
    )
    token.before_directory = AuthIdentity(
        user_id=user_id, email=None, display_name=None, roles=[], raw_claims=dict(token.raw_claims)
    )
    with pytest.raises(standing.SignInEnded):
        asyncio.run(standing._identity_now(state, token))
    assert provider.asked == 1


@pytest.mark.parametrize("user_id", ["platform-admin", "root"], ids=["break-glass", "superuser"])
def test_a_provider_account_named_as_the_deployments_own_is_asked_again(user_id, monkeypatch):
    """A provider may hold an account of the same name: signed in by the provider, it is the
    provider's, and asked again."""
    provider = _AccountGone()
    state = _asked_of(monkeypatch, provider)
    identity = AuthIdentity(user_id=user_id, email=None, display_name=None, roles=[])
    with pytest.raises(standing.SignInEnded):
        asyncio.run(standing._identity_now(state, identity))
    assert provider.asked == 1


def test_an_account_whose_attributes_name_superuser_is_asked_again(monkeypatch):
    """A claim named superuser makes no account the deployment's own."""
    provider = _AccountGone()
    state = _asked_of(monkeypatch, provider)
    identity = AuthIdentity(
        user_id=WHO, email=None, display_name=None, roles=[], raw_claims={"superuser": "yes"}
    )
    with pytest.raises(standing.SignInEnded):
        asyncio.run(standing._identity_now(state, identity))
    assert provider.asked == 1


def test_a_multi_tenant_session_is_held_to_the_org_it_opened(plane, monkeypatch):
    """Roles are held org by org: one taken away where the session is, though it is still held in
    the deployment's own org, is lost."""
    plane.state.multitenancy = True
    plane.another_org()
    plane.grant("steward")
    plane.grant("analyst", "steward", org=OTHER)

    async def _serving(*_args) -> None:
        return None

    monkeypatch.setattr("provisa.api.app.ensure_serving_runtime", _serving)
    connection = Bolt()
    plane.write("UPDATE public.local_users SET display_name = 'Grace H.'")
    plane.watched()
    sign_in = connection.session._sign_in
    with monkeypatch.context() as unopened:
        unopened.setattr(held_assignments, "sign_in", _never)
        assert asyncio.run(connection.session._admitted())  # no org opened: no role is read
    assert (sign_in.roles_unread, sign_in.roles) == (True, [])

    async def _open() -> None:
        await connection.session._ensure_org(OTHER)
        await connection.session._read_org_roles(plane.state)

    asyncio.run(_open())
    assert connection.acts_as == "analyst+steward"
    plane.revoke("steward", org=OTHER)
    plane.watched()
    assert connection.asks() == "served"
    assert connection.acts_as == "analyst"
    assert sign_in.lost == {"steward"}
    connection.session.handle_logoff()
    assert (connection.session._sign_in.standing, connection.session._sign_in.lost) == (
        None,
        frozenset(),
    )


# --- an account an outside directory holds (REQ-2404, REQ-812) ----------------------------------

FIREBASE_TOKEN = "a-firebase-id-token"


class _Directory(AuthProvider):
    """An outside directory, LDAP's or Firebase's, holding the person's account. Nothing written
    there moves a stamp of the control plane."""

    rereads = True

    def __init__(self, name: str, tokens: PersonalAccessTokenStore) -> None:
        self.provider_name = name
        self.pat_store = tokens
        tokens.owners = self
        self.disabled = self.down = False
        self.asked = 0

    @staticmethod
    def _account() -> AuthIdentity:
        return AuthIdentity(
            user_id=WHO,
            email=f"{WHO}@wire.test",
            display_name=None,
            roles=[],
            raw_claims={"username": WHO},
        )

    async def validate_token(self, token: str) -> AuthIdentity:
        import base64

        password = base64.b64encode(f"{WHO}:{PASSWORD}".encode()).decode()
        if token != (FIREBASE_TOKEN if self.provider_name == "firebase" else password):
            raise ValueError("Invalid credentials")
        return self._account()

    @property
    def token_validators(self) -> dict:
        """A password, or a bearer token: a personal access token or the directory's own."""
        return {"basic": self.validate_credential, "bearer": self.validate_credential}

    async def owner_now(self, user_id: str) -> AuthIdentity:
        assert user_id == WHO
        return await self.reread(self._account())

    async def reread(self, identity: AuthIdentity) -> AuthIdentity:
        from provisa.auth.models import DirectoryUnreachable

        assert identity.user_id == WHO
        self.asked += 1
        if self.down:
            raise DirectoryUnreachable(self.provider_name)
        if self.disabled:
            raise ValueError(f"{WHO} is disabled")
        return self._account()


@pytest.fixture(params=["ldap", "firebase"])
def provider(request) -> str:
    return request.param


@pytest.fixture
def directory(provider, plane, monkeypatch):
    directory = _Directory(provider, PersonalAccessTokenStore(plane.state.admin_db))
    plane.state.auth_config["provider"] = provider
    monkeypatch.setattr("provisa.auth.wiring.build_auth_provider", lambda *_a, **_k: directory)
    return directory


@pytest.fixture
def clock(monkeypatch):
    """The monotonic clock a standing reads, moved by the test. It starts at a whole second, so
    every step a test takes moves it by exactly that step: from the process's own clock, a start
    just below a power of two (1020.584212498, run 50814559108) took 5 s to 5 s less one ulp."""
    now = [1000.0]
    monkeypatch.setattr(standing, "time", SimpleNamespace(time=time.time, monotonic=lambda: now[0]))
    return now


def _signed_in_to(directory: _Directory, connect):
    return connect(FIREBASE_TOKEN) if directory.provider_name == "firebase" else connect()


def test_an_outside_directory_is_asked_again_within_five_seconds(plane, connect, directory, clock):
    plane.grant("analyst")
    connection = _signed_in_to(directory, connect)
    directory.disabled = True
    clock[0] += 4.9
    assert connection.asks() == "served"
    assert directory.asked == 0
    clock[0] += 0.1
    assert connection.asks() == "ended"
    assert directory.asked == 1


def test_an_account_the_directory_still_holds_goes_on(plane, connect, directory, clock):
    plane.grant("analyst", "steward")
    connection = _signed_in_to(directory, connect)
    clock[0] += 5
    assert connection.asks() == "served"
    assert connection.asks() == "served"
    assert directory.asked == 1
    assert connection.acts_as == "analyst+steward"
    clock[0] += 5
    assert connection.asks() == "served"
    assert directory.asked == 2


def test_a_directory_that_cannot_be_asked_refuses_and_keeps_the_connection(
    plane, connect, directory, clock
):
    plane.grant("analyst")
    connection = _signed_in_to(directory, connect)
    clock[0] += 5
    directory.down = True
    assert connection.asks() == "refused"
    directory.down = False
    assert connection.asks() == "served"


@pytest.mark.parametrize("provider", ["firebase"])
def test_what_the_credential_said_outlasts_the_directorys_answer(
    plane, connect, provider, directory, clock
):
    """Asking the directory again reads the account, not the credential: a token an issuer signed
    is still one, and its access to the org can still be suspended."""
    plane.grant("analyst")
    connection = _signed_in_to(directory, connect)
    clock[0] += 5
    assert connection.asks() == "served"
    assert directory.asked == 1
    plane.write(
        "UPDATE public.user_org_memberships SET token_access_suspended_at = now() "
        f"WHERE user_id = '{WHO}'"
    )
    plane.watched()
    assert connection.asks() == "ended"


def test_a_token_of_an_outside_directorys_account_follows_its_owners(
    plane, connect, directory, clock
):
    """A personal access token reads no more than its owner (REQ-1263): the directory that holds the
    owner's account is asked when the token signs in, and again as for the owner's own sign-in."""
    plane.grant("analyst")
    connection = connect(plane.token("analyst"))
    assert directory.asked == 1
    clock[0] += 4.9
    assert connection.asks() == "served"
    assert directory.asked == 1
    clock[0] += 0.1
    assert connection.asks() == "served"
    assert directory.asked == 2
    clock[0] += 5
    directory.down = True
    assert connection.asks() == "refused"
    directory.down = False
    directory.disabled = True
    assert connection.asks() == "ended"


def test_an_outside_directory_is_asked_again_where_there_is_no_control_plane(clock):
    began = standing.begin(SimpleNamespace(admin_db=None, auth_config={"provider": "ldap"}))
    began.presented(_Directory._account())
    clock[0] += 4.9
    assert began.holds()
    clock[0] += 0.1
    assert not began.holds()
