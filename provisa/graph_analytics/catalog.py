# Copyright (c) 2026 Kenneth Stott
# Canary: 8a730369-8b57-4b48-af47-5dec9ba94984
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The graph catalog (REQ-2448): the named projections of each principal, each one row of the
control plane (``graph_projections``) beside the principal's graph session (REQ-2176), so a call
finds them on whichever worker it reaches. A projection belongs to the session it was made in:
whatever ends the session -- a clear, its retention, a change of its principal's rights -- deletes
them (:func:`free`, called by ``provisa.api.graph_session``).
"""

# Requirements: REQ-2448, REQ-2176

from __future__ import annotations

import json
import zlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import networkx as nx
from sqlalchemy import delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from provisa.api.errors import ApiError, refuse_shared_visitor
from provisa.core.schema_org import graph_projections as rows
from provisa.core.schema_org import graph_sessions

#: What a node of a projection with no label of its own carries, and a relationship with no type
#: of its own, as Neo4j names them.
ALL_NODES = "__ALL__"
ALL_RELATIONSHIPS = "__ALL__"


@dataclass
class Projection:
    """One named projection: its graph (each node by its id, carrying ``labels`` and
    ``properties``; each relationship carrying ``type``, and ``properties`` where a mutate mode
    set one), how it was projected, and when."""

    name: str
    graph: nx.MultiDiGraph
    #: How it was asked for: gds.graph.project's projections, or gds.graph.project.cypher's queries.
    projected: dict[str, Any]
    configuration: dict[str, Any]
    #: Each relationship type's orientation: NATURAL, REVERSE or UNDIRECTED.
    orientations: dict[str, str]
    created: datetime = field(default_factory=lambda: datetime.now(UTC))
    modified: datetime = field(default_factory=lambda: datetime.now(UTC))


def _packed(graph: nx.MultiDiGraph) -> bytes:
    held = {
        "nodes": [[n, d["labels"], d["properties"]] for n, d in graph.nodes(data=True)],
        "relationships": [
            [s, t, d["type"], *([d["properties"]] if "properties" in d else [])]
            for s, t, d in graph.edges(data=True)
        ],
    }
    return zlib.compress(json.dumps(held).encode())


def _unpacked(data: bytes) -> nx.MultiDiGraph:
    held = json.loads(zlib.decompress(data))
    graph = nx.MultiDiGraph()
    graph.add_nodes_from(
        (n, {"labels": tuple(labels), "properties": properties})
        for n, labels, properties in held["nodes"]
    )
    graph.add_edges_from(
        (s, t, {"type": kind, **({"properties": properties[0]} if properties else {})})
        for s, t, kind, *properties in held["relationships"]
    )
    return graph


def _projection(row: Any) -> Projection:
    return Projection(
        name=row.name,
        graph=_unpacked(row.graph),
        projected=row.described["projected"],
        configuration=row.described["configuration"],
        orientations=row.described["orientations"],
        created=row.created_at,
        modified=row.modified_at,
    )


def bound_session() -> Any:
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


def _named(name: str) -> Any:
    """The row of the caller's projection ``name``."""
    return (rows.c.user_id == bound_session().user_id) & (rows.c.name == name)


def _not_found(name: str) -> ApiError:
    return ApiError(
        404,
        "gds.graph_not_found",
        f"Graph with name `{name}` does not exist in the caller's graph session",
        graph=name,
    )


def _exists(name: str) -> ApiError:
    return ApiError(
        409, "gds.graph_exists", f"A graph with name '{name}' already exists.", graph=name
    )


async def names(state: Any) -> list[str]:
    """The names of the caller's projections, in the order they were made."""
    query = (
        select(rows.c.name)
        .where(rows.c.user_id == bound_session().user_id)
        .order_by(rows.c.created_at, rows.c.name)
    )
    async with state.tenant_db.acquire() as conn:
        return [r.name for r in (await conn.execute_core(query)).fetchall()]


async def refuse_held(state: Any, name: str) -> None:
    """Refused by name when the caller holds a projection ``name``: before one is read for it."""
    if name in await names(state):
        raise _exists(name)


async def get(state: Any, name: str) -> Projection:
    """The projection ``name``; refused by name when the caller holds none of that name."""
    async with state.tenant_db.acquire() as conn:
        row = (await conn.execute_core(select(rows).where(_named(name)))).first()
    if row is None:
        raise _not_found(name)
    return _projection(row)


async def add(state: Any, projection: Projection) -> None:
    """Hold ``projection``; refused by name when one of its name is held, or when the graph session
    it was made in was ended by another statement meanwhile: it would outlive that session."""
    held = bound_session()
    refuse_shared_visitor(held.user_id)  # every other visitor would read it
    async with state.tenant_db.acquire() as conn, conn.transaction():
        if not held.locked:
            session = await conn.execute_core(
                select(graph_sessions.c.user_id)
                .where(graph_sessions.c.user_id == held.user_id)
                .with_for_update(read=True)
            )
            if session.first() is None:
                raise ApiError(
                    409,
                    "gds.graph_session_ended",
                    f"The graph session ended while '{projection.name}' was projected",
                    graph=projection.name,
                )
        made = await conn.execute_core(
            pg_insert(rows)
            .values(
                user_id=held.user_id,
                name=projection.name,
                described={
                    "projected": projection.projected,
                    "configuration": projection.configuration,
                    "orientations": projection.orientations,
                },
                graph=_packed(projection.graph),
                created_at=projection.created,
                modified_at=projection.modified,
            )
            .on_conflict_do_nothing(index_elements=["user_id", "name"])
            .returning(rows.c.name)
        )
        if made.first() is None:
            raise _exists(projection.name)
    held.projections.setdefault(projection.name, None)


