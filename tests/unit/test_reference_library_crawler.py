# Copyright (c) 2026 Kenneth Stott
# Canary: 034fb59a-9d35-4795-a683-184cb16510a3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2389 (amended 2026-12-18): the Folder import is the Crawler. It takes a URI directly -- file://,
ftp://, sftp://, s3://, s3a:// (read as s3://), onedrive://, gdrive:// and sharepoint:// -- with no
files source registered first, and follows the hyperlinks inside each crawled document to a crawl
depth (0: the matched files only). A link to a file on a supported transport or to a web page is a
document of the same collection; each document is read once however many links reach it; a link
outside the crawl's allowed hosts or schemes is not followed; a rescan re-checks every document the
crawl reached. Remote transports are answered by a fake filesystem standing in for fsspec's."""

# Requirements: REQ-2389

from __future__ import annotations

import hashlib
import io
import re
import types
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from sqlalchemy import insert, update

from provisa.api.admin import reference_library_router as router
from provisa.api.admin import term_finding_router
from provisa.api.errors import ApiError
from provisa.core.schema_org import domains
from provisa.file_source import files_glob
from provisa.file_source.files_glob import transport_url
from provisa.reference_library import extract, folders, library, readers, store
from tests.unit.library_documents_double import deck, pdf_with_link

if TYPE_CHECKING:
    from fastapi import Request

SCHEMA = "org_default"


# -- what a crawl starts from and which links it follows ----------------------------------------


@pytest.mark.parametrize(
    "uri",
    [
        "file:///data/docs",
        "ftp://files.example.com/docs",
        "sftp://reader@files.example.com/docs",
        "s3://bucket/docs",
        "s3a://bucket/docs",
        "onedrive://ana@contoso.com/docs",
        "gdrive://0AbCdEf/docs",
        "sharepoint://contoso.sharepoint.com/sites/hr/Documents/policies",
    ],
)
def test_a_crawl_starts_from_a_uri_on_each_transport(uri):
    assert folders.check_uri(f"  {uri} ") == uri


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        ("https://example.com/docs", "does not read https://"),
        ("gopher://host/x", "does not read gopher://"),
        ("/data/docs", "starts from a URI"),
        (12, "starts from a URI"),
        ("s3:///docs", "names where it reads"),
        ("sftp://reader:hunter2@host/docs", "carries no password"),
        ("file://", "names its directory"),
    ],
)
def test_a_crawl_uri_is_refused_by_name(raw, says):
    with pytest.raises(library.LibraryRefused, match=says):
        folders.check_uri(raw)


@pytest.mark.parametrize(
    ("base", "link", "address"),
    [
        ("s3://bucket/docs/a.md", "b.md", "s3://bucket/docs/b.md"),
        ("s3://bucket/docs/a.md", "../other/c.md#part", "s3://bucket/other/c.md"),
        ("s3://bucket/docs/a.md", "/top.md", "s3://bucket/top.md"),
        ("s3://bucket/docs/a.md", "my%20notes.md?x=1", "s3://bucket/docs/my notes.md"),
        ("s3://bucket/docs/a.md", "s3a://other/d.md", "s3://other/d.md"),
        ("file:///data/docs/a.md", "sub/b.md", "file:///data/docs/sub/b.md"),
        ("file:///data/docs/a.md", "/etc/notes.md", "file:///etc/notes.md"),
        ("https://docs.example.com/a/b.html", "../c.html#top", "https://docs.example.com/c.html"),
        (
            "https://docs.example.com/a/b.html",
            "?page=2",
            "https://docs.example.com/a/b.html?page=2",
        ),
        ("sftp://u@host/docs/a.md", "b.md", "sftp://u@host/docs/b.md"),
        ("s3://bucket/docs/a.md", "#section", None),
        ("s3://bucket/docs/a.md", "mailto:someone@example.com", None),
        ("s3://bucket/docs/a.md", "javascript:void(0)", None),
        ("s3://bucket/docs/a.md", "gopher://host/x", None),
        ("s3://bucket/docs/a.md", "https://u:secret@example.com/x", None),
        ("s3://bucket/docs/a.md", "ftp://u:secret@example.com/x.md", None),
    ],
)
def test_a_link_resolves_against_the_document_that_holds_it(base, link, address):
    assert readers.resolve_link(base, link) == address


