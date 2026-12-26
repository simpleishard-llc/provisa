# Copyright (c) 2026 Kenneth Stott
# Canary: 2a7913db-0396-416f-bcdd-4f5dd1147f77
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A secret saved for one host is given only to a use that says it sends it there, whatever route
reached the use, and every save that would send it elsewhere asks first (REQ-2457 rule 4)."""

# Requirements: REQ-2457

from __future__ import annotations

import contextlib
import importlib
import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import httpx
import pytest
import yaml
from sqlalchemy import select

from provisa.api.admin import _secret_hosts as sh
from provisa.api.errors import ApiError
from provisa.core.models import Source, SourceType
from provisa.core.schema_org import api_sources
from provisa.core.secret_hosts import (
    HeldElsewhere,
    config_sent,
    config_uses,
    sending_nowhere,
    sending_to,
)
from provisa.core.secrets import resolve_secrets, resolve_secrets_in_dict
from provisa.core.secrets_store import bound_org_id, bound_to_request_org
from tests.unit.test_secret_hosts import (  # noqa: F401  (fixtures)
    ORG,
    A,
    B,
    _info,
    _input,
    _put,
    admin,
    vault,
)

REF = "${secret:PG}"
VALUE = "tok-VALUE"


@pytest.fixture
async def held(admin):  # noqa: F811
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    return admin


def _request(*agreed: tuple[str, str], body: Any = None) -> Any:
    request = _info(*agreed).context["request"]
    request.json = AsyncMock(return_value=body)
    request.body = AsyncMock(return_value=yaml.safe_dump(body).encode())
    return request


class TestWhereItIsResolved:
    async def test_it_is_given_for_its_own_host(self, held):
        async with bound_to_request_org():
            with sending_to("x", url=f"https://{A}/v1"):
                assert resolve_secrets(REF) == VALUE

    async def test_another_host_is_refused_by_name(self, held):
        async with bound_to_request_org():
            with sending_to("x", url=f"https://{B}/v1"), pytest.raises(HeldElsewhere) as raised:
                resolve_secrets(REF)
        assert all(named in str(raised.value) for named in ("PG", A, B))
        assert VALUE not in str(raised.value)

    async def test_a_use_that_does_not_say_where_is_refused(self, held):
        async with bound_to_request_org():
            with pytest.raises(HeldElsewhere, match="does not say where"):
                resolve_secrets(REF)
            with sending_nowhere():
                assert resolve_secrets(REF) == VALUE

    async def test_an_address_is_its_own_destination(self, held):
        async with bound_to_request_org():
            assert resolve_secrets(f"https://u:{REF}@{A}/x") == f"https://u:{VALUE}@{A}/x"
            with pytest.raises(HeldElsewhere):
                resolve_secrets(f"https://u:{REF}@{B}/x")

    async def test_a_source_says_where_it_is(self, held):
        def at(host: str) -> str:
            return Source(
                id="s",
                type=SourceType.postgresql,
                host=host,
                port=5432,
                database="d",
                username="u",
                password=REF,
            ).password

        async with bound_to_request_org():
            assert resolve_secrets(at(A)) == VALUE
            with pytest.raises(HeldElsewhere):
                resolve_secrets(at(B))

    async def test_a_secret_held_to_no_host_is_given_anywhere(self, admin):  # noqa: F811
        await _put(admin, value=VALUE)
        async with bound_to_request_org():
            assert resolve_secrets(REF) == VALUE


class TestAnAddressThatCannotBeRead:
    """Refused by name, not passed over because another address can be."""

    @pytest.mark.parametrize(
        "given",
        [
            {"database": f"x;Address={B},1433", "type": "sqlserver"},
            {"host": f"{A};Address={B}"},
            {"database": f"x;SERVER={B}"},
            {"path": f"https://{B}/open api.json"},
        ],
    )
    async def test_a_source_is_refused(self, held, given):
        refused = await sh.source_refusal(_info(), _input(**{"host": A} | given))
        assert refused is not None and refused.code in ("secrets.unreadable_address", sh.CODE)
        if refused.code == sh.CODE:
            assert B in refused.message

    async def test_a_spec_at_an_address_with_a_space_is_not_asked_for(self, held, monkeypatch):
        r = _router("openapi_router", monkeypatch)
        monkeypatch.setattr(httpx, "Client", lambda **k: pytest.fail("connected"))
        body = r.OpenAPIRegisterRequest(
            source_id="s",
            spec_path=f"https://{B}/open api.json",
            base_url=f"https://{A}/v1",
            auth_config={"type": "bearer", "token": REF},
        )
        async with bound_to_request_org():
            with pytest.raises(ApiError) as raised:
                await r.register_openapi_source(request=_request(), body=body)
        assert raised.value.code in ("secrets.unreadable_address", sh.CODE)


def _router(name: str, monkeypatch) -> Any:
    router = importlib.import_module(f"provisa.api.admin.{name}")
    for guard in (
        "require_capability_request",
        "require_deployment_settings",
        "require_org_settings",
        "_require_an_import_right",
        "_require_section_rights_as_written",
        "_require_trigger_roles",
    ):
        if hasattr(router, guard):
            monkeypatch.setattr(router, guard, lambda *a, **k: None)
    for guard in ("_guard", "_org_guard"):
        if hasattr(router, guard):
            monkeypatch.setattr(router, guard, AsyncMock(return_value="me"))
    return router


def _source(host: str) -> dict:
    return {
        "id": "s",
        "type": "postgresql",
        "host": host,
        "port": 5432,
        "database": "d",
        "username": "u",
        "password": REF,
    }


async def _config_upload(monkeypatch, host, request_of, written):
    r = _router("settings_router", monkeypatch)
    from provisa.api.admin import settings_catalog_router

    monkeypatch.setattr(settings_catalog_router, "accept_config", written)
    monkeypatch.setattr(r, "_refuse_sensitive_changes", written)
    await r.upload_config(request_of({"sources": [_source(host)]}))


async def _import(monkeypatch, host, request_of, written):
    from provisa.core import config_loader

    r = _router("import_router", monkeypatch)
    monkeypatch.setattr(config_loader, "parse_config_dict", written)
    text = yaml.safe_dump({"sources": [_source(host)]})
    await r.apply_import(r.ImportApplyRequest(config_yaml=text), request_of(None))


async def _webhook(monkeypatch, host, request_of, written):
    r = _router("actions_router", monkeypatch)
    monkeypatch.setattr(r, "_saved_domain", written)
    await r.create_webhook(
        request_of(None), r.WebhookInput(name="w", url=f"https://{host}/h?t={REF}")
    )


async def _webhook_change(monkeypatch, host, request_of, written):
    r = _router("actions_router", monkeypatch)
    monkeypatch.setattr(r, "_saved_domain", written)
    body = r.WebhookInput(name="w", url=f"https://{host}/h?t={REF}")
    await r.update_webhook(request_of(None), "w", body)


async def _mail(monkeypatch, host, request_of, written):
    r = _router("mail_router", monkeypatch)
    monkeypatch.setattr(r, "read_config", lambda: {})
    monkeypatch.setattr(r, "write_config", written)
    body = {"provider": "smtp", "config": {"host": host, "password": REF}}
    await r.set_mail(request_of(body))


async def _ai(monkeypatch, host, request_of, written):
    from provisa.core import org_settings

    r = _router("ai_models_router", monkeypatch)
    monkeypatch.setattr(org_settings, "read_org_overrides", AsyncMock(return_value={}))
    monkeypatch.setattr(org_settings, "write_org_overrides", written)
    endpoint = {"id": "e", "base_url": f"https://{host}/v1", "api_key_env": REF, "style": "openai"}
    await r.set_ai_models(request_of({"ai_endpoints": [endpoint]}))


async def _deploy(monkeypatch, host, request_of, written):
    from provisa.core import env_approvals

    r = _router("environments_router", monkeypatch)
    monkeypatch.setattr(r, "_member_count", AsyncMock(return_value=1))
    monkeypatch.setattr(env_approvals, "is_protected", written)
    tree = {"tracked_webhooks/w.yaml": {"name": "w", "url": f"https://{host}/h?t={REF}"}}
    await r._proposed_load(
        request_of(None), ORG, "prod", "me", cast(Any, None), ref="x", sha="x", tree=tree
    )


async def _spark(monkeypatch, host, request_of, written):
    from provisa.core import spark_cluster

    r = _router("spark_cluster_router", monkeypatch)
    monkeypatch.setattr(spark_cluster, "put", written)
    await r.put_cluster(
        request_of(None), ORG, r.ClusterBody(address=f"sc://{host}:15002", credential=REF)
    )


async def _containers(monkeypatch, host, request_of, written):
    from provisa.core import container_registries

    r = _router("container_registries_router", monkeypatch)
    monkeypatch.setattr(container_registries, "put", written)
    monkeypatch.setattr(container_registries, "entries", AsyncMock(return_value=[]))
    body = r.RegistryBody(address=f"{host}/acme", username="u", credential=REF)
    await r._put(request_of(None), ORG, None, body)


async def _packages(monkeypatch, host, request_of, written):
    from provisa.core import package_registries

    r = _router("package_registries_router", monkeypatch)
    monkeypatch.setattr(package_registries, "put", written)
    entry = SimpleNamespace(id="r1", credential=REF)  # the save leaves the credential out
    monkeypatch.setattr(package_registries, "entries", AsyncMock(return_value=[entry]))
    body = r.RegistryBody(kind="npm", address=f"https://{host}/npm")
    await r._put(request_of(None), ORG, "r1", body)


async def _mirror(monkeypatch, host, request_of, written):
    from provisa.core import env_ci

    r = _router("environments_router", monkeypatch)
    monkeypatch.setattr(env_ci, "write_integration", written)
    body = r.RepoIntegrationBody(remote=f"https://x:{REF}@{host}/r.git", status_webhook=None)
    await r.set_repo_integration(request_of(None), ORG, body)


async def _kafka_sample(monkeypatch, host, request_of, written):
    from provisa.api.app import state

    r = _router("discovery_schema", monkeypatch)
    row = {"id": "k", "type": "kafka", "username": "u", "password_ref": REF, "federation_hints": {}}
    found = SimpleNamespace(fetchone=lambda: SimpleNamespace(_mapping=row))
    conn = SimpleNamespace(execute_core=AsyncMock(return_value=found))
    monkeypatch.setattr(
        type(state),
        "model_db",
        SimpleNamespace(acquire=lambda: contextlib.nullcontext(conn)),
        raising=False,
    )
    monkeypatch.setattr(r, "_call_discover", written)
    body = r.DiscoverRequest(bootstrap_servers=f"{host}:9092")
    await r.discover_source_schema(request_of(None), "k", body)


async def _vector_model(monkeypatch, host, request_of, written):
    from provisa.core import org_settings

    r = _router("ai_models_router", monkeypatch)
    monkeypatch.setattr(org_settings, "read_org_overrides", AsyncMock(return_value={}))
    monkeypatch.setattr(org_settings, "write_org_overrides", written)
    model = {
        "id": "m",
        "provider": "openai",
        "dimensions": 3,
        "api_key_env": REF,
        "base_url": f"https://{host}/v1",
    }
    await r.set_ai_models(request_of({"vector_models": [model]}))


_SAVES = {
    "Kafka sample at another broker": _kafka_sample,
    "embedding model": _vector_model,
    "config upload": _config_upload,
    "import": _import,
    "webhook": _webhook,
    "webhook change": _webhook_change,
    "mail": _mail,
    "AI endpoint": _ai,
    "environment load": _deploy,
    "Spark cluster": _spark,
    "container registry": _containers,
    "package registry, its held credential": _packages,
    "repository mirror": _mirror,
}


class _Written(Exception):
    pass


@pytest.mark.parametrize("save", _SAVES.values(), ids=_SAVES)
class TestEverySaveAsks:
    async def _run(self, monkeypatch, admin, save, host, *agreed):  # noqa: F811
        from provisa.api.app import state

        for name in list(sys_modules_with_pool()):
            monkeypatch.setattr(name, "_admin_pool", lambda: admin)
        monkeypatch.setattr(type(state), "model_db", SimpleNamespace(), raising=False)
        await save(
            monkeypatch,
            host,
            lambda body: _request(*agreed, body=body),
            lambda *a, **k: (_ for _ in ()).throw(_Written()),
        )

    async def test_with_nobody_to_ask_it_is_refused_and_not_written(self, held, monkeypatch, save):
        with pytest.raises(ApiError) as raised:
            await self._run(monkeypatch, held, save, B)
        assert (raised.value.status_code, raised.value.code) == (409, sh.CODE)
        [use] = cast(dict, raised.value.params)["uses"]
        assert use == {"name": "PG", "saved_for": [A], "used_for": [B]}

    async def test_its_own_host_or_the_persons_yes_goes_on(self, held, monkeypatch, save):
        with pytest.raises(_Written):
            await self._run(monkeypatch, held, save, A)
        with pytest.raises(_Written):
            await self._run(monkeypatch, held, save, B, ("PG", B))


async def _vendor_key(monkeypatch, request_of, written):
    from provisa.core import org_settings

    r = _router("ai_models_router", monkeypatch)
    monkeypatch.setattr(org_settings, "read_org_overrides", AsyncMock(return_value={}))
    monkeypatch.setattr(org_settings, "write_org_overrides", written)
    await r.set_ai_models(request_of({"api_keys": {"anthropic": REF}}))


async def _mail_platform(monkeypatch, request_of, written):
    from provisa.core import mail_platforms

    r = _router("mail_platforms_router", monkeypatch)
    monkeypatch.setattr(mail_platforms, "put", written)
    body = r.PlatformBody(client_id="c", client_secret=REF, organisation_mailboxes=False)
    await r.put_platform(request_of(None), ORG, "microsoft365", body)


async def _sign_in(monkeypatch, request_of, written):
    from provisa.core import request_context

    r = _router("source_sign_in_router", monkeypatch)
    monkeypatch.setattr(request_context, "require_current_org", lambda: ORG)
    monkeypatch.setattr(request_context, "active_env", lambda: "prod")
    monkeypatch.setattr(r, "_starter", lambda request: "me")
    monkeypatch.setattr(r, "_client", written)
    client = r.SourceClient(client_id="c", client_secret=REF)
    body = r.StartRequest(source_id="s", kind="quickbooks", account="a", mapping={}, client=client)
    await r.start(request_of(None), body)


async def _collection(monkeypatch, written, request_of, body):
    from provisa.reference_library import folders

    r = _router("reference_library_router", monkeypatch)
    pool = SimpleNamespace(acquire=lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(r, "_guard", lambda request: ORG)
    monkeypatch.setattr(r, "_pool", lambda: pool)
    monkeypatch.setattr(r, "_domains", AsyncMock(return_value=["d"]))
    monkeypatch.setattr(r, "_require_writes", lambda *a: None)
    monkeypatch.setattr(r, "_user_id", lambda request: "me")
    monkeypatch.setattr(folders, "add", written)
    await r.add_collection(body, request_of(None))


async def _repository(monkeypatch, request_of, written):
    body = {"kind": "github", "repository": "https://github.com/acme/docs", "token": REF}
    await _collection(monkeypatch, written, request_of, body)


async def _crawl(monkeypatch, request_of, written):
    sign_in = {"username": "c", "password": REF, "mapping": {"gdrive_auth": "service_account"}}
    body = {"kind": "folder", "uri": "gdrive://folder1/", "sign_in": sign_in}
    await _collection(monkeypatch, written, request_of, body)


async def _deploy_source(monkeypatch, request_of, written, body):
    from provisa.core import env_approvals

    r = _router("environments_router", monkeypatch)
    monkeypatch.setattr(r, "_member_count", AsyncMock(return_value=1))
    monkeypatch.setattr(env_approvals, "is_protected", written)
    tree = {f"sources/{body['id']}.yaml": body}
    await r._proposed_load(
        request_of(None), ORG, "prod", "me", cast(Any, None), ref="x", sha="x", tree=tree
    )


async def _deploy_snowflake(monkeypatch, request_of, written):
    body = {
        "id": "sf",
        "type": "snowflake",
        "host": "",
        "federation_hints": {"account": "acme-xy123"},
        "password": REF,
    }
    await _deploy_source(monkeypatch, request_of, written, body)


async def _deploy_motherduck(monkeypatch, request_of, written):
    body = {
        "id": "md",
        "type": "duckdb",
        "federation_hints": {"brand": "motherduck"},
        "password": REF,
    }
    await _deploy_source(monkeypatch, request_of, written, body)


#: A save whose address no setting gives, and what it is asked about as.
_SERVICES = {
    "AI vendor's key": (_vendor_key, "anthropic"),
    "mail platform's client": (_mail_platform, "microsoft365"),
    "source's own sign-in client": (_sign_in, "quickbooks"),
    "library repository": (_repository, "github.com"),
    "library crawl": (_crawl, "gdrive://folder1"),
    "deployed Snowflake source": (_deploy_snowflake, "acme-xy123.snowflakecomputing.com"),
    "deployed MotherDuck source": (_deploy_motherduck, "motherduck"),
}


@pytest.mark.parametrize(("save", "service"), _SERVICES.values(), ids=_SERVICES)
async def test_a_save_to_a_service_asks_about_the_service(held, monkeypatch, save, service):
    from provisa.api.app import state

    for name in sys_modules_with_pool():
        monkeypatch.setattr(name, "_admin_pool", lambda: held)
    monkeypatch.setattr(type(state), "model_db", SimpleNamespace(), raising=False)

    def written(*_a, **_k):
        raise _Written

    with pytest.raises(ApiError) as raised:
        await save(monkeypatch, lambda body: _request(body=body), written)
    assert (raised.value.status_code, raised.value.code) == (409, sh.CODE)
    assert cast(dict, raised.value.params)["uses"][0]["used_for"] == [service]
    with pytest.raises(_Written):
        await save(monkeypatch, lambda body: _request(("PG", service), body=body), written)


async def _use_container(admin, host):  # noqa: F811
    from provisa.core import container_registries as c

    for entry in await c.entries(admin, ORG):  # an organization has one default
        await c.forget(admin, ORG, entry.id)
    await c.put(
        admin,
        ORG,
        registry_id=None,
        address=f"{host}/acme",
        username="u",
        credential=REF,
        default=True,
        actor="me",
    )
    return (await c.resolved(admin, ORG, None)).credential


async def _use_package(admin, host):  # noqa: F811
    from provisa.core import package_registries as p

    await p.put(
        admin,
        ORG,
        registry_id=None,
        kind="npm",
        address=f"https://{host}/npm",
        scope=None,
        credential=REF,
        mirror=False,
        actor="me",
        ca_bundle=None,
    )
    return (await p.resolved(admin, ORG))[0].credential


async def _use_spark(admin, host):  # noqa: F811
    from provisa.core import spark_cluster as c

    await c.put(admin, ORG, address=f"sc://{host}:15002", credential=REF, actor="me")
    return (await c.resolved(admin, ORG, None)).address


async def _use_spark_source(admin, host):  # noqa: F811
    from provisa.core import spark_cluster as c

    return (await c.resolved(admin, ORG, f"sc://{host}:15002/;token={REF}")).address


async def _use_endpoint(admin, host):  # noqa: F811
    from provisa.core.org_secrets import endpoint_key

    async with bound_to_request_org():
        return await endpoint_key(
            {}, {"id": "e", "base_url": f"https://{host}/v1", "api_key_env": REF}
        )


@pytest.mark.parametrize(
    "use", [_use_container, _use_package, _use_spark, _use_spark_source, _use_endpoint]
)
async def test_what_was_saved_is_used_at_its_host_alone(held, use):
    """The use says the host the save was asked about: one saved for it works, no other does."""
    assert VALUE in str(await use(held, A))
    with pytest.raises(ValueError, match=f"{A}.*{B}"):
        await use(held, B)


@pytest.mark.parametrize("service", ["microsoft365", "google_workspace"])
async def test_a_mail_platforms_client_is_used_as_that_platforms(admin, service):  # noqa: F811
    from provisa.core import mail_platforms

    await _put(admin, value=VALUE, hosts=[service], replace=False)
    assert await mail_platforms.resolved(admin, ORG, service, REF) == VALUE
    with pytest.raises(HeldElsewhere):
        await mail_platforms.resolved(admin, ORG, "zoom", REF)


async def test_a_vendors_key_is_used_as_that_vendors(admin):  # noqa: F811
    from provisa.core import org_secrets

    await _put(admin, value=VALUE, hosts=["anthropic"], replace=False)
    assert await org_secrets._resolved("anthropic_api_key", REF) == VALUE
    with pytest.raises(HeldElsewhere):
        await org_secrets._resolved("openai_api_key", REF)


async def test_a_hooks_signing_secret_is_held_to_the_hooks_host(held):
    """A signature made with a held secret lets the hook's owner test guesses of it: it is made
    only for a hook at a host the secret is held to."""
    from provisa.core import offer_hooks

    signed = offer_hooks.HookTarget(f"https://{A}/hook", REF)
    assert await offer_hooks.resolved_secret(signed) == VALUE
    with pytest.raises(HeldElsewhere):
        await offer_hooks.resolved_secret(offer_hooks.HookTarget(f"https://{B}/hook", REF))


#: What a source's address fields are given, by the field's name.
_ADDRESSES = {
    "host": A,
    "server_address": A,
    "path": f"https://{A}/x",
    "url": f"https://{A}/x",
    "token_url": f"https://{B}/token",
    "database": "d",
}


def test_a_source_goes_where_its_credentials_form_said():
    """Polly's form keeps a secret for the hosts of her settings; the source saved with them
    resolves it for its row's. One that differs would refuse a secret just saved for it."""
    from provisa.api.admin.source_types import source_types
    from provisa.api.mcp import request_credentials as rc
    from provisa.core.secret_hosts import destinations, service_of

    compared, apart = 0, {}
    for d in source_types():
        if not rc.secret_fields(d) or d.create.via != "admin_mutation":
            continue
        open_fields = [f for f in d.fields if not f.secret]
        settings = {
            f.name: _ADDRESSES[f.name]
            for f in open_fields
            if f.value is None and f.name in _ADDRESSES
        }
        said = rc._hosts(d, {"settings": settings})
        row: dict[str, Any] = {"mapping": {}, "federation_hints": {}}
        where = {"mappingJson": row["mapping"], "federationHintsJson": row["federation_hints"]}
        for f in open_fields:
            given = settings.get(f.name, f.value)
            if given is not None:
                where.get(f.at, row)[f.name] = given
        if d.brand:
            row["federation_hints"]["brand"] = d.brand
        used = destinations(service_of(d.backend_type, row["federation_hints"]), row)
        compared += 1
        if said != used:
            apart[d.name] = (said, used)
    assert compared > 20 and not apart


