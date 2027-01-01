# Copyright (c) 2026 Kenneth Stott
# Canary: 852d8afc-d26d-47cb-b00c-092fcedfbe82
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where a folder's or a GitHub repository's files are read from (REQ-2389).

A folder is a directory a files source reaches -- a local path, an fsspec store (``s3://``,
``sftp://`` and the like) or a cloud drive (``onedrive://``, ``gdrive://``) -- opened as the files
source crawler opens it (:func:`provisa.file_source.files_glob.remote_fs`), with the source's own
sign-in and the org's egress rule (``cloud_drive.drive_storage_options``). Each file its glob
matches, outside the excluded directories, whose name is a document the library reads, is one
library document. A rescan compares each file's stamp -- its version as the store reports it -- with
the one it was read at, so only a new or moved file is read again.

A repository is read through the GitHub REST API by an ``httpx`` client whose every request the
org's egress rule checks. Its first scan lists the tree at the head of its branch; a rescan asks
GitHub for the files changed between the last commit read and the head, and reads only those.

A crawl (REQ-2389, amended 2026-12-18) is a folder named by its URI -- ``file://``, ``ftp://``,
``sftp://``, ``s3://``, ``s3a://`` (read as ``s3://``), ``onedrive://``, ``gdrive://`` or
``sharepoint://`` -- with no files source registered first, read with the crawl's own sign-in on the
same transports. It may follow the hyperlinks its documents hold to a depth (:class:`Crawl`, 0 is the
matched files only): a link to a file on a transport or to a web page is a document of the same
collection, keyed by its address, read once however many links reach it; a link outside the crawl's
schemes and hosts (:class:`Follow`) is not followed.

The listing walk, its default excluded directories and the repository's compare-since-a-commit are
borrowed from chonk (``DirectoryCrawler``, ``GitHubCrawler``), rewritten onto Provisa's own
transports: chonk's are synchronous and read credentials from the environment, which would bypass
a source's sign-in and the egress rule.
"""

# Requirements: REQ-2389

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import posixpath
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote, urlsplit

from provisa.core.url_redaction import shown_address  # REQ-1575
from provisa.reference_library import extract, library
from provisa.security.bounded_pattern import BoundedPattern, compile_bounded

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx

    from provisa.file_source.files_glob import StorageOptions

#: The directories a folder or repository is read without, unless its own list is given: version
#: control, dependency and tool caches (chonk's DirectoryCrawler's set, widened).
DEFAULT_EXCLUDED_DIRS: tuple[str, ...] = (
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".idea",
)
#: Every file, at any depth.
DEFAULT_GLOB = "**/*"


class ReadRefused(ValueError):
    """A folder or repository, or one of its files, that cannot be read, said naming why."""


@dataclass(frozen=True)
class Found:
    """A file a folder or repository holds now: its path there (``/``-separated, relative), the
    stamp of its version (None: the store reports none, so it is read at every rescan) and its
    size in bytes where known."""

    path: str
    stamp: str | None
    size: int | None = None


@dataclass(frozen=True)
class Changes:
    """What a rescan finds against the files already read: the files to read (new, or whose stamp
    moved), the paths no longer there, how many are as they were read, and the commit read (a
    repository's; None for a folder)."""

    read: list[Found]
    removed: list[str]
    unchanged: int
    commit: str | None = None


class Reader(Protocol):
    """A folder or repository being scanned."""

    async def changes(self, held: Mapping[str, str | None], last_commit: str | None) -> Changes:
        """Against ``held`` (each file already read, with its stamp then)."""
        ...

    async def read(self, found: Found) -> bytes: ...

    def address(self, path: str) -> str:
        """Where ``path`` is, as a document's source shows it."""
        ...


# -- choosing the files ------------------------------------------------------------------------


def glob_pattern(glob: str) -> re.Pattern[str]:
    """``glob`` over a relative ``/``-separated path: ``**`` crosses directories (``**/`` also
    none), ``*`` and ``?`` stay inside one, ``[...]`` is a set."""
    out, i = [], 0
    while i < len(glob):
        c = glob[i]
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            end = glob.find("]", i + 1)
            if end == -1:
                out.append(re.escape(c))
                i += 1
            else:
                body = glob[i + 1 : end]
                negated = body.startswith("!")
                out.append(f"[{'^' if negated else ''}{re.escape(body.lstrip('!'))}]")
                i = end + 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out) + r"\Z")


