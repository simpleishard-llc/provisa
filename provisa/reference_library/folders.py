# Copyright (c) 2026 Kenneth Stott
# Canary: c2975cce-239d-4ee9-810e-74b8d40340aa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Folders and GitHub repositories in the library (REQ-2389).

A folder is a root under a files source's directory and a glob; a GitHub repository is its address,
a branch or tag and a glob. Each file the glob matches, outside the excluded directories, is one
library document of the collection, with the collection's domains, kept. Adding one makes it exist
at once and scans it in the background, as a document is indexed (ADD NOW, INDEX IN THE BACKGROUND).

A scan (:func:`scan`) adds the files not yet read, reads again those whose stamp moved and
re-indexes the ones whose content changed -- a file read again to the same content keeps its
passages and citations and only takes its new stamp -- and retires the documents whose file is
gone. A repository's first scan reads its tree; each later one reads only the files GitHub says
changed since the last commit read (readers.Repository). What a scan could not take is reported
on the collection, by path and reason, never dropped: a file the library cannot read, one whose
content another document already holds, one larger than the library takes.
"""

# Requirements: REQ-2389

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, insert, or_, select, update

from provisa.core.schema_org import reference_collections as collections_t
from provisa.core.schema_org import reference_documents as documents_t
from provisa.reference_library import extract, library, readers, store

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

log = logging.getLogger(__name__)

FOLDER = store.FOLDER
GITHUB = store.GITHUB
KINDS = (FOLDER, GITHUB)
#: A collection's scan status: running, done, or stopped with a reason and a rescan.
SCANNING = "scanning"
READY = "ready"
FAILED = "failed"
#: The most files one collection holds as documents.
MAX_FILES = 5000


class CollectionNotFound(library.LibraryRefused):
    code = "reference_library.collection_not_found"
    status = 404

    def __init__(self, collection_id: int) -> None:
        super().__init__(f"the reference library holds no folder or repository {collection_id}")
        self.collection_id = collection_id


class ScanRunning(library.LibraryRefused):
    code = "reference_library.scan_running"
    status = 409

    def __init__(self, title: str) -> None:
        super().__init__(f"{title!r} is being scanned now; rescan it once that scan has ended")
        self.title = title


@dataclass(frozen=True)
class CollectionRow:
    id: int
    title: str
    source_kind: str
    source_id: str | None
    root: str
    ref: str | None
    token: str | None
    glob: str
    exclude_dirs: tuple[str, ...]
    domains: tuple[str, ...]
    last_commit: str | None
    added_by: str | None
    added_at: datetime
    scan_status: str
    scan_error: str | None
    scanned_at: datetime | None
    scan_report: dict | None
    documents: int = 0


_COLUMNS = (
    collections_t.c.id,
    collections_t.c.title,
    collections_t.c.source_kind,
    collections_t.c.source_id,
    collections_t.c.root,
    collections_t.c.ref,
    collections_t.c.token,
    collections_t.c.glob,
    collections_t.c.exclude_dirs,
    collections_t.c.domains,
    collections_t.c.last_commit,
    collections_t.c.added_by,
    collections_t.c.added_at,
    collections_t.c.scan_status,
    collections_t.c.scan_error,
    collections_t.c.scanned_at,
    collections_t.c.scan_report,
)


# -- what an added folder or repository is checked for ------------------------------------------


def check_glob(raw: Any) -> str:
    """``raw`` as a collection's glob; none given is every file at any depth (REQ-2389)."""
    if raw is None:
        return readers.DEFAULT_GLOB
    try:
        glob = readers.check_relative(raw, "a glob")
    except readers.ReadRefused as exc:
        raise library.LibraryRefused(str(exc)) from None
    if not glob:
        raise library.LibraryRefused("a glob names the files to read, such as **/*.md")
    return glob


def check_exclude_dirs(raw: Any) -> list[str]:
    """``raw`` as the directory names a collection is read without; none given is the default
    set (.git, node_modules and the like, REQ-2389)."""
    if raw is None:
        return list(readers.DEFAULT_EXCLUDED_DIRS)
    if not isinstance(raw, list) or not all(
        isinstance(d, str) and d.strip() and "/" not in d for d in raw
    ):
        raise library.LibraryRefused("excluded directories are a list of directory names")
    return sorted({d.strip() for d in raw})


def check_root(raw: Any) -> str:
    """``raw`` as a folder's path under its files source's directory ('' is the directory)."""
    try:
        return readers.check_relative("" if raw is None else raw, "a folder's root")
    except readers.ReadRefused as exc:
        raise library.LibraryRefused(str(exc)) from None


