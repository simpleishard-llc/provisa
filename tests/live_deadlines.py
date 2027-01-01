# Copyright (c) 2026 Kenneth Stott
# Canary: 19cf04b0-6a29-4049-a622-e2d0d4880d18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A test ends every request it begins (REQ-1905).

A request's deadline is live in the whole process until the request ends: its expiry cancels
statements and raises in the thread that holds it, and a stopping process ends every live one
(``request_deadline.expire_all``). One left live by a test is another test's: it is counted, and
cut, wherever that test runs next in the same worker, far from what left it. So the test that
leaves one fails, by name.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from provisa.core.request_deadline import Deadline

#: How long a request still running when its test returns has to end by itself. An in-process
#: client has its answer before the request's own thread has left the deadline's scope. Waited
#: only while a deadline is live, so a test that left none waits for nothing.
ENDS_WITHIN_S = 5.0


def live_deadlines() -> list[Deadline]:
    """Every deadline in this process whose request has not ended."""
    module = sys.modules.get("provisa.core.request_deadline")
    if module is None:
        return []
    with module._live_lock:
        known = list(module._live)
    return [dl for dl in known if not dl._stopped]


def end_those_left(before: list[Deadline], within: float = ENDS_WITHIN_S) -> list[str]:
    """What each deadline live now and not in ``before`` was for, once those requests have had
    ``within`` seconds to end. Each is ended here, so it is reported once and reaches no other
    test. One whose scope this thread was left in has passed or will: its raise into the thread is
    kept out of this, which would end with it and name nothing."""
    module = sys.modules.get("provisa.core.request_deadline")
    if module is None:
        return []
    until = time.monotonic() + within
    shield = module.shielded()
    with shield.lock:
        shield.settle()
        while left := [dl for dl in live_deadlines() if dl not in before]:
            if time.monotonic() >= until:
                break
            time.sleep(0.01)
        for dl in left:
            dl.stop()
    return [f"{dl.transport or 'a budget'} ({dl.timeout:g}s)" for dl in left]


@pytest.fixture(autouse=True)
def _no_test_leaves_a_request_live(request: pytest.FixtureRequest) -> Iterator[None]:
    before = live_deadlines()
    yield
    left = end_those_left(before)
    if left:
        pytest.fail(
            f"{request.node.nodeid} left {len(left)} request deadline(s) live: {', '.join(left)}. "
            "End the request where it was begun: close the session, close the stream, or stop() "
            "the deadline.",
            pytrace=False,
        )
