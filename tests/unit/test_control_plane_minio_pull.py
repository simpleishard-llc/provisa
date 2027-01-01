# Copyright (c) 2026 Kenneth Stott
# Canary: 74bb3eba-c44d-4b97-b555-bf259971d0ea
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""A new control-plane node boots without an anonymous pull MinIO refuses (REQ-1837, REQ-2421).

The 519 blue/green node's provisa.service failed at boot: the compose first-launch.sh writes
(write_control_plane_compose) named quay.io/minio/minio and quay.io/minio/mc, which answer 401 to
an anonymous pull, and neither is among the release's staged core images, so docker had to pull
them. The 518 node only ran because it had pulled them before the registry closed. Every image the
control-plane compose names must be staged (loaded from the release's core-image tarballs) or come
from the anonymous mirror REQ-1837 chose, and MinIO must keep serving the data an older node left
on the object-store disk (root-owned, written by a MinIO running as root at the mounted path).
"""

# Requirements: REQ-1837, REQ-2421

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[2]
_FIRST_LAUNCH = _REPO / "packaging" / "linux" / "first-launch.sh"
_MAC_FIRST_LAUNCH = _REPO / "packaging" / "macos" / "first-launch.sh"
_RELEASE = _REPO / ".github" / "workflows" / "release-prebuilt.yml"
_ZAYCHIK_ACTION = "./.github/actions/zaychik-image"

# REQ-1837: both registries deny anonymous pulls on every tag of MinIO's server and client.
_DENIED = re.compile(r"^(quay\.io/minio/|(docker\.io/)?minio/)")
# REQ-1837's anonymous mirror for the server and mc.
_MIRROR = re.compile(r"^(docker\.io/)?bitnamilegacy/minio(-client)?:")


def _control_plane_compose(tmp_path: Path) -> dict:
    script = _FIRST_LAUNCH.read_text()
    start = script.index("write_control_plane_compose() {")
    body = script[start : script.index("\n}\n", start) + 3]
    subprocess.run(
        [
            "bash",
            "-c",
            f'set -e; ok() {{ :; }}; ROLE=control-plane; PROVISA_HOME="$1"; CERT_DIR=/certs\n{body}\nwrite_control_plane_compose',
            "_",
            str(tmp_path),
        ],
        check=True,
    )
    return yaml.safe_load((tmp_path / "compose-control-plane.yml").read_text())


def _staged_amd64_images() -> set[str]:
    """The images release-prebuilt.yml saves into the amd64 core-image tarballs, as tagged."""
    workflow = _RELEASE.read_text()
    job = workflow[workflow.index("  pull-images-core-amd64:") :]
    step = job[: job.index("Upload amd64 core image tarballs")]
    pulled = re.search(r"for img in \\\n(.*?); do", step, re.S)
    assert pulled, "the amd64 core-image pull loop moved; update this test's reader"
    images = {ref.split("@")[0] for ref in re.findall(r'"([^"]+)"', pulled.group(1))}
    images |= set(re.findall(r"docker build [^\n]*?-t (\S+)", step))
    images |= set(re.findall(r"^\s*-t (\S+) \.$", step, re.M))
    # The zaychik image is put on the runner by its action, whose image.sh tags what it pulled (or
    # built) as the step's `tag`; the job then saves that tag into a tarball.
    for given in yaml.safe_load(workflow)["jobs"]["pull-images-core-amd64"]["steps"]:
        if given.get("uses") == _ZAYCHIK_ACTION:
            tag = given["with"]["tag"]
            assert re.search(rf"docker save --platform linux/amd64 {re.escape(tag)} \|", step), (
                f"{tag} is put on the runner and never saved"
            )
            images.add(tag)
    return images


def test_staged_reader_sees_the_release_images():
    staged = _staged_amd64_images()
    assert {"redis:7-alpine", "provisa/provisa:local", "provisa/zaychik:local"} <= staged


def test_no_control_plane_image_is_one_minio_denies_anonymously(tmp_path):
    services = _control_plane_compose(tmp_path)["services"]
    denied = {name: s["image"] for name, s in services.items() if _DENIED.match(s["image"])}
    assert denied == {}


def test_every_control_plane_image_is_staged_or_anonymously_pullable(tmp_path):
    services = _control_plane_compose(tmp_path)["services"]
    staged = _staged_amd64_images()
    unreachable = {
        name: s["image"]
        for name, s in services.items()
        if s["image"] not in staged and not _MIRROR.match(s["image"])
    }
    assert unreachable == {}


def test_minio_serves_the_existing_object_store_disk(tmp_path):
    minio = _control_plane_compose(tmp_path)["services"]["minio"]
    # The object-store disk an older node wrote is root-owned (the quay.io image ran as root).
    # bitnamilegacy/minio defaults to uid 1001, which could read but not write it: run as root.
    assert str(minio["user"]) == "0:0"
    # The command's server path is the mount's target, so the same disk is the same warehouse.
    mounts = [v for v in minio["volumes"] if v.startswith("${PROVISA_OBJECT_STORE_DIR")]
    assert len(mounts) == 1
    target = mounts[0].rsplit(":", 1)[1]
    assert minio["command"].split()[:2] == ["server", target]
    # The "server" argument goes straight to minio (no Bitnami setup.sh, which would chown).
    assert minio["healthcheck"]["test"] == ["CMD", "mc", "ready", "local"]


@pytest.mark.parametrize("path", [_FIRST_LAUNCH, _MAC_FIRST_LAUNCH])
def test_no_packaging_script_names_a_denied_minio_image(path):
    named = re.findall(
        r'(?:image:\s*|^\s*")((?:quay\.io/)?minio/(?:minio|mc)[^"\s]*)', path.read_text(), re.M
    )
    assert named == []
