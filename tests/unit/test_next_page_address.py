# Copyright (c) 2026 Kenneth Stott
# Canary: 9320d2d9-c662-4dba-b75c-891fea850257
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A reader that follows an address its source answered (a next page, an operation, an upload) sends
the source's credential there only when it is the source's own server: same host, port and TLS."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

pytestmark = pytest.mark.unit

HOME = "https://api.source.test"
AWAY = ["https://other.test", "https://api.source.test:8443", "http://api.source.test"]
CREDENTIALS = {"Authorization": "Bearer value-1", "X-Api-Key": "value-1"}


class Hosts:
    """Every host, in-process: ``answer`` is given each request, and each is kept."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answer = lambda request: httpx.Response(404)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.answer(request)

    def carried(self) -> list[bool]:
        """For each request sent, whether the credential's value went with it."""
        return [
            "value-1" in str(sorted(r.headers.items()))
            or "Basic" in r.headers.get("authorization", "")
            or b"value-1" in r.content
            for r in self.requests
        ]


@pytest.fixture
def hosts(monkeypatch) -> Hosts:
    found = Hosts()
    for name in ("AsyncClient", "Client"):
        real = getattr(httpx, name)

        def made(*args, _real=real, **kwargs):
            return _real(*args, **{**kwargs, "transport": httpx.MockTransport(found)})

        monkeypatch.setattr(httpx, name, made)
    return found


@pytest.mark.parametrize(
    ("address", "own"),
    [
        (f"{HOME}/v2?p=2", True),
        ("https://API.source.test:443/", True),
        (f"{AWAY[0]}/v1", False),
        (f"{AWAY[1]}/v1", False),
        (f"{AWAY[2]}/v1", False),
        ("http://api.source.test:443/v1", False),
        ("https://api.source.test@other.test/v1", False),
        ("https://other.test/?https://api.source.test/", False),
        ("/v1", False),
    ],
)
def test_an_address_is_the_sources_own_server_by_scheme_host_and_port(address, own):
    from provisa.security.next_address import headers_for, same_server

    assert same_server(f"{HOME}/v1", address) is own
    headers = {**CREDENTIALS, "Accept": "application/json", "User-Agent": "Provisa"}
    told = {"Accept": "application/json", "User-Agent": "Provisa"}
    assert headers_for(f"{HOME}/v1", address, headers) == (headers if own else told)


def _two_pages(hosts: Hosts, first, last) -> None:
    hosts.answer = lambda request: last if len(hosts.requests) > 1 else first


places = pytest.mark.parametrize(
    ("place", "carried"), [(HOME, True), (HOME + ":443", True), *((a, False) for a in AWAY)]
)


@places
@pytest.mark.asyncio
async def test_an_api_sources_link_header(hosts, place, carried):
    from provisa.api_source.caller import _paginate
    from provisa.api_source.models import ApiEndpoint
    from provisa.core.paging import PaginationConfig, PaginationType

    endpoint = ApiEndpoint(
        source_id="s",
        path="/rows",
        method="GET",
        table_name="t",
        columns=[],
        pagination=PaginationConfig(type=PaginationType.link_header, max_pages=3),
    )
    _two_pages(
        hosts,
        httpx.Response(200, json=[1], headers={"link": f'<{place}/rows?p=2>; rel="next"'}),
        httpx.Response(200, json=[2]),
    )
    async with httpx.AsyncClient() as client:
        pages = await _paginate(client, endpoint, f"{HOME}/rows", {}, CREDENTIALS, None, 5.0)
    assert pages == [[1], [2]]
    assert hosts.carried() == [True, carried]


@pytest.mark.asyncio
async def test_a_link_back_to_the_source_carries_the_credential_again(hosts):
    from provisa.api_source.caller import _paginate
    from provisa.api_source.models import ApiEndpoint
    from provisa.core.paging import PaginationConfig, PaginationType

    endpoint = ApiEndpoint(
        source_id="s",
        path="/rows",
        method="GET",
        table_name="t",
        columns=[],
        pagination=PaginationConfig(type=PaginationType.link_header, max_pages=3),
    )
    links = iter([f'<{AWAY[0]}/2>; rel="next"', f'<{HOME}/3>; rel="next"', ""])
    hosts.answer = lambda _request: httpx.Response(200, json=[], headers={"link": next(links)})
    async with httpx.AsyncClient() as client:
        await _paginate(client, endpoint, f"{HOME}/rows", {}, CREDENTIALS, None, 5.0)
    assert hosts.carried() == [True, False, True]


