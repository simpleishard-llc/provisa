# Copyright (c) 2026 Kenneth Stott
# Canary: 4349c7fb-e1fd-4f4b-8b87-28f59e954a56
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The lane workflow pulls Docker Hub images through a registry mirror that needs no account.

CI run 49896646439 lost its core, isolated and bench integration lanes to Docker Hub refusing
anonymous pulls (429 from auth.docker.io, "authentication required") before any test ran.
"""

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
LANE = REPO / ".github" / "workflows" / "lane.yml"
_STEP = "Docker Hub registry mirror"


def _lane_steps() -> list[dict]:
    doc = yaml.safe_load(LANE.read_text())
    return doc["jobs"]["lane"]["steps"]


def _index(steps: list[dict], name: str) -> int:
    names = [s.get("name") for s in steps]
    assert name in names, f"lane.yml has no step named {name!r}"
    return names.index(name)


def test_lane_configures_mirror_gcr_io_for_the_daemon():
    steps = _lane_steps()
    run = steps[_index(steps, _STEP)]["run"]
    assert '"registry-mirrors" = ["https://mirror.gcr.io"]' in run
    assert "/etc/docker/daemon.json" in run
    assert "systemctl restart docker" in run
    # The step proves the daemon took it, and fails by name when it did not.
    assert "RegistryConfig.Mirrors" in run
    assert "exit 1" in run


def test_mirror_is_unconditional():
    steps = _lane_steps()
    assert "if" not in steps[_index(steps, _STEP)]


def test_mirror_comes_before_every_image_load_or_pull():
    steps = _lane_steps()
    mirror = _index(steps, _STEP)
    for name in (
        "Restore images",
        "Load images",
        "Restore the zaychik image",
        "Prepare",
        "Run lane",
    ):
        assert mirror < _index(steps, name), f"{_STEP!r} must run before {name!r}"


def test_mirror_adds_no_credential():
    steps = _lane_steps()
    step = steps[_index(steps, _STEP)]
    text = yaml.safe_dump(step)
    assert "secrets." not in text
    assert "docker login" not in text
    assert "login-action" not in text
