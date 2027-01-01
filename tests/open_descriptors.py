# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 6edb6e8b-3ebc-4747-b199-b11900ed4b52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The descriptors a test process holds open that are not regular files: sockets, pipes, an event
loop's epoll, eventfd and io_uring. A test process past 1,024 of them fails in every later test
whose client waits with select() (redis-py does), so a test that starts servers checks that it
leaves none of these open (the Compiled Build lane, 2026-12-23). It checks in a process of its own
(``in_its_own_process``): the test process has other tests' threads in it, which open and close
descriptors while the servers run (run 52329097817)."""

from __future__ import annotations

import gc
import os
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def open_not_files() -> set[tuple[int, int, int]]:
    """Each such descriptor as (number, device, inode), so one closed and another opened under
    its number are told apart. A regular file, such as a port lease's, is left out: it is held
    for the process. Read once the collector has run: an object in a reference cycle (the
    compiled listener's front, which its protocol class names) closes its descriptors when the
    collector frees it."""
    gc.collect()
    held = set()
    for name in os.listdir("/dev/fd"):
        try:
            found = os.fstat(int(name))
        except OSError:
            # The listing's own descriptor of /dev/fd is in what it lists, and closed by now.
            continue
        if not stat.S_ISREG(found.st_mode):
            held.add((int(name), found.st_dev, found.st_ino))
    return held


def in_its_own_process(check: Callable[..., None], *args: str) -> None:
    """Runs ``check``, a function of a test module, in a new process, and fails as it fails."""
    run = f"import sys; from {check.__module__} import {check.__name__} as c; c(*sys.argv[1:])"
    done = subprocess.run(
        [sys.executable, "-c", run, *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