@places
@pytest.mark.parametrize("v2", [False, True])
@pytest.mark.asyncio
async def test_an_odata_tables_next_link(hosts, place, carried, v2):
    from provisa.odata_source.reader import Capability, Request, read

    def page(rows, link):
        if v2:
            return {"d": {"results": rows, **({"__next": link} if link else {})}}
        return {"value": rows, **({"@odata.nextLink": link} if link else {})}

    _two_pages(
        hosts,
        httpx.Response(200, json=page([{"id": 1}], f"{place}/Rows?p=2")),
        httpx.Response(200, json=page([{"id": 2}], None)),
    )
    rows = await read(
        "t",
        Request(f"{HOME}/Rows", (), (), None, None, ()),
        (("id", "Edm.Int32"),),
        Capability(frozenset(), False, False),
        CREDENTIALS,
        5,
        v2=v2,
    )
    assert rows == [{"id": 1}, {"id": 2}]
    assert hosts.carried() == [True, carried]


@pytest.mark.asyncio
async def test_an_odata_tables_relative_next_link(hosts):
    from provisa.odata_source.reader import Capability, Request, read

    _two_pages(
        hosts,
        httpx.Response(200, json={"value": [{"id": 1}], "@odata.nextLink": "Rows?p=2"}),
        httpx.Response(200, json={"value": []}),
    )
    await read(
        "t",
        Request(f"{HOME}/Rows", (), (), None, None, ()),
        (("id", "Edm.Int32"),),
        Capability(frozenset(), False, False),
        CREDENTIALS,
        5,
    )
    assert hosts.carried() == [True, True]


@places
@pytest.mark.asyncio
async def test_a_service_catalogs_next_page(hosts, place, carried):
    from provisa.odata_source.brands import BRANDS, catalog_services

    _two_pages(
        hosts,
        httpx.Response(200, json={"d": {"results": [], "__next": f"{place}/catalog?p=2"}}),
        httpx.Response(200, json={"d": {"results": []}}),
    )
    assert await catalog_services(BRANDS["sap"], HOME, CREDENTIALS, None, 5) == []
    assert hosts.carried() == [True, carried]


def _trino_pages(hosts: Hosts, place: str) -> None:
    _two_pages(
        hosts,
        httpx.Response(200, json={"id": "q", "nextUri": f"{place}/v1/statement/q/1"}),
        httpx.Response(200, json={"id": "q", "data": [["s", "t", "id", "bigint"]]}),
    )


def _coordinator():
    from provisa.trino_source.code_source import Coordinator

    return Coordinator(f"{HOME}:443", "lake", "s", "reader", "${secret:trino}")


@pytest.mark.parametrize("place", [HOME, HOME + ":443"])
@pytest.mark.asyncio
async def test_a_trino_catalogs_next_page_at_its_coordinator_is_read(hosts, place):
    from provisa.trino_source.code_source import discover

    _trino_pages(hosts, place)
    assert list(await discover(_coordinator(), "value-1")) == ["t"]
    assert hosts.carried() == [True, True]


@pytest.mark.parametrize("place", AWAY)
@pytest.mark.asyncio
async def test_a_trino_catalogs_next_page_elsewhere_is_refused_by_name(hosts, place):
    from provisa.trino_source.code_source import ConfigRefused, discover

    _trino_pages(hosts, place)
    with pytest.raises(ConfigRefused) as refused:
        await discover(_coordinator(), "value-1")
    assert place in str(refused.value) and HOME in str(refused.value)
    assert "/v1/statement" not in str(refused.value)  # its path lets whoever has it read the query
    # The query left open is ended at the coordinator's own address; the other is sent nothing.
    _post, end = hosts.requests
    assert (end.method, str(end.url)) == ("DELETE", f"{HOME}/v1/statement/q/1")
    assert hosts.carried() == [True, True]


