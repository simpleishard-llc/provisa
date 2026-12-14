# Copyright (c) 2026 Kenneth Stott
# Canary: ee1ad601-de2a-4af4-967f-52d0bfa4ff0f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Windows first launch whose stage command failed stages again at the next launch.

packaging/windows/first-launch-native.ps1 keeps a runtime whose ``.runtime-version`` names the
installed bundle. The stamp is written only once the DuckDB extensions and connector bundles have
staged, so a refused download is retried at the next launch rather than taken as done. The real
script runs here under PowerShell (``pwsh``, on GitHub's runners), with the bundled ``python.exe``
and the hand-off to ``powershell.exe`` as recording stand-ins.

The embedded control plane is dropped only when another version laid it out, which is read from the
stamp beside it (``native/control-pg.version``), not from the runtime's. ``provisa start`` writes
that stamp, from a process of its own, once the API answers; the tests run the real provisa-native.ps1 for it, with the API a
small HTTP server and the plane's database a file."""

# Requirements: REQ-2269, REQ-294

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_WINDOWS = Path(__file__).parents[2] / "packaging/windows"

# What the bundled python.exe does for the scripts: each call is logged, the stage command and the
# control plane's reset exit as the test says, the control plane's database is the file
# control-pg/provisa.db, and the two uvicorn servers answer 200 to everything. An API told not to
# boot exits instead.
_PYTHON = """\
echo "$*" >> "{root}/python.log"
case "$*" in
  *stage_assets*) exit "$(cat "{root}/stage-exit")" ;;
  *"control_plane_pg reset"*)
    [ "$(cat "{root}/reset-exit")" = 0 ] || exit 1
    rm -f "$4/provisa.db" ;;
  *"control_plane_pg start"*)
    mkdir -p "$4"
    touch "$4/provisa.db"
    printf 'PG_HOST=127.0.0.1\\nPG_PORT=5432\\nPG_PASSWORD=x\\n' ;;
  *provisa.api.app*) [ -e "{root}/api-refuses" ] && exit 1; exec "{python}" "{root}/serve.py" {api} ;;
  *provisa.ui_server*) exec "{python}" "{root}/serve.py" {ui} ;;
esac
"""

_SERVE = """\
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer


class Ok(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass  # off Windows, PowerShell carries a child's output itself: once it exits, a write fails


HTTPServer(("127.0.0.1", int(sys.argv[1])), Ok).serve_forever()
"""

# provisa-native.ps1 as a person runs it, but for -WindowStyle, which Start-Process takes only on
# Windows.
_CLI = """\
param($Script, $Command)
function Start-Process {
  param($FilePath, $ArgumentList, $WorkingDirectory, $WindowStyle, [switch]$PassThru,
        $RedirectStandardOutput, $RedirectStandardError)
  $null = $PSBoundParameters.Remove('WindowStyle')
  Microsoft.PowerShell.Management\\Start-Process @PSBoundParameters
}
& $Script $Command
"""

# powershell.exe is the hand-off to the start, logged and not run, except for the recorder that
# provisa-native.ps1 starts: that one runs, and its end is logged.
_POWERSHELL = """\
case "$*" in
  *record-layout*)
    echo "$*" >> "{root}/recorder.log"
    pwsh -NoProfile -NonInteractive "$@"
    echo "$?" >> "{root}/recorded.log" ;;
  *) echo "$*" >> "{root}/handoff.log" ;;
esac
"""


def _free_ports() -> tuple[int, int]:
    with socket.socket() as a, socket.socket() as b:
        a.bind(("127.0.0.1", 0))
        b.bind(("127.0.0.1", 0))
        return a.getsockname()[1], b.getsockname()[1]


def _executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}")
    path.chmod(0o755)