def test_a_crawl_follows_only_its_schemes_and_hosts():
    follow = readers.Follow(1, frozenset({"s3", "https"}), r"bucket|docs\.example\.com")
    assert follow.allows("s3://bucket/x.md")
    assert not follow.allows("s3://other-bucket/x.md"), "a host outside the crawl's"
    assert follow.allows("https://docs.example.com/p")
    assert not follow.allows("https://evil.example.com/p")
    assert not follow.allows("http://docs.example.com/p"), "a scheme outside the crawl's"
    assert not follow.allows("file:///etc/x.md")
    assert readers.Follow(1, frozenset({"file"}), "").allows("file:///anywhere/x.md")
    # The whole host is matched, in any case; | allows either side.
    either = readers.Follow(1, frozenset({"https"}), r"(.*\.)?Example\.com|acme\.org")
    for host in ("example.com", "docs.example.com", "ACME.org"):
        assert either.allows(f"https://{host}/p"), host
    for host in ("example.com.evil.net", "badexample.com", "docs.acme.org", "acme.org.uk"):
        assert not either.allows(f"https://{host}/p"), host
    assert readers.host_of("sftp://reader@Files.Example.com:2222/x") == "files.example.com"
    assert readers.host_of("onedrive://ana@contoso.com/x") == "ana@contoso.com"
    assert readers.host_of("sharepoint://contoso.sharepoint.com/sites/hr/D") == (
        "contoso.sharepoint.com"
    )


# -- the links each kind of document holds ------------------------------------------------------


def _docx_with_link(url: str) -> bytes:
    import docx
    from docx.opc.constants import RELATIONSHIP_TYPE

    word = docx.Document()
    paragraph = word.add_paragraph("See the policy.")
    word.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    assert paragraph.text
    out = io.BytesIO()
    word.save(out)
    return out.getvalue()


def _pdf_with_link(url: str) -> bytes:
    from pypdf import PdfWriter
    from pypdf.annotations import Link

    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    writer.add_annotation(0, Link(rect=(10, 10, 50, 50), url=url))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_each_kind_of_document_gives_its_links_in_order_once_each():
    html = b'<html><body><p>x</p><a href="b.html">B</a><a href="b.html">B</a><a href="#t">t</a></body></html>'
    assert extract.links(html, extract.HTML, "a.html") == ["b.html", "#t"]
    md = b'# A\n\nSee [b](b.md) and [c](<sub/c.md> "C"), then https://example.com/d.html.'
    assert extract.links(md, extract.MARKDOWN, "a.md") == [
        "b.md",
        "sub/c.md",
        "https://example.com/d.html",
    ]
    text = b"Policies live at s3://bucket/docs/p.md, and gdrive://F/x.txt."
    assert extract.links(text, extract.PLAIN, "a.txt") == [
        "s3://bucket/docs/p.md",
        "gdrive://F/x.txt",
    ]
    word = _docx_with_link("https://example.com/w.html")
    assert extract.links(word, extract.WORD, "a.docx") == ["https://example.com/w.html"]
    pdf = _pdf_with_link("https://example.com/p.pdf")
    assert extract.links(pdf, extract.PDF, "a.pdf") == ["https://example.com/p.pdf"]


# -- a crawl in the control plane ---------------------------------------------------------------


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


