# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8b51d7-a2c4-4f09-9d6e-c71b08f4e2a5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a route decides by prod's roles and assignments (REQ-1539) it reads and writes in the
organization's own store, not in the environment serving the request; and a token issued for
another environment than prod acts on no account (REQ-1503).

The deployment is ``test_environment_rights_by_environment``'s: Lee is an analyst in prod and an
administrator in dev, Boss the reverse.
"""

# Requirements: REQ-1503, REQ-1539, REQ-2087, REQ-1304, REQ-1307

from __future__ import annotations

import pytest
from sqlalchemy import select

from provisa.api.org_runtime import runtime_key
from provisa.core.schema_admin import local_users, user_org_memberships
from provisa.core.schema_org import roles as roles_table
from provisa.core.schema_org import user_role_assignments
from provisa.security.inheritance import flatten_role_dicts
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    _PASSWORD,
    ORG,
    _code,
    deployment,
)
from tests.unit.test_org_wide_changes_by_prod import _ask

_RULES = {"rules": [{"name": "r", "pattern": "x-\\d+"}]}


async def _org_rules(store) -> object:
    from provisa.api.admin.redaction_router import redaction
    from provisa.core.org_settings import read_org_overrides

    return (await read_org_overrides(store)).get(redaction.ORG_BLOCK)


@pytest.fixture
def rules_loaded(monkeypatch):
    """Loading the saved rules builds every environment's runtime, which this deployment cannot;
    where the rules are stored is what is asked here."""
    from provisa.api.admin import redaction_router

    async def _loaded(_org_id: str, *, every_environment: bool = False) -> None:
        return None

    monkeypatch.setattr(redaction_router, "refresh_org", _loaded)


@pytest.mark.parametrize("served", [None, "dev"])
async def test_the_orgs_redaction_rules_are_saved_where_they_are_loaded_from(
    deployment,  # noqa: F811
    rules_loaded,
    served,
):
    """Boss administers prod. The org's rules are loaded from prod's store
    (``redaction_load.refresh_org``), so a save Boss's prod rights admit lands there, whichever
    environment serves it, and dev's store is unchanged."""
    dev_before = await _org_rules(deployment.stores["dev"])
    answer = await _ask(
        "boss", "PUT", "/admin/redaction", app=deployment.app, served=served, json=_RULES
    )
    assert answer.status_code == 200, answer.text
    assert await _org_rules(deployment.stores["prod"]) == {
        "rules": [{"name": "r", "pattern": "x-\\d+", "reference": None}]
    }
    assert await _org_rules(deployment.stores["dev"]) == dev_before


async def test_the_config_exported_on_prods_rights_is_prods(deployment, monkeypatch):  # noqa: F811
    """Boss administers prod and is an analyst in dev. The export before an org's deletion is
    admitted by prod's rights, so what it exports is prod's model, never the model of the
    environment serving the request."""
    from provisa.api.admin import config_export
    from provisa.core.request_context import active_env

    async def _exported(sections=None) -> str:
        return active_env()

    monkeypatch.setattr(config_export, "build_live_config_yaml", _exported)
    answer = await _ask(
        "boss", "GET", f"/admin/orgs/{ORG}/config-export", app=deployment.app, served="dev"
    )
    assert answer.status_code == 200, answer.text
    assert answer.text == "prod"


async def test_a_token_issued_for_dev_does_not_delete_its_owners_account(
    deployment,  # noqa: F811
    monkeypatch,
):
    """Removing one's own account leaves every org and ends the account, as setting one's own
    password and leaving the org do; a token issued for dev reaches none of them."""
    from provisa.api.admin import orgs_router

    async def _prods(_org_id: str):
        return deployment.stores["prod"]

    # The org's model and record stores, which this deployment keeps in prod's schema.
    monkeypatch.setattr(orgs_router, "_org_model_db", _prods)
    monkeypatch.setattr(orgs_router, "_org_record_db", _prods)
    token = await deployment.token("lee", "dev", "org_admin")
    answer = await _ask(
        "lee", "DELETE", "/auth/account?confirm=lee", app=deployment.app, token=token
    )
    assert (answer.status_code, _code(answer)) == (403, "orgs.token_addresses_another"), answer.text
    async with deployment.platform.acquire() as conn:
        kept = (
            await conn.execute_core(select(local_users.c.id).where(local_users.c.id == "lee"))
        ).fetchall()
    assert kept == [("lee",)]


