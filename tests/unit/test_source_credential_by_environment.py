# Copyright (c) 2026 Kenneth Stott
# Canary: 0b006a93-ac17-4d8c-a5ec-92d609218da3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A remote GraphQL source's credential entered as a value is kept in the org's vault, which every
environment shares, so keeping it asks what the vault's own page asks: org_settings in prod
(REQ-1539, REQ-1560), and no token issued for another environment (REQ-1503). A source that names
its credential by reference writes nothing there and asks for source_registration alone.

The deployment is ``test_environment_rights_by_environment``'s: Lee is an analyst in prod and an
administrator in dev, Boss the reverse. Reg registers sources in both. Sue holds one role in both,
which carries the org's rights in dev's definition alone.
"""

# Requirements: REQ-1503, REQ-1539, REQ-1560, REQ-2267

from __future__ import annotations

import bcrypt
import pytest
from sqlalchemy import insert, select

from provisa.api.admin import graphql_remote_router as router_mod
from provisa.api.org_runtime import runtime_key
from provisa.core import secrets_store
from provisa.core.schema_admin import local_users, user_org_memberships
from provisa.core.schema_org import roles as roles_table
from provisa.core.schema_org import sources, user_role_assignments
from provisa.graphql_remote import brands, mapper
from provisa.graphql_remote import discovered as _discovered  # noqa: F401 -- see ``org``
from provisa.security.inheritance import flatten_role_dicts
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    _PASSWORD,
    ORG,
    _code,
    deployment,
)
from tests.unit.test_org_wide_changes_by_prod import _ask

_PATH = "/admin/sources/graphql-remote"
_NAME = "SOURCE_ORDERS_CREDENTIAL"
_KEPT = "kept-by-prod"
_ENTERED = "entered-now"

_PLAIN = {"source_id": "orders", "url": "http://remote.test/graphql", "namespace": "orders"}
_BRANDED = {"source_id": "orders", "brand": "github"}
#: Each registration that enters its credential as a value.
ENTERED: dict[str, dict] = {
    "bearer": {**_PLAIN, "auth": {"type": "bearer", "token": _ENTERED}},
    "basic": {**_PLAIN, "auth": {"type": "basic", "username": "u", "password": _ENTERED}},
    "header": {**_PLAIN, "auth": {"type": "header", "header": "X-Key", "token": _ENTERED}},
    "brand": {**_BRANDED, "auth": {"type": "bearer", "token": _ENTERED}},
    # A brand's auth is made from the token alone, whatever type is sent with it.
    "brand_no_type": {**_BRANDED, "auth": {"token": _ENTERED}},
}


#: The one role each environment defines for itself, and the role each added person holds in both.
_LOCAL = {
    "prod": ["usage", "environment_switch"],
    "dev": ["usage", "environment_switch", "source_registration", "org_settings"],
}
_HELD = {"reg": "source_admin", "sue": "local"}


@pytest.fixture
async def org(deployment, monkeypatch):  # noqa: F811
    """The deployment with prod's credential for ``orders`` in the vault. The remote's answers and
    the code's writing are stood in for: what is under test is what a save stores."""
    import provisa.api.app as app

    async def nothing(*_args, **_kwargs):
        return None

    async def introspect(_url, _auth=None):
        return {"types": []}

    monkeypatch.setattr(app, "_rebuild_schemas", nothing)
    monkeypatch.setattr(router_mod, "_verify_live_auth", nothing)
    monkeypatch.setattr("provisa.graphql_remote.introspect.introspect_schema", introspect)
    # brands and discovered are imported above, before map_schema is stood in for: a module first
    # imported while the stand-in is in place keeps it for the rest of the process.
    monkeypatch.setattr(mapper, "map_schema", lambda *a, **k: ([], [], []))
    monkeypatch.setattr(brands, "offered_mutation_count", lambda _schema: 0)
    monkeypatch.setattr("provisa.api.admin._code_source_registration.record_code", nothing)
    await secrets_store.put(
        deployment.platform, ORG, _NAME, _KEPT, owner_id=secrets_store.ORG_OWNER
    )
    password = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt(4)).decode()
    async with deployment.platform.acquire() as conn:
        for who in _HELD:
            await conn.execute_core(
                insert(local_users).values(id=who, username=who, password_hash=password)
            )
            await conn.execute_core(insert(user_org_memberships).values(user_id=who, org_id=ORG))
    for env, rights in _LOCAL.items():
        async with deployment.stores[env].acquire() as conn:
            await conn.execute_core(
                insert(roles_table).values(
                    id="local", description="t", capabilities=rights, domain_access=["*"]
                )
            )
            for who, role_id in _HELD.items():
                await conn.execute_core(
                    insert(user_role_assignments).values(
                        user_id=who, role_id=role_id, domain_id="*"
                    )
                )
            rows = (await conn.execute_core(select(roles_table))).fetchall()
        # The runtime serving the environment holds its definitions as they now stand.
        app.state.org_registry._runtimes[runtime_key(ORG, env)].roles = {
            row["id"]: row for row in flatten_role_dicts([dict(found._mapping) for found in rows])
        }
    return deployment


