# Copyright (c) 2026 Kenneth Stott
# Canary: a6694d9b-ecd8-4a06-a3a6-b4029e95a2bb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every deploy to the sandbox VM removes its dangling images, the pulled demo images no container
uses and its build cache before the demo stores start, and refuses to start them on a disk past
Elasticsearch's low watermark (REQ-2006).

Each dependency layer build (push_deps) retags the tier's image and leaves the one it replaced
dangling, with its build cache; nothing removed either, and on 2026-12-05 they held 16 GB and
12 GB of the VM's disk, part of what filled it to 92% and jammed Elasticsearch. On 2026-12-18 the
518 patch deploy's sandbox stage held the previous and the new demo image (12.4 GB each), the disk
reached 90%, Elasticsearch's low watermark (85%) refused to allocate the restored reviews index,
and provisa-demo-stores.service failed: the prune ran only after the stores started."""

# Requirements: REQ-2006

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.unit.test_deploy_cloud_patch_keeps_sandboxes import _deploy_sandbox_vm, _function

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_DEMO_REPO = "ghcr.io/o/provisa-demo"
_GIB_KB = 1024 * 1024


def _run(script: list[str], env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", "\n".join(script)],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", **env},
    )


@pytest.mark.parametrize("changed", [True, False])
@pytest.mark.parametrize("target", ["api", "cfg", "all", "patch", "sandbox-reset"])
def test_each_sandbox_deploy_prunes_after_its_restart_and_before_the_stores(
    tmp_path, target, changed
):
    done, calls = _deploy_sandbox_vm(tmp_path, target, changed=changed)
    assert done.returncode == 0, done.stderr
    assert calls.count("prune_sandbox_images") == 1, calls
    assert calls.count("check_sandbox_disk") == 1, calls
    prune = calls.index("prune_sandbox_images")
    # The previous demo image is no container's once the tier is recreated on the new one, and is
    # gone, and the disk checked, before the stores restore their indices onto it.
    assert (
        calls.index("push_overlay")
        < prune
        < calls.index("check_sandbox_disk")
        < calls.index("start_demo_stores")
        < calls.index("verify_sandbox_demos")
    ), calls
    if "restart" in calls:
        assert calls.index("restart") < prune, calls


def test_the_prune_removes_dangling_images_and_the_whole_build_cache(tmp_path):
    log = tmp_path / "ssh"
    done = _run(
        [
            "set -euo pipefail",
            'ssh_node() { echo "$1" >> "$LOG"; }',
            f"DEMO_IMAGE_REPO={_DEMO_REPO} SANDBOX_IMAGE={_DEMO_REPO}:abc",
            _function("prune_sandbox_images"),
            "prune_sandbox_images",
        ],
        {"LOG": str(log)},
    )
    assert done.returncode == 0, done.stderr
    sent = log.read_text().splitlines()
    assert len(sent) == 3, sent
    assert sent[0] == "sudo docker image prune --force", sent
    assert sent[2] == "sudo docker builder prune --all --force", sent


_FAKE_DOCKER = f"""#!/bin/bash
case "$1" in
  ps) printf 'c1\\nc2\\n' ;;
  inspect)
    for c in "$@"; do
      case "$c" in c1) echo sha256:run ;; c2) echo sha256:stopped ;; esac
    done ;;
  images)
    printf '%s\\n' \\
      'sha256:old {_DEMO_REPO}:old sha256:d1' \\
      'sha256:run {_DEMO_REPO}:abc sha256:d2' \\
      'sha256:stopped {_DEMO_REPO}:stopped sha256:d3' \\
      'sha256:local {_DEMO_REPO}:built <none>' \\
      'sha256:untagged {_DEMO_REPO}:<none> sha256:d4' ;;
  rmi) shift; printf '%s\\n' "$@" >> "$RMI" ;;
  *) : ;;
esac
"""


def test_the_prune_removes_only_pulled_demo_images_no_container_uses(tmp_path):
    """The demo-image command, run against a docker that holds: the previous demo image, pulled
    and no container's (removed); the one the tier runs (kept); a pulled one a stopped container
    was created from (kept); one built on the VM, which has no registry digest (kept: a locally
    built image is never removed); and an untagged one (left to the dangling prune)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    rmi = tmp_path / "rmi"
    rmi.touch()
    (bin_dir / "sudo").write_text('#!/bin/bash\nexec "$@"\n')
    (bin_dir / "docker").write_text(_FAKE_DOCKER)
    for tool in ("sudo", "docker"):
        os.chmod(bin_dir / tool, 0o755)
    done = _run(
        [
            "set -euo pipefail",
            'ssh_node() { bash -c "$1"; }',
            f"DEMO_IMAGE_REPO={_DEMO_REPO} SANDBOX_IMAGE={_DEMO_REPO}:abc",
            _function("prune_sandbox_images"),
            "prune_sandbox_images",
        ],
        {"PATH": f"{bin_dir}:/usr/bin:/bin", "RMI": str(rmi)},
    )
    assert done.returncode == 0, done.stderr
    assert rmi.read_text().splitlines() == [f"{_DEMO_REPO}:old"]


def _check_disk(total_kb: int, avail_kb: int) -> subprocess.CompletedProcess:
    df = f"/dev/sda1 {total_kb} {total_kb - avail_kb} {avail_kb} 0% /"
    return _run(
        [
            "set -euo pipefail",
            'ssh_node() { case "$1" in *DockerRootDir*) echo /var/lib/docker ;;'
            f' *"df -Pk /var/lib/docker"*) echo "{df}" ;; *) exit 9 ;; esac; }}',
            "SANDBOX_NODE=sandbox-vm",
            _assignment("SANDBOX_ES_LOW_WATERMARK_PCT"),
            _function("check_sandbox_disk"),
            "check_sandbox_disk",
        ],
        {},
    )


def _assignment(name: str) -> str:
    found = re.search(rf"^{name}=\S+$", (_REPO / "scripts/deploy-cloud.sh").read_text(), re.M)
    assert found is not None, f"no {name}"
    return found.group(0)


def test_the_disk_check_refuses_a_disk_past_the_low_watermark_with_its_numbers():
    done = _check_disk(total_kb=100 * _GIB_KB, avail_kb=10 * _GIB_KB)
    assert done.returncode != 0
    assert "90% used" in done.stderr, done.stderr
    assert "85%" in done.stderr, done.stderr
    assert "10.0 GiB free of 100.0 GiB" in done.stderr, done.stderr
    assert "5.0 GiB more" in done.stderr, done.stderr


def test_the_disk_check_passes_a_disk_under_the_low_watermark():
    done = _check_disk(total_kb=100 * _GIB_KB, avail_kb=40 * _GIB_KB)
    assert done.returncode == 0, done.stderr


def test_the_watermark_checked_is_the_one_the_demo_stores_elasticsearch_runs_with():
    """The shared stores' Elasticsearch sets no disk watermark, so it runs with Elasticsearch's
    default low watermark, 85%: the figure check_sandbox_disk refuses at."""
    compose = (_REPO / "packaging/linux/demo-stores/docker-compose.shared.yml").read_text()
    assert "watermark" not in compose
    assert _assignment("SANDBOX_ES_LOW_WATERMARK_PCT") == "SANDBOX_ES_LOW_WATERMARK_PCT=85"
