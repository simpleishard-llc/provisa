# Copyright (c) 2026 Kenneth Stott
# Canary: 9a0af66e-15aa-4fa6-93f5-13c39a3bfe66
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""cloud.provisa.dev reads its images from its own Google Cloud project (REQ-2006, THE CLOUD READS
ITS IMAGES FROM GOOGLE CLOUD).

2026-12-12: a deploy stopped half way because the demo image was a private GitHub package the demo
server could not read, and every demo was down.

terraform/gcp-saas/registry.tf makes the registry, its cleanup policy and who may read and push;
docker-image.yml and release-publish.yml push to it; scripts/cloud-node-lib.sh names it, reads it as
the nodes do, and tags what its cleanup policy must keep. The tagging functions run here against a
stand-in registry: gcloud and curl are stubs over a file of "<image> <tag> <digest>" lines."""

# Requirements: REQ-2006

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.unit.test_deploy_cloud_push_order import _function

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_LIB = (_REPO / "scripts" / "cloud-node-lib.sh").read_text()
_TF = (_REPO / "terraform" / "gcp-saas" / "registry.tf").read_text()
_GKE = (_REPO / "terraform" / "gcp-saas" / "gke.tf").read_text()
_WORKFLOWS = _REPO / ".github" / "workflows"
_REGISTRY = "us-central1-docker.pkg.dev/provisa-test-473/provisa"
_ENGINE = f"{_REGISTRY}/provisa-trino-engine"
_ZAYCHIK = f"{_REGISTRY}/provisa-zaychik"
_DEMO = f"{_REGISTRY}/provisa-demo"

_GCLOUD = r"""#!/bin/bash
case "$*" in
  "auth print-access-token"*) echo token ;;
  "container clusters list"*) [ -n "$NO_CLUSTER" ] || echo "10.0.0.9 Y2E=" ;;
  "artifacts docker tags list"*) awk -v i="$5" '$1 == i { print $2, $3 }' "$TAGS" ;;
  "artifacts docker tags add"*)
    image="${5%:*}"
    digest="$(awk -v i="$image" -v t="${5##*:}" '$1 == i && $2 == t { print $3 }' "$TAGS")"
    [ -n "$digest" ] || { echo "NOT_FOUND $5" >&2; exit 1; }
    awk -v i="$image" -v t="${6##*:}" '!($1 == i && $2 == t)' "$TAGS" > "$TAGS.new"
    echo "$image ${6##*:} $digest" >> "$TAGS.new"
    mv "$TAGS.new" "$TAGS" ;;
  "artifacts docker tags delete"*)
    awk -v i="${5%:*}" -v t="${5##*:}" '!($1 == i && $2 == t)' "$TAGS" > "$TAGS.new"
    mv "$TAGS.new" "$TAGS" ;;
  *) exit 9 ;;
esac
"""


def _constants() -> str:
    names = "IMAGE_HOST IMAGE_REGISTRY DEMO_IMAGE_REPO ENGINE_IMAGES ENGINE_NODE_ACCOUNT"
    names += " ENGINE_CLUSTER IMAGE_DEPLOYS_KEPT"
    lines = []
    for name in names.split():
        found = re.search(rf"^{name}=.*$", _LIB, re.M)
        assert found is not None, name
        lines.append(found.group(0))
    return "\n".join(lines)


def _run(
    tmp_path: Path,
    body: str,
    tags: list[str] = [],  # noqa: B006 - read only
    pods: list[str] | None = None,
    **env: str,
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """``body`` under the library's registry functions; returns the registry's tags after it.
    ``pods``: the engine pods' images, or None for a cluster that does not answer."""
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (tmp_path / "tags").write_text("".join(f"{line}\n" for line in tags))
    listing = {"items": [{"spec": {"containers": [{"image": i} for i in pods or []]}}]}
    (tmp_path / "pods.json").write_text(json.dumps(listing))
    curl = "#!/bin/bash\ncat >/dev/null\n" + ("exit 7\n" if pods is None else 'cat "$PODS"\n')
    for name, text in {"gcloud": _GCLOUD, "curl": curl}.items():
        (stubs / name).write_text(text)
        (stubs / name).chmod(0o755)
    names = "registry_docker preflight_demo_image engine_release preflight_engine_images tag_image"
    names += " image_tags keep_deployed_image keep_running_engine_images"
    done = subprocess.run(
        [
            "bash",
            "-c",
            "\n".join(
                [
                    "set -euo pipefail",
                    f"STAGE={tmp_path} ZONE=us-central1-a PROJECT=provisa-test-473",
                    "SANDBOX_NODE=provisa-saas-sandbox NODE=provisa-saas-coordinator",
                    _constants(),
                    *(_function(name) for name in names.split()),
                    body,
                ]
            ),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": f"{stubs}:/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
            "TAGS": str(tmp_path / "tags"),
            "PODS": str(tmp_path / "pods.json"),
            **env,
        },
    )
    return done, sorted((tmp_path / "tags").read_text().splitlines())


