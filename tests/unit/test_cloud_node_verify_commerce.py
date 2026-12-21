# Copyright (c) 2026 Kenneth Stott
# Canary: d76ba983-a627-4af0-a875-1784c2024f56
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A hosted deploy fails when the commercial seam did not load (REQ-1563).

``verify_commerce`` (scripts/cloud-node-lib.sh) is extracted and run under ``bash -euo pipefail``
with ``ssh_node`` replaced by a stub that records the command and prints a chosen answer."""

# Requirements: REQ-1563

from __future__ import annotations

import subprocess
from pathlib import Path

_LIB = (Path(__file__).parents[2] / "scripts" / "cloud-node-lib.sh").read_text()


def _function(name: str) -> str:
    start = _LIB.index(f"{name}() {{")
    return _LIB[start : _LIB.index("\n}\n", start) + 3]


def _run(tmp_path: Path, *, plugin: bool, answer: str) -> tuple[subprocess.CompletedProcess, str]:
    repo = tmp_path / "repo"
    (repo / ".claude" / "commercial").mkdir(parents=True)
    if plugin:
        (repo / ".claude" / "commercial" / "deploy-plugin.sh").write_text("#!/bin/sh\n")
    log = tmp_path / "ssh.log"
    script = (
        f'COMMERCIAL_DIR="{repo}/.claude/commercial"\nAPI_CONTAINER=api-c\n'
        f'ssh_node() {{ printf "%s" "$1" >> "{log}"; printf "%s\\r\\n" "{answer}"; }}\n'
        + _function("verify_commerce")
        + "\nverify_commerce\necho reached-end\n"
    )
    done = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
    )
    return done, log.read_text() if log.exists() else ""


def test_a_loaded_seam_passes_and_is_read_from_the_running_container(tmp_path):
    done, ssh = _run(tmp_path, plugin=True, answer="True")
    assert done.returncode == 0, done.stderr
    assert "reached-end" in done.stdout
    assert "docker exec api-c python -c" in ssh
    assert "provisa.core.commerce" in ssh and "enabled()" in ssh


def test_a_silent_seam_fails_the_deploy_by_name(tmp_path):
    done, ssh = _run(tmp_path, plugin=True, answer="False")
    assert done.returncode == 1
    assert "reached-end" not in done.stdout
    assert "api-c did not load provisa_commercial" in done.stderr
    assert "no /billing routes" in done.stderr


def test_a_deploy_without_the_plugin_asks_nothing(tmp_path):
    done, ssh = _run(tmp_path, plugin=False, answer="False")
    assert done.returncode == 0, done.stderr
    assert "reached-end" in done.stdout
    assert ssh == "", "no node is contacted without the plugin"


def test_the_assertion_runs_after_the_restart_in_every_deploy_arm():
    scripts = Path(__file__).parents[2] / "scripts"
    arms = [
        line
        for line in (scripts / "deploy-cloud.sh").read_text().splitlines()
        # The arms: each runs its steps as one ;-separated line.
        if "; verify_commerce" in line
    ]
    assert len(arms) >= 5
    for arm in arms:
        # The commerce arm (REQ-2424) restarts through commerce_recreate, and only when a value
        # changed; with none changed the running stack already holds the values it checks. It is
        # named by its push_commerce_replace step: since REQ-918 (amended 2026-12-20) the arm opens
        # with preflight_release, so its first step no longer names it.
        step = "commerce_recreate;" if "push_commerce_replace;" in arm else "restart;"
        assert step in arm and arm.index(step) < arm.index("verify_commerce"), arm
    # A release (REQ-2421): its configure step recreates the new pair's stack, and its verify step,
    # which runs after it, asserts the seam on it.
    text = (scripts / "deploy-cloud.sh").read_text()
    configure = text[text.index("\nrelease_configure() {") :]
    configure = configure[: configure.index("\n}\n")]
    verify = text[text.index("\nrelease_verify() {") :]
    verify = verify[: verify.index("\n}\n")]
    assert "systemctl restart provisa" in configure
    assert "verify_commerce" in verify
    arm = next(line for line in text.splitlines() if line.strip().startswith("release_create;"))
    assert arm.index("release_configure") < arm.index("release_verify;")