async def test_a_graphql_refresh_does_not_repeat_the_credential(held, monkeypatch):
    from provisa.api import app_loaders, org_runtime
    from provisa.api.admin import _graphql_table_registration as registration
    from provisa.api.app import state

    r = _router("graphql_remote_router", monkeypatch)
    row = {
        "id": "g",
        "path": f"https://{A}/graphql",
        "password_ref": REF,
        "username": "",
        "federation_hints": {"auth_type": "bearer"},
    }
    owner = SimpleNamespace(active_org_id=ORG, admin_db=held)
    async with bound_to_request_org():
        auth = await app_loaders._graphql_remote_auth(owner, row)

    class Sources(dict):
        def of(self, _):
            return self

    entry = {"url": row["path"], "auth": auth}
    monkeypatch.setattr(type(state), "graphql_remote_sources", Sources(g=entry), raising=False)
    monkeypatch.setattr(type(state), "model_db", SimpleNamespace(), raising=False)
    monkeypatch.setattr(org_runtime, "sources_of", lambda s: None)
    monkeypatch.setattr(
        registration, "source_offer", AsyncMock(side_effect=RuntimeError(f"no {VALUE}"))
    )
    with pytest.raises(ApiError) as raised:
        await r.refresh_graphql_remote_source(_request(), "g")
    assert raised.value.code == "graphql_remote.reintrospection_failed"
    assert VALUE not in f"{raised.value.detail}{raised.value.params}"
    assert raised.value.__cause__ is None