# ── What the cleanup policy keeps ───────────────────────────────────────────────


def _policies() -> dict[str, str]:
    found = re.findall(
        r'^  cleanup_policies \{\n    id     = "([^"]+)"\n(.*?)^  \}', _TF, re.M | re.S
    )
    return dict(found)


def test_the_cleanup_policy_removes_what_no_deploy_engine_or_install_uses():
    policies = _policies()
    assert len(policies) == _TF.count("cleanup_policies {") == 3
    assert 'action = "DELETE"' in policies["remove-after-a-day"]
    assert 'older_than = "86400s"' in policies["remove-after-a-day"]
    assert 'action = "KEEP"' in policies["keep-in-use"]
    assert 'tag_prefixes = ["deployed-", "installed", "running-"]' in policies["keep-in-use"]
    assert 'action = "KEEP"' in policies["keep-newest"]
    assert "keep_count = 3" in policies["keep-newest"]
    assert "cleanup_policy_dry_run = false" in _TF


def test_every_tag_a_deploy_puts_on_an_image_is_one_the_policy_keeps():
    prefixes = re.search(r"tag_prefixes = (\[.*\])", _TF)
    assert prefixes is not None
    kept = tuple(json.loads(prefixes.group(1)))
    source = _LIB + "".join(
        (_REPO / "scripts" / name).read_text()
        for name in ("deploy-cloud.sh", "deploy-cloud-release.sh")
    )
    put = re.findall(r'(?<!\w)tag_image "[^"]*" "?([\w-]+)', source)
    assert len(put) == source.count("tag_image ") - source.count("# tag_image ") >= 4
    assert all(tag.startswith(kept) for tag in put), put


def test_a_deploy_keeps_the_images_of_the_last_three_deploys(tmp_path):
    built = [f"{_DEMO} {name} sha256:{name}" for name in ("a", "b", "c", "d")]
    body = "\n".join(f"keep_deployed_image {_DEMO}:{name}" for name in ("a", "b", "c", "d", "d"))
    done, tags = _run(tmp_path, body, built)
    assert done.returncode == 0, done.stderr
    # The second deploy of d moved nothing.
    assert tags == sorted(
        [
            *built,
            f"{_DEMO} deployed-1 sha256:d",
            f"{_DEMO} deployed-2 sha256:c",
            f"{_DEMO} deployed-3 sha256:b",
        ]
    )


def test_an_image_the_registry_does_not_hold_is_not_recorded_as_deployed(tmp_path):
    before = [f"{_DEMO} a sha256:a", f"{_DEMO} deployed-1 sha256:a"]
    done, _tags = _run(tmp_path, f"keep_deployed_image {_DEMO}:gone", before)
    assert done.returncode != 0
    assert f"cannot tag {_DEMO}:gone as deployed-1" in done.stderr


def test_a_running_engines_images_are_kept_however_old_and_an_ended_ones_are_let_go(tmp_path):
    before = [
        f"{_ENGINE} v1 sha256:e1",
        f"{_ENGINE} v2 sha256:e2",
        f"{_ENGINE} running-v2 sha256:e2",
        f"{_ZAYCHIK} v1 sha256:z1",
    ]
    # The second pod's images are from the registry engines were pinned to before this one.
    pods = [f"{_ENGINE}:v1", f"{_ZAYCHIK}:v1", "ghcr.io/o/provisa-trino-engine:v0"]
    done, tags = _run(tmp_path, "keep_running_engine_images", before, pods)
    assert done.returncode == 0, done.stderr
    assert tags == sorted(
        [
            f"{_ENGINE} v1 sha256:e1",
            f"{_ENGINE} running-v1 sha256:e1",
            f"{_ENGINE} v2 sha256:e2",
            f"{_ZAYCHIK} v1 sha256:z1",
            f"{_ZAYCHIK} running-v1 sha256:z1",
        ]
    )


