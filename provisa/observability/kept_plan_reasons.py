# Copyright (c) 2026 Kenneth Stott
# Canary: 6dd6dc79-6ac3-4bf5-8ea4-61d7ae4b832a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Why the compiled HTTP adapter left a request to Python (REQ-2404): each is counted by its reason
(``rust/ops/http_graphql/src/core/why.rs``), in a metric and for this process."""

# Requirements: REQ-2404

from __future__ import annotations

import collections
import threading
from collections.abc import Iterable

from provisa.otel_compat import get_meter

_counter = get_meter(__name__).create_counter(
    "provisa.kept_reads.passed",
    unit="1",
    description="Requests the compiled HTTP adapter left to Python, by why",
)
_lock = threading.Lock()
_passed: collections.Counter[str] = collections.Counter()


def count(passes: Iterable[tuple[str, int]]) -> None:
    """Count what the adapter says of the requests it left to Python since it was last asked."""
    for why, times in passes:
        _counter.add(times, {"reason": why})
        with _lock:
            _passed[why] += times


def passed() -> dict[str, int]:
    """How many requests were counted in this process, by why."""
    with _lock:
        return dict(_passed)
