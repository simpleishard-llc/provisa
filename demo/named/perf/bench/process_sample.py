# Copyright (c) 2026 Kenneth Stott
# Canary: af9ca6a3-7abb-486b-9505-4872047a4df7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""What a soak samples of the server (REQ-1911): its process tree's resident memory, threads, file
descriptors and sockets from ``/proc``, the bytes under each spill directory, and Redis's memory
and keys from ``INFO``. A figure that cannot be read is reported as ``{"error": reason}``, never
guessed (a developer's Mac has no ``/proc``)."""

# Requirements: REQ-1911

from __future__ import annotations

import os
import socket
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from paging import PROC

# What /proc answers for a process, thread or descriptor that is no longer there: ENOENT when its
# entry is looked up, ESRCH when it ended after the entry was opened.
_GONE = (FileNotFoundError, ProcessLookupError)


def _status(proc: Path, pid: int) -> dict[str, str]:
    fields = {}
    for line in (proc / str(pid) / "status").read_text().splitlines():
        key, _, value = line.partition(":")
        fields[key] = value.strip()
    return fields


class _Ended(Exception):
    """A process ended before it was read."""


def _children(proc: Path, pid: int) -> list[int]:
    """The children of each of ``pid``'s threads; a thread that ended while walked has none."""
    try:
        tasks = list((proc / str(pid) / "task").iterdir())
    except _GONE as exc:
        raise _Ended(pid) from exc
    out: list[int] = []
    for task in tasks:
        try:
            out.extend(int(p) for p in (task / "children").read_text().split())
        except _GONE:
            continue  # this thread ended; the process's other threads still name their children
    return out


def _live_status(proc: Path, pid: int) -> dict[str, str]:
    """``pid``'s status. It has ended when its entry is gone, and when it has given up its memory
    (exiting, and a zombie its parent has not reaped), which leaves its status no ``VmRSS``."""
    try:
        status = _status(proc, pid)
    except _GONE as exc:
        raise _Ended(pid) from exc
    if "VmRSS" not in status:
        raise _Ended(pid)
    return status


def _fd_targets(proc: Path, pid: int) -> list[str]:
    """What each open descriptor of ``pid`` names; one closed while walked is left out."""
    targets = []
    try:
        for fd in (proc / str(pid) / "fd").iterdir():
            try:
                targets.append(os.readlink(fd))
            except _GONE:
                continue  # this descriptor was closed; the process is still read
    except _GONE as exc:
        raise _Ended(pid) from exc
    except PermissionError:
        # The descriptors of a process that has given up its memory belong to root.
        _live_status(proc, pid)
        raise
    return targets


def _dir_bytes(path: Path) -> int:
    return sum(
        (Path(root) / name).lstat().st_size for root, _, files in os.walk(path) for name in files
    )


def tree(root: int, spill_dirs: Iterable[Path], proc: Path = PROC) -> dict[str, Any]:
    """``root`` and its live descendants summed: processes, ``rss_kb``, threads, fds, the fds
    that are sockets; and the bytes under each spill directory, by its path. A descendant that
    ends while the tree is read is left out; ``root`` having ended is an error."""
    try:
        totals = {"processes": 0, "rss_kb": 0, "threads": 0, "fds": 0, "sockets": 0}
        todo = [root]
        while todo:
            pid = todo.pop()
            try:
                todo.extend(_children(proc, pid))
                fds = _fd_targets(proc, pid)
                # Last: a process that still has a status was alive while its descriptors were read.
                status = _live_status(proc, pid)
            except _Ended as exc:
                if pid == root:
                    raise FileNotFoundError(f"no live process at {proc / str(root)}") from exc
                continue
            totals["processes"] += 1
            totals["rss_kb"] += int(status["VmRSS"].split()[0])
            totals["threads"] += int(status["Threads"])
            totals["fds"] += len(fds)
            totals["sockets"] += sum(target.startswith("socket:") for target in fds)
        return {**totals, "spill_bytes": {str(d): _dir_bytes(d) for d in spill_dirs}}
    except OSError as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def parse_redis_info(text: str) -> dict[str, int]:
    """``used_memory``, ``used_memory_rss`` and the keys of every database, from ``INFO``."""
    fields = dict(
        line.split(":", 1) for line in text.splitlines() if ":" in line and not line.startswith("#")
    )
    keys = sum(
        int(value.split(",")[0].removeprefix("keys="))
        for name, value in fields.items()
        if name.startswith("db")
    )
    return {
        "used_memory": int(fields["used_memory"]),
        "used_memory_rss": int(fields["used_memory_rss"]),
        "keys": keys,
    }


def redis_info_text(host: str, port: int) -> str:
    """Redis's ``INFO``, read over one connection (an inline command; the reply is one bulk
    string, ``$<length>\\r\\n<text>\\r\\n``)."""
    with socket.create_connection((host, port), timeout=5) as conn:
        conn.sendall(b"INFO\r\n")
        reader = conn.makefile("rb")
        header = reader.readline()
        if not header.startswith(b"$"):
            raise ValueError(f"Redis answered {header!r}")
        return reader.read(int(header[1:])).decode()


def redis_info(host: str, port: int) -> dict[str, Any]:
    """``parse_redis_info`` of a Redis server's ``INFO``, or the error met reading it."""
    try:
        return parse_redis_info(redis_info_text(host, port))
    except (OSError, ValueError) as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
