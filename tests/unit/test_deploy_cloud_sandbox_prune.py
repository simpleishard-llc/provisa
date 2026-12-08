# Copyright (c) 2026 Kenneth Stott
# Canary: a6694d9b-ecd8-4a06-a3a6-b4029e95a2bb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every deploy to the sandbox VM removes its dangling images and build cache (REQ-2006).

Each dependency layer build (push_deps) retags the tier's image and leaves the one it replaced
dangling, with its build cache; nothing removed either, and on 2026-12-05 they held 16 GB and
12 GB of the VM's disk, part of what filled it to 92% and jammed Elasticsearch."""

# Requirements: REQ-2006

from __future__ import annotations

import subprocess

import pytest

from tests.unit.test_deploy_cloud_patch_keeps_sandboxes import _deploy_sandbox_vm, _function

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("changed", [True, False])
@pytest.mark.parametrize("target", ["api", "cfg", "all", "patch", "sandbox-reset"])
def test_each_sandbox_deploy_prunes_after_its_restart(tmp_path, target, changed):
    done, calls = _deploy_sandbox_vm(tmp_path, target, changed=changed)
    assert done.returncode == 0, done.stderr
    assert calls.count("prune_sandbox_images") == 1, calls
    prune = calls.index("prune_sandbox_images")
    assert calls.index("push_overlay") < prune < calls.index("verify_sandbox_demos"), calls
    if "restart" in calls:
        assert calls.index("restart") < prune, calls


def test_the_prune_removes_dangling_and_unrun_demo_images_and_the_whole_build_cache(tmp_path):
    log = tmp_path / "ssh"
    script = "\n".join(
        [
            "set -euo pipefail",
            'ssh_node() { echo "$1" >> "$LOG"; }',
            "DEMO_IMAGE_REPO=ghcr.io/o/provisa-demo SANDBOX_IMAGE=ghcr.io/o/provisa-demo:abc",
            _function("prune_sandbox_images"),
            "prune_sandbox_images",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LOG": str(log)},
    )
    assert done.returncode == 0, done.stderr
    assert log.read_text().splitlines() == [
        "sudo docker image prune --force",
        # REQ-2006: every demo image but the one the tier runs (push_demo_image pulls one per
        # deploy of code).
        "sudo docker images --format '{{.Repository}}:{{.Tag}}' ghcr.io/o/provisa-demo"
        " | grep -vxF 'ghcr.io/o/provisa-demo:abc' | xargs -r sudo docker rmi",
        "sudo docker builder prune --all --force",
    ]
