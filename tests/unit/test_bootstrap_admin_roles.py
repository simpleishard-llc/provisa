# Copyright (c) 2026 Kenneth Stott
# Canary: 1e7f4b90-a253-4d68-8c1b-f36d9a0e5c72
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A single-tenant deployment's bootstrap administrator holds platform_admin too (REQ-1913).

Deployment settings are the platform administrator's in every deployment. A single-tenant install
used to seat its one administrator as org_admin only — through a default assignment that applies
to every user with no roles of their own — so that rule would have left a default install with
nobody able to edit deployment settings. The administrator setup CREATES is now recorded with
both roles; a user added later is not."""

# Requirements: REQ-1913, REQ-1297, REQ-124, REQ-1105

from __future__ import annotations

import types

import pytest

from provisa.api.errors import ApiError

pytestmark = pytest.mark.usefixtures("no_other_workers")


class _Result:
    def __init__(self, scalar=None, row=None):
        self._scalar, self._row = scalar, row

    def scalar(self):
        return self._scalar

    def fetchone(self):
        return self._row


class _Pool:
    """Stands in for the platform control plane: an empty local_users table that records the
    account setup creates."""

    def __init__(self, existing_users: int = 0):
        self.existing_users = existing_users
        self.created: list[dict] = []

    def acquire(self):
        pool = self

        class _Conn:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def execute_core(self, stmt):
                if stmt.is_insert:
                    pool.created.append(stmt.compile().params)
                    return _Result()
                return _Result(scalar=pool.existing_users, row=None)

            async def upsert(self, _table, values, **_kw):
                pool.created.append(values)

        return _Conn()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """The setup module with its config I/O recorded and the seating door observed."""
    import provisa.api.setup_router as mod

    seated: list[str] = []
    written: dict = {}

    async def _seat(user_id: str) -> None:
        seated.append(user_id)

    async def _noop(*_a, **_kw):
        return None

    monkeypatch.setattr("provisa.api.auth_router._seat_claimant_in_root", _seat)
    monkeypatch.setattr(mod, "write_verifier", _noop)
    monkeypatch.setattr("provisa.api.admin._config_io.config_path", lambda: tmp_path / "p.yaml")
    monkeypatch.setattr("provisa.api.admin._config_io.read_config_for_setup", lambda: {})
    # A first-run install: no auth section yet, and no PROVISA_IDP naming one, so setup is needed.
    monkeypatch.setattr("provisa.api.admin._config_io.read_config", lambda: {})
    monkeypatch.setattr(mod, "_is_demo", lambda: False)
    monkeypatch.delenv("PROVISA_IDP", raising=False)
    monkeypatch.setattr(
        "provisa.api.admin._config_io.write_config", lambda _p, cfg: written.update(cfg)
    )
    monkeypatch.setattr("provisa.api.app._load_and_build", _noop)
    monkeypatch.delenv("PROVISA_MULTITENANCY", raising=False)
    monkeypatch.delenv("PROVISA_SUPERUSER_USERNAME", raising=False)
    monkeypatch.delenv("PROVISA_MCP_BRIDGE_COMMAND", raising=False)  # off the desktop tier
    return types.SimpleNamespace(mod=mod, seated=seated, written=written)


# --- the environment-configured basic install ----------------------------------------------------


async def test_the_seeded_admin_of_a_single_tenant_install_is_seated_with_both_roles(setup):
    pool = _Pool()
    await setup.mod._auto_configure_idp("basic", pool)
    assert len(pool.created) == 1 and pool.created[0]["username"] == "admin"
    assert setup.seated == [pool.created[0]["id"]]
    # Everyone else still gets the org's default role only.
    assert setup.written["auth"]["default_assignments"] == [
        {"role_id": "org_admin", "domain_id": "*"}
    ]


async def test_a_multitenant_install_seats_nobody_and_gives_no_default_role(setup, monkeypatch):
    monkeypatch.setenv("PROVISA_MULTITENANCY", "1")
    pool = _Pool()
    await setup.mod._auto_configure_idp("basic", pool)
    assert len(pool.created) == 1
    assert setup.seated == []
    # No member of any of its organizations is an administrator by default.
    assert setup.written["auth"]["default_assignments"] == []


async def test_nobody_is_seated_when_accounts_already_exist(setup):
    pool = _Pool(existing_users=3)
    await setup.mod._auto_configure_idp("basic", pool)
    assert pool.created == [] and setup.seated == []


# --- the setup wizard ----------------------------------------------------------------------------


@pytest.fixture
def wizard(setup, monkeypatch):
    pool = _Pool()
    monkeypatch.setattr(
        "provisa.api.app.state",
        types.SimpleNamespace(admin_db=pool, auth_config=None),
        raising=False,
    )
    return types.SimpleNamespace(pool=pool, **vars(setup))


async def test_the_wizards_administrator_is_seated_with_both_roles_in_single_mode(wizard):
    body = wizard.mod.SetupRequest(
        provider="basic", mode="single", admin_username="root", admin_password="pw"
    )
    assert (await wizard.mod.run_setup(body))["success"] is True
    assert len(wizard.pool.created) == 1
    assert wizard.seated == [wizard.pool.created[0]["id"]]
    assert wizard.written["auth"]["default_assignments"] == [
        {"role_id": "org_admin", "domain_id": "*"}
    ]
    assert "multitenancy" not in wizard.written
    assert "bootstrap_superadmin" not in wizard.written["auth"]


async def test_the_wizard_in_multi_mode_makes_a_deployment_of_several_organizations(wizard):
    """It seats nobody and gives no default role: its administrator claims the platform slot at
    first sign-in, and everyone else holds what an organization grants them."""
    body = wizard.mod.SetupRequest(
        provider="basic", mode="multi", admin_username="root", admin_password="pw"
    )
    await wizard.mod.run_setup(body)
    assert len(wizard.pool.created) == 1
    assert wizard.seated == []
    assert wizard.written["multitenancy"] is True
    assert wizard.written["auth"]["default_assignments"] == []
    assert wizard.written["auth"]["bootstrap_superadmin"] is True


async def test_a_single_mode_setup_over_a_multitenant_config_gives_no_default_role(
    wizard, monkeypatch
):
    monkeypatch.setattr(
        "provisa.api.admin._config_io.read_config_for_setup", lambda: {"multitenancy": True}
    )
    body = wizard.mod.SetupRequest(
        provider="basic", mode="single", admin_username="root", admin_password="pw"
    )
    await wizard.mod.run_setup(body)
    assert wizard.written["auth"]["default_assignments"] == []


# --- the local MCP principal (REQ-1105, FIRST-RUN SETUP NAMES THE LOCAL PRINCIPAL) ---------------


@pytest.fixture
def stored(monkeypatch):
    """The deployment settings setup stores, by key, as the settings registry would store them."""
    from provisa.core import settings_registry

    values: dict = {}

    def _store(_db, given: dict, *, updated_by: str) -> None:
        settings_registry.validate(given)
        values.update(given)
        values["_by"] = updated_by

    monkeypatch.setattr(settings_registry, "store", _store)
    return values


@pytest.fixture
def desktop(monkeypatch):
    """The desktop tier: the native launcher sets the stdio bridge, so the connector is always on."""
    monkeypatch.setenv("PROVISA_MCP_BRIDGE_COMMAND", "/home/me/.provisa/runtime/bin/python")


async def test_the_wizard_names_its_administrator_the_local_mcp_principal_on_desktop(
    wizard, stored, desktop
):
    body = wizard.mod.SetupRequest(
        provider="basic", mode="single", admin_username="root", admin_password="pw"
    )
    await wizard.mod.run_setup(body)
    admin_id = wizard.pool.created[0]["id"]
    assert stored["mcp.principal"] == admin_id
    assert stored["_by"] == admin_id


async def test_the_seeded_admin_is_named_the_local_mcp_principal_on_desktop(setup, stored, desktop):
    pool = _Pool()
    await setup.mod._auto_configure_idp("basic", pool)
    assert stored["mcp.principal"] == pool.created[0]["id"]


async def test_no_local_mcp_principal_is_named_off_the_desktop_tier(wizard, stored, monkeypatch):
    monkeypatch.delenv("PROVISA_MCP_BRIDGE_COMMAND", raising=False)
    body = wizard.mod.SetupRequest(
        provider="basic", mode="single", admin_username="root", admin_password="pw"
    )
    await wizard.mod.run_setup(body)
    assert "mcp.principal" not in stored


async def test_no_local_mcp_principal_is_named_when_setup_creates_no_administrator(
    setup, stored, desktop
):
    await setup.mod._auto_configure_idp("basic", _Pool(existing_users=3))
    assert "mcp.principal" not in stored


# --- what the two roles mean at the deployment-settings gate -------------------------------------

# The seeded role capabilities of a SINGLE-TENANT deployment (schema.sql, then
# apply_tenancy_role_grants: org_admin is granted platform_settings, never cross_org).
SINGLE_TENANT_ROLES = {
    "platform_admin": {
        "capabilities": ["platform_settings", "cross_org"],
        "domain_access": ["*"],
    },
    "org_admin": {
        "capabilities": ["platform_settings", "org_settings", "observability"],
        "domain_access": ["*"],
    },
}


def _gate(roles_held: list[str], monkeypatch) -> None:
    import provisa.api.app as app_mod
    from provisa.api.admin._platform_guard import require_deployment_settings

    # The deployment check reads platform rights from the deployment org's definitions (REQ-1337).
    monkeypatch.setattr(
        app_mod,
        "state",
        types.SimpleNamespace(
            roles=SINGLE_TENANT_ROLES, platform_roles=SINGLE_TENANT_ROLES, multitenancy=False
        ),
    )
    identity = types.SimpleNamespace(user_id="u1", roles=roles_held, acting_roles=roles_held)
    request = types.SimpleNamespace(state=types.SimpleNamespace(identity=identity))
    require_deployment_settings(request)  # pyright: ignore[reportArgumentType]


def test_the_bootstrap_administrator_edits_deployment_settings(monkeypatch):
    _gate(["platform_admin", "org_admin"], monkeypatch)


def test_an_org_administrator_added_later_does_not(monkeypatch):
    with pytest.raises(ApiError) as err:
        _gate(["org_admin"], monkeypatch)
    assert (err.value.status_code, err.value.code) == (403, "platform.control_plane_role_required")
