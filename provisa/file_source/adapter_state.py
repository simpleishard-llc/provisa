# Copyright (c) 2026 Kenneth Stott
# Canary: cd3fffd6-e4bd-4cce-98b7-2cb4087c0a73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The file adapter's working files of one files source: a directory for what its server reads.

The adapter keeps the tables it made of a source's files, their rows among them, and finds them
there at its next start -- those of a file deleted since, or that the source's path does not
reach any more, or that is a link out of it by now, included. So a directory is kept for one set
of files (:func:`_identity`): a server started on other files starts on an empty one, and one
started on the same files finds what was made of them.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

from provisa.core import request_deadline
from provisa.core.host_lock import FileLock

_HELD = ".held"


class AdapterState:
    """The working directory ``path`` of one running server, held until :meth:`release`."""

    def __init__(self, path: Path, lock: FileLock) -> None:
        self.path = path
        self._lock = lock

    def release(self) -> None:
        """The server has stopped. The directory stays, for the next one on the same files."""
        self._lock.remove()


def _identity(operand: dict) -> str:
    """What a server given ``operand`` reads: the operand, and each file in its local directory
    by its name and its stored file."""
    from provisa.file_source.files_glob import local_tree

    directory = operand.get("directory", "")
    names: list[tuple[str, bool | None]] = []
    if os.path.isdir(directory):
        names = sorted(local_tree(directory), key=lambda found: found[0])
    elif os.path.isfile(directory):  # a source of one file
        names = [("", False)]
    files: list[list] = []
    for name, out in names:
        if out is False:
            stored = os.stat(os.path.join(directory, name) if name else directory)
            files.append([name, stored.st_ino, stored.st_size, stored.st_mtime_ns])
        else:
            files.append([name, out])
    written = json.dumps([operand, files], sort_keys=True)
    return hashlib.sha256(written.encode("utf-8", "surrogateescape")).hexdigest()[:32]


def _claim(at: Path, wanted: str) -> FileLock:
    """The lock that holds the directory ``wanted``, which is there; every one no running server
    holds is gone. One claim at a time."""
    turn = FileLock(at / "turn.lock")
    while not turn.try_acquire():  # within the current request's deadline
        request_deadline.check()
        time.sleep(0.05)
    try:
        number = 0
        while not (held := FileLock(at / f"{wanted}.{number}{_HELD}")).try_acquire():
            number += 1
        in_use = {wanted}
        for path in at.glob(f"*{_HELD}"):
            if path == held.path:
                continue
            other = FileLock(path)
            if other.try_acquire():
                other.remove()  # its server ended without releasing it
            else:
                in_use.add(path.name.split(".")[0])
        for path in at.iterdir():
            if path.is_dir() and path.name not in in_use:
                shutil.rmtree(path)
        (at / wanted).mkdir(exist_ok=True)
        return held
    finally:
        turn.release()


def hold_adapter_state(at: Path, operand: dict) -> AdapterState:
    """The working directory under ``at`` of a server given ``operand``. Every other directory
    there that no running server holds, of this process or another, is removed: it is of files the
    source has no more."""
    at.mkdir(parents=True, exist_ok=True)
    wanted = _identity(operand)
    shield = request_deadline.shielded()  # a request ended here leaves no lock taken
    with shield.lock:
        shield.settle()
        return AdapterState(at / wanted, _claim(at, wanted))
