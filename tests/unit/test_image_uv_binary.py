# Copyright (c) 2026 Kenneth Stott
# Canary: b58426d0-4556-4ac9-ae2f-b392035810c8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The images carry the uv executable that code sources build with (REQ-1993,
provisa/runtime_deps/code_runtimes.py uv_executable: ``uv.find_uv_bin()``).

Release 515's image had none: the installer stage copied a build-tool uv to /usr/local/bin/uv,
pip then installed the uv wheel, whose executable lands at the same path, and the stage's
cleanup ``rm -rf /usr/local/bin/uv`` deleted it. Every code source failed to build with
UvNotFound.

- The build-tool uv lives outside every directory find_uv_bin searches, and the cleanup removes
  only that copy, never /usr/local/bin/uv.
- The final stage runs ``find_uv_bin()``, so an image without the executable is never built.
- The Docker Image workflow runs uv inside the built image."""

from __future__ import annotations

import re

import pytest
import yaml

from tests.unit.test_dockerfile_copy_sources import REPO, _instructions

pytestmark = pytest.mark.unit

DOCKERFILES = ("Dockerfile", "Dockerfile.dev")
WHEEL_UV = "/usr/local/bin/uv"
FIND_UV_CHECK = "from uv import find_uv_bin; find_uv_bin()"


def _final_stage(dockerfile: str) -> list[str]:
    instructions = _instructions(dockerfile)
    start = max(i for i, ins in enumerate(instructions) if ins.upper().startswith("FROM "))
    return instructions[start:]


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_the_build_tool_uv_is_not_copied_to_the_path_the_uv_wheel_installs_to(dockerfile):
    copies = [
        ins.split()[-1]
        for ins in _instructions(dockerfile)
        if ins.upper().startswith("COPY ") and "astral-sh/uv" in ins
    ]
    assert copies, f"{dockerfile} copies no build-tool uv"
    assert WHEEL_UV not in copies, (
        f"{dockerfile} copies the build-tool uv to {WHEEL_UV}, where the uv wheel's executable "
        "lands; the cleanup that removes the build tool then removes the wheel's executable"
    )


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_no_instruction_removes_the_uv_wheel_executable(dockerfile):
    removals = [
        ins
        for ins in _instructions(dockerfile)
        if ins.upper().startswith("RUN ")
        and re.search(r"\brm\b[^&;]*" + re.escape(WHEEL_UV) + r"(\s|$)", ins)
    ]
    assert not removals, f"{dockerfile} removes {WHEEL_UV}: {removals}"


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_the_final_stage_fails_the_build_when_find_uv_bin_finds_nothing(dockerfile):
    runs = [ins for ins in _final_stage(dockerfile) if ins.upper().startswith("RUN ")]
    assert any(FIND_UV_CHECK in ins for ins in runs), (
        f'{dockerfile}\'s final stage never runs `python -c "{FIND_UV_CHECK}"`'
    )


def test_the_docker_image_workflow_runs_uv_inside_the_built_image():
    workflow = yaml.safe_load((REPO / ".github/workflows/docker-image.yml").read_text())
    runs = [step.get("run", "") for step in workflow["jobs"]["image"]["steps"]]
    assert any(
        "provisa/provisa:ci" in run and "find_uv_bin" in run and "--version" in run for run in runs
    ), "the Docker Image workflow never runs the image's uv"
