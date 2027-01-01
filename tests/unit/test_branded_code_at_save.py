# Copyright (c) 2026 Kenneth Stott
# Canary: c1311a87-3b16-4c9a-9d1c-aafba12d11a6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A remote GraphQL source records its built-in code at save, with its credential held as a vault
reference (REQ-2267, amended 2026-12-09, CODE AT SAVE WITH ITS CREDENTIAL).

A branded source (GitHub, Shopify) has its code written from the brand's shipped schema, never by
introspecting the endpoint: both refuse an anonymous caller, so an introspection without the token
would refuse every save. The token entered on the form is moved into the org's vault and the
source holds only its reference, which the code reads at each call. A plain authenticated remote
is introspected at save with its credential, read from the reference it holds."""

# Requirements: REQ-2267, REQ-1923, REQ-1914

from __future__ import annotations

import base64
import json
import os
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx
from fastapi import Request
from sqlalchemy import insert, select

from provisa.api.admin import graphql_remote_router as router_mod
from provisa.api.admin.graphql_remote_router import (
    GraphQLRemoteSourceRequest,
    register_graphql_remote_source,
)
from provisa.api.org_runtime import OrgRuntime
from provisa.core.schema_org import sources
from tests.bound_statements import held_remote

pytestmark = pytest.mark.unit

ORG = "default"
GITHUB_URL = "https://api.github.com/graphql"
SHOPIFY_URL = "https://shop-one.myshopify.com/admin/api/2026-10/graphql.json"
PLAIN_URL = "http://remote.test:4000/graphql"
TOKEN = "tok_entered_on_the_form"

# Each brand: its form, where it is called, the header its token is sent in and how.
BRANDS = {
    "github": SimpleNamespace(
        url=GITHUB_URL,
        setup={},
        header="authorization",
        sent=f"Bearer {TOKEN}",
        verify="viewer",
        answer={"viewer": {"login": "octocat"}},
        field="token",
    ),
    "shopify": SimpleNamespace(
        url=SHOPIFY_URL,
        setup={"store": "shop-one"},
        header="x-shopify-access-token",
        sent=TOKEN,
        verify="shop",
        answer={"shop": {"name": "Shop One"}},
        field="token",
    ),
}


@pytest.fixture(autouse=True)
def a_master_key(tmp_path, monkeypatch):
    """The vault refuses to write without a master key; this test's own, kept off the host."""
    import keyring
    from keyring.backends.null import Keyring as NullKeyring

    from provisa.core.secrets_runtime import configure_secrets, reset_secrets
    from provisa.encryption.runtime import configure_encryption, reset_encryption

    previous = keyring.get_keyring()
    keyring.set_keyring(NullKeyring())
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PROVISA_ENCRYPTION_KEY", base64.b64encode(os.urandom(32)).decode())
    configure_secrets("provisa")
    configure_encryption("local")
    yield
    reset_encryption()
    reset_secrets()
    keyring.set_keyring(previous)


@pytest.fixture
async def org(control_plane, tmp_path, monkeypatch):
    """Org ``default``'s control plane and vault as the process serves them, its folder ready on
    this node. The code is written as a save writes it (builtin.write); preparing it (its reader
    and host) is the runtime's, and stubbed here."""
    import provisa.api.app as app
    from provisa.core import org_files, secrets_store
    from provisa.core.models import GraphQLRemoteConfig
    from provisa.core.schema_admin import orgs

    admin = control_plane.platform
    async with admin.acquire() as conn:
        held = (await conn.execute_core(select(orgs.c.id).where(orgs.c.id == ORG))).fetchone()
        if held is None:
            await conn.execute_core(insert(orgs).values(id=ORG, name=ORG))

    async def no_rebuild():
        return None

    async def context_for(_state):
        return SimpleNamespace(org_id=ORG)

    async def prepare(source_id, source_type, mapping, ctx):
        return None

    runtime = OrgRuntime(org_id=ORG)
    state = SimpleNamespace(
        auth_middleware_active=False,  # no sign-in configured (AppState.auth_middleware_active)
        _active_runtime=lambda: runtime,
        model_db=control_plane.org(),
        admin_db=admin,
        active_org_id=ORG,
        graphql_remote_sources=held_remote({}),
        multitenancy=False,
        config=SimpleNamespace(graphql_remote=GraphQLRemoteConfig()),
    )
    monkeypatch.setattr(app, "state", state)
    monkeypatch.setattr(app, "_rebuild_schemas", no_rebuild)
    monkeypatch.setattr(router_mod, "require_capability_request", lambda request, cap: None)
    monkeypatch.setattr(secrets_store, "_request_org", lambda: (admin, ORG))
    monkeypatch.setattr("provisa.codesource.source.context_for", context_for)
    monkeypatch.setattr("provisa.codesource.source.prepare", prepare)
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: ORG)
    monkeypatch.setattr(org_files, "data_dir", lambda: tmp_path / "data")
    org_files.folder(ORG).mkdir(parents=True)
    return state


