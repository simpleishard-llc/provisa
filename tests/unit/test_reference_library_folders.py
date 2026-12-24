# Copyright (c) 2026 Kenneth Stott
# Canary: f3f15df5-39c2-434d-bb17-f18a4733d2f0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2389 (1) and (2): a folder document kind -- a root and a glob read through a files source,
each matching file a library document, default excluded directories, a rescan that adds new files,
re-indexes changed ones and retires missing ones -- and a GitHub kind that rereads only the files
changed since the last commit read."""

# Requirements: REQ-2389

from __future__ import annotations

import json
import os
import types
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest
from sqlalchemy import insert

from provisa.api.admin import reference_library_router as router
from provisa.api.admin import term_finding_router
from provisa.api.errors import ApiError
from provisa.core.schema_org import domains
from provisa.reference_library import folders, library, readers, store
from tests.fixtures.org_vault import none_held

if TYPE_CHECKING:
    from fastapi import Request

SCHEMA = "org_default"


# -- which files are a folder's documents -------------------------------------------------------


def _takes(glob: str, exclude: tuple[str, ...] = readers.DEFAULT_EXCLUDED_DIRS) -> Any:
    return readers.Selection(glob, exclude).takes


def test_the_default_glob_takes_every_document_at_any_depth_outside_the_excluded_directories():
    takes = _takes(readers.DEFAULT_GLOB)
    assert takes("README.md") and takes("docs/policy/retention.pdf")
    assert not takes(".git/description.txt")
    assert not takes("web/node_modules/pkg/README.md")
    assert not takes("src/__pycache__/notes.txt")
    assert not takes("logo.png"), "a file the library cannot read is no document"


def test_a_glob_crosses_directories_only_with_two_stars():
    assert _takes("*.md")("a.md") and not _takes("*.md")("docs/a.md")
    assert _takes("docs/**/*.md")("docs/a.md") and _takes("docs/**/*.md")("docs/x/y/a.md")
    assert not _takes("docs/**/*.md")("other/a.md")
    assert _takes("policy-?.txt")("policy-1.txt") and not _takes("policy-?.txt")("policy-12.txt")


def test_the_excluded_directories_are_the_folders_own_when_given():
    takes = _takes("**/*", ("archive",))
    assert takes(".git/notes.md"), "an own list replaces the default one"
    assert not takes("archive/2019/notes.md")


def test_a_listing_reads_only_new_moved_and_unstamped_files_and_names_the_missing_ones():
    listed = [
        readers.Found("same.md", "1"),
        readers.Found("moved.md", "2"),
        readers.Found("new.md", "1"),
        readers.Found("unstamped.md", None),
    ]
    held = {"same.md": "1", "moved.md": "1", "unstamped.md": None, "gone.md": "1"}
    changes = readers.compare(listed, held)
    assert [f.path for f in changes.read] == ["moved.md", "new.md", "unstamped.md"]
    assert changes.removed == ["gone.md"] and changes.unchanged == 1


def test_a_store_that_lists_no_version_gives_no_stamp():
    assert readers._stamp_of({"name": "a", "size": 3}) is None
    stamped = readers._stamp_of({"name": "a", "size": 3, "ETag": '"abc"'})
    assert stamped is not None and json.loads(stamped) == {"ETag": '"abc"', "size": "3"}


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        ("ghp_literal", "secret reference"),
        ("${secret:A} x", "secret reference"),
        (12, "secret reference"),
    ],
)
def test_a_repository_token_is_only_ever_a_secret_reference(raw, says):
    with pytest.raises(library.LibraryRefused, match=says):
        folders.check_token(raw)
    assert folders.check_token("${secret:GITHUB_TOKEN}") == "${secret:GITHUB_TOKEN}"
    assert folders.check_token(None) is None


@pytest.mark.parametrize(
    "raw",
    [
        "http://github.com/o/r",
        "https://tok@github.com/o/r",
        "https://github.com/o",
        "https://github.com/o/r/tree/main",
        "git@github.com:o/r.git",
    ],
)
def test_a_repository_is_its_https_address_without_credentials(raw):
    with pytest.raises(library.LibraryRefused, match="https address"):
        folders.check_repository(raw)


def test_a_repository_address_names_its_api():
    public = folders.check_repository("https://github.com/acme/policies.git")
    assert (public.owner, public.name, public.api) == (
        "acme",
        "policies",
        "https://api.github.com",
    )
    assert folders.check_repository("https://git.acme.io/a/b").api == "https://git.acme.io/api/v3"


@pytest.mark.parametrize("raw", ["../up", "/abs", "a/../../b", "a\\b"])
def test_a_root_and_a_glob_stay_inside_their_folder(raw):
    with pytest.raises(library.LibraryRefused, match="without '..'"):
        folders.check_root(raw)
    with pytest.raises(library.LibraryRefused, match="without '..'"):
        folders.check_glob(raw)


def test_the_defaults_are_every_file_and_the_default_excluded_directories():
    assert folders.check_glob(None) == "**/*"
    assert folders.check_exclude_dirs(None) == list(readers.DEFAULT_EXCLUDED_DIRS)
    assert folders.check_root(None) == ""
    assert readers.folder_root("s3://bucket/docs/*.csv", "policies") == "s3://bucket/docs/policies"


# -- a folder in the control plane --------------------------------------------------------------


@pytest.fixture
def db(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
        c.execute(insert(domains).values(id="sales", description=""))
    return control_plane.org()


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _bump(root: Path, rel: str) -> None:
    """Move the file's modification time on, as a later edit would."""
    st = (root / rel).stat()
    os.utime(root / rel, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))


