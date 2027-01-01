# Copyright (c) 2026 Kenneth Stott
# Canary: 97c48860-fa9c-4042-9dde-5b6a28ff0194
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""No Brotli Parquet file reaches the file adapter's own DuckDB (CVE-2026-111497).

The Calcite file adapter (the ``files`` pgwire bundle and Trino's ``file`` catalog, calcite
engine-v0.131.1) reads Parquet with DuckDB 1.5.6, whose Brotli decoder is the unfixed one, and no
fixed DuckDB 1.5 is released. So before the adapter reads a source's files, each Parquet file's
footer is read here, which names every column's codec and decompresses nothing. A Brotli column is
refused by name, and so is a file whose codecs cannot be read. A file on this host is a Parquet
file by its name, by the name of the file a link leads to, or by what it holds. A remote one is by
its name alone, which is what the adapter goes by, and it is read under that name: opening every
other file of a store to see what it holds would read the store. Nothing else reads files through
that DuckDB, so nothing else is checked. This module goes when the adapter ships DuckDB 2.0.1.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator, Mapping
from functools import cache, partial
from typing import Any

#: What the refusal tells the reader to do instead.
WAY_OUT = (
    "Write the file with zstd or snappy, or read it through DuckDB 2.0.1: a source of type "
    "parquet on the DuckDB engine."
)

#: The adapter reads a file as Parquet by its name, any compression suffix of its own aside.
_COMPRESSED = r"(?:\.(?:gz|gzip|bz2|xz|zip))?"
_PARQUET_NAME = re.compile(rf"\.parquet{_COMPRESSED}$", re.IGNORECASE)
_LITERAL_EXTENSION = re.compile(r"\.[A-Za-z0-9_-]+$")


class ParquetRefused(PermissionError):
    """A Parquet file the file adapter is not given to read."""

    code = "data.parquet_refused"

    def __init__(self, message: str, **params: str) -> None:
        super().__init__(message)
        self.params = params


class BrotliParquetRefused(ParquetRefused):
    """A Parquet file holds a Brotli-compressed column."""

    code = "data.parquet_brotli_refused"

    def __init__(self, source_id: str, file: str, column: str) -> None:
        super().__init__(
            f"source {source_id!r}: column {column!r} of {file!r} is compressed with Brotli, which "
            f"the file adapter does not read (CVE-2026-111497). {WAY_OUT}",
            source=source_id,
            file=file,
            column=column,
        )


class ParquetNotChecked(ParquetRefused):
    """The codecs of a source's Parquet files cannot be read before the file adapter reads them."""

    code = "data.parquet_not_checked"

    def __init__(self, source_id: str, file: str, why: str) -> None:
        super().__init__(
            f"source {source_id!r}: the compression of {file!r} cannot be checked ({why}), and the "
            f"file adapter does not read Brotli (CVE-2026-111497). {WAY_OUT}",
            source=source_id,
            file=file,
            reason=why,
        )


def brotli_column(file: Any) -> str | None:
    """The first column of an open Parquet file any row group of which is
    compressed with Brotli, from the file's footer alone; None when there is none."""
    import pyarrow.parquet as pq

    with pq.ParquetFile(file) as parquet:
        footer = parquet.metadata
    for group in range(footer.num_row_groups):
        columns = footer.row_group(group)
        for index in range(columns.num_columns):
            chunk = columns.column(index)
            if chunk.compression.upper().startswith("BROTLI"):
                return chunk.path_in_schema
    return None


def may_match_parquet(pattern: str) -> bool:
    """Whether a glob, or one file's path, can name a Parquet file: False only when it ends in
    another file extension, written out."""
    extension = _LITERAL_EXTENSION.search(re.sub(f"{_COMPRESSED}$", "", pattern, flags=re.I))
    return extension is None or extension.group().lower() == ".parquet"


