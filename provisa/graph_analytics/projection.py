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

import re
from decimal import Decimal
from typing import Any

import networkx as nx

from provisa.api.errors import ApiError
from provisa.graph_analytics.catalog import ALL_NODES, ALL_RELATIONSHIPS, Projection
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
    """The rows ``cypher`` answers, run as ``role`` through the pipeline every Cypher read takes.

    A projection holds every row the role may read, or none: a read the role's row cap cut, or
    one that fills it where whether it was cut could not be checked (REQ-1949), is refused by
    name, as a command's relation argument is (REQ-1159), never projected from its first rows."""
    from provisa.bolt import session
    from provisa.core.statement_warnings import collecting_apart, tell

    # The read's own warnings, apart from the request's, so a cut is seen even where the request
    # already holds the same warning; each is then the request's too.
    with collecting_apart() as found:
        columns, rows, _redirect = await session._execute_cypher(  # pyright: ignore[reportPrivateUsage]
            cypher, params, role, roles=[role]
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
    return [dict(zip(columns, row)) for row in rows]


#: The warnings of a read its row limit cut, or may have (compiler/row_limit).
_CUT = frozenset({"statement.rows_cut", "statement.rows_cut_unchecked"})


def caller_graph(state: Any, role: str) -> Any:
    """The caller's graph: the label map every Cypher read of ``role`` compiles over."""
    from provisa.bolt.session import _bolt_label_map  # pyright: ignore[reportPrivateUsage]

    return _bolt_label_map(state.contexts[role], role, True, state)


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


def _connect(graph: nx.MultiDiGraph, source: int, target: int, kind: str, orientation: str) -> None:
    """One relationship of the projection, as its orientation keeps it: an undirected one is
    held both ways."""
    if orientation == "REVERSE":
        source, target = target, source
    graph.add_edge(source, target, type=kind)
    if orientation == "UNDIRECTED":
        graph.add_edge(target, source, type=kind)


async def project(
    state: Any,
    role: str,
    name: str,
    node_projection: Any,
    relationship_projection: Any,
    configuration: Any,
) -> Projection:
    """``gds.graph.project``: every node of the projected labels and every relationship of the
    projected types between two of them, each read as the caller."""
    procedure = "gds.graph.project"
    config = configured(procedure, configuration, PROJECT_CONFIG)
    if config["nodeProperties"]:
        raise _unprojected(procedure, "nodeProperties")
    if config["relationshipProperties"]:
        raise _unprojected(procedure, "relationshipProperties")
    caller = caller_graph(state, role)
    by_label = {n.label: n for n in caller.nodes.values()}
    labels = _node_projection(node_projection, list(by_label))
    types = _relationship_projection(
        relationship_projection, {rm.rel_type for rm in caller.relationships.values()}
    )
    held: dict[int, tuple[str, ...]] = {}
    for label, projected in labels.items():
        for row in await read(state, role, f"MATCH (n:{quoted(label)}) RETURN id(n) AS id", {}):
            if projected not in held.setdefault(row["id"], ()):
                held[row["id"]] = (*held[row["id"]], projected)
    graph = nx.MultiDiGraph()
    graph.add_nodes_from(
        (node, {"labels": carried, "properties": {}}) for node, carried in held.items()
    )
    orientations: dict[str, str] = {}
    for rm in caller.relationships.values():
        if rm.rel_type not in types:
            continue
        # A relationship names its ends by their node types; the projection holds nodes by label,
        # which for a domain's table is two ("Shop:Orders").
        source_label = caller.nodes[rm.source_label].label
        target_label = caller.nodes[rm.target_label].label
        if source_label not in labels or target_label not in labels:
            continue
        kind, orientation = types[rm.rel_type]
        orientations[kind] = orientation
        cypher = (
            f"MATCH (a:{quoted(source_label)})-[:{quoted(rm.rel_type)}]->"
            f"(b:{quoted(target_label)}) RETURN id(a) AS source, id(b) AS target"
        )
        for row in await read(state, role, cypher, {}):
            if row["source"] in held and row["target"] in held:
                _connect(graph, row["source"], row["target"], kind, orientation)
    for kind, _orientation in types.values():
        orientations.setdefault(kind, _orientation)
    return Projection(
        name=name,
        graph=graph,
        projected={
            "nodeProjection": {
                projected: {"label": label, "properties": {}} for label, projected in labels.items()
            },
            "relationshipProjection": {
                kind: {
                    "type": source_type,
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


def _node_ids(procedure: str, query: str, column: str, answered: list[Any]) -> list[int]:
    """The id of each node ``query`` answers as ``column``: ``id(n)``, or the node itself. Any
    other integer is refused, a key that may be another node's id."""
    ids: list[int] = []
    for value in answered:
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
    return ids


def _labels_of(value: Any) -> tuple[str, ...]:
    if value is None:
        return (ALL_NODES,)
    if isinstance(value, list):
        return tuple(str(v) for v in value) or (ALL_NODES,)
    return (str(value),)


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
    graph = nx.MultiDiGraph()
    found = await read(state, role, node_query, params)
    if found and "id" not in found[0]:
        raise ApiError(
            400,
            "gds.node_query_without_id",
            f"{procedure}: the node query answers an `id` column",
        )
    for node, row in zip(
        _node_ids(procedure, "node query", "id", [r["id"] for r in found]), found, strict=True
    ):
        properties = {k: _plain(v) for k, v in row.items() if k not in ("id", "labels")}
        graph.add_node(node, labels=_labels_of(row.get("labels")), properties=properties)
    orientations: dict[str, str] = {}
    joined = await read(state, role, relationship_query, params)
    if joined and not {"source", "target"} <= set(joined[0]):
        raise ApiError(
            400,
            "gds.relationship_query_without_ends",
            f"{procedure}: the relationship query answers `source` and `target` columns",
        )
    ends = "relationship query"
    sources = _node_ids(procedure, ends, "source", [r["source"] for r in joined])
    targets = _node_ids(procedure, ends, "target", [r["target"] for r in joined])
    for source, target, row in zip(sources, targets, joined, strict=True):
        for end, node in (("source", source), ("target", target)):
            if node not in graph:
                if not config["validateRelationships"]:
                    break
                raise ApiError(
                    400,
                    "gds.relationship_end_not_projected",
                    f"Failed to load a relationship because its {end}-node with id {node} is "
                    "not part of the node query or projection. To ignore the relationship, set "
                    "the configuration parameter `validateRelationships` to false.",
                    end=end,
                    id=node,
                )
        else:
            kind = str(row["type"]) if row.get("type") is not None else ALL_RELATIONSHIPS
            orientations[kind] = "NATURAL"
            _connect(graph, source, target, kind, "NATURAL")
    return Projection(
        name=name,
        graph=graph,
        projected={"nodeQuery": node_query, "relationshipQuery": relationship_query},
        configuration=_plain(config),
        orientations=orientations,
    )
