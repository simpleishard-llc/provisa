# Copyright (c) 2026 Kenneth Stott
# Canary: be21e7ce-983a-43d4-a116-1ceb32e6bb3b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""deploy-cloud.sh holds the machine-wide local slot (heavy.sh) only while it builds.

The local build steps (build_ui, build_api, build_deps, build_cfg) each take the slot around their
build commands and give it back; the pushes, the restart and the remote verification run outside
it. A patch run whole under an outer heavy.sh held the slot for 80+ minutes on 2026-11-30 while
verify_sandbox_demos walked every published demo remotely, and every worker's commits and tests
waited on it.

`verify-demos` runs that walk alone against the cloud as it is: no build, no push, no restart.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"

_BUILDS = ("build_ui", "build_api", "build_deps", "build_cfg")


def _source() -> str:
    return _LIB.read_text() + _SCRIPT.read_text()


def _function(name: str) -> str:
    text = _source()
    start = text.index(f"{name}() {{")
    return text[start : text.index("\n}\n", start) + 3]


def _functions() -> list[str]:
    return re.findall(r"^([a-z_][a-z0-9_]*)\(\) \{", _source(), re.M)


def _dispatch() -> str:
    """The script's two target dispatches (the wake and hold, then the arms), as written."""
    text = _SCRIPT.read_text()
    return text[text.index("# Before any arm's first ssh") :]