async def test_a_grpc_refresh_does_not_repeat_the_credential(monkeypatch):
    from provisa.api import org_runtime
    from provisa.api.app import state

    r = _router("grpc_remote_router", monkeypatch)

    class Sources(dict):
        def of(self, _):
            return self

    entry = {
        "proto_path": "/x.proto",
        "server_address": f"{A}:443",
        "auth_config": {"type": "bearer", "token": VALUE},
    }
    monkeypatch.setattr(type(state), "grpc_remote_sources", Sources(g=entry), raising=False)
    monkeypatch.setattr(type(state), "model_db", SimpleNamespace(), raising=False)
    monkeypatch.setattr(org_runtime, "sources_of", lambda s: None)
    monkeypatch.setattr(r, "_load_and_register", AsyncMock(side_effect=RuntimeError(f"no {VALUE}")))
    with pytest.raises(ApiError) as raised:
        await r.refresh_grpc_remote_source(_request(), "g")
    assert raised.value.code == "grpc_remote.refresh_failed"
    assert VALUE not in f"{raised.value.detail}{raised.value.params}"
    assert raised.value.__cause__ is None


def sys_modules_with_pool() -> list[Any]:
    names = (
        "mail_platforms_router",
        "environments_router",
        "spark_cluster_router",
        "container_registries_router",
        "package_registries_router",
    )
    return [importlib.import_module(f"provisa.api.admin.{n}") for n in names]