@dataclass(frozen=True)
class Selection:
    """Which files of a folder or repository are its documents: those ``glob`` matches, under no
    excluded directory, whose name is a document the library reads."""

    glob: str
    exclude_dirs: Sequence[str]
    _pattern: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_pattern", glob_pattern(self.glob))

    def excluded_dir(self, name: str) -> bool:
        return name in self.exclude_dirs

    def takes(self, path: str) -> bool:
        parts = path.split("/")
        if any(self.excluded_dir(d) for d in parts[:-1]):
            return False
        if PurePosixPath(path).suffix.lower() not in extract.EXTENSIONS:
            return False
        return self._pattern.match(path) is not None


def compare(listed: Sequence[Found], held: Mapping[str, str | None]) -> Changes:
    """A full listing against the files already read: a file is read again when it is new, when
    its stamp moved, or when neither stamp says which version it is."""
    to_read = [
        f for f in listed if f.path not in held or f.stamp is None or held[f.path] != f.stamp
    ]
    present = {f.path for f in listed}
    removed = sorted(p for p in held if p not in present)
    return Changes(to_read, removed, len(listed) - len(to_read))


# -- a folder ----------------------------------------------------------------------------------

#: The keys of an fsspec listing entry that say which version of a file it is, in the order
#: tried: a store's content hash or entity tag first, then its modification time.
_VERSION_KEYS = (
    "ETag",
    "etag",
    "md5Checksum",
    "md5",
    "eTag",
    "cTag",
    "version_id",
    "VersionId",
    "version",
    "LastModified",
    "last_modified",
    "lastModifiedDateTime",
    "modifiedTime",
    "mtime",
    "modified",
    "updated",
)


def _stamp_of(info: Mapping[str, Any]) -> str | None:
    """A remote file's version, from what its store lists of it; None when it lists nothing that
    says (its size alone could stay the same across a change)."""
    held = {k: str(info[k]) for k in _VERSION_KEYS if info.get(k) is not None}
    if not held:
        return None
    held["size"] = str(info.get("size"))
    return json.dumps(held, sort_keys=True)


def _is_uri(path: str) -> bool:
    return "://" in path and not path.startswith("file://")


