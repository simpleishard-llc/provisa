# Copyright (c) 2026 Kenneth Stott
# Canary: c9a4b5b0-ee3e-49e5-8f57-8905c499b7eb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A path as a procedure answers it (REQ-2448): ``{nodes, edges}``, as a path a statement matched
is answered, so a Bolt client reads a path and the Graph page draws one.

The nodes are read as the caller. A path of a Graph Data Science procedure joins them by
relationships the model does not hold (Neo4j's virtual relationships): each has a number of its
own, made from what it is, so the two ends of one answer never share one by chance and no worker
gives it another.
"""

# Requirements: REQ-2448, REQ-394

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from provisa.api.errors import ApiError
from provisa.graph_analytics import nodes

#: The numbers of virtual relationships are below this and above twice it: no registered
#: relationship's (those are positive), no graph session's (those count down from -1), and exact
#: in a browser, whose numbers hold 53 bits.
_VIRTUAL = -(2**52)


@dataclass(frozen=True)
class Walk:
    """The nodes a procedure visits, in order, and the relationships it answers between them."""

    nodes: Sequence[int]
    kind: str
    #: The cost at each node, where the relationships carry the cost of each step.
    costs: Sequence[float] | None = None


def _virtual_number(*what: Any) -> int:
    digest = hashlib.sha256(json.dumps(what).encode()).digest()
    return _VIRTUAL - int.from_bytes(digest[:8], "big") % 2**52


def path_of(steps: Sequence[dict[str, Any]], edges: Iterable[dict[str, Any]]) -> dict[str, Any]:
    return {"nodes": list(steps), "edges": list(edges)}


async def read_nodes(
    state: Any, role: str, procedure: str, ids: Iterable[int]
) -> dict[int, dict[str, Any]]:
    """The node each of ``ids`` is, read as ``role``; one it can no longer read is refused by
    name: a path without it would be another path."""
    wanted = list(dict.fromkeys(ids))
    held = await nodes.nodes_of(state, role, wanted)
    gone = [i for i in wanted if i not in held]
    if gone:
        raise ApiError(
            409,
            "gds.path_node_not_read",
            f"{procedure}: a path goes through the node with id {gone[0]}, which is no longer "
            "one the caller reads: project the graph again",
            procedure=procedure,
            id=gone[0],
        )
    return held


async def paths_of(
    state: Any, role: str, procedure: str, walks: Sequence[Walk]
) -> list[dict[str, Any]]:
    """Each of ``walks`` as a path of virtual relationships."""
    held = await read_nodes(state, role, procedure, (n for walk in walks for n in walk.nodes))
    out: list[dict[str, Any]] = []
    for walk in walks:
        edges: list[dict[str, Any]] = []
        for i, (start, end) in enumerate(zip(walk.nodes, walk.nodes[1:])):
            cost = None if walk.costs is None else walk.costs[i + 1] - walk.costs[i]
            edges.append(
                {
                    "identity": _virtual_number(walk.kind, walk.nodes[0], start, end, cost),
                    "start": held[start]["id"],
                    "end": held[end]["id"],
                    "type": walk.kind,
                    "properties": {} if cost is None else {"cost": cost},
                    "startNode": held[start],
                    "endNode": held[end],
                }
            )
        out.append(path_of([held[n] for n in walk.nodes], edges))
    return out