class _Recording(readers.Crawl):
    """A crawl that records every document it reads, a matched file or a link reached."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.reads: list[str] = []

    async def read(self, found: readers.Found) -> bytes:
        self.reads.append(found.path)
        return await super().read(found)

    async def read_address(self, address: str) -> library.Content:
        self.reads.append(address)
        return await super().read_address(address)


def _crawl(
    root: str,
    depth: int,
    *,
    glob: str = readers.DEFAULT_GLOB,
    schemes: set[str] | None = None,
    hosts: str | None = None,
    storage: Any = None,
) -> _Recording:
    start = root if "://" in root else f"file://{root}"
    scheme = readers.scheme_of(start)
    host = readers.host_of(start)
    follow = readers.Follow(
        depth,
        frozenset(schemes or {"s3" if scheme == "s3a" else scheme}),
        hosts or re.escape(host),
    )
    opener = storage or (lambda address: None)
    return _Recording(
        root,
        opener(root),
        readers.Selection(glob, readers.DEFAULT_EXCLUDED_DIRS),
        follow,
        opener,
        None,
    )


async def _new(conn, root: str, depth: int = 0) -> int:
    return await folders.add(
        conn,
        title="Crawl",
        source_kind=folders.FOLDER,
        source_id=None,
        root=root,
        ref=None,
        token=None,
        glob=readers.DEFAULT_GLOB,
        exclude_dirs=list(readers.DEFAULT_EXCLUDED_DIRS),
        domains=["sales"],
        added_by="alice",
        launch="L",
        depth=depth,
    )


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


def _chain(root: Path) -> None:
    """index.md -> a.md -> b.md -> c.md, each in its own directory so only index.md is matched."""
    _write(root, "index.md", "# Index\n\nStart at [A](pages/a.md).")
    _write(root, "pages/a.md", "# A\n\nThen [B](../more/b.md).")
    _write(root, "more/b.md", "# B\n\nThen [C](deeper/c.md).")
    _write(root, "more/deeper/c.md", "# C\n\nThe end of the chain.")


@pytest.mark.parametrize(
    ("depth", "reached"),
    [
        (0, ["index.md"]),
        (1, ["index.md", "pages/a.md"]),
        (2, ["index.md", "more/b.md", "pages/a.md"]),
        (3, ["index.md", "more/b.md", "more/deeper/c.md", "pages/a.md"]),
    ],
)
async def test_links_are_followed_to_the_crawl_depth(db, tmp_path, depth, reached):
    _chain(tmp_path)
    async with db.acquire() as conn:
        cid = await _new(conn, f"file://{tmp_path}", depth)
    done = await folders.scan(db, cid, _crawl(str(tmp_path), depth, glob="*.md"))
    assert done is not None and done.skipped == []
    held = await _members(db, cid)
    assert sorted(held) == reached
    assert {d.source_kind for d in held.values()} == {store.FOLDER}
    assert held["index.md"].source == str(tmp_path / "index.md")


async def test_a_cycle_reads_each_document_once(db, tmp_path):
    _write(tmp_path, "a.md", "# A\n\nSee [B](b/b.md) and [A again](a.md).")
    _write(tmp_path, "b/b.md", "# B\n\nBack to [A](../a.md) and [B](./b.md) and [B](b.md).")
    async with db.acquire() as conn:
        cid = await _new(conn, f"file://{tmp_path}", 5)
    crawl = _crawl(str(tmp_path), 5, glob="*.md")
    done = await folders.scan(db, cid, crawl)
    assert done is not None and sorted(crawl.reads) == ["a.md", "b/b.md"]
    assert (done.to_read, done.read, len(done.added)) == (2, 2, 2)


async def test_links_outside_the_crawl_s_schemes_and_hosts_are_not_followed(
    db, tmp_path, monkeypatch
):
    _write(
        tmp_path,
        "index.md",
        "# Index\n\n[Ours](https://docs.example.com/policy.html) "
        "[Theirs](https://evil.example.com/x.html) [Bucket](s3://bucket/x.md) "
        "[Mail](mailto:a@example.com) [Picture](pages/logo.png) [Local](pages/local.md)",
    )
    _write(tmp_path, "pages/local.md", "# Local\n\nA local page.")
    fetched: list[str] = []

    async def fetch(url, org_id):
        fetched.append(url)
        page = b"<html><head><title>Policy</title></head><body><p>Our policy.</p></body></html>"
        return library.Content(page, extract.HTML, "utf-8", url)

    monkeypatch.setattr(library, "fetch", fetch)
    async with db.acquire() as conn:
        cid = await _new(conn, f"file://{tmp_path}", 1)
    crawl = _crawl(
        str(tmp_path), 1, glob="*.md", schemes={"file", "https"}, hosts=r"docs\.example\.com"
    )
    done = await folders.scan(db, cid, crawl)
    assert done is not None and done.skipped == []
    assert fetched == ["https://docs.example.com/policy.html"]
    held = await _members(db, cid)
    assert sorted(held) == ["https://docs.example.com/policy.html", "index.md", "pages/local.md"]
    page = held["https://docs.example.com/policy.html"]
    assert (page.title, page.source, page.media_type) == (
        "Policy",
        "https://docs.example.com/policy.html",
        extract.HTML,
    )


async def test_a_rescan_rechecks_every_reached_document_and_retires_the_unlinked(db, tmp_path):
    _write(tmp_path, "index.md", "# Index\n\nSee [A](pages/a.md) and [B](pages/b.md).")
    _write(tmp_path, "pages/a.md", "# A\n\nFirst words.")
    _write(tmp_path, "pages/b.md", "# B\n\nOther words.")
    async with db.acquire() as conn:
        cid = await _new(conn, f"file://{tmp_path}", 1)
    assert await folders.scan(db, cid, _crawl(str(tmp_path), 1, glob="*.md")) is not None
    before = await _members(db, cid)

    crawl = _crawl(str(tmp_path), 1, glob="*.md")
    same = await _rescan(db, cid, crawl)
    assert sorted(crawl.reads) == ["index.md", "pages/a.md", "pages/b.md"], "every one rechecked"
    assert (same.added, same.changed, same.retired, same.unchanged) == ([], [], [], 3)

    _write(tmp_path, "index.md", "# Index\n\nSee [A](pages/a.md) only.")
    _write(tmp_path, "pages/a.md", "# A\n\nNew words, a longer text than before.")
    done = await _rescan(db, cid, _crawl(str(tmp_path), 1, glob="*.md"))
    after = await _members(db, cid)
    assert sorted(after) == ["index.md", "pages/a.md"]
    assert after["pages/a.md"].id == before["pages/a.md"].id, "a changed linked file keeps its id"
    assert sorted(done.changed) == sorted([before["index.md"].id, before["pages/a.md"].id])
    assert done.retired == [(before["pages/b.md"].id, ("sales",))]


async def test_a_linked_file_the_egress_rule_refuses_is_reported_not_read(
    db, tmp_path, monkeypatch
):
    from provisa.security import sandbox_egress

    _write(tmp_path, "index.md", "# Index\n\nSee s3://private-bucket/secret.md for more.")
    refused: list[str] = []

    def require(fields, org_id=None):
        refused.append(fields["path"])
        raise sandbox_egress.PrivateDestinationRefused(fields["path"], "a private address")

    monkeypatch.setattr(sandbox_egress, "require_source_allowed", require)
    async with db.acquire() as conn:
        cid = await _new(conn, f"file://{tmp_path}", 1)
    crawl = _crawl(str(tmp_path), 1, glob="*.md", schemes={"file", "s3"}, hosts="private-bucket")
    done = await folders.scan(db, cid, crawl)
    assert done is not None and refused == ["s3://private-bucket/secret.md"]
    [skipped] = done.skipped
    assert skipped["path"] == "s3://private-bucket/secret.md"
    assert "could not be read" in skipped["reason"]


@pytest.mark.parametrize(
    ("name", "document"),
    [
        ("index.pdf", lambda target: pdf_with_link("Start at the policy.", target)),
        ("index.pptx", deck),
    ],
)
async def test_a_crawled_pdf_or_deck_is_read_and_its_link_is_followed(db, tmp_path, name, document):
    """REQ-2389 (amended 2026-12-19): a PDF and a PowerPoint deck are read by the Crawler, and the
    links each holds (a PDF's link annotation, a slide's hyperlink) are followed."""
    _write(tmp_path, "pages/a.md", "# A\n\nThe linked policy.")
    (tmp_path / name).write_bytes(document(f"file://{tmp_path}/pages/a.md"))
    async with db.acquire() as conn:
        cid = await _new(conn, f"file://{tmp_path}", 1)
    glob = f"*{Path(name).suffix}"
    crawl = _crawl(str(tmp_path), 1, glob=glob)
    done = await folders.scan(db, cid, crawl)
    assert done is not None and done.skipped == []
    held = await _members(db, cid)
    assert sorted(held) == [name, "pages/a.md"]


# -- each transport -----------------------------------------------------------------------------


class _Store:
    """Files on remote transports, by their full address; :meth:`remote_fs` stands in for
    files_glob.remote_fs, recording each address opened and the options it was opened with."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.opened: list[tuple[str, Any]] = []

    def remote_fs(self, url: str, options: Any) -> tuple[Any, str]:
        url = transport_url(url)
        self.opened.append((url, options))
        scheme, path = url.split("://", 1)
        return _FakeFs(self, scheme), path