def _matcher(pattern: str | None) -> re.Pattern[str] | None:
    """What tells the files a source's glob decides from the others under its directory. None is
    every file: a source with no glob, or one in a form only the adapter reads (braces,
    escapes), under which more files are checked, never fewer."""
    if pattern is None or any(c in pattern for c in "{}\\"):
        return None
    out = []
    for part in re.findall(r"\*\*/|\*\*|\*|\?|\[[^]]+\]|.", pattern):
        if part.startswith("[") and len(part) > 1:
            inner = part[1:-1].replace("[", r"\[")
            out.append("[" + (f"^{inner[1:]}" if inner[0] == "!" else inner) + "]")
        else:
            out.append(
                {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}.get(
                    part, re.escape(part)
                )
            )
    return re.compile("".join(out), re.IGNORECASE)


def _link_out(root: str, path: str, inside: Callable[[str], bool]) -> str | None:
    """The link on the way from ``root`` to ``path`` that leads out of it; None when none does."""
    at = root
    for part in os.path.relpath(path, root).split(os.sep):
        at = os.path.join(at, part)
        if not inside(at):
            return at
    return None


def _local_files(root: str, inside: Callable[[str], bool]) -> Iterator[tuple[str, str]]:
    """Every file under ``root`` (or ``root`` itself, a file), with its path relative to it; links
    are followed once each. A directory that cannot be listed raises, naming the link alone when
    it is reached through one that leads out."""
    if not os.path.isdir(root):
        yield root, os.path.basename(root)
        return

    def unlisted(error: OSError) -> None:
        link = _link_out(root, error.filename, inside)
        if link is None:
            raise error
        raise PermissionError(f"what the link {link!r} leads to cannot be listed") from None

    seen: set[str] = set()
    for folder, folders, names in os.walk(root, onerror=unlisted, followlinks=True):
        real = os.path.realpath(folder)
        if real in seen:
            folders.clear()
            continue
        seen.add(real)
        for name in names:
            path = os.path.join(folder, name)
            yield path, os.path.relpath(path, root).replace(os.sep, "/")


def _named_parquet(file: str) -> bool:
    return _PARQUET_NAME.search(file) is not None


def _opened(file: str) -> Any:
    """A local file, open, that may be Parquet to the adapter: by its name, by the name of the file
    a link leads to, or by what it holds. None for any other."""
    named = _named_parquet(file) or _named_parquet(os.path.realpath(file))
    if not named and not os.access(file, os.R_OK):
        return None  # to the adapter too, which reads it under a name that is not Parquet's
    content = open(file, "rb")
    if named or content.read(4) in (b"PAR1", b"PARE"):
        content.seek(0)
        return content
    content.close()
    return None


def _linked_out() -> Any:
    """In place of opening a file a symbolic link of the source's folder leads out to: the adapter
    would follow the link, so the link is refused, and the file is not opened to say so."""
    raise PermissionError("it is a link that leads out of the source's folder")


def _s3(config: Mapping[str, Any]) -> tuple[Any, str]:
    """The filesystem and directory of a source the adapter reads with its own S3 storage
    (``mapping.storage_type``), opened with the settings the adapter is given."""
    from fsspec.implementations.arrow import ArrowFSWrapper
    from pyarrow.fs import S3FileSystem

    named = {
        "access_key": "accessKeyId",
        "secret_key": "secretAccessKey",
        "session_token": "sessionToken",
        "region": "region",
        "endpoint_override": "endpoint",
    }
    given = {ours: config[theirs] for ours, theirs in named.items() if config.get(theirs)}
    return ArrowFSWrapper(S3FileSystem(**given)), str(config["directory"]).split("://", 1)[-1]