def check_repository(raw: Any) -> readers.RepositoryAddress:
    try:
        return readers.repository_address(raw)
    except readers.ReadRefused as exc:
        raise library.LibraryRefused(str(exc)) from None


def check_token(raw: Any) -> str | None:
    """``raw`` as a repository's token: a secret reference (``${secret:NAME}``), resolved each
    time the repository is read; a token itself is never stored. None reads a public one."""
    from provisa.core.secrets import _SECRET_PATTERN

    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or _SECRET_PATTERN.fullmatch(raw.strip()) is None:
        raise library.LibraryRefused(
            "a repository's token is a secret reference, such as ${secret:NAME}; "
            "the token itself is never stored"
        )
    return raw.strip()


def check_ref(raw: Any) -> str | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or not raw.strip() or any(c.isspace() for c in raw.strip()):
        raise library.LibraryRefused("a repository's branch or tag is its name")
    return raw.strip()


# -- the store ---------------------------------------------------------------------------------


def _row(r: Any, counts: dict[int, int]) -> CollectionRow:
    values = list(r)
    values[8] = tuple(values[8] or ())
    values[9] = tuple(values[9] or ())
    return CollectionRow(*values, documents=counts.get(r[0], 0))


async def collections(
    conn: Connection, *, ids: Collection[int] | None = None
) -> list[CollectionRow]:
    """The library's folders and repositories, newest first, each with how many documents."""
    query = select(*_COLUMNS).order_by(collections_t.c.added_at.desc(), collections_t.c.id)
    if ids is not None:
        query = query.where(collections_t.c.id.in_(list(ids)))
    rows = (await conn.execute_core(query)).fetchall()
    found = [r[0] for r in rows]
    counts: dict[int, int] = {}
    if found:
        result = await conn.execute_core(
            select(documents_t.c.collection_id, func.count())
            .where(documents_t.c.collection_id.in_(found))
            .group_by(documents_t.c.collection_id)
        )
        counts = {int(c): int(n) for c, n in result.fetchall()}
    return [_row(r, counts) for r in rows]


async def collection(conn: Connection, collection_id: int) -> CollectionRow:
    found = await collections(conn, ids=[collection_id])
    if not found:
        raise CollectionNotFound(collection_id)
    return found[0]


async def add(
    conn: Connection,
    *,
    title: str,
    source_kind: str,
    source_id: str | None,
    root: str,
    ref: str | None,
    token: str | None,
    glob: str,
    exclude_dirs: Sequence[str],
    domains: Sequence[str],
    added_by: str | None,
    launch: str,
) -> int:
    """A folder or repository that exists from now on, scanning in ``launch``; its id."""
    assert source_kind in KINDS
    result = await conn.execute_core(
        insert(collections_t)
        .values(
            title=title,
            source_kind=source_kind,
            source_id=source_id,
            root=root,
            ref=ref,
            token=token,
            glob=glob,
            exclude_dirs=list(exclude_dirs),
            domains=list(domains),
            added_by=added_by,
            scan_status=SCANNING,
            scan_launch=launch,
            scan_progress_at=func.now(),
        )
        .returning(collections_t.c.id)
    )
    return int(result.fetchone()[0])


async def begin_rescan(conn: Connection, collection_id: int, launch: str) -> None:
    """The collection back to scanning, in ``launch``; refused while a scan of it runs."""
    held = await collection(conn, collection_id)
    result = await conn.execute_core(
        update(collections_t)
        .where(collections_t.c.id == collection_id, collections_t.c.scan_status != SCANNING)
        .values(
            scan_status=SCANNING,
            scan_error=None,
            scan_report=None,
            scan_launch=launch,
            scan_progress_at=func.now(),
        )
        .returning(collections_t.c.id)
    )
    if result.fetchone() is None:
        raise ScanRunning(held.title)


async def _progress(conn: Connection, collection_id: int, report: dict) -> bool:
    """What the scan has done so far, if the collection is still scanning; False when it is not
    (it was removed or given up on), and the scan stops there."""
    result = await conn.execute_core(
        update(collections_t)
        .where(collections_t.c.id == collection_id, collections_t.c.scan_status == SCANNING)
        .values(scan_report=report, scan_progress_at=func.now())
        .returning(collections_t.c.id)
    )
    return result.fetchone() is not None


async def _finish(conn: Connection, collection_id: int, report: dict, commit: str | None) -> None:
    values: dict[str, Any] = {
        "scan_status": READY,
        "scan_error": None,
        "scan_report": report,
        "scanned_at": func.now(),
    }
    if commit is not None:
        values["last_commit"] = commit
    await conn.execute_core(
        update(collections_t)
        .where(collections_t.c.id == collection_id, collections_t.c.scan_status == SCANNING)
        .values(**values)
    )