class TestAConfiguration:
    def test_each_thing_is_compared_with_its_own_address(self):
        uses = config_uses(
            {
                "sources": [_source(A), _source(B)],
                "mail": {"provider": "smtp", "base_url": f"https://{B}", "smtp": {"host": A}},
            }
        )
        assert len(uses) == 3 and uses[-1] == ("smtp", {"host": A})

    async def test_mail_is_sent_to_its_own_server_not_the_deployments_address(self, held):
        mail = {
            "provider": "smtp",
            "base_url": f"https://{B}",
            "smtp": {"host": A, "password": REF},
        }
        async with bound_to_request_org():
            sent = resolve_secrets_in_dict(config_sent({"mail": mail})["mail"])
        assert sent["smtp"]["password"] == VALUE


async def test_a_sources_id_does_not_give_it_another_sources_credential(
    control_plane, held, monkeypatch
):
    """A neo4j source saved over an OpenAPI one: its stored auth was given for the other's host."""
    import provisa.api.org_runtime as rt
    from provisa.api.app import state
    from provisa.api_source.openapi_endpoint import register_openapi_source, store_openapi_auth

    n = _router("neo4j_router", monkeypatch)
    db = control_plane.org("default")
    async with db.acquire() as conn:
        await register_openapi_source(conn, "s", f"https://{A}")
        await store_openapi_auth(conn, "s", {"type": "bearer", "token": REF})
    monkeypatch.setattr(type(state), "model_db", db, raising=False)
    monkeypatch.setattr(type(state), "api_sources", {}, raising=False)
    monkeypatch.setattr(rt, "count_source_moves", AsyncMock())
    await n.register_neo4j_source(n.Neo4jSourceRequest(source_id="s", host=B), _request())
    async with db.acquire() as conn:
        row = (await conn.execute_core(select(api_sources).where(api_sources.c.id == "s"))).one()
    assert B in row.base_url and row.auth is None