class Folder:
    """A directory a files source reaches, at ``root`` (a local path or an fsspec URI), opened
    with ``storage_options`` (the source's sign-in and egress-checked client)."""

    def __init__(
        self, root: str, storage_options: Mapping[str, Any] | None, selection: Selection
    ) -> None:
        self.root = root.removeprefix("file://")
        self.storage_options = storage_options
        self.selection = selection

    async def changes(self, held: Mapping[str, str | None], last_commit: str | None) -> Changes:
        return compare(await asyncio.to_thread(self.listing), held)

    def listing(self) -> list[Found]:
        if _is_uri(self.root):
            return self._remote_listing()
        return self._local_listing()

    def _local_listing(self) -> list[Found]:
        if not os.path.isdir(self.root):
            raise ReadRefused(f"{self.root!r} is not a directory")
        found: list[Found] = []
        for here, dirs, files in os.walk(self.root):
            dirs[:] = sorted(d for d in dirs if not self.selection.excluded_dir(d))
            for name in sorted(files):
                full = os.path.join(here, name)
                rel = os.path.relpath(full, self.root).replace(os.sep, "/")
                if not self.selection.takes(rel):
                    continue
                st = os.stat(full)
                found.append(Found(rel, f"{st.st_mtime_ns}:{st.st_size}", st.st_size))
        return found

    def _fs(self) -> tuple[Any, str]:
        from provisa.file_source.files_glob import remote_fs

        return remote_fs(self.root, self.storage_options)

    def _remote_listing(self) -> list[Found]:
        fs, base = self._fs()
        base = base.rstrip("/")
        if not fs.isdir(base):
            raise ReadRefused(f"{self.root!r} is not a directory")
        found: list[Found] = []
        for full, info in sorted(fs.find(base, detail=True).items()):
            if info.get("type") != "file":
                continue
            rel = full[len(base) :].lstrip("/")
            if not self.selection.takes(rel):
                continue
            size = info.get("size")
            found.append(Found(rel, _stamp_of(info), None if size is None else int(size)))
        return found

    async def read(self, found: Found) -> bytes:
        return await asyncio.to_thread(self._read, found.path)

    def _read(self, path: str) -> bytes:
        try:
            if _is_uri(self.root):
                fs, base = self._fs()
                return bytes(fs.cat_file(f"{base.rstrip('/')}/{path}"))
            with open(os.path.join(self.root, *path.split("/")), "rb") as f:
                return f.read()
        except OSError as exc:
            raise ReadRefused(f"{path!r} could not be read: {exc}") from None

    def address(self, path: str) -> str:
        if is_address(path):  # a document a link reached (Crawl), keyed by its address
            return path
        if _is_uri(self.root):
            return f"{self.root.rstrip('/')}/{path}"
        return os.path.join(self.root, *path.split("/"))

    def uri(self, path: str) -> str:
        """The address of ``path`` (``''``: the folder itself), as a link to it resolves: a local
        file's is its ``file://`` address, an ``s3a://`` one its ``s3://`` one."""
        from provisa.file_source.files_glob import transport_url

        if _is_uri(self.root):
            base = transport_url(self.root).rstrip("/")
        else:
            base = f"file://{os.path.abspath(self.root).rstrip(os.sep)}"
        return f"{base}/{path}" if path else base

    def member(self, address: str) -> str | None:
        """``address`` as a path of this folder, when it is a file under it; else None."""
        prefix = f"{self.uri('')}/"
        if not address.startswith(prefix):
            return None
        rel = address[len(prefix) :]
        if not rel or ".." in rel.split("/"):
            return None
        return rel


def folder_root(source_path: str, root: str) -> str:
    """The directory a folder reads: ``root`` under the directory of its files source's path (the
    directory before the source's own glob, when its path is one)."""
    from provisa.file_source.files_glob import split_source_path

    base = split_source_path(source_path)[0]
    if not root:
        return base
    if _is_uri(base):
        return f"{base.rstrip('/')}/{root}"
    return os.path.join(base, *root.split("/"))


# -- a crawl ------------------------------------------------------------------------------------

FILE = "file"
#: The schemes a crawl starts from: the files-source transports, and sharepoint:// and s3a://.
CRAWL_SCHEMES: tuple[str, ...] = (
    FILE,
    "ftp",
    "sftp",
    "s3",
    "s3a",
    "onedrive",
    "gdrive",
    "sharepoint",
)
WEB_SCHEMES: tuple[str, ...] = ("http", "https")
#: The schemes a crawl's links may be followed on.
FOLLOW_SCHEMES: tuple[str, ...] = (*CRAWL_SCHEMES, *WEB_SCHEMES)
#: The deepest a crawl follows links.
MAX_DEPTH = 10
#: The schemes whose address names a server, which may carry a user and a port.
_SERVER_SCHEMES = frozenset({"ftp", "sftp", *WEB_SCHEMES})
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def is_address(path: str) -> bool:
    """Whether a document's path in its collection is an address (a document a link reached)
    rather than a path under the folder."""
    return "://" in path


def scheme_of(address: str) -> str:
    return address.split("://", 1)[0].lower()