@pytest.mark.asyncio
async def test_a_trino_query_that_could_not_be_ended_is_said_beside_the_refusal(hosts):
    from provisa.trino_source.code_source import ConfigRefused, discover

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            raise httpx.ConnectError("no route", request=request)
        return httpx.Response(200, json={"id": "q", "nextUri": f"{AWAY[0]}/v1/statement/q/1"})

    hosts.answer = answer
    with pytest.raises(ConfigRefused, match="another address") as refused:
        await discover(_coordinator(), "value-1")
    assert isinstance(refused.value.__cause__, httpx.ConnectError)


@pytest.mark.parametrize("place", AWAY)
@pytest.mark.asyncio
async def test_a_trino_source_without_a_password_follows_its_next_page_elsewhere(hosts, place):
    from provisa.trino_source.code_source import discover

    _trino_pages(hosts, place)
    assert list(await discover(_coordinator(), None)) == ["t"]
    assert [str(r.url) for r in hosts.requests][1] == f"{place}/v1/statement/q/1"


# -- Power BI ---------------------------------------------------------------------------------------


def _power_bi():
    from provisa.powerbi.api import Settings

    return Settings(
        api_url=f"{HOME}/bi",
        fabric_url=f"{HOME}/fabric",
        token_url=f"{HOME}/token",
        client_id="app",
        client_secret="value-1",
        workspaces=("w",),
        activity_days=1,
    )


@pytest.mark.parametrize("place", [HOME, *AWAY])
@pytest.mark.asyncio
async def test_a_semantic_models_definition_is_polled_by_its_operations_id(hosts, place):
    from provisa.powerbi.api import definition

    answers = iter(
        [
            httpx.Response(
                202, headers={"Location": f"{place}/operations/1", "x-ms-operation-id": "1"}
            ),
            httpx.Response(200, json={"status": "Succeeded"}),
            httpx.Response(200, json={"definition": {}}),
        ]
    )
    hosts.answer = lambda _request: next(answers)

    async def pause(_seconds: float) -> None:
        return None

    async with httpx.AsyncClient() as client:
        await definition(client, _power_bi(), "value-1", "w", "m", pause)
    assert [str(r.url) for r in hosts.requests][1:] == [
        f"{HOME}/fabric/operations/1",
        f"{HOME}/fabric/operations/1/result",
    ]
    assert hosts.carried() == [True, True, True]


@pytest.mark.asyncio
async def test_a_definition_started_with_no_operation_id_is_refused_by_name(hosts):
    from provisa.powerbi.api import PowerBIRefused, definition

    hosts.answer = lambda _r: httpx.Response(202, headers={"Location": f"{AWAY[0]}/operations/1"})
    async with httpx.AsyncClient() as client:
        with pytest.raises(PowerBIRefused, match="no x-ms-operation-id"):
            await definition(client, _power_bi(), "value-1", "w", "m", None)  # type: ignore[arg-type]
    assert len(hosts.requests) == 1


def _activity_page(place: str | None, token: str | None) -> httpx.Response:
    uri = None if place is None else f"{place}/v1.0/myorg/admin/activityevents?continuationToken="
    return httpx.Response(
        200,
        json={
            "activityEventEntities": [{"Id": "1"}],
            "continuationUri": uri and f"{uri}'{token}'",
            "continuationToken": token,
            "lastResultSet": False,
        },
    )


@pytest.mark.parametrize(
    ("token", "sent"),
    [
        ("%2BRID%3A24%3D%3D%23RT%3A1", "%2BRID%3A24%3D%3D%23RT%3A1"),
        ("+RID:24==#RT:1&x", "%2BRID%3A24%3D%3D%23RT%3A1%26x"),
    ],
)
@pytest.mark.parametrize("place", [HOME, *AWAY])
@pytest.mark.asyncio
async def test_an_activity_logs_next_page_is_asked_for_by_its_token(hosts, place, token, sent):
    from provisa.powerbi.api import activity

    _two_pages(hosts, _activity_page(place, token), _activity_page(None, None))
    async with httpx.AsyncClient() as client:
        events = await activity(client, _power_bi(), "value-1", datetime(2026, 12, 26, tzinfo=UTC))
    assert len(events) == 2
    _first, following = hosts.requests
    assert str(following.url).replace("%27", "'") == (
        f"{HOME}/bi/admin/activityevents?continuationToken='{sent}'"
    )
    assert hosts.carried() == [True, True]