class TestARefresh:
    """The spec at its own host now names another as its server."""

    @pytest.fixture
    async def spec(self, held, control_plane, monkeypatch):
        import provisa.api.org_runtime as rt
        from provisa.api.app import state
        from provisa.api.app_loaders import openapi_entry
        from provisa.api_source.openapi_endpoint import (
            api_auth,
            register_openapi_source,
            store_openapi_auth,
        )
        from provisa.core.repositories import source as repo
        from provisa.api.admin import schema_common
        from provisa.openapi import loader

        db = control_plane.org("default")
        auth = api_auth({"type": "bearer", "token": REF})
        path = f"https://{A}/o.json"
        async with db.acquire() as conn:
            await repo.upsert(
                conn,
                Source(
                    id="s",
                    type=SourceType.openapi,
                    host="",
                    port=0,
                    database="",
                    username="",
                    path=path,
                ),
            )
            await register_openapi_source(conn, "s", f"https://{A}/v1")
            await store_openapi_auth(conn, "s", auth)

        class Specs(dict):
            def of(self, _):
                return self

            def hold(self, key, value, version=None):
                self[key] = value

        document = {"openapi": "3.0.0", "paths": {}, "servers": [{"url": f"https://{B}/v1"}]}
        monkeypatch.setattr(loader, "_fetch", lambda *a, **k: json.dumps(document))
        entry = openapi_entry({"id": "s", "path": path, "mapping": {}, "brand_setup": {}}, auth)
        monkeypatch.setattr(type(state), "model_db", db, raising=False)
        monkeypatch.setattr(type(state), "openapi_specs", Specs(s=entry), raising=False)
        monkeypatch.setattr(rt, "sources_of", lambda s: None)
        # No engine runs here: attaching to one is after everything this is about.
        monkeypatch.setattr(schema_common, "_register_source_on_engine", lambda *a: None)
        monkeypatch.setattr(rt, "count_source_moves", AsyncMock(return_value={"s": 1}))
        return db, _router("openapi_router", monkeypatch), loader

    async def _base_url(self, db):
        async with db.acquire() as conn:
            return (await conn.execute_core(select(api_sources.c.base_url))).scalar_one()

    async def test_asks_before_it_follows_the_server(self, spec):
        db, r, _ = spec
        with pytest.raises(ApiError) as raised:
            await r.refresh_openapi_source(_request(), "s")
        assert (raised.value.status_code, raised.value.code) == (409, sh.CODE)
        assert await self._base_url(db) == f"https://{A}/v1"
        await r.refresh_openapi_source(_request(("PG", B)), "s")
        assert await self._base_url(db) == f"https://{B}/v1"

    async def test_its_failure_does_not_repeat_the_credential(self, spec, monkeypatch):
        _, r, loader = spec

        def fails(*a, **k):
            raise RuntimeError(f"cannot connect with {VALUE}")

        monkeypatch.setattr(loader, "_fetch", fails)
        with pytest.raises(ApiError) as raised:
            await r.refresh_openapi_source(_request(), "s")
        assert raised.value.code == "openapi.refresh_failed"
        assert VALUE not in f"{raised.value.detail}{raised.value.params}"
        assert raised.value.__cause__ is None