class _FakeFs:
    def __init__(self, held: _Store, scheme: str) -> None:
        self.held = held
        self.scheme = scheme

    def _under(self, base: str) -> dict[str, bytes]:
        prefix = f"{self.scheme}://{base.rstrip('/')}/"
        return {k: v for k, v in self.held.files.items() if k.startswith(prefix)}

    def isdir(self, path: str) -> bool:
        return bool(self._under(path))

    def find(self, base: str, detail: bool = True) -> dict[str, dict]:
        return {
            k.split("://", 1)[1]: {
                "type": "file",
                "size": len(v),
                "ETag": hashlib.sha256(v).hexdigest(),
            }
            for k, v in self._under(base).items()
        }

    def cat_file(self, path: str) -> bytes:
        address = f"{self.scheme}://{path}"
        if address not in self.held.files:
            raise FileNotFoundError(address)
        return self.held.files[address]


@pytest.mark.parametrize(
    "root",
    [
        "ftp://files.example.com/docs",
        "sftp://reader@files.example.com/docs",
        "s3://bucket/docs",
        "s3a://bucket/docs",
        "onedrive://ana@contoso.com/docs",
        "gdrive://0AbCdEf/docs",
        "sharepoint://contoso.sharepoint.com/sites/hr/Documents/docs",
    ],
)
async def test_each_transport_is_crawled_with_its_links_and_its_sign_in(db, root, monkeypatch):
    base = transport_url(root)
    outside = base.rsplit("/", 1)[0] + "/shared/c.md"
    held = _Store(
        {
            f"{base}/index.md": b"# Index\n\nSee [A](pages/a.md) and [C](../shared/c.md).",
            f"{base}/pages/a.md": b"# A\n\nA page under the crawl.",
            outside: b"# C\n\nA file beside the crawl, reached by its link.",
        }
    )
    monkeypatch.setattr(files_glob, "remote_fs", held.remote_fs)
    signed: list[str] = []

    def storage(address: str) -> dict:
        signed.append(address)
        return {"sign_in_for": address}

    async with db.acquire() as conn:
        cid = await _new(conn, root, 1)
    done = await folders.scan(db, cid, _crawl(root, 1, glob="*.md", storage=storage))
    assert done is not None and done.skipped == [] and len(done.added) == 3
    members = await _members(db, cid)
    assert sorted(members) == sorted([outside, "index.md", "pages/a.md"])
    assert members["pages/a.md"].source == f"{root}/pages/a.md"
    assert members[outside].source == outside
    assert all(url.startswith(readers.scheme_of(base)) for url, _ in held.opened), "s3a is s3"
    assert (outside, {"sign_in_for": outside}) in held.opened, "a linked file signs in for itself"
    assert signed[0] == root and outside in signed


