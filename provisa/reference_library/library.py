# Copyright (c) 2026 Kenneth Stott
# Canary: a0cd8e61-5db4-4049-8d52-2ea4c772a09f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Adding, refreshing, replacing and removing library documents (REQ-2185).

A document is added by a file or an http(s) URL, with domains (a list of domain ids, or ``*`` for
the whole org) and a status: an admin's document is kept; one the ontology adds when a steward
finds terms in it (REQ-2179) is proposed until someone keeps or discards it. A document already in
the library -- the same URL, or the same content -- is not added again (:class:`AlreadyInLibrary`
names it).

Refresh fetches a URL document again and replaces its content; a new version replaces a file
document's content with the uploaded file. Either keeps the document's place, status and domains,
and earlier content is not kept. Nothing is re-reviewed when content changes (REQ-2185, RESCANNED
ON DEMAND).

The content is read into sections (extract.py) and cut into passages (passages.py) before anything
is written, so a document that cannot be read leaves the library as it was. Nothing is embedded
here: a domain's sections table is searched by its ``natural_language`` companion embeddings
(REQ-2282, amended 2026-12-02).

From the Library page a document is added in one step (ADD NOW, INDEX IN THE BACKGROUND):
:func:`add_pending` makes it exist at once and :func:`index_pending`, in a background job, reads and
indexes it, reporting its index status on its row: indexing, with its progress where known; ready;
or failed, with the reason and a retry. A document is used, and can be cited, once it is ready
(:func:`require_ready`). Term finding's own add (:func:`add`) still reads first: its scan needs the
passages at once.
"""

# Requirements: REQ-2185

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from provisa.core.http_failure import describe_http_failure
from provisa.core.url_redaction import shown_address  # REQ-1575
from provisa.reference_library import extract, store
from provisa.reference_library.passages import cut

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

log = logging.getLogger(__name__)

#: The whole org, as a glossary term's ``*`` (provisa.core.glossary.ENTERPRISE_DOMAIN).
WHOLE_ORG = "*"
#: The largest document the library takes, in bytes.
MAX_BYTES = 20 * 1024 * 1024
#: How long a URL document's fetch may take, in seconds.
FETCH_TIMEOUT = 30.0


class LibraryRefused(ValueError):
    """A library change refused, said naming why; ``code`` and ``status`` for the API."""

    code = "reference_library.invalid"
    status = 400


class DocumentNotFound(LibraryRefused):
    code = "reference_library.not_found"
    status = 404

    def __init__(self, document_id: int) -> None:
        super().__init__(f"the reference library holds no document {document_id}")


class AlreadyInLibrary(LibraryRefused):
    code = "reference_library.already_in_library"
    status = 409

    def __init__(self, document_id: int, what: str) -> None:
        super().__init__(f"{what} is already in the reference library, as document {document_id}")
        self.document_id = document_id


class FetchFailed(LibraryRefused):
    code = "reference_library.fetch_failed"
    status = 502


class NotReady(LibraryRefused):
    """A document used before it is ready, said naming what it is waiting on."""

    code = "reference_library.not_ready"
    status = 409


class NotEditable(LibraryRefused):
    """REQ-2185 (amended 2026-12-19): a document whose text is not edited here, said naming why:
    a file on a mount Provisa does not write to, a fetched web page, a repository's file, a file
    that is not Markdown."""

    code = "reference_library.read_only"
    status = 409


class SourceChanged(LibraryRefused):
    """REQ-2185 (amended 2026-12-19): a mount's file that changed at its source since its editor
    opened it; the save is refused rather than overwrite that change."""

    code = "reference_library.source_changed"
    status = 409

    def __init__(self, address: str) -> None:
        self.address = shown_address(address)
        super().__init__(
            f"{self.address} changed at its source since it was opened for editing; it was not "
            f"overwritten: open it again to edit what it holds now"
        )


class NotFailed(LibraryRefused):
    code = "reference_library.not_failed"
    status = 409

    def __init__(self, document_id: int) -> None:
        super().__init__(f"document {document_id} has not failed: there is nothing to retry")


@dataclass(frozen=True)
class Embedder:
    """The org's vector model: its id and the call that embeds texts with it (the glossary terms'
    embeddings and a question's, terms.py and retrieve.py)."""

    model: str
    embed: Callable[[list[str]], Awaitable[list[list[float]]]]