@pytest.mark.asyncio
async def test_an_activity_log_with_a_next_page_and_no_token_is_refused_not_cut(hosts):
    from provisa.powerbi.api import PowerBIRefused, activity

    page = {"activityEventEntities": [], "continuationUri": f"{AWAY[0]}/2"}
    hosts.answer = lambda _r: httpx.Response(200, json=page)
    async with httpx.AsyncClient() as client:
        with pytest.raises(PowerBIRefused, match="no continuationToken"):
            await activity(client, _power_bi(), "value-1", datetime(2026, 12, 26, tzinfo=UTC))
    assert len(hosts.requests) == 1


@pytest.mark.parametrize("status", [302, 307, 308])
@pytest.mark.asyncio
async def test_a_service_principals_sign_in_follows_no_redirect(hosts, status):
    from provisa.powerbi.api import PowerBIRefused
    from provisa.powerbi.code_source import read_snapshot

    hosts.answer = lambda _request: httpx.Response(status, headers={"location": f"{AWAY[0]}/token"})
    with pytest.raises(PowerBIRefused, match=f"sign-in .* answered {status}"):
        await read_snapshot("s", _power_bi(), datetime(2026, 12, 26, tzinfo=UTC))
    assert [r.url.host for r in hosts.requests] == ["api.source.test"]


# -- Microsoft Graph --------------------------------------------------------------------------------


def _graph():
    from provisa.microsoft365.graph import Graph, http_send

    return Graph(http_send(httpx.Client()), lambda: "value-1")


def test_a_graph_collections_next_page_is_read(hosts):
    from provisa.microsoft365.graph import BASE_URL

    _two_pages(
        hosts,
        httpx.Response(200, json={"value": [1], "@odata.nextLink": f"{BASE_URL}/users?p=2"}),
        httpx.Response(200, json={"value": [2]}),
    )
    assert list(_graph().pages("/users")) == [[1], [2]]
    assert hosts.carried() == [True, True]


@pytest.mark.parametrize("place", ["https://other.test/v1.0", "http://graph.microsoft.com/v1.0"])
def test_a_graph_collections_next_page_elsewhere_is_not_followed(hosts, place):
    _two_pages(
        hosts,
        httpx.Response(200, json={"value": [1], "@odata.nextLink": f"{place}/users?p=2"}),
        httpx.Response(200, json={"value": [2]}),
    )
    with pytest.raises(ValueError, match="does not lead to Microsoft Graph"):
        list(_graph().pages("/users"))
    assert len(hosts.requests) == 1


@pytest.mark.parametrize(
    ("place", "carried"), [("https://graph.microsoft.com", True), ("https://other.test", False)]
)
def test_a_drive_folders_next_page(hosts, place, carried):
    from provisa.file_source.cloud_drive import OneDriveFileSystem

    drive = OneDriveFileSystem(token=lambda: "value-1", client=httpx.Client())
    _two_pages(
        hosts,
        httpx.Response(200, json={"value": [], "@odata.nextLink": f"{place}/v1.0/children?p=2"}),
        httpx.Response(200, json={"value": []}),
    )
    assert list(drive._children("ana@contoso.com/Reports")) == []
    assert hosts.carried() == [True, carried]


@places
@pytest.mark.asyncio
async def test_a_unified_catalog_listings_next_page(hosts, place, carried):
    from provisa.api.metadata_export.purview import PurviewExport

    _two_pages(
        hosts,
        httpx.Response(200, json={"value": [1], "nextLink": f"{place}/terms?p=2"}),
        httpx.Response(200, json={"value": [2]}),
    )
    async with httpx.AsyncClient() as client:
        items = await PurviewExport._paged(
            SimpleNamespace(),  # type: ignore[arg-type]  # it reads nothing of the exporter
            client,
            CREDENTIALS,
            f"{HOME}/terms",
        )
    assert items == [1, 2]
    assert hosts.carried() == [True, carried]


# -- a refusal elsewhere ----------------------------------------------------------------------------


def _says_withheld(refused: Exception, place: str, *, fixed: bool = False) -> None:
    """The refusal says the credential did not go with the request, why, and what to set."""
    said = str(refused)
    assert "was withheld" in said and f"{place} is not" in said and HOME in said, said
    assert ("set the configured address" in said) is not fixed and "value-1" not in said, said