@pytest.mark.parametrize(
    ("pods", "env", "message"),
    [
        (None, {}, "cannot list the engine pods of provisa-saas-engine"),
        ([], {"NO_CLUSTER": "1"}, "cannot read the engine cluster provisa-saas-engine"),
    ],
)
def test_engines_that_cannot_be_listed_stop_the_deploy_and_lose_no_tag(
    tmp_path, pods, env, message
):
    before = [f"{_ENGINE} running-v1 sha256:e1", f"{_ENGINE} v1 sha256:e1"]
    done, tags = _run(tmp_path, "keep_running_engine_images", before, pods, **env)
    assert done.returncode != 0
    assert message in done.stderr
    assert tags == before


def test_a_release_deploy_keeps_what_the_startup_scripts_install():
    pin = (_REPO / "scripts" / "deploy-cloud-release.sh").read_text()
    pin = pin[pin.index("pin_sandbox_release() {") :]
    pin = pin[: pin.index("\n}\n")]
    applied = pin.index("terraform apply")
    # Until the apply, the startup script on the VM still installs the release before.
    assert pin.index('keep_deployed_image "$DEMO_IMAGE_REPO:$TAG"') < applied
    assert applied < pin.index(
        "for name in provisa-demo $ENGINE_IMAGES; do "
        'tag_image "$IMAGE_REGISTRY/$name:$TAG" installed; done'
    )


# ── Who reads it ────────────────────────────────────────────────────────────────


def test_the_demo_server_reads_the_registry_as_its_own_account(tmp_path):
    """The command the VM is sent, run by this machine's shell with the VM's tools stubbed."""
    node = tmp_path / "node"
    node.mkdir()
    tools = {
        "sudo": 'exec "$@"',
        "gcloud": 'echo "gcloud $*" >> "$LOG"; echo signed-in > "$DOCKER_CONFIG/config.json"',
        "docker": 'echo "docker $* $(cat "$DOCKER_CONFIG/config.json") $DOCKER_CONFIG" >> "$LOG"',
    }
    for name, text in tools.items():
        (node / name).write_text(f"#!/bin/bash\n{text}\n")
        (node / name).chmod(0o755)
    log = tmp_path / "log"
    ssh = f'ssh_node() {{ echo "on $NODE" >> "$LOG"; PATH="{node}:$PATH" sh -c "$1"; }}'
    done, _tags = _run(tmp_path, f"{ssh}\npreflight_demo_image {_DEMO}:abc", LOG=str(log))
    assert done.returncode == 0, done.stderr
    on, sign_in, inspect = log.read_text().splitlines()
    assert on == "on provisa-saas-sandbox"
    assert sign_in == "gcloud auth configure-docker us-central1-docker.pkg.dev --quiet"
    *read, config = inspect.split()
    assert " ".join(read) == f"docker manifest inspect {_DEMO}:abc signed-in"
    # Nothing of the sign-in is left on the VM.
    assert not Path(config).exists()


@pytest.mark.parametrize("broken", ["gcloud", "docker"])
def test_a_demo_image_its_server_cannot_read_is_refused_by_name(tmp_path, broken):
    node = tmp_path / "node"
    node.mkdir()
    for name in ("sudo", "gcloud", "docker"):
        text = 'exec "$@"' if name == "sudo" else f"exit {int(name == broken)}"
        (node / name).write_text(f"#!/bin/bash\n{text}\n")
        (node / name).chmod(0o755)
    ssh = f'ssh_node() {{ PATH="{node}:$PATH" sh -c "$1"; }}'
    done, _tags = _run(tmp_path, f"{ssh}\npreflight_demo_image {_DEMO}:abc")
    assert done.returncode != 0
    assert f"{_DEMO}:abc is not on the registry as provisa-saas-sandbox reads it" in done.stderr
    assert ("docker cannot sign in to" in done.stderr) == (broken == "gcloud")


def _resource(text: str, kind: str, name: str) -> str:
    body = text[text.index(f'resource "{kind}" "{name}" {{') :]
    return body[: body.index("\n}\n")]


