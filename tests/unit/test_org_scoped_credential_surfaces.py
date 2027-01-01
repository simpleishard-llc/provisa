# Copyright (c) 2026 Kenneth Stott
# Canary: 1b2e2bc2-2766-43e0-801a-2d3573297323
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1235: on every wire surface, an org-scoped credential opens its own org and no other.

The owner here belongs to both acme and beta, and presents a credential issued for acme. Each
surface is asked for beta the way its clients name an org. The resolver's own rule is covered
in test_org_resolve.py; these check that each surface hands it the credential's org and the
requested org as two separate facts.
"""

from __future__ import annotations

import pytest

from provisa.api.org_resolve import OrgResolutionError
from provisa.auth.held_assignments import SignIn
from provisa.auth.models import AuthIdentity


class _Row:
    def __init__(self, org_id: str) -> None:
        self._mapping = {"org_id": org_id}


class _Result:
    def __init__(self, org_ids: list[str]) -> None:
        self._org_ids = org_ids

    def fetchall(self):
        return [_Row(o) for o in self._org_ids]

    def fetchone(self):
        # The membership's environment pin (REQ-1596): none, so the session is served prod.
        return (None,)


class _Conn:
    def __init__(self, org_ids: list[str]) -> None:
        self._org_ids = org_ids

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def execute_core(self, _stmt):
        return _Result(self._org_ids)


class _AdminDb:
    def acquire(self):
        return _Conn(["acme", "beta"])


class _State:
    multitenancy = True
    org_id = "root"
    admin_db = _AdminDb()
    # The cross-org right is judged from what the principal holds (REQ-802): here, its claims.
    auth_config: dict = {"default_role": "analyst", "assignments_source": "claims"}
    roles: dict = {}
    platform_roles: dict = {}


def _identity() -> AuthIdentity:
    return AuthIdentity(
        user_id="u1",
        email=None,
        display_name=None,
        roles=[],
        raw_claims={"pat": True},
        active_org_id="acme",
    )


@pytest.fixture(autouse=True)
def _no_runtime_build(monkeypatch):
    """Building an org's runtime is an integration concern; these tests stop at the decision."""

    async def _noop(_org_id, _env=None):
        return None

    monkeypatch.setattr("provisa.api.app.ensure_org_runtime", _noop, raising=False)


class TestPgwire:
    async def test_the_credentials_org_is_bound(self):
        from provisa.pgwire.server import _resolve_and_build_org

        assert await _resolve_and_build_org(_State(), _identity(), None) == ("acme", "prod")

    async def test_another_org_named_by_sni_is_refused(self):
        from provisa.pgwire.server import _resolve_and_build_org

        with pytest.raises(OrgResolutionError, match="scoped to org 'acme'"):
            await _resolve_and_build_org(_State(), _identity(), "beta")


class TestFlight:
    async def test_the_credentials_org_is_bound(self):
        from provisa.api.flight.server import _resolve_identity_org

        assert await _resolve_identity_org(_State(), _identity(), {}) == "acme"

    async def test_another_org_named_by_the_ticket_is_refused(self):
        from provisa.api.flight.server import _resolve_identity_org

        with pytest.raises(OrgResolutionError, match="scoped to org 'acme'"):
            await _resolve_identity_org(_State(), _identity(), {"org": "beta"})


class TestGrpc:
    async def test_the_credentials_org_is_bound(self):
        from provisa.grpc.auth import principal_org

        assert await principal_org(_State(), _identity(), None) == "acme"

    async def test_another_org_named_by_metadata_is_refused(self):
        from provisa.grpc.auth import principal_org

        with pytest.raises(OrgResolutionError, match="scoped to org 'acme'"):
            await principal_org(_State(), _identity(), "beta")


class TestMcp:
    async def test_the_credentials_org_is_bound(self):
        from provisa.api.mcp.server import _org_for_identity

        assert await _org_for_identity(_identity(), _State()) == "acme"


