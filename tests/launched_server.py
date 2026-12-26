# Copyright (c) 2026 Kenneth Stott
# Canary: 43771c88-67f1-4633-a473-a119c490ac66
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The one way a test starts a server process: it ends when the process that started it does.

A session killed with SIGKILL runs no teardown, and no process on macOS is told its parent died. A
server so left ran for seven days, its workers retrying a control plane that was gone and logging
each failure. :func:`launch_server` starts the server in a process group of its own and, beside it, a
watcher (this file, run as a script) that ends the group once the launching process is gone. The
watcher ends by itself when the group does, so a launcher stops its server as it always did."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from typing import Any

_LOOK_S = 0.5
# How long the server has to stop on its own once its launcher is gone, before its group is killed;
# and how long the killing goes on, where nothing collects the ended (a container's first process).
_STOP_S = 10

# Kept so that a watcher still running is not reported as an abandoned process.
_watchers: list[subprocess.Popen] = []


def launch_server(argv: list[str], **popen: Any) -> subprocess.Popen:
    """``subprocess.Popen(argv, **popen)`` for a server: its pid is its process group's, and the
    group ends within seconds of this process's end, however that comes."""
    server = subprocess.Popen(argv, **popen, start_new_session=True)  # noqa: S603 - a test's own
    _watchers[:] = [one for one in _watchers if one.poll() is None]
    _watchers.append(
        subprocess.Popen(  # noqa: S603 - this file
            [sys.executable, "-I", "-S", __file__, str(os.getpid()), str(server.pid)],
            # Of its own: a signal to the launcher's group, or a reader of its output waiting for
            # every writer to end, does not concern it.
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    )
    return server


def _signalled(group: int, signum: int) -> bool:
    """Send ``signum`` to ``group``; whether it still has a member."""
    try:
        os.killpg(group, signum)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # darwin's answer while every member has ended and one is yet to be collected
    return True


def _watch(launcher: int, group: int) -> None:
    # Adopted by another process: the launcher is gone. Compared with the pid it gave, so one that
    # ended before this line ran is seen too.
    while os.getppid() == launcher:
        if not _signalled(group, 0):
            return
        time.sleep(_LOOK_S)
    # Asked to stop first, so that a server ends what it started in groups of their own.
    _signalled(group, signal.SIGTERM)
    asked = time.monotonic()
    while (waited := time.monotonic() - asked) < 2 * _STOP_S:
        # Killed at each look: a worker the supervisor was starting joins the group late.
        if not _signalled(group, 0 if waited < _STOP_S else signal.SIGKILL):
            return
        time.sleep(_LOOK_S)


if __name__ == "__main__":
    _watch(int(sys.argv[1]), int(sys.argv[2]))
