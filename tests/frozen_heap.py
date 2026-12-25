# Copyright (c) 2026 Kenneth Stott
# Canary: 68b29ffb-b126-4bcb-a150-e3c9ed8e7a18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The heap of a test that bounds a time, as a ready worker of the product holds it."""

from __future__ import annotations

import gc
import math
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager


@contextmanager
def heap_frozen_as_a_ready_worker_freezes_it() -> Iterator[None]:
    """A worker freezes what its boot built before it serves (app_startup, REQ-1911), so a full
    collection walks only what serving allocates. Here the heap is what collecting thousands of
    tests and running the earlier ones left: unfrozen, one full collection that came due in the
    measured window walked all of it, and its time was counted as the measured code's. What that
    code allocates is still collected and counted."""
    gc.freeze()
    try:
        yield
    finally:
        gc.unfreeze()


def cpu_costs(run: Callable[[int], object], small: int, large: int, times: float) -> list[float]:
    """The CPU seconds ``run(small)`` and ``run(large)`` take this thread: the work done, not the
    wall clock, which also counts what other test workers and processes take from a shared runner
    (Unit run 51536717420 measured 3.17 times on wall clock for a text twice as long, whose hiding
    takes twice the CPU). A neighbour on the same core slows the CPU as well, for one read or a few,
    so while ``large`` costs over ``times`` as much as ``small`` both are run again, three times at
    most, and the least of each is what it costs: work that grows faster than its input does so
    every time. ``run`` builds its own input, so nothing kept of an earlier read spares it work."""
    least = [math.inf, math.inf]
    gc.collect()
    with heap_frozen_as_a_ready_worker_freezes_it():
        for _ in range(3):
            for i, n in enumerate((small, large)):
                start = time.thread_time()
                run(n)
                least[i] = min(least[i], time.thread_time() - start)
            if least[1] <= times * least[0]:
                break
    return least


def least_cost(measure: Callable[[], float], bound: float) -> float:
    """What ``measure()`` says a piece of work costs in CPU time, read again while it is not under
    ``bound``, three times at most, and the least of them: a slowed core adds to one reading or a
    few, and work that costs too much does so in every one (:func:`cpu_costs`)."""
    least = measure()
    for _ in range(2):
        if least < bound:
            break
        least = min(least, measure())
    return least
