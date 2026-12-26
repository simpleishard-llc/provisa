# Copyright (c) 2026 Kenneth Stott
# Canary: 510b0545-cc4b-43fe-ac58-c3639adf0537
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Cloud demos run from the demo image (REQ-2006, THE DEMO TIER IS A CONTAINER IMAGE).

The release publishes provisa-demo:<version> beside its engine image, and the Docker Image
workflow publishes provisa-demo:<commit sha> for each commit it builds on main. A deploy of code
to the sandbox VM (scripts/deploy-cloud.sh) pulls its commit's demo image there and names it for
the sandbox and regions tiers in its overlay; a fresh or reinstalled sandbox VM
(terraform/gcp-saas/sandbox.tf) runs its release's."""

# Requirements: REQ-2006

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.unit.test_deploy_cloud_patch_keeps_sandboxes import _function

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_WORKFLOWS = _REPO / ".github" / "workflows"
_TF = _REPO / "terraform" / "gcp-saas"
_REGISTRY = "ghcr.io/simpleishard-llc/provisa-demo"
_TIERS = ("provisa-sandbox", "provisa-sandbox-regions", "provisa-sandbox-regions-warehouse")


def _bash(lines: list[str], tmp_path: Path) -> subprocess.CompletedProcess:
    log = tmp_path / "ssh"
    log.touch()
    return subprocess.run(
        ["bash", "-c", "\n".join(["set -euo pipefail", *lines])],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin", "LOG": str(log)},
    )