class TestBolt:
    def _session(self, monkeypatch, requested: str | None):
        from provisa.bolt.session import BoltSession

        monkeypatch.setattr("provisa.api.app.state", _State(), raising=False)
        session = BoltSession(None, (5, 4))  # type: ignore[arg-type]
        session._sign_in.org_resolved = False
        session._sign_in.org_id = None
        session._sign_in.user_id = "u1"
        session._sign_in.roles = []
        # A signed-in session holds the identity its credential resolved to.
        session._sign_in.identity = _identity()
        session._sign_in.credential_org = "acme"
        monkeypatch.setattr(session, "_requested_org", lambda: requested)
        return session

    async def test_the_credentials_org_is_bound(self, monkeypatch):
        session = self._session(monkeypatch, None)
        await session._ensure_org()
        assert session._sign_in.org_id == "acme"

    async def test_another_org_named_by_sni_is_refused(self, monkeypatch):
        session = self._session(monkeypatch, "beta")
        with pytest.raises(OrgResolutionError, match="scoped to org 'acme'"):
            await session._ensure_org()

    async def test_signing_in_records_the_credentials_org(self, monkeypatch):
        from provisa.bolt.session import BoltSession

        class _AppState:
            org_id = "root"
            auth_config = {"provider": "basic"}
            auth_middleware_active = True
            contexts = {"analyst": object()}
            admin_db = None

        monkeypatch.setattr("provisa.api.app.state", _AppState(), raising=False)

        async def _authenticated(_state, _scheme, _principal, _credentials):
            return _identity()

        session = BoltSession(None, (5, 4))  # type: ignore[arg-type]
        session._sign_in.credential_org = None
        monkeypatch.setattr(BoltSession, "_authenticate", staticmethod(_authenticated))

        async def _holds(_state, _identity, _org_id=None):
            return SignIn("analyst", ["analyst"], None, ("analyst",))

        monkeypatch.setattr(BoltSession, "_holds", staticmethod(_holds))
        assert await session._resolve_user("bearer", "", "token") == ("u1", ["analyst"])
        assert session._sign_in.credential_org == "acme"


# --- a person's own token, no org named ----------------------------------------------------------


def _person() -> AuthIdentity:
    return AuthIdentity(user_id="u1", email=None, display_name=None, roles=[], raw_claims={})


class _OneOrgAdminDb:
    def acquire(self):
        return _Conn(["acme"])


class _OneOrgState(_State):
    admin_db = _OneOrgAdminDb()


class TestAnUnnamedOrgIsRefused:
    """Multi-tenant: belonging to one org does not name it, and the refusal says what to send."""

    async def test_pgwire(self):
        from provisa.pgwire.server import _resolve_and_build_org

        with pytest.raises(OrgResolutionError, match="org's own hostname"):
            await _resolve_and_build_org(_OneOrgState(), _person(), None)

    async def test_flight(self):
        from provisa.api.flight.server import _resolve_identity_org

        with pytest.raises(OrgResolutionError, match='set "org" in the ticket'):
            await _resolve_identity_org(_OneOrgState(), _person(), {})

    async def test_grpc(self):
        from provisa.grpc.auth import principal_org

        with pytest.raises(OrgResolutionError, match="x-provisa-org"):
            await principal_org(_OneOrgState(), _person(), None)

    async def test_mcp(self):
        from provisa.api.mcp.server import _org_for_identity

        with pytest.raises(OrgResolutionError, match="X-Org-Provisa"):
            await _org_for_identity(_person(), _OneOrgState())

    async def test_bolt(self, monkeypatch):
        from provisa.bolt.session import BoltSession

        monkeypatch.setattr("provisa.api.app.state", _OneOrgState(), raising=False)
        session = BoltSession(None, (5, 4))  # type: ignore[arg-type]
        session._sign_in.org_resolved = False
        session._sign_in.org_id = None
        session._sign_in.user_id = "u1"
        session._sign_in.roles = []
        session._sign_in.identity = _person()
        session._sign_in.credential_org = None
        monkeypatch.setattr(session, "_requested_org", lambda: None)
        with pytest.raises(OrgResolutionError, match="org's own hostname"):
            await session._ensure_org()