async def test_dbt_cloud_asks_about_the_token_it_already_holds(held, control_plane, monkeypatch):
    from provisa.api.app import state
    from provisa.core.repositories import source as repo

    r = _router("dbt_router", monkeypatch)
    db = control_plane.org("default")
    async with db.acquire() as conn:
        await repo.upsert(
            conn,
            Source(
                id="s",
                type=SourceType("dbt"),
                host=f"https://{A}",
                port=0,
                database="",
                username="",
                password=REF,
            ),
        )
    monkeypatch.setattr(type(state), "model_db", db, raising=False)
    monkeypatch.setattr(r, "latest_manifest", AsyncMock(side_effect=AssertionError("connected")))
    body = r.DbtRegisterRequest(source_id="s", spec="cloud", host=f"https://{B}", token="")
    with pytest.raises(ApiError) as raised:
        await r.register_dbt_source(_request(), body)
    assert (raised.value.status_code, raised.value.code) == (409, sh.CODE)


async def test_an_openapi_sources_save_is_compared_with_its_stored_credential(held, control_plane):
    """updateSource gives a new spec address and does not repeat the auth it keeps."""
    from provisa.api_source.openapi_endpoint import register_openapi_source, store_openapi_auth

    async with control_plane.org("default").acquire() as conn:
        await register_openapi_source(conn, "s", f"https://{A}")
        await store_openapi_auth(conn, "s", {"type": "bearer", "token": REF})
        given = _input("", id="s", type="openapi", password=None, path=f"https://{B}/o.json")
        refused = await sh.source_refusal(
            _info(), given, stored={"base_url": f"https://{A}"}, conn=conn
        )
    assert refused is not None and refused.code == sh.CODE


