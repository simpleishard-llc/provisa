# Copyright (c) 2026 Kenneth Stott
# Canary: 4349c7fb-e1fd-4f4b-8b87-28f59e954a56
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every job that starts containers of its own pulls Docker Hub images through a registry mirror
that needs no account.

CI run 49896646439 lost its core, isolated and bench integration lanes to Docker Hub refusing
anonymous pulls (429 from auth.docker.io, "authentication required") before any test ran. The
lane workflow (lane.yml) and the integration-suite-lanes.yml jobs that keep steps of their own
(cluster, warehouse, salesforce, athena, servicenow, microsoft_365, google_workspace) and the job
that builds the zaychik image all run one shared action, .github/actions/dockerhub-mirror.
"""

from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"
ACTION = REPO / ".github" / "actions" / "dockerhub-mirror" / "action.yml"
USES = "./.github/actions/dockerhub-mirror"
_STEP = "Docker Hub registry mirror"

# Steps that load, build or pull an image, or start containers: the mirror restarts the daemon,
# so it runs before each of them.
_IMAGE_STEPS = (
    "Restore the zaychik image",
    "Prepare",
    "Install minikube and helm",
    "Tag the zaychik image the chart deploys",
    "Build the provisa image",
    "Run lane",
)

# integration-suite-lanes.yml jobs that keep steps of their own and start containers, and the job
# that builds the zaychik image from Docker Hub base images.
_SUITE_JOBS = (
    "cluster",
    "warehouse",
    "salesforce",
    "athena",
    "servicenow",
    "microsoft_365",
    "google_workspace",
    "trino-plugins",
)


def _steps(workflow: str, job: str) -> list[dict]:
    doc = yaml.safe_load((WORKFLOWS / workflow).read_text())
    return doc["jobs"][job]["steps"]


def _name(step: dict) -> str | None:
    return step.get("name") or step.get("uses")


def _mirror_index(steps: list[dict], where: str) -> int:
    hits = [i for i, s in enumerate(steps) if s.get("uses") == USES]
    assert len(hits) == 1, f"{where} runs {USES} {len(hits)} times, want once"
    step = steps[hits[0]]
    assert step.get("name") == _STEP, f"{where}: the mirror step is named {step.get('name')!r}"
    assert "if" not in step, f"{where}: the mirror step is conditional"
    return hits[0]


def _assert_before_images(steps: list[dict], where: str) -> None:
    mirror = _mirror_index(steps, where)
    checkout = next(
        i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout < mirror, f"{where}: the local action needs the checkout before it"
    for i, step in enumerate(steps):
        name = _name(step) or ""
        loads = name in _IMAGE_STEPS or "zaychik-image" in str(step.get("uses", ""))
        if loads:
            assert mirror < i, f"{where}: {_STEP!r} must run before {name!r}"


def test_action_configures_mirror_gcr_io_for_the_daemon():
    doc = yaml.safe_load(ACTION.read_text())
    assert doc["runs"]["using"] == "composite"
    run = "\n".join(s["run"] for s in doc["runs"]["steps"])
    assert '"registry-mirrors" = ["https://mirror.gcr.io"]' in run
    assert "/etc/docker/daemon.json" in run
    assert "systemctl restart docker" in run
    # The step proves the daemon took it, and fails by name when it did not.
    assert "RegistryConfig.Mirrors" in run
    assert "exit 1" in run


def test_action_adds_no_credential():
    text = ACTION.read_text()
    assert "secrets." not in text
    assert "docker login" not in text
    assert "login-action" not in text
    assert "inputs:" not in text


def test_lane_runs_the_mirror_before_every_image_load_or_pull():
    steps = _steps("lane.yml", "lane")
    _assert_before_images(steps, "lane.yml:lane")
    for name in (
        "Restore the zaychik image",
        "Prepare",
        "Run lane",
    ):
        assert name in [_name(s) for s in steps], f"lane.yml has no step named {name!r}"


@pytest.mark.parametrize("job", _SUITE_JOBS)
def test_suite_job_with_its_own_steps_runs_the_mirror_first(job):
    _assert_before_images(
        _steps("integration-suite-lanes.yml", job), f"integration-suite-lanes.yml:{job}"
    )


def test_every_suite_job_that_runs_a_lane_of_its_own_is_covered():
    doc = yaml.safe_load((WORKFLOWS / "integration-suite-lanes.yml").read_text())
    own = {
        job
        for job, body in doc["jobs"].items()
        if "uses" not in body and any(_name(s) == "Run lane" for s in body.get("steps") or [])
    }
    assert own <= set(_SUITE_JOBS), sorted(own - set(_SUITE_JOBS))


# The Docker Image workflow builds the app image and starts every demo's stores in it: run
# 52038646225 lost "Prepare and export every demo template in the app image" to Docker Hub
# answering "502 Bad Gateway" for mongo:7 (the reviews demo's store), pulled with no mirror.
_DOCKER_IMAGE_STEPS = (
    "Build the app image (linux/amd64, not pushed)",
    "Prepare and export every demo template in the app image",
    "Build the demo image (linux/amd64, not pushed)",
    "Every demo opens in the demo image",
)


def test_docker_image_job_runs_the_mirror_before_it_builds_or_starts_stores():
    steps = _steps("docker-image.yml", "image")
    where = "docker-image.yml:image"
    mirror = _mirror_index(steps, where)
    names = [_name(s) for s in steps]
    checkout = next(
        i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout < mirror, f"{where}: the local action needs the checkout before it"
    for name in _DOCKER_IMAGE_STEPS:
        assert name in names, f"{where} has no step named {name!r}"
        assert mirror < names.index(name), f"{where}: {_STEP!r} must run before {name!r}"
