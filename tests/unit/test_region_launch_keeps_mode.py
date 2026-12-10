# Copyright (c) 2026 Kenneth Stott
# Canary: 8351d390-7508-4015-b5d5-4a945106870d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""tests/region_launch.py puts the process mode back with the rest of the launch: a test that sets
a mode inside ``kept_launch`` or ``region_launch`` leaves no later test running in it."""

# Requirements: REQ-1916

from __future__ import annotations

import pytest

from provisa.core import process_mode
from tests.region_launch import EU_US, kept_launch, launch_state

pytest_plugins = ("pytester",)


def test_kept_launch_puts_the_mode_back():
    before = process_mode.mode()
    launch_before = launch_state()
    with kept_launch() as bind:
        process_mode.set_mode(process_mode.COORDINATOR)
        bind(EU_US, requested="eu")
        assert process_mode.mode() == process_mode.COORDINATOR
    assert process_mode.mode() == before
    assert launch_state() == launch_before


def test_kept_launch_puts_the_mode_back_when_the_body_raises():
    before = process_mode.mode()
    with pytest.raises(RuntimeError, match="body failed"):
        with kept_launch():
            process_mode.set_mode(process_mode.QUERY)
            raise RuntimeError("body failed")
    assert process_mode.mode() == before


def test_region_launch_puts_the_mode_back(pytester: pytest.Pytester):
    before = process_mode.mode()
    pytester.makeconftest("from tests.region_launch import region_launch  # noqa: F401\n")
    pytester.makepyfile(
        test_mode="""
from provisa.core import process_mode
from tests.region_launch import EU_US


def test_sets_a_mode(region_launch):
    process_mode.set_mode(process_mode.COORDINATOR)
    region_launch(EU_US, requested="us")


def test_the_next_test_runs_in_the_mode_found(region_launch):
    assert process_mode.mode() == %r
"""
        % before
    )

    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:xdist")

    result.assert_outcomes(passed=2)
    assert process_mode.mode() == before