class _Counting(readers.Folder):
    """A folder that records which files the scan read."""

    def __init__(self, root: Path, glob: str = readers.DEFAULT_GLOB) -> None:
        super().__init__(str(root), None, readers.Selection(glob, readers.DEFAULT_EXCLUDED_DIRS))
        self.reads: list[str] = []

    async def read(self, found: readers.Found) -> bytes:
        self.reads.append(found.path)
        return await super().read(found)


async def _new(conn, kind: str = folders.FOLDER, **over: Any) -> int:
    fields: dict[str, Any] = {
        "title": "Policies",
        "source_kind": kind,
        "source_id": "docs" if kind == folders.FOLDER else None,
        "root": "" if kind == folders.FOLDER else "https://github.com/acme/policies",
        "ref": None,
        "token": None,
        "glob": readers.DEFAULT_GLOB,
        "exclude_dirs": list(readers.DEFAULT_EXCLUDED_DIRS),
        "domains": ["sales"],
        "added_by": "alice",
        "launch": "L",
        **over,
    }
    return await folders.add(conn, **fields)


async def _members(db, collection_id: int) -> dict[str, store.DocumentRow]:
    async with db.acquire() as conn:
        held = await store.documents(conn, collection_id=collection_id)
    return {cast("str", d.member_path): d for d in held}


async def _rescan(db, collection_id: int, reader: readers.Reader) -> folders.Scanned:
    async with db.acquire() as conn:
        await folders.begin_rescan(conn, collection_id, "L")
    done = await folders.scan(db, collection_id, reader)
    assert done is not None
    return done


async def test_each_matching_file_of_a_folder_is_a_document_of_its_domains(db, tmp_path):
    _write(tmp_path, "retention.md", "# Retention\n\nClient records are kept seven years.")
    _write(tmp_path, "sub/onboarding.txt", "A client is onboarded once checked.")
    _write(tmp_path, ".git/HEAD.md", "# not a document")
    _write(tmp_path, "node_modules/pkg/README.md", "# not a document either")
    _write(tmp_path, "logo.png", "not text")
    async with db.acquire() as conn:
        cid = await _new(conn)
    done = await folders.scan(db, cid, _Counting(tmp_path))
    assert done is not None and len(done.added) == 2 and done.skipped == []
    held = await _members(db, cid)
    assert sorted(held) == ["retention.md", "sub/onboarding.txt"]
    retention = held["retention.md"]
    assert (retention.title, retention.source_kind, retention.domains, retention.status) == (
        "Retention",
        store.FOLDER,
        ("sales",),
        store.KEPT,
    )
    assert retention.source == str(tmp_path / "retention.md") and retention.passages == 1
    async with db.acquire() as conn:
        scanned = await folders.collection(conn, cid)
    assert (scanned.scan_status, scanned.documents) == (folders.READY, 2)
    assert scanned.scan_report is not None and scanned.scan_report["added"] == 2
    async with db.acquire() as conn:
        await folders.begin_rescan(conn, cid, "L")
        rescanning = await folders.collection(conn, cid)
    assert (rescanning.scan_status, rescanning.scan_report) == (folders.SCANNING, None)