def _refusing_elsewhere(hosts: Hosts, first: httpx.Response, status: int) -> None:
    """The source answers ``first``; the server it names refuses a request with no credential."""
    refusal = httpx.Response(status, json={"error": {"message": "sign in"}})
    hosts.answer = lambda request: (
        first if len(hosts.requests) == 1 else httpx.Response(status, content=refusal.content)
    )


def _api_endpoint():
    from provisa.api_source.models import ApiEndpoint
    from provisa.core.paging import PaginationConfig, PaginationType

    return ApiEndpoint(
        source_id="s",
        path="/rows",
        method="GET",
        table_name="t",
        columns=[],
        pagination=PaginationConfig(type=PaginationType.link_header, max_pages=3),
    )


async def _read_api(headers):
    from provisa.api_source.caller import _paginate

    async with httpx.AsyncClient() as client:
        await _paginate(client, _api_endpoint(), f"{HOME}/rows", {}, headers, None, 5.0)


async def _read_odata(headers):
    from provisa.odata_source.reader import Capability, Request, read

    request = Request(f"{HOME}/Rows", (), (), None, None, ())
    capability = Capability(frozenset(), False, False)
    await read("t", request, (("id", "Edm.Int32"),), capability, headers, 5)


async def _read_catalog(headers):
    from provisa.odata_source.brands import BRANDS, catalog_services

    await catalog_services(BRANDS["sap"], HOME, headers, None, 5)


async def _read_unified_catalog(headers):
    from provisa.api.metadata_export.purview import PurviewExport

    async with httpx.AsyncClient() as client:
        await PurviewExport._paged(
            SimpleNamespace(),  # type: ignore[arg-type]  # it reads nothing of the exporter
            client,
            headers,
            f"{HOME}/terms",
        )


READS = {
    "api": (_read_api, lambda link: ([], {"link": f'<{link}>; rel="next"'})),
    "odata": (_read_odata, lambda link: ({"value": [], "@odata.nextLink": link}, {})),
    "catalog": (_read_catalog, lambda link: ({"d": {"results": [], "__next": link}}, {})),
    "purview": (_read_unified_catalog, lambda link: ({"value": [], "nextLink": link}, {})),
}


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("place", AWAY)
@pytest.mark.parametrize("kind", READS)
@pytest.mark.asyncio
async def test_a_page_elsewhere_that_asks_for_the_credential_says_it_was_withheld(
    hosts, kind, place, status
):
    read, first = READS[kind]
    body, headers = first(f"{place}/p?p=2")
    _refusing_elsewhere(hosts, httpx.Response(200, json=body, headers=headers), status)
    with pytest.raises(Exception, match=str(status)) as refused:
        await read(CREDENTIALS)
    _says_withheld(refused.value, place, fixed=kind == "purview")  # one public address
    assert hosts.carried() == [True, False]


@pytest.mark.parametrize(
    ("place", "status", "headers"),
    [(HOME, 401, CREDENTIALS), (AWAY[0], 400, CREDENTIALS), (AWAY[0], 401, {})],
)
@pytest.mark.parametrize("kind", READS)
@pytest.mark.asyncio
async def test_a_page_refused_for_another_reason_says_nothing_of_a_credential(
    hosts, kind, place, status, headers
):
    """At the source's own server, for another status, and where the source has no credential."""
    read, first = READS[kind]
    body, answered = first(f"{place}/p?p=2")
    _refusing_elsewhere(hosts, httpx.Response(200, json=body, headers=answered), status)
    with pytest.raises(Exception, match=str(status)) as refused:
        await read(headers)
    assert "withheld" not in str(refused.value)


@pytest.mark.asyncio
async def test_a_publish_names_the_credential_withheld_from_a_page_elsewhere(hosts):
    """The publish's report words a refusal itself, from the answer: what was withheld is in it."""
    from provisa.api.metadata_export import purview

    page = {"value": [], "nextLink": f"{AWAY[0]}/terms?p=2"}
    _refusing_elsewhere(hosts, httpx.Response(200, json=page), 401)
    with pytest.raises(httpx.HTTPStatusError) as refused:
        await _read_unified_catalog(CREDENTIALS)
    said = purview._refusal(refused.value)
    assert said.startswith("HTTP 401: ") and "sign in" in said and "was withheld" in said