# -- the Library page's API ---------------------------------------------------------------------


def _request() -> Request:
    fake = types.SimpleNamespace(
        state=types.SimpleNamespace(
            identity=types.SimpleNamespace(user_id="alice", roles=[], acting_roles=[]),
            active_org_id="default",
        )
    )
    return cast("Request", fake)


_jobs: list[Any] = []


@pytest.fixture
def api(db, monkeypatch):
    monkeypatch.setattr(router, "_pool", lambda: db)
    monkeypatch.setattr(router, "_guard", lambda request: "default")
    monkeypatch.setattr(router, "_read_scope", lambda request: None)
    monkeypatch.setattr(router, "_acting_role", lambda request: "steward")
    monkeypatch.setattr(router, "_require_writes", lambda request, domains: None)
    _jobs.clear()
    monkeypatch.setattr(router, "_launch", _jobs.append)

    async def refresh(document_id, before):
        return None

    monkeypatch.setattr(router.domain_tables, "refresh_document", refresh)

    async def terms(pool, document, role, started_by):
        return None

    monkeypatch.setattr(term_finding_router, "find_terms_in", terms)


async def _ran() -> None:
    while _jobs:
        await _jobs.pop(0)


async def test_the_api_crawls_a_uri_with_no_files_source(api, tmp_path):
    _chain(tmp_path)
    added = await router.add_collection(
        {
            "kind": "folder",
            "uri": f"file://{tmp_path}",
            "glob": "*.md",
            "depth": 2,
            "domains": ["sales"],
        },
        _request(),
    )
    assert (added["uri"], added["source_id"], added["depth"], added["title"]) == (
        f"file://{tmp_path}",
        None,
        2,
        f"file://{tmp_path}",
    )
    assert (added["follow_schemes"], added["follow_host_pattern"], added["sign_in"]) == (
        [],
        None,
        None,
    )
    await _ran()
    detail = await router.get_collection(added["id"], _request())
    assert detail["scan_status"] == "ready", detail["scan_error"]
    assert sorted(d["member_path"] for d in detail["document_list"]) == [
        "index.md",
        "more/b.md",
        "pages/a.md",
    ]


