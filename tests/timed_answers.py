# Copyright (c) 2026 Kenneth Stott
# Canary: 1c68a531-8a3a-42d5-b08e-246da155fb49
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every GraphQL document the server answers carries the request's time in its phases
(REQ-2441), in ``extensions.timings``: measured anew on each request, so compared apart."""

from __future__ import annotations

from typing import Any

PHASES = ("prep_ms", "query_ms", "audit_ms", "stats_ms")


def untimed(document: dict[str, Any]) -> dict[str, Any]:
    """``document`` without its phase timings, once they are checked to be the four phases'
    times; with no ``extensions`` when they were all it had."""
    extensions = dict(document["extensions"])
    timings = extensions.pop("timings")
    assert tuple(timings) == PHASES, timings
    assert all(isinstance(ms, int | float) and ms >= 0 for ms in timings.values()), timings
    rest = {key: value for key, value in document.items() if key != "extensions"}
    return {**rest, "extensions": extensions} if extensions else rest