async def test_a_rescan_adds_new_files_reindexes_changed_ones_and_retires_missing_ones(
    db, tmp_path
):
    _write(tmp_path, "keep.md", "# Keep\n\nThis stays as it is.")
    _write(tmp_path, "edit.md", "# Edit\n\nThe first wording.")
    _write(tmp_path, "touch.md", "# Touch\n\nSaved again with the same words.")
    _write(tmp_path, "gone.md", "# Gone\n\nThis file is deleted.")
    async with db.acquire() as conn:
        cid = await _new(conn)
    assert await folders.scan(db, cid, _Counting(tmp_path)) is not None
    before = await _members(db, cid)

    _write(tmp_path, "edit.md", "# Edit\n\nThe second wording, longer than the first.")
    _bump(tmp_path, "edit.md")
    _bump(tmp_path, "touch.md")
    (tmp_path / "gone.md").unlink()
    _write(tmp_path, "new.md", "# New\n\nA file added since.")
    reader = _Counting(tmp_path)
    done = await _rescan(db, cid, reader)

    assert sorted(reader.reads) == ["edit.md", "new.md", "touch.md"], "keep.md was not read"
    assert (len(done.added), len(done.changed), len(done.retired), done.unchanged) == (1, 1, 1, 2)
    after = await _members(db, cid)
    assert sorted(after) == ["edit.md", "keep.md", "new.md", "touch.md"]
    assert after["edit.md"].id == before["edit.md"].id, "a changed file keeps its document"
    assert after["edit.md"].content_sha256 != before["edit.md"].content_sha256
    assert after["edit.md"].refreshed_at is not None
    assert after["touch.md"].refreshed_at is None, "the same words are not re-indexed"
    assert done.retired == [(before["gone.md"].id, ("sales",))]

    reader = _Counting(tmp_path)
    again = await _rescan(db, cid, reader)
    assert reader.reads == [], "a touched file took its new stamp and is not read again"
    assert (again.added, again.changed, again.retired, again.unchanged) == ([], [], [], 4)


async def test_what_a_scan_cannot_take_is_reported_by_path_and_reason(db, tmp_path):
    _write(tmp_path, "a.md", "# Same\n\nThe same words twice.")
    _write(tmp_path, "b.md", "# Same\n\nThe same words twice.")
    (tmp_path / "broken.docx").write_bytes(b"not a zip")
    async with db.acquire() as conn:
        cid = await _new(conn)
    done = await folders.scan(db, cid, _Counting(tmp_path))
    assert done is not None and len(done.added) == 1
    by_path = {s["path"]: s["reason"] for s in done.skipped}
    assert by_path["b.md"] == f"its content is already in the library, as document {done.added[0]}"
    assert "broken.docx" in by_path
    async with db.acquire() as conn:
        report = (await folders.collection(conn, cid)).scan_report
    assert report is not None and report["skipped"] == done.skipped


async def test_a_folder_that_is_not_there_fails_its_scan_by_name(db, tmp_path):
    async with db.acquire() as conn:
        cid = await _new(conn)
    assert await folders.scan(db, cid, _Counting(tmp_path / "missing")) is None
    async with db.acquire() as conn:
        failed = await folders.collection(conn, cid)
    assert failed.scan_status == folders.FAILED
    assert failed.scan_error == f"{str(tmp_path / 'missing')!r} is not a directory"


async def test_a_running_scan_is_not_started_again_and_a_left_one_is_given_up(db):
    async with db.acquire() as conn:
        cid = await _new(conn)
        with pytest.raises(folders.ScanRunning, match="being scanned now"):
            await folders.begin_rescan(conn, cid, "L")
        assert await folders.fail_left_behind(conn, "L2", "restarted") == 1
        assert (await folders.collection(conn, cid)).scan_error == "restarted"
        await folders.begin_rescan(conn, cid, "L2")


async def test_a_file_of_a_folder_is_read_again_by_a_rescan_not_by_itself(db, tmp_path):
    _write(tmp_path, "a.md", "# A\n\nWords.")
    async with db.acquire() as conn:
        cid = await _new(conn)
    await folders.scan(db, cid, _Counting(tmp_path))
    member = (await _members(db, cid))["a.md"]
    async with db.acquire() as conn:
        with pytest.raises(library.LibraryRefused, match="rescan it"):
            await library.refresh(conn, member.id, None, model_db=db)
        with pytest.raises(library.LibraryRefused, match="rescan it"):
            await library.new_version(
                conn, member.id, library.file_content("a.md", b"# B"), model_db=db
            )


