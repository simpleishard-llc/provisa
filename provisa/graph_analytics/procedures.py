# Copyright (c) 2026 Kenneth Stott
# Canary: a3dca855-5900-4062-8b61-677e103d029d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The graph catalog's procedures as built-in commands (REQ-2448), each under its Neo4j name,
signature, configuration keys and result columns (core/apoc_commands.yaml): ``gds.graph.project``,
``gds.graph.project.cypher``, ``gds.graph.list`` and ``gds.graph.drop``. The algorithms are in
:mod:`.modes`.
"""

# Requirements: REQ-2448

from __future__ import annotations

import asyncio
import time
from typing import Any

from provisa.graph_analytics import algorithms, catalog, modes, projection
from provisa.graph_analytics.arrays import Column, View, values_of
from provisa.graph_analytics.catalog import Projection

#: The database a projection is answered as held in: the one a Bolt client is served by default.
_DATABASE = "neo4j"


# --- the catalog -------------------------------------------------------------------------------


def _project_millis(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


async def graph_project(args: dict, state: Any, role: str) -> list[dict]:
    """``gds.graph.project(graphName, nodeProjection, relationshipProjection, configuration)``."""
    start = time.perf_counter()
    name = str(args["graphName"])
    await catalog.refuse_held(state, name)
    held = await projection.project(
        state,
        role,
        name,
        args["nodeProjection"],
        args["relationshipProjection"],
        args.get("configuration"),
    )
    await catalog.add(state, held)
    return [
        {
            "nodeProjection": held.projected["nodeProjection"],
            "relationshipProjection": held.projected["relationshipProjection"],
            "graphName": name,
            "nodeCount": held.graph.node_count,
            "relationshipCount": held.graph.relationship_count,
            "projectMillis": _project_millis(start),
        }
    ]


async def graph_project_cypher(args: dict, state: Any, role: str) -> list[dict]:
    """``gds.graph.project.cypher(graphName, nodeQuery, relationshipQuery, configuration)``."""
    start = time.perf_counter()
    name = str(args["graphName"])
    await catalog.refuse_held(state, name)
    held = await projection.project_cypher(
        state,
        role,
        name,
        str(args["nodeQuery"]),
        str(args["relationshipQuery"]),
        args.get("configuration"),
    )
    await catalog.add(state, held)
    return [
        {
            "nodeQuery": held.projected["nodeQuery"],
            "relationshipQuery": held.projected["relationshipQuery"],
            "graphName": name,
            "nodeCount": held.graph.node_count,
            "relationshipCount": held.graph.relationship_count,
            "projectMillis": _project_millis(start),
        }
    ]


def _type_of(value: Any) -> str:
    if isinstance(value, list):
        return "List of Integer"  # the communities of each level, the one list a mode sets
    return "Float" if isinstance(value, float) else "Integer"


def _schema(held: Projection) -> tuple[dict, dict]:
    """The projection's schema, and its schema with each relationship type's orientation."""
    # A property is of the type of the last value held of it.
    nodes = {
        label: {prop: _type_of(values_of(Column(*last))[0]) for prop, last in props}
        for label, props in held.graph.node_schema()
    }
    relationships: dict[str, dict[str, str]] = {kind: {} for kind in held.orientations}
    for kind, prop in held.graph.relationship_schema():
        relationships[kind][prop] = "Float"
    oriented = {
        kind: {
            "direction": "UNDIRECTED" if orientation == "UNDIRECTED" else "DIRECTED",
            "properties": relationships[kind],
        }
        for kind, orientation in held.orientations.items()
    }
    return (
        {"nodes": nodes, "relationships": relationships, "graphProperties": {}},
        {"nodes": nodes, "relationships": oriented, "graphProperties": {}},
    )


def _listed(held: Projection, *, degrees: bool) -> dict[str, Any]:
    """One projection as gds.graph.list answers it (gds.graph.drop: without its degrees)."""
    graph = held.graph
    n = graph.node_count
    m = graph.relationship_count
    schema, oriented = _schema(held)
    row: dict[str, Any] = {
        "graphName": held.name,
        "database": _DATABASE,
        "databaseLocation": "local",
        "configuration": {**held.configuration, **held.projected},
        "nodeCount": n,
        "relationshipCount": m,
        "schema": schema,
        "schemaWithOrientation": oriented,
    }
    if degrees:
        row["degreeDistribution"] = algorithms.distribution(
            View(graph.view(None, None)).degrees(),
            algorithms.CENTRALITY_PERCENTILES,
        )
    row |= {
        "density": m / (n * (n - 1)) if n > 1 else 0.0,
        "creationTime": held.created.isoformat(),
        "modificationTime": held.modified.isoformat(),
        # Neo4j's own estimate of the size it holds a graph in; it is no size of the arrays here.
        "sizeInBytes": -1,
        "memoryUsage": "",
    }
    return row


async def graph_list(args: dict, state: Any, _role: str) -> list[dict]:
    """``gds.graph.list(graphName)``: the caller's projections, or the one named."""
    name = args.get("graphName")
    held = await catalog.names(state)
    named = held if name in (None, "") else [n for n in held if n == name]
    return [
        await asyncio.to_thread(_listed, await catalog.get(state, n), degrees=True) for n in named
    ]


async def graph_drop(args: dict, state: Any, _role: str) -> list[dict]:
    """``gds.graph.drop(graphName, failIfMissing, dbName, username)``: each projection named is
    let go; one the caller does not hold is refused by name unless ``failIfMissing`` is false."""
    names = modes.as_list(args["graphName"])
    fail = args.get("failIfMissing", True)
    if fail:
        for name in names:
            await catalog.get(state, name)
    out: list[dict] = []
    for name in names:
        held = await catalog.drop(state, name)
        if held is not None:
            out.append(await asyncio.to_thread(_listed, held, degrees=False))
    return out