def host_of(address: str) -> str:
    """The host a crawl's rule checks for ``address``: a server's name (without its user and
    port), a bucket, a drive's owner or folder, a SharePoint host; '' for a local file."""
    scheme = scheme_of(address)
    if scheme == FILE:
        return ""
    if scheme in WEB_SCHEMES:
        return (urlsplit(address).hostname or "").lower()
    netloc = address.split("://", 1)[1].split("/", 1)[0]
    if scheme in _SERVER_SCHEMES:
        netloc = netloc.rsplit("@", 1)[-1].split(":", 1)[0]
    return netloc.lower()


def _has_password(address: str) -> bool:
    """Whether a server's ``address`` carries a password (``user:password@host``)."""
    if scheme_of(address) not in _SERVER_SCHEMES:
        return False
    netloc = address.split("://", 1)[1].split("/", 1)[0]
    return "@" in netloc and ":" in netloc.rsplit("@", 1)[0]


def crawl_uri(raw: Any) -> str:
    """``raw`` as the URI a crawl starts from: one of :data:`CRAWL_SCHEMES`, naming where it is
    (a host, bucket, drive or folder; a local path), with no password in it -- a crawl's
    credentials are secret references of its sign-in, never part of its address."""
    if not isinstance(raw, str) or "://" not in raw.strip():
        raise ReadRefused(
            f"a crawl starts from a URI, such as s3://bucket/docs; its schemes are "
            f"{', '.join(f'{s}://' for s in CRAWL_SCHEMES)}"
        )
    uri = raw.strip()
    scheme = scheme_of(uri)
    if scheme not in CRAWL_SCHEMES:
        raise ReadRefused(
            f"a crawl does not read {scheme}://; its schemes are "
            f"{', '.join(f'{s}://' for s in CRAWL_SCHEMES)}"
        )
    rest = uri.split("://", 1)[1]
    if scheme == FILE:
        if not rest:
            raise ReadRefused("a file:// crawl names its directory, such as file:///data/docs")
        return f"{FILE}://{rest}"
    netloc = rest.split("/", 1)[0]
    if not netloc:
        raise ReadRefused(f"{scheme}:// names where it reads, such as {scheme}://<host>/<path>")
    if _has_password(uri):
        raise ReadRefused(
            "a crawl's URI carries no password; its sign-in holds it as a secret reference"
        )
    return f"{scheme}://{rest}"


def resolve_link(base: str, link: str) -> str | None:
    """The address ``link``, as written in the document at ``base``, points to; None for a link
    that points to no document (a fragment of the same page, ``mailto:``, ``javascript:`` and
    the like) or that carries a password. A file's address keeps no query or fragment, and an
    ``s3a://`` one is its ``s3://`` one."""
    from urllib.parse import unquote, urljoin

    from provisa.file_source.files_glob import transport_url

    link = link.strip()
    if not link or link.startswith("#"):
        return None
    if _SCHEME.match(link) and "://" not in link:
        return None
    if "://" in link:
        address = link
    elif scheme_of(base) in WEB_SCHEMES:
        address = urljoin(base, link)
    else:
        scheme, rest = base.split("://", 1)
        if link.startswith("//"):
            address = f"{scheme}:{link}"
        else:
            netloc, _, path = ("", "", rest) if scheme.lower() == FILE else rest.partition("/")
            path = path if scheme.lower() == FILE else f"/{path}"
            target = link if link.startswith("/") else posixpath.join(posixpath.dirname(path), link)
            address = f"{scheme}://{netloc}{posixpath.normpath(target)}"
    scheme = scheme_of(address)
    if scheme not in FOLLOW_SCHEMES:
        return None
    if scheme in WEB_SCHEMES:
        parts = urlsplit(address)
        if parts.password is not None or not parts.hostname:
            return None
        return parts._replace(fragment="").geturl()
    address = unquote(address.split("#", 1)[0].split("?", 1)[0])
    if _has_password(address):
        return None
    return transport_url(address)


@lru_cache(maxsize=256)
def host_rule(pattern: str) -> BoundedPattern:
    """``pattern``, a regular expression a curator wrote, matching a whole host in any case and in
    bounded time (REQ-2087); PatternRefused says why it may not be used."""
    return compile_bounded(pattern, any_case=True, whole=True)