async def test_removing_a_folder_removes_its_documents(db, tmp_path):
    _write(tmp_path, "a.md", "# A\n\nWords.")
    async with db.acquire() as conn:
        cid = await _new(conn)
    await folders.scan(db, cid, _Counting(tmp_path))
    async with db.acquire() as conn:
        removed = await folders.remove(conn, cid)
        assert len(removed) == 1 and await store.document(conn, removed[0]) is None


# -- a GitHub repository ------------------------------------------------------------------------


class _GitHub:
    """GitHub's REST API for one repository, as far as a scan asks it, recording each request."""

    def __init__(self) -> None:
        self.head = "c1"
        self.files: dict[str, tuple[str, str]] = {}  # path -> (blob sha, text)
        self.compare: dict[tuple[str, str], list[dict]] = {}
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/repos/acme/policies")
        self.requests.append(path)
        if path == "":
            return httpx.Response(200, json={"default_branch": "main"})
        if path == "/commits/main":
            return httpx.Response(200, json={"sha": self.head})
        if path == f"/git/trees/{self.head}":
            tree = [
                {"path": p, "type": "blob", "sha": s, "size": len(t)}
                for p, (s, t) in self.files.items()
            ]
            return httpx.Response(200, json={"tree": [*tree, {"path": "docs", "type": "tree"}]})
        if path.startswith("/compare/"):
            base, head = path.removeprefix("/compare/").split("...")
            page = int(request.url.params["page"])
            files = self.compare[(base, head)]
            return httpx.Response(200, json={"files": files[(page - 1) * 100 : page * 100]})
        if path.startswith("/contents/"):
            assert request.headers["accept"] == "application/vnd.github.raw+json"
            assert request.url.params["ref"] == self.head
            return httpx.Response(
                200, content=self.files[path.removeprefix("/contents/")][1].encode()
            )
        return httpx.Response(404, json={"message": "Not Found"})

    def repository(self, glob: str = readers.DEFAULT_GLOB) -> readers.Repository:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        return readers.Repository(
            readers.repository_address("https://github.com/acme/policies"),
            None,
            client,
            readers.Selection(glob, readers.DEFAULT_EXCLUDED_DIRS),
        )

    def read_paths(self) -> list[str]:
        return sorted(
            r.removeprefix("/contents/") for r in self.requests if r.startswith("/contents/")
        )


async def test_a_repository_is_read_whole_first_then_only_its_files_changed_since_the_last_commit(
    db,
):
    hub = _GitHub()
    hub.files = {
        "README.md": ("b1", "# Policies\n\nThe bank's policies."),
        "docs/retention.md": ("b2", "# Retention\n\nKept seven years."),
        "docs/old-name.md": ("b3", "# Renamed\n\nA policy renamed."),
        "docs/obsolete.md": ("b4", "# Obsolete\n\nA policy withdrawn."),
        "src/app.py": ("b5", "print('not a document')"),
    }
    async with db.acquire() as conn:
        cid = await _new(conn, folders.GITHUB)
    first = await folders.scan(db, cid, hub.repository())
    assert first is not None and len(first.added) == 4
    assert hub.read_paths() == sorted(
        ["README.md", "docs/retention.md", "docs/old-name.md", "docs/obsolete.md"]
    )
    async with db.acquire() as conn:
        assert (await folders.collection(conn, cid)).last_commit == "c1"
    before = await _members(db, cid)
    assert before["README.md"].source == "https://github.com/acme/policies/blob/HEAD/README.md"
    assert before["README.md"].source_kind == store.GITHUB

    hub.head = "c2"
    hub.files["docs/retention.md"] = ("b2x", "# Retention\n\nKept ten years from now on.")
    hub.files["docs/new-name.md"] = hub.files.pop("docs/old-name.md")
    del hub.files["docs/obsolete.md"]
    hub.files["docs/added.md"] = ("b6", "# Added\n\nA new policy.")
    hub.files["src/other.py"] = ("b7", "x = 1")
    hub.compare[("c1", "c2")] = [
        {"filename": "docs/retention.md", "status": "modified", "sha": "b2x"},
        {
            "filename": "docs/new-name.md",
            "previous_filename": "docs/old-name.md",
            "status": "renamed",
            "sha": "b3",
        },
        {"filename": "docs/obsolete.md", "status": "removed", "sha": "b4"},
        {"filename": "docs/added.md", "status": "added", "sha": "b6"},
        {"filename": "src/other.py", "status": "added", "sha": "b7"},
    ]
    hub.requests.clear()
    done = await _rescan(db, cid, hub.repository())
    assert hub.read_paths() == ["docs/added.md", "docs/new-name.md", "docs/retention.md"]
    assert not any(r.startswith("/git/trees/") for r in hub.requests), "no whole tree is read"
    after = await _members(db, cid)
    assert sorted(after) == ["README.md", "docs/added.md", "docs/new-name.md", "docs/retention.md"]
    assert after["docs/retention.md"].id == before["docs/retention.md"].id
    assert len(done.changed) == 1 and len(done.retired) == 2 and done.unchanged == 1
    async with db.acquire() as conn:
        assert (await folders.collection(conn, cid)).last_commit == "c2"

    hub.requests.clear()
    same = await _rescan(db, cid, hub.repository())
    assert hub.requests == ["", "/commits/main"], "an unmoved head asks nothing more"
    assert (same.added, same.changed, same.retired, same.unchanged) == ([], [], [], 4)


