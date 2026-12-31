# Copyright (c) 2026 Kenneth Stott
# Canary: 89a87e2d-db16-4597-9a5a-f98f7c8cf7fb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A projection read from Cypher as the caller (REQ-2448): ``gds.graph.project`` over the labels
and relationship types of the caller's graph, ``gds.graph.project.cypher`` over a node query and a
relationship query of the caller's own. Every query runs through the pipeline every Cypher read
takes (the same compiler, governed as the caller, in the caller's graph session), so a projection
holds only the nodes, relationships and values the caller may read.

A node of a projection is known by an integer id (:mod:`.nodes`): the one every graph client is
given for it, which ``id(n)`` is. A query that answers any other integer for a node, a key among
them, is refused by name: it may be another node's id.
"""

# Requirements: REQ-2448

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import numpy as np
import pyarrow as pa

from provisa._encoders import graph as compiled
from provisa.api.errors import ApiError
from provisa.graph_analytics.catalog import ALL_NODES, ALL_RELATIONSHIPS, Projection
from provisa.gql.label_map import SESSION_CATALOG
from provisa.graph_analytics import columnar
from provisa.graph_analytics.arrays import Column, column_of
from provisa.graph_analytics.node_numbers import ElementId, NodeId

_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")

ORIENTATIONS = ("NATURAL", "REVERSE", "UNDIRECTED")

#: The configuration keys each projection reads, with their defaults. A key that only tunes how
#: Neo4j does the work (its threads, its job id, its progress log) changes no answer here.
PROJECT_CONFIG: dict[str, Any] = {
    "readConcurrency": 4,
    "jobId": None,
    "logProgress": True,
    "nodeProperties": [],
    "relationshipProperties": [],
}
PROJECT_CYPHER_CONFIG: dict[str, Any] = {
    "readConcurrency": 4,
    "jobId": None,
    "logProgress": True,
    "parameters": {},
    "validateRelationships": True,
}


def configured(procedure: str, given: Any, defaults: dict[str, Any]) -> dict[str, Any]:
    """``given`` over ``defaults``; a key that is not one of them is refused by name, as Neo4j
    refuses it."""
    if given is None:
        given = {}
    if not isinstance(given, dict):
        raise ApiError(
            400,
            "gds.configuration_not_a_map",
            f"{procedure}: the configuration is a map",
            procedure=procedure,
        )
    for key in given:
        if key not in defaults:
            raise ApiError(
                400,
                "gds.unexpected_configuration_key",
                f"{procedure}: Unexpected configuration key: {key}",
                procedure=procedure,
                key=key,
            )
    return {**defaults, **given}


def _unprojected(procedure: str, what: str) -> ApiError:
    return ApiError(
        400,
        "gds.not_projected",
        f"{procedure}: {what} is not projected; a projection holds the graph's structure only",
        procedure=procedure,
        what=what,
    )


def quoted(value: str) -> str:
    return value if _PLAIN_NAME.match(value) else "`" + value.replace("`", "``") + "`"


async def read(state: Any, role: str, cypher: str, params: dict) -> list[dict[str, Any]]:
    """The rows ``cypher`` answers, run as ``role`` through the pipeline every Cypher read takes, and
    held to :func:`_read_whole`."""
    columns, rows = await _read_whole(role, cypher, params)
    return [dict(zip(columns, row)) for row in rows]


async def read_columns(
    role: str, cypher: str, params: dict, reading: columnar.Reading
) -> columnar.Columns:
    """As :func:`read`, by column; ``reading``: what the projection's reads share."""
    columns, found = await _read_whole(role, cypher, params, columnar=reading)
    if isinstance(found, columnar.Columns):
        return found
    return await asyncio.to_thread(columnar.of_rows, columns, found)


async def _read_whole(
    role: str, cypher: str, params: dict, **answered_as: Any
) -> tuple[list[str], Any]:
    """The answer of ``cypher``, as ``session._execute_cypher`` gives it.

    A projection holds every row the role may read, or none: a read the role's row cap cut, or
    one that fills it where whether it was cut could not be checked (REQ-1949), is refused by
    name, as a command's relation argument is (REQ-1159), never projected from its first rows."""
    from provisa.bolt import session
    from provisa.core.statement_warnings import collecting_apart, tell

    # The read's own warnings, apart from the request's, so a cut is seen even where the request
    # already holds the same warning; each is then the request's too.
    with collecting_apart() as found:
        columns, rows, _redirect = await session._execute_cypher(  # pyright: ignore[reportPrivateUsage]
            cypher, params, role, roles=[role], **answered_as
        )
    for warning in found:
        tell(warning, [])
    cut = next((w for w in found if w.code in _CUT), None)
    if cut is not None:
        raise ApiError(
            400,
            "gds.projection_over_row_cap",
            f"A projection is read whole, and its read {cypher!r} is held to "
            f"{cut.params['limit']} rows: {cut.message} Narrow the projection or raise the cap.",
            query=cypher,
            cap=cut.params["limit"],
            outcome="cut" if cut.code == "statement.rows_cut" else "unchecked",
        )
    return columns, rows


#: The warnings of a read its row limit cut, or may have (compiler/row_limit).
_CUT = frozenset({"statement.rows_cut", "statement.rows_cut_unchecked"})


def caller_graph(state: Any, role: str) -> Any:
    """The caller's graph: the label map every Cypher read of ``role`` compiles over."""
    from provisa.bolt.session import _bolt_label_map  # pyright: ignore[reportPrivateUsage]

    return _bolt_label_map(state.contexts[role], role, True, state)


def caller_graph_now(state: Any, role: str) -> Any:
    """The caller's graph as it is now: :func:`caller_graph` with the labels and relationship
    types the caller's graph session holds, each a label or type like any other (REQ-2174)."""
    from provisa.compiler import temp_tables
    from provisa.ephemeral import seam

    return seam.label_map(caller_graph(state, role), temp_tables.current())


def _plain(value: Any) -> Any:
    """``value`` as the catalog keeps it, in JSON: a decimal a float, a temporal value as Cypher
    writes it."""
    from provisa.gql.assembler import to_serializable

    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return to_serializable(value)


# --- gds.graph.project -------------------------------------------------------------------------


def _node_projection(spec: Any, held: list[str]) -> dict[str, str]:
    """Each projected label to the label of the caller's graph it reads; the wildcard reads every
    label and keeps none of them (each node is ``__ALL__``)."""
    procedure = "gds.graph.project"
    if spec == "*":
        return {label: ALL_NODES for label in held}
    if isinstance(spec, str):
        spec = [spec]
    if isinstance(spec, list):
        out = {str(label): str(label) for label in spec}
    elif isinstance(spec, dict):
        out = {}
        for projected, entry in spec.items():
            if isinstance(entry, str):
                out[entry] = projected
                continue
            if not isinstance(entry, dict):
                raise ApiError(
                    400,
                    "gds.invalid_node_projection",
                    f"{procedure}: node projection {projected!r} is a label or a map",
                    label=projected,
                )
            if entry.get("properties"):
                raise _unprojected(procedure, f"node projection {projected!r}'s properties")
            out[str(entry.get("label", projected))] = projected
    else:
        raise ApiError(
            400,
            "gds.invalid_node_projection",
            f"{procedure}: the node projection is a label, a list of labels or a map",
        )
    missing = [label for label in out if label not in held]
    if missing:
        raise ApiError(
            404,
            "gds.unknown_label",
            f"Invalid node projection, one or more labels not found: "
            f"{', '.join(repr(m) for m in missing)}",
            labels=missing,
        )
    return out


def _relationship_projection(spec: Any, held: set[str]) -> dict[str, tuple[str, str]]:
    """Each relationship type of the caller's graph read to the type it is projected as and its
    orientation; the wildcard reads every type and keeps none of them (each is ``__ALL__``)."""
    procedure = "gds.graph.project"
    if spec == "*":
        return {t: (ALL_RELATIONSHIPS, "NATURAL") for t in sorted(held)}
    if isinstance(spec, str):
        spec = [spec]
    out: dict[str, tuple[str, str]] = {}
    if isinstance(spec, list):
        out = {str(t): (str(t), "NATURAL") for t in spec}
    elif isinstance(spec, dict):
        for projected, entry in spec.items():
            if isinstance(entry, str):
                out[entry] = (projected, "NATURAL")
                continue
            if not isinstance(entry, dict):
                raise ApiError(
                    400,
                    "gds.invalid_relationship_projection",
                    f"{procedure}: relationship projection {projected!r} is a type or a map",
                    type=projected,
                )
            if entry.get("properties"):
                raise _unprojected(procedure, f"relationship projection {projected!r}'s properties")
            if str(entry.get("aggregation", "NONE")).upper() not in ("NONE", "DEFAULT"):
                raise _unprojected(
                    procedure, f"relationship projection {projected!r}'s aggregation"
                )
            orientation = str(entry.get("orientation", "NATURAL")).upper()
            if orientation not in ORIENTATIONS:
                raise ApiError(
                    400,
                    "gds.invalid_orientation",
                    f"{procedure}: orientation is one of {', '.join(ORIENTATIONS)}, "
                    f"not {orientation!r}",
                    orientation=orientation,
                )
            out[str(entry.get("type", projected))] = (projected, orientation)
    else:
        raise ApiError(
            400,
            "gds.invalid_relationship_projection",
            f"{procedure}: the relationship projection is a type, a list of types or a map",
        )
    missing = [t for t in out if t not in held]
    if missing:
        raise ApiError(
            404,
            "gds.unknown_relationship",
            f"Invalid relationship projection, one or more relationship types not found: "
            f"{', '.join(repr(m) for m in missing)}",
            relationships=missing,
        )
    return out


#: A node of the caller's graph session with no label: the label the session's map holds it under.
_UNLABELED = ""


def _nodes_read(label: str) -> str:
    """The statement that reads the id of each node of ``label``; of the session's nodes with no
    label, for the wildcard's."""
    if label == _UNLABELED:
        return "MATCH (n) WHERE size(labels(n)) = 0 RETURN id(n) AS id"
    return f"MATCH (n:{quoted(label)}) RETURN id(n) AS id"


def _end(label: str) -> str:
    return f":{quoted(label)}" if label != _UNLABELED else ""


def _reaches(caller: Any, end: str, labels: dict[str, str]) -> bool:
    """Whether a node read under the type ``end`` may be a node of a projected label: one of its
    own, or one of a label the caller's graph session gives a node of it too (REQ-2176)."""
    node = caller.nodes[end]
    if node.label in labels:
        return True
    shared = caller.shared_labels
    projected = {caller.nodes[k].type_name for k in caller.nodes if caller.nodes[k].label in labels}
    return bool(shared.get(node.type_name, frozenset()) & projected) or any(
        node.type_name in shared.get(t, frozenset()) for t in projected
    )


async def project(
    state: Any,
    role: str,
    name: str,
    node_projection: Any,
    relationship_projection: Any,
    configuration: Any,
) -> Projection:
    """``gds.graph.project``: every node of the projected labels and every relationship of the
    projected types between two of them, each read as the caller. A label or type of the caller's
    graph session is one like any other (REQ-2174)."""
    procedure = "gds.graph.project"
    config = configured(procedure, configuration, PROJECT_CONFIG)
    if config["nodeProperties"]:
        raise _unprojected(procedure, "nodeProperties")
    if config["relationshipProperties"]:
        raise _unprojected(procedure, "relationshipProperties")
    caller = caller_graph_now(state, role)
    known = list(dict.fromkeys(n.label for n in caller.nodes.values()))
    if node_projection == "*":
        labels = _node_projection(node_projection, known)
    else:
        # A node with no label is the wildcard's alone: no name names it.
        labels = _node_projection(node_projection, [k for k in known if k != _UNLABELED])
    types = _relationship_projection(
        relationship_projection, {rm.rel_type for rm in caller.relationships.values()}
    )
    building, reading = compiled.Builder(), columnar.Reading()
    for label, projected in labels.items():
        found = await read_columns(role, _nodes_read(label), {}, reading)
        await asyncio.to_thread(building.label, _ids(found, "id"), projected)
    orientations: dict[str, str] = {}
    # Each (start label, type, end label) is read once, and which of the model and the caller's
    # graph session map it: one read answers both.
    reads: dict[tuple[str, str, str], tuple[bool, bool]] = {}
    for rm in caller.relationships.values():
        if rm.rel_type not in types:
            continue
        if not (
            _reaches(caller, rm.source_label, labels) and _reaches(caller, rm.target_label, labels)
        ):
            continue
        # A relationship names its ends by their node types; a read names a node by its label,
        # which for a domain's table is two ("Shop:Orders").
        ends = (
            caller.nodes[rm.source_label].label,
            rm.rel_type,
            caller.nodes[rm.target_label].label,
        )
        own = rm.via is not None and rm.via.catalog_name == SESSION_CATALOG
        model, session = reads.get(ends, (False, False))
        reads[ends] = (model or not own, session or own)
    seen: set[int] = set()
    for (source_label, rel_type, target_label), (model, own) in reads.items():
        kind, orientation = types[rel_type]
        orientations[kind] = orientation
        cypher = (
            f"MATCH (a{_end(source_label)})-[{'r' if own else ''}:{quoted(rel_type)}]->"
            f"(b{_end(target_label)}) RETURN id(a) AS source, id(b) AS target"
            + (", r" if own else "")
        )
        found = await read_columns(role, cypher, {}, reading)
        sources, targets = _ids(found, "source"), _ids(found, "target")
        if own:
            # A relationship of the session (its id negative) is read under each label of a node
            # of several, and held once. A read only the session maps answers the model's
            # relationships too (an end of no label, a label the session gave model nodes): each
            # is held where the model maps it.
            kept: list[int] = []
            for row, r in enumerate(found.values("r")):
                rel_id = r["identity"]
                if (model and rel_id >= 0) or (rel_id < 0 and rel_id not in seen):
                    kept.append(row)
                    if rel_id < 0:
                        seen.add(rel_id)
            sources, targets = sources[kept], targets[kept]
        # One whose end is not of a projected label is left out.
        await asyncio.to_thread(building.relate, sources, targets, [kind], None, orientation)
    for kind, _orientation in types.values():
        orientations.setdefault(kind, _orientation)
    return Projection(
        name=name,
        graph=await asyncio.to_thread(building.finish, []),
        projected={
            "nodeProjection": {
                projected: {
                    "label": "*" if projected == ALL_NODES else label,
                    "properties": {},
                }
                for label, projected in labels.items()
            },
            "relationshipProjection": {
                kind: {
                    "type": "*" if kind == ALL_RELATIONSHIPS else source_type,
                    "orientation": orientation,
                    "aggregation": "DEFAULT",
                    "properties": {},
                }
                for source_type, (kind, orientation) in types.items()
            },
        },
        configuration=_plain(config),
        orientations=orientations,
    )


# --- gds.graph.project.cypher ------------------------------------------------------------------


def _ids(found: columnar.Columns, name: str) -> np.ndarray:
    """The node ids of a column a statement of :func:`project` answers them in."""
    held = found.held[name]
    return held if isinstance(held, np.ndarray) else np.array(found.values(name), dtype=np.int64)


def _node_ids(procedure: str, query: str, column: str, found: columnar.Columns) -> np.ndarray:
    """The id of each node ``query`` answers as ``column``: ``id(n)``, or the node itself. Any
    other integer is refused, a key that may be another node's id."""
    held = found.held[column]
    if isinstance(held, np.ndarray):
        return held
    ids: list[int] = []
    for value in found.values(column):
        if isinstance(value, dict) and "id" in value and "label" in value:
            value = value["id"]
        elif isinstance(value, ElementId):
            value = int(value)
        elif not isinstance(value, int) or isinstance(value, bool):
            raise ApiError(
                400,
                "gds.node_id_not_an_integer",
                f"{procedure}: a node's id is an integer, as id(n) is, not {value!r}",
                procedure=procedure,
            )
        elif not isinstance(value, NodeId):
            raise ApiError(
                400,
                "gds.node_id_not_a_node_s",
                f"{procedure}: the {query} answers {value} as its `{column}`, which is not the id "
                f"of a node it reads: return id(n) AS {column}, not a property of the node",
                procedure=procedure,
                column=column,
            )
        ids.append(value)
    return np.array(ids, dtype=np.int64)


def _labels_of(value: Any) -> tuple[str, ...]:
    if value is None:
        return (ALL_NODES,)
    if isinstance(value, list):
        return tuple(str(v) for v in value) or (ALL_NODES,)
    return (str(value),)


def _numbers(values: Sequence[Any]) -> tuple[list[Any], np.ndarray]:
    """The distinct ones of ``values``, in the order they are met, and which each is."""
    known: dict[Any, int] = {}
    of = [known.setdefault(value, len(known)) for value in values]
    return list(known), np.array(of, dtype=np.uint32)


def _property(found: columnar.Columns, name: str, last: np.ndarray) -> Column:
    """The values of a column at the rows ``last``, as the catalog keeps them."""
    held = found.held[name]
    if not isinstance(held, (np.ndarray, columnar.Texts, list)):
        there = np.asarray(held.is_valid())[last]
        state = np.where(there, compiled.VALUE, compiled.NULL).astype(np.uint8)
        whole = not pa.types.is_floating(held.type)
        numbers = held.fill_null(0).cast(pa.int64() if whole else pa.float64())
        return Column(
            "whole" if whole else "real",
            None if there.all() else state,
            np.ascontiguousarray(np.asarray(numbers)[last]),
        )
    values = found.values(name)
    return column_of([_plain(values[row]) for row in last.tolist()])


def _types(found: columnar.Columns) -> tuple[list[str], np.ndarray]:
    """The relationship types a relationship query answers, and which each row's is."""
    if "type" not in found.held:
        return [ALL_RELATIONSHIPS], np.zeros(found.count, dtype=np.uint32)
    held = found.held["type"]
    if isinstance(held, columnar.Texts):
        of = np.where(held.of == columnar.NO_TEXT, len(held.distinct), held.of)
        return [*held.distinct, ALL_RELATIONSHIPS], of.astype(np.uint32)
    return _numbers([ALL_RELATIONSHIPS if v is None else str(v) for v in found.values("type")])


async def project_cypher(
    state: Any,
    role: str,
    name: str,
    node_query: str,
    relationship_query: str,
    configuration: Any,
) -> Projection:
    """``gds.graph.project.cypher``: the nodes ``node_query`` answers (an ``id``, its ``labels``
    where it answers them, every other column a property) and the relationships
    ``relationship_query`` answers between them (a ``source`` and a ``target``, its ``type`` where
    it answers one), each query read as the caller. A relationship whose end is not a node of the
    projection is refused when ``validateRelationships`` holds, else left out."""
    procedure = "gds.graph.project.cypher"
    config = configured(procedure, configuration, PROJECT_CYPHER_CONFIG)
    params = dict(config["parameters"] or {})
    building, reading = compiled.Builder(), columnar.Reading()
    found = await read_columns(role, node_query, params, reading)
    if found.count and "id" not in found.held:
        raise ApiError(
            400,
            "gds.node_query_without_id",
            f"{procedure}: the node query answers an `id` column",
        )

    def nodes() -> list[tuple[str, Column]]:
        if not found.count:
            return []
        ids = _node_ids(procedure, "node query", "id", found)
        labels = found.values("labels") if "labels" in found.held else [None] * found.count
        sets, set_of = _numbers([_labels_of(value) for value in labels])
        # A node of several rows is what its last says of it.
        last = np.frombuffer(building.rows(ids, sets, set_of), dtype=np.uint32)
        named = [name for name in found.names if name not in ("id", "labels")]
        return [(name, _property(found, name, last)) for name in named]

    properties = await asyncio.to_thread(nodes)
    joined = await read_columns(role, relationship_query, params, reading)
    if joined.count and not {"source", "target"} <= set(joined.held):
        raise ApiError(
            400,
            "gds.relationship_query_without_ends",
            f"{procedure}: the relationship query answers `source` and `target` columns",
        )

    def relationships() -> compiled.Graph:
        if joined.count:
            ends = "relationship query"
            sources = _node_ids(procedure, ends, "source", joined)
            targets = _node_ids(procedure, ends, "target", joined)
            missing = building.first_missing(sources, targets)
            if missing is not None and config["validateRelationships"]:
                row, end = missing
                node = int((sources if end == "source" else targets)[row])
                raise ApiError(
                    400,
                    "gds.relationship_end_not_projected",
                    f"Failed to load a relationship because its {end}-node with id {node} is "
                    "not part of the node query or projection. To ignore the relationship, set "
                    "the configuration parameter `validateRelationships` to false.",
                    end=end,
                    id=node,
                )
            building.relate(sources, targets, *_types(joined), "NATURAL")
        return building.finish(properties)

    graph = await asyncio.to_thread(relationships)
    orientations = dict.fromkeys(graph.types(), "NATURAL")
    return Projection(
        name=name,
        graph=graph,
        projected={"nodeQuery": node_query, "relationshipQuery": relationship_query},
        configuration=_plain(config),
        orientations=orientations,
    )
