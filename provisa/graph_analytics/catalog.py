# Copyright (c) 2026 Kenneth Stott
# Canary: 8a730369-8b57-4b48-af47-5dec9ba94984
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The graph catalog (REQ-2448): the named projections of each principal, held in memory as
networkx graphs and bound to the principal's graph session (REQ-2176).

A projection belongs to the session it was made in and ends with it. A session ends by a clear,
its retention or a change of its principal's rights; each begins the next one at a generation no
lower than the clock in microseconds when it begins (``graph_session._first_generation``), while
a session that goes on advances its generation by one per statement that changes it. A
projection therefore keeps the clock instant it was made at: it is the bound session's while that
session's generation is below it, and a session begun after it -- its earlier one ended -- holds
none of it.
"""

# Requirements: REQ-2448

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import networkx as nx

from provisa.api.errors import ApiError

#: What a node of a projection with no label of its own carries, and a relationship with no type
#: of its own, as Neo4j names them.
ALL_NODES = "__ALL__"
ALL_RELATIONSHIPS = "__ALL__"


@dataclass
class Projection:
    """One named projection: its graph (each node by its identity, carrying ``labels`` and
    ``properties``; each relationship carrying ``type``), how it was projected, and when."""

    name: str
    graph: nx.MultiDiGraph
    #: How it was asked for: gds.graph.project's projections, or gds.graph.project.cypher's queries.
    projected: dict[str, Any]
    configuration: dict[str, Any]
    #: Each relationship type's orientation: NATURAL, REVERSE or UNDIRECTED.
    orientations: dict[str, str]
    born: int = field(default_factory=lambda: time.time_ns() // 1000)
    created: datetime = field(default_factory=lambda: datetime.now(UTC))
    modified: datetime = field(default_factory=lambda: datetime.now(UTC))

    def touched(self) -> None:
        self.modified = datetime.now(UTC)


#: Every principal's projections, by its org environment (the tenant's schema) and its principal.
_HELD: dict[tuple[str, str], dict[str, Projection]] = {}


def _session() -> Any:
    """The caller's graph session, bound for the statement that calls a procedure."""
    from provisa.api import graph_session

    held = graph_session.bound()
    if held is None:
        raise ApiError(
            400,
            "gds.no_graph_session",
            "The graph data science procedures run in the caller's graph session: call them "
            "over Cypher or Bolt",
        )
    return held


def _projections(state: Any) -> dict[str, Projection]:
    """The bound principal's projections that are its graph session's; those of a session that
    ended are let go."""
    held = _session()
    key = (state.tenant_db.search_path, held.user_id)
    projections = _HELD.setdefault(key, {})
    generation = held.session.generation
    for name in [n for n, p in projections.items() if generation >= p.born]:
        del projections[name]
    return projections


def names(state: Any) -> list[str]:
    return list(_projections(state))


def get(state: Any, name: str) -> Projection:
    """The projection ``name``; refused by name when the caller holds none of that name."""
    projection = _projections(state).get(name)
    if projection is None:
        raise ApiError(
            404,
            "gds.graph_not_found",
            f"Graph with name `{name}` does not exist in the caller's graph session",
            graph=name,
        )
    return projection


def add(state: Any, projection: Projection) -> None:
    """Hold ``projection``; refused by name when one of its name is held."""
    projections = _projections(state)
    if projection.name in projections:
        raise ApiError(
            409,
            "gds.graph_exists",
            f"A graph with name '{projection.name}' already exists.",
            graph=projection.name,
        )
    projections[projection.name] = projection


def drop(state: Any, name: str) -> Projection | None:
    """Let go of the projection ``name``: the one held, or None when there is none."""
    return _projections(state).pop(name, None)