async def test_github_s_refusal_fails_the_scan_naming_it(db):
    hub = _GitHub()
    hub.head = "missing"
    async with db.acquire() as conn:
        cid = await _new(conn, folders.GITHUB)
    hub.handler = lambda request: httpx.Response(404, json={"message": "Not Found"})  # type: ignore[method-assign]
    assert await folders.scan(db, cid, hub.repository()) is None
    async with db.acquire() as conn:
        failed = await folders.collection(conn, cid)
    assert (
        failed.scan_error == "GitHub answered 404 for https://github.com/acme/policies: Not Found"
    )


def test_the_github_client_sends_the_token_and_holds_every_request_to_the_egress_rule(
    monkeypatch,
):
    from provisa.security import sandbox_egress

    seen: list[str | None] = []

    def hooks(org_id=None, refusal=None):
        seen.append(org_id)
        return {"request": ["held"]}

    monkeypatch.setattr(sandbox_egress, "http_event_hooks", hooks)
    client = readers.github_client("t0ken", "acme")
    assert client.headers["authorization"] == "Bearer t0ken"
    assert seen == ["acme"] and client.event_hooks["request"] == ["held"]
    assert "authorization" not in readers.github_client(None, "acme").headers


# -- the Library page's API ---------------------------------------------------------------------


def _request() -> Request:
    fake = types.SimpleNamespace(
        headers={},
        state=types.SimpleNamespace(
            identity=types.SimpleNamespace(user_id="alice", roles=[], acting_roles=[]),
            active_org_id="default",
        ),
    )
    return cast("Request", fake)


_jobs: list[Any] = []


@pytest.fixture
def api(db, monkeypatch, tmp_path):
    monkeypatch.setattr(router, "_pool", lambda: db)
    monkeypatch.setattr(router, "_guard", lambda request: "default")
    monkeypatch.setattr(router, "_read_scope", lambda request: None)
    monkeypatch.setattr(router, "_acting_role", lambda request: "steward")
    monkeypatch.setattr(router, "_require_writes", lambda request, domains: None)
    _jobs.clear()
    monkeypatch.setattr(router, "_launch", _jobs.append)
    refreshed: list[tuple[int, tuple[str, ...]]] = []

    async def refresh(document_id, before):
        refreshed.append((document_id, tuple(sorted(before))))

    monkeypatch.setattr(router.domain_tables, "refresh_document", refresh)
    found: list[int] = []

    async def terms(pool, document, role, started_by):
        found.append(document.id)

    monkeypatch.setattr(term_finding_router, "find_terms_in", terms)

    async def folder(conn, held, org_id):
        assert held.source_id == "docs"
        return readers.Folder(
            readers.folder_root(str(tmp_path), held.root),
            None,
            readers.Selection(held.glob, held.exclude_dirs),
        )

    monkeypatch.setattr(router, "_folder", folder)
    return types.SimpleNamespace(root=tmp_path, refreshed=refreshed, terms=found)


async def _ran() -> None:
    while _jobs:
        await _jobs.pop(0)


