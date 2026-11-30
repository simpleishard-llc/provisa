# Copyright (c) 2026 Kenneth Stott
# Canary: 47d0655b-6cf5-4593-814d-cca4ec7a1992
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""provisa.service tries a failed start again, with no limit (REQ-2006: after a reboot every
service comes back by itself).

The unit is a oneshot running ``provisa start``; a boot can fail it (docker not yet serving, a
compose error, its timeout), and ``provisa stop`` at shutdown removed the containers, so no docker
restart policy brought the stack back. The policy is a drop-in first-launch.sh writes
(``write_unit_restart``), and scripts/deploy-cloud.sh renders it from that function and pushes it
to both cloud machines, which ran first-launch before it existed."""

# Requirements: REQ-2006

from __future__ import annotations

import configparser
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_FIRST_LAUNCH = _REPO / "packaging" / "linux" / "first-launch.sh"
_DEPLOY = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"


def _function(text: str, name: str) -> str:
    start = text.index(f"{name}() {{")
    return text[start : text.index("\n}\n", start) + 3]


def _rendered(tmp_path: Path) -> configparser.ConfigParser:
    body = _function(_FIRST_LAUNCH.read_text(), "write_unit_restart")
    subprocess.run(
        ["bash", "-c", f'set -euo pipefail\n{body}\nwrite_unit_restart "$1"', "_", str(tmp_path)],
        check=True,
    )
    unit = configparser.ConfigParser(strict=True)
    unit.optionxform = str  # systemd keys are case-sensitive
    unit.read_string((tmp_path / "restart.conf").read_text())
    return unit


def test_a_failed_start_is_tried_again_every_30_seconds_without_limit(tmp_path):
    unit = _rendered(tmp_path)
    assert unit["Service"]["Restart"] == "on-failure"
    assert unit["Service"]["RestartSec"] == "30"
    # systemd's default start limit (5 in 10 s) would leave the unit failed for good.
    assert unit["Unit"]["StartLimitIntervalSec"] == "0"


def test_first_launch_writes_the_policy_beside_the_unit_before_systemd_reloads():
    body = _function(_FIRST_LAUNCH.read_text(), "install_systemd")
    assert re.search(r'^\s*write_unit_restart "\$\{unit\}\.d"$', body, re.M)
    assert body.index("write_unit_restart") < body.index("systemctl daemon-reload")
    # The unit stays a oneshot that stays active: Restart= applies to its failed start only.
    assert "Type=oneshot" in body and "RemainAfterExit=yes" in body


class _Node:
    """A machine faked locally: its /etc under ``root``, sudo that just runs, a systemctl that
    records what it was asked, ssh and scp against that tree."""

    def __init__(self, tmp_path: Path):
        self.root = tmp_path / "node"
        self.dropin = self.root / "etc/systemd/system/provisa.service.d/restart.conf"
        self.node_tmp = self.root / "tmp"
        self.node_tmp.mkdir(parents=True)
        self.stage = tmp_path / "stage"
        self.stage.mkdir()
        self.systemctl = tmp_path / "systemctl.log"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "sudo").write_text('#!/bin/bash\n"$@"\n')
        (bin_dir / "systemctl").write_text(f'#!/bin/bash\necho "$*" >> {self.systemctl}\n')
        for tool in ("sudo", "systemctl"):
            (bin_dir / tool).chmod(0o755)
        self.path = f"{bin_dir}:/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin"

    def push(self) -> subprocess.CompletedProcess:
        text = _LIB.read_text() + _DEPLOY.read_text()
        declared = re.search(r"^UNIT_RESTART=.*$", text, re.M)
        assert declared is not None
        script = "\n".join(
            [
                "set -euo pipefail",
                f"REPO={_REPO}",
                f"STAGE={self.stage}",
                "NODE=test-node",
                f"NODE_TMP={self.node_tmp}",
                f'ROOT="{self.root}"',
                # The node's paths live under ROOT; its /tmp is NODE_TMP.
                'ssh_node() { local c="${1//\\/tmp\\//$NODE_TMP/}"; bash -c "${c//\\/etc\\//$ROOT/etc/}"; }',
                'scp_node() { cp "$1" "$NODE_TMP/${2#/tmp/}"; }',
                declared.group(0),
                _function(text, "push_unit_restart"),
                "push_unit_restart",
            ]
        )
        return subprocess.run(
            ["bash", "-c", script], env={"PATH": self.path}, capture_output=True, text=True
        )


def test_a_machine_without_the_policy_gets_it_and_a_daemon_reload(tmp_path):
    node = _Node(tmp_path)
    pushed = node.push()
    assert pushed.returncode == 0, pushed.stderr
    assert node.dropin.read_text() == (node.stage / "unit" / "restart.conf").read_text()
    assert "installed (test-node)" in pushed.stdout
    # The policy applies to the next failed start: the running stack is not restarted.
    assert node.systemctl.read_text().split("\n")[:-1] == ["daemon-reload"]


def test_a_machine_with_the_policy_is_left_alone(tmp_path):
    node = _Node(tmp_path)
    assert node.push().returncode == 0
    node.systemctl.unlink()
    again = node.push()
    assert again.returncode == 0, again.stderr
    assert "up to date (test-node)" in again.stdout
    assert not node.systemctl.exists()


@pytest.mark.parametrize("arm", ["api", "cfg", "all", "patch"])
def test_every_arm_that_pushes_to_the_coordinator_pushes_the_policy(arm):
    text = _DEPLOY.read_text()
    line = next(line for line in text.splitlines() if re.match(rf"\s+{arm}\)", line))
    body = text.split(line, 1)[1].split(";;", 1)[0]
    assert "push_unit_restart" in body
    # Before the sandbox VM's own deploy, which pushes it there.
    assert body.index("push_unit_restart") < body.index("deploy_sandbox_vm")


def test_the_sandbox_vm_gets_the_policy_too():
    body = _function(_LIB.read_text() + _DEPLOY.read_text(), "deploy_sandbox_vm")
    assert body.index('NODE="$SANDBOX_NODE"') < body.index("push_unit_restart")
