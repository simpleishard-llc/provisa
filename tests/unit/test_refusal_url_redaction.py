# Copyright (c) 2026 Kenneth Stott
# Canary: 02ca9594-9bec-4b94-a23f-8a64d9a7fe38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1575: a refusal that names an address shows it without its credentials.

Each case raises the product's own refusal for an address that carries a login and a signature,
and reads what reaches the client: the message and the parameters it is worded from. The guard in
``test_log_url_redaction`` holds every raise this file does not reach.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

SECRET = "s3cr3t-pw-value"
_LOGIN = f"ci:{SECRET}@api.internal"
_URL = f"https://{_LOGIN}/v1/x?a=1&X-Amz-Signature={SECRET}"
_HTTP = _URL.replace("https://", "http://")
#: What of ``_URL`` a message still says.
_SHOWN = "api.internal/v1/x?a=1"
#: httpx's own client, kept from the one a test puts in its place.
_ASYNC_CLIENT = httpx.AsyncClient


def _said(act: Callable[[], Any]) -> str:
    """What the refusal ``act`` raises tells its reader: its message and its parameters."""
    with pytest.raises(Exception) as refused:
        act()
    return f"{refused.value} {getattr(refused.value, 'params', '')}"


def _answering(monkeypatch: pytest.MonkeyPatch, answer: httpx.Response) -> None:
    """Every httpx request is answered with ``answer``."""

    def transport() -> httpx.MockTransport:
        return httpx.MockTransport(
            lambda _r: httpx.Response(
                answer.status_code, content=answer.content, headers=answer.headers
            )
        )

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: _ASYNC_CLIENT(**{**kw, "transport": transport()})
    )
    for verb in ("get", "post"):
        monkeypatch.setattr(
            httpx,
            verb,
            lambda url, _verb=verb, **kw: getattr(httpx.Client(transport=transport()), _verb)(
                url, **{k: v for k, v in kw.items() if k in {"data", "headers"}}
            ),
        )


# --- refusals raised from the address alone ------------------------------------------------------


def _offer_hook_scheme() -> None:
    from provisa.core import offer_hooks

    offer_hooks.checked(offer_hooks.HookTarget(url=_URL.replace("https", "ftp"), secret="k"))


def _code_fetch_scheme() -> None:
    from provisa.codesource.install import http_get

    http_get(_HTTP, {})


def _demo_spark_scheme() -> None:
    from provisa.core.demo_spark import stream_https

    next(iter(stream_https(_HTTP)))


def _demo_spark_checksum(dest: Path) -> None:
    from provisa.core.demo_spark import download

    download(dest / "spark.tgz", url=_URL, sha256="0" * 64, stream=lambda _url: iter([b"x"]))


def _source_download_kind() -> None:
    from provisa.core.source_downloads import _kind

    _kind(_HTTP)


def _jira() -> None:
    from provisa.federation.jira import jira_site_url

    jira_site_url(SimpleNamespace(id="s", base_url=_HTTP, host=None))


def _salesforce() -> None:
    from provisa.federation.salesforce import salesforce_login_url

    salesforce_login_url(SimpleNamespace(id="s", base_url=_HTTP, host=None))


def _servicenow() -> None:
    from provisa.federation.servicenow import servicenow_instance_url

    servicenow_instance_url(SimpleNamespace(id="s", base_url=_HTTP, host=None))


def _proto_file() -> None:
    from provisa.grpc_remote.loader import load_proto

    asyncio.run(load_proto(_URL.replace("https", "ftp")))


def _odata_scheme() -> None:
    from provisa.odata_source.uri import interpret

    async def fetch(_url: str) -> tuple[int, str]:
        raise AssertionError("not reached")

    asyncio.run(interpret(_URL.replace("https", "ftp"), fetch))


def _http_processor() -> None:
    from provisa.processors.http import _default_poster

    _default_poster(_URL.replace("https", "ftp"), b"")