async def test_the_api_adds_lists_rescans_and_removes_a_folder(api):
    _write(api.root, "policies/retention.md", "# Retention\n\nKept seven years.")
    _write(api.root, "policies/archive/old.md", "# Old\n\nAn old policy.")
    added = await router.add_collection(
        {
            "kind": "folder",
            "source_id": "docs",
            "root": "policies",
            "exclude_dirs": ["archive"],
            "domains": ["sales"],
        },
        _request(),
    )
    assert (added["title"], added["scan_status"], added["glob"], added["exclude_dirs"]) == (
        "docs/policies",
        "scanning",
        "**/*",
        ["archive"],
    )
    await _ran()
    detail = await router.get_collection(added["id"], _request())
    assert detail["scan_status"] == "ready" and detail["documents"] == 1
    [doc] = detail["document_list"]
    assert (doc["member_path"], doc["collection_id"], doc["source_kind"]) == (
        "retention.md",
        added["id"],
        "folder",
    )
    assert api.terms == [doc["id"]], "an added file's terms are looked for, as a document's"
    assert api.refreshed == [(doc["id"], ("sales",))]
    listed = await router.list_collections(_request())
    assert [c["id"] for c in listed["collections"]] == [added["id"]]
    assert listed["defaults"] == {
        "glob": "**/*",
        "exclude_dirs": list(readers.DEFAULT_EXCLUDED_DIRS),
    }

    _write(api.root, "policies/new.md", "# New\n\nA new policy.")
    rescanned = await router.rescan_collection(added["id"], _request())
    assert rescanned["scan_status"] == "scanning"
    await _ran()
    assert (await router.get_collection(added["id"], _request()))["documents"] == 2

    removed = await router.remove_collection(added["id"], _request())
    assert removed["removed"] == added["id"] and len(removed["documents"]) == 2
    with pytest.raises(ApiError) as gone:
        await router.get_collection(added["id"], _request())
    assert gone.value.status_code == 404


async def test_the_api_adds_a_repository_by_its_address(api, monkeypatch):
    none_held(monkeypatch, None, "default")
    added = await router.add_collection(
        {
            "kind": "github",
            "repository": "https://github.com/acme/policies",
            "ref": "main",
            "token": "${secret:GITHUB_TOKEN}",
            "glob": "docs/**/*.md",
            "domains": ["*"],
        },
        _request(),
    )
    assert (added["title"], added["root"], added["ref"], added["token"], added["domains"]) == (
        "acme/policies",
        "https://github.com/acme/policies",
        "main",
        "${secret:GITHUB_TOKEN}",
        ["*"],
    )
    while _jobs:  # its scan is not run here: GitHub is not reached from this test
        _jobs.pop().close()


@pytest.mark.parametrize(
    ("body", "code", "says"),
    [
        ({"kind": "drive", "domains": ["sales"]}, "reference_library.invalid", "folder or github"),
        (
            {"kind": "folder", "source_id": "docs", "root": "../etc", "domains": ["sales"]},
            "reference_library.invalid",
            "without '..'",
        ),
        (
            {
                "kind": "github",
                "repository": "https://github.com/a/b",
                "token": "ghp_x",
                "domains": ["sales"],
            },
            "reference_library.invalid",
            "secret reference",
        ),
        (
            {"kind": "folder", "source_id": "docs", "url": "x", "domains": ["sales"]},
            "reference_library.invalid",
            "'url' is not set here",
        ),
        (
            {"kind": "folder", "source_id": "docs", "domains": ["nope"]},
            "reference_library.invalid",
            "no domain",
        ),
    ],
)
async def test_the_api_refuses_a_folder_or_repository_by_name(api, body, code, says):
    with pytest.raises(ApiError) as refused:
        await router.add_collection(body, _request())
    assert refused.value.code == code and says in str(refused.value.detail)
    assert _jobs == []


async def test_a_rescan_while_scanning_is_refused(api):
    added = await router.add_collection(
        {"kind": "folder", "source_id": "docs", "domains": ["sales"]}, _request()
    )
    with pytest.raises(ApiError) as refused:
        await router.rescan_collection(added["id"], _request())
    assert refused.value.status_code == 409
    assert refused.value.code == "reference_library.scan_running"
    await _ran()


async def test_a_folder_whose_source_is_gone_fails_its_scan_by_name(api, monkeypatch, db):
    monkeypatch.undo()
    monkeypatch.setattr(router, "_pool", lambda: db)
    monkeypatch.setattr(router, "_guard", lambda request: "default")
    monkeypatch.setattr(router, "_require_writes", lambda request, domains: None)
    monkeypatch.setattr(router, "_acting_role", lambda request: "steward")
    monkeypatch.setattr(router, "_launch", _jobs.append)
    added = await router.add_collection(
        {"kind": "folder", "source_id": "gone", "domains": ["sales"]}, _request()
    )
    await _ran()
    async with db.acquire() as conn:
        failed = await folders.collection(conn, added["id"])
    assert failed.scan_status == folders.FAILED
    assert failed.scan_error == (
        "a folder is read through a files source; the org has no files source 'gone'"
    )