@dataclass(frozen=True)
class Content:
    """A document's bytes as received, with the media type and charset they were read as."""

    data: bytes
    media_type: str
    charset: str | None
    name: str


def check_domains(raw: Any, known: Collection[str]) -> list[str]:
    """``raw`` as a document's domains: a non-empty list of the org's domain ids, or ``["*"]``."""
    if not isinstance(raw, list) or not raw or not all(isinstance(d, str) and d for d in raw):
        raise LibraryRefused('domains is a list of domain ids, or ["*"] for the whole org')
    domains = sorted(set(raw))
    if WHOLE_ORG in domains:
        if len(domains) > 1:
            raise LibraryRefused(
                f"{WHOLE_ORG!r} is the whole org and cannot be combined with a domain"
            )
        return domains
    unknown = [d for d in domains if d not in known]
    if unknown:
        raise LibraryRefused(f"the org has no domain {unknown[0]!r}")
    return domains


def check_url(url: Any) -> str:
    if (
        not isinstance(url, str)
        or urlsplit(url).scheme not in ("http", "https")
        or not urlsplit(url).netloc
    ):
        raise LibraryRefused("a document's URL is an http(s) address")
    return url


def file_content(name: Any, data: bytes) -> Content:
    if not isinstance(name, str) or not name.strip():
        raise LibraryRefused("a file document is named by its file name")
    if len(data) > MAX_BYTES:
        raise LibraryRefused(f"{name!r} is larger than {MAX_BYTES // (1024 * 1024)} MB")
    return Content(data, _readable(lambda: extract.media_type_of_name(name)), None, name)


def written_title(title: Any) -> str:
    """A written document's title: it names the document and its ``<title>.md`` file."""
    named = _given_title(title)
    if named is None:
        raise LibraryRefused("a document written here is named by its title")
    return named


def written_content(title: str, text: Any) -> Content:
    """REQ-2185 (amended 2026-12-18): a document written in Provisa, as the uploaded Markdown file
    ``<title>.md`` it is read and indexed as."""
    return file_content(f"{title}.md", _markdown(text).encode("utf-8"))


def _markdown(text: Any) -> str:
    if not isinstance(text, str) or not text.strip():
        raise LibraryRefused("a document written here has Markdown text")
    return text


def _readable(read: Callable[[], Any]) -> Any:
    try:
        return read()
    except extract.UnreadableDocument as exc:
        raise LibraryRefused(str(exc)) from None


async def fetch(url: str, org_id: str | None) -> Content:
    """The document ``url`` serves now, each hop held to the org's egress rule (REQ-2006)."""
    import httpx

    from provisa.security import sandbox_egress

    try:
        async with httpx.AsyncClient(
            timeout=FETCH_TIMEOUT,
            follow_redirects=True,
            event_hooks=sandbox_egress.http_event_hooks(org_id),
        ) as client:
            async with client.stream("GET", url) as response:
                if response.status_code >= 400:
                    raise FetchFailed(f"{shown_address(url)} answered {response.status_code}")
                media_type, charset = _readable(
                    lambda: extract.media_type_of_response(
                        response.headers.get("content-type"), url
                    )
                )
                data = b""
                async for chunk in response.aiter_bytes():
                    data += chunk
                    if len(data) > MAX_BYTES:
                        raise LibraryRefused(
                            f"{shown_address(url)} serves more than {MAX_BYTES // (1024 * 1024)} MB"
                        )
    except httpx.HTTPError as exc:
        raise FetchFailed(f"could not be fetched: {describe_http_failure(exc)}") from None
    except sandbox_egress.PrivateDestinationRefused as exc:
        raise LibraryRefused(str(exc)) from None
    return Content(data, media_type, charset, url)


@dataclass(frozen=True)
class _Read:
    title: str | None
    sha256: str
    passages: list[store.StoredPassage]
    #: How a PDF or plain text was read (REQ-2389, amended 2026-12-19); none of it for any
    #: other format.
    reading: store.Reading = store.UNREAD