class _Machine:
    """An installed bundle at v9 and a user profile holding only a config: its ports are this
    test's own, where a start with no config takes 3000 and 8000, and it opens no browser."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.home = root / "user/.provisa"
        self.home.mkdir(parents=True)
        self.app = root / "app"
        self.api_port, self.ui_port = _free_ports()
        (self.home / "config.yaml").write_text(
            f"api_port: {self.api_port}\nui_port: {self.ui_port}\nauto_open_browser: false\n"
        )
        (root / "serve.py").write_text(_SERVE)
        (root / "cli.ps1").write_text(_CLI)
        (root / "reset-exit").write_text("0")
        _executable(
            self.app / "runtime/python.exe",
            _PYTHON.format(root=root, python=sys.executable, api=self.api_port, ui=self.ui_port),
        )
        self.install("v9")
        self.script = Path(shutil.copy(_WINDOWS / "first-launch-native.ps1", self.app))
        self.native = Path(shutil.copy(_WINDOWS / "provisa-native.ps1", self.app))
        _executable(root / "bin/powershell.exe", _POWERSHELL.format(root=root))

    def install(self, version: str) -> None:
        """The installer lays this version's bundle over the one there."""
        (self.app / "VERSION").write_text(version)

    def _pwsh(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        # Output goes to files: the servers a start leaves running would hold a pipe open.
        out, err = self.root / "pwsh.out", self.root / "pwsh.err"
        with out.open("w") as o, err.open("w") as e:
            done = subprocess.run(
                ["pwsh", "-NoProfile", "-NonInteractive", "-File", *args],
                env={
                    "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
                    "HOME": str(self.root),
                    "USERPROFILE": str(self.home.parent),
                    "PROVISA_NONINTERACTIVE": "1",
                    "POWERSHELL_TELEMETRY_OPTOUT": "1",
                    **env,
                },
                stdout=o,
                stderr=e,
            )
        return subprocess.CompletedProcess(
            done.args, done.returncode, out.read_text(), err.read_text()
        )

    def launch(self, *, stage_exit: int) -> subprocess.CompletedProcess[str]:
        (self.root / "stage-exit").write_text(str(stage_exit))
        return self._pwsh(str(self.script))

    def cli(self, command: str, **env: str) -> None:
        done = self._pwsh(str(self.root / "cli.ps1"), str(self.native), command, **env)
        assert done.returncode == 0, done.stdout + done.stderr

    def start(self, **env: str) -> None:
        """``provisa start``, and its recorder run to its end."""
        ended = len(self._log("recorded.log"))
        self.cli("start", **env)
        deadline = time.monotonic() + 60
        while len(self._log("recorded.log")) == ended:
            assert time.monotonic() < deadline, "the start left no recorder that ended"
            time.sleep(0.1)
        assert self._log("recorded.log")[-1] == "0"

    @property
    def plane(self) -> Path:
        """The control plane's database: what a person registers is written into it."""
        return self.home / "native/control-pg/provisa.db"

    @property
    def laid_out_by(self) -> str | None:
        stamp = self.home / "native/control-pg.version"
        return stamp.read_text().strip() if stamp.exists() else None

    @property
    def resets(self) -> int:
        return sum("control_plane_pg reset" in c for c in self._log("python.log"))

    def _log(self, name: str) -> list[str]:
        log = self.root / name
        return log.read_text().splitlines() if log.exists() else []

    @property
    def stages(self) -> list[str]:
        return [c for c in self._log("python.log") if "provisa.runtime_deps.stage_assets" in c]

    @property
    def recorders(self) -> int:
        return len(self._log("recorder.log"))

    @property
    def starts(self) -> int:
        return len(self._log("handoff.log"))


@pytest.fixture
def machine(tmp_path) -> Iterator[_Machine]:
    machine = _Machine(tmp_path)
    yield machine
    if (machine.home / ".native.pid").exists():
        machine.cli("stop")


def test_a_launch_after_a_failed_stage_stages_again(machine):
    refused = machine.launch(stage_exit=1)
    assert refused.returncode == 1, refused.stderr
    assert "did not stage" in refused.stdout
    assert (len(machine.stages), machine.starts) == (1, 0)

    # Still refused: staged again, and still not started with nothing staged.
    again = machine.launch(stage_exit=1)
    assert (again.returncode, len(machine.stages), machine.starts) == (1, 2, 0), again.stdout

    served = machine.launch(stage_exit=0)
    assert served.returncode == 0, served.stderr
    assert machine.stages == [f"-I -m provisa.runtime_deps.stage_assets {machine.home}"] * 3
    assert machine.starts == 1


def test_a_launch_after_a_completed_stage_keeps_the_runtime(machine):
    for launch in (1, 2):
        done = machine.launch(stage_exit=0)
        assert done.returncode == 0, done.stderr
        assert (len(machine.stages), machine.starts) == (1, launch)
    assert (machine.home / "runtime/.runtime-version").read_text().strip() == "v9"


def test_a_launch_after_a_failed_stage_keeps_what_was_registered(machine):
    assert machine.launch(stage_exit=1).returncode == 1
    machine.start()
    machine.plane.write_text("a registered source")

    # Staged again, refused and then served, over a control plane this same version laid out.
    for stage_exit in (1, 0):
        assert machine.launch(stage_exit=stage_exit).returncode == stage_exit
        assert machine.plane.exists(), "the launch reset the control plane"
        assert machine.plane.read_text() == "a registered source"
    assert (len(machine.stages), machine.resets, machine.laid_out_by) == (3, 0, "v9")


def test_an_upgrade_resets_the_control_plane_once(machine):
    machine.launch(stage_exit=0)
    machine.start()
    machine.plane.write_text("laid out by v9")

    machine.install("v10")
    assert machine.launch(stage_exit=1).returncode == 1
    assert (machine.plane.exists(), machine.laid_out_by, machine.resets) == (False, None, 1)

    machine.start()
    machine.plane.write_text("registered on v10")
    assert machine.launch(stage_exit=0).returncode == 0
    assert machine.plane.read_text() == "registered on v10"
    assert (machine.laid_out_by, machine.resets) == ("v10", 1)


def test_the_stamp_names_the_runtime_that_ran_not_the_bundle_installed(machine):
    """v10 is installed and Provisa started from the command line before its first launch: v9's
    runtime serves, so the control plane is v9's and the launch resets it."""
    machine.launch(stage_exit=0)
    machine.install("v10")
    machine.start()
    assert machine.laid_out_by == "v9"
    assert machine.launch(stage_exit=0).returncode == 0
    assert (machine.plane.exists(), machine.resets) == (False, 1)


def test_a_control_plane_whose_layout_did_not_complete_is_not_stamped(machine):
    machine.launch(stage_exit=1)
    (machine.root / "api-refuses").touch()
    machine.start()
    assert (machine.plane.exists(), machine.laid_out_by) == (True, None)
    assert machine.launch(stage_exit=0).returncode == 0
    assert (machine.plane.exists(), machine.resets) == (False, 1)


def test_a_reset_that_failed_is_done_at_the_next_launch(machine):
    """The old version's control plane is still there: a start in between does not stamp it as the
    new version's."""
    machine.launch(stage_exit=0)
    machine.start()
    machine.install("v10")
    (machine.root / "reset-exit").write_text("1")
    refused = machine.launch(stage_exit=0)
    assert refused.returncode == 1
    assert "Could not reset the control plane" in refused.stdout
    machine.cli("start")
    assert (machine.recorders, machine.laid_out_by) == (1, "v9")

    (machine.root / "reset-exit").write_text("0")
    assert machine.launch(stage_exit=0).returncode == 0
    assert not machine.plane.exists()


def test_a_start_on_a_named_control_plane_records_nothing(machine):
    """The embedded control plane is not the one that start lays out."""
    machine.launch(stage_exit=0)
    url = "postgresql+psycopg://provisa:x@db/provisa"
    machine.cli("start", PLATFORM_DATABASE_URL=url, TENANT_DATABASE_URL=url)
    assert (machine.recorders, machine.laid_out_by) == (0, None)