async def test_a_crawl_is_read_back_with_the_expression_it_was_given(api, db, tmp_path):
    pattern = r"wiki\.example\.com|acme\.org"
    added = await router.add_collection(
        {
            "kind": "folder",
            "uri": f"file://{tmp_path}",
            "depth": 1,
            "follow_host_pattern": pattern,
            "domains": ["sales"],
        },
        _request(),
    )
    assert added["follow_host_pattern"] == pattern
    async with db.acquire() as conn:
        held = await folders.collection(conn, added["id"])
    assert held.follow(f"file://{tmp_path}").hosts == pattern


@pytest.mark.parametrize(("depth", "status"), [(1, "failed"), (0, "ready")])
async def test_a_crawl_that_holds_a_list_of_hosts_says_to_add_it_again(
    api, db, tmp_path, depth, status
):
    (tmp_path / "index.md").write_text("# Index\n")
    added = await router.add_collection(
        {"kind": "folder", "uri": f"file://{tmp_path}", "depth": depth, "domains": ["sales"]},
        _request(),
    )
    await _ran()
    async with db.acquire() as conn:
        await conn.execute_core(
            update(folders.collections_t)
            .where(folders.collections_t.c.id == added["id"])
            .values(follow_hosts=["docs.acme.com", "acme.org"])
        )
    await router.rescan_collection(added["id"], _request())
    await _ran()
    detail = await router.get_collection(added["id"], _request())
    assert detail["scan_status"] == status, detail["scan_error"]
    if status == "failed":
        assert "a list (docs.acme.com, acme.org)" in detail["scan_error"]
        assert "add it again" in detail["scan_error"]
    # What it had read stays.
    assert [d["member_path"] for d in detail["document_list"]] == ["index.md"]


