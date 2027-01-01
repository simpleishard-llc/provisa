# Copyright (c) 2026 Kenneth Stott
# Canary: 7d3b8f52-1c64-4a9e-b0d7-92e5f6a83c1b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The start and stop scripts end the servers their own checkout started, and no others (issue 446).

start-ui-install.sh ended every process on the machine whose command line held "uvicorn main:app" or
matched "node.*vite": the servers other worktrees were testing against too.

Each test runs the real scripts from a throwaway checkout, on leased ports and with its own HOME.
What they start there (the backend, vite, docker, the Python steps) is a stand-in, and so is every
other process: nothing here can reach a server the test did not start.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Generator
from contextlib import suppress
from pathlib import Path

import pytest

from provisa.core.port_lease import lease_ports

_REPO = Path(__file__).resolve().parents[2]
_LIBRARY = "scripts/own-processes.sh"
_STOP = "scripts/stop-all-services.sh"
_ORCHESTRATE = "demo/named/perf/bench/orchestrate.sh"
_SCRIPTS = ["start-ui-install.sh", "start-ui.sh", _STOP, _LIBRARY, _ORCHESTRATE]
_LAUNCHERS = {
    "start-ui-install.sh": ["--native"],
    "start-ui.sh": ["--no-observability", "--keep-docker"],
}
_READY = "Press Ctrl+C to stop"

# Answers every GET with 200 on --port. With STANDIN_WORKER it is a parent whose child listens, as
# uvicorn's reloader and npx are. /stop runs the stop script the way lifecycle_router.py does.
_STANDIN = r"""
import http.server, os, subprocess, sys
port = int(sys.argv[sys.argv.index("--port") + 1])
if os.environ.pop("STANDIN_WORKER", None):
    sys.exit(subprocess.Popen([sys.executable, __file__, "worker", "--port", str(port)]).wait())
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/stop":
            subprocess.Popen(
                ["bash", "scripts/stop-all-services.sh"], start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=open("stop.log", "w"), stderr=subprocess.STDOUT,
            )
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")
    def log_message(self, *a):
        pass
http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
"""

_CLIENT = """
import socket, sys, time
s = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
open("connected", "w").close()
time.sleep(600)
"""


def _executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


def _refuse_a_kill_by_command_line() -> None:
    """Such a script, run on a developer's machine, would end servers this test did not start; CI's
    runner has none."""
    if os.environ.get("CI"):
        return
    for name in _SCRIPTS:
        if re.search(r'pkill [^\n]*-f "(uvicorn|node)', (_REPO / name).read_text()):
            pytest.fail(f"{name} ends processes by their command line; not run outside CI")


def _alive(pid: int) -> bool:
    stat = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
    ).stdout.strip()
    return bool(stat) and not stat.startswith("Z")


