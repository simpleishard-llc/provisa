# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3f1c9a7e-5d2b-4e8a-9c61-7b0d4a2e8f53
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A newer run on main or a release branch never cancels the Unit Tests run before it.

Every landing pushed main, and each push started Unit Tests then. With cancel-in-progress true on every ref, each push cancelled the
running Unit Tests on main, so twenty main runs in a row finished as cancelled and the lander's
ratchet, which compares a branch against main's newest finished run, had no recent baseline. Runs
on main and release/* are let finish; on any other ref a newer push still supersedes the old run.
"""

from pathlib import Path

import pytest
import yaml

_WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"

_EXPECTED = (
    "${{ github.ref != 'refs/heads/main' && !startsWith(github.ref, 'refs/heads/release/') }}"
)


@pytest.mark.parametrize(
    ("workflow", "group"),
    [
        ("unit-tests.yml", "unit-tests-${{ github.ref }}"),
        ("ui-unit-tests.yml", "ui-unit-tests-${{ github.ref }}"),
    ],
)
def test_main_and_release_runs_are_never_cancelled_by_a_newer_push(
    workflow: str, group: str
) -> None:
    concurrency = yaml.safe_load((_WORKFLOWS / workflow).read_text())["concurrency"]
    assert concurrency["group"] == group
    assert concurrency["cancel-in-progress"] == _EXPECTED
