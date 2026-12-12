# Copyright (c) 2026 Kenneth Stott
# Canary: 075ded92-3af4-4871-afb3-58d5af6d8f5c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The check that no unit test leaves a request deadline live (tests/live_deadlines.py)."""

# Requirements: REQ-1905

from __future__ import annotations

import threading

from provisa.core import request_deadline
from tests.live_deadlines import end_those_left, live_deadlines


def test_a_request_left_live_is_named_and_ended():
    before = live_deadlines()
    left = request_deadline.open_request("pgwire")
    assert end_those_left(before, within=0.0) == [f"pgwire ({left.timeout:g}s)"]
    assert end_those_left(before, within=0.0) == []
    assert left.expire("the test is over") is False, "it was reported and left live"


def test_a_deadline_that_expired_is_still_live_until_its_request_ends():
    before = live_deadlines()
    left = request_deadline.Deadline(30.0)
    assert left.expire("the test is over")
    assert end_those_left(before, within=0.0) == ["a budget (30s)"]


def test_a_request_that_ended_is_not_named():
    before = live_deadlines()
    with request_deadline.within(30.0):
        pass
    request_deadline.open_request("bolt").stop()
    assert end_those_left(before, within=0.0) == []


def test_one_live_before_the_test_is_not_the_tests():
    held = request_deadline.Deadline(30.0)
    try:
        assert end_those_left(live_deadlines(), within=0.0) == []
        assert held.expire("the test is over"), "a deadline the test did not begin was ended"
    finally:
        held.stop()


def test_a_request_about_to_end_by_itself_is_given_the_time():
    before = live_deadlines()
    ending = request_deadline.Deadline(30.0)
    thread = threading.Timer(0.05, ending.stop)
    thread.start()
    assert end_those_left(before, within=30.0) == []
    thread.join()
