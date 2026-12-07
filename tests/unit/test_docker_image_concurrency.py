# Copyright (c) 2026 Kenneth Stott
# Canary: 8c9a70bb-d1ae-4dfb-a2d9-dda3edf4dce2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A docker-image.yml run on main is never cancelled by a newer push (REQ-2006).

The run takes about 50 minutes and main takes a push every 10-20, so with cancel-in-progress on
main every run was cancelled before its publish step and provisa-demo:<sha> was never pushed.
Branch and dispatch runs of other refs keep cancel-in-progress."""

from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "docker-image.yml"


def _concurrency() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())["concurrency"]


def test_runs_are_grouped_per_ref():
    assert _concurrency()["group"] == "docker-image-${{ github.ref }}"


def test_a_main_run_is_never_cancelled_and_other_refs_still_are():
    # The expression is false exactly on refs/heads/main and true on every other ref.
    assert _concurrency()["cancel-in-progress"] == "${{ github.ref != 'refs/heads/main' }}"
