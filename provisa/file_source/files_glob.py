# Copyright (c) 2026 Kenneth Stott
# Canary: 7482cd5f-1df2-4b1b-9351-1aa5390bf0bd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A files-source table that is one logical table over a glob of files (REQ-788).

A table declares ``file_glob`` and is read as one relation spanning every file the glob matches
under the source's path. The matched files must share a column set; a file that differs is
refused by name, never silently null-filled. Discovery proposes such a group (files under the
source's path that share a column set); registration is where the operator accepts it.
"""

# Requirements: REQ-788, REQ-2234, REQ-2389

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any


class FileColumnsDiffer(ValueError):
    """Two files matched by one ``file_glob`` do not share a column set (REQ-788)."""

    code = "schema.file_columns_differ"

    def __init__(self, glob: str, file: str, missing: Sequence[str], extra: Sequence[str]) -> None:
        self.params = {
            "glob": glob,
            "file": file,
            "missing": ", ".join(missing),
            "extra": ", ".join(extra),
        }
        detail = []
        if missing:
            detail.append(f"missing {', '.join(missing)}")
        if extra:
            detail.append(f"extra {', '.join(extra)}")
        super().__init__(
            f"file {file!r} matched by glob {glob!r} has a different column set "
            f"({'; '.join(detail)}); every file in a files-glob table must have the same columns"
        )


class FileTypesDiffer(ValueError):
    """The files one ``file_glob`` matches are of more than one file type (REQ-2234, A PATTERN
    WITH NO FILE TYPE): a pattern that names no type reads as the one type its files share, so
    files of several types cannot be one table and are refused by name, listing the types."""

    code = "schema.file_types_differ"

    def __init__(self, glob: str, types: Sequence[str]) -> None:
        self.params = {"glob": glob, "types": ", ".join(types)}
        super().__init__(
            f"glob {glob!r} matches files of more than one type ({', '.join(types)}); "
            f"the files of one table must all be one type"
        )


def file_type_of(path: str) -> str:
    """One file's type, as a files-glob table reads it: the file-source type its extension names
    (csv, parquet, sqlite), else the extension itself, so an unreadable kind is still named."""
    import posixpath

    from provisa.file_source.crawler import _source_type_for_path

    known = _source_type_for_path(path)
    if known is not None:
        return known
    ext = posixpath.splitext(path.replace("\\", "/").rsplit("/", 1)[-1])[1].lower().lstrip(".")
    return ext or "no extension"


def glob_file_type(glob: str, files: Sequence[str]) -> str:
    """The one file type of the files ``glob`` matches (REQ-2234): a pattern naming no type
    (``complaint*``) reads as the type its files share. Files of more than one type raise
    :class:`FileTypesDiffer`; ``files`` must be non-empty."""
    types = sorted({file_type_of(f) for f in files})
    if len(types) > 1:
        raise FileTypesDiffer(glob, types)
    return types[0]


def column_set(columns: Iterable[str]) -> frozenset[str]:
    """The comparable column set of one file: its column names, order-free."""
    return frozenset(columns)


def require_same_columns(glob: str, per_file: dict[str, Sequence[str]]) -> list[str]:
    """Check every matched file shares the first file's column set; raise
    :class:`FileColumnsDiffer` naming the first file that differs. Returns the agreed columns in
    the first file's order. ``per_file`` maps each matched file path to its column names; it must
    be non-empty (a glob that matches nothing is the caller's own error, not this one)."""
    if not per_file:
        raise ValueError(f"glob {glob!r} matched no files")
    files = list(per_file)
    first = files[0]
    agreed = list(per_file[first])
    agreed_set = column_set(agreed)
    for path in files[1:]:
        this = column_set(per_file[path])
        if this != agreed_set:
            raise FileColumnsDiffer(
                glob,
                path,
                missing=sorted(agreed_set - this),
                extra=sorted(this - agreed_set),
            )
    return agreed


class FileOutsideSourceGlob(ValueError):
    """A table's ``file_glob`` matched a file its source's own glob does not (REQ-788): the
    source's glob decides its files, so a table of the source cannot read past it."""

    code = "schema.file_outside_source_glob"

    def __init__(self, table_glob: str, file: str, source_glob: str) -> None:
        self.params = {"glob": table_glob, "file": file, "source_glob": source_glob}
        super().__init__(
            f"file {file!r} matched by glob {table_glob!r} is outside the source's glob "
            f"{source_glob!r}; a table of the source reads only the files its glob matches"
        )


class FilePatternOutsideSource(FileOutsideSourceGlob):
    """A table's ``file_glob`` is not inside its source's own path (REQ-788). ``link`` is the
    symbolic link of the source's folder it passes through, when that is why."""

    def __init__(self, file_glob: str, link: str | None = None) -> None:
        self.params = {"glob": file_glob}
        why = f": {link!r} is a link that leads out of it" if link is not None else ""
        ValueError.__init__(
            self,
            f"file pattern {file_glob!r} is not inside the source's path{why}; a table of the "
            "source reads only files under that path",
        )


class TableOutsideSource(FileOutsideSourceGlob):
    """A table with no ``file_glob`` whose file is reached through ``link``, a symbolic link that
    leads out of its source's folder (REQ-788)."""

    def __init__(self, table: str, link: str) -> None:
        self.params = {"table": table, "link": link}
        ValueError.__init__(
            self,
            f"table {table!r} is not inside the source's path: {link!r} is a link that leads out "
            "of it; a table of the source reads only files under that path",
        )


class EndlessLinks(FileOutsideSourceGlob):
    """A source's folder whose links lead back into it so often that no listing of it would end
    (REQ-788): the file adapter follows every link and lists it without end."""

    def __init__(self, link: str) -> None:
        self.params = {"link": link}
        ValueError.__init__(
            self,
            f"the source's path has links to its own folders that lead round without end, {link!r} "
            "among them; remove one",
        )


class FilesMovedAsRead(FileOutsideSourceGlob):
    """Rows read of a table that are not kept (REQ-788): ``moved``, a file, folder or link of the
    source's folder the table is read through, was moved or replaced as they were read. What it was
    meanwhile is not known: a link that led out and is gone again leaves only this."""

    def __init__(self, table: str, moved: str) -> None:
        self.params = {"table": table, "file": moved}
        ValueError.__init__(
            self,
            f"table {table!r} was read as {moved!r} in its source's path was moved or replaced, so "
            "its rows are not kept; read it again",
        )


class FileGlobMatchesNothing(ValueError):
    """A table's ``file_glob`` matches no file of its source (REQ-788)."""

    def __init__(self, file_glob: str) -> None:
        super().__init__(
            f"glob {file_glob!r} matched no files; a files-glob table must match at least one"
        )


class SourceGlobMatchesNothing(ValueError):
    """A files source's path is a glob that matches no file (REQ-788)."""

    code = "schema.source_glob_matches_nothing"

    def __init__(self, source_glob: str) -> None:
        self.params = {"glob": source_glob}
        super().__init__(f"the source's glob {source_glob!r} matches no file")


def _is_uri(path: str) -> bool:
    """Whether ``path`` is an fsspec URI (``s3://``, ``memory://``, ``file://`` …)."""
    return "://" in path


def split_source_path(source_path: str) -> tuple[str, str | None]:
    """A files source's path as ``(directory, glob)``: the directory is the path up to its first
    segment holding a glob character, and the glob is the rest, relative to that directory. A
    path with no glob character is ``(source_path, None)``: a directory or a single file, as it
    is written. Glob characters are the :mod:`glob` module's own (``glob.has_magic``)."""
    import glob as _glob

    if not _glob.has_magic(source_path):
        return source_path, None
    prefix = ""
    rest = source_path
    if _is_uri(source_path):
        proto, rest = source_path.split("://", 1)
        prefix = f"{proto}://"
    parts = rest.split("/")
    first = next(i for i, part in enumerate(parts) if _glob.has_magic(part))
    directory = "/".join(parts[:first])
    if not directory and rest.startswith("/"):
        directory = "/"
    return f"{prefix}{directory}", "/".join(parts[first:])


#: The fsspec storage options a source's remote path is opened with
#: (:func:`provisa.file_source.cloud_drive.drive_storage_options`, REQ-2280). None is a path that
#: needs none: a local path, or a remote one whose credentials its URL or environment carries.
StorageOptions = Mapping[str, Any] | None


#: REQ-2389 (amended 2026-12-18): Hadoop's name for S3, read as s3://.
S3A_PREFIX = "s3a://"


def transport_url(url: str) -> str:
    """``url`` as its transport opens it: an ``s3a://`` address is the ``s3://`` one (REQ-2389)."""
    return f"s3://{url[len(S3A_PREFIX) :]}" if url.startswith(S3A_PREFIX) else url


def remote_fs(url: str, storage_options: StorageOptions) -> tuple[Any, str]:
    """The fsspec filesystem and path ``url`` names, opened with ``storage_options``."""
    import fsspec

    import provisa.file_source.cloud_drive  # noqa: F401  registers the drive transports

    return fsspec.core.url_to_fs(transport_url(url), **(storage_options or {}))


def inside_pattern(file_glob: str) -> str:
    """``file_glob`` as a relative pattern with its ``.`` and ``..`` resolved: the one form it is
    evaluated in, here and by the file adapter. A pattern that names a place of its own (from a
    root, a drive or a scheme) or climbs out of the directory it is evaluated under raises
    :class:`FilePatternOutsideSource`, as does one holding ``${``: the file adapter's model reads
    that as a reference to a value kept elsewhere, which may be any path. It is read every way a reader may take it: percent-encoded
    or decoded, with ``\\`` a separator."""
    import posixpath
    import re
    from urllib.parse import unquote

    form = file_glob
    while True:
        parts = [
            ".." if part.rstrip(" ") == ".." else part
            for part in form.replace("\\", "/").split("/")
        ]
        resolved = posixpath.normpath("/".join(parts))
        if (
            "::" in form
            or "://" in form
            or "${" in form
            or resolved.startswith("/")
            or resolved.split("/", 1)[0] == ".."
            or re.match("[A-Za-z]:", resolved)
        ):
            raise FilePatternOutsideSource(file_glob)
        decoded = unquote(form)
        if decoded == form:
            return posixpath.normpath(file_glob)
        form = decoded


def pattern_base(source_path: str, storage_options: StorageOptions = None) -> str:
    """The directory a table's ``file_glob`` is evaluated under: the directory before the source's
    glob, the directory of the one file ``source_path`` names, else ``source_path`` itself."""
    import os

    if not source_path:
        raise ValueError("the source names no path, so a file pattern has no files to match")
    base, source_glob = split_source_path(source_path)
    if source_glob is not None:
        return base
    if _is_uri(source_path):
        if source_path.endswith("/"):
            return source_path[:-1]
        fs, path = remote_fs(source_path, storage_options)
        return source_path.rsplit("/", 1)[0] if fs.isfile(path) else source_path
    return os.path.dirname(source_path) if os.path.isfile(source_path) else source_path


def names_one_file(source_path: str, storage_options: StorageOptions = None) -> bool:
    """Whether a source's path names one file, or a link to one: that file is then all the source
    has, and the files beside it are not the source's. Whoever registers the source chooses its
    path, so the path itself may be a link; it stands for the file it leads to."""
    import os

    if split_source_path(source_path)[1] is not None:
        return False
    if _is_uri(source_path):
        if source_path.endswith("/"):
            return False
        fs, path = remote_fs(source_path, storage_options)
        return fs.isfile(path)
    return os.path.isfile(source_path)


def _matches_the_file(source_path: str, pattern: str) -> bool:
    """Whether ``pattern`` matches the one file ``source_path`` names, by the name written there."""
    import os
    from fnmatch import fnmatchcase

    while pattern.startswith("**/"):
        pattern = pattern[3:]
    return "/" not in pattern and fnmatchcase(os.path.basename(source_path), pattern)


def one_file_url(real_path: str, file_glob: str) -> str:
    """The url of a table of a one-file source: the file itself, ``real_path`` (its links
    followed), as the file adapter reads that file and no file beside it. ``file_glob`` holding a
    glob character is given as a pattern that only this name matches, since the adapter adds the
    source-file column for a pattern alone. It writes its regular expression from the name
    without escaping it, so a name it has no way to be given as itself is refused."""
    import glob as _glob
    import os

    if not _glob.has_magic(file_glob) and not _glob.has_magic(real_path):
        return real_path
    directory, name = os.path.split(real_path)
    if not frozenset("*?[]^\\").isdisjoint(name) or "**" in directory:
        raise FilePatternOutsideSource(file_glob)
    parts = [f"[{c}]" if c in "(){}|+$" else c for c in name]
    # One class at the least, which is what makes it a pattern to the adapter.
    at = name.rfind(".") if "." in name else 0
    parts[at] = f"[{name[at]}]"
    return os.path.join(directory, "".join(parts))


def _fixed_part(pattern: str) -> list[str]:
    """The leading segments of ``pattern`` that hold no glob character."""
    import glob as _glob
    from itertools import takewhile

    return list(takewhile(lambda part: not _glob.has_magic(part), pattern.split("/")))


#: What the file adapter reads in a file's name as more than itself, besides ``.``, ``*`` and
#: ``?``: it matches names with a regular expression it writes from the pattern.
_ADAPTER_READS = frozenset("[](){}|+^$\\")


def _any_name(pattern: str) -> Callable[[str], bool]:
    """Whether the file adapter may match a name for ``pattern``. One it reads another way than
    :mod:`glob` does (:data:`_ADAPTER_READS`) is taken to match every name."""
    from fnmatch import fnmatchcase

    any_name = not _ADAPTER_READS.isdisjoint(pattern)
    return lambda name: any_name or fnmatchcase(name, pattern)


def _adapter_name(pattern: str) -> Callable[[str], bool]:
    """Whether the file adapter matches a name for ``pattern``, by the regular expression it
    writes: ``[^p]`` is any character but p to it, and ``^`` or p to :mod:`glob`. Beyond a plain
    character class, which its expressions and these read alike, see :func:`_any_name`."""
    import re

    if not _ADAPTER_READS.isdisjoint(re.sub(r"\[\^?[\w .!-]+\]", "", pattern)):
        return _any_name(pattern)
    written = pattern.replace(".", r"\.").replace("*", ".*").replace("?", ".")
    try:
        read = re.compile(written, re.DOTALL)
    except re.error:  # a class such as [z-a]: the adapter refuses it too, so it may be anything
        return _any_name(pattern)
    return lambda name: read.fullmatch(name) is not None


def _adapter_names(
    base: str, pattern: str, matcher: Callable[[str], Callable[[str], bool]] = _any_name
) -> list[str]:
    """Every path under ``base``, relative to it, the file adapter may read for ``pattern``: it
    lists the directory before the last separator -- the whole tree under it, when the pattern
    holds ``**`` -- and matches names alone, as ``matcher`` says of the pattern's own."""
    import os

    directory, _, name = pattern.rpartition("/")
    top = os.path.join(base, directory)
    if not os.path.isdir(top):
        return []
    if "**" in pattern:
        listed = [os.path.join(at, n) for at, _dirs, names in os.walk(top) for n in names]
    else:
        listed = [os.path.join(top, n) for n in os.listdir(top)]
    matches = matcher(name)
    return [os.path.relpath(path, base) for path in listed if matches(os.path.basename(path))]


def inside_of(base: str) -> Callable[[str], bool]:
    """Whether a path is the local directory ``base`` or under it, once the symbolic links of
    both are followed."""
    import os

    root = os.path.normcase(os.path.realpath(base))
    under = root.rstrip(os.sep) + os.sep

    def inside(path: str) -> bool:
        real = os.path.normcase(os.path.realpath(path))
        return real == root or real.startswith(under)

    return inside


#: How many folders are listed through links that stay inside a source's folder. A few links to
#: large folders are far below it; links that lead round pass it at once.
_LINKED_FOLDERS = 10_000


#: The most links one path may pass through: Linux's limit, which is above macOS's.
_LINKS_IN_A_PATH = 40


def _require_an_end(base: str) -> None:
    """Raise :class:`EndlessLinks` when following every link that stays inside the local directory
    ``base``, as :mod:`glob` and the file adapter do, lists more than ``_LINKED_FOLDERS``. Each
    folder is read here once, however many links lead to it."""
    import os

    inside = inside_of(base)
    held: dict[str, list[tuple[str, str, bool]]] = {}

    def below(real: str) -> list[tuple[str, str, bool]]:
        """The folders in ``real``: the name of each, the folder it is, and whether by a link."""
        if real not in held:
            try:
                with os.scandir(real) as found:
                    held[real] = [
                        (e.name, os.path.realpath(e.path), e.is_symlink())
                        for e in found
                        if os.path.isdir(e.path) and (not e.is_symlink() or inside(e.path))
                    ]
            except PermissionError:
                held[real] = []  # nothing below it is walked, here or by glob
        return held[real]

    listed = 0
    folders = [("", os.path.realpath(base), 0)]
    while folders:
        at, real, links = folders.pop()
        listed += links > 0
        if listed > _LINKED_FOLDERS:
            raise EndlessLinks("/".join(at.split("/")[:3]))
        for name, leads_to, linked in below(real):
            if links + linked <= _LINKS_IN_A_PATH:
                folders.append((f"{at}/{name}" if at else name, leads_to, links + linked))


def local_tree(base: str) -> Iterator[tuple[str, bool | None]]:
    """Each file under the local directory ``base``, by its path relative to it with ``/``
    separators, and False; and each link that leads out of ``base``, with True, which is neither
    followed nor opened. A link that stays inside is followed, so a link out below it is found
    under each path that reaches it. One that leads back to a folder it is in is given with None
    and not followed: what it holds is under that folder already. A folder that cannot be listed
    raises."""
    import os

    _require_an_end(base)
    inside = inside_of(base)
    folders: list[tuple[str, tuple[str, ...]]] = [("", (os.path.realpath(base),))]
    while folders:
        at, reached = folders.pop()
        with os.scandir(os.path.join(base, at)) as listed:
            entries = sorted(listed, key=lambda e: e.name)
        for entry in entries:
            name = f"{at}/{entry.name}" if at else entry.name
            linked = entry.is_symlink()
            if linked and not inside(entry.path):
                yield name, True
            elif entry.is_dir():
                real = os.path.realpath(entry.path) if linked else f"{reached[-1]}/{entry.name}"
                if linked and real in reached:
                    yield name, None
                else:
                    folders.append((name, (*reached, real)))
            elif entry.is_file():  # nothing else (a pipe, a socket) is a file to read
                yield name, False


def _local_folder(source_path: str, directory: str | None = None) -> str | None:
    """The local directory a files source's tables are found under; None for a remote path, one
    that names one file, and one that is not there. ``directory``: see
    :func:`require_tables_inside`."""
    import os

    if directory is not None:
        return directory if os.path.isdir(directory) else None
    if not source_path:
        return None
    base = split_source_path(source_path)[0] or "."
    if _is_uri(base):
        if not base.startswith("file://"):
            return None
        base = remote_fs(base, None)[1]
    return base if os.path.isdir(base) else None


def _letters(name: str) -> str:
    """What of ``name`` the file adapter keeps in a table's name, whatever case and underscores
    it writes it with; it names a table ``column`` when nothing is left."""
    import unicodedata

    kept = "".join(c for c in unicodedata.normalize("NFD", name) if c.isalnum())
    return kept.casefold() or "column"


def _is_table_of(table_name: str, file: str, *, folder: bool = False) -> bool:
    """Whether the file adapter may give ``table_name`` to ``file``, a path relative to the
    source's folder: its path without its extension (with it, when two files differ in that
    alone), then, for a file of several tables, ``__`` and the table's own name. A ``folder``'s
    files take its path, then ``__`` or, a workbook, ``_``."""
    import re

    names = {_letters(file)}
    if not folder:
        for suffix in _COMPRESSED:
            file = file.removesuffix(suffix)
        names |= {_letters(file), _letters(file.rsplit(".", 1)[0])}
    ends = [m.start() for m in re.finditer("(?=_)" if folder else "(?=__)", table_name)]
    leads = (table_name[:end] for end in (*ends, len(table_name)))
    return any(_letters(lead) in names for lead in leads if lead)


def require_table_inside(source_path: str, table_name: str, file_glob: str | None) -> None:
    """The one rule for what a table of a files source reads (REQ-788): files inside its source's
    path. A table with a ``file_glob`` is held to it by :func:`require_inside`. One without is a
    file the file adapter found: :class:`TableOutsideSource` is raised when its name is that of a
    file reached through a link that leads out, and of no file inside. The adapter itself is not
    given such a file (:func:`adapter_glob`), so a name both have is the one inside."""
    require_tables_inside(source_path, {table_name: file_glob})


def require_tables_inside(
    source_path: str,
    tables: Mapping[str, str | None],
    *,
    directory: str | None = None,
    withheld: frozenset[str] | None = None,
) -> None:
    """:func:`require_table_inside` for each of ``tables``, a table's name and its ``file_glob``;
    the source's folder is walked once for those without one.

    ``directory`` and ``withheld`` are of a running file adapter: the local folder, or one file, it
    was given for the source's path, which is what it reads wherever a link in the path has been
    led since; and the links out it was started without (:func:`links_out`)."""
    require = None
    for name, file_glob in tables.items():
        if file_glob:
            require_inside(source_path, file_glob, directory=directory)
            continue
        if require is None:
            require = found_tables_check(source_path, directory=directory, withheld=withheld)
        require(name)


def tables_inside(
    source_path: str,
    tables: Mapping[str, str | None],
    *,
    directory: str | None = None,
    withheld: frozenset[str] | None = None,
) -> list[str]:
    """Those of ``tables`` :func:`require_tables_inside` does not refuse, by one walk."""
    require = found_tables_check(source_path, directory=directory, withheld=withheld)
    inside = []
    for name, file_glob in tables.items():
        try:
            if file_glob:
                require_inside(source_path, file_glob, directory=directory)
            else:
                require(name)
        except FileOutsideSourceGlob:
            continue
        inside.append(name)
    return inside


def links_out(source_path: str) -> frozenset[str]:
    """The links under a files source's local folder that lead out of it."""
    base = _local_folder(source_path)
    return frozenset(name for name, out in local_tree(base) if out) if base else frozenset()


def found_tables_check(
    source_path: str, *, directory: str | None = None, withheld: frozenset[str] | None = None
) -> Callable[[str], None]:
    """What raises :class:`TableOutsideSource` for the name of a table with no ``file_glob``, by
    one walk of the source's folder, made here. ``directory`` and ``withheld``: see
    :func:`require_tables_inside`. A name that a link and a file inside both have is the file's
    only where the adapter was started without the link."""
    import os

    base = _local_folder(source_path, directory)
    tree = [] if base is None else list(local_tree(base))
    links = [(name, os.path.isdir(os.path.join(base or "", name))) for name, out in tree if out]
    links += _links_out_again(base or "", tree, links)
    files = [name for name, out in tree if out is False]

    def require(table_name: str) -> None:
        for name, folder in links:
            if not _is_table_of(table_name, name, folder=folder):
                continue
            apart = withheld is None or name in withheld
            if not (apart and any(_is_table_of(table_name, file) for file in files)):
                raise TableOutsideSource(table_name, name)

    return require


@dataclass(frozen=True)
class _Held:
    """What a path held. ``changed``: when its inode last did, a rename of it included."""

    device: int
    inode: int
    changed: int


def _held(path: str) -> _Held | None:
    """None for nothing there."""
    import os

    try:
        found = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return _Held(found.st_dev, found.st_ino, found.st_ctime_ns)


@dataclass(frozen=True)
class _Listed:
    """A folder a table's pattern is matched in: the folder, and the names in it."""

    table: str
    folder: _Held | None
    names: frozenset[str]


def _names_in(folder: str) -> frozenset[str]:
    import os

    try:
        return frozenset(os.listdir(folder))
    except (FileNotFoundError, NotADirectoryError):
        return frozenset()


@dataclass(frozen=True)
class FilesAsRead:
    """What tables of a files source are read through, as it stood before they were read: a link
    led out of the folder and put back within one read is there neither before nor after it.

    ``entries``: each file, folder and link on the way to a table's files, by its path, with the
    table; and every link of the folder. ``folders``: what holds them. ``listed``: each folder a
    pattern is matched in: a file that came and went is told by nothing else."""

    base: str
    entries: Mapping[str, tuple[str, _Held | None]]
    folders: Mapping[str, _Held | None]
    listed: Mapping[str, _Listed]

    def require_unmoved(self) -> None:
        """Raise :class:`FilesMovedAsRead` when one of ``entries`` was moved or replaced since, or a
        file came to one of ``listed`` and left it. A file written in place was not moved, nor was
        one another arrived beside; where both came at once the two are not told from a move, so
        the rows are not kept."""
        import os

        def moved(table: str, path: str) -> FilesMovedAsRead:
            return FilesMovedAsRead(table, os.path.relpath(path, self.base))

        for path, (table, was) in self.entries.items():
            now = _held(path)
            if now == was:
                continue
            if now is None or was is None or (now.device, now.inode) != (was.device, was.inode):
                raise moved(table, path)
            at = os.path.dirname(path)
            if _held(at) != self.folders[at]:
                raise moved(table, path)
        for path, listed in self.listed.items():
            if _held(path) != listed.folder and _names_in(path) == listed.names:
                raise moved(listed.table, path)


def files_as_read(
    source_path: str, tables: Mapping[str, str | None], *, directory: str | None = None
) -> FilesAsRead:
    """What ``tables`` (a table's name and its ``file_glob``) are read through as it stands now.
    Nothing for a source that is not a local folder or file: no other tells when it changed.
    ``directory``: see :func:`require_tables_inside`."""
    import glob as _glob
    import os

    alone = source_path if directory is None else directory
    folder = None if os.path.isfile(alone) else _local_folder(source_path, directory)
    if folder is None and not os.path.isfile(alone):
        return FilesAsRead("", {}, {}, {})
    base = os.path.realpath(os.path.dirname(alone) if folder is None else folder)
    inside = inside_of(base)
    entries: dict[str, tuple[str, _Held | None]] = {}
    folders: dict[str, _Held | None] = {}
    listed: dict[str, _Listed] = {}

    def through(table: str, path: str) -> None:
        """``path`` and each folder it is in, up to ``base``."""
        while path != base and path not in entries:
            at = os.path.dirname(path)
            entries[path] = (table, _held(path))
            folders.setdefault(at, _held(at))
            path = at

    tree = [] if folder is None else [name for name, out in local_tree(base) if out is False]
    beside = {at for name in tree for at in _folders_of(name)}
    linked = [name for name in (*tree, *beside) if os.path.islink(os.path.join(base, name))]
    for table, file_glob in tables.items():
        if folder is None:
            names = [os.path.basename(alone)]
        elif file_glob:
            pattern = inside_pattern(file_glob)
            fixed = _fixed_part(pattern)
            start = os.path.join(base, *fixed)
            below = [start]
            if len(pattern.split("/")) > len(fixed) + 1:  # it is matched in folders under it too
                below += [at for at, _folders, _names in os.walk(start)]
                below += [at for at in (os.path.join(base, b) for b in beside) if inside(at)]
            for at in below:
                at = os.path.realpath(at)
                listed.setdefault(at, _Listed(table, _held(at), _names_in(at)))
            names = _adapter_names(base, pattern)  # and as the engine's own reader matches it:
            names += _glob.glob(pattern, root_dir=base, recursive=True, include_hidden=True)
        else:
            names = [name for name in tree if _is_table_of(table, name)]
        for name in (*names, *linked):
            path = os.path.normpath(os.path.join(base, name))
            through(table, path)
            if inside(path):
                through(table, os.path.realpath(path))
    return FilesAsRead(base, entries, folders, listed)


def _links_out_again(
    base: str, tree: Sequence[tuple[str, bool | None]], links: Sequence[tuple[str, bool]]
) -> list[tuple[str, bool]]:
    """Each of ``links``, the links out under ``base``, by its name through each link of ``tree``
    that leads back to a folder it is in: the adapter follows that link too, once, and names what it
    finds there by it."""
    import os

    root = os.path.realpath(base)
    again = []
    for back, out in tree:
        if out is not None:
            continue
        to = os.path.relpath(os.path.realpath(os.path.join(base, back)), root)
        under = "" if to == os.curdir else f"{to.replace(os.sep, '/')}/"
        again += [(f"{back}/{n[len(under) :]}", d) for n, d in links if n.startswith(under)]
    return again


def _folders_of(name: str) -> list[str]:
    """The folders of a path relative to a source's, each by its own."""
    parts = name.split("/")
    return ["/".join(parts[:depth]) for depth in range(1, len(parts))]


def adapter_glob(source_path: str) -> str | None:
    """The glob the file adapter finds a files source's tables with: the path's own, or None for
    every file. The adapter follows every link, so where one under the folder leads out of it the
    glob names what is inside instead: each file, or the folder of it that holds no such link. A
    file that arrives beside such a link is found when the source's server is next started."""
    import os
    import re
    import unicodedata

    source_glob = split_source_path(source_path)[1]
    base = _local_folder(source_path)
    if base is None:
        return source_glob
    tree = list(local_tree(base))
    if not any(out for _name, out in tree):
        return source_glob
    # Every folder with a link out in it, at any depth, or a link back to one that has.
    beside = {
        name.rsplit("/", depth)[0] if depth <= name.count("/") else ""
        for name, out in tree
        if out is not False
        for depth in range(1, name.count("/") + 2)
    }
    wanted = None
    if source_glob is not None:
        wanted = {
            os.path.relpath(f, base).replace(os.sep, "/") for f in _glob_paths(base, source_glob)
        }

    def written(name: str) -> str:
        parts = name.split("/")
        folders = ("/".join(parts[:depth]) for depth in range(1, len(parts)))
        whole = next((f for f in folders if f not in beside), None) if wanted is None else None
        literal = re.sub(r"([\\*?\[\]{},])", r"\\\1", whole or name)
        return f"{literal}/**" if whole else literal

    inside = [
        written(name) for name, out in tree if out is False and (wanted is None or name in wanted)
    ]
    # A name is matched as Java lists it, which on macOS is composed.
    forms = [form for name in inside for form in (name, unicodedata.normalize("NFC", name))]
    # The last matches no file: it holds the character that makes the whole a glob to the adapter.
    return "{" + ",".join([*dict.fromkeys(forms), "*/"]) + "}"


def _require_no_link_out(base: str, file_glob: str, pattern: str) -> None:
    """Every file ``pattern`` matches under the local directory ``base``, here
    (:mod:`glob`) or in the file adapter (:func:`_adapter_names`), and the directory it starts
    from, is inside ``base`` once its symbolic links are followed."""
    import glob as _glob
    import os

    if "**" in pattern:
        _require_an_end(base)
    inside = inside_of(base)

    def _inside(name: str) -> bool:
        return inside(os.path.join(base, name))

    for form in dict.fromkeys((pattern, pattern.replace("\\", "/"))):
        start = os.path.join("", *_fixed_part(form))
        # The directory first: one that leads out is not listed.
        if not _inside(start):
            raise FilePatternOutsideSource(file_glob, link=start)
        found = _glob.glob(form, root_dir=base, recursive=True, include_hidden=True)
        for name in (*found, *sorted(_adapter_names(base, form))):
            if not _inside(name):
                raise FilePatternOutsideSource(file_glob, link=name)


def _require_in_source_glob(base: str, source_path: str, file_glob: str, pattern: str) -> None:
    """Every file the file adapter reads for ``pattern`` under the local directory ``base`` is one
    the glob of ``source_path`` matches, when its path is a glob."""
    import glob as _glob
    import os

    source_glob = split_source_path(source_path)[1]
    if source_glob is None:
        return
    if "**" in source_glob:
        _require_an_end(base)
    allowed = {
        os.path.normpath(name)
        for name in _glob.glob(source_glob, root_dir=base, recursive=True, include_hidden=True)
    }
    for form in dict.fromkeys((pattern, pattern.replace("\\", "/"))):
        for name in sorted(_adapter_names(base, form, _adapter_name)):
            path = os.path.join(base, name)
            if name not in allowed and os.path.isfile(path):
                raise FileOutsideSourceGlob(file_glob, path, source_path)


#: The transports whose folders may hold symbolic links, which their server follows.
_LINK_TRANSPORTS = frozenset({"sftp", "ssh", "smb", "ftp"})


def _require_remote_inside(
    fs: Any, root: str, file_glob: str, pattern: str, files: Sequence[str]
) -> None:
    """Every path matched on a remote filesystem is one under ``root``, reached through no
    symbolic link where the transport has them (``_LINK_TRANSPORTS``)."""
    under = root.rstrip("/") + "/"
    for path in files:
        if not path.startswith(under):
            raise FilePatternOutsideSource(file_glob)
        try:
            inside_pattern(path[len(under) :])
        except FilePatternOutsideSource:
            raise FilePatternOutsideSource(file_glob) from None
    protocols = {fs.protocol} if isinstance(fs.protocol, str) else set(fs.protocol)
    if not protocols & _LINK_TRANSPORTS:
        return
    listed: dict[str, dict[str, str]] = {}
    for path in ("/".join([under[:-1], *_fixed_part(pattern)]), *files):
        parts = path[len(under) :].split("/") if len(path) > len(under) else []
        for depth, part in enumerate(parts):
            parent = under + "/".join(parts[:depth])
            if parent not in listed:
                listed[parent] = {
                    e["name"].rstrip("/").rsplit("/", 1)[-1]: e["type"]
                    for e in fs.ls(parent.rstrip("/") or "/", detail=True)
                }
            kind = listed[parent].get(part)
            if kind is None:
                break  # nothing of that name: there is nothing below it to reach
            if kind not in ("file", "directory"):
                raise FilePatternOutsideSource(file_glob, link="/".join(parts[: depth + 1]))


def _files_inside(base: str, file_glob: str, storage_options: StorageOptions) -> list[str]:
    """The files ``file_glob`` matches under ``base``, each shown to be inside it."""
    from fsspec.implementations.local import LocalFileSystem

    pattern = inside_pattern(file_glob)
    if not _is_uri(base):
        _require_no_link_out(base, file_glob, pattern)
        return _glob_paths(base, pattern, storage_options)
    fs, root = remote_fs(base, storage_options)
    if isinstance(fs, LocalFileSystem):
        _require_no_link_out(root, file_glob, pattern)
        return _glob_paths(base, pattern, storage_options)
    files = _glob_paths(base, pattern, storage_options)
    paths = [f.split("://", 1)[1] for f in files]
    _require_remote_inside(fs, root, file_glob, pattern, paths)
    return files


def require_inside(source_path: str, file_glob: str, *, directory: str | None = None) -> None:
    """Raise :class:`FileOutsideSourceGlob` when ``file_glob`` is not inside ``source_path``: by
    its text for any source, and for a local one by its symbolic links, by the one file the path
    names and by the files the path's own glob matches. No remote is listed. ``directory``: see
    :func:`require_tables_inside`."""
    import os

    pattern = inside_pattern(file_glob)
    if _is_uri(source_path) and not source_path.startswith("file://"):
        return
    if names_one_file(source_path) if directory is None else os.path.isfile(directory):
        if not _matches_the_file(source_path, pattern):
            raise FilePatternOutsideSource(file_glob)
        return
    base = pattern_base(source_path) if directory is None else directory
    local = remote_fs(base, None)[1] if _is_uri(base) else base
    _require_no_link_out(local, file_glob, pattern)
    _require_in_source_glob(local, source_path, file_glob, pattern)


def _glob_paths(base: str, pattern: str, storage_options: StorageOptions = None) -> list[str]:
    """The files ``pattern`` matches under ``base``, sorted: :mod:`glob` for a local path,
    fsspec's own globbing for a URI. A directory is not a file of the match."""
    import glob as _glob
    import os

    if _is_uri(base):
        fs, root = remote_fs(base, storage_options)
        proto = base.split("://", 1)[0]
        found = fs.glob(f"{root.rstrip('/')}/{pattern}", detail=True)
        return sorted(f"{proto}://{m}" for m, info in found.items() if info["type"] == "file")
    if "**" in pattern:
        _require_an_end(base or os.curdir)
    found = _glob.glob(os.path.join(base, pattern), recursive=True)
    return sorted(m for m in found if os.path.isfile(m))


def source_glob_files(source_path: str, storage_options: StorageOptions = None) -> list[str] | None:
    """The files a files source's glob decides (REQ-788), sorted; None when the source's path is
    no glob (a directory or one file, whose files are not narrowed). An empty list is a glob that
    matches nothing; :func:`require_source_glob_matches` refuses it by name."""
    base, pattern = split_source_path(source_path)
    if pattern is None:
        return None
    return _glob_paths(base, pattern, storage_options)


def require_source_glob_matches(source_path: str, storage_options: StorageOptions = None) -> None:
    """Raise :class:`SourceGlobMatchesNothing` when the source's path is a glob that matches no
    file. A path with no glob is not checked here."""
    files = source_glob_files(source_path, storage_options)
    if files is not None and not files:
        raise SourceGlobMatchesNothing(source_path)


def matched_files(
    source_path: str, file_glob: str, storage_options: StorageOptions = None
) -> list[str]:
    """The files a table's ``file_glob`` matches, sorted. ``file_glob`` is evaluated under the
    source's directory (:func:`pattern_base`) and every file it matches is inside it: a pattern
    that leaves it, by its own text (:func:`inside_pattern`) or through a symbolic link, is
    refused by name (:class:`FilePatternOutsideSource`). A local path uses :mod:`glob`; an fsspec
    URI (``s3://`` …) uses fsspec's own globbing.

    A source whose path names one file has that file alone (:func:`names_one_file`): it is what a
    pattern matching its name matches, and no file beside it is listed.

    Under a globbed source a matched file the source's glob does not match is refused by name
    (:class:`FileOutsideSourceGlob`): the source's glob decides its files. An empty match is
    the caller's to act on and is not raised here."""
    if names_one_file(source_path, storage_options):
        return [source_path] if _matches_the_file(source_path, inside_pattern(file_glob)) else []
    base = pattern_base(source_path, storage_options)
    files = _files_inside(base, file_glob, storage_options)
    source_glob = split_source_path(source_path)[1]
    if source_glob is not None:
        allowed = set(_glob_paths(base, source_glob, storage_options))
        outside = next((f for f in files if f not in allowed), None)
        if outside is not None:
            raise FileOutsideSourceGlob(file_glob, outside, source_path)
        require_inside(source_path, file_glob)
    return files


def validate_glob_table(
    glob: str, files: list[str], columns_of: "Callable[[str], Sequence[str]]"
) -> list[str]:
    """The agreed columns of a files-glob table, or raise. ``columns_of`` introspects one file's
    column names. A glob that matches no file is a configuration error named here (REQ-788); files
    of more than one type are refused by name (REQ-2234, :class:`FileTypesDiffer`)."""
    if not files:
        raise FileGlobMatchesNothing(glob)
    glob_file_type(glob, files)  # REQ-2234: one type, before any file is read as one
    return require_same_columns(glob, {path: list(columns_of(path)) for path in files})


def columns_of_file(path: str, storage_options: StorageOptions = None) -> list[str]:
    """One file's column names, as the file-source introspector reads them (REQ-788). The file's
    own extension picks the reader (csv/parquet/sqlite), not the source's umbrella ``files`` type."""
    from provisa.file_source.crawler import _source_type_for_path
    from provisa.file_source.source import FileSourceConfig, discover_schema

    file_type = _source_type_for_path(path)
    if file_type is None:
        raise ValueError(f"file {path!r} has no supported file-source type")
    cfg = FileSourceConfig(
        id="_glob",
        source_type=file_type,
        path=path,
        options={"storage_options": storage_options},
    )
    return [col["name"] for col in discover_schema(cfg)]


#: File extensions DuckDB reads as one relation over a list, by reader function.
_GLOB_READER = {"csv": "read_csv", "parquet": "read_parquet"}


def _glob_reader_fn(files: list[str]) -> str:
    """The DuckDB table function that reads ``files`` as one relation; raises when the matched
    files are not one homogeneous readable kind (REQ-788)."""
    import os

    exts = {os.path.splitext(f)[1].lower().lstrip(".") for f in files}
    kinds = {"csv": "csv", "tsv": "csv", "txt": "csv", "parquet": "parquet", "pq": "parquet"}
    families = {kinds.get(e) for e in exts}
    if families == {"csv"}:
        return "read_csv"
    if families == {"parquet"}:
        return "read_parquet"
    raise ValueError(
        f"a files-glob table must match one readable kind (csv or parquet); matched {sorted(exts)}"
    )


def duckdb_glob_relation(
    files: list[str], columns: list[str], source_file_column: str | None
) -> tuple[str, list[str]]:
    """The DuckDB ``SELECT`` that reads ``files`` as one relation, and its parameters. The
    projection is the table's declared columns in order, plus ``source_file_column`` from
    DuckDB's ``filename`` when declared — so the relation's shape is exactly the replica's. CSV
    is read with ``union_by_name=false``: the column-set rule already holds, so a positional
    union would hide a drift the validator refuses by name (REQ-788)."""
    fn = _glob_reader_fn(files)
    placeholders = ", ".join("?" for _ in files)
    opts = "union_by_name=false, filename=true, header=true, auto_detect=true"
    if fn == "read_parquet":
        opts = "filename=true"
    proj = ", ".join(f'"{c}"' for c in columns)
    if source_file_column:
        proj += f', filename AS "{source_file_column}"'
    sql = f"SELECT {proj} FROM {fn}([{placeholders}], {opts})"
    return sql, list(files)


def propose_glob_groups(discovered: list[dict], root: str) -> list[dict]:
    """Group crawled files that share a column set into candidate glob tables (REQ-788).

    ``discovered`` is :func:`provisa.file_source.crawler.crawl_directory`'s output (one descriptor
    per file). Files in the same directory with the same extension and the same column set are
    proposed as ONE logical table: ``{glob, columns, type, files}`` with the glob relative to
    ``root`` (what a table's ``file_glob`` is evaluated against). Only a group of two or more is
    proposed — a lone file is registered as itself, not a glob. The operator accepts a proposal;
    nothing is auto-registered (registration is the curation)."""
    import os

    groups: dict[tuple[str, str, frozenset[str]], dict] = {}
    for entry in discovered:
        path = entry["path"]
        tables = entry.get("tables") or []
        if len(tables) != 1:  # a multi-table file (e.g. sqlite) is not a glob member
            continue
        cols = [c["name"] for c in tables[0].get("columns", [])]
        if not cols:
            continue
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        reldir = os.path.dirname(os.path.relpath(path, root)) if root else os.path.dirname(path)
        key = (reldir, ext, frozenset(cols))
        group = groups.setdefault(
            key,
            {
                "glob": f"{reldir}/*.{ext}" if reldir and reldir != "." else f"*.{ext}",
                "columns": cols,
                "type": entry.get("type"),
                "files": [],
            },
        )
        group["files"].append(path)
    return [g for g in groups.values() if len(g["files"]) >= 2]


def glob_freshness_token(stats: list[tuple[str, float, int]]) -> str:
    """A change token for a files-glob table from its matched files' stats (REQ-788): the file
    count, the latest mtime and the total size. A new, removed, grown or re-written file moves
    the token, so the replica is rebuilt; it is the files-glob analogue of the REQ-855 probe."""
    count = len(stats)
    max_mtime = max((m for _, m, _ in stats), default=0.0)
    total = sum(sz for _, _, sz in stats)
    return f"{count}:{max_mtime:.6f}:{total}"


def stat_matched_files(
    source_path: str, file_glob: str, storage_options: StorageOptions = None
) -> list[tuple[str, float, int]]:
    """``(path, mtime, size)`` for each file the glob matches, sorted — the input to
    :func:`glob_freshness_token`. A local path is stat'd directly; an fsspec URI through its
    filesystem's ``info``."""
    import os

    files = matched_files(source_path, file_glob, storage_options)
    if _is_uri(source_path):
        out = []
        for f in files:
            fs, path = remote_fs(f, storage_options)
            info = fs.info(path)
            out.append((f, float(info.get("mtime", 0) or 0), int(info.get("size", 0) or 0)))
        return out
    return [(f, os.path.getmtime(f), os.path.getsize(f)) for f in files]


# --- Combining files into one table (REQ-788, COMBINING FILES IS ITS OWN ACTION) -------------

#: Compression suffixes the file adapter strips before a file's own extension.
_COMPRESSED = (".gz", ".bz2", ".xz", ".zst")


def relative_to_base(base: str, path: str) -> str:
    """``path`` (one of :func:`matched_files`' results) relative to ``base``, the directory a
    table's ``file_glob`` is evaluated under (:func:`pattern_base`), with ``/`` separators: what
    the glob itself names."""
    import os

    if _is_uri(base):
        return path[len(base.rstrip("/")) + 1 :]
    return os.path.relpath(path, base).replace(os.sep, "/")


def table_key(name: str) -> str:
    """A listed table's name or a file's stem, compared case- and punctuation-free."""
    import re

    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def file_keys(rel: str) -> set[str]:
    """The table names a file may be listed under: its stem, alone or with its directories."""
    lowered = rel
    for suffix in _COMPRESSED:
        if lowered.lower().endswith(suffix):
            lowered = lowered[: -len(suffix)]
    stem = lowered.rsplit(".", 1)[0] if "." in lowered.rsplit("/", 1)[-1] else lowered
    base = lowered.rsplit("/", 1)[-1]
    # A listing may name a file by its stem or by its whole name, alone or with its directories.
    return {
        table_key(stem),
        table_key(stem.rsplit("/", 1)[-1]),
        table_key(lowered),
        table_key(base),
    }


def column_agreement(
    per_file: Mapping[str, Sequence[str]],
) -> tuple[list[str], list[dict]]:
    """The columns every file carries (in the reference file's order) and each file whose column
    set differs from the reference, with what it lacks and what it adds. The reference is the
    column set most files carry (the first file's on a tie), so the odd one out is the one named."""
    if not per_file:
        return [], []
    sets = {path: column_set(cols) for path, cols in per_file.items()}
    counts: dict[frozenset[str], int] = {}
    for s in sets.values():
        counts[s] = counts.get(s, 0) + 1
    reference = max(counts, key=lambda s: (counts[s], -list(sets.values()).index(s)))
    ref_file = next(path for path, s in sets.items() if s == reference)
    everywhere = frozenset.intersection(*sets.values())
    shared = [c for c in per_file[ref_file] if c in everywhere]
    differing = [
        {
            "file": path,
            "missing": sorted(reference - s),
            "extra": sorted(s - reference),
        }
        for path, s in sets.items()
        if s != reference
    ]
    return shared, differing


def _common_prefix(names: list[str]) -> str:
    import os

    return os.path.commonprefix(names)


def _common_suffix(names: list[str]) -> str:
    import os

    return os.path.commonprefix([n[::-1] for n in names])[::-1]


def glob_candidates(picked: list[str]) -> list[str]:
    """Globs (in :mod:`glob`'s dialect, relative to the source directory) that match every picked
    file, most readable first: one name; a common prefix and suffix around ``*``; and, for names
    of one length, each differing position as a character class."""
    import glob as _glob
    import posixpath

    dirs = {posixpath.dirname(p) for p in picked}
    if len(dirs) == 1:
        only = dirs.pop()
        lead = _glob.escape(only) + "/" if only else ""
    else:
        common = posixpath.commonpath(list(dirs)) if all(dirs) else ""
        lead = (_glob.escape(common) + "/" if common else "") + "**/"
    names = sorted({posixpath.basename(p) for p in picked})
    if len(names) == 1:
        return [lead + _glob.escape(names[0])]
    out = []
    prefix = _common_prefix(names)
    suffix = _common_suffix(names)
    shortest = min(len(n) for n in names)
    suffix = suffix[max(0, len(prefix) + len(suffix) - shortest) :]
    out.append(lead + _glob.escape(prefix) + "*" + _glob.escape(suffix))
    if len({len(n) for n in names}) == 1:
        parts = []
        for i in range(len(names[0])):
            chars = sorted({n[i] for n in names})
            if len(chars) == 1:
                parts.append(_glob.escape(chars[0]))
            elif any(c in "[]!-^\\" for c in chars):
                parts = []
                break
            else:
                parts.append("[" + "".join(chars) + "]")
        if parts:
            out.append(lead + "".join(parts))
    return out


def derive_glob(picked: list[str], matches: "Callable[[str], list[str]]") -> tuple[str, list[str]]:
    """The narrowest glob over the ``picked`` files (relative paths) and the files it would match
    besides them. ``matches`` evaluates a glob as the server reads it (relative results). The first
    candidate that matches exactly the picked set wins; else the one adding the fewest files."""
    wanted = set(picked)
    best: tuple[str, list[str]] | None = None
    for glob in glob_candidates(picked):
        found = set(matches(glob))
        if not wanted <= found:
            continue
        extra = sorted(found - wanted)
        if not extra:
            return glob, []
        if best is None or len(extra) < len(best[1]):
            best = (glob, extra)
    if best is None:
        raise ValueError(f"no glob matches every picked file: {', '.join(sorted(picked))}")
    return best
