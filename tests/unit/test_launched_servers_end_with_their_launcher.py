# Copyright (c) 2026 Kenneth Stott
# Canary: 64438c0b-6cc7-44a7-b269-0241091c881c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A server a test harness launches ends, with its workers, when the launching process dies.

A session killed with SIGKILL runs no teardown. Its ``uvicorn --workers N`` ran on for seven days
against a control plane that was gone, and filled the disk with the traceback of each retry. The
reaper (tests/unit/test_itest_stack_reaps_orphaned_servers.py) runs only when a later session
starts. Here each harness launches a small application from a process that is then killed."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.launched_server import launch_server

_REPO = Path(__file__).resolve().parents[2]
# The watcher's look at its parent, the server's own stop, and a loaded machine.
_ENDS_WITHIN_S = 30

# Names each process that serves it, and its group, in a file beside this one.
_APP = """
import os
from pathlib import Path

async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        await receive()
        Path(__file__).parent.joinpath(f"served-{os.getpid()}").write_text(str(os.getpgrp()))
        await send({"type": "lifespan.startup.complete"})
        await receive()
        await send({"type": "lifespan.shutdown.complete"})
        return
    await send({"type": "http.response.start", "status": 503, "headers": []})
    await send({"type": "http.response.body", "body": b""})
"""

_WORKER_BOOT = """
import sys, time
from tests.integration.worker_boot_harness import WorkerBoot

boot = WorkerBoot(
    2, pg_host="127.0.0.1", pg_port=1, app="served_app:app", data_dir=sys.argv[1],
    database="none", env={"PYTHONPATH": sys.argv[1]},
)
boot.start()
time.sleep(600)
"""

# start() waits for a healthy answer, which the application never gives.
_ISOLATED_SERVER = """
import sys
from types import SimpleNamespace
from tests.integration.isolated_server import IsolatedServer
from tests.pg_control_plane import ControlPlane

nowhere = SimpleNamespace(url=lambda name: f"postgresql+psycopg://127.0.0.1:1/{name}")

IsolatedServer(
    "none", engine="duckdb", app="served_app:app", env={"PYTHONPATH": sys.argv[1]},
    control_plane=ControlPlane(nowhere, "none"),
).start()
"""

# A server that does not stop when it is asked to.
_STUBBORN = """
import sys, time
from tests.launched_server import launch_server

launch_server([sys.executable, "-c", (
    "import os, signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    "open(sys.argv[1] + f'/served-{os.getpid()}', 'w').write(str(os.getpgrp())); time.sleep(600)"
), sys.argv[1]])
time.sleep(600)
"""


def _members(pgid: int) -> list[str]:
    """The running processes of group ``pgid``, as ``ps`` lists them."""
    listed = subprocess.run(
        ["ps", "-axww", "-o", "pgid=,stat=,pid=,ppid=,command="],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    found = []
    for line in listed.splitlines():
        group, state, rest = line.split(None, 2)
        if int(group) == pgid and not state.startswith("Z"):
            found.append(rest)
    return found


def _eventually(condition, within: float) -> bool:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.1)
    return False


@pytest.fixture
def launched(tmp_path):
    """Starts a launching process and waits for its server's processes; (launcher, their group)."""
    (tmp_path / "served_app.py").write_text(_APP)
    launchers: list[subprocess.Popen] = []

    def served() -> list[Path]:
        return [p for p in tmp_path.glob("served-*") if p.read_text()]

    def _launch(script: str, processes: int) -> tuple[subprocess.Popen, int]:
        log = tmp_path / "launcher.log"
        with log.open("w") as out:
            launcher = subprocess.Popen(  # noqa: S603 - a fixed command line
                [sys.executable, "-c", script, str(tmp_path)],
                cwd=_REPO,
                stdout=out,
                stderr=subprocess.STDOUT,
                # Its own group, as a session's is not its server's: a server left in its
                # launcher's group is seen below as one.
                start_new_session=True,
            )
        launchers.append(launcher)
        up = _eventually(lambda: launcher.poll() is not None or len(served()) == processes, 120)
        assert up and launcher.poll() is None, log.read_text()
        (group,) = {int(p.read_text()) for p in served()}
        return launcher, group

    yield _launch
    groups = {int(p.read_text()) for p in served()} | {one.pid for one in launchers}
    for group in groups:
        try:
            os.killpg(group, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # ended already; darwin answers EPERM while an ended member is uncollected
    for one in launchers:
        one.wait(timeout=10)


@pytest.mark.parametrize(
    ("script", "processes"),
    [
        pytest.param(_WORKER_BOOT, 2, id="worker-boot"),
        pytest.param(_ISOLATED_SERVER, 1, id="isolated-server"),
        pytest.param(_STUBBORN, 1, id="stubborn"),
    ],
)
def test_a_server_and_its_workers_end_when_the_launching_process_is_killed(
    launched, script, processes
):
    launcher, group = launched(script, processes)
    time.sleep(2)
    assert launcher.poll() is None
    assert len(_members(group)) >= processes  # it runs for as long as its launcher does

    launcher.kill()
    launcher.wait(timeout=10)

    assert _eventually(lambda: not _members(group), _ENDS_WITHIN_S), _members(group)


def test_a_server_stopped_by_its_launcher_leaves_no_watcher():
    server = launch_server([sys.executable, "-c", "import time; time.sleep(600)"])
    watcher = f"launched_server.py {os.getpid()} {server.pid}"

    def watched() -> bool:
        listed = subprocess.run(
            ["ps", "-axww", "-o", "command="], capture_output=True, text=True, check=True
        )
        return watcher in listed.stdout

    try:
        assert _eventually(watched, 10)
    finally:
        server.kill()
        server.wait(timeout=10)
    assert _eventually(lambda: not watched(), 10)