@dataclass(frozen=True)
class Follow:
    """Which links a crawl follows: to ``depth`` links from a matched file (0: none), only on
    ``schemes`` and, on a scheme with a host, only to a host ``hosts`` matches whole
    (:func:`host_rule`)."""

    depth: int
    schemes: frozenset[str]
    hosts: str

    def allows(self, address: str) -> bool:
        scheme = scheme_of(address)
        if scheme not in self.schemes:
            return False
        return scheme == FILE or host_rule(self.hosts).search(host_of(address))


def _followable(address: str) -> bool:
    """Whether the library could read what ``address`` is: a web page says by what it serves; a
    file by its name."""
    if scheme_of(address) in WEB_SCHEMES:
        return True
    return PurePosixPath(address.split("://", 1)[1]).suffix.lower() in extract.EXTENSIONS


class Crawl(Folder):
    """A folder whose documents' links are followed by its :class:`Follow`. A linked file is
    opened with ``storage(address)`` (the crawl's sign-in for that address) and held to the org's
    egress rule; a linked page is fetched as a URL document is (``library.fetch``)."""

    def __init__(
        self,
        root: str,
        storage_options: Mapping[str, Any] | None,
        selection: Selection,
        follow: Follow,
        storage: Callable[[str], StorageOptions],
        org_id: str | None,
    ) -> None:
        super().__init__(root, storage_options, selection)
        self.follow = follow
        self.storage = storage
        self.org_id = org_id

    def links_in(self, base: str, content: library.Content) -> list[str]:
        """The addresses the document at ``base`` links to that this crawl follows, in order."""
        found: list[str] = []
        for link in extract.links(content.data, content.media_type, content.name, content.charset):
            address = resolve_link(base, link)
            if address is not None and self.follow.allows(address) and _followable(address):
                found.append(address)
        return list(dict.fromkeys(found))

    async def read_address(self, address: str) -> library.Content:
        """The document at ``address``, a link reached."""
        if scheme_of(address) in WEB_SCHEMES:
            return await library.fetch(address, self.org_id)
        data = await asyncio.to_thread(self._read_address, address)
        name = address.split("://", 1)[1]
        return library.Content(data, extract.media_type_of_name(name), None, address)

    def _read_address(self, address: str) -> bytes:
        import httpx

        from provisa.core import org_files
        from provisa.file_source.files_glob import remote_fs
        from provisa.security import sandbox_egress

        try:
            if scheme_of(address) == FILE:
                path = org_files.resolve_path(address.split("://", 1)[1], self.org_id)
                with open(path, "rb") as f:
                    return f.read()
            sandbox_egress.require_source_allowed({"path": address}, self.org_id)
            fs, path = remote_fs(address, self.storage(address))
            return bytes(fs.cat_file(path))
        except (OSError, ValueError, httpx.HTTPError) as exc:
            # PermissionError (the egress rule, the org's folder) is an OSError. The reason is
            # reported on the collection by the document's address (folders._take).
            raise ReadRefused(f"{address} could not be read: {exc}") from None


# -- a Markdown file written back (REQ-2185, amended 2026-12-19) -----------------------------------

#: The drives (provisa.file_source.cloud_drive): a file is written back when the source's sign-in
#: may write it, which the drive says before a save is tried.
DRIVE_SCHEMES = frozenset({"onedrive", "gdrive", "sharepoint"})


@dataclass(frozen=True)
class Opened:
    """A mount's file as its editor opens it: its bytes; the stamp a save compares, which is its
    store's version or, for a store that reports none, its content's digest (a save then compares
    what the file holds); and its store's version (None: none reported), which its document keeps
    as the stamp a rescan compares (:func:`compare`)."""

    data: bytes
    stamp: str
    version: str | None


def _opened(version: str | None, data: bytes) -> Opened:
    return Opened(data, version or f"sha256:{hashlib.sha256(data).hexdigest()}", version)