def _answers(port: int, path: str = "/") -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=2) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _until(done: Callable[[], bool], what: str, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, f"never happened: {what}"
        time.sleep(0.1)


def _listeners(port: int) -> set[int]:
    out = subprocess.run(
        ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return {int(pid) for pid in out.split()}


def _ignore_sigint() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)


class Machine:
    """A throwaway checkout, its two ports, and every process the test starts around it."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.standin = tmp_path / "standin.py"
        self.standin.write_text(_STANDIN)
        self.checkout = tmp_path / "provisa"
        self.api, self.ui, self.spare_1, self.spare_2 = lease_ports(4)
        self.started: list[subprocess.Popen] = []
        self._make_checkout()
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("PROVISA_", "PG_", "NVM_", "GRPC_", "FLIGHT_"))
        } | {
            "HOME": str(tmp_path / "home"),
            "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            "PROVISA_API_PORT": str(self.api),
            "PROVISA_UI_PORT": str(self.ui),
        }

    def _make_checkout(self) -> None:
        for name in _SCRIPTS:
            if (_REPO / name).exists():
                (self.checkout / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(_REPO / name, self.checkout / name)
        shutil.copy(
            _REPO / "scripts/dev-store-credentials.sh",
            self.checkout / "scripts/dev-store-credentials.sh",
        )
        (self.checkout / "provisa-ui").mkdir()
        (self.tmp / "home").mkdir()
        for name in (
            "scripts/ensure-venv-in-step.sh",
            "rust/ensure-local-build.sh",
            "scripts/ensure-notebook.sh",
        ):
            _executable(self.checkout / name, "#!/usr/bin/env bash\nexit 0\n")
        _executable(
            self.checkout / ".venv/bin/python",
            "#!/usr/bin/env bash\n"
            'case "$*" in\n'
            "  *control_plane_pg*) printf 'PG_HOST=/none\\nPG_PORT=1\\nPG_PASSWORD=x\\n"
            "PG_SOURCE_PASSWORD=x\\n' ;;\n"
            f'  *serve_backend.py*) STANDIN_WORKER=1 exec "{sys.executable}" "{self.standin}" "$@" ;;\n'
            "esac\n",
        )
        _executable(
            self.tmp / "bin/npx",
            "#!/usr/bin/env bash\n"
            f'STANDIN_WORKER=1 exec "{sys.executable}" "{self.standin}" node vite'
            ' --port "$PROVISA_UI_PORT"\n',
        )
        _executable(self.tmp / "bin/docker", "#!/usr/bin/env bash\necho healthy\n")

    def popen(self, argv: list[str], cwd: Path, **env: str) -> subprocess.Popen:
        cwd.mkdir(parents=True, exist_ok=True)
        process = subprocess.Popen(
            argv,
            cwd=cwd,
            env={**self.env, **env},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.started.append(process)
        return process

    def server(self, cwd: Path, port: int, *words: str) -> subprocess.Popen:
        """A stand-in server whose command line holds ``words``, listening on ``port``."""
        process = self.popen([sys.executable, str(self.standin), *words, "--port", str(port)], cwd)
        _until(lambda: _answers(port), f"the stand-in on {port} answers")
        return process

    def launch(
        self, launcher: str = "start-ui-install.sh", *, background: bool = False
    ) -> tuple[subprocess.Popen, Path]:
        """``background``: as a script's `&` starts it, with SIGINT ignored, which bash can then
        neither trap nor reset."""
        log = self.tmp / f"launch-{len(self.started)}.log"
        with log.open("wb") as out:
            process = subprocess.Popen(
                ["bash", f"./{launcher}", *_LAUNCHERS[launcher]],
                cwd=self.checkout,
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=out,
                start_new_session=True,
                preexec_fn=_ignore_sigint if background else None,
            )
        self.started.append(process)
        return process, log

    def launch_ready(
        self, launcher: str = "start-ui-install.sh", *, background: bool = False
    ) -> subprocess.Popen:
        process, log = self.launch(launcher, background=background)
        _until(
            lambda: _READY in log.read_text() or process.poll() is not None, "the launch is ready"
        )
        assert process.poll() is None, log.read_text()
        assert _answers(self.api) and _answers(self.ui), log.read_text()
        return process

    def run(self, script: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", "-c", script],
            cwd=cwd or self.tmp,
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )

    def end(self) -> None:
        for process in self.started:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()


@pytest.fixture
def machine(tmp_path: Path) -> Generator[Machine, None, None]:
    _refuse_a_kill_by_command_line()
    machine = Machine(tmp_path.resolve())
    try:
        yield machine
    finally:
        machine.end()


def _others(machine: Machine) -> dict[str, subprocess.Popen]:
    """What else may run on the machine: another checkout's server and vite and launcher, that
    checkout's name beginning with this one's or lying inside it."""
    sibling = machine.tmp / "provisa-2"
    nested = machine.checkout / ".claude" / "worktrees" / "job"
    _executable(sibling / "start-ui-install.sh", "#!/usr/bin/env bash\nsleep 600 & wait\n")
    return {
        "backend": machine.server(sibling, machine.spare_1, "uvicorn", "main:app"),
        "vite": machine.server(nested / "provisa-ui", machine.spare_2, "node", "vite"),
        "launcher": machine.popen(["bash", "./start-ui-install.sh", "--demo"], sibling),
    }


def _assert_running(others: dict[str, subprocess.Popen]) -> None:
    ended = {name: p.returncode for name, p in others.items() if p.poll() is not None}
    assert not ended, f"another checkout's processes were ended: {ended}"


@pytest.mark.parametrize("launcher", _LAUNCHERS)
def test_a_start_leaves_every_other_checkouts_processes_running(machine, launcher):
    others = _others(machine)
    machine.launch_ready(launcher)
    _assert_running(others)


def test_a_start_leaves_this_checkouts_test_server_on_another_port_running(machine):
    test_server = machine.server(machine.checkout, machine.spare_1, "uvicorn", "main:app")
    machine.launch_ready()
    assert test_server.poll() is None


def test_a_second_start_replaces_this_checkouts_first(machine):
    others = _others(machine)
    first = machine.launch_ready()
    before = _listeners(machine.api) | _listeners(machine.ui)
    client = machine.popen(
        [sys.executable, "-c", _CLIENT, str(machine.ui)], machine.tmp / "browser"
    )
    _until((machine.tmp / "browser" / "connected").exists, "the client connects")
    second = machine.launch_ready()
    after = _listeners(machine.api) | _listeners(machine.ui)
    assert first.poll() is not None
    assert second.poll() is None
    assert len(before) == len(after) == 2 and not before & after
    assert client.poll() is None, "a client of the old UI is not one of its processes"
    _assert_running(others)


@pytest.mark.parametrize("launcher", _LAUNCHERS)
def test_a_start_ends_the_servers_a_killed_start_left(machine, launcher):
    first = machine.launch_ready(launcher)
    before = _listeners(machine.api) | _listeners(machine.ui)
    os.kill(first.pid, signal.SIGKILL)
    first.wait()
    assert all(_alive(pid) for pid in before)
    machine.launch_ready(launcher)
    assert not any(_alive(pid) for pid in before)


def test_a_start_ends_this_checkouts_unrecorded_worker_on_its_port(machine):
    # A dead reloader's worker: another command line, no record, the port still bound.
    orphan = machine.server(machine.checkout, machine.api, "worker")
    machine.launch_ready()
    assert orphan.poll() is not None


@pytest.mark.parametrize("held", ["api", "ui"])
@pytest.mark.parametrize("launcher", _LAUNCHERS)
def test_a_port_held_by_something_else_stops_the_start_and_is_named(machine, launcher, held):
    port = getattr(machine, held)
    holder = machine.server(machine.tmp / "provisa-2", port, "uvicorn", "main:app")
    process, log = machine.launch(launcher)
    assert process.wait(timeout=60) == 1, log.read_text()
    said = log.read_text()
    assert f"Port {port} " in said and f"PID {holder.pid}:" in said, said
    assert "Starting Provisa backend" not in said
    assert holder.poll() is None


def test_a_restart_from_the_running_script_ends_only_its_own(machine):
    others = _others(machine)
    launcher = machine.launch_ready()
    for port, signum in ((machine.ui, signal.SIGUSR2), (machine.api, signal.SIGUSR1)):
        before = _listeners(port)
        os.kill(launcher.pid, signum)
        _until(lambda: _listeners(port) - before != set(), "the restarted server listens")
        assert not any(_alive(pid) for pid in before)
    _assert_running(others)


def test_the_stop_script_ends_this_checkouts_servers_alone(machine):
    others = _others(machine)
    machine.launch_ready()
    done = machine.run(f"exec {machine.checkout / _STOP}")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not _listeners(machine.api) and not _listeners(machine.ui)
    _assert_running(others)


def test_the_stop_script_outlives_the_backend_that_launched_it(machine):
    machine.launch_ready()
    assert _answers(machine.api, "/stop")
    # The UI goes last: the script got there only if ending the backend did not end it.
    _until(lambda: not _answers(machine.ui), "the stop script ended the UI", 30)
    assert not _answers(machine.api)


def test_the_stop_script_names_a_port_held_by_something_else(machine):
    holder = machine.server(machine.tmp / "provisa-2", machine.api, "uvicorn", "main:app")
    done = machine.run(f"exec {machine.checkout / _STOP}")
    assert done.returncode == 1
    assert f"PID {holder.pid}:" in done.stderr
    assert holder.poll() is None


@pytest.mark.parametrize("same_start_time", [True, False])
def test_a_record_naming_another_process_ends_nothing(machine, same_start_time):
    """A reused pid (its start time differs), and a .logs copied from another checkout (its start
    time matches, its directory does not)."""
    cwd = machine.tmp / "provisa-2" if same_start_time else machine.checkout
    other = machine.server(cwd, machine.spare_1, "uvicorn", "main:app")
    recorded = "own_record backend %d" % other.pid
    if not same_start_time:
        recorded += (
            '; printf "%d\\nThu Jan  1 00:00:00 1970\\n" >"$OWN_RECORDS/backend.pid"' % other.pid
        )
    done = machine.run(
        f'set -euo pipefail; OWN_CHECKOUT="{machine.checkout}"; . "{machine.checkout / _LIBRARY}"; '
        f'{recorded}; own_end_recorded; ls "$OWN_RECORDS"'
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == ""
    assert other.poll() is None


def test_a_start_does_not_restart_another_checkouts_backend(machine):
    """Every checkout's launcher restarts its backend when ~/.provisa-server-version changes."""
    version = machine.tmp / "home" / ".provisa-server-version"
    version.touch()
    os.utime(version, (1_000_000, 1_000_000))
    launcher = machine.launch_ready()
    # The watcher starts after the file is seen to: a restart it asks for shows it ran.
    before = _listeners(machine.api)
    time.sleep(1)
    assert version.stat().st_mtime == 1_000_000
    version.touch()
    _until(lambda: _listeners(machine.api) - before != set(), "the touched file restarts it")
    assert launcher.poll() is None


def test_a_restart_after_the_servers_were_stopped_ends_no_process_that_took_their_pid(machine):
    """The stop script ends the servers and their records and leaves the launcher: a restart it is
    then asked for finds no record, so it signals nothing, and starts a new backend."""
    launcher = machine.launch_ready()
    assert machine.run(f"exec {machine.checkout / _STOP}").returncode == 0
    os.kill(launcher.pid, signal.SIGUSR1)
    _until(lambda: _answers(machine.api), "the backend is started again")
    text = (_REPO / "start-ui-install.sh").read_text()
    assert not re.search(r'own_end_tree "\$(BACKEND|UI)_PID"', text)


def test_ending_one_recorded_server_leaves_the_others(machine):
    machine.launch_ready()
    done = machine.run(
        f'set -euo pipefail; OWN_CHECKOUT="{machine.checkout}"; . "{machine.checkout / _LIBRARY}"; '
        'own_end_recorded backend; ls "$OWN_RECORDS"'
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["ui.pid"]
    _until(lambda: not _answers(machine.api), "the backend ended", 10)
    assert _answers(machine.ui)


def _kill_stale_instance(machine: Machine) -> str:
    text = (_REPO / _ORCHESTRATE).read_text()
    begin = text.index("kill_stale_instance() {\n")
    body = text[begin : text.index("\n}\n", begin) + 3]
    library = machine.checkout / _LIBRARY
    return (
        f'set -euo pipefail\nOWN_CHECKOUT="{machine.checkout}"\n[ ! -f "{library}" ] || . "{library}"\n'
        f"API_PORT={machine.api}\n{body}kill_stale_instance\n"
    )


def test_the_benchmark_sweep_ends_this_checkouts_instance_alone(machine):
    others = _others(machine)
    launcher = machine.launch_ready(background=True)
    done = machine.run(_kill_stale_instance(machine))
    assert done.returncode == 0, done.stdout + done.stderr
    assert launcher.wait(timeout=10) == 0, "its own cleanup ran"
    assert not _listeners(machine.api)
    _assert_running(others)


def test_the_benchmark_sweep_stops_at_a_port_held_by_something_else(machine):
    holder = machine.server(machine.tmp / "provisa-2", machine.api, "uvicorn", "main:app")
    done = machine.run(_kill_stale_instance(machine))
    assert done.returncode == 1, done.stdout + done.stderr
    assert f"PID {holder.pid}:" in done.stderr
    assert holder.poll() is None


@pytest.mark.parametrize("name", _SCRIPTS)
def test_no_script_ends_a_server_by_its_command_line_or_whoever_holds_its_port(name):
    text = (_REPO / name).read_text()
    assert not re.search(r'(pkill|pgrep)[^\n]*"(uvicorn|node)', text)
    assert not re.search(r"\|\s*xargs[^\n]*\bkill\b", text)
