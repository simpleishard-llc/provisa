# Copyright (c) 2026 Kenneth Stott
# Canary: 83dede48-be70-4069-bc9a-f61077fe0774
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""deploy-cloud.sh release-check <ref>: the release arm's checks on a commit not published yet.

520 was published on 2026-12-23 and refused by the first check of its own cloud deploy. The whole
script runs here from a repository of the test's own, whose release branch holds one terraform module
and whose checkout holds another; gcloud, terraform and gh are stood in for, and every call to them
is recorded, so a call that would wake or change anything is seen."""

# Requirements: REQ-2421, REQ-1989

from __future__ import annotations

import base64
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_BRANCH = "release/v0.1.0-alpha.522"
_COORDINATOR = "provisa-saas-coordinator"
_IMAGE_JOBS = (
    "Prebuilt inputs / Demo image (amd64)",
    "Attach and publish / Publish Arrow Flight SQL proxy image",
)
_STATE = "google_compute_disk.control_db\ngoogle_compute_disk.coordinator_data\n"

_GCLOUD = """#!/usr/bin/env bash
echo "gcloud $*" >> "$LOG"
case "$1 $2 $3" in
  "secrets versions access") cat "$FAKE/key" ;;
  "compute disks describe" | "compute instances describe")
    [ -f "$FAKE/$2/$4" ] || { echo "ERROR: The resource '$4' was not found" >&2; exit 1; }
    case "$*" in *"value(users)"*) cat "$FAKE/$2/$4" ;; *) echo "$4" ;; esac ;;
  *) echo "unexpected gcloud $*" >&2; exit 9 ;;
esac
"""
_TERRAFORM = """#!/usr/bin/env bash
echo "terraform $* | $(cat main.tf)" >> "$LOG"
case "$1 ${2:-}" in
  init*) ;;
  validate*) [ ! -f "$FAKE/invalid" ] || { echo "Error: undeclared resource"; exit 1; } ;;
  "state list") cat "$FAKE/state-list" ;;
  *) echo "unexpected terraform $*" >&2; exit 9 ;;
esac
"""
_GH = """#!/usr/bin/env bash
echo "gh $*" >> "$LOG"
case "$1 $2" in
  "run list") while [ "$1" != --commit ]; do shift; done; [ ! -f "$FAKE/runs/$2" ] || echo 77 ;;
  "run view") cat "$FAKE/jobs" ;;
  *) echo "unexpected gh $*" >&2; exit 9 ;;
esac
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


_SLOTS_VARIABLE = """variable "coordinator_slots" {
  type = map(object({
    engine_namespace = optional(string)
  }))
  default = {}
}
"""