class Mount(Crawl):
    """A folder's files as its documents' editor reaches them: read and written at their address
    through the folder's transport, sign-in and egress rule (:class:`Crawl`)."""

    def address_of(self, path: str) -> str:
        return path if is_address(path) else self.uri(path)

    def read_only_reason(self, path: str) -> str | None:
        """Why the file at ``path`` is not written back, or None when it may be: a store whose
        writes are not known before one is tried (s3, sftp, ftp) says why when it refuses it. A
        drive asks its API whether the source's sign-in may write the file, so this blocks: an
        async caller runs it in a thread."""
        address = self.address_of(path)
        scheme = scheme_of(address)
        if scheme in WEB_SCHEMES:
            return f"{shown_address(address)} is a fetched web page: it is read, not written"
        if scheme in DRIVE_SCHEMES:
            try:
                fs, at = self._target(path)
                return fs.write_refusal(at)
            except (OSError, ValueError) as exc:
                return f"{shown_address(address)} cannot be written: {exc}"
        if scheme == FILE:
            try:
                local = self._local(path)
            except (OSError, ValueError) as exc:
                return f"{shown_address(address)} cannot be written: {exc}"
            if os.path.exists(local) and not os.access(local, os.W_OK):
                return f"{shown_address(address)} cannot be written: Provisa may only read it"
        return None

    def _local(self, path: str) -> str:
        from provisa.core import org_files

        if is_address(path):
            return org_files.resolve_path(path.split("://", 1)[1], self.org_id)
        return os.path.join(self.root, *path.split("/"))

    def _target(self, path: str) -> tuple[Any, str]:
        """Where ``path`` is opened: no filesystem and its local path, or its fsspec filesystem
        and its path there. A linked file is held to the egress rule and signed in for itself."""
        from provisa.file_source.files_glob import remote_fs
        from provisa.security import sandbox_egress

        if scheme_of(self.address_of(path)) == FILE:
            return None, self._local(path)
        if is_address(path):
            sandbox_egress.require_source_allowed({"path": path}, self.org_id)
            return remote_fs(path, self.storage(path))
        fs, base = self._fs()
        return fs, f"{base.rstrip('/')}/{path}"

    def _current(self, fs: Any, at: str) -> Opened:
        return self._now(fs, at)[0]

    def _now(self, fs: Any, at: str) -> tuple[Opened, dict | None]:
        """The file now, and what its store lists of it (None for a local file). Its version is
        taken before its bytes, so a change between the two is seen as a change by the save that
        compares it, never missed."""
        if fs is None:
            st = os.stat(at)
            with open(at, "rb") as f:
                return _opened(f"{st.st_mtime_ns}:{st.st_size}", f.read()), None
        info = fs.info(at)
        return _opened(_stamp_of(info), bytes(fs.cat_file(at))), info

    async def open_file(self, path: str) -> Opened:
        return await asyncio.to_thread(self._open_file, path)

    def _open_file(self, path: str) -> Opened:
        try:
            fs, at = self._target(path)
            return self._current(fs, at)
        except (OSError, ValueError) as exc:
            raise ReadRefused(
                f"{shown_address(self.address_of(path))} could not be read: {exc}"
            ) from None

    async def write_back(self, path: str, data: bytes, stamp: str) -> Opened:
        """Write ``data`` to the file at ``path`` if it is as it was when opened at ``stamp``
        (else :class:`library.SourceChanged`, and nothing is written); the file as written."""
        return await asyncio.to_thread(self._write_back, path, data, stamp)

    def _write_back(self, path: str, data: bytes, stamp: str) -> Opened:
        from provisa.file_source.cloud_drive import DriveFileChanged

        address = self.address_of(path)
        reason = self.read_only_reason(path)
        if reason is not None:
            raise library.NotEditable(reason)
        try:
            fs, at = self._target(path)
        except (OSError, ValueError) as exc:
            # PermissionError (the egress rule, the org's folder) is an OSError.
            raise library.NotEditable(
                f"{shown_address(address)} cannot be written: {exc}"
            ) from None
        try:
            now, info = self._now(fs, at)
        except (OSError, ValueError) as exc:
            raise ReadRefused(f"{shown_address(address)} could not be read: {exc}") from None
        if now.stamp != stamp:
            raise library.SourceChanged(address)
        try:
            if fs is None:
                with open(at, "wb") as f:
                    f.write(data)
            elif scheme_of(address) in DRIVE_SCHEMES:
                # The drive refuses the write itself if the file moved since it was read here.
                fs.write_if_unchanged(at, data, info)
            else:
                fs.pipe_file(at, data)
        except DriveFileChanged:
            raise library.SourceChanged(address) from None
        except (OSError, ValueError) as exc:
            raise library.NotEditable(
                f"{shown_address(address)} cannot be written: {exc}"
            ) from None
        try:
            return self._current(fs, at)
        except (OSError, ValueError) as exc:
            raise ReadRefused(
                f"{shown_address(address)} was written but could not be read again: {exc}"
            ) from None