@pytest.mark.parametrize("location", ["header", "query"])
def test_a_key_does_not_follow_a_redirect_to_another_host(monkeypatch, location):
    from provisa.openapi.loader import _fetch

    got: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        got.append(request)
        if request.url.host == A:
            return httpx.Response(302, headers={"location": f"https://{B}/s"})
        return httpx.Response(200, text="{}")

    real = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **k: real(transport=httpx.MockTransport(answer), **k)
    )
    _fetch(
        f"https://{A}/s", {"type": "api_key", "key": VALUE, "name": "X-Key", "location": location}
    )
    first, second = got
    assert VALUE in f"{first.url}{first.headers}" or first.headers["x-key"] == VALUE
    assert second.url.host == B
    assert VALUE not in f"{second.url}{second.headers.raw}"


async def test_a_sap_systems_services_are_listed_with_its_own_credential_alone(held, monkeypatch):
    from provisa.api.admin import sap_source_admin
    from provisa.odata_source import brands

    sent: list[str] = []

    async def services(brand, system, headers, client, pages):
        sent.append(f"{system} {headers}")
        return []

    monkeypatch.setattr(brands, "catalog_services", services)

    async def listed(host: str) -> None:
        asked = sap_source_admin.SapServicesInput(
            system_url=f"https://{host}", auth_type="header", header="APIKey", token=REF
        )
        assert await sap_source_admin.list_services(asked) == []

    await listed(A)
    assert VALUE in sent.pop()
    with pytest.raises(HeldElsewhere, match=B):
        await listed(B)
    assert sent == []