async def fail(conn: Connection, collection_id: int, reason: str) -> None:
    await conn.execute_core(
        update(collections_t)
        .where(collections_t.c.id == collection_id, collections_t.c.scan_status == SCANNING)
        .values(scan_status=FAILED, scan_error=reason)
    )


class CollectionInUse(library.LibraryRefused):
    code = "reference_library.collection_in_use"
    status = 409

    def __init__(self, collection_id: int, names: str) -> None:
        super().__init__(f"folder or repository {collection_id} is used by {names}")
        self.collection_id = collection_id
        self.names = names


def _in_use(collection_id: int) -> Any:
    def refused(blocking: list[Any]) -> Exception:
        names = ", ".join(d.label or d.name or str(d.ref.id) for d in blocking)
        return CollectionInUse(collection_id, names)

    return refused


async def remove(conn: Connection, collection_id: int) -> list[int]:
    """Remove the collection and its documents, through the consequences gate (REQ-1969); the
    ids of the documents removed."""
    from provisa.core.repositories.consequences import admit_delete
    from provisa.core.repositories.integrity import ObjectRef

    await collection(conn, collection_id)
    await admit_delete(
        conn, ObjectRef("reference_collection", collection_id), _in_use(collection_id)
    )
    held = await member_ids(conn, collection_id)
    result = await conn.execute_core(
        delete(collections_t)
        .where(collections_t.c.id == collection_id)
        .returning(collections_t.c.id)
    )
    if result.fetchone() is None:
        raise CollectionNotFound(collection_id)
    return held


async def member_ids(conn: Connection, collection_id: int) -> list[int]:
    result = await conn.execute_core(
        select(documents_t.c.id)
        .where(documents_t.c.collection_id == collection_id)
        .order_by(documents_t.c.id)
    )
    return [int(r[0]) for r in result.fetchall()]


@dataclass(frozen=True)
class _Held:
    document_id: int
    stamp: str | None
    sha256: str


async def _members(conn: Connection, collection_id: int) -> dict[str, _Held]:
    result = await conn.execute_core(
        select(
            documents_t.c.member_path,
            documents_t.c.id,
            documents_t.c.member_stamp,
            documents_t.c.content_sha256,
        ).where(documents_t.c.collection_id == collection_id)
    )
    return {path: _Held(int(i), stamp, sha) for path, i, stamp, sha in result.fetchall()}


async def _set_stamp(conn: Connection, document_id: int, stamp: str | None) -> None:
    await conn.execute_core(
        update(documents_t).where(documents_t.c.id == document_id).values(member_stamp=stamp)
    )


# -- a scan ------------------------------------------------------------------------------------


@dataclass
class Scanned:
    """What a scan did: the documents it added and re-indexed, and those it retired."""

    added: list[int] = field(default_factory=list)
    changed: list[int] = field(default_factory=list)
    #: Each retired document with the domains it had, whose tables lose its rows.
    retired: list[tuple[int, tuple[str, ...]]] = field(default_factory=list)
    unchanged: int = 0
    skipped: list[dict] = field(default_factory=list)
    to_read: int = 0
    read: int = 0

    def report(self) -> dict:
        return {
            "added": len(self.added),
            "changed": len(self.changed),
            "unchanged": self.unchanged,
            "retired": len(self.retired),
            "skipped": self.skipped,
            "to_read": self.to_read,
            "read": self.read,
        }


class _ScanEnded(Exception):
    """The collection stopped scanning while its job ran: it was removed or given up on."""


#: What a scan that a server's shutdown cut off says.
SHUTDOWN = "the server stopped while the folder was being scanned; rescan it"