def _head() -> str:
    return subprocess.run(
        ["git", "-C", str(_REPO), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _push_demo_image(tmp_path: Path, pull: str) -> subprocess.CompletedProcess:
    return _bash(
        [
            f"REPO={_REPO} NODE=provisa-saas-sandbox",
            f"DEMO_IMAGE_REPO={_REGISTRY}",
            'SANDBOX_IMAGE=""',
            f'ssh_node() {{ echo "$1" >> "$LOG"; case "$1" in *"docker pull"*) {pull} ;; esac; }}',
            'stage_deps_on_node() { echo stage_deps_on_node >> "$LOG"; }',
            'verify_deps() { echo "verify_deps $1" >> "$LOG"; }',
            _function("demo_image"),
            _function("push_demo_image"),
            "push_demo_image",
            'echo "running=$SANDBOX_IMAGE"',
        ],
        tmp_path,
    )


def test_a_deploy_pulls_its_commits_demo_image_and_verifies_the_set_on_it(tmp_path):
    done = _push_demo_image(tmp_path, "return 0")
    assert done.returncode == 0, done.stderr
    image = f"{_REGISTRY}:{_head()}"
    assert (tmp_path / "ssh").read_text().splitlines() == [
        f"sudo docker pull --quiet {image}",
        "stage_deps_on_node",
        f"verify_deps {image}",
    ]
    assert f"running={image}" in done.stdout


def test_a_commit_with_no_demo_image_is_refused_by_name(tmp_path):
    done = _push_demo_image(tmp_path, "return 1")
    assert done.returncode != 0
    assert f"cannot pull {_REGISTRY}:{_head()}" in done.stderr
    assert "verify_deps" not in (tmp_path / "ssh").read_text()


def _overlay(tmp_path: Path, sandbox_image: str, regions: bool) -> dict:
    regions_block = (
        'REGIONS_NODES_OVERLAY="  provisa-sandbox-regions-warehouse:\n    volumes:\n      - /o:/app"'
        if regions
        else 'REGIONS_NODES_OVERLAY=""'
    )
    done = _bash(
        [
            f"REPO={_REPO} STAGE={tmp_path}",
            "OVERLAY_DIR=/o HF_CACHE_DIR=/h RUNTIME_DEPS_DIR=/r OVERLAY_EXT=/x/overlay.yml",
            "SANDBOX_PUBLISH=10.0.0.2:8000 API_CONTAINER=compose-provisa-sandbox-1",
            regions_block,
            f'SANDBOX_IMAGE="{sandbox_image}"',
            "COMMERCIAL_DIR=/no-plugin SITE=https://cloud.provisa.dev",
            _function("org_base_domain"),
            _function("render_overlay"),
            "render_overlay",
        ],
        tmp_path,
    )
    assert done.returncode == 0, done.stderr
    return yaml.safe_load((tmp_path / "docker-compose.overlay.yml").read_text())["services"]


def test_the_sandbox_vms_overlay_runs_every_tier_on_the_demo_image(tmp_path):
    image = f"{_REGISTRY}:abc123"
    services = _overlay(tmp_path, image, regions=True)
    for name in _TIERS:
        assert services[name]["image"] == image, name
    # The warehouse node keeps its mounts beside the image.
    assert services["provisa-sandbox-regions-warehouse"]["volumes"] == ["/o:/app"]
    for name in ("provisa", "provisa-ui"):
        assert "image" not in services[name], name


def test_a_node_the_tier_does_not_run_on_names_no_image(tmp_path):
    services = _overlay(tmp_path, "", regions=False)
    assert all("image" not in service for service in services.values()), services


def test_the_sandbox_vm_keeps_the_image_it_runs_unless_code_is_deployed():
    body = _function("deploy_sandbox_vm")
    running = body.index("SANDBOX_IMAGE=\"$(ssh_node \"sudo docker inspect -f '{{.Config.Image}}'")
    pushed = body.index('[ -f "$STAGE/api.tgz" ] && { push_api; push_demo_image; }')
    assert running < body.index("\n  seed_overlay\n") < pushed
    assert "push_deps" not in body


def test_the_lib_names_the_registry_the_release_and_main_publish_to():
    lib = (_REPO / "scripts" / "cloud-node-lib.sh").read_text()
    assert 'DEMO_IMAGE_REPO="$IMAGE_REGISTRY/provisa-demo"' in lib
    assert 'IMAGE_REGISTRY="ghcr.io/simpleishard-llc"' in lib


def test_a_sandbox_vm_starts_its_tiers_on_its_releases_demo_image():
    sandbox = (_TF / "sandbox.tf").read_text()
    # One per release slot, for the release it runs (REQ-2421, slots.tf).
    assert (
        "sandbox_demo_image         = { for k, version in local.slot_version : k => "
        f'"{_REGISTRY}:${{version}}" }}'
    ) in sandbox
    ext = re.search(r'sandbox_demo_image_ext\s+= "([^"]+)"', sandbox)
    assert ext is not None
    # Read before deploy-cloud.sh's overlay extension, whose image a deploy of source names.
    lib = (_REPO / "scripts" / "cloud-node-lib.sh").read_text()
    overlay = re.search(r'^OVERLAY_EXT="([^"]+)"', lib, re.M)
    assert overlay is not None
    assert Path(ext.group(1)).parent.parent == Path(overlay.group(1)).parent.parent
    # scripts/provisa reads extensions/*/docker-compose.*.yml in glob order; the later file wins.
    assert Path(ext.group(1)).parent.name < Path(overlay.group(1)).parent.name
    install = sandbox[
        sandbox.index("sandbox_demo_image_install = { for k in keys(local.slots) : k => <<-SHELL") :
    ]
    install = install[: install.index("  SHELL\n")]
    assert "docker pull --quiet ${local.sandbox_demo_image[k]}" in install
    for name in _TIERS:
        assert f"  {name}:\n        image: ${{local.sandbox_demo_image[k]}}" in install, name
    startup = sandbox[sandbox.index('resource "google_compute_instance" "sandbox"') :]
    assert (
        startup.index("${local.sandbox_demo_image_install[each.key]}")
        < startup.index("/opt/Provisa.AppImage")
        < startup.index("systemctl start --no-block provisa-demo-stores.service")
    )


def _steps(workflow: str, job: str) -> list[dict]:
    data = yaml.safe_load((_WORKFLOWS / workflow).read_text())
    return data["jobs"][job]["steps"]


def test_main_and_a_publish_dispatch_publish_the_commits_demo_image_and_a_plain_dispatch_does_not():
    steps = _steps("docker-image.yml", "image")
    names = [s.get("name", "") for s in steps]
    opened = names.index("Every demo opens in the demo image")
    publish = names.index("Publish this commit's demo image")
    assert opened < names.index("Log in to GHCR") < publish
    publishes = (
        "(github.event_name == 'push' && github.ref == 'refs/heads/main')"
        " || (github.event_name == 'workflow_dispatch' && inputs.publish)"
    )
    assert steps[publish]["if"] == publishes
    assert steps[names.index("Log in to GHCR")]["if"] == publishes
    dispatch = yaml.safe_load((_WORKFLOWS / "docker-image.yml").read_text())[True][
        "workflow_dispatch"
    ]
    assert dispatch["inputs"]["publish"] == {
        "description": "Push this commit's demo image to GHCR as provisa-demo:<sha>.",
        "type": "boolean",
        "default": False,
    }
    assert f'docker push "{_REGISTRY}:$GITHUB_SHA"' in steps[publish]["run"]


def test_a_dispatch_that_publishes_and_names_demos_fails_in_its_first_step():
    """An image pushed with only the named demos opened would be deployed with the rest unopened."""
    first = _steps("docker-image.yml", "image")[0]
    assert first["if"] == "inputs.publish && inputs.demos != ''"
    assert "exit 1" in first["run"].splitlines()
    assert "continue-on-error" not in first


def test_the_release_builds_its_demo_image_on_its_app_image_and_opens_every_demo():
    workflow = yaml.safe_load((_WORKFLOWS / "release-prebuilt.yml").read_text())
    job = workflow["jobs"]["demo-image"]
    assert job["needs"] == ["pull-images-core-amd64"]
    runs = [s.get("run", "") for s in job["steps"]]
    order = [
        next(i for i, r in enumerate(runs) if needle in r)
        for needle in (
            'provisa-local.tar.gz" | docker load',
            "scripts/demo_image.py stage",
            "--image provisa/provisa:local",
            "-t provisa/provisa-demo:local",
            "--image provisa/provisa-demo:local",
            "docker save --platform linux/amd64 provisa/provisa-demo:local",
        )
    ]
    assert order == sorted(order), runs
    upload = next(s for s in job["steps"] if s.get("name") == "Upload the demo image")
    assert upload["with"]["name"] == "demo-image-amd64"
    secrets = workflow[True]["workflow_call"]["secrets"]
    assert secrets["ASKAMERICA_API_KEY"]["required"] is True
    orchestrator = yaml.safe_load((_WORKFLOWS / "build-dmg.yml").read_text())
    assert orchestrator["jobs"]["prebuilt"]["secrets"] == {
        "ASKAMERICA_API_KEY": "${{ secrets.ASKAMERICA_API_KEY }}",
        # The zaychik image's content tag, pushed when absent (.github/actions/zaychik-image).
        "GHCR": "${{ secrets.GHCR }}",
    }


def test_the_release_pushes_the_demo_image_it_opened_beside_the_engine_image():
    orchestrator = yaml.safe_load((_WORKFLOWS / "build-dmg.yml").read_text())["jobs"]
    job = orchestrator["publish-demo-image"]
    # Never on a dry run, never before the full set is green (REQ-1989, amended 2026-12-17: 518's
    # image went out with the gate red), after every build leg (or, with publish_from_run, the
    # earlier runs publish-source checked, their assets on the draft), and before the publish leg
    # undrafts the release.
    assert job["if"].startswith(orchestrator["publish"]["with"]["publish"].removesuffix(" }}"))
    assert "needs.full-set.result == 'success'" in job["if"]
    assert "needs.publish-source.result == 'success'" in job["if"]
    assert "needs.attach-from-run.result == 'success'" in job["if"]
    legs = {name for name, body in orchestrator.items() if "uses" in body}
    legs -= {"publish", "install-host"}
    assert set(job["needs"]) == legs | {"full-set", "publish-source", "attach-from-run"}
    assert "publish-demo-image" in orchestrator["publish"]["needs"]
    download = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/download"))
    assert download["with"]["name"] == "demo-image-amd64"
    push = next(s for s in job["steps"] if s.get("name") == "Push the demo image")
    assert f'docker tag provisa/provisa-demo:local "{_REGISTRY}:$TAG"' in push["run"]
    assert f'docker push "{_REGISTRY}:$TAG"' in push["run"]
    engine = yaml.safe_load((_WORKFLOWS / "release-publish.yml").read_text())["jobs"][
        "publish-engine-image"
    ]
    tags = next(s for s in engine["steps"] if s.get("name") == "Build and push engine image")
    assert tags["with"]["tags"].startswith("ghcr.io/simpleishard-llc/provisa-trino-engine:")
