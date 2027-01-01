# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c7be2-94f1-4a36-b8e7-1f62d3a0c958
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The work a block of code does, in steps: a bound on it holds on any machine, unlike seconds."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def counting_calls() -> Iterator[list[int]]:
    """The Python calls made in the block, as the one item of the list given."""
    calls = [0]

    def _count(_frame, event, _arg) -> None:
        if event == "call":
            calls[0] += 1

    before = sys.getprofile()
    sys.setprofile(_count)
    try:
        yield calls
    finally:
        sys.setprofile(before)