def check_relative(raw: Any, what: str) -> str:
    """``raw`` as a relative ``/``-separated path that stays inside where it is read from."""
    if not isinstance(raw, str):
        raise ReadRefused(f"{what} is text")
    path = raw.strip().strip("/")
    if raw.strip().startswith("/") or "\\" in path or ".." in path.split("/"):
        raise ReadRefused(f"{what} is a path inside its folder, without '..', not {raw!r}")
    return posixpath.normpath(path) if path else ""


# -- a GitHub repository -----------------------------------------------------------------------

#: How long one GitHub request may take, in seconds.
GITHUB_TIMEOUT = 30.0
#: The files one page of a comparison lists; GitHub lists at most 3000 changed files in all.
_COMPARE_PAGE = 100
_COMPARE_MOST = 3000
#: GitHub's media types: its JSON, and a file's own bytes from /contents.
_JSON = "application/vnd.github+json"
_RAW = "application/vnd.github.raw+json"


@dataclass(frozen=True)
class RepositoryAddress:
    """A repository's web address split: its host, owner and name."""

    host: str
    owner: str
    name: str

    @property
    def api(self) -> str:
        """GitHub's API for it: api.github.com, or a GitHub Enterprise server's own /api/v3."""
        if self.host in ("github.com", "www.github.com"):
            return "https://api.github.com"
        return f"https://{self.host}/api/v3"

    @property
    def web(self) -> str:
        return f"https://{self.host}/{self.owner}/{self.name}"


def repository_address(raw: Any) -> RepositoryAddress:
    """``raw`` as a repository's address: ``https://<host>/<owner>/<name>``."""
    parts = urlsplit(raw) if isinstance(raw, str) else None
    segments = [s for s in parts.path.split("/") if s] if parts is not None else []
    if (
        parts is None
        or parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or len(segments) != 2
    ):
        raise ReadRefused(
            "a repository is its https address, https://github.com/<owner>/<name>, with no "
            "credentials in it"
        )
    return RepositoryAddress(parts.hostname, segments[0], segments[1].removesuffix(".git"))


