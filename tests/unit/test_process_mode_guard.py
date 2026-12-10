# Copyright (c) 2026 Kenneth Stott
# Canary: 7bac3907-0499-4fda-86f5-f222c6a0c252
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The unit lane fails, by name, a test that leaves the process mode changed
(tests/unit/conftest.py ``_no_test_leaves_the_process_mode_changed``), and puts the mode back."""

# Requirements: REQ-1916

from __future__ import annotations

import pytest

from provisa.core import process_mode

pytest_plugins = ("pytester",)

# A lane of its own that takes the guard as tests/unit/conftest.py runs it.
_CONFTEST = (
    "from tests.unit.conftest import _no_test_leaves_the_process_mode_changed  # noqa: F401\n"
)

_TESTS = """
from provisa.core import process_mode


def test_leaves_the_mode_changed():
    process_mode.set_mode(process_mode.COORDINATOR)


def test_puts_the_mode_back():
    was = process_mode.mode()
    process_mode.set_mode(process_mode.QUERY)
    process_mode.set_mode(was)
"""


def test_this_lane_runs_the_guard(request: pytest.FixtureRequest):
    assert "_no_test_leaves_the_process_mode_changed" in request.fixturenames


def test_a_test_that_leaves_the_mode_changed_fails_by_name(pytester: pytest.Pytester):
    before = process_mode.mode()
    pytester.makeconftest(_CONFTEST)
    pytester.makepyfile(test_mode=_TESTS)

    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:xdist")

    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*ERROR at teardown of test_leaves_the_mode_changed*",
            "*the test left the process mode changed*",
        ]
    )
    assert "ERROR at teardown of test_puts_the_mode_back" not in result.stdout.str()
    # The guard put the mode back: the next test is not judged by the one that changed it.
    assert process_mode.mode() == before