#: ``people`` manages people and holds no other right of an administrator, in both environments;
#: ``steward`` is an administrator's role in dev's definition alone.
_DEFINED = {
    "people": {
        "prod": ["user_management", "usage", "environment_switch"],
        "dev": ["user_management", "usage", "environment_switch"],
    },
    "steward": {
        "prod": ["usage", "environment_switch"],
        "dev": ["usage", "environment_switch", "user_management", "org_settings"],
    },
}


@pytest.fixture
async def pat_manages_people(deployment):  # noqa: F811
    """Pat holds ``people`` in prod and in dev."""
    import bcrypt
    from sqlalchemy import insert

    from provisa.api.app import state

    password = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt(4)).decode()
    async with deployment.platform.acquire() as conn:
        await conn.execute_core(
            insert(local_users).values(id="pat", username="pat", password_hash=password)
        )
        await conn.execute_core(insert(user_org_memberships).values(user_id="pat", org_id=ORG))
    for env in ("prod", "dev"):
        async with deployment.stores[env].acquire() as conn:
            for role_id, defined in _DEFINED.items():
                await conn.execute_core(
                    insert(roles_table).values(
                        id=role_id, description="t", capabilities=defined[env], domain_access=["*"]
                    )
                )
            await conn.execute_core(
                insert(user_role_assignments).values(user_id="pat", role_id="people", domain_id="*")
            )
            rows = (await conn.execute_core(select(roles_table))).fetchall()
        state.org_registry._runtimes[runtime_key(ORG, env)].roles = {
            r["id"]: r for r in flatten_role_dicts([dict(r._mapping) for r in rows])
        }
    return deployment


@pytest.mark.parametrize("served", [None, "dev"])
async def test_an_accounts_roles_are_granted_as_every_environment_defines_them(
    pat_manages_people, served
):
    """An account's roles are a claims source the sign-in reads in every environment, so a role
    on it is granted as each environment defines it. Pat manages people and is no administrator:
    ``steward`` carries user_management and org_settings in dev, so Pat gives no account it,
    whichever environment serves the request."""
    answer = await _ask(
        "pat",
        "POST",
        "/admin/users/",
        app=pat_manages_people.app,
        served=served,
        json={"username": "zoe", "password": "p", "roles": ["steward"]},
    )
    assert answer.status_code == 403, answer.text
    async with pat_manages_people.platform.acquire() as conn:
        made = (
            await conn.execute_core(select(local_users.c.id).where(local_users.c.username == "zoe"))
        ).fetchall()
    assert made == []


#: The account's own acts, and the platform's acts on the organization, beside those
#: ``test_org_wide_changes_by_prod`` asks: what each sends.
_ACCOUNT_AND_PLATFORM_ACTS: dict[str, tuple[str, str, dict | None]] = {
    "put_my_secret": ("PUT", f"/admin/orgs/{ORG}/my-secrets/MINE", {"value": "v"}),
    "delete_my_secret": ("DELETE", f"/admin/orgs/{ORG}/my-secrets/MINE", None),
    "update_profile": ("PATCH", "/auth/profile", {"given_name": "Lee"}),
    "rename_org": ("PUT", f"/admin/orgs/{ORG}", {"name": "elm"}),
    "set_org_tier": ("PUT", f"/admin/orgs/{ORG}/tier", {"tier": None}),
}


