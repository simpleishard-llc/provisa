# Copyright (c) 2026 Kenneth Stott
# Canary: 9b772147-e59c-4935-9dc8-10e3bfccaf31
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A cloud patch keeps the sandbox tier's demo templates, visitors' sandboxes and their processes
(REQ-2006).

Every `deploy-cloud.sh patch` (lead/cloud-patch-main.sh, after each landing on main) reset the
sandbox tier's orgs and restarted it: every demo template rebuilt from cold and no visitor could
open a demo for 30 minutes and more. Now only `sandbox-reset` resets the tier. A patch that leaves
what the tier runs as it was (sandbox_tier_digest: its mounted tree, environment and compose)
restarts nothing there; one that changes it restarts the tier once, and the restarted tier serves
each template recorded under the same demo version, release and table shape as built, rebuilding
only the others (demo_templates._queue_template)."""

# Requirements: REQ-2006

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"


def _source() -> str:
    return _LIB.read_text() + _SCRIPT.read_text()


def _function(name: str) -> str:
    found = re.search(
        rf"^{name}\(\) \{{\n.*?^\}}\n|^{name}\(\) \{{ [^\n]*\}}$", _source(), re.S | re.M
    )
    assert found is not None, f"no {name}"
    return found.group(0)


def _functions() -> list[str]:
    return re.findall(r"^([a-z_][a-z0-9_]*)\(\) \{", _source(), re.M)


def _deploy_sandbox_vm(
    tmp_path: Path, target: str, *, changed: bool, recreate: str = ""
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """deploy_sandbox_vm run as ``target``, every other step recorded by name; ``changed``: whether
    the pushes change what the tier runs (its digest after them differs from the one before);
    ``recreate``: a step that asks for a recreate."""
    stage = tmp_path / "stage"
    stage.mkdir()
    if target != "sandbox-reset":
        (stage / "api.tgz").write_text("tgz")
        (stage / "cfg.tgz").write_text("tgz")
    log = tmp_path / "calls"
    log.touch()
    stubs = [
        f'{name}() {{ echo "{name}" >> "$LOG"; }}'
        for name in _functions()
        if name not in ("deploy_sandbox_vm", "sandbox_tier_digest")
    ]
    digest = (
        'sandbox_tier_digest() { echo sandbox_tier_digest >> "$LOG"; wc -l < "$LOG"; }'
        if changed
        else 'sandbox_tier_digest() { echo sandbox_tier_digest >> "$LOG"; echo same; }'
    )
    lines = [
        "set -euo pipefail",
        f"STAGE={stage} TARGET={target} RECREATE=",
        "NODE=coordinator SANDBOX_NODE=sandbox-vm OVERLAY_DIR=/o OVERLAY_NEXT=/o.next HF_CACHE_DIR=/h",
        "RUNTIME_DEPS_DIR=/r ENV_FILE=/e",
        *stubs,
        digest,
        "sandbox_on_own_vm() { return 0; }",
        "sandbox_vm_ip() { echo 10.0.0.2; }",
        'ssh_node() { case "$1" in *State.Status*) echo running ;; *Config.Image*) echo img ;;'
        " *) : ;; esac; }",
    ]
    if recreate:
        lines.append(f'{recreate}() {{ echo "{recreate}" >> "$LOG"; RECREATE="$NODE"; }}')
    lines += [_function("deploy_sandbox_vm"), "deploy_sandbox_vm"]
    done = subprocess.run(
        ["bash", "-c", "\n".join(lines)],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LOG": str(log)},
    )
    return done, log.read_text().splitlines()


def test_a_patch_that_changes_nothing_the_tier_runs_resets_and_restarts_nothing(tmp_path):
    done, calls = _deploy_sandbox_vm(tmp_path, "patch", changed=False)
    assert done.returncode == 0, done.stderr
    assert "reset_sandbox_state" not in calls, calls
    assert "restart" not in calls, calls
    assert "processes kept" in done.stdout, done.stdout
    # Read before the first push and after the last, and the demos still walked.
    first = calls.index("sandbox_tier_digest")
    assert first < calls.index("seed_overlay") < calls.index("push_api"), calls
    # Its node is checked before the coordinator changes (preflight_sandbox_tier), not here.
    assert "preflight_sandbox_ai" not in calls, calls
    assert calls.count("sandbox_tier_digest") == 2, calls
    assert calls.index("push_overlay") < len(calls) - 1 - calls[::-1].index("sandbox_tier_digest")
    assert calls[-1] == "verify_sandbox_demos", calls


def test_a_patch_that_changes_the_tiers_code_restarts_it_once_and_resets_no_org(tmp_path):
    done, calls = _deploy_sandbox_vm(tmp_path, "patch", changed=True)
    assert done.returncode == 0, done.stderr
    assert "reset_sandbox_state" not in calls, calls
    assert calls.count("restart") == 1, calls
    assert (
        calls.index("push_overlay") < calls.index("restart") < calls.index("verify_sandbox_demos")
    )


@pytest.mark.parametrize("step", ["push_compose", "push_overlay", "push_demo_image"])
def test_a_patch_that_asks_for_a_recreate_restarts_the_tier(tmp_path, step):
    """A compose, overlay or image change is a recreate, whatever the digest says."""
    done, calls = _deploy_sandbox_vm(tmp_path, "patch", changed=False, recreate=step)
    assert done.returncode == 0, done.stderr
    assert "reset_sandbox_state" not in calls, calls
    assert calls.count("restart") == 1, calls


@pytest.mark.parametrize("target", ["api", "cfg", "all"])
def test_no_other_code_arm_resets_the_sandbox_tier(tmp_path, target):
    done, calls = _deploy_sandbox_vm(tmp_path, target, changed=True)
    assert done.returncode == 0, done.stderr
    assert "reset_sandbox_state" not in calls, calls


def test_sandbox_reset_still_resets_and_restarts_the_tier(tmp_path):
    done, calls = _deploy_sandbox_vm(tmp_path, "sandbox-reset", changed=False)
    assert done.returncode == 0, done.stderr
    assert calls.count("reset_sandbox_state") == 1, calls
    assert calls.count("restart") == 1, calls
    assert (
        calls.index("reset_sandbox_state")
        < calls.index("restart")
        < calls.index("verify_sandbox_demos")
    )


def test_the_patch_arm_does_not_name_the_reset():
    arms = _SCRIPT.read_text().rsplit('case "$TARGET" in', 1)[1]
    patch = re.search(r"^  patch\)\n(.*?);;$", arms, re.M | re.S)
    assert patch is not None
    assert "reset" not in re.sub(r"#[^\n]*", "", patch.group(1)), patch.group(1)


def _digest(tmp_path: Path) -> str:
    """sandbox_tier_digest against a VM whose /root is ``tmp_path/root``."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    root = tmp_path / "root"
    sudo = bin_dir / "sudo"
    sudo.write_text(f'#!/bin/bash\nset -- "${{@//\\/root\\//{root}/}}"\n"$@"\n')
    sudo.chmod(0o755)
    # The VM's coreutils sha256sum, which macOS lacks: same output, "<hex>  <name>" per file and
    # "<hex>  -" for stdin.
    sha = bin_dir / "sha256sum"
    sha.write_text(
        f"#!{sys.executable}\n"
        "import hashlib, sys\n"
        "for name in sys.argv[1:] or ['-']:\n"
        "    data = sys.stdin.buffer.read() if name == '-' else open(name, 'rb').read()\n"
        "    print(f'{hashlib.sha256(data).hexdigest()}  {name}')\n"
    )
    sha.chmod(0o755)
    script = "\n".join(
        [
            "set -euo pipefail",
            "OVERLAY_DIR=/root/.provisa/overlay ENV_FILE=/root/.provisa/provisa.env",
            "CONTROL_PLANE_YML=/root/.provisa/compose-control-plane.yml",
            "OVERLAY_EXT=/root/.provisa/extensions/overlay/docker-compose.overlay.yml",
            'ssh_node() { bash -c "$1"; }',
            _function("sandbox_tier_digest"),
            'sandbox_tier_digest "$OVERLAY_DIR"',
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin"},
    )
    assert done.returncode == 0, done.stderr
    digest = done.stdout.strip()
    assert re.fullmatch(r"[0-9a-f]{64}", digest), done.stdout
    return digest


def test_the_digest_follows_the_tiers_code_environment_and_compose_only(tmp_path):
    home = tmp_path / "root" / ".provisa"
    tree = home / "overlay" / "provisa"
    tree.mkdir(parents=True)
    (tree / "app.py").write_text("one\n")
    (home / "provisa.env").write_text("A=1\nB=2\n")
    (home / "compose-control-plane.yml").write_text("services: {}\n")
    first = _digest(tmp_path)
    assert _digest(tmp_path) == first
    # Compiled files and a line set_node_env moved to the end change nothing the tier runs.
    (tree / "__pycache__").mkdir()
    (tree / "__pycache__" / "app.cpython-312.pyc").write_text("compiled")
    (home / "provisa.env").write_text("B=2\nA=1\n")
    assert _digest(tmp_path) == first
    # The code, a new module, the environment and the compose each do.
    (tree / "app.py").write_text("two\n")
    second = _digest(tmp_path)
    assert second != first
    (tree / "new.py").write_text("")
    third = _digest(tmp_path)
    assert third != second
    (home / "provisa.env").write_text("B=2\nA=9\n")
    fourth = _digest(tmp_path)
    assert fourth != third
    (home / "compose-control-plane.yml").write_text("services: {x: {}}\n")
    assert _digest(tmp_path) != fourth