def _parquet_files(
    source: Any, mapping: Mapping[str, Any], directory: str, matches: re.Pattern[str] | None
) -> Iterator[tuple[str, str, Callable[[], Any]]]:
    """Each file the adapter would find for ``source`` that may be Parquet: its path (the
    link's, for one behind a link that leads out), what it is now (its size and times, or what its
    store says of it), and how it is opened, which gives None for one that is not Parquet."""
    from provisa.file_source.cloud_drive import drive_storage_options
    from provisa.file_source.files_glob import inside_of, remote_fs

    storage = mapping.get("storage_type")
    if not storage and "://" not in directory:
        inside = cache(inside_of(directory))  # asked of each folder once, and of each link
        for file, relative in _local_files(directory, inside):
            if matches is not None and not matches.fullmatch(relative):
                continue
            folder = file if file == directory else os.path.dirname(file)
            if not inside(folder) or (os.path.islink(file) and not inside(file)):
                if _named_parquet(file):
                    link = _link_out(directory, file, inside)
                    assert link is not None, "a file outside the folder it was found under"
                    yield link, "", _linked_out
                continue
            if not _named_parquet(file) and not os.path.isfile(file):
                continue  # a pipe, or a link to nothing
            held = os.stat(file)
            stamp = repr((held.st_ino, held.st_size, held.st_mtime_ns, held.st_ctime_ns))
            yield file, stamp, partial(_opened, file)
        return
    if not storage:
        fs, root = remote_fs(directory, drive_storage_options(source))
    elif storage == "s3":
        fs, root = _s3(mapping["storage_config"])
    else:
        raise ValueError(f"Provisa does not list {storage} storage")
    root = root.rstrip("/")
    for file, info in fs.find(root, detail=True).items():
        relative = file[len(root) :].lstrip("/") or file.rsplit("/", 1)[-1]
        if _PARQUET_NAME.search(file) and (matches is None or matches.fullmatch(relative)):
            # A server's link: where it leads is not told, so it is taken to lead out.
            opened = _linked_out if info["type"] == "link" else partial(fs.open, file, "rb")
            yield file, repr(sorted(info.items())), opened


#: The files last read with no Brotli column, by the source they were read for: each file's path
#: and what it was then. A file that has not changed since is not opened again.
_CLEAN: dict[tuple[str, str], dict[str, str]] = {}


def _field(source: Any, name: str) -> Any:
    return source[name] if isinstance(source, Mapping) else getattr(source, name)


#: The source types the file adapter reads files of.
CHECKED_TYPES = frozenset({"files", "parquet", "csv"})


def refuse_brotli(source: Any, *, same_host: bool, directory: str | None = None) -> None:
    """Raise :class:`ParquetRefused` if the file adapter would read a Parquet file of ``source``
    that has a Brotli column, or one whose codecs cannot be read. ``source`` is one of
    ``CHECKED_TYPES``, a model or its row.

    ``same_host``: the adapter runs on this host, so a local path missing here holds no file for
    it. An engine's own host may hold files at a path this process does not see.

    ``directory``: the local folder, or one file, a running adapter was given for the source's
    path. It is what the adapter reads, wherever a link in the path has been led since."""
    from provisa.core.org_scope import source_key
    from provisa.core.secrets import resolve_secret_fields, resolve_secrets
    from provisa.file_source.files_glob import remote_fs, split_source_path

    source_id = _field(source, "id")
    stype = _field(source, "type")
    mapping = resolve_secret_fields(_field(source, "mapping") or {})
    path = resolve_secrets(_field(source, "path") or "")
    at, pattern = split_source_path(path)
    if not mapping.get("storage_type"):
        if directory is not None:
            at = directory
        elif at.startswith("file://"):
            at = remote_fs(at, None)[1]
        at = at or os.curdir  # a glob with no folder before it
        absent = "://" not in at and not os.path.exists(at)
        # A files source with no glob names a directory, whatever its name ends in.
        one_file = getattr(stype, "value", stype) != "files"
        if ("://" in at or absent) and (pattern is not None or one_file):
            if not may_match_parquet(path):
                return  # what is not on this host goes by its name
        if absent:
            if same_host:
                return
            raise ParquetNotChecked(source_id, path, "no such file or directory on Provisa's host")
    key = source_key(source_id)
    clean, now = _CLEAN.get(key, {}), {}
    file = path
    column = None
    try:
        for file, stamp, opened in _parquet_files(source, mapping, at, _matcher(pattern)):
            now[file] = stamp
            if clean.get(file) != stamp:
                content = opened()
                if content is None:
                    continue
                with content:
                    column = brotli_column(content)
                if column is not None:
                    break
    except Exception as exc:  # noqa: BLE001 - whatever stops the check, the file is refused by name
        raise ParquetNotChecked(source_id, file, str(exc) or type(exc).__name__) from exc
    if column is not None:
        raise BrotliParquetRefused(source_id, file, column)
    _CLEAN[key] = now
