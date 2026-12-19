# Copyright (c) 2026 Kenneth Stott
# Canary: 3b6c1b48-6bb3-4b9d-bdca-36d55593a05b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A run cut short after its task finished leaves its connection loop usable (REQ-1882, REQ-1905).

The request deadline's watchdog raises into the request's thread until the request's scope ends,
so the raise can land in the event loop's own machinery after the request's task has finished,
while the loop's stop for that task is still queued. Connection loops are pooled: the next run on
the loop, another request's, must not be stopped by that queued stop."""

# Requirements: REQ-1882, REQ-1905

from __future__ import annotations

import asyncio

import pytest

from provisa.core.connection_loop import connection_loop


def _cut() -> None:
    # A raise the loop does not swallow, landing in the loop after the task has finished. Its
    # handles only let SystemExit and KeyboardInterrupt through; the watchdog's raise lands
    # outside any handle.
    raise KeyboardInterrupt


async def _finishes_then_cut() -> None:
    asyncio.get_running_loop().call_soon(_cut)


async def _sleeps_then_answers() -> int:
    await asyncio.sleep(0)
    return 42


def test_the_next_run_on_a_loop_cut_after_its_task_finished_completes():
    with connection_loop() as request_thread:
        with pytest.raises(KeyboardInterrupt):
            request_thread.run(_finishes_then_cut())
        assert request_thread.run(_sleeps_then_answers()) == 42
