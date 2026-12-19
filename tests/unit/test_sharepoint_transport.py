# Copyright (c) 2026 Kenneth Stott
# Canary: 9a25d6a5-97d4-46c6-a047-c36e6b20ccc4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2389 (amended 2026-12-18): sharepoint:// is a File Crawler transport. It finds a site by its
host and path and a document library by its name among the site's drives, then lists and reads
through the Microsoft Graph drive API, signed in as onedrive:// is. s3a:// is read as s3://. Graph
is answered by a recorded-shape mock handler (httpx.MockTransport)."""

# Requirements: REQ-2389
from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import unquote

import httpx
import pytest

from provisa.file_source import files_glob
from provisa.file_source.cloud_drive import SharePointFileSystem, drive_storage_options
from provisa.file_source.drive_operand import DriveCredentialsMissing
from provisa.file_source.drive_schemes import scheme_of, sign_in_scheme_of
from provisa.file_source.files_glob import remote_fs, transport_url

HOST = "contoso.sharepoint.com"
STAMP = "2026-12-18T10:00:00Z"


class _SharePoint:
    """One site (sites/hr) with two libraries; the library ``Documents`` holds ``items`` (path ->
    bytes for a file, None for a folder)."""

    def __init__(self, items: dict[str, bytes | None]) -> None:
        self.items = items
        self.site_lookups = 0
        self.drive_lookups = 0

    def _item(self, path: str) -> dict:
        data = self.items[path]
        item: dict = {
            "name": path.rsplit("/", 1)[-1] or "root",
            "lastModifiedDateTime": STAMP,
            "eTag": f'"{{{path}}},1"',
        }
        if data is None:
            item["folder"] = {"childCount": 0}
        else:
            item["file"] = {}
            item["size"] = len(data)
        return item

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer graph-token"
        raw = unquote(request.url.raw_path.decode().split("?", 1)[0])
        if raw == f"/v1.0/sites/{HOST}:/sites/hr":
            self.site_lookups += 1
            return httpx.Response(200, json={"id": "site-1"})
        if raw.startswith("/v1.0/sites/") and ":/" in raw:
            return httpx.Response(404, json={"error": {"code": "itemNotFound"}})
        if raw == "/v1.0/sites/site-1/drives":
            self.drive_lookups += 1
            drives = [{"id": "d-other", "name": "Other"}, {"id": "d-docs", "name": "Documents"}]
            return httpx.Response(200, json={"value": drives})
        prefix = "/v1.0/drives/d-docs/root"
        assert raw.startswith(prefix), raw
        rest = raw[len(prefix) :]
        if rest.startswith(":/"):
            path, _, suffix = rest[2:].partition(":")
        else:
            path, suffix = "", rest
        if path not in self.items:
            return httpx.Response(404, json={"error": {"code": "itemNotFound"}})
        if suffix == "/content":
            return httpx.Response(200, content=self.items[path])
        if suffix == "/children":
            under = f"{path}/" if path else ""
            kids = sorted(
                p for p in self.items if p.startswith(under) and p and "/" not in p[len(under) :]
            )
            return httpx.Response(200, json={"value": [self._item(p) for p in kids]})
        return httpx.Response(200, json=self._item(path))


def _site() -> _SharePoint:
    return _SharePoint(
        {
            "": None,
            "Policies": None,
            "Policies/retention.md": b"# Retention\n\nKept seven years.",
            "Policies/archive": None,
            "Policies/archive/old.md": b"# Old",
        }
    )


def _fs(site: _SharePoint) -> SharePointFileSystem:
    return SharePointFileSystem(
        token=lambda: "graph-token", client=httpx.Client(transport=httpx.MockTransport(site))
    )


def test_sharepoint_finds_the_library_by_name_lists_and_reads_once_per_site():
    site = _site()
    fs = _fs(site)
    base = f"sharepoint://{HOST}/sites/hr/Documents/Policies"
    names = sorted(fs.find(base))
    assert names == [
        f"{HOST}/sites/hr/Documents/Policies/archive/old.md",
        f"{HOST}/sites/hr/Documents/Policies/retention.md",
    ]
    assert fs.cat_file(f"{base}/retention.md") == b"# Retention\n\nKept seven years."
    assert fs.isdir(base) and not fs.isdir(f"{base}/retention.md")
    assert (site.site_lookups, site.drive_lookups) == (1, 1), "the library is found once"


def test_sharepoint_a_library_the_site_does_not_have_is_refused_by_name():
    with pytest.raises(FileNotFoundError, match="no document library named 'Missing'"):
        _fs(_site()).info(f"sharepoint://{HOST}/sites/hr/Missing/x.md")


def test_sharepoint_a_missing_file_is_file_not_found():
    with pytest.raises(FileNotFoundError):
        _fs(_site()).cat_file(f"sharepoint://{HOST}/sites/hr/Documents/none.md")


@pytest.mark.parametrize(
    "path", [f"sharepoint://{HOST}/hr/Documents", f"sharepoint://{HOST}/sites/hr", "sharepoint://"]
)
def test_sharepoint_a_path_that_names_no_library_is_refused_by_name(path):
    with pytest.raises(ValueError, match="names no document library"):
        _fs(_site()).info(path)


def test_sharepoint_is_registered_and_read_only():
    fs, path = remote_fs(
        f"sharepoint://{HOST}/sites/hr/Documents", {"token": str, "client": httpx.Client()}
    )
    assert isinstance(fs, SharePointFileSystem) and path == f"{HOST}/sites/hr/Documents"
    with pytest.raises(PermissionError, match="read-only"):
        fs.open(f"{path}/x.md", "wb")


def test_sharepoint_is_no_engine_drive_but_signs_in_as_onedrive_does(monkeypatch):
    assert scheme_of(f"sharepoint://{HOST}/sites/hr/Documents") is None
    assert sign_in_scheme_of(f"sharepoint://{HOST}/sites/hr/Documents") == "sharepoint"
    seen = {}

    def fetch(auth):
        seen["auth"] = auth
        return "graph-token"

    import provisa.api_source.caller as caller

    monkeypatch.setattr(caller, "_fetch_oauth2_token", fetch)
    source = SimpleNamespace(
        id="crawl",
        path=f"sharepoint://{HOST}/sites/hr/Documents",
        database="tid",
        username="cid",
        password="sec",
        mapping={},
    )
    opts = drive_storage_options(source)
    assert opts["token"]() == "graph-token"
    assert seen["auth"].token_url == "https://login.microsoftonline.com/tid/oauth2/v2.0/token"
    assert (seen["auth"].client_id, seen["auth"].client_secret) == ("cid", "sec")


def test_sharepoint_without_its_tenant_is_refused_naming_its_scheme():
    source = SimpleNamespace(
        id="crawl",
        path=f"sharepoint://{HOST}/s",
        database="",
        username="c",
        password="s",
        mapping={},
    )
    with pytest.raises(DriveCredentialsMissing, match=r"sharepoint:// path needs database"):
        drive_storage_options(source)


def test_s3a_is_read_as_s3(monkeypatch):
    assert transport_url("s3a://bucket/docs/a.md") == "s3://bucket/docs/a.md"
    assert transport_url("s3://bucket/a.md") == "s3://bucket/a.md"
    opened = []

    def url_to_fs(url, **options):
        opened.append((url, options))
        return "fs", url

    import fsspec

    monkeypatch.setattr(fsspec.core, "url_to_fs", url_to_fs)
    assert files_glob.remote_fs("s3a://bucket/docs", {"anon": True}) == (
        "fs",
        "s3://bucket/docs",
    )
    assert opened == [("s3://bucket/docs", {"anon": True})]