def test_a_release_asset_refused_where_it_is_redirected_says_nothing_of_a_credential(
    hosts, monkeypatch
):
    from provisa.runtime_deps import github_release as gh

    monkeypatch.setenv("GITHUB_TOKEN", "value-1")
    asset = "https://api.github.com/asset/1"
    monkeypatch.setattr(gh, "_listings", {("o/r", "v1"): {"a": asset}})
    hosts.answer = lambda request: (
        httpx.Response(302, headers={"location": f"{AWAY[0]}/signed"})
        if request.url.host == "api.github.com"
        else httpx.Response(403)
    )
    with (
        pytest.raises(gh.ReleaseAssetHTTPError, match="403") as refused,
        gh._open(gh.ReleaseAsset("o/r", "v1", "a")),
    ):
        pass
    assert "withheld" not in str(refused.value)


def test_a_drive_folders_next_page_elsewhere_says_the_credential_was_withheld(hosts):
    from provisa.file_source.cloud_drive import OneDriveFileSystem

    drive = OneDriveFileSystem(token=lambda: "value-1", client=httpx.Client())
    page = {"value": [], "@odata.nextLink": f"{AWAY[0]}/v1.0/children?p=2"}
    _refusing_elsewhere(hosts, httpx.Response(200, json=page), 401)
    with pytest.raises(httpx.HTTPStatusError, match="was withheld") as refused:
        list(drive._children("ana@contoso.com/Reports"))
    assert AWAY[0] in str(refused.value) and "https://graph.microsoft.com" in str(refused.value)


def test_a_release_asset_elsewhere_says_the_credential_was_withheld(hosts, monkeypatch):
    from provisa.runtime_deps import github_release as gh

    monkeypatch.setenv("GITHUB_TOKEN", "value-1")
    monkeypatch.setattr(gh, "_listings", {("o/r", "v1"): {"a": f"{AWAY[0]}/asset/1"}})
    hosts.answer = lambda _request: httpx.Response(401)
    with (
        pytest.raises(gh.ReleaseAssetHTTPError, match="was withheld"),
        gh._open(gh.ReleaseAsset("o/r", "v1", "a")),
    ):
        pass
    assert hosts.carried() == [False]


@pytest.mark.parametrize("place", [HOME, AWAY[0]])
def test_a_package_file_elsewhere_says_the_credential_was_withheld(hosts, monkeypatch, place):
    from provisa.codesource.bundle import BundleRefused
    from provisa.codesource.install import get_answered, http_get

    def fetched(url, *, headers, **_given):
        return httpx.Client().get(url, headers=headers)  # in-process: the fixture's client

    monkeypatch.setattr(httpx, "get", fetched)
    hosts.answer = lambda _request: httpx.Response(401)
    with pytest.raises(BundleRefused, match="HTTP 401") as refused:
        get_answered(http_get, f"{HOME}/index", f"{place}/p.whl", CREDENTIALS, None)
    assert refused.value.code == "codesource.fetch_failed"
    if place == HOME:
        assert "withheld" not in str(refused.value)
    else:
        _says_withheld(refused.value, place)


# -- registries -------------------------------------------------------------------------------------