async def _lees_account_and_the_org(deployment) -> dict[str, object]:  # noqa: F811
    """What an act in ``_ACCOUNT_AND_PLATFORM_ACTS`` writes: Lee's own vault and profile, and the
    org's name and tier."""
    from provisa.core import secrets_store
    from provisa.core.schema_admin import orgs, user_profiles

    vault = await secrets_store.listing(deployment.platform, ORG, owner_id="lee")
    async with deployment.platform.acquire() as conn:
        profile = (
            await conn.execute_core(
                select(user_profiles.c.given_name).where(user_profiles.c.user_id == "lee")
            )
        ).fetchall()
        org = (
            await conn.execute_core(select(orgs.c.name, orgs.c.tier).where(orgs.c.id == ORG))
        ).fetchall()
    return {"vault": sorted(s.name for s in vault), "profile": profile, "org": org}


@pytest.mark.parametrize("act", _ACCOUNT_AND_PLATFORM_ACTS)
async def test_a_token_issued_for_dev_acts_on_no_account_and_not_on_the_org(
    deployment,  # noqa: F811
    act,
):
    """A person's own secrets and profile are the account's, and an org's name and tier the
    platform's act on the organization: a token issued for dev reaches none of them, and is told
    why before any other check."""
    # Lee holds a secret of their own, stored over a session, for the deletion to address.
    answer = await _ask(
        "lee", "PUT", f"/admin/orgs/{ORG}/my-secrets/MINE", app=deployment.app, json={"value": "v"}
    )
    assert answer.status_code == 200, answer.text
    before = await _lees_account_and_the_org(deployment)
    assert before["vault"] == ["MINE"]
    token = await deployment.token("lee", "dev", "org_admin")
    method, path, body = _ACCOUNT_AND_PLATFORM_ACTS[act]
    answer = await _ask("lee", method, path, app=deployment.app, token=token, json=body)
    assert (answer.status_code, _code(answer)) == (403, "orgs.token_addresses_another"), answer.text
    assert await _lees_account_and_the_org(deployment) == before


async def test_the_users_page_reads_accounts_on_the_serving_environments_rights(
    deployment,  # noqa: F811
):
    """Lee manages people in dev alone. The Users page lists the accounts to reach each one's
    assignments in the environment serving it, so with a token issued for dev, which acts as the
    administrator Lee is there, Lee reads the list and one account; served by prod, where Lee is
    an analyst, neither."""
    token = await deployment.token("lee", "dev", "org_admin")
    for path in ("/admin/users/", "/admin/users/ada"):
        answer = await _ask("lee", "GET", path, app=deployment.app, token=token)
        assert answer.status_code == 200, (path, answer.text)
        answer = await _ask("lee", "GET", path, app=deployment.app)
        assert answer.status_code == 403, (path, answer.text)


@pytest.mark.parametrize(
    ("held", "rewritten"),
    [([], ["steward"]), (["steward"], [])],
    ids=["given", "taken"],
)
@pytest.mark.parametrize("served", [None, "dev"])
async def test_an_accounts_roles_are_rewritten_as_every_environment_defines_them(
    pat_manages_people,
    served,
    held,
    rewritten,
):
    """Rewriting an account's roles gives the roles it adds and takes the roles it drops, each
    as every environment defines it: Pat neither gives ``steward`` nor takes it away."""
    from sqlalchemy import insert

    async with pat_manages_people.platform.acquire() as conn:
        await conn.execute_core(
            insert(local_users).values(id="zoe", username="zoe", password_hash="x", roles=held)
        )
        await conn.execute_core(insert(user_org_memberships).values(user_id="zoe", org_id=ORG))
    answer = await _ask(
        "pat",
        "PUT",
        "/admin/users/zoe",
        app=pat_manages_people.app,
        served=served,
        json={"roles": rewritten},
    )
    assert answer.status_code == 403, answer.text
    async with pat_manages_people.platform.acquire() as conn:
        kept = (
            await conn.execute_core(select(local_users.c.roles).where(local_users.c.id == "zoe"))
        ).fetchall()
    assert kept == [(held,)]