class _PinOnlyConn:
    """The platform plane of a single-tenant deployment: the one read it answers is the member's
    environment pin in the deployment's org (REQ-1596), and the member holds none. Any other read
    -- an org looked up, a membership listed -- is a defect, and raises."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def execute_core(self, stmt):
        compiled = stmt.compile()
        columns = [column.name for column in stmt.selected_columns]
        if columns != ["env_name"] or compiled.params != {"user_id_1": "u1", "org_id_1": "root"}:
            raise AssertionError(f"a single-tenant deployment looked up org memberships: {stmt}")
        return _Result([])


class _PinOnlyDb:
    def acquire(self):
        return _PinOnlyConn()


class _SingleTenantState:
    """A single-tenant deployment. Its one org is the only org there is, so nothing names it, and
    every surface binds that one org (REQ-1266) -- a session bound to no org is served nothing. The
    member's environment pin is read there as on any deployment (REQ-1596), and nothing else."""

    multitenancy = False
    org_id = "root"
    roles: dict = {}
    platform_roles: dict = {}
    admin_db = _PinOnlyDb()


class TestSingleTenantNeverReferencesAnOrg:
    async def test_pgwire(self):
        from provisa.pgwire.server import _resolve_and_build_org

        assert await _resolve_and_build_org(_SingleTenantState(), _person(), None) == (
            "root",
            "prod",
        )

    async def test_flight(self):
        from provisa.api.flight.server import _resolve_identity_org

        assert await _resolve_identity_org(_SingleTenantState(), _person(), {}) == "root"

    async def test_grpc(self):
        from provisa.core.request_context import current_org, reset_serving
        from provisa.grpc.server import ProvisaServicer

        servicer = ProvisaServicer(_SingleTenantState(), None)
        token = await servicer._bind_org({})
        try:
            assert current_org.get() == "root"
        finally:
            reset_serving(token)

    async def test_mcp(self):
        from provisa.api.mcp.server import _org_for_identity

        assert await _org_for_identity(_person(), _SingleTenantState()) == "root"

    async def test_bolt(self, monkeypatch):
        from provisa.bolt.session import BoltSession

        monkeypatch.setattr("provisa.api.app.state", _SingleTenantState(), raising=False)
        session = BoltSession(None, (5, 4))  # type: ignore[arg-type]
        session._sign_in.org_resolved = False
        session._sign_in.org_id = None
        session._sign_in.user_id = "u1"
        session._sign_in.roles = []
        session._sign_in.identity = _person()
        session._sign_in.credential_org = None
        monkeypatch.setattr(session, "_requested_org", lambda: None)
        await session._ensure_org()
        assert session._sign_in.org_id == "root"


# --- MCP names an org the way HTTP does --------------------------------------------------------


class TestMcpNamesAnOrg:
    async def test_a_person_names_the_org_with_the_header(self):
        from provisa.api.mcp.server import _org_for_identity

        assert await _org_for_identity(_person(), _OneOrgState(), requested_org="acme") == "acme"

    async def test_a_scoped_credential_naming_another_org_is_refused(self):
        from provisa.api.mcp.server import _org_for_identity

        with pytest.raises(OrgResolutionError, match="scoped to org 'acme'"):
            await _org_for_identity(_identity(), _State(), requested_org="beta")

    def test_the_header_names_the_org(self):
        from provisa.api.mcp.server import requested_org_from_scope

        scope = {"headers": [(b"host", b"localhost:8009"), (b"x-org-provisa", b"acme")]}
        assert requested_org_from_scope(scope) == "acme"

    def test_the_subdomain_names_the_org(self):
        from provisa.api.mcp.server import requested_org_from_scope

        assert requested_org_from_scope({"headers": [(b"host", b"acme.provisa.org")]}) == "acme"

    def test_nothing_named_is_none(self):
        from provisa.api.mcp.server import requested_org_from_scope

        assert requested_org_from_scope({"headers": [(b"host", b"localhost:8009")]}) is None

    def test_the_refusal_says_to_send_the_header(self):
        from provisa.api.mcp.server import _MCP_NAMES_AN_ORG

        assert "X-Org-Provisa" in _MCP_NAMES_AN_ORG


