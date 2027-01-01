# Copyright (c) 2026 Kenneth Stott
# Canary: 3949cb0f-56ef-492e-a655-3c64a73a27c8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The bound on what hiding a text costs, as its length grows (REQ-2087)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from provisa.security import redaction
from tests.frozen_heap import cpu_costs


#: How many times as long the longer text is, and how many times as much it may cost. A part of the
#: cost that grows with the square of the text is over the bound once it is twice the rest, as it is
#: with a text twice as long and a bound of 3 (``1 + q > 25 * (1/10 + q/100)`` and
#: ``1 + q > 3 * (1/2 + q/4)`` both for ``q > 2``). What a busy runner adds to the longer text's
#: reads has 2.5 times to stay under it, where 3 against 2 left 1.5: Unit run 52246959014 read
#: 0.556 and 1.976 s, 3.55 times, for a text twice as long whose hiding makes exactly twice the calls.
GROWTH = 10
BOUND = 25


def cost_over_proportion(hide: Callable[[int], object], size: int) -> list[float] | None:
    """The CPU seconds a text and one :data:`GROWTH` times as long take ``hide``, where the longer
    costs more than in proportion to its length; None where it does not. ``hide(n)`` hides a text of
    a length proportional to ``n``; the longer is about twice ``size``, and both are even, so marks
    that pair (``$a$``, ``*/*``) pair in both or in neither."""
    hide(size // 50)  # compiles the patterns
    shorter = 2 * (size // GROWTH)
    took = cpu_costs(hide, shorter, GROWTH * shorter, BOUND)
    return took if took[1] > BOUND * took[0] and took[1] > 0.3 else None


def assert_cost_in_proportion(
    monkeypatch: pytest.MonkeyPatch, hide: Callable[[int], object], size: int
) -> None:
    """``hide`` costs CPU time in proportion to the text (:func:`cost_over_proportion`). One reading
    of each length is no measure of it: a slowed core is counted in a thread's own CPU time. In Unit
    run 51768231321 texts of 50, 100 and 200 kB took 1.8, 3.1 and 10.4 s; the same runner takes 0.8,
    1.7 and 3.3 s for them with its other cores idle, and 1.2, 2.5 and 4.9 s with them busy (run
    51844380255)."""
    monkeypatch.setattr(redaction, "STATEMENT_MEMO_SIZE", 0)  # one read again is redacted again
    over = cost_over_proportion(hide, size)
    assert over is None, over