def _signed_in(hosts: Hosts, upload: str, realm: str = f"{HOME}/token") -> None:
    """A registry that challenges every request without its token, and so does any other host."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return httpx.Response(200, json={"token": "value-1"})
        if request.headers.get("authorization") != "Bearer value-1":
            challenge = f'Bearer realm="{realm}",service="s"'
            return httpx.Response(401, headers={"www-authenticate": challenge})
        if request.method == "HEAD":
            return httpx.Response(404)
        if request.method == "POST":
            return httpx.Response(202, headers={"location": upload})
        return httpx.Response(201)

    hosts.answer = answer


def _elsewhere(hosts: Hosts) -> list[bool]:
    return [
        carried
        for request, carried in zip(hosts.requests, hosts.carried(), strict=True)
        if request.url.copy_with(raw_path=b"/") != httpx.URL(HOME + "/")
    ]


@pytest.mark.parametrize("upload", ["/v2/up/1", f"{HOME}/v2/up/1"])
def test_an_image_is_uploaded_where_its_registry_says(hosts, upload):
    from provisa.codesource.oci import Registry

    _signed_in(hosts, upload)
    registry = Registry("api.source.test", "bot", "value-1")
    registry._push("r", "t", [("sha256:0", b"layer")], b"{}")
    (put,) = [r for r in hosts.requests if r.url.path == "/v2/up/1"]
    assert put.headers["authorization"] == "Bearer value-1"


@pytest.mark.parametrize("place", AWAY)
def test_an_image_upload_elsewhere_is_sent_without_the_sign_in(hosts, place):
    from provisa.codesource.oci import ImageRefused, Registry

    _signed_in(hosts, f"{place}/v2/up/1")
    registry = Registry("api.source.test", "bot", "value-1")
    with pytest.raises(ImageRefused, match="HTTP 401") as refused:
        registry._push("r", "t", [("sha256:0", b"layer")], b"{}")
    _says_withheld(refused.value, place)
    assert _elsewhere(hosts) == [False]


@pytest.mark.parametrize("place", AWAY)
def test_a_demo_bundle_upload_elsewhere_is_sent_without_the_sign_in(hosts, place):
    from provisa.core.demo_bundles import BundleError, Registry

    _signed_in(hosts, f"{place}/up/1")
    registry = Registry(f"{HOME}/acme", credentials=("bot", "value-1"))
    with pytest.raises(BundleError, match="HTTP 401") as refused:
        registry._put_blob("d", b"layer")
    _says_withheld(refused.value, place)
    assert _elsewhere(hosts) == [False]


def test_a_demo_bundles_tag_list_reads_its_next_page(hosts):
    from provisa.core.demo_bundles import Registry

    links = iter(['</v2/p2>; rel="next"', f'<{AWAY[0]}/p3>; rel="next"', ""])
    hosts.answer = lambda _r: httpx.Response(200, json={"tags": []}, headers={"link": next(links)})
    registry = Registry(f"{HOME}/acme")
    registry._tokens[registry._scope("pull")] = "value-1"
    assert registry.versions("d") == []
    assert hosts.carried() == [True, True, False]


@pytest.mark.parametrize("kind", ["image", "bundle"])
def test_a_registrys_sign_in_stays_on_tls_and_follows_no_redirect(hosts, kind):
    from provisa.codesource.oci import ImageRefused
    from provisa.codesource.oci import Registry as Images
    from provisa.core.demo_bundles import BundleError
    from provisa.core.demo_bundles import Registry as Bundles

    def sign_in():
        if kind == "image":
            Images("api.source.test", "bot", "value-1").manifest("r", "t")
        else:
            Bundles(f"{HOME}/acme", credentials=("bot", "value-1")).exists("d", "t")

    refused = ImageRefused if kind == "image" else BundleError
    _signed_in(hosts, "", realm="http://bot:pw-9@auth.source.test/token?a=1&api_key=pw-9")
    with pytest.raises(refused, match=r"http://auth\.source\.test/token\?a=1$"):
        sign_in()
    assert {r.url.host for r in hosts.requests} == {"api.source.test"}

    def moved(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return httpx.Response(307, headers={"location": f"{AWAY[0]}/token"})
        challenge = f'Bearer realm="{HOME}/token"'
        return httpx.Response(401, headers={"www-authenticate": challenge})

    hosts.answer = moved
    with pytest.raises(refused, match="307"):
        sign_in()
    assert {r.url.host for r in hosts.requests} == {"api.source.test"}


# -- packages ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("place", "carried"), [("https://api.github.com", True), ("https://other.test", False)]
)
def test_a_releases_assets_are_listed_and_fetched(hosts, monkeypatch, place, carried):
    from provisa.runtime_deps import github_release as gh

    monkeypatch.setenv("GITHUB_TOKEN", "value-1")
    monkeypatch.setattr(gh, "_listings", {})

    def answer(request: httpx.Request) -> httpx.Response:
        if "/tags/" in request.url.path:
            return httpx.Response(200, json={"assets_url": f"{place}/assets"})
        if request.url.path == "/assets" and "page" not in request.url.params:
            link = f'<{place}/assets?page=2>; rel="next"'
            return httpx.Response(200, json=[], headers={"link": link})
        if request.url.path == "/assets":
            return httpx.Response(200, json=[{"name": "a", "url": f"{place}/asset/1"}])
        return httpx.Response(200, content=b"x")

    hosts.answer = answer
    with gh._open(gh.ReleaseAsset("o/r", "v1", "a")) as response:
        assert response.read() == b"x"
    assert hosts.carried() == [True, carried, carried, carried]


@places
def test_a_crate_file_where_its_index_says(monkeypatch, tmp_path, place, carried):
    from provisa.codesource.bundle import BundleRefused
    from provisa.core.package_registries import Resolved
    from provisa.rustlang import install

    registry = Resolved("r", "cargo", f"sparse+{HOME}/index/", None, "value-1", True)
    monkeypatch.setattr(install, "default_registry", lambda _registries: registry)
    monkeypatch.setattr(install, "unpack", lambda *_args: None)
    sent: list[bool] = []

    def http(_url: str, headers: dict[str, str]) -> bytes:
        sent.append("value-1" in headers.values())
        return json.dumps({"dl": f"{place}/crates"}).encode()

    with pytest.raises(BundleRefused, match="holds no Cargo.toml"):
        install.fetch_crate(install.CrateCode("serde", "1.0.0"), [registry], http, tmp_path)
    assert sent == [True, carried]


def test_a_query_keyed_sources_next_page_is_its_link_whole(hosts):
    """A key sent in the query is not added to the address the answer gave."""
    import asyncio

    from provisa.api_source.caller import _paginate
    from provisa.api_source.models import ApiEndpoint
    from provisa.core.paging import PaginationConfig, PaginationType

    endpoint = ApiEndpoint(
        source_id="s",
        path="/rows",
        method="GET",
        table_name="t",
        columns=[],
        pagination=PaginationConfig(type=PaginationType.link_header, max_pages=3),
    )
    _two_pages(
        hosts,
        httpx.Response(200, json=[1], headers={"link": f'<{AWAY[0]}/rows?p=2>; rel="next"'}),
        httpx.Response(200, json=[2]),
    )

    async def read():
        async with httpx.AsyncClient() as client:
            return await _paginate(
                client, endpoint, f"{HOME}/rows", {"key": "value-1"}, {}, None, 5.0
            )

    assert asyncio.run(read()) == [[1], [2]]
    assert [str(r.url) for r in hosts.requests] == [
        f"{HOME}/rows?key=value-1",
        f"{AWAY[0]}/rows?p=2",
    ]


@places
def test_an_npm_tarball_where_its_registry_says(monkeypatch, tmp_path, place, carried):
    import base64
    import hashlib

    from provisa.core.package_registries import Resolved
    from provisa.node import install

    registry = Resolved("r", "npm", f"{HOME}/", None, "value-1", True)
    monkeypatch.setattr(install, "unpack", lambda *_args: tmp_path)
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(b"x").digest()).decode()
    dist = {"tarball": f"{place}/p/-/p-1.0.0.tgz", "integrity": integrity}
    sent: list[bool] = []

    def http(url: str, headers: dict[str, str]) -> bytes:
        sent.append("Authorization" in headers)
        return (
            b"x" if ".tgz" in url else json.dumps({"versions": {"1.0.0": {"dist": dist}}}).encode()
        )

    install.fetch_npm(install.NpmCode("p", "1.0.0"), [registry], http, tmp_path)
    assert sent == [True, carried]


@pytest.mark.parametrize(
    ("place", "carried"),
    [(HOME, True), (HOME + ":443", True), (AWAY[0], False), (AWAY[1], False)],
)
def test_a_wheel_where_its_index_says(monkeypatch, tmp_path, place, carried):
    import hashlib

    from provisa.core.package_registries import Resolved
    from provisa.python import install

    index = Resolved("i", "pypi", f"{HOME}/simple/", None, "value-1", True)
    monkeypatch.setattr(install, "unpack", lambda *_args: tmp_path)
    name = "rates-1.2.0-py3-none-any.whl"
    listed = {
        "filename": name,
        "url": f"{place}/files/{name}",
        "hashes": {"sha256": hashlib.sha256(b"x").hexdigest()},
    }
    sent: list[bool] = []

    def http(url: str, headers: dict[str, str]) -> bytes:
        sent.append("Authorization" in headers)
        return b"x" if url.endswith(".whl") else json.dumps({"files": [listed]}).encode()

    install.fetch_wheel(install.PypiCode("rates", "1.2.0"), [index], http, tmp_path)
    assert sent == [True, carried]
