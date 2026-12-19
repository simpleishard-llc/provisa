# Copyright (c) 2026 Kenneth Stott
# Canary: 3f9a6d21-8b4e-4c57-a0d3-6e1f2b8c94a7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2185 (amended 2026-12-19): a Markdown document read from a file mount -- a folder or Crawler
collection, or a files source -- that Provisa can write to is edited in the written document's
editor. Saving writes the edited Markdown back to the file at its address through the transport,
sign-in and egress rule that read it, then indexes it again and looks for its terms. A file on a
mount that is not written to (a drive's read-only sign-in, a directory Provisa cannot write, a
store that refuses the write), a fetched web page, a GitHub repository's file and a file that is
not Markdown stay read-only and say why. A file that changed at its source since its editor opened
it is not overwritten: the save is refused naming the conflict. Remote transports are answered by
a fake filesystem standing in for fsspec's.

OneDrive, SharePoint and Google Drive files are written back when the source's sign-in may write
them: Microsoft Graph's PUT with If-Match on the item's eTag, the Drive API's files.update once the
file's version is checked again. The drive APIs are answered by fakes (httpx.MockTransport)
behind the real filesystems and sign-in path.

Also: an uploaded .md file that holds text indexes -- one whose only text is its headings, and one
that opens with a byte order mark."""

# Requirements: REQ-2185

from __future__ import annotations

import hashlib
import os
import types
from typing import Any, cast
from urllib.parse import parse_qs, unquote, urlparse

import httpx
import pytest
from fastapi import Request
from sqlalchemy import insert

from provisa.api.admin import reference_library_router as router
from provisa.api.admin import term_finding_router as finding
from provisa.api.errors import ApiError
from provisa.core.schema_org import domains
from provisa.file_source import files_glob
from provisa.file_source.files_glob import transport_url
from provisa.reference_library import extract, folders, readers, store

SCHEMA = "org_default"
POLICY = "# Client policy\n\nA Client holds an account.\n"
EDITED = "# Client policy\n\nA Client holds an account.\n\n## Settlement\n\nSettlement is final.\n"


# -- an uploaded .md file that holds text indexes -------------------------------------------------


@pytest.mark.parametrize(
    ("data", "sections"),
    [
        (b"# test\n", [("test", ["test"])]),
        (b"# Test\n## Sub\n", [("Test", ["Test"]), ("Sub", ["Sub"])]),
        (b"\xef\xbb\xbf# Test\n\nbody\n", [("Test", ["body"])]),
        ("# Test\n\nbody\n".encode("utf-16"), [("Test", ["body"])]),
    ],
    ids=["one-heading", "headings-only", "utf8-bom", "utf16-bom"],
)
def test_a_markdown_file_that_holds_text_is_read(data, sections):
    document = extract.read(data, extract.MARKDOWN, "test.md")

    assert [(s.heading, s.paragraphs) for s in document.sections] == sections


def test_a_markdown_file_of_blank_lines_holds_no_text():
    with pytest.raises(extract.UnreadableDocument, match="'test.md' holds no text"):
        extract.read(b"\n  \n", extract.MARKDOWN, "test.md")


# -- the API, over a folder on each transport -----------------------------------------------------


def _request() -> Request:
    return cast(
        "Request",
        types.SimpleNamespace(
            state=types.SimpleNamespace(
                identity=types.SimpleNamespace(user_id="alice", roles=[], acting_roles=[]),
                active_org_id="default",
            )
        ),
    )


@pytest.fixture
def db(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
        c.execute(insert(domains).values(id="sales", description=""))
    return control_plane.org()


@pytest.fixture
def api(db, monkeypatch):
    """The API with its background work held: each job runs when the test says."""
    jobs: list[Any] = []
    found: list[tuple[int, str, str | None]] = []
    refreshed: list[tuple[int, set[str]]] = []
    monkeypatch.setattr(router, "_pool", lambda: db)
    monkeypatch.setattr(finding, "_pool", lambda: db)
    monkeypatch.setattr(router, "_guard", lambda request: "default")
    monkeypatch.setattr(router, "_read_scope", lambda request: None)
    monkeypatch.setattr(router, "_org_of", lambda request: "default")
    monkeypatch.setattr(router, "_acting_role", lambda request: "steward")
    monkeypatch.setattr(router, "_launch", jobs.append)
    monkeypatch.setattr(router, "_require_writes", lambda request, domains: None)

    async def refresh(document_id, before):
        refreshed.append((document_id, set(before)))

    monkeypatch.setattr(router.domain_tables, "refresh_document", refresh)

    async def find_terms_in(pool, document, role, started_by):
        found.append((document.id, role, started_by))

    monkeypatch.setattr(finding, "find_terms_in", find_terms_in)
    yield types.SimpleNamespace(db=db, jobs=jobs, found=found, refreshed=refreshed)
    for job in jobs:
        job.close()


async def _run_jobs(api) -> None:
    while api.jobs:
        await api.jobs.pop(0)


async def _crawled(api, uri: str, glob: str = "*.md") -> dict[str, dict]:
    """The folder at ``uri`` added through the API and scanned: its documents by path."""
    added = await router.add_collection(
        {"kind": "folder", "uri": uri, "glob": glob, "domains": ["sales"]}, _request()
    )
    await _run_jobs(api)
    detail = await router.get_collection(added["id"], _request())
    assert detail["scan_status"] == "ready", detail["scan_error"]
    api.found.clear()
    api.refreshed.clear()
    return {d["member_path"]: d for d in detail["document_list"]}


async def _sections(document_id: int) -> list[str | None]:
    detail = await router.get_document(document_id, _request())
    return [p["section"] for p in detail["passage_list"]]


# -- a local folder ---------------------------------------------------------------------------


async def test_a_markdown_file_in_a_writable_local_folder_is_edited_and_written_back(api, tmp_path):
    (tmp_path / "policy.md").write_text(POLICY)
    [doc] = (await _crawled(api, f"file://{tmp_path}")).values()

    detail = await router.get_document(doc["id"], _request())
    assert (detail["editable"], detail["read_only_reason"]) == (True, None)
    opened = await router.open_markdown(doc["id"], _request())
    assert opened["markdown"] == POLICY and opened["stamp"]

    saved = await router.edit_markdown(
        doc["id"], {"markdown": EDITED, "stamp": opened["stamp"]}, _request()
    )

    assert (tmp_path / "policy.md").read_text() == EDITED
    assert saved["replaced_at"] is not None and saved["stamp"] != opened["stamp"]
    assert await _sections(doc["id"]) == ["Client policy", "Settlement"]
    assert api.refreshed == [(doc["id"], {"sales"})]
    await _run_jobs(api)
    assert api.found == [(doc["id"], "steward", "alice")]
    again = await router.open_markdown(doc["id"], _request())
    assert (again["markdown"], again["stamp"]) == (EDITED, saved["stamp"])


async def test_a_rescan_after_the_save_finds_the_file_as_it_was_written(api, tmp_path):
    (tmp_path / "policy.md").write_text(POLICY)
    [doc] = (await _crawled(api, f"file://{tmp_path}")).values()
    opened = await router.open_markdown(doc["id"], _request())
    await router.edit_markdown(
        doc["id"], {"markdown": EDITED, "stamp": opened["stamp"]}, _request()
    )

    done = await router.rescan_collection(doc["collection_id"], _request())
    await _run_jobs(api)

    report = (await router.get_collection(done["id"], _request()))["scan_report"]
    assert (report["changed"], report["unchanged"], report["read"]) == (0, 1, 0)


async def test_a_file_changed_at_its_source_since_it_was_opened_is_not_overwritten(api, tmp_path):
    path = tmp_path / "policy.md"
    path.write_text(POLICY)
    [doc] = (await _crawled(api, f"file://{tmp_path}")).values()
    opened = await router.open_markdown(doc["id"], _request())
    path.write_text("# Client policy\n\nChanged by someone else.\n")
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 5_000_000_000))

    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(
            doc["id"], {"markdown": EDITED, "stamp": opened["stamp"]}, _request()
        )

    assert (refused.value.status_code, refused.value.code) == (
        409,
        "reference_library.source_changed",
    )
    assert "changed at its source" in str(refused.value.detail)
    assert "Changed by someone else" in path.read_text()
    assert await _sections(doc["id"]) == ["Client policy"]
    assert api.found == [] and api.refreshed == []


async def test_a_save_without_the_stamp_it_was_opened_at_is_refused(api, tmp_path):
    (tmp_path / "policy.md").write_text(POLICY)
    [doc] = (await _crawled(api, f"file://{tmp_path}")).values()

    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(doc["id"], {"markdown": EDITED}, _request())

    assert refused.value.status_code == 400
    assert "stamp" in str(refused.value.detail)
    assert (tmp_path / "policy.md").read_text() == POLICY


async def test_a_file_provisa_cannot_write_stays_read_only_and_says_why(api, tmp_path):
    path = tmp_path / "policy.md"
    path.write_text(POLICY)
    [doc] = (await _crawled(api, f"file://{tmp_path}")).values()
    path.chmod(0o444)
    if os.access(path, os.W_OK):  # a superuser writes a read-only file
        pytest.fail("this test needs a user that a read-only file refuses; not run as root")
    try:
        detail = await router.get_document(doc["id"], _request())
        assert detail["editable"] is False
        assert "cannot be written" in detail["read_only_reason"]
        opened = await router.open_markdown(doc["id"], _request())
        assert opened["editable"] is False and opened["markdown"] is None
        with pytest.raises(ApiError) as refused:
            await router.edit_markdown(doc["id"], {"markdown": EDITED, "stamp": "x"}, _request())
        assert (refused.value.status_code, refused.value.code) == (
            409,
            "reference_library.read_only",
        )
        assert path.read_text() == POLICY
    finally:
        path.chmod(0o644)


async def test_a_file_that_is_not_markdown_stays_read_only(api, tmp_path):
    (tmp_path / "notes.txt").write_text("A Client holds an account.\n")
    [doc] = (await _crawled(api, f"file://{tmp_path}", glob="*.txt")).values()

    detail = await router.get_document(doc["id"], _request())

    assert detail["editable"] is False
    assert "only a Markdown file" in detail["read_only_reason"]
    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(doc["id"], {"markdown": EDITED, "stamp": "x"}, _request())
    assert refused.value.code == "reference_library.read_only"


async def test_an_empty_save_is_refused_before_the_file_is_written(api, tmp_path):
    (tmp_path / "policy.md").write_text(POLICY)
    [doc] = (await _crawled(api, f"file://{tmp_path}")).values()
    opened = await router.open_markdown(doc["id"], _request())

    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(
            doc["id"], {"markdown": "  \n", "stamp": opened["stamp"]}, _request()
        )

    assert refused.value.status_code == 400
    assert (tmp_path / "policy.md").read_text() == POLICY


# -- remote transports ------------------------------------------------------------------------


class _Store:
    """Files on remote transports by their full address; :meth:`remote_fs` stands in for
    files_glob.remote_fs. ``refuses`` are the schemes whose store refuses a write."""

    def __init__(self, files: dict[str, bytes], refuses: frozenset[str] = frozenset()) -> None:
        self.files = files
        self.refuses = refuses
        self.written: list[str] = []

    def remote_fs(self, url: str, options: Any) -> tuple[Any, str]:
        scheme, path = transport_url(url).split("://", 1)
        return _FakeFs(self, scheme), path


class _FakeFs:
    def __init__(self, held: _Store, scheme: str) -> None:
        self.held = held
        self.scheme = scheme

    def _address(self, path: str) -> str:
        return f"{self.scheme}://{path}"

    def _under(self, base: str) -> dict[str, bytes]:
        prefix = self._address(f"{base.rstrip('/')}/")
        return {k: v for k, v in self.held.files.items() if k.startswith(prefix)}

    def _info(self, data: bytes) -> dict:
        return {"type": "file", "size": len(data), "ETag": hashlib.sha256(data).hexdigest()}

    def isdir(self, path: str) -> bool:
        return bool(self._under(path))

    def find(self, base: str, detail: bool = True) -> dict[str, dict]:
        return {k.split("://", 1)[1]: self._info(v) for k, v in self._under(base).items()}

    def info(self, path: str) -> dict:
        address = self._address(path)
        if address not in self.held.files:
            raise FileNotFoundError(address)
        return self._info(self.held.files[address])

    def cat_file(self, path: str) -> bytes:
        address = self._address(path)
        if address not in self.held.files:
            raise FileNotFoundError(address)
        return self.held.files[address]

    def pipe_file(self, path: str, value: bytes) -> None:
        address = self._address(path)
        if self.scheme in self.held.refuses:
            raise PermissionError(f"Access Denied writing {address}")
        self.held.files[address] = value
        self.held.written.append(address)


WRITABLE = [
    "s3://bucket/docs",
    "s3a://bucket/docs",
    "sftp://u@files.example.com/docs",
    "ftp://files.example.com/docs",
]


def _remote(monkeypatch, root: str, **kw: Any) -> _Store:
    held = _Store({f"{transport_url(root)}/policy.md": POLICY.encode()}, **kw)
    monkeypatch.setattr(files_glob, "remote_fs", held.remote_fs)
    from provisa.file_source import cloud_drive

    monkeypatch.setattr(cloud_drive, "drive_storage_options", lambda source: {"token": "t"})
    return held


@pytest.mark.parametrize("root", WRITABLE)
async def test_a_markdown_file_on_a_store_is_written_back_through_its_transport(
    api, monkeypatch, root
):
    held = _remote(monkeypatch, root)
    [doc] = (await _crawled(api, root)).values()

    opened = await router.open_markdown(doc["id"], _request())
    assert (opened["editable"], opened["markdown"]) == (True, POLICY)
    await router.edit_markdown(
        doc["id"], {"markdown": EDITED, "stamp": opened["stamp"]}, _request()
    )

    address = f"{transport_url(root)}/policy.md"
    assert held.written == [address] and held.files[address] == EDITED.encode()
    assert await _sections(doc["id"]) == ["Client policy", "Settlement"]
    await _run_jobs(api)
    assert api.found == [(doc["id"], "steward", "alice")]


@pytest.mark.parametrize("root", WRITABLE)
async def test_a_file_changed_on_its_store_since_it_was_opened_is_not_overwritten(
    api, monkeypatch, root
):
    held = _remote(monkeypatch, root)
    [doc] = (await _crawled(api, root)).values()
    opened = await router.open_markdown(doc["id"], _request())
    address = f"{transport_url(root)}/policy.md"
    held.files[address] = b"# Client policy\n\nChanged by someone else.\n"

    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(
            doc["id"], {"markdown": EDITED, "stamp": opened["stamp"]}, _request()
        )

    assert refused.value.code == "reference_library.source_changed"
    assert held.written == [] and b"someone else" in held.files[address]


@pytest.mark.parametrize("root", WRITABLE)
async def test_a_store_that_refuses_the_write_leaves_the_document_as_it_was(api, monkeypatch, root):
    held = _remote(monkeypatch, root, refuses=frozenset({readers.scheme_of(transport_url(root))}))
    [doc] = (await _crawled(api, root)).values()
    opened = await router.open_markdown(doc["id"], _request())

    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(
            doc["id"], {"markdown": EDITED, "stamp": opened["stamp"]}, _request()
        )

    assert refused.value.code == "reference_library.read_only"
    assert "Access Denied" in str(refused.value.detail)
    assert held.files[f"{transport_url(root)}/policy.md"] == POLICY.encode()
    assert await _sections(doc["id"]) == ["Client policy"]


async def test_a_linked_file_is_written_with_its_own_sign_in_under_the_egress_rule(
    api, monkeypatch, tmp_path
):
    from provisa.security import sandbox_egress

    address = "s3://bucket/shared/linked.md"
    held = _Store({address: POLICY.encode()})
    monkeypatch.setattr(files_glob, "remote_fs", held.remote_fs)
    (tmp_path / "index.md").write_text(f"# Index\n\nSee [the policy]({address}).\n")
    added = await router.add_collection(
        {
            "kind": "folder",
            "uri": f"file://{tmp_path}",
            "glob": "*.md",
            "depth": 1,
            "follow_schemes": ["file", "s3"],
            "follow_hosts": ["bucket"],
            "domains": ["sales"],
        },
        _request(),
    )
    await _run_jobs(api)
    docs = {
        d["member_path"]: d
        for d in (await router.get_collection(added["id"], _request()))["document_list"]
    }
    linked = docs[address]
    opened = await router.open_markdown(linked["id"], _request())
    checked: list[str] = []

    def require(fields, org_id=None):
        checked.append(fields["path"])
        raise sandbox_egress.PrivateDestinationRefused("bucket", fields["path"])

    monkeypatch.setattr(sandbox_egress, "require_source_allowed", require)

    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(
            linked["id"], {"markdown": EDITED, "stamp": opened["stamp"]}, _request()
        )

    assert checked == [address]
    assert refused.value.code == "reference_library.read_only"
    assert held.written == [] and held.files[address] == POLICY.encode()


# -- the drives: written back when the source's sign-in writes (amended 2026-12-19) ---------------

DRIVE_ROOTS = {
    "onedrive": "onedrive://ana@contoso.com/docs",
    "gdrive": "gdrive://0AbCdEf/docs",
    "sharepoint": "sharepoint://contoso.sharepoint.com/sites/hr/Documents/docs",
}
GRAPH_PREFIXES = {
    "onedrive": "/v1.0/users/ana@contoso.com/drive/root",
    "sharepoint": "/v1.0/drives/drive-hr/root",
}
CHANGED = b"# Client policy\n\nChanged by someone else.\n"


class _GraphDrive:
    """A OneDrive or SharePoint library as the Microsoft Graph drive API answers it: the folder
    ``docs`` holding ``policy.md``, whose eTag moves at each change. A PUT is refused (412) when
    its If-Match is not the item's eTag; ``refuse_put`` stands for Graph refusing the app the
    write (403); ``changed_at_put`` for someone else's change landing just before the save."""

    def __init__(self, kind: str) -> None:
        self.prefix = GRAPH_PREFIXES[kind]
        self.data = POLICY.encode()
        self.version = 1
        self.refuse_put = False
        self.changed_at_put = False
        self.puts: list[httpx.Request] = []

    @property
    def etag(self) -> str:
        return f'"{{4F1A}},{self.version}"'

    def change(self, data: bytes) -> None:
        self.data = data
        self.version += 1

    def _item(self, name: str) -> dict:
        item: dict = {"name": name, "lastModifiedDateTime": STAMP_AT, "eTag": self.etag}
        if name == "docs":
            item["folder"] = {"childCount": 1}
            item["eTag"] = '"{D0C5},1"'
        else:
            item["file"] = {"mimeType": "text/markdown"}
            item["size"] = len(self.data)
        return item

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == f"Bearer {request.extensions['token']}"
        raw = unquote(request.url.raw_path.decode().split("?", 1)[0])
        if raw == "/v1.0/sites/contoso.sharepoint.com:/sites/hr":
            return httpx.Response(200, json={"id": "site-hr"})
        if raw == "/v1.0/sites/site-hr/drives":
            return httpx.Response(200, json={"value": [{"id": "drive-hr", "name": "Documents"}]})
        assert raw.startswith(f"{self.prefix}:/docs"), raw
        rest = raw[len(f"{self.prefix}:/docs") :]
        if rest == ":":
            return httpx.Response(200, json=self._item("docs"))
        if rest == ":/children":
            return httpx.Response(200, json={"value": [self._item("policy.md")]})
        if rest == "/policy.md:":
            return httpx.Response(200, json=self._item("policy.md"))
        assert rest == "/policy.md:/content", rest
        if request.method == "GET":
            return httpx.Response(200, content=self.data)
        assert request.method == "PUT"
        self.puts.append(request)
        if self.refuse_put:
            return httpx.Response(
                403, json={"error": {"code": "accessDenied", "message": "Access denied"}}
            )
        if self.changed_at_put:
            self.change(CHANGED)
        if request.headers.get("If-Match") != self.etag:
            return httpx.Response(412, json={"error": {"code": "preconditionFailed"}})
        self.change(request.content)
        return httpx.Response(200, json=self._item("policy.md"))


