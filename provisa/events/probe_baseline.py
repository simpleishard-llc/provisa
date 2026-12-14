# Copyright (c) 2026 Kenneth Stott
# Canary: a513899f-8380-410c-aa4e-37d5114d3ae1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a probed table's copy was built from (REQ-855, REQ-982).

A table's probe says its copy is current by giving the token the copy was built from. So the
baseline the probe is compared with is set by the build, and by nothing else: the build asks the
probe just before it reads the source, and keeps the token once it has completed. Set when the
probe saw the change instead, the next probe answered "unchanged" for a copy no build had touched,
and the old copy was given as current for good.
"""

# Requirements: REQ-855, REQ-982

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from provisa.events import queue


@dataclass(frozen=True)
class Baseline:
    """The token one read of a source is built from, for the probed ones of the nodes it builds."""

    nodes: frozenset[str]
    token: str | None

    async def keep(self, conn: Any, node: str) -> None:
        """``node``'s copy was built by that read. Without a token nothing is known of what it
        holds, and the baseline of the copy before it is dropped: the next probe asks again."""
        if node in self.nodes:
            await queue.set_probe_baseline(conn, node, self.token)


async def read_baseline(state: Any, nodes: list[str]) -> Baseline:
    """Ask the probe of the tables ``nodes`` name, which one read of their source builds, before
    that read. Tables read together are one source's, whose adapter answers for all of them, so it
    is asked once. A node with no probe in this process's event loop has no baseline to keep."""
    probed = [
        processor
        for processor in getattr(state, "event_loop_processors", None) or []
        if processor.node in nodes and processor.kind == "source" and processor.has_probe
    ]
    if not probed:
        return Baseline(frozenset(), None)
    # One whose probe decides its builds, when there is one: a table on the TTL has no token to give.
    asked = next((p for p in probed if p.probe_decides), probed[0])
    return Baseline(frozenset(p.node for p in probed), await asked.source_token())