def test_terraform_lets_each_node_read_and_a_deploy_ask_as_an_engine_node():
    reader = _resource(_TF, "google_artifact_registry_repository_iam_member", "node_reader")
    assert '"roles/artifactregistry.reader"' in reader
    assert "${google_service_account.provisa.email}" in reader
    assert '"roles/artifactregistry.reader",' in _resource(
        _GKE, "google_project_iam_member", "engine_node"
    )
    check = _resource(_TF, "google_service_account_iam_member", "engine_image_check")
    assert "google_service_account.engine_node.name" in check
    assert '"roles/iam.serviceAccountTokenCreator"' in check
    account = re.search(
        r'account_id +=[ ]"([^"]+)"', _resource(_GKE, "google_service_account", "engine_node")
    )
    assert account is not None
    assert f'ENGINE_NODE_ACCOUNT="{account.group(1)}@$PROJECT.iam.gserviceaccount.com"' in _LIB


# ── Who pushes ──────────────────────────────────────────────────────────────────


def _jobs(workflow: str) -> dict:
    return yaml.safe_load((_WORKFLOWS / workflow).read_text())["jobs"]


@pytest.mark.parametrize(
    ("workflow", "job"),
    [("docker-image.yml", "image"), ("release-publish.yml", "publish-cloud-images")],
)
def test_a_workflow_pushes_with_the_identity_terraform_lets_in_and_no_key(workflow, job):
    body = _jobs(workflow)[job]
    assert body["permissions"]["id-token"] == "write"
    [sign_in] = [s for s in body["steps"] if "google-github-actions/auth" in s.get("uses", "")]
    given = sign_in["with"]
    pool = re.search(r'workload_identity_pool_id = "([^"]+)"', _TF)
    provider = re.search(r'workload_identity_pool_provider_id = "([^"]+)"', _TF)
    account = re.search(
        r'account_id +=[ ]"([^"]+)"', _resource(_TF, "google_service_account", "image_push")
    )
    assert pool is not None and provider is not None and account is not None
    assert given["workload_identity_provider"].endswith(
        f"/locations/global/workloadIdentityPools/{pool.group(1)}/providers/{provider.group(1)}"
    )
    assert given["service_account"] == (
        f"{account.group(1)}@provisa-test-473.iam.gserviceaccount.com"
    )
    assert "credentials_json" not in given
    [login] = [
        s for s in body["steps"] if s.get("with", {}).get("registry") == _REGISTRY.split("/")[0]
    ]
    assert login["with"]["password"] == "${{ steps.gcp.outputs.access_token }}"
    assert body["steps"].index(sign_in) < body["steps"].index(login)


def test_only_this_repositorys_runs_can_push_and_only_to_this_registry():
    provider = _resource(_TF, "google_iam_workload_identity_pool_provider", "github")
    assert "attribute_condition = \"assertion.repository == '${var.github_repo}'\"" in provider
    grant = _resource(_TF, "google_service_account_iam_member", "image_push")
    assert "/attribute.repository/${var.github_repo}" in grant
    # On the one repository, not on the project.
    push = _resource(_TF, "google_artifact_registry_repository_iam_member", "image_push")
    assert '"roles/artifactregistry.writer"' in push
    assert "google_project_iam_member" not in _TF


def test_a_release_copies_its_demo_and_engine_images_to_the_clouds_registry():
    jobs = _jobs("release-publish.yml")
    job = jobs["publish-cloud-images"]
    assert job["if"] == "inputs.publish"
    assert set(job["needs"]) == {"publish-engine-image", "publish-zaychik-image"}
    assert job["strategy"]["matrix"]["image"] == [
        "provisa-demo",
        "provisa-trino-engine",
        "provisa-zaychik",
    ]
    copy = next(s for s in job["steps"] if s.get("name") == "Copy the image")
    ref = "${{ matrix.image }}:${{ inputs.version }}"
    assert f'--tag "{_REGISTRY}/{ref}"' in copy["run"]
    assert f'"ghcr.io/simpleishard-llc/{ref}"' in copy["run"]
    assert "--prefer-index=false" in copy["run"]
    # The demo image is on GitHub before this leg starts.
    assert "publish-demo-image" in _jobs("build-dmg.yml")["publish"]["needs"]


def test_a_commits_demo_image_is_one_version_for_the_policy_to_count():
    build = next(
        s
        for s in _jobs("docker-image.yml")["image"]["steps"]
        if s.get("name", "").startswith("Build the demo image")
    )
    assert "--provenance=false" in build["run"]