async def scan(pool: Database, collection_id: int, reader: readers.Reader) -> Scanned | None:
    """Scan the collection with ``reader``; what it did, or None when the scan did not finish.
    Whatever stops it is written on the collection, by name, for a rescan."""
    done = Scanned()
    try:
        async with pool.acquire() as conn:
            held = await collection(conn, collection_id)
            members = await _members(conn, collection_id)
        changes = await reader.changes({p: m.stamp for p, m in members.items()}, held.last_commit)
        total = (
            len(members)
            + len(changes.read)
            - len(changes.removed)
            - sum(p.path in members for p in changes.read)
        )
        if total > MAX_FILES:
            raise library.LibraryRefused(
                f"{held.title!r} holds {total} documents, more than the {MAX_FILES} a folder or "
                f"repository may; narrow its glob"
            )
        done.unchanged = changes.unchanged
        done.to_read = len(changes.read)
        await _report(pool, collection_id, done)
        # The missing first: a renamed file's content is then no other document's.
        for path in changes.removed:
            async with pool.acquire() as conn:
                gone = await store.document(conn, members[path].document_id)
                if gone is not None and await store.remove(conn, gone.id):
                    done.retired.append((gone.id, gone.domains))
        for found in changes.read:
            await _take(pool, held, reader, found, members.get(found.path), done)
            done.read += 1
            await _report(pool, collection_id, done)
        async with pool.acquire() as conn:
            await _finish(conn, collection_id, done.report(), changes.commit)
        return done
    except (_ScanEnded, CollectionNotFound):
        log.info("scan of library collection %s ended: it is no longer scanning", collection_id)
        return None
    except asyncio.CancelledError:  # the process is shutting down (shutdown_background)
        async with pool.acquire() as conn:
            await fail(conn, collection_id, SHUTDOWN)
        raise
    except Exception as exc:  # the reason is written on the collection, for a rescan
        log.warning("scan of library collection %s failed: %s", collection_id, exc)
        async with pool.acquire() as conn:
            await fail(conn, collection_id, str(exc) or type(exc).__name__)
        return None


async def _report(pool: Database, collection_id: int, done: Scanned) -> None:
    async with pool.acquire() as conn:
        if not await _progress(conn, collection_id, done.report()):
            raise _ScanEnded


async def _take(
    pool: Database,
    held: CollectionRow,
    reader: readers.Reader,
    found: readers.Found,
    member: _Held | None,
    done: Scanned,
) -> None:
    """Read ``found`` and add it, re-index it or, when its content is what was read before, only
    take its new stamp. A file that cannot be taken is reported with why."""

    def skip(reason: str) -> None:
        done.skipped.append({"path": found.path, "reason": reason})

    if found.size is not None and found.size > library.MAX_BYTES:
        skip(f"larger than {library.MAX_BYTES // (1024 * 1024)} MB")
        return
    try:
        data = await reader.read(found)
        if len(data) > library.MAX_BYTES:
            skip(f"larger than {library.MAX_BYTES // (1024 * 1024)} MB")
            return
        name = found.path.rsplit("/", 1)[-1]
        content = library.Content(data, extract.media_type_of_name(name), None, found.path)
        if member is not None and hashlib.sha256(data).hexdigest() == member.sha256:
            async with pool.acquire() as conn:
                await _set_stamp(conn, member.document_id, found.stamp)
            done.unchanged += 1
            return
        read = await library.read_content(content)
    except (readers.ReadRefused, extract.UnreadableDocument, library.LibraryRefused) as exc:
        skip(str(exc))
        return
    async with pool.acquire() as conn:
        other = await store.find_content(conn, read.sha256)
        if other is not None and (member is None or other != member.document_id):
            skip(f"its content is already in the library, as document {other}")
            return
        if member is not None:
            document = await store.document(conn, member.document_id)
            assert document is not None
            await library.replace_read(conn, document, content, read, stamp=found.stamp)
            done.changed.append(member.document_id)
            return
        async with conn.transaction():
            document_id = await store.insert_document(
                conn,
                title=read.title or library.name_title(found.path),
                source_kind=held.source_kind,
                source=reader.address(found.path),
                media_type=content.media_type,
                content_sha256=read.sha256,
                status=store.KEPT,
                added_by=held.added_by,
                domains=held.domains,
                passages=read.passages,
                member=store.Member(held.id, found.path, found.stamp),
            )
        done.added.append(document_id)


async def fail_left_behind(conn: Connection, launch: str, reason: str) -> int:
    """Fail the collections scanning in an earlier launch, whose server is gone; how many."""
    result = await conn.execute_core(
        update(collections_t)
        .where(
            collections_t.c.scan_status == SCANNING,
            or_(collections_t.c.scan_launch.is_(None), collections_t.c.scan_launch != launch),
        )
        .values(scan_status=FAILED, scan_error=reason)
        .returning(collections_t.c.id)
    )
    return len(result.fetchall())


async def fail_stalled(conn: Connection, after: timedelta, reason: str) -> int:
    """Fail the collections whose scan has not moved on for ``after``; how many."""
    result = await conn.execute_core(
        update(collections_t)
        .where(
            collections_t.c.scan_status == SCANNING,
            collections_t.c.scan_progress_at < datetime.now(UTC) - after,
        )
        .values(scan_status=FAILED, scan_error=reason)
        .returning(collections_t.c.id)
    )
    return len(result.fetchall())