def _unreadable_media() -> None:
    from provisa.reference_library.extract import media_type_of_response

    media_type_of_response("image/png", _URL)


def _semantic_address() -> None:
    from provisa.api.data.resolve import parse_address

    parse_address(_URL, multitenant=False)


def _model_path() -> None:
    from provisa.core.env_files import path_of

    path_of(_URL)


@pytest.mark.parametrize(
    "act",
    [
        _offer_hook_scheme,
        _code_fetch_scheme,
        _demo_spark_scheme,
        _source_download_kind,
        _jira,
        _salesforce,
        _servicenow,
        _proto_file,
        _odata_scheme,
        _http_processor,
        _unreadable_media,
        _semantic_address,
        _model_path,
    ],
    ids=lambda act: act.__name__.strip("_"),
)
def test_a_refused_address_is_named_without_its_credentials(act: Callable[[], None]) -> None:
    said = _said(act)
    assert SECRET not in said
    assert _SHOWN in said


def test_a_checksum_refusal_names_its_address_without_its_credentials(tmp_path: Path) -> None:
    said = _said(lambda: _demo_spark_checksum(tmp_path))
    assert SECRET not in said
    assert _SHOWN in said


# --- refusals of an address that answered --------------------------------------------------------


def test_offer_hook_status_names_the_hook_without_its_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from provisa.core import offer_hooks

    _answering(monkeypatch, httpx.Response(500, text="down"))
    target = offer_hooks.HookTarget(url=_URL, secret="k")
    said = _said(lambda: asyncio.run(offer_hooks.deliver(target, {"id": "r1"})))
    assert f"the request hook at https://{_SHOWN} answered 500: down" in said
    assert SECRET not in said


def test_code_fetch_status_names_the_address_without_its_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from provisa.codesource.install import http_get

    _answering(monkeypatch, httpx.Response(404))
    said = _said(lambda: http_get(_URL, {}))
    assert f"could not fetch https://{_SHOWN}: HTTP 404" in said
    assert SECRET not in said


def test_api_answers_name_the_address_without_its_credentials() -> None:
    from provisa.api_source import caller

    page = httpx.Response(200, text="<html>", request=httpx.Request("GET", _URL))
    not_json = _said(lambda: caller._decoded(page))
    assert SECRET not in not_json
    assert _SHOWN in not_json

    async def ask() -> None:
        transport = httpx.MockTransport(lambda _r: httpx.Response(404))
        async with httpx.AsyncClient(transport=transport) as client:
            await caller._request_with_retry(client, "GET", _URL)

    not_found = _said(lambda: asyncio.run(ask()))
    assert SECRET not in not_found
    assert _SHOWN in not_found


def test_a_throttled_remote_is_named_without_its_credentials() -> None:
    from provisa.graphql_remote import executor

    body = {"errors": [{"type": "THROTTLED", "message": "slow down"}]}
    answer = httpx.Response(200, json=body, request=httpx.Request("POST", _URL))
    policy = executor.ErrorPolicy(throttled=frozenset({"THROTTLED"}))
    said = _said(lambda: executor._wait_asked(answer, policy))
    assert SECRET not in said
    assert _SHOWN in said


@pytest.mark.parametrize(
    ("status", "body"),
    [(401, {}), (500, {}), (404, {}), (200, {"schemaType": "JSON", "schema": "{}"})],
    ids=["credentials", "error", "unknown-id", "not-avro"],
)
def test_a_schema_registry_is_named_without_its_credentials(
    status: int, body: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from provisa.kafka.avro_registry import RegistrySettings, SchemaRegistry

    _answering(monkeypatch, httpx.Response(status, json=body))
    registry = SchemaRegistry(RegistrySettings(url=f"https://{_LOGIN}/registry"))
    said = _said(lambda: asyncio.run(registry.schema(7)))
    assert SECRET not in said
    assert said.count("https://api.internal/registry") == 2, "the message and its parameter"


def test_a_schema_registry_os_failure_names_the_address_without_its_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from provisa.kafka.avro_registry import RegistrySettings, SchemaRegistry

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise OSError("no route")

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: real(**{**kw, "transport": httpx.MockTransport(refuse)}),
    )
    registry = SchemaRegistry(RegistrySettings(url=f"https://{_LOGIN}/registry"))
    said = _said(lambda: asyncio.run(registry.schema(7)))
    assert SECRET not in said
    assert "OSError reaching GET https://api.internal/registry/schemas/ids/7: no route" in said