STAMP_AT = "2026-12-19T10:00:00Z"
GDRIVE_FOLDER = "application/vnd.google-apps.folder"


class _GoogleDrive:
    """A Drive folder as the Drive v3 API answers it: ``0AbCdEf`` holding ``docs`` holding
    ``policy.md``, whose version and modifiedTime move at each change. Reads are signed with the
    drive.readonly token, the edit check and the write with the drive token; ``can_edit`` is
    Drive's capabilities.canEdit for the sign-in; ``changed_at_write`` stands for someone else's
    change landing just before the save."""

    def __init__(self) -> None:
        self.data = POLICY.encode()
        self.version = 7
        self.can_edit = True
        self.changed_at_write = False
        self.updates: list[httpx.Request] = []

    def change(self, data: bytes) -> None:
        self.data = data
        self.version += 1

    def _meta(self, file_id: str) -> dict:
        if file_id == "f-policy":
            return {
                "id": file_id,
                "name": "policy.md",
                "mimeType": "text/markdown",
                "size": str(len(self.data)),
                "modifiedTime": f"2026-12-19T10:00:{self.version:02d}Z",
                "version": str(self.version),
            }
        name = {"0AbCdEf": "Shared", "f-docs": "docs"}[file_id]
        return {
            "id": file_id,
            "name": name,
            "mimeType": GDRIVE_FOLDER,
            "modifiedTime": STAMP_AT,
            "version": "1",
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = urlparse(str(request.url))
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        assert params.get("supportsAllDrives") == "true"
        token = request.headers["Authorization"]
        path = unquote(url.path)
        if path == "/upload/drive/v3/files/f-policy":
            assert (request.method, params["uploadType"]) == ("PATCH", "media")
            assert token == "Bearer drive-write"
            self.updates.append(request)
            if not self.can_edit:
                return httpx.Response(
                    403, json={"error": {"code": 403, "message": "insufficientFilePermissions"}}
                )
            self.change(request.content)
            return httpx.Response(200, json=self._meta("f-policy"))
        assert request.method == "GET"
        if path == "/drive/v3/files":
            assert token == "Bearer drive-read"
            parent = params["q"].split("'", 2)[1]
            kids = {"0AbCdEf": ["f-docs"], "f-docs": ["f-policy"]}.get(parent, [])
            if " and name = '" in params["q"]:
                wanted = params["q"].split(" and name = '", 1)[1][:-1]
                kids = [k for k in kids if self._meta(k)["name"] == wanted]
            return httpx.Response(200, json={"files": [self._meta(k) for k in kids]})
        file_id = path.removeprefix("/drive/v3/files/")
        if params.get("alt") == "media":
            assert token == "Bearer drive-read"
            return httpx.Response(200, content=self.data)
        if params["fields"] == "capabilities/canEdit":
            assert token == "Bearer drive-write"
            return httpx.Response(200, json={"capabilities": {"canEdit": self.can_edit}})
        if params["fields"] == "version,modifiedTime":
            assert token == "Bearer drive-write"
            if self.changed_at_write:
                self.change(CHANGED)
            meta = self._meta(file_id)
            return httpx.Response(
                200, json={"version": meta["version"], "modifiedTime": meta["modifiedTime"]}
            )
        assert token == "Bearer drive-read"
        return httpx.Response(200, json=self._meta(file_id))


def _graph_token(*roles: str) -> str:
    import jwt

    return jwt.encode(
        {"roles": list(roles)}, "a-key-the-fake-graph-never-checks", algorithm="HS256"
    )


class _SignedGraph:
    """Each request's expected bearer token, set as the Graph token the sign-in gives."""

    def __init__(self, fake: _GraphDrive, token: str) -> None:
        self.fake = fake
        self.token = token

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.extensions["token"] = self.token
        return self.fake(request)


def _drive(monkeypatch, kind: str, *, writes: bool = True) -> Any:
    """The drive ``kind`` answered by its fake, signed in through the real sign-in path: a Graph
    app registration whose token holds Files.ReadWrite.All (``writes``) or only Files.Read.All;
    a Google service account granted the drive scope (``writes``) or refused it."""
    import provisa.api_source.caller as caller
    import provisa.api_source.oauth_grants as grants
    from provisa.file_source import cloud_drive

    real = cloud_drive.drive_storage_options
    if kind == "gdrive":
        fake: Any = _GoogleDrive()
        transport: Any = fake

        def sa_token(key: str, scopes: list[str]) -> str:
            if scopes == [cloud_drive.DRIVE_READONLY_SCOPE]:
                return "drive-read"
            assert scopes == [cloud_drive.DRIVE_SCOPE]
            if not writes:
                raise grants.CredentialRefused(
                    "The service account", "invalid_scope: the drive scope is not delegated"
                )
            return "drive-write"

        monkeypatch.setattr(grants, "service_account_token", sa_token)
        sign_in: dict[str, Any] = {
            "password": '{"k": 1}',
            "mapping": {"gdrive_auth": "service_account"},
        }
    else:
        fake = _GraphDrive(kind)
        token = _graph_token("Files.ReadWrite.All" if writes else "Files.Read.All")
        transport = _SignedGraph(fake, token)
        monkeypatch.setattr(caller, "_fetch_oauth2_token", lambda auth: token)
        sign_in = {"database": "tenant", "username": "client", "password": "secret"}

    def storage(source: Any) -> dict[str, Any]:
        opts = real({**sign_in, "id": "drive", "path": source["path"]})
        opts["client"] = httpx.Client(transport=httpx.MockTransport(transport))
        return opts

    monkeypatch.setattr(cloud_drive, "drive_storage_options", storage)
    return fake


def _written(fake: Any) -> list[httpx.Request]:
    return fake.updates if isinstance(fake, _GoogleDrive) else fake.puts


@pytest.mark.parametrize("kind", list(DRIVE_ROOTS))
async def test_a_markdown_file_on_a_drive_whose_sign_in_writes_is_edited_and_written_back(
    api, monkeypatch, kind
):
    fake = _drive(monkeypatch, kind)
    [doc] = (await _crawled(api, DRIVE_ROOTS[kind])).values()

    detail = await router.get_document(doc["id"], _request())
    assert (detail["editable"], detail["read_only_reason"]) == (True, None)
    opened = await router.open_markdown(doc["id"], _request())
    assert (opened["editable"], opened["markdown"]) == (True, POLICY)
    saved = await router.edit_markdown(
        doc["id"], {"markdown": EDITED, "stamp": opened["stamp"]}, _request()
    )

    assert fake.data == EDITED.encode()
    [write] = _written(fake)
    if kind != "gdrive":
        assert write.headers["If-Match"] == '"{4F1A},1"'  # the eTag the editor opened
    assert saved["stamp"] != opened["stamp"]
    assert await _sections(doc["id"]) == ["Client policy", "Settlement"]
    await _run_jobs(api)
    assert api.found == [(doc["id"], "steward", "alice")]


@pytest.mark.parametrize("kind", list(DRIVE_ROOTS))
async def test_a_file_on_a_drive_whose_sign_in_only_reads_stays_read_only_and_says_why(
    api, monkeypatch, kind
):
    fake = _drive(monkeypatch, kind, writes=False)
    [doc] = (await _crawled(api, DRIVE_ROOTS[kind])).values()

    detail = await router.get_document(doc["id"], _request())
    assert detail["editable"] is False
    assert f"{kind}://" in detail["read_only_reason"]
    assert "read-only sign-in" in detail["read_only_reason"]
    opened = await router.open_markdown(doc["id"], _request())
    assert (opened["editable"], opened["reason"]) == (False, detail["read_only_reason"])
    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(doc["id"], {"markdown": EDITED, "stamp": "x"}, _request())

    assert refused.value.code == "reference_library.read_only"
    assert _written(fake) == [] and fake.data == POLICY.encode()


@pytest.mark.parametrize("kind", list(DRIVE_ROOTS))
async def test_a_file_changed_on_its_drive_since_it_was_opened_is_not_overwritten(
    api, monkeypatch, kind
):
    fake = _drive(monkeypatch, kind)
    [doc] = (await _crawled(api, DRIVE_ROOTS[kind])).values()
    opened = await router.open_markdown(doc["id"], _request())
    fake.change(CHANGED)

    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(
            doc["id"], {"markdown": EDITED, "stamp": opened["stamp"]}, _request()
        )

    assert refused.value.code == "reference_library.source_changed"
    assert _written(fake) == [] and fake.data == CHANGED
    assert await _sections(doc["id"]) == ["Client policy"]


@pytest.mark.parametrize("kind", list(DRIVE_ROOTS))
async def test_a_file_changed_on_its_drive_as_it_is_saved_is_not_overwritten(
    api, monkeypatch, kind
):
    """The change lands after the save compared the stamp: Graph refuses the If-Match, and the
    Drive file's version is checked again just before files.update."""
    fake = _drive(monkeypatch, kind)
    [doc] = (await _crawled(api, DRIVE_ROOTS[kind])).values()
    opened = await router.open_markdown(doc["id"], _request())
    if kind == "gdrive":
        fake.changed_at_write = True
    else:
        fake.changed_at_put = True

    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(
            doc["id"], {"markdown": EDITED, "stamp": opened["stamp"]}, _request()
        )

    assert refused.value.code == "reference_library.source_changed"
    assert fake.data == CHANGED
    assert await _sections(doc["id"]) == ["Client policy"]


async def test_a_drive_folder_shared_with_the_sign_in_for_reading_only_stays_read_only(
    api, monkeypatch
):
    fake = _drive(monkeypatch, "gdrive")
    fake.can_edit = False
    [doc] = (await _crawled(api, DRIVE_ROOTS["gdrive"])).values()

    detail = await router.get_document(doc["id"], _request())

    assert detail["editable"] is False
    assert "shared with it for reading only" in detail["read_only_reason"]
    assert fake.updates == []


@pytest.mark.parametrize("kind", ["onedrive", "sharepoint"])
async def test_a_write_graph_refuses_the_app_leaves_the_document_as_it_was(api, monkeypatch, kind):
    fake = _drive(monkeypatch, kind)
    fake.refuse_put = True  # e.g. Sites.Selected granting this site reading only
    [doc] = (await _crawled(api, DRIVE_ROOTS[kind])).values()
    opened = await router.open_markdown(doc["id"], _request())

    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(
            doc["id"], {"markdown": EDITED, "stamp": opened["stamp"]}, _request()
        )

    assert refused.value.code == "reference_library.read_only"
    assert "Access denied" in str(refused.value.detail)
    assert fake.data == POLICY.encode()
    assert await _sections(doc["id"]) == ["Client policy"]


# -- what is never written back ---------------------------------------------------------------


async def _member(db, collection_id: int, path: str, media_type: str, source: str) -> int:
    async with db.acquire() as conn:
        return await store.insert_document(
            conn,
            title=path,
            source_kind=folders.FOLDER,
            source=source,
            media_type=media_type,
            content_sha256=hashlib.sha256(path.encode()).hexdigest(),
            status=store.KEPT,
            added_by="alice",
            domains=["sales"],
            passages=[store.StoredPassage(0, None, None, "A Client holds an account.")],
            member=store.Member(collection_id, path, None),
        )


async def test_a_fetched_web_page_stays_read_only(api, db, tmp_path):
    (tmp_path / "index.md").write_text(POLICY)
    [doc] = (await _crawled(api, f"file://{tmp_path}")).values()
    page = "https://docs.example.com/policy.md"
    page_id = await _member(db, doc["collection_id"], page, extract.MARKDOWN, page)

    detail = await router.get_document(page_id, _request())

    assert detail["editable"] is False
    assert "web page" in detail["read_only_reason"]
    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(page_id, {"markdown": EDITED, "stamp": "x"}, _request())
    assert refused.value.code == "reference_library.read_only"


async def test_a_repository_s_file_stays_read_only(api, db):
    async with db.acquire() as conn:
        cid = await folders.add(
            conn,
            title="o/r",
            source_kind=folders.GITHUB,
            source_id=None,
            root="https://github.com/o/r",
            ref=None,
            token=None,
            glob=readers.DEFAULT_GLOB,
            exclude_dirs=list(readers.DEFAULT_EXCLUDED_DIRS),
            domains=["sales"],
            added_by="alice",
            launch="L",
        )
    doc_id = await _member(
        db,
        cid,
        "docs/policy.md",
        extract.MARKDOWN,
        "https://github.com/o/r/blob/HEAD/docs/policy.md",
    )

    detail = await router.get_document(doc_id, _request())

    assert detail["editable"] is False
    assert "GitHub" in detail["read_only_reason"]
    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(doc_id, {"markdown": EDITED, "stamp": "x"}, _request())
    assert refused.value.code == "reference_library.read_only"


async def test_an_uploaded_document_is_still_not_edited_in_place(api):
    import base64

    added = await router.add_document(
        {
            "file_name": "policy.md",
            "content_b64": base64.b64encode(POLICY.encode()).decode(),
            "domains": ["sales"],
        },
        _request(),
    )
    await _run_jobs(api)

    detail = await router.get_document(added["id"], _request())
    assert detail["editable"] is False and "not edited in place" in detail["read_only_reason"]
    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(added["id"], {"markdown": EDITED}, _request())
    assert refused.value.status_code == 400
    assert "not edited in place" in str(refused.value.detail)


async def test_a_written_document_is_editable(api):
    added = await router.add_document(
        {"title": "Client rules", "markdown": POLICY, "domains": ["sales"]}, _request()
    )
    await _run_jobs(api)

    detail = await router.get_document(added["id"], _request())
    opened = await router.open_markdown(added["id"], _request())

    assert (detail["editable"], detail["read_only_reason"]) == (True, None)
    assert (opened["editable"], opened["markdown"], opened["stamp"]) == (True, POLICY, None)