async def read_content(content: Content, model_db: Database) -> _Read:
    """``content`` read into its title, digest and passages; nothing is written. ``model_db``:
    the org's model database the caller holds, where a PDF's kept reading profile and the org's
    model for reading PDFs are found (REQ-2389, amended 2026-12-19)."""
    return await _read(content, model_db)


async def _read(content: Content, model_db: Database) -> _Read:
    from provisa.reference_library import structure_model

    sha256 = hashlib.sha256(content.data).hexdigest()
    reading = store.UNREAD
    if content.media_type in (extract.PDF, extract.PLAIN):
        # REQ-2389 (amended 2026-12-19): a PDF or plain text the rules find no structure in may be
        # read by a profile from the org's model, kept for its content.
        try:
            if content.media_type == extract.PDF:
                document, reading = await structure_model.read_pdf(
                    content.data, content.name, sha256, model_db
                )
            else:
                document, reading = await structure_model.read_text(
                    content.data, content.name, content.charset, sha256, model_db
                )
        except (extract.UnreadableDocument, structure_model.ModelUnavailable) as exc:
            raise LibraryRefused(str(exc)) from None
    else:
        document = _readable(
            lambda: extract.read(content.data, content.media_type, content.name, content.charset)
        )
    return _Read(
        title=document.title, sha256=sha256, passages=stored_passages(document), reading=reading
    )


def stored_passages(document: extract.Document) -> list[store.StoredPassage]:
    """``document`` cut into its passages, as the library holds them."""
    return [
        store.StoredPassage(
            p.ordinal,
            p.section,
            p.page,
            p.text,
            heading_path=store.PATH_SEPARATOR.join(p.path) or None,
            parent_ordinal=p.parent,
            continues=p.continues,
        )
        for p in cut(document)
    ]


def name_title(name: str) -> str:
    """A document's title before it has been read: the last part of its file name or address."""
    path = urlsplit(name).path if "://" in name else name
    return path.rstrip("/").rsplit("/", 1)[-1] or name


def _given_title(given: Any) -> str | None:
    if given is not None and not isinstance(given, str):
        raise LibraryRefused("a document's title is text")
    return given.strip() if given and given.strip() else None


def _title(given: Any, read: _Read, content: Content) -> str:
    return _given_title(given) or read.title or name_title(content.name)


async def add(
    conn: Connection,
    content: Content,
    *,
    source_kind: str,
    domains: Sequence[str],
    status: str,
    added_by: str | None,
    model_db: Database,
    title: Any = None,
) -> int:
    """Add a document; its id. ``domains`` are checked (:func:`check_domains`) by the caller.
    ``model_db``: the org's model database ``conn`` is from, where a PDF is read
    (:func:`read_content`)."""
    if status not in store.STATUSES:
        raise LibraryRefused(f"a document's status is proposed or kept, not {status!r}")
    if source_kind == store.URL:
        existing = await store.find_url(conn, content.name)
        if existing is not None:
            raise AlreadyInLibrary(existing, content.name)
    read = await _read(content, model_db)
    existing = await store.find_content(conn, read.sha256)
    if existing is not None:
        raise AlreadyInLibrary(existing, f"the content of {content.name!r}")
    async with conn.transaction():
        return await store.insert_document(
            conn,
            title=_title(title, read, content),
            source_kind=source_kind,
            source=content.name,
            media_type=content.media_type,
            content_sha256=read.sha256,
            status=status,
            added_by=added_by,
            domains=domains,
            passages=read.passages,
            reading=read.reading,
        )


