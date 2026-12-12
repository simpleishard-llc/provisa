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
and the hand-off to ``powershell.exe`` as recording stand-ins."""

# Requirements: REQ-2269, REQ-294

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPT = Path(__file__).parents[2] / "packaging/windows/first-launch-native.ps1"


def _executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}")
    path.chmod(0o755)


class _Machine:
    """An installed bundle at v9 and a user profile with nothing in it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.home = root / "user/.provisa"
        self.home.parent.mkdir()
        app = root / "app"
        _executable(
            app / "runtime/python.exe",
            f'echo "$*" >> "{root}/python.log"\nexit "$(cat "{root}/stage-exit")"\n',
        )
        (app / "VERSION").write_text("v9")
        self.script = Path(shutil.copy(_SCRIPT, app))
        _executable(root / "bin/powershell.exe", f'echo "$*" >> "{root}/handoff.log"\n')

    def launch(self, *, stage_exit: int) -> subprocess.CompletedProcess[str]:
        (self.root / "stage-exit").write_text(str(stage_exit))
        return subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(self.script)],
            env={
                "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "HOME": str(self.root),
                "USERPROFILE": str(self.home.parent),
                "PROVISA_NONINTERACTIVE": "1",
                "POWERSHELL_TELEMETRY_OPTOUT": "1",
            },
            capture_output=True,
            text=True,
        )

    def _log(self, name: str) -> list[str]:
        log = self.root / name
        return log.read_text().splitlines() if log.exists() else []

    @property
    def stages(self) -> list[str]:
        return [c for c in self._log("python.log") if "provisa.runtime_deps.stage_assets" in c]

    @property
    def starts(self) -> int:
        return len(self._log("handoff.log"))


def test_a_launch_after_a_failed_stage_stages_again(tmp_path):
    machine = _Machine(tmp_path)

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


def test_a_launch_after_a_completed_stage_keeps_the_runtime(tmp_path):
    machine = _Machine(tmp_path)
    for launch in (1, 2):
        done = machine.launch(stage_exit=0)
        assert done.returncode == 0, done.stderr
        assert (len(machine.stages), machine.starts) == (1, launch)
    assert (machine.home / "runtime/.runtime-version").read_text().strip() == "v9"