class Repository:
    """A GitHub repository at ``address``, on ``ref`` (None: its default branch), read with
    ``client`` (its token and the egress rule's hooks already on it)."""

    def __init__(
        self,
        address: RepositoryAddress,
        ref: str | None,
        client: httpx.AsyncClient,
        selection: Selection,
    ) -> None:
        self.address_of = address
        self.ref = ref
        self.client = client
        self.selection = selection
        self._commit: str | None = None

    def _url(self, tail: str) -> str:
        owner, name = quote(self.address_of.owner), quote(self.address_of.name)
        return f"{self.address_of.api}/repos/{owner}/{name}{tail}"

    async def _get(self, tail: str, accept: str = _JSON, **params: Any) -> Any:
        import httpx

        from provisa.core.http_failure import describe_http_failure

        try:
            response = await self.client.get(
                self._url(tail), params=params or None, headers={"Accept": accept}
            )
        except httpx.HTTPError as exc:
            raise ReadRefused(
                f"GitHub could not be reached: {describe_http_failure(exc)}"
            ) from None
        if response.status_code >= 400:
            raise ReadRefused(
                f"GitHub answered {response.status_code} for {self.address_of.web}{tail}: "
                f"{_github_message(response)}"
            )
        return response

    async def head(self) -> str:
        """The commit at the head of the branch read."""
        ref = self.ref
        if ref is None:
            ref = (await self._get("")).json()["default_branch"]
        return (await self._get(f"/commits/{quote(ref, safe='')}")).json()["sha"]

    async def tree(self, commit: str) -> list[Found]:
        """Every file of the repository at ``commit`` its selection takes, stamped by blob."""
        data = (await self._get(f"/git/trees/{commit}", recursive="1")).json()
        if data.get("truncated"):
            raise ReadRefused(
                f"{self.address_of.web} holds more files than GitHub lists in one tree; "
                f"narrow its glob"
            )
        return [
            Found(item["path"], item["sha"], item.get("size"))
            for item in data.get("tree", [])
            if item.get("type") == "blob" and self.selection.takes(item["path"])
        ]

    async def compared(self, base: str, head: str) -> list[dict]:
        """The files changed between ``base`` and ``head``, every page of them."""
        files: list[dict] = []
        page = 1
        while True:
            batch = (
                (await self._get(f"/compare/{base}...{head}", per_page=_COMPARE_PAGE, page=page))
                .json()
                .get("files", [])
            )
            files.extend(batch)
            if len(batch) < _COMPARE_PAGE:
                return files
            if len(files) >= _COMPARE_MOST:
                raise ReadRefused(
                    f"more than {_COMPARE_MOST} files of {self.address_of.web} changed since "
                    f"commit {base[:12]}, more than GitHub lists; remove the repository and add "
                    f"it again to read it whole"
                )
            page += 1

    async def changes(self, held: Mapping[str, str | None], last_commit: str | None) -> Changes:
        head = await self.head()
        self._commit = head
        if last_commit is None:
            listed = compare(await self.tree(head), held)
            return Changes(listed.read, listed.removed, listed.unchanged, head)
        if last_commit == head:
            return Changes([], [], len(held), head)
        to_read: dict[str, Found] = {}
        removed: set[str] = set()
        for f in await self.compared(last_commit, head):
            status, path = f.get("status"), f["filename"]
            if status == "renamed" and f.get("previous_filename") in held:
                removed.add(f["previous_filename"])
            if status == "removed":
                if path in held:
                    removed.add(path)
            elif status != "unchanged" and self.selection.takes(path):
                to_read[path] = Found(path, f.get("sha"))
        removed -= set(to_read)
        touched = removed | {p for p in to_read if p in held}
        return Changes(list(to_read.values()), sorted(removed), len(held) - len(touched), head)

    async def read(self, found: Found) -> bytes:
        commit = self._commit
        assert commit is not None, "a file is read after the scan's changes name the commit"
        return (await self._get(f"/contents/{quote(found.path)}", _RAW, ref=commit)).content

    def address(self, path: str) -> str:
        return f"{self.address_of.web}/blob/{self.ref or 'HEAD'}/{path}"


def _github_message(response: httpx.Response) -> str:
    try:
        return str(response.json().get("message") or response.reason_phrase)
    except ValueError:
        return response.reason_phrase


def github_client(token: str | None, org_id: str | None) -> httpx.AsyncClient:
    """The client a repository is read with: ``token`` as its bearer (a public repository needs
    none) and the org's egress rule on every request and redirect (REQ-2006)."""
    import httpx

    from provisa.security import sandbox_egress

    headers = {"X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.AsyncClient(
        timeout=GITHUB_TIMEOUT,
        follow_redirects=True,
        headers=headers,
        event_hooks=sandbox_egress.http_event_hooks(org_id),
    )
