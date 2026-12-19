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

Also: an uploaded .md file that holds text indexes -- one whose only text is its headings, and one
that opens with a byte order mark."""

# Requirements: REQ-2185

from __future__ import annotations

import hashlib
import os
import types
from typing import Any, cast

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
DRIVES = [
    "onedrive://ana@contoso.com/docs",
    "gdrive://0AbCdEf/docs",
    "sharepoint://contoso.sharepoint.com/sites/hr/Documents/docs",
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


@pytest.mark.parametrize("root", DRIVES)
async def test_a_file_on_a_drive_read_with_a_read_only_sign_in_stays_read_only(
    api, monkeypatch, root
):
    held = _remote(monkeypatch, root)
    [doc] = (await _crawled(api, root)).values()

    detail = await router.get_document(doc["id"], _request())
    assert detail["editable"] is False
    assert f"{readers.scheme_of(root)}://" in detail["read_only_reason"]
    assert "read-only" in detail["read_only_reason"]
    with pytest.raises(ApiError) as refused:
        await router.edit_markdown(doc["id"], {"markdown": EDITED, "stamp": "x"}, _request())
    assert refused.value.code == "reference_library.read_only"
    assert held.written == []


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