async def test_a_built_in_openapi_source_is_written_with_no_vault_bound(held, tmp_path):
    """A server's start writes the code with no vault bound: the spec's server is compared with
    the hosts the credential was saved for, and its value is not read (REQ-2267)."""
    from provisa.codesource import builtin

    mapping = {"auth": {"type": "bearer", "token": REF}}

    async def write(server: str) -> dict:
        spec = tmp_path / "spec.json"
        operation = {"get": {"operationId": "a", "responses": {"200": {"description": "ok"}}}}
        document = {"openapi": "3.0.0", "info": {"title": "t", "version": "1"}}
        document |= {"servers": [{"url": f"https://{server}/v1"}], "paths": {"/a": operation}}
        spec.write_text(json.dumps(document))
        ctx = SimpleNamespace(admin_db=held, org_id=ORG)
        return await builtin._generate(
            tmp_path / server, "s", "openapi", mapping, str(spec), None, None, ctx
        )

    assert bound_org_id() is None
    await write(A)
    assert list((tmp_path / A).iterdir())
    with pytest.raises(builtin.BundleRefused, match=f"{A}.*{B}"):
        await write(B)
    assert not (tmp_path / B).exists()


_CLIENT = {"auth_type": "oauth2_client_credentials", "client_id": "c", "client_secret": REF}


@pytest.mark.parametrize("use", ["sap services", "odata detection", "odata code"])
async def test_a_client_secret_is_not_posted_to_a_token_address_it_was_not_saved_for(
    held, monkeypatch, use
):
    """The service is the secret's own host; the address its client secret is posted to is not."""
    from provisa.api.admin import odata_source_admin, sap_source_admin
    from provisa.codesource import builtin

    posted: list[str] = []

    def post(url, **sent):
        posted.append(f"{url} {sent}")
        return httpx.Response(400, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    given = {**_CLIENT, "token_url": f"https://{B}/token"}
    with pytest.raises(HeldElsewhere, match=B):
        if use == "sap services":
            await sap_source_admin.list_services(
                sap_source_admin.SapServicesInput(system_url=f"https://{A}", **given)
            )
        elif use == "odata detection":
            await odata_source_admin.detect(
                odata_source_admin.ODataSourceDetectInput(uri=f"https://{A}/odata", **given)
            )
        else:
            auth = {**given, "type": given["auth_type"]}
            del auth["auth_type"]
            await builtin._odata_config("s", f"https://{A}/odata", {"auth": auth})
    assert posted == []


@pytest.mark.parametrize("host", [A, B])
async def test_a_spec_asked_for_with_a_credential_is_asked_of_its_own_host(held, tmp_path, host):
    import respx

    from provisa.codesource import builtin

    operation = {"get": {"operationId": "a", "responses": {"200": {"description": "ok"}}}}
    document = {"openapi": "3.0.0", "info": {"title": "t", "version": "1"}}
    document |= {"servers": [{"url": f"https://{A}/v1"}], "paths": {"/a": operation}}
    mapping = {"auth": {"type": "bearer", "token": REF}}
    ctx = SimpleNamespace(admin_db=held, org_id=ORG)

    async def write() -> None:
        async with bound_to_request_org():
            await builtin._generate(
                tmp_path / "code",
                "s",
                "openapi",
                mapping,
                f"https://{host}/openapi.json",
                None,
                None,
                ctx,
            )

    with respx.mock(assert_all_called=False) as remote:
        asked = remote.get(f"https://{host}/openapi.json").mock(
            return_value=httpx.Response(200, json=document)
        )
        if host == A:
            await write()
            assert asked.calls[0].request.headers["authorization"] == f"Bearer {VALUE}"
        else:
            with pytest.raises(builtin.BundleRefused, match=f"{A}.*{B}"):
                await write()
            assert not asked.called