def _remote(url: str, header: str, sent: str, answer: dict, called: list) -> None:
    """The remote at ``url``: it refuses every caller without the token (401), and answers the
    credential check, an introspection and a read with it."""

    def respond(request: httpx.Request) -> httpx.Response:
        called.append(request)
        if request.headers.get(header) != sent:
            return httpx.Response(401, json={"message": "Bad credentials"})
        query = json.loads(request.content)["query"]
        if "__schema" in query:
            return httpx.Response(200, json=_INTROSPECTION)
        return httpx.Response(200, json={"data": answer})

    respx.post(url).mock(side_effect=respond)


_INTROSPECTION = {
    "data": {
        "__schema": {
            "queryType": {"name": "Query"},
            "mutationType": None,
            "types": [
                {
                    "kind": "OBJECT",
                    "name": "Query",
                    "fields": [
                        {
                            "name": "users",
                            "type": {
                                "kind": "LIST",
                                "name": None,
                                "ofType": {"kind": "OBJECT", "name": "User", "ofType": None},
                            },
                            "args": [],
                        }
                    ],
                },
                {
                    "kind": "OBJECT",
                    "name": "User",
                    "fields": [
                        {
                            "name": "id",
                            "type": {"kind": "SCALAR", "name": "ID", "ofType": None},
                            "args": [],
                        },
                    ],
                },
            ],
        }
    }
}


async def _row(state, source_id: str) -> dict:
    async with state.model_db.acquire() as conn:
        row = (await conn.execute_core(select(sources).where(sources.c.id == source_id))).fetchone()
    assert row is not None
    return dict(row._mapping)


async def _vault_value(state, reference: str) -> str:
    from provisa.core.secrets_store import ORG_OWNER, value_of

    assert reference.startswith("${secret:") and reference.endswith("}"), reference
    name = reference[len("${secret:") : -1]
    return await value_of(state.admin_db, ORG, name, owner_id=ORG_OWNER)


def _code_config(source_id: str, recorded: str) -> tuple[Any, dict, str]:
    from provisa.codesource import builtin
    from provisa.graphql_remote import discovered

    directory = builtin.code_directory(ORG, source_id, recorded)
    return (
        directory,
        discovered.load_config(directory),
        (directory / discovered.CONFIG_FILE).read_text(),
    )


def _request() -> Request:
    """A request of a deployment with no sign-in: every right check admits it."""
    return Request({"type": "http", "headers": []})


async def _add_brand(brand_id: str, source_id: str) -> dict:
    brand = BRANDS[brand_id]
    body = GraphQLRemoteSourceRequest(
        source_id=source_id,
        brand=brand_id,
        setup=brand.setup,
        auth={"type": "bearer", "token": TOKEN},
    )
    return await register_graphql_remote_source(_request(), body)


@pytest.mark.parametrize("brand_id", sorted(BRANDS))
@respx.mock
async def test_a_branded_save_records_its_code_from_the_shipped_schema_with_a_vault_reference(
    org, brand_id
):
    from provisa.graphql_remote.brands import brand_schema

    brand = BRANDS[brand_id]
    called: list = []
    _remote(brand.url, brand.header, brand.sent, brand.answer, called)
    source_id = f"my-{brand_id}"

    added = await _add_brand(brand_id, source_id)
    assert added["source_id"] == source_id

    row = await _row(org, source_id)
    mapping = row["mapping"]
    reference = row["password_ref"]
    # The source holds the reference; the vault holds the token.
    assert await _vault_value(org, reference) == TOKEN
    assert mapping["code"] == {"kind": "builtin"}
    assert mapping["content_hash"]
    assert mapping["secrets"] == {"credential": reference}
    assert mapping["auth"][brand.field] == reference
    assert mapping["brand"] == brand_id
    # No literal anywhere in the model.
    assert TOKEN not in json.dumps(row, default=str)

    # The code is the brand's shipped schema, and holds no credential, value or reference.
    _, config, text = _code_config(source_id, mapping["content_hash"])
    assert config["schema"] == brand_schema(brand_id)
    assert config["url"] == brand.url
    assert TOKEN not in text and reference not in text

    # The remote was asked only to check the token, never for its schema.
    assert called, "the credential is checked against the remote"
    assert not any("__schema" in json.loads(r.content)["query"] for r in called)