async def add_pending(
    conn: Connection,
    *,
    source_kind: str,
    source: str,
    content: Content | None,
    domains: Sequence[str],
    status: str,
    added_by: str | None,
    launch: str,
    title: Any = None,
    markdown: str | None = None,
) -> int:
    """Add a document that exists at once and is read in the background (:func:`index_pending`);
    its id. ``content`` is a file's; a URL is fetched by the job. What can be refused without
    reading it is refused here: a URL or a file already in the library. ``markdown``: a document
    written in Provisa, whose ``content`` is that text as its ``<title>.md`` file."""
    named = _given_title(title) or name_title(source)
    if source_kind == store.URL:
        existing = await store.find_url(conn, source)
        if existing is not None:
            raise AlreadyInLibrary(existing, source)
        digest = media_type = ""
        pending = None
    else:
        assert content is not None
        digest = hashlib.sha256(content.data).hexdigest()
        existing = await store.find_content(conn, digest)
        if existing is not None:
            raise AlreadyInLibrary(existing, f"the content of {content.name!r}")
        media_type, pending = content.media_type, content.data
    async with conn.transaction():
        return await store.insert_pending(
            conn,
            title=named,
            source_kind=source_kind,
            source=source,
            media_type=media_type,
            content_sha256=digest,
            pending=pending,
            status=status,
            added_by=added_by,
            domains=domains,
            launch=launch,
            markdown=markdown,
        )


class _IndexingEnded(Exception):
    """The document stopped indexing while its job ran: it was removed or given up on."""


#: What a job that a server's shutdown cut off says.
SHUTDOWN = "the server stopped while the document was being indexed; retry it"


async def index_pending(
    pool: Database,
    document_id: int,
    org_id: str | None,
) -> store.DocumentRow | None:
    """Read and index a document added by :func:`add_pending`; the document once it is ready, or
    None when it did not get there. Whatever stops it is written on the document, by name, for a
    retry: the job never leaves a document indexing. A document removed meanwhile just ends it."""

    async def report(step: str, done: int | None = None, total: int | None = None) -> None:
        async with pool.acquire() as conn:
            if not await store.record_index_progress(
                conn, document_id, step=step, done=done, total=total
            ):
                raise _IndexingEnded

    try:
        await report("reading")
        async with pool.acquire() as conn:
            held = await _held(conn, document_id)
            pending = await store.pending_content(conn, document_id)
        if held.source_kind == store.URL:
            content = await fetch(held.source, org_id)
        elif pending is None:
            raise LibraryRefused(f"{held.source!r} is no longer held: add the file again")
        else:
            content = Content(pending, held.media_type, None, held.source)
        await report("indexing")
        read = await _read(content, pool)
        async with pool.acquire() as conn:
            other = await store.find_content(conn, read.sha256)
            if other is not None and other != document_id:
                raise AlreadyInLibrary(other, f"the content of {content.name!r}")
            read_title = read.title if held.title == name_title(held.source) else None
            async with conn.transaction():
                finished = await store.finish_indexing(
                    conn,
                    document_id,
                    title=read_title or held.title,
                    media_type=content.media_type,
                    content_sha256=read.sha256,
                    passages=read.passages,
                    reading=read.reading,
                )
            return await store.document(conn, document_id) if finished else None
    except (_IndexingEnded, DocumentNotFound):
        log.info("indexing of library document %s ended: it is no longer indexing", document_id)
        return None
    except asyncio.CancelledError:  # the process is shutting down (shutdown_background)
        async with pool.acquire() as conn:
            await store.fail_indexing(conn, document_id, SHUTDOWN)
        raise
    except Exception as exc:  # the reason is written on the document, for a retry
        log.warning("indexing of library document %s failed: %s", document_id, exc)
        async with pool.acquire() as conn:
            await store.fail_indexing(conn, document_id, str(exc) or type(exc).__name__)
        return None


async def _held(conn: Connection, document_id: int) -> store.DocumentRow:
    found = await store.document(conn, document_id)
    if found is None:
        raise DocumentNotFound(document_id)
    return found


def require_ready(document: store.DocumentRow) -> None:
    """Refuse a document that is not ready, saying what it is waiting on (citations and assistants
    use a document once it is ready)."""
    if document.index_status == store.INDEXING:
        raise NotReady(
            f"{document.title!r} is still being indexed: it can be used once it is ready"
        )
    if document.index_status == store.FAILED:
        raise NotReady(f"{document.title!r} could not be indexed: {document.index_error}")