def _run_arm(
    tmp_path: Path, target: str, *, verify_rc: int = 0
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run ``target``'s arm with every script function replaced by a stub that records its name."""
    log = tmp_path / "calls"
    log.touch()
    stubs = [
        f'{name}() {{ echo "{name}" >> "$LOG"; }}'
        for name in _functions()
        if name not in {"sandbox_on_own_vm", "verify_sandbox_demos"}
    ]
    script = "\n".join(
        [
            "set -euo pipefail",
            f"TARGET={target}",
            "NODE=coordinator SANDBOX_NODE=sandbox",
            *stubs,
            "sandbox_on_own_vm() { return 0; }",
            f'verify_sandbox_demos() {{ echo verify_sandbox_demos >> "$LOG"; return {verify_rc}; }}',
            _dispatch(),
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LOG": str(log)},
    )
    return done, log.read_text().split()


def test_verify_demos_is_an_accepted_target():
    text = _SCRIPT.read_text()
    accepted = re.search(r'case "\$TARGET" in\n  ([^)]*)\) ;;', text)
    assert accepted is not None
    assert "verify-demos" in accepted.group(1).split("|")


def test_verify_demos_runs_only_the_walk_inside_the_wake_and_hold(tmp_path):
    done, calls = _run_arm(tmp_path, "verify-demos")
    assert done.returncode == 0, done.stderr
    assert calls == ["wake_and_hold", "verify_sandbox_demos"]
    assert "deployed" not in done.stdout  # nothing was deployed


def test_verify_demos_fails_when_the_walk_fails(tmp_path):
    # demo_walk names each failed demo and exits 1; the target exits non-zero with it.
    done, calls = _run_arm(tmp_path, "verify-demos", verify_rc=1)
    assert done.returncode != 0
    assert calls == ["wake_and_hold", "verify_sandbox_demos"]


def test_patch_still_builds_first_then_pushes_restarts_verifies_and_deploys_the_sandbox(tmp_path):
    done, calls = _run_arm(tmp_path, "patch")
    assert done.returncode == 0, done.stderr
    assert calls[0] == "wake_and_hold"
    assert calls[-1] == "deploy_sandbox_vm"
    for build in _BUILDS:
        assert calls.index(build) < calls.index("push_overlay")
    assert calls.index("push_deps") < calls.index("restart") < calls.index("verify")


def test_only_the_build_functions_take_the_slot():
    """No push, restart or verify step (deploy_sandbox_vm and its walk included) takes heavy.sh."""
    takers = {name for name in set(_functions()) if "in_slot " in _function(name)}
    assert takers == set(_BUILDS)
    # heavy.sh is reached through in_slot alone (comments aside).
    code = [line for line in _source().splitlines() if not line.lstrip().startswith("#")]
    assert sum(line.count("heavy.sh") for line in code) == _function("in_slot").count("heavy.sh")


# A tool as the build steps see it: it records its name and whether it ran inside the slot.
_TOOL = '#!/bin/bash\necho "$(basename "$0") slot=${IN_SLOT:-0}" >> "$LOG"\n'

_FAKES = {
    "npm": _TOOL,
    "tar": _TOOL,
    "node": _TOOL + 'echo "v$(cat "$REPO/.nvmrc")"\n',
    # docker build --output type=local,dest=<dir>: the provisa wheel for <dir>'s architecture.
    "docker": _TOOL + 'for a in "$@"; do case "$a" in type=local,dest=*) d="${a#type=local,dest=}";'
    ' mkdir -p "$d"; touch "$d/provisa-0-manylinux_2_28_$(basename "$d").whl" ;; esac; done\n',
    # unzip -q -o <wheel> <pattern> -d <dir>: the encoders module under <dir>/provisa.
    "unzip": _TOOL + 'mkdir -p "$6/provisa"; touch "$6/provisa/_encoders.so"\n',
}


# The steps a build calls that take no slot and are proven on their own: build_api's demo pins
# (stamp_demo_pins) and its tarball (pack_api), tests/unit/test_demo_bundle_pins.py.
_UNSLOTTED_STEPS = {"build_api": ["stamp_demo_pins() { :; }", "pack_api() { :; }"]}


def _build(tmp_path: Path, name: str) -> list[str]:
    repo = tmp_path / "repo"
    (repo / "provisa-ui").mkdir(parents=True)
    (repo / ".nvmrc").write_text("22.0.0\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool, body in _FAKES.items():
        (bin_dir / tool).write_text(body)
    venv_bin = repo / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "python").write_text(_TOOL + "echo deps-fingerprint\n")
    heavy = tmp_path / "home" / ".provisa-agent" / "heavy.sh"
    heavy.parent.mkdir(parents=True)
    heavy.write_text('#!/bin/bash\necho "slot $(basename "$1")" >> "$LOG"\nIN_SLOT=1 "$@"\n')
    for exe in [*bin_dir.iterdir(), venv_bin / "python", heavy]:
        exe.chmod(0o755)
    stage = tmp_path / "stage"
    stage.mkdir()
    log = tmp_path / "log"
    log.touch()
    script = "\n".join(
        [
            "set -euo pipefail",
            f'REPO="{repo}" STAGE="{stage}" SITE=https://cloud.example.test',
            "CONFIG_FILES=provisa-install.yaml DEMO_DATA=demo/files/pet_store.sqlite",
            _function("org_base_domain"),
            _function("in_slot"),
            *_UNSLOTTED_STEPS.get(name, []),
            _function(name),
            name,
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path / "home"),
            "NVM_DIR": str(tmp_path / "no-nvm"),
            "LOG": str(log),
            "REPO": str(repo),
        },
    )
    assert done.returncode == 0, done.stderr
    return log.read_text().splitlines()


@pytest.mark.parametrize(
    ("name", "tool"),
    [("build_ui", "npm"), ("build_api", "docker"), ("build_deps", "python"), ("build_cfg", "tar")],
)
def test_each_build_runs_its_build_command_inside_the_slot(tmp_path, name, tool):
    lines = _build(tmp_path, name)
    assert f"slot {tool}" in lines
    runs = [line for line in lines if line.startswith(f"{tool} ")]
    assert runs and all(line == f"{tool} slot=1" for line in runs), lines


def test_build_api_takes_the_slot_once_per_architecture(tmp_path):
    lines = _build(tmp_path, "build_api")
    assert lines.count("slot docker") == 2


def test_the_slot_is_given_back_after_each_build_command(tmp_path):
    # The UI bundle is packed after npm returns: the slot is not held past the build command.
    lines = _build(tmp_path, "build_ui")
    assert lines[-1] == "tar slot=0"


def test_a_missing_slot_refuses_the_build_by_name(tmp_path):
    script = "\n".join(["set -euo pipefail", _function("in_slot"), "in_slot true"])
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
    )
    assert done.returncode != 0
    assert f"{tmp_path}/.provisa-agent/heavy.sh" in done.stderr


def test_the_walk_runs_outside_the_slot(tmp_path):
    lines_log = tmp_path / "log"
    lines_log.touch()
    repo = tmp_path / "repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    python = repo / ".venv" / "bin" / "python"
    python.write_text(_TOOL)
    python.chmod(0o755)
    script = "\n".join(
        [
            "set -euo pipefail",
            f'REPO="{repo}" SITE=https://cloud.example.test',
            _function("verify_sandbox_demos"),
            "verify_sandbox_demos",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LOG": str(lines_log), "IN_SLOT": ""},
    )
    assert done.returncode == 0, done.stderr
    assert lines_log.read_text().splitlines() == ["python slot=0"]
