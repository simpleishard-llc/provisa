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


def assert_twice_the_text_about_doubles_the_cost(
    monkeypatch: pytest.MonkeyPatch, hide: Callable[[int], object], size: int
) -> None:
    """``hide(n)`` hides a text of a length proportional to ``n``: twice ``size`` costs at most
    about twice the CPU time. One reading of each length is no measure of it: a slowed core is
    counted in a thread's own CPU time. In Unit run 51768231321 texts of 50, 100 and 200 kB took
    1.8, 3.1 and 10.4 s; the same runner takes 0.8, 1.7 and 3.3 s for them with its other cores
    idle, and 1.2, 2.5 and 4.9 s with them busy (run 51844380255)."""
    monkeypatch.setattr(redaction, "STATEMENT_MEMO_SIZE", 0)  # one read again is redacted again
    hide(size // 50)  # compiles the patterns
    took = cpu_costs(hide, size, 2 * size, 3)
    assert not (took[1] > 3 * took[0] and took[1] > 0.3), took