async def retry(conn: Connection, document_id: int, launch: str) -> None:
    """Put a failed document back to indexing, for its job to run again in ``launch``."""
    await _held(conn, document_id)
    if not await store.begin_retry(conn, document_id, launch):
        raise NotFailed(document_id)


async def _ready(conn: Connection, document_id: int) -> store.DocumentRow:
    held = await _held(conn, document_id)
    require_ready(held)
    return held


async def refresh(
    conn: Connection, document_id: int, org_id: str | None, *, model_db: Database
) -> None:
    """Fetch a URL document again and replace its content with what the URL serves now."""
    held = await _ready(conn, document_id)
    _not_a_member(held)
    if held.source_kind != store.URL:
        raise LibraryRefused(
            f"document {document_id} was uploaded as a file: upload a new version of it instead"
        )
    content = await fetch(held.source, org_id)
    await _replace(conn, held, content, await _read(content, model_db), source=None, refreshed=True)


def _not_a_member(held: store.DocumentRow) -> None:
    """Refuse to refresh or replace a file of a folder or repository by itself (REQ-2389): its
    content is what its folder or repository holds, read again by a rescan of it."""
    if held.collection_id is not None:
        raise LibraryRefused(
            f"document {held.id} is {held.member_path!r} of a folder or repository: rescan it to "
            f"read the file again"
        )


async def replace_read(
    conn: Connection, held: store.DocumentRow, content: Content, read: _Read, *, stamp: str | None
) -> None:
    """A folder's or repository's file read again (REQ-2389): its content replaced as a refresh
    replaces a URL document's, and the stamp it was read at taken."""
    await _replace(conn, held, content, read, source=None, refreshed=True, stamp=stamp)


async def _replace(
    conn: Connection,
    held: store.DocumentRow,
    content: Content,
    read: _Read,
    *,
    source: str | None,
    refreshed: bool,
    stamp: str | None = None,
    markdown: str | None = None,
) -> None:
    """The document's content replaced by ``read``. Content that is what the document already held
    keeps its citations (REQ-2389): its words are the same, however its text is written now, so a
    citation that was current stays so."""
    from provisa.reference_library import citations

    unchanged = read.sha256 == held.content_sha256
    async with conn.transaction():
        current = await citations.current_ids(conn, held.id) if unchanged else []
        await store.replace_content(
            conn,
            held.id,
            media_type=content.media_type,
            content_sha256=read.sha256,
            passages=read.passages,
            source=source,
            refreshed=refreshed,
            stamp=stamp,
            markdown=markdown,
            reading=read.reading,
        )
        if current:
            await citations.keep_current(conn, current)


async def correct_reading(
    conn: Connection, document_id: int, profile: Any, by: str | None
) -> store.Reading:
    """REQ-2389 (amended 2026-12-19): a steward's correction of a PDF's or plain text's reading
    profile, its sections found again by it from the lines kept for it. Its content is unchanged,
    so its citations that were current stay so. Refused naming why when the document is not a PDF
    or plain text the rules found no structure in, or the profile is not one or does not fit
    it."""
    from provisa.reference_library import citations, structure_model

    held = await _ready(conn, document_id)
    reading = await store.reading(conn, document_id)
    assert reading is not None
    try:
        document, corrected = structure_model.correct(reading, profile, held.source, by)
    except (extract.ProfileRefused, extract.UnreadableDocument) as exc:
        raise LibraryRefused(str(exc)) from None
    assert corrected.structure is not None and corrected.profile is not None
    async with conn.transaction():
        current = await citations.current_ids(conn, document_id)
        await store.restructure(
            conn,
            document_id,
            structure=corrected.structure,
            profile=corrected.profile,
            passages=stored_passages(document),
        )
        if current:
            await citations.keep_current(conn, current)
    return corrected


async def new_version(
    conn: Connection, document_id: int, content: Content, *, model_db: Database
) -> None:
    """Replace a file document's content with an uploaded file, which names it from now on."""
    held = await _ready(conn, document_id)
    _not_a_member(held)
    if held.source_kind != store.FILE:
        raise LibraryRefused(
            f"document {document_id} was added from its URL: refresh it to fetch it again instead"
        )
    if held.authored:
        raise LibraryRefused(
            f"document {document_id} was written in Provisa: edit its Markdown instead"
        )
    read = await _read(content, model_db)
    other = await store.find_content(conn, read.sha256)
    if other is not None and other != document_id:
        raise AlreadyInLibrary(other, f"the content of {content.name!r}")
    await _replace(conn, held, content, read, source=content.name, refreshed=False)