@pytest.mark.parametrize("brand_id", sorted(BRANDS))
async def test_an_attached_read_of_a_branded_source_sends_the_token(
    org, brand_id, monkeypatch, tmp_path
):
    """The code reads its declared credential at each call (Provisa's secrets service, which the
    services proxy answers from the reference the source declares): the read carries the token
    the vault holds, sent by Provisa's Rust worker (REQ-2267)."""
    from provisa.codesource import services
    from provisa.graphql_remote import discovered
    from tests.graphql_worker import Served, remote_graphql

    brand = BRANDS[brand_id]
    source_id = f"read-{brand_id}"
    with respx.mock:
        _remote(brand.url, brand.header, brand.sent, brand.answer, [])
        await _add_brand(brand_id, source_id)
    mapping = (await _row(org, source_id))["mapping"]
    declared = mapping["secrets"]
    vault = {name: await _vault_value(org, ref) for name, ref in declared.items()}
    monkeypatch.setattr(services, "read_secret", lambda _grant, name: vault[name])

    def answer(_body: dict):
        return 200, {"data": brand.answer}, {}

    _, config, _ = _code_config(source_id, mapping["content_hash"])
    with remote_graphql(answer) as served_at:
        plan = discovered.plan({**config, "url": served_at.url})
        served = Served(tmp_path, plan, dict.fromkeys(declared, ""))
        try:
            served.table(discovered.apply_sql_name(brand.verify))
        finally:
            served.stop()
    assert served_at.headers and all(h[brand.header] == brand.sent for h in served_at.headers)


@respx.mock
async def test_a_reference_entered_on_the_form_is_kept_as_the_sources_reference(org):
    from provisa.core.secrets_store import put_in_request_org

    brand = BRANDS["github"]
    called: list = []
    _remote(brand.url, brand.header, brand.sent, brand.answer, called)
    reference = await put_in_request_org("MY_GITHUB_TOKEN", TOKEN, description="mine")
    body = GraphQLRemoteSourceRequest(
        source_id="gh-ref", brand="github", auth={"type": "bearer", "token": reference}
    )
    await register_graphql_remote_source(_request(), body)
    row = await _row(org, "gh-ref")
    assert row["password_ref"] == reference
    assert row["mapping"]["secrets"] == {"credential": reference}


@respx.mock
async def test_a_plain_authenticated_remote_introspects_with_its_credential_and_holds_a_reference(
    org,
):
    called: list = []
    _remote(PLAIN_URL, "x-api-key", TOKEN, {}, called)
    body = GraphQLRemoteSourceRequest(
        source_id="plain",
        url=PLAIN_URL,
        namespace="plain",
        auth={"type": "header", "header": "X-Api-Key", "token": TOKEN},
    )
    await register_graphql_remote_source(_request(), body)

    row = await _row(org, "plain")
    reference = row["password_ref"]
    assert await _vault_value(org, reference) == TOKEN
    mapping = row["mapping"]
    assert mapping["code"] == {"kind": "builtin"}
    assert mapping["secrets"] == {"credential": reference}
    assert mapping["auth"] == {"type": "header", "header": "X-Api-Key", "token": reference}
    assert "brand" not in mapping
    assert TOKEN not in json.dumps(row, default=str)
    # Introspected with the credential at the add and at the code's write: never refused.
    introspections = [r for r in called if "__schema" in json.loads(r.content)["query"]]
    assert len(introspections) == 2
    assert all(r.headers.get("x-api-key") == TOKEN for r in introspections)
    _, config, text = _code_config("plain", mapping["content_hash"])
    assert [t["name"] for t in config["schema"]["types"]] == ["Query", "User"]
    assert TOKEN not in text
