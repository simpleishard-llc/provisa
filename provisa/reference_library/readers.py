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

The listing walk, its default excluded directories and the repository's compare-since-a-commit are
borrowed from chonk (``DirectoryCrawler``, ``GitHubCrawler``), rewritten onto Provisa's own
transports: chonk's are synchronous and read credentials from the environment, which would bypass
a source's sign-in and the egress rule.
"""

# Requirements: REQ-2389

from __future__ import annotations

import asyncio
import json
import os
import posixpath
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote, urlsplit

from provisa.reference_library import extract

if TYPE_CHECKING:
    import httpx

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
        if _is_uri(self.root):
            return f"{self.root.rstrip('/')}/{path}"
        return os.path.join(self.root, *path.split("/"))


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
