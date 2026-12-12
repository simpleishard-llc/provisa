# Copyright (c) 2026 Kenneth Stott
# Canary: 02c90c92-ca53-4a02-a2a8-6fe0b0ed2ae0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""deploy-cloud.sh delivers ASKAMERICA_API_KEY to the sandbox tier between boots (REQ-2379), the
way it delivers the mail key and the Stripe keys: read from the deployment's .env, compared with
the running tier, written into the provisa.env of the node the tier runs on with set_node_env, and
the stack recreated at the restart. A deployment .env without the key is refused by name. The
value never reaches the output."""

# Requirements: REQ-2379

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_FIRST_LAUNCH = _REPO / "packaging" / "linux" / "first-launch.sh"
_KEY_VALUE = "aa-not-a-real-key"


def _source() -> str:
    return _LIB.read_text() + _SCRIPT.read_text()


def _function(name: str) -> str:
    text = _source()
    start = text.index(f"\n{name}() {{") + 1
    return text[start : text.index("\n}\n", start) + 3]


def _run(tmp_path: Path, env_lines: list[str], running: str) -> subprocess.CompletedProcess:
    repo_env = tmp_path / ".env"
    repo_env.write_text("".join(f"{line}\n" for line in env_lines))
    calls = tmp_path / "ssh-calls"
    script = "\n".join(
        [
            "set -euo pipefail",
            f"REPO_ENV={repo_env}",
            "NODE=node-a ENV_FILE=/root/.provisa/provisa.env",
            'RECREATE=""',
            'RECREATE_CHECKS=""',
            # The node: the running tier's environment, and what set_node_env pipes to it.
            "ssh_node() {",
            f'  printf "%s\\n--stdin--\\n" "$1" >> {calls}',
            f'  case "$1" in *printenv*) printf "%s\\n" "{running}" ;; *) cat >> {calls} ;; esac',
            "}",
            _function("request_recreate"),
            _function("repo_env_value"),
            _function("required_env_value"),
            _function("askamerica_key"),
            _function("set_node_env"),
            re.search(r"^SANDBOX_CONTAINER=.*$", _SCRIPT.read_text(), re.M).group(0),
            _function("push_askamerica_env"),
            "push_askamerica_env",
            'echo "RECREATE=$RECREATE"',
        ]
    )
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True)


def _calls(tmp_path: Path) -> str:
    path = tmp_path / "ssh-calls"
    return path.read_text() if path.exists() else ""


def test_a_stale_key_is_written_to_the_node_and_the_stack_recreated(tmp_path):
    result = _run(tmp_path, ["OTHER=x", f"ASKAMERICA_API_KEY={_KEY_VALUE}"], running="old-key")
    assert result.returncode == 0, result.stderr
    calls = _calls(tmp_path)
    assert "docker exec compose-provisa-sandbox-1 printenv ASKAMERICA_API_KEY" in calls
    assert "sed -i '/^ASKAMERICA_API_KEY=/d' /root/.provisa/provisa.env" in calls
    # The value goes over stdin, never on the command line.
    assert f"ASKAMERICA_API_KEY={_KEY_VALUE}\n" in calls
    assert not any(_KEY_VALUE in line for line in calls.splitlines() if "sudo" in line)
    assert "RECREATE=node-a" in result.stdout
    assert _KEY_VALUE not in result.stdout + result.stderr
    assert "old-key" not in result.stdout + result.stderr


def test_an_unset_key_on_the_node_is_written(tmp_path):
    result = _run(tmp_path, [f"ASKAMERICA_API_KEY={_KEY_VALUE}"], running="")
    assert result.returncode == 0, result.stderr
    assert "<unset> -> <set>" in result.stdout
    assert f"ASKAMERICA_API_KEY={_KEY_VALUE}\n" in _calls(tmp_path)
    assert "RECREATE=node-a" in result.stdout


def test_a_current_key_changes_nothing(tmp_path):
    result = _run(tmp_path, [f"ASKAMERICA_API_KEY={_KEY_VALUE}"], running=_KEY_VALUE)
    assert result.returncode == 0, result.stderr
    assert "askamerica key: up to date" in result.stdout
    assert "sed -i" not in _calls(tmp_path)
    assert "RECREATE=\n" in result.stdout


def test_a_deployment_env_without_the_key_is_refused_by_name(tmp_path):
    result = _run(tmp_path, ["OTHER=x"], running="")
    assert result.returncode == 1
    assert "ASKAMERICA_API_KEY is not set" in result.stderr
    assert "sed -i" not in _calls(tmp_path)


def _arms() -> str:
    return _SCRIPT.read_text().rsplit('case "$TARGET" in', 1)[1]


@pytest.mark.parametrize("target", ["api", "cfg", "all", "patch"])
def test_the_coordinator_arms_push_it_when_the_tier_runs_there(target):
    found = re.search(rf"^  {target}\)\n((?:\s*#.*\n)*\s*.*);;$", _arms(), re.M)
    assert found is not None, target
    arm = found.group(1)
    assert "{ sandbox_on_own_vm || push_askamerica_env; }" in arm
    # Written into provisa.env before the arm's one restart recreates the stack from it.
    assert arm.index("push_askamerica_env") < arm.index("; restart;")


def test_the_sandbox_vm_deploy_pushes_it_before_its_restart():
    body = _function("deploy_sandbox_vm")
    assert body.index("push_compose") < body.index("push_askamerica_env") < body.index("restart\n")


def test_the_control_plane_compose_passes_it_through_to_the_sandbox_tier():
    text = _FIRST_LAUNCH.read_text()
    start = text.index("\nwrite_control_plane_compose() {")
    fn = text[start : text.index("\n}\n", start)]
    sandbox = fn[fn.index("\n  provisa-sandbox:\n") :]
    # The next service line carries a YAML anchor (provisa-sandbox-regions: &regions_node).
    sandbox = sandbox[: sandbox.index("\n  provisa-sandbox-regions:")]
    assert re.search(r"^      ASKAMERICA_API_KEY:\s*$", sandbox, re.M)
