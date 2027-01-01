# Copyright (c) 2026 Kenneth Stott
# Canary: 81085b7a-32ec-4af1-a169-786c415cc924
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Test files outside tests/ (the Python SDK's, the client's, bench/) never use the compose stack
tests/conftest.py provisions: a run of them with tests/unit provisions no Docker stack (a run that
did ended every xdist worker before the first test: run 52519590754)."""

# Requirements: REQ-1984
from __future__ import annotations

import os
import subprocess  # nosec B404 -- runs this interpreter's own pytest
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.conftest import _needs_shared_stack

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


def _item(path: Path):
    return SimpleNamespace(path=path, get_closest_marker=lambda name: None)


def test_sdk_tests_with_unit_tests_need_no_stack():
    items = [
        _item(ROOT / "tests" / "unit" / "test_x.py"),
        _item(ROOT / "provisa-sdk" / "python" / "tests" / "test_typing.py"),
    ]
    assert _needs_shared_stack(items) is False


def test_integration_tests_still_need_the_stack():
    assert _needs_shared_stack([_item(ROOT / "tests" / "integration" / "test_x.py")]) is True


@pytest.mark.parametrize(
    "outside",
    [
        "bench/beaver/test_beaver_trial.py",
        "provisa-client/tests/test_client.py",
        "provisa-notebook/tests/test_build.py",
        "scripts/conformance/flightsql/tests/test_query.py",
    ],
)
def test_files_outside_tests_with_unit_tests_need_no_stack(outside):
    assert (ROOT / outside).is_file()
    unit = _item(ROOT / "tests" / "unit" / "test_x.py")
    assert _needs_shared_stack([_item(ROOT / outside), unit]) is False


def test_an_integration_test_beside_a_file_outside_tests_still_needs_the_stack():
    items = [
        _item(ROOT / "bench" / "beaver" / "test_beaver_trial.py"),
        _item(ROOT / "tests" / "integration" / "test_x.py"),
    ]
    assert _needs_shared_stack(items) is True


def test_a_session_of_a_bench_file_and_a_unit_file_collects_on_a_runner():
    """The failing session itself, in one process: under xdist the reason a worker's session ended
    is not printed. On a runner the stack's plugin jars are not downloaded, so a session that asks
    for the stack is refused at the end of collection."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    done = subprocess.run(  # nosec B603 -- fixed arguments
        [
            sys.executable, "-m", "pytest", "--collect-only", "-q", "--no-cov",
            "-p", "no:cacheprovider", "bench/beaver/test_beaver_trial.py", __file__,
        ],
        cwd=ROOT,
        env={**env, "GITHUB_ACTIONS": "true"},
        capture_output=True,
        text=True,
        check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