async def test_a_crawl_s_drive_signs_in_with_its_own_secret_references(api, db, monkeypatch):
    from provisa.file_source import cloud_drive

    signed: list[dict] = []

    def options(source):
        signed.append(dict(source))
        return {"token": "t"}

    monkeypatch.setattr(cloud_drive, "drive_storage_options", options)
    sign_in = {"database": "tid", "username": "cid", "password": "${secret:GRAPH_SECRET}"}
    root = "sharepoint://contoso.sharepoint.com/sites/hr/Documents/policies"
    added = await router.add_collection(
        {"kind": "folder", "uri": root, "sign_in": sign_in, "depth": 1, "domains": ["sales"]},
        _request(),
    )
    while _jobs:  # its scan is not run here: Graph is not reached from this test
        _jobs.pop().close()
    assert added["sign_in"] == sign_in
    async with db.acquire() as conn:
        held = await folders.collection(conn, added["id"])
        crawl = await router._folder(conn, held, "default")
    assert isinstance(crawl, readers.Crawl) and crawl.storage_options == {"token": "t"}
    assert crawl.follow == readers.Follow(1, frozenset({"sharepoint"}), r"contoso\.sharepoint\.com")
    crawl.storage(f"{root}/../other/x.md")
    assert [s["path"] for s in signed] == [root, f"{root}/../other/x.md"]
    assert all(
        (s["database"], s["username"], s["password"]) == ("tid", "cid", "${secret:GRAPH_SECRET}")
        for s in signed
    )


@pytest.mark.parametrize(
    ("body", "says"),
    [
        ({"uri": "https://example.com/x"}, "does not read https://"),
        ({"uri": "s3://bucket/docs", "depth": 11}, "from 0 (the matched files only) to 10"),
        ({"uri": "s3://bucket/docs", "depth": "2"}, "a whole number"),
        ({"uri": "s3://bucket/docs", "follow_schemes": ["gopher"]}, "does not follow links on"),
        ({"uri": "s3://bucket/docs", "follow_host_pattern": ["a.com"]}, "one regular expression"),
        ({"uri": "s3://bucket/docs", "follow_host_pattern": "(a"}, "does not compile"),
        ({"uri": "s3://bucket/docs", "follow_host_pattern": "a)|(b"}, "does not compile"),
        ({"uri": "s3://bucket/docs", "follow_host_pattern": "(a+)+"}, "backtrack"),
        ({"uri": "s3://bucket/docs", "root": "x"}, "'root' is not set here"),
        ({"uri": "onedrive://a@b.com/d", "sign_in": {"password": "plain"}}, "secret reference"),
        (
            {"uri": "gdrive://F/d", "sign_in": {"mapping": {"refresh_token": "plain"}}},
            "secret reference",
        ),
        ({"uri": "gdrive://F/d", "sign_in": {"token": "${secret:X}"}}, "sign-in holds"),
        ({"source_id": "docs", "sign_in": {}}, "'sign_in' is not set here"),
        ({}, "names the URI it crawls or the files source"),
    ],
)
async def test_the_api_refuses_a_crawl_by_name(api, body, says):
    with pytest.raises(ApiError) as refused:
        await router.add_collection({"kind": "folder", "domains": ["sales"], **body}, _request())
    assert refused.value.code == "reference_library.invalid" and says in str(refused.value.detail)
    assert _jobs == []
