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

A graph is held as arrays (``provisa._encoders.graph``), packed in the row's ``graph``. The row's
``described`` names the version of them, a new one at each write: a worker keeps the arrays it last
read (:mod:`.kept`) and reads the row's again only where the version is another.
"""

# Requirements: REQ-2448, REQ-2176

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NamedTuple

import numpy as np
from sqlalchemy import delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from provisa._encoders import graph as compiled
from provisa.api.errors import ApiError, refuse_shared_visitor
from provisa.core.schema_org import graph_projections as rows
from provisa.core.schema_org import graph_sessions
from provisa.graph_analytics import kept
from provisa.graph_analytics.arrays import Column

#: What a node of a projection with no label of its own carries, and a relationship with no type
#: of its own, as Neo4j names them.
ALL_NODES = "__ALL__"
ALL_RELATIONSHIPS = "__ALL__"


@dataclass
class Projection:
    """One named projection: its graph (each node by its id, with its labels and properties; each
    relationship with its type, and a property where a mutate mode set one), how it was projected,
    and when."""

    name: str
    graph: compiled.Graph
    #: How it was asked for: gds.graph.project's projections, or gds.graph.project.cypher's queries.
    projected: dict[str, Any]
    configuration: dict[str, Any]
    #: Each relationship type's orientation: NATURAL, REVERSE or UNDIRECTED.
    orientations: dict[str, str]
    created: datetime = field(default_factory=lambda: datetime.now(UTC))
    modified: datetime = field(default_factory=lambda: datetime.now(UTC))


#: The key of a row's ``described`` that names the version of its arrays. A row without one holds
#: its graph as JSON, the form before the arrays (2026-12-31), which nothing reads.
_VERSION = "version"


def _described(projection: Projection, version: str) -> dict[str, Any]:
    return {
        "projected": projection.projected,
        "configuration": projection.configuration,
        "orientations": projection.orientations,
        _VERSION: version,
    }


def _new_version() -> str:
    return uuid.uuid4().hex


def _projection(row: Any, graph: compiled.Graph) -> Projection:
    return Projection(
        name=row.name,
        graph=graph,
        projected=row.described["projected"],
        configuration=row.described["configuration"],
        orientations=row.described["orientations"],
        created=row.created_at,
        modified=row.modified_at,
    )


def _old_form(name: str) -> ApiError:
    return ApiError(
        409,
        "gds.graph_in_an_old_form",
        f"The graph '{name}' was projected by an earlier version of Provisa, in a form this one "
        "does not read: project it again under the same name",
        graph=name,
    )


def _owner(state: Any, user_id: str) -> str:
    return kept.owner(state.tenant_db.engine, state.tenant_db.search_path, user_id)


async def _held_by(state: Any, row: Any) -> compiled.Graph:
    """The graph of ``row``, read whole: this worker's copy of it, or the one it holds, kept as
    the copy. Refused by name when it holds none this version reads."""
    if _VERSION not in row.described:
        raise _old_form(row.name)
    owner, version = _owner(state, row.user_id), row.described[_VERSION]
    copy = kept.copies.get(owner, row.name, version)
    if copy is not None:
        return copy
    try:
        graph = await asyncio.to_thread(compiled.Graph.unpacked, bytes(row.graph))
    except ValueError as exc:
        raise _old_form(row.name) from exc
    kept.copies.put(owner, row.name, version, graph)
    return graph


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


#: What a row says of its projection beside the arrays themselves.
_SAID = [column for column in rows.c if column is not rows.c.graph]


async def refuse_held(state: Any, name: str) -> None:
    """Refused by name when the caller holds a projection ``name``: before one is read for it. One
    held in an old form is no hindrance: :func:`add` puts the new one in its place."""
    async with state.tenant_db.acquire() as conn:
        row = (await conn.execute_core(select(rows.c.described).where(_named(name)))).first()
    if row is not None and _VERSION in row.described:
        raise _exists(name)


async def get(state: Any, name: str) -> Projection:
    """The projection ``name``; refused by name when the caller holds none of that name. The row
    is read at every call, and its arrays where this worker keeps no copy of them as they are."""
    owner = _owner(state, bound_session().user_id)
    async with state.tenant_db.acquire() as conn:
        said = (await conn.execute_core(select(*_SAID).where(_named(name)))).first()
        row = None
        if said is not None:
            copy = kept.copies.get(owner, name, said.described.get(_VERSION, ""))
            if copy is not None:
                return _projection(said, copy)
            row = (await conn.execute_core(select(rows).where(_named(name)))).first()
    if row is None:
        kept.copies.forget(owner, name)
        raise _not_found(name)
    return _projection(row, await _held_by(state, row))


async def add(state: Any, projection: Projection) -> None:
    """Hold ``projection``; refused by name when one of its name is held, or when the graph session
    it was made in was ended by another statement meanwhile: it would outlive that session."""
    held = bound_session()
    refuse_shared_visitor(held.user_id)  # every other visitor would read it
    data, version = await asyncio.to_thread(projection.graph.packed), _new_version()
    before: dict[str, Any] | None = None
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
        there = (
            await conn.execute_core(select(rows).where(_named(projection.name)).with_for_update())
        ).first()
        if there is not None and _VERSION not in there.described:
            before = dict(there._mapping)  # in an old form: this one takes its place
            await conn.execute_core(delete(rows).where(_named(projection.name)))
        made = await conn.execute_core(
            pg_insert(rows)
            .values(
                user_id=held.user_id,
                name=projection.name,
                described=_described(projection, version),
                graph=data,
                created_at=projection.created,
                modified_at=projection.modified,
            )
            .on_conflict_do_nothing(index_elements=["user_id", "name"])
            .returning(rows.c.name)
        )
        if made.first() is None:
            raise _exists(projection.name)
    held.projections.setdefault(projection.name, before)
    kept.copies.put(_owner(state, held.user_id), projection.name, version, projection.graph)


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


async def _changed(
    state: Any, conn: Any, held: Projection, described: dict[str, Any], graph: compiled.Graph
) -> None:
    """The row of ``held`` written with ``graph``, in the transaction of ``conn``."""
    version = _new_version()
    data = await asyncio.to_thread(graph.packed)
    await conn.execute_core(
        update(rows)
        .where(_named(held.name))
        .values(
            described={**described, _VERSION: version}, graph=data, modified_at=datetime.now(UTC)
        )
    )
    user_id = bound_session().user_id
    await conn.execute_core(_told(state, user_id, held.name, version))
    # Should the transaction fail, the row names another version, and this copy is not served.
    kept.copies.put(_owner(state, user_id), held.name, version, graph)


def _told(state: Any, user_id: str, name: str | None, version: str | None) -> Any:
    """What tells every worker that the row of ``user_id``'s projection ``name`` (None: of each) now
    holds ``version`` (None: is gone), so each lets go of the copy it keeps."""
    from provisa.api.graph_session_cache import notify_projection

    return notify_projection(state.tenant_db.search_path, user_id, name, version)


async def mutate(
    state: Any, procedure: str, held: Projection, prop: str, ids: np.ndarray, values: Column
) -> int:
    """Each of ``values`` set as property ``prop`` of its node of ``ids``, in the projection
    ``held`` was read from; refused by name when the projection holds that property already, as
    Neo4j refuses it."""
    async with _changing(state, held) as (conn, row):
        graph = await _held_by(state, row)
        if graph.has_property(prop):
            raise ApiError(
                409,
                "gds.property_exists",
                f"{procedure}: Node property `{prop}` already exists in the in-memory graph.",
                procedure=procedure,
                property=prop,
            )
        if len(ids):
            given = await asyncio.to_thread(graph.with_property, prop, ids, values)
            await _changed(state, conn, held, row.described, given)
    return len(ids)


class Relationships(NamedTuple):
    """Relationships between nodes known by their ids, a place in each for each relationship."""

    sources: np.ndarray
    targets: np.ndarray
    #: The value of each, where they hold one.
    values: np.ndarray | None

    @classmethod
    def of(cls, found: Sequence[tuple[int, int, float | None]]) -> Relationships:
        """Each of ``found``: its two nodes and its value, None where none holds one."""
        values = [value for _source, _target, value in found]
        return cls(
            np.array([source for source, _target, _value in found], dtype=np.int64),
            np.array([target for _source, target, _value in found], dtype=np.int64),
            None if None in values else np.array(values, dtype=np.float64),
        )


async def mutate_relationships(
    state: Any,
    procedure: str,
    held: Projection,
    kind: str,
    prop: str | None,
    found: Relationships,
) -> int:
    """Each of ``found`` added as a relationship of type ``kind``,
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
        graph = await _held_by(state, row)

        values = None if prop is None else found.values
        # Always directed, whatever it was computed over, as Neo4j adds it.
        oriented = {**described["orientations"], kind: "NATURAL"}
        added = await asyncio.to_thread(
            graph.with_relationships, found.sources, found.targets, kind, prop, values
        )
        await _changed(state, conn, held, {**described, "orientations": oriented}, added)
    return len(found.sources)


async def drop(state: Any, name: str) -> Projection | None:
    """Let go of the projection ``name``: the one held, or None when there is none."""
    held = bound_session()
    async with state.tenant_db.acquire() as conn, conn.transaction():
        row = (await conn.execute_core(delete(rows).where(_named(name)).returning(*rows.c))).first()
        if row is None:
            return None
        await conn.execute_core(_told(state, held.user_id, name, None))
    held.projections.setdefault(name, dict(row._mapping))
    dropped = _projection(row, await _held_by(state, row))
    kept.copies.forget(_owner(state, held.user_id), name)
    return dropped


async def free(state: Any, user_id: str) -> None:
    """Let go of every projection of ``user_id``, whose graph session ends. Committed at once, on a
    connection of its own: the statement that ended the session may project a graph of the same
    name in the one that begins."""
    from provisa.api import graph_session

    freed = delete(rows).where(rows.c.user_id == user_id)
    kept.copies.forget(_owner(state, user_id))
    held = graph_session.bound()
    async with state.tenant_db.acquire() as conn, conn.transaction():
        await conn.execute_core(_told(state, user_id, None, None))  # sent as this commits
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