class _Cloud:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.origin, self.repo = tmp / "origin.git", tmp / "repo"
        self.log, self.fake, self.state = tmp / "log", tmp / "fake", tmp / "state"
        self.log.write_text("")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        _git(self.repo, "remote", "add", "origin", str(self.origin))
        for name in ("deploy-cloud.sh", "cloud-node-lib.sh"):
            (self.repo / "scripts").mkdir(exist_ok=True)
            shutil.copy(_REPO / "scripts" / name, self.repo / "scripts" / name)
        self.write("scripts/demo_stores.py", "stores")
        self.write("packaging/linux/demo-stores/demo-stores.env", "env")
        self.write("provisa-ui/splash/binary-streams.js", "splash")
        self.sha = self.module("the release's", "encryption_key", "tls_domain")
        _git(self.repo, "push", "-q", "origin", f"HEAD:refs/heads/{_BRANCH}")
        # The checkout is main's, whose module asks for other variables; it stands for the main
        # checkout too, with the deployment's state, providers and variables beside it.
        self.module("main's", "only_main_has_it", "tls_domain")
        self.tf = self.repo / "terraform" / "gcp-saas"
        (self.tf / ".terraform" / "providers").mkdir(parents=True)
        (self.tf / "terraform.tfstate").write_text('{"serial": 7}')
        (self.tf / "terraform.tfvars").write_text('tls_domain = "provisa.dev"\n')
        for kind in ("disks", "instances", "runs"):
            (self.fake / kind).mkdir(parents=True)
        link = "https://www.googleapis.com/compute/v1/projects/p/zones/z/instances/"
        for disk in ("provisa-saas-control-db", "provisa-saas-coordinator-data"):
            (self.fake / "disks" / disk).write_text(link + _COORDINATOR)
        (self.fake / "instances" / "provisa-saas-front-door").write_text("")
        (self.fake / "key").write_text(base64.b64encode(b"k" * 32).decode())
        (self.fake / "state-list").write_text(_STATE)
        (self.fake / "runs" / self.sha).write_text("")
        (self.fake / "jobs").write_text("\n".join(_IMAGE_JOBS) + "\n")
        self.bin = tmp / "bin"
        self.bin.mkdir()
        for name, text in (("gcloud", _GCLOUD), ("terraform", _TERRAFORM), ("gh", _GH)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)

    def write(self, path: str, text: str) -> None:
        (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / path).write_text(text)

    def module(self, main_tf: str, *variables: str) -> str:
        self.write("terraform/gcp-saas/main.tf", main_tf)
        blocks = (f'variable "{name}" {{\n  type = string\n}}\n' for name in variables)
        self.write("terraform/gcp-saas/variables.tf", "\n".join((*blocks, _SLOTS_VARIABLE)))
        _git(self.repo, "add", "scripts", "packaging", "provisa-ui", "terraform")
        _git(self.repo, "commit", "-q", "-m", main_tf)
        return _git(self.repo, "rev-parse", "HEAD")

    def in_flight(self, tag: str, phase: str) -> None:
        (self.state / "release" / "stage").mkdir(parents=True)
        (self.state / "release" / "stage" / "kept").write_text("its scratch")
        (self.state / "release" / "state").write_text(f"TAG={tag} PHASE={phase} CTL_COPY=c\n")

    def run(self, ref: str | None = _BRANCH, **env: str) -> subprocess.CompletedProcess:
        given = {"TF_VAR_encryption_key": "k", **env}
        return subprocess.run(
            ["bash", str(self.repo / "scripts" / "deploy-cloud.sh"), "release-check"]
            + ([] if ref is None else [ref]),
            capture_output=True,
            text=True,
            timeout=60,
            env={
                "PATH": f"{self.bin}:/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
                "HOME": str(self.tmp),
                "TMPDIR": str(self.scratch()),
                "LOG": str(self.log),
                "FAKE": str(self.fake),
                "DEPLOY_STATE_ROOT": str(self.state),
                "REMOTE_ATTEMPTS": "1",
                **{k: v for k, v in given.items() if v},
            },
        )

    def scratch(self) -> Path:
        (self.tmp / "scratch").mkdir(exist_ok=True)
        return self.tmp / "scratch"

    def files(self) -> dict[str, bytes]:
        """Every file of the deployment's state, its terraform directory and the checkout."""
        roots = (self.state, self.repo)
        return {
            str(path): path.read_bytes()
            for root in roots
            for path in root.rglob("*")
            if path.is_file() and ".git" not in path.parts
        }


@pytest.fixture
def cloud(tmp_path: Path) -> _Cloud:
    return _Cloud(tmp_path)


def test_a_deployable_branch_passes_on_its_own_commit_and_says_what_needs_the_release(cloud):
    done = cloud.run()
    assert done.returncode == 0, done.stderr
    assert f"release check: {cloud.sha} passed" in done.stdout
    assert "published release: not checked" in done.stdout
    assert "engine image: not checked" in done.stdout
    assert "not compared with the one the control plane records" in done.stdout
    for job in _IMAGE_JOBS:
        assert f"{job}: built by the dry run of {cloud.sha}" in done.stdout
    # The key itself is never shown.
    assert (cloud.fake / "key").read_text() not in done.stdout + done.stderr


def test_a_full_sha_is_checked_as_the_branch_is(cloud):
    done = cloud.run(cloud.sha)
    assert done.returncode == 0, done.stderr
    assert f"{cloud.sha} at {cloud.sha}" in done.stdout


def test_it_wakes_nothing_and_changes_nothing(cloud):
    cloud.in_flight("v0.1.0-alpha.521", "finished")
    before = cloud.files()
    done = cloud.run()
    assert done.returncode == 0, done.stderr
    assert cloud.files() == before
    # Its own scratch directory is gone.
    assert list(cloud.scratch().iterdir()) == []
    for call in cloud.log.read_text().splitlines():
        assert re.match(
            r"gcloud (compute (disks|instances) describe|secrets versions access) "
            r"|terraform (init|validate|state list) |gh run (list|view) ",
            call,
        ), call