@asynccontextmanager
async def _changing(state: Any, held: Projection) -> AsyncIterator[tuple[Any, Any]]:
    """The row of the projection ``held`` was read from, locked for a change of it, and the
    connection the change is made on; refused by name when it is no longer the one held."""
    async with state.tenant_db.acquire() as conn, conn.transaction():
        row = (
            await conn.execute_core(select(rows).where(_named(held.name)).with_for_update())
        ).first()
        if row is None or row.created_at != held.created:
            # Dropped, or projected anew, since its nodes were read.
            raise _not_found(held.name)
        bound_session().projections.setdefault(held.name, dict(row._mapping))
        yield conn, row


async def mutate(
    state: Any, procedure: str, held: Projection, prop: str, values: dict[int, Any]
) -> int:
    """Each of ``values`` set as node property ``prop`` of the projection ``held`` was read from;
    refused by name when the projection holds that property already, as Neo4j refuses it."""
    async with _changing(state, held) as (conn, row):
        graph = _unpacked(row.graph)
        if any(prop in properties for _, properties in graph.nodes(data="properties")):
            raise ApiError(
                409,
                "gds.property_exists",
                f"{procedure}: Node property `{prop}` already exists in the in-memory graph.",
                procedure=procedure,
                property=prop,
            )
        for node, value in values.items():
            graph.nodes[node]["properties"][prop] = value
        await conn.execute_core(
            update(rows)
            .where(_named(held.name))
            .values(graph=_packed(graph), modified_at=datetime.now(UTC))
        )
    return len(values)


async def mutate_relationships(
    state: Any,
    procedure: str,
    held: Projection,
    kind: str,
    prop: str | None,
    found: list[tuple[int, int, float | None]],
) -> int:
    """Each of ``found`` (its two nodes and its value) added as a relationship of type ``kind``,
    its value property ``prop``, to the projection ``held`` was read from; refused by name when
    the projection holds that type already, as Neo4j refuses it."""
    async with _changing(state, held) as (conn, row):
        described = row.described
        if kind in described["orientations"]:
            raise ApiError(
                409,
                "gds.relationship_type_exists",
                f"{procedure}: Relationship type `{kind}` already exists in the in-memory graph.",
                procedure=procedure,
                type=kind,
            )
        graph = _unpacked(row.graph)
        graph.add_edges_from(
            (s, t, {"type": kind, **({} if prop is None else {"properties": {prop: value}})})
            for s, t, value in found
        )
        # Always directed, whatever it was computed over, as Neo4j adds it.
        oriented = {**described["orientations"], kind: "NATURAL"}
        await conn.execute_core(
            update(rows)
            .where(_named(held.name))
            .values(
                described={**described, "orientations": oriented},
                graph=_packed(graph),
                modified_at=datetime.now(UTC),
            )
        )
    return len(found)


async def drop(state: Any, name: str) -> Projection | None:
    """Let go of the projection ``name``: the one held, or None when there is none."""
    async with state.tenant_db.acquire() as conn:
        row = (await conn.execute_core(delete(rows).where(_named(name)).returning(*rows.c))).first()
    if row is None:
        return None
    bound_session().projections.setdefault(name, dict(row._mapping))
    return _projection(row)


async def free(state: Any, user_id: str) -> None:
    """Let go of every projection of ``user_id``, whose graph session ends. Committed at once, on a
    connection of its own: the statement that ended the session may project a graph of the same
    name in the one that begins."""
    from provisa.api import graph_session

    freed = delete(rows).where(rows.c.user_id == user_id)
    held = graph_session.bound()
    async with state.tenant_db.acquire() as conn:
        if held is None or held.user_id != user_id:
            await conn.execute_core(freed)
            return
        # By a statement of the session, which puts them back if it fails.
        for row in (await conn.execute_core(freed.returning(*rows.c))).fetchall():
            held.projections.setdefault(row.name, dict(row._mapping))


async def put_back(state: Any, user_id: str, found: dict[str, dict[str, Any] | None]) -> None:
    """Hold for ``user_id``, of each name of ``found``, the projection a statement that failed
    found there: its row, or None for none."""
    async with state.tenant_db.acquire() as conn, conn.transaction():
        await conn.execute_core(
            delete(rows).where((rows.c.user_id == user_id) & rows.c.name.in_(list(found)))
        )
        before = [row for row in found.values() if row is not None]
        if before:
            await conn.execute_core(insert(rows).values(before))