async def _vault(org) -> dict[str, str]:
    return dict(await secrets_store.vault_values(org.platform, ORG))


async def _source(org, env: str) -> str | None:
    """What ``env``'s ``orders`` holds as its credential; None where there is no such source."""
    async with org.stores[env].acquire() as conn:
        row = (
            await conn.execute_core(select(sources.c.password_ref).where(sources.c.id == "orders"))
        ).fetchone()
    return None if row is None else row[0]


async def _refused(org, answer, code: str) -> None:
    held = [await _source(org, env) for env in ("prod", "dev")]
    assert (await _vault(org), held) == ({_NAME: _KEPT}, [None, None])
    assert (answer.status_code, _code(answer)) == (403, code), answer.text


@pytest.mark.parametrize("body", ENTERED)
async def test_a_token_issued_for_dev_leaves_the_vault_as_it_is(org, body):
    token = await org.token("lee", "dev", "org_admin")
    answer = await _ask("lee", "POST", _PATH, app=org.app, token=token, json=ENTERED[body])
    await _refused(org, answer, "orgs.token_addresses_another")


@pytest.mark.parametrize("body", ENTERED)
async def test_a_right_over_the_org_that_dev_alone_defines_leaves_the_vault_as_it_is(org, body):
    answer = await _ask("sue", "POST", _PATH, app=org.app, served="dev", json=ENTERED[body])
    await _refused(org, answer, "secrets.org_settings_in_org_required")


@pytest.mark.parametrize("env", ["prod", "dev"])
async def test_registering_sources_is_not_a_right_over_the_vault(org, env):
    answer = await _ask("reg", "POST", _PATH, app=org.app, served=env, json=ENTERED["bearer"])
    await _refused(org, answer, "secrets.org_settings_in_org_required")


@pytest.mark.parametrize("body", ENTERED)
async def test_prods_administrator_replaces_the_credential(org, body):
    answer = await _ask("boss", "POST", _PATH, app=org.app, json=ENTERED[body])
    assert answer.status_code == 200, answer.text
    assert await _vault(org) == {_NAME: _ENTERED}
    assert await _source(org, "prod") == f"${{secret:{_NAME}}}"


@pytest.mark.parametrize("how", ["session", "token"])
async def test_a_source_naming_its_credential_is_registered_in_dev(org, how):
    given: dict = {"served": "dev"}
    if how == "token":
        given = {"token": await org.token("reg", "dev", "source_admin")}
    reference = "${secret:" + _NAME + "}"
    body = {**_PLAIN, "auth": {"type": "bearer", "token": reference}}
    answer = await _ask("reg", "POST", _PATH, app=org.app, json=body, **given)
    assert answer.status_code == 200, answer.text
    assert await _vault(org) == {_NAME: _KEPT}
    assert [await _source(org, env) for env in ("prod", "dev")] == [None, reference]