def test_the_releases_own_module_is_checked_never_the_checkouts(cloud):
    """520: the deploy asked for a variable that only main's module had."""
    done = cloud.run()
    assert "only_main_has_it" not in done.stderr
    ran = [c for c in cloud.log.read_text().splitlines() if c.startswith("terraform ")]
    assert ran and all(c.endswith("| the release's") for c in ran), ran
    assert any(c.startswith("terraform state list") for c in ran)

    done = cloud.run(TF_VAR_encryption_key="")
    assert done.returncode == 1
    assert "release: terraform variable encryption_key has no value" in done.stderr
    assert "failed: terraform (" in done.stderr


def test_a_local_branch_of_the_name_is_not_what_is_checked(cloud):
    _git(cloud.repo, "branch", _BRANCH)
    done = cloud.run()
    assert done.returncode == 0, done.stderr
    assert f"{_BRANCH} at {cloud.sha}" in done.stdout


def test_every_refusal_is_printed_in_one_run(cloud):
    cloud.in_flight("v0.1.0-alpha.521", "recorded")
    (cloud.fake / "runs" / cloud.sha).unlink()
    (cloud.fake / "invalid").write_text("")
    (cloud.fake / "instances" / "provisa-saas-front-door").unlink()
    (cloud.fake / "disks" / "provisa-saas-control-db").unlink()
    (cloud.fake / "key").write_text("not a key")
    done = cloud.run()
    assert done.returncode == 1
    for said in (
        f"no green dry run of build-dmg.yml on {cloud.sha}",
        f"{cloud.sha}'s terraform module is not valid",
        "no front door provisa-saas-front-door",
        "v0.1.0-alpha.521 is in flight at phase recorded",
        "no disk provisa-saas-control-db",
        "holds no 32-byte base64 key",
        "failed: image terraform front-door in-flight disks encryption-key (each named above)",
    ):
        assert said in done.stderr, (said, done.stderr)
    assert "passed" not in done.stdout


@pytest.mark.parametrize("missing", _IMAGE_JOBS)
def test_a_dry_run_that_did_not_build_an_image_is_refused_naming_it(cloud, missing):
    (cloud.fake / "jobs").write_text("\n".join(j for j in _IMAGE_JOBS if j != missing) + "\n")
    done = cloud.run()
    assert done.returncode == 1
    assert f'no green dry run of {cloud.sha} built "{missing}"' in done.stderr
    assert "failed: image (" in done.stderr


def test_a_branch_origin_does_not_have_and_no_ref_are_refused(cloud):
    done = cloud.run("release/v0.1.0-alpha.999")
    assert done.returncode == 1
    assert "origin has no branch release/v0.1.0-alpha.999" in done.stderr
    done = cloud.run(None)
    assert done.returncode == 2
    assert "release-check <branch or full sha>" in done.stderr
    assert cloud.log.read_text() == ""


def test_both_arms_make_the_same_checks_of_the_deployment():
    text = (_REPO / "scripts" / "deploy-cloud.sh").read_text()
    for name in ("release_preflight", "release_check"):
        body = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
        assert body is not None
        assert re.search(r"^  release_deployment_ready ", body.group(0), re.M), name


def test_the_image_jobs_are_the_release_builds_own_names():
    """GitHub names a called workflow's job "<caller's job> / <job>"."""
    text = (_REPO / "scripts" / "deploy-cloud.sh").read_text()
    named = re.search(r'^DRY_RUN_IMAGE_JOBS="([^"]*)"', text, re.M)
    assert named is not None and tuple(named.group(1).splitlines()) == _IMAGE_JOBS

    def jobs(name: str) -> dict:
        return yaml.safe_load((_REPO / ".github" / "workflows" / name).read_text())["jobs"]

    build = jobs("build-dmg.yml")
    for caller, workflow, job in (
        ("prebuilt", "release-prebuilt.yml", "demo-image"),
        ("publish", "release-publish.yml", "publish-zaychik-image"),
    ):
        assert build[caller]["uses"].endswith("/" + workflow)
        called = jobs(workflow)[job]
        assert f"{build[caller]['name']} / {called['name']}" in _IMAGE_JOBS
        # Built on a dry run too.
        assert "if" not in called
