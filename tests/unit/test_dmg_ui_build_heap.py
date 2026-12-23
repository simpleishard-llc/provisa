# Copyright (c) 2026 Kenneth Stott
# Canary: b81efdd1-fd95-44d0-a3e0-4c4f15989552
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The macOS DMG's UI build gives Node an old-space heap above V8's default on the macOS runner.

The macos-15 arm64 runner has 7 GB of memory, so V8 sizes the default old space at about 2 GB;
the Ubuntu runners (16 GB) get about 4 GB. 518's `tsc -b` outgrew 2 GB and both the Core and the
Container DMG builds died with "JavaScript heap out of memory" (dry run 50060501874, attempt 2).
`build_ui` in build-dmg.sh is run here against a fake npm that records the NODE_OPTIONS each
call sees.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "packaging/macos/build-dmg.sh"
# The macos-15 arm64 runner's memory, less room for the OS and the rest of the job.
_RUNNER_CEILING_MB = 6144
_V8_DEFAULT_ON_RUNNER_MB = 2048


def _build_ui_source() -> str:
    text = _SCRIPT.read_text()
    match = re.search(r"^build_ui\(\) \{\n.*?^\}\n", text, re.S | re.M)
    assert match, "build_ui() not found in packaging/macos/build-dmg.sh"
    return match.group(0)


def _run_build_ui(tmp_path: Path) -> list[tuple[str, str]]:
    repo = tmp_path / "repo"
    (repo / "provisa-ui").mkdir(parents=True)
    (repo / "scripts").mkdir()
    (repo / "scripts/provisa").write_text("#!/bin/sh\n")
    script_dir = tmp_path / "macos"
    venv_bin = script_dir / ".build-venv/bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "pip").write_text("#!/bin/sh\nexit 0\n")
    (venv_bin / "pip").chmod(0o755)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    calls = tmp_path / "npm-calls"
    (fake_bin / "npm").write_text(
        f'#!/bin/sh\nprintf "%s\\t%s\\n" "$*" "$NODE_OPTIONS" >> {calls}\n'
    )
    (fake_bin / "npm").chmod(0o755)
    harness = (
        "set -euo pipefail\n"
        "info() { :; }\nok() { :; }\n"
        f"REPO_ROOT={repo}\nSCRIPT_DIR={script_dir}\nAPP_BUNDLE={tmp_path / 'Provisa.app'}\n"
        f"{_build_ui_source()}\n"
        "build_ui\n"
    )
    result = subprocess.run(
        ["bash", "-c", harness],
        capture_output=True,
        text=True,
        env={"PATH": f"{fake_bin}:/usr/bin:/bin", "HOME": str(tmp_path)},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return [tuple(line.split("\t", 1)) for line in calls.read_text().splitlines()]  # type: ignore[misc]


def test_ui_build_runs_with_old_space_above_the_runner_default(tmp_path: Path) -> None:
    calls = _run_build_ui(tmp_path)
    builds = [opts for args, opts in calls if args == "run build"]
    assert len(builds) == 1, calls
    sizes = re.findall(r"--max-old-space-size=(\d+)", builds[0])
    assert sizes, f"npm run build ran with NODE_OPTIONS={builds[0]!r}"
    size = int(sizes[-1])
    assert _V8_DEFAULT_ON_RUNNER_MB < size <= _RUNNER_CEILING_MB, size


def _build_ui_with_prebuilt(tmp_path: Path, *, dist: bool) -> tuple[int, str, bool]:
    """build_ui with PROVISA_SKIP_UI_BUILD=1: its exit code, its error text, and whether npm ran."""
    repo = tmp_path / "repo"
    (repo / "provisa-ui").mkdir(parents=True)
    if dist:
        (repo / "provisa-ui/dist").mkdir()
        (repo / "provisa-ui/dist/index.html").write_text("<html></html>")
    (repo / "scripts").mkdir()
    (repo / "scripts/provisa").write_text("#!/bin/sh\n")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    ran = tmp_path / "npm-ran"
    (fake_bin / "npm").write_text(f"#!/bin/sh\ntouch {ran}\n")
    (fake_bin / "npm").chmod(0o755)
    harness = (
        "set -euo pipefail\n"
        'info() { :; }\nok() { :; }\nerr() { echo "$*" >&2; }\n'
        f"REPO_ROOT={repo}\nSCRIPT_DIR={tmp_path}\nAPP_BUNDLE={tmp_path / 'Provisa.app'}\n"
        f"{_build_ui_source()}\n"
        "build_ui\n"
    )
    result = subprocess.run(
        ["bash", "-c", harness],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{fake_bin}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "PROVISA_SKIP_UI_BUILD": "1",
        },
        check=False,
    )
    return result.returncode, result.stderr, ran.exists()


def test_the_mac_installers_take_the_ui_the_release_built(tmp_path: Path) -> None:
    assert _build_ui_with_prebuilt(tmp_path, dist=True) == (0, "", False)


def test_a_prebuilt_ui_that_is_not_there_is_refused(tmp_path: Path) -> None:
    code, said, npm_ran = _build_ui_with_prebuilt(tmp_path, dist=False)
    assert code == 1 and not npm_ran
    assert "provisa-ui/dist holds no built UI" in said


def test_the_core_and_container_jobs_download_the_built_ui() -> None:
    text = (Path(__file__).resolve().parents[2] / ".github/workflows/release-macos.yml").read_text()
    jobs = yaml.safe_load(text)["jobs"]
    for name in ("build-macos-core", "build-macos-container"):
        steps = jobs[name]["steps"]
        [at] = [i for i, s in enumerate(steps) if "build-dmg.sh stage" in str(s.get("run"))]
        assert steps[at]["env"]["PROVISA_SKIP_UI_BUILD"] == "1", name
        taken = [
            s["with"]["path"]
            for s in steps[:at]
            if (s.get("with") or {}).get("name") == "provisa-ui-dist"
        ]
        assert taken == ["provisa-ui/dist/"], name
