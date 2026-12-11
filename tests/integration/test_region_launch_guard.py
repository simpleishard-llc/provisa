# Copyright (c) 2026 Kenneth Stott
# Canary: 62c3f33f-815a-4972-a3b9-69a562233279
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The integration lane fails, by name, a test that leaves the process launch or the process mode
changed (tests/region_launch.py ``_no_test_leaves_the_launch_changed`` and
``_no_test_leaves_the_process_mode_changed``), and puts them back."""

# Requirements: REQ-1916, REQ-1922

from __future__ import annotations

import pytest

from provisa.core import process_mode
from tests.region_launch import launch_state

pytest_plugins = ("pytester",)

pytestmark = [pytest.mark.integration]

# A lane of its own that takes the guard as tests/integration/conftest.py does.
_CONFTEST = "from tests.region_launch import _no_test_leaves_the_launch_changed  # noqa: F401\n"

_TESTS = """
from provisa.core import process_region
from tests.region_launch import EU_US, kept_launch


def test_leaves_the_launch_changed():
    process_region.bind_launch(EU_US, requested="eu")


def test_binds_through_kept_launch():
    with kept_launch() as bind:
        bind(EU_US, requested="us")
"""


def test_this_lane_runs_the_guard(request: pytest.FixtureRequest):
    assert "_no_test_leaves_the_launch_changed" in request.fixturenames


def test_a_test_that_leaves_the_launch_changed_fails_by_name(pytester: pytest.Pytester):
    before = launch_state()
    pytester.makeconftest(_CONFTEST)
    pytester.makepyfile(test_launch=_TESTS)

    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:xdist")

    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*ERROR at teardown of test_leaves_the_launch_changed*",
            "*the test left the process launch changed*",
        ]
    )
    assert "ERROR at teardown of test_binds_through_kept_launch" not in result.stdout.str()
    # The guard put the launch back: the next test is not judged by the one that changed it.
    assert launch_state() == before


# A lane of its own that takes the mode guard as tests/integration/conftest.py does.
_MODE_CONFTEST = (
    "from tests.region_launch import _no_test_leaves_the_launch_changed  # noqa: F401\n"
    "from tests.region_launch import _no_test_leaves_the_process_mode_changed  # noqa: F401\n"
)

_MODE_TESTS = """
from provisa.core import process_mode
from tests.region_launch import EU_US, kept_launch


def test_leaves_the_mode_changed():
    process_mode.set_mode(process_mode.COORDINATOR)


def test_sets_the_mode_through_kept_launch():
    with kept_launch() as bind:
        process_mode.set_mode(process_mode.QUERY)
        bind(EU_US, requested="us")
"""


def test_this_lane_runs_the_mode_guard(request: pytest.FixtureRequest):
    assert "_no_test_leaves_the_process_mode_changed" in request.fixturenames


def test_a_test_that_leaves_the_mode_changed_fails_by_name(pytester: pytest.Pytester):
    before = process_mode.mode()
    pytester.makeconftest(_MODE_CONFTEST)
    pytester.makepyfile(test_mode=_MODE_TESTS)

    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:xdist")

    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*ERROR at teardown of test_leaves_the_mode_changed*",
            "*the test left the process mode changed*",
        ]
    )
    assert "ERROR at teardown of test_sets_the_mode_through_kept_launch" not in result.stdout.str()
    # The guard put the mode back: the next test is not judged by the one that changed it.
    assert process_mode.mode() == before