async def rewrite(conn: Connection, document_id: int, text: Any, *, model_db: Database) -> None:
    """REQ-2185 (amended 2026-12-18): a document written in Provisa saved again with its edited
    Markdown, read and indexed as its ``<title>.md`` file is. An uploaded or fetched document is
    not edited in place; a folder's Markdown file is edited on its mount (amended 2026-12-19,
    :func:`prepare_mount_edit`)."""
    held = await _ready(conn, document_id)
    if not held.authored:
        raise _not_written_here(document_id)
    content = written_content(held.title, text)
    read = await _read(content, model_db)
    other = await store.find_content(conn, read.sha256)
    if other is not None and other != document_id:
        raise AlreadyInLibrary(other, f"the content of {content.name!r}")
    await _replace(conn, held, content, read, source=content.name, refreshed=False, markdown=text)


def _not_written_here(document_id: int) -> LibraryRefused:
    return LibraryRefused(
        f"document {document_id} was not written in Provisa: it is not edited in place"
    )


def require_mount_markdown(held: store.DocumentRow) -> str:
    """REQ-2185 (amended 2026-12-19): the path in its folder of a document whose Markdown is
    edited on its mount; refused naming why for any other document not written in Provisa."""
    if held.collection_id is None or held.member_path is None:
        raise _not_written_here(held.id)
    if held.media_type != extract.MARKDOWN:
        raise NotEditable(
            f"{held.member_path!r} is not a Markdown file: only a Markdown file is edited here"
        )
    return held.member_path


@dataclass(frozen=True)
class MountEdit:
    """A mount's Markdown file as its edit will index it, read before the file is written: its
    content and what it reads into."""

    held: store.DocumentRow
    content: Content
    read: _Read


async def prepare_mount_edit(
    conn: Connection, document_id: int, text: Any, *, model_db: Database
) -> MountEdit:
    """REQ-2185 (amended 2026-12-19): the edited Markdown of a mount's file, read and checked
    before anything is written: it is text, it reads, and no other document holds it."""
    held = await _ready(conn, document_id)
    path = require_mount_markdown(held)
    content = Content(_markdown(text).encode("utf-8"), extract.MARKDOWN, None, path)
    read = await _read(content, model_db)
    other = await store.find_content(conn, read.sha256)
    if other is not None and other != document_id:
        raise AlreadyInLibrary(other, f"the content of {path!r}")
    return MountEdit(held, content, read)


async def finish_mount_edit(conn: Connection, edit: MountEdit, stamp: str | None) -> None:
    """The mount's file written back: its document indexed again as a written document's is
    saved, at ``stamp``, the version its store gives the file now."""
    await _replace(
        conn, edit.held, edit.content, edit.read, source=None, refreshed=False, stamp=stamp
    )


async def keep(conn: Connection, document_id: int) -> None:
    """Keep a proposed document."""
    held = await _held(conn, document_id)
    if held.status != store.PROPOSED:
        raise LibraryRefused(f"document {document_id} is already kept")
    await store.set_status(conn, document_id, store.KEPT)


async def set_domains(conn: Connection, document_id: int, domains: Sequence[str]) -> None:
    """Change a document's domains; ``domains`` are checked by the caller."""
    await _held(conn, document_id)
    await store.set_domains(conn, document_id, domains)


async def rename(conn: Connection, document_id: int, title: Any) -> None:
    if not isinstance(title, str) or not title.strip():
        raise LibraryRefused("a document's title is text")
    await _held(conn, document_id)
    await store.set_title(conn, document_id, title.strip())


async def remove(conn: Connection, document_id: int) -> None:
    """Remove a document (or discard a proposed one): no assistant draws on it from now on."""
    if not await store.remove(conn, document_id):
        raise DocumentNotFound(document_id)