def test_an_odata_service_that_answers_nothing_is_named_without_its_credentials() -> None:
    from provisa.odata_source.uri import interpret

    async def fetch(_url: str) -> tuple[int, str]:
        return 404, ""

    said = _said(lambda: asyncio.run(interpret(_URL, fetch)))
    assert SECRET not in said
    assert "https://api.internal/v1/$metadata answered 404" in said


def test_an_oauth_endpoint_is_named_without_its_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from provisa.odata_source.auth import _token

    _answering(monkeypatch, httpx.Response(400, text="bad client"))
    auth = {"token_url": _URL, "client_id": "refusal-redaction", "client_secret": "k"}
    said = _said(lambda: _token(auth))
    assert f"https://{_SHOWN} answered 400: bad client" in said
    assert SECRET not in said


def test_a_reference_document_is_named_without_its_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from provisa.reference_library import library

    _answering(monkeypatch, httpx.Response(404))
    missing = _said(lambda: asyncio.run(library.fetch(_URL, None)))
    assert f"https://{_SHOWN} answered 404" in missing
    assert SECRET not in missing

    monkeypatch.setattr(library, "MAX_BYTES", 1)
    headers = {"content-type": "text/plain"}
    _answering(monkeypatch, httpx.Response(200, content=b"long", headers=headers))
    too_large = _said(lambda: asyncio.run(library.fetch(_URL, None)))
    assert f"https://{_SHOWN} serves more than" in too_large
    assert SECRET not in too_large


def test_a_source_download_is_named_without_its_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from provisa.core import source_downloads

    async def fetch() -> None:
        async for _chunk in source_downloads._https_chunks(_URL, None):
            pass

    _answering(monkeypatch, httpx.Response(403))
    refused = _said(lambda: asyncio.run(fetch()))
    assert f"https://{_SHOWN}: answered 403" in refused
    assert SECRET not in refused

    _answering(monkeypatch, httpx.Response(302, headers={"location": _HTTP}))
    redirected = _said(lambda: asyncio.run(fetch()))
    assert f"https://{_SHOWN}: redirected to http://{_SHOWN}, which" in redirected
    assert SECRET not in redirected

    _answering(monkeypatch, httpx.Response(302, headers={"location": _URL}))
    endless = _said(lambda: asyncio.run(fetch()))
    assert f"https://{_SHOWN}: redirected more than" in endless
    assert SECRET not in endless


# --- package registries --------------------------------------------------------------------------


def _registry(kind: str, address: str) -> Any:
    from provisa.core.package_registries import Resolved

    return Resolved(
        id="r", kind=kind, address=address, scope=None, credential="ci:token", mirror=True
    )


def test_a_python_index_is_named_without_its_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from provisa.python import install

    monkeypatch.setattr(install, "default_index", lambda found: found[0])
    index = _registry("pypi", f"https://{_LOGIN}/simple/")
    code = install.PypiCode("rates", "1.2.0")

    def fetch(files: list[dict]) -> str:
        def http(url: str, _headers: dict, **_kw: Any) -> bytes:
            return b"wheel" if url.endswith(".whl") else json.dumps({"files": files}).encode()

        return _said(lambda: install.fetch_wheel(code, [index], http, tmp_path))

    wheel = {"filename": "rates-1.2.0-py3-none-any.whl", "url": "rates-1.2.0-py3-none-any.whl"}
    absent, unhashed = fetch([]), fetch([wheel])
    tampered = fetch([{**wheel, "hashes": {"sha256": "0" * 64}}])
    assert "is not in https://api.internal/simple/" in absent
    assert "https://api.internal/simple/ gives rates-1.2.0" in unhashed
    assert "from https://api.internal/simple/rates-1.2.0-py3-none-any.whl does not" in tampered
    assert SECRET not in absent + unhashed + tampered


