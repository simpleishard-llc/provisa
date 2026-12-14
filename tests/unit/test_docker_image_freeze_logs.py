# Copyright (c) 2026 Kenneth Stott
# Canary: eb2c5c72-63e1-4f5d-afcd-4f3629d19513
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: a Docker Image run whose tier stood still keeps the tier's log, green or red: the
stacks written there are what says why, and a green run's were deleted with its runner."""

# Requirements: REQ-2006

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from provisa.api.demo_tier_watch import FROZE

pytestmark = pytest.mark.unit

_WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "docker-image.yml"


def _steps() -> list[dict]:
    return yaml.safe_load(_WORKFLOW.read_text())["jobs"]["image"]["steps"]


def _froze_step() -> dict:
    return next(step for step in _steps() if step.get("id") == "froze")


def _answered(temp: Path) -> str:
    """What the workflow's own script answers for the runner directory ``temp``."""
    output = temp / "output"
    output.touch()
    subprocess.run(
        ["bash", "-c", _froze_step()["run"]],
        env={**os.environ, "RUNNER_TEMP": str(temp), "GITHUB_OUTPUT": str(output)},
        check=True,
        capture_output=True,
    )
    return output.read_text()


@pytest.mark.parametrize("where", ["demo-open", "demo-open/regions-us"])
def test_a_freeze_of_either_tier_is_seen(tmp_path, where):
    (tmp_path / where).mkdir(parents=True)
    (tmp_path / where / FROZE).write_text("the tier has not answered for 5s\n")
    assert _answered(tmp_path) == "seen=true\n"


def test_no_freeze_is_seen_when_none_was_recorded_or_the_demos_were_never_opened(tmp_path):
    assert _answered(tmp_path) == ""
    (tmp_path / "demo-open").mkdir()
    (tmp_path / "demo-open" / "open.log").write_text("INFO: started\n")
    assert _answered(tmp_path) == ""


def test_the_logs_are_kept_on_a_failure_or_a_freeze():
    steps = _steps()
    keep = next(step for step in steps if step.get("name", "").startswith("Keep the preparing"))
    assert keep["if"] == "failure() || steps.froze.outputs.seen == 'true'"
    # A step with no status function in its condition is skipped once a step before it failed.
    assert _froze_step()["if"] == "${{ !cancelled() }}"
    assert steps.index(_froze_step()) < steps.index(keep)
    kept = keep["with"]["path"].splitlines()
    for tier in ("demo-open", "demo-open/regions-*"):
        for name in ("open.log", FROZE):
            assert f"${{{{ runner.temp }}}}/{tier}/{name}" in kept
