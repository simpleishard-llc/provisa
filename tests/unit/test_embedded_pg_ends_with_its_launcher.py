# Copyright (c) 2026 Kenneth Stott
# Canary: 6e120d6f-0637-42ae-a79c-22a9940950e5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An embedded Postgres ends when the process that started it dies, with no later start to reap it.

A session killed with SIGKILL runs no teardown, and its Postgres ran on, holding the machine's
shared memory and semaphores, until a later start stopped it (test_embedded_pg_orphans.py): on a
machine where none came, for good. The smoke check's control plane and source servers had no such
later start at all.

Each launcher here has a home of its own, and so a run root of its own (``embedded_pg.RUN_ROOT``):
no other session's start can reap what it leaves, so what ends its server is the watcher."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from provisa.core.pg_shared_memory import (
    SYSV_SEMAPHORES,
    _listed,
    postmaster_semaphore_sets,
    recorded_segment,
    release_segment,
)
from provisa.core.port_lease import lease_port

_REPO = Path(__file__).resolve().parents[2]
# The watcher's look at its parent, its own imports, the server's stop, and a loaded machine.
_ENDS_WITHIN_S = 60

_EMBEDDED = """
import sys, time
from tests.embedded_pg import start_local_postgres

pg = start_local_postgres(int(sys.argv[1]))
print(pg.data, flush=True)
for line in sys.stdin:
    if line == "restart\\n":
        pg.restart(preload=())
    else:
        pg.stop()
    print("done", flush=True)
"""

_SMOKE = """
import sys, time
from pathlib import Path
from tests.smoke.test_main_is_startable import _embedded_pg

data = Path.home() / "control-pg"
_embedded_pg(data)
print(data, flush=True)
time.sleep(600)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _eventually(condition: Callable[[], bool], within: float = _ENDS_WITHIN_S) -> bool:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.1)
    return False


def _postmaster(data: Path) -> int:
    return int((data / "postmaster.pid").read_text().splitlines()[0])


def _naming(data: Path) -> list[str]:
    """The running processes whose command line names ``data``."""
    listed = subprocess.run(
        ["ps", "-axww", "-o", "stat=,pid=,command="], capture_output=True, text=True, check=True
    ).stdout
    return [line for line in listed.splitlines() if str(data) in line and line[0] != "Z"]


@pytest.fixture
def home() -> Iterator[Path]:
    """A launcher's own home. Short: a unix socket's path is limited to about 100 characters."""
    made = Path(tempfile.mkdtemp(prefix="pvw-", dir="/tmp")).resolve()
    yield made
    shutil.rmtree(made)


@pytest.fixture
def launch(home) -> Iterator[Callable[[str], tuple[subprocess.Popen, Path]]]:
    """Runs a launching process until its server is up; (launcher, the server's data directory)."""
    launchers: list[subprocess.Popen] = []
    servers: list[tuple[Path, int]] = []

    def _launch(script: str) -> tuple[subprocess.Popen, Path]:
        log = home / "launcher.log"
        with log.open("w") as err:
            launcher = subprocess.Popen(  # noqa: S603 - a fixed command line
                [sys.executable, "-c", script, str(lease_port())],
                cwd=_REPO,
                env={**os.environ, "HOME": str(home), "TMPDIR": str(home)},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=err,
                text=True,
            )
        launchers.append(launcher)
        assert launcher.stdout is not None
        data = Path(launcher.stdout.readline().strip())
        assert data.name, log.read_text()
        servers.append((data, _postmaster(data)))
        return launcher, data

    yield _launch
    for one in launchers:
        one.kill()
        one.wait(timeout=10)
    # A server its test found still running is ended here, and leaves nothing behind.
    for data, first in servers:
        pid = _postmaster(data) if (data / "postmaster.pid").exists() else first
        if _naming(data) and _alive(pid):
            os.kill(pid, signal.SIGKILL)
            assert _eventually(lambda pid=pid: not _alive(pid))
        if data.exists():
            release_segment(data)


def _held(data: Path) -> tuple[int, tuple[int, int]]:
    """The running server's postmaster and shared memory segment, its semaphores seen."""
    postmaster, segment = _postmaster(data), recorded_segment(data)
    assert _alive(postmaster)
    assert segment is not None and _listed(*segment)
    # macOS: System V sets. Linux: none (POSIX, in the shared memory).
    assert bool(postmaster_semaphore_sets(postmaster)) is SYSV_SEMAPHORES
    return postmaster, segment


def _ask(launcher: subprocess.Popen, what: str) -> None:
    assert launcher.stdin is not None and launcher.stdout is not None
    launcher.stdin.write(f"{what}\n")
    launcher.stdin.flush()
    assert launcher.stdout.readline() == "done\n"


def test_a_postgres_ends_when_its_launcher_is_killed(launch):
    launcher, data = launch(_EMBEDDED)
    _ask(launcher, "restart")  # the watcher stays with a server its launcher restarts
    postmaster, segment = _held(data)
    time.sleep(2)
    assert _alive(postmaster)  # it runs for as long as its launcher does

    launcher.kill()  # not waited for: a launcher its own parent has not collected is gone too

    assert _eventually(lambda: not data.parent.exists()), _naming(data)
    assert not _alive(postmaster)
    assert not _listed(*segment)
    assert postmaster_semaphore_sets(postmaster) == []


def test_what_a_killed_postmaster_held_is_released_when_its_launcher_is_killed(launch):
    launcher, data = launch(_EMBEDDED)
    postmaster, segment = _held(data)
    os.kill(postmaster, signal.SIGKILL)
    assert _eventually(lambda: not _alive(postmaster))
    assert _listed(*segment)

    launcher.kill()

    assert _eventually(lambda: not data.parent.exists()), _naming(data)
    assert not _listed(*segment)
    assert postmaster_semaphore_sets(postmaster) == []


def test_the_smoke_checks_postgres_ends_when_its_launcher_is_killed(launch):
    launcher, data = launch(_SMOKE)
    postmaster, segment = _held(data)
    time.sleep(2)
    assert _alive(postmaster)

    launcher.kill()

    assert _eventually(lambda: not _naming(data)), _naming(data)
    assert not _alive(postmaster)
    assert not _listed(*segment)
    assert postmaster_semaphore_sets(postmaster) == []
    assert "received fast shutdown request" in (data / "log").read_text()


def test_a_postgres_stopped_by_its_launcher_leaves_no_watcher(launch):
    launcher, data = launch(_EMBEDDED)

    def watchers() -> list[str]:
        return [line for line in _naming(data) if f" {launcher.pid} " in line]

    assert _eventually(lambda: len(watchers()) == 1, 10)
    _ask(launcher, "stop")
    assert _eventually(lambda: not _naming(data), 10), _naming(data)
    assert launcher.poll() is None