def test_a_cargo_index_is_named_without_its_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from provisa.rustlang import install

    monkeypatch.setattr(install, "default_registry", lambda found: found[0])
    code = install.CrateCode("rows", "1.0.0")

    def by_checksum(_url: str, _headers: dict, **_kw: Any) -> bytes:
        return json.dumps({"dl": "https://x/{sha256-checksum}"}).encode()

    for address in (f"https://{_LOGIN}/index", f"sparse+https://{_LOGIN}/index"):
        registry = _registry("cargo", address)
        said = _said(lambda: install.fetch_crate(code, [registry], by_checksum, tmp_path))
        assert SECRET not in said
        assert said.count("https://api.internal/index") == 2, "the message and its parameter"


# --- store and source connection URLs ------------------------------------------------------------


def _store(url: str) -> Callable[[], Any]:
    def act() -> None:
        from provisa.core.database import sync_store_url

        sync_store_url(url)

    return act


def _coordinator() -> None:
    from provisa.core.region_purge import _coordinator

    _coordinator(f"trino://{_LOGIN}/cat")


def _libpq() -> None:
    from sqlalchemy import make_url

    from provisa.federation.native_backend import libpq_dsn

    libpq_dsn(make_url(f"postgresql://{_LOGIN}/db?token={SECRET}"))


def _hasura() -> None:
    from provisa.hasura_v2.mapper import _connection_fields

    _connection_fields(f"postgres://{_LOGIN}:port/db")


def _pinned() -> None:
    from provisa.security.sandbox_egress import pinned_url

    pinned_url(f"https://{_LOGIN}:port/db")


def _jdbc_scheme() -> None:
    from provisa.jdbc_source.settings import backend

    backend(f"{_LOGIN}/db")


def _jdbc_malformed() -> None:
    from provisa.jdbc_source.url import _parsed

    _parsed(f"{_LOGIN}/db")


def _cloud_location() -> None:
    from provisa.federation.databricks_uc import parse_location

    parse_location(f"{_LOGIN}/db")


@pytest.mark.parametrize(
    "act",
    [
        pytest.param(_store(f"oracle://{_LOGIN}/db"), id="unsupported-store"),
        pytest.param(_store(f"postgresql+asyncpg://{_LOGIN}/db"), id="store-driver"),
        pytest.param(_store(f"{_LOGIN}/db"), id="malformed-store"),
        pytest.param(_coordinator, id="trino-coordinator"),
        pytest.param(_libpq, id="control-plane-without-port"),
        pytest.param(_hasura, id="hasura-database-url"),
        pytest.param(_pinned, id="held-org-url"),
        pytest.param(_jdbc_scheme, id="jdbc-source-scheme"),
        pytest.param(_jdbc_malformed, id="jdbc-source-malformed"),
        pytest.param(_cloud_location, id="cloud-location"),
    ],
)
def test_a_refused_connection_url_is_named_without_its_password(act: Callable[[], None]) -> None:
    said = _said(act)
    assert SECRET not in said
    assert "api.internal" in said


def test_an_unreachable_results_store_is_named_without_its_credentials() -> None:
    from provisa.executor import redirect

    config = redirect.RedirectConfig(
        enabled=True,
        threshold=1,
        bucket="b",
        endpoint_url=f"http://ci:{SECRET}@127.0.0.1:1",
        access_key="a",
        secret_key="k",
        ttl=60,
    )
    said = _said(lambda: redirect.ensure_results_bucket_sync(config))
    assert "results object store http://127.0.0.1:1 cannot provide bucket 'b'" in said
    assert SECRET not in said