# --- pgwire: the database name also names the org ----------------------------------------------


class TestPgwireDatabaseNamesTheOrg:
    async def test_the_database_name_names_the_org(self):
        from provisa.pgwire.server import _resolve_and_build_org

        assert await _resolve_and_build_org(_OneOrgState(), _person(), None, "acme") == (
            "acme",
            "prod",
        )

    @pytest.mark.parametrize("database", [None, "", "provisa"])
    async def test_the_default_database_names_no_org(self, database):
        from provisa.pgwire.server import _resolve_and_build_org

        with pytest.raises(OrgResolutionError, match="-d <org>"):
            await _resolve_and_build_org(_OneOrgState(), _person(), None, database)

    async def test_hostname_and_database_naming_different_orgs_is_refused_by_name(self):
        from provisa.pgwire.server import _resolve_and_build_org

        with pytest.raises(OrgResolutionError, match="'acme'.*'beta'|'beta'.*'acme'"):
            await _resolve_and_build_org(_State(), _person(), "acme", "beta")

    async def test_hostname_and_database_naming_the_same_org_is_that_org(self):
        from provisa.pgwire.server import _resolve_and_build_org

        assert await _resolve_and_build_org(_State(), _person(), "acme", "acme") == ("acme", "prod")

    async def test_a_scoped_credential_refuses_a_database_naming_another_org(self):
        from provisa.pgwire.server import _resolve_and_build_org

        with pytest.raises(OrgResolutionError, match="scoped to org 'acme'"):
            await _resolve_and_build_org(_State(), _identity(), None, "beta")

    async def test_single_tenant_takes_no_org_from_the_hostname_or_the_database_name(self):
        """What database names it admits is tests/unit/pgwire/test_database_name.py's."""
        from provisa.pgwire.server import _resolve_and_build_org

        assert await _resolve_and_build_org(_SingleTenantState(), _person(), "x", "postgres") == (
            "root",
            "prod",
        )


# --- pgwire: the catalog shows the connected org as the database -------------------------------


class TestPgwireCatalogNamesTheOrg:
    """A BI tool lists the database it connected to. Under multi-tenancy that is the org."""

    def _served(self, multitenancy: bool, org: str | None):
        from types import SimpleNamespace

        from provisa.core.request_context import reset_current_org, set_current_org
        from provisa.pgwire.catalog_populate import served_database_name

        token = set_current_org(org) if org is not None else None
        try:
            return served_database_name(SimpleNamespace(multitenancy=multitenancy))
        finally:
            if token is not None:
                reset_current_org(token)

    def test_multi_tenant_shows_the_bound_org(self):
        assert self._served(True, "acme") == "acme"

    def test_single_tenant_shows_provisa(self):
        assert self._served(False, "acme") == "provisa"

    def test_current_database_answers_the_org(self):
        from types import SimpleNamespace

        from provisa.core.request_context import reset_current_org, set_current_org
        from provisa.pgwire.catalog import _handle_scalar

        token = set_current_org("acme")
        try:
            result = _handle_scalar(
                "select current_database()", "analyst", SimpleNamespace(multitenancy=True)
            )
        finally:
            reset_current_org(token)
        assert result.rows == [("acme",)]


@pytest.fixture(autouse=True)
def _declared_org_base_domain(monkeypatch):
    """REQ-1276: a host names an org only under the deployment's declared base domain."""
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.org")
