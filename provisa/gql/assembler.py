# Copyright (c) 2026 Kenneth Stott
# Canary: 8c5e1a3f-7b2d-4f6a-9c8e-2d4b6f8a1c3e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Post-execution response assembler for Cypher query results.

Deserializes JSON columns from raw rows into typed Node, Edge, and Path objects.
Groups path rows sharing the same _path_id into a single Path per group.
"""

# Requirements: REQ-349, REQ-350, REQ-394, REQ-778

from __future__ import annotations

import itertools
import json
import math
from collections.abc import Callable, Collection, Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, TypeVar

from sqlalchemy import bindparam, select, update
from sqlalchemy.exc import IntegrityError

from provisa.core.ir_types import CalendarText, infinity_of
from provisa.core.numeric_type import FLOAT_SPECIALS
from provisa.core.schema_org import node_ids, rel_ids
from provisa.gql import given_maps, virtual
from provisa.gql.translator_types import CUT_COLUMN, GraphVarKind, PathDepthExceeded


class CypherAssemblyError(Exception):
    """Raised when a graph column cannot be deserialized."""


@dataclass
class Node:  # REQ-350
    id: str | int
    label: str
    table_label: str
    properties: dict[str, Any]
    # REQ-2168: made by the statement (gql/virtual.py), its id its own number; and every label it
    # was given.
    virtual: bool = False
    labels: list[str] | None = None


@dataclass
class Edge:  # REQ-350
    id: str | int
    type: str
    start_node: Node
    end_node: Node
    properties: dict[str, Any]
    # REQ-1586: the junction table an edge's attributes were read from; None on an FK/PK edge.
    junction_table: str | None = None
    # REQ-2168: made by the statement (gql/virtual.py), its id its own number.
    virtual: bool = False


@dataclass
class Path:  # REQ-350
    nodes: list[Node]
    edges: list[Edge]


def take_cut(rows: list[dict], of_plan: list | None) -> list[dict]:  # REQ-2135
    """The rows of a SPARQL statement without the cut column. When a property path bounded by the
    depth limit was cut there, the statement says so through its warnings (REQ-1350), on whichever surface answers it: onto the
    plan's own list (``of_plan``) and the request's collector, or the collector alone where the
    rows came from no one plan. A statement with no such path carries no cut column."""
    cut = False
    out: list[dict] = []
    for row in rows:
        key = next((k for k in row if k.lower() == CUT_COLUMN), None)
        if key is None:
            out.append(row)
            continue
        cut = cut or bool(row[key])
        out.append({k: v for k, v in row.items() if k != key})
    if cut:
        say_cut(of_plan)
    return out


def say_cut(of_plan: list | None) -> None:  # REQ-2135
    """Warn that a property path was cut at the depth limit, as :func:`take_cut` has it."""
    from provisa.core import settings_registry
    from provisa.core.statement_warnings import ServerWarning, tell, warn

    limit = settings_registry.value("graph.depth_limit")
    warning = ServerWarning(
        code="statement.path_cut",
        params={"limit": limit},
        message=(
            f"A path with no upper bound was cut at the graph depth limit of {limit} "
            "hops: paths longer than that are missing from the answer."
        ),
    )
    if of_plan is None:
        warn(warning)
    else:
        tell(warning, of_plan)


def take_overrun(rows: list[dict]) -> list[dict]:  # REQ-348
    """The rows of a Cypher statement without the cut column. A Cypher walk with no upper bound
    takes the maximum depth (graph.depth_limit); one that reached it and could still go on fails
    by name (:class:`PathDepthExceeded`), never answered cut short."""
    out: list[dict] = []
    for row in rows:
        key = next((k for k in row if k.lower() == CUT_COLUMN), None)
        if key is None:
            out.append(row)
            continue
        if row[key]:
            from provisa.core import settings_registry

            # 1 is a walk cut there; a shortest path search that stopped short carries one more
            # than the hops it searched (_Translator._cut_column).
            searched = int(row[key]) - 1
            raise PathDepthExceeded(
                searched if searched > 0 else settings_registry.value("graph.depth_limit")
            )
        out.append({k: v for k, v in row.items() if k != key})
    return out


def answered_columns(column_names: list[str]) -> list[str]:
    """The columns a read answers, as the statement names them, rows or none (UNWIND [] AS x
    RETURN x answers the column x): the engine's, less the depth-limit column (REQ-2135). The
    same on every Cypher surface: what a read of no rows names (Bolt's fields, HTTP's columns)."""
    return [c for c in column_names if c != CUT_COLUMN]


def assemble_rows(  # REQ-349, REQ-350
    raw_rows: list[dict],
    graph_vars: dict[str, GraphVarKind],
) -> list[dict]:
    """Deserialize graph columns in raw_rows and collapse path groups.

    For NODE columns: JSON → Node dataclass.
    For EDGE columns: JSON → Edge dataclass (with embedded start/end Node).
    For PATH columns: rows sharing _path_id are grouped → Path dataclass.
    Scalar columns are passed through unchanged.
    """
    if not raw_rows:
        return []

    # the engine lowercases unquoted column aliases; normalize graph_vars to match.
    graph_vars = {k.lower(): v for k, v in graph_vars.items()}

    path_cols = {k for k, v in graph_vars.items() if v == GraphVarKind.PATH}

    if path_cols:
        return _assemble_with_paths(raw_rows, graph_vars, path_cols)

    return [_assemble_row(row, graph_vars) for row in raw_rows]


class RowAssembly:  # REQ-145, REQ-349, REQ-350, REQ-1204
    """:func:`take_overrun` and :func:`assemble_rows` of a result read batch by batch, so none of it
    is held but the batch at hand: :meth:`feed` answers the rows of one batch, :meth:`end` what was
    held when the read ended. Rows are answered in the order they came.

    The rows of one path (``_path_id``) come together, and may be split over two batches: the path
    a batch ends in is held until a row of another comes, or the end."""

    def __init__(self, graph_vars: dict[str, GraphVarKind]) -> None:
        self._graph_vars = graph_vars
        self._has_paths = GraphVarKind.PATH in graph_vars.values()
        self._open: list[dict] = []

    def feed(self, raw_rows: list[dict]) -> list[dict]:
        """The assembled rows ``raw_rows``, the next batch of the read, complete. A walk cut at
        the depth limit raises (:func:`take_overrun`, REQ-348)."""
        rows = take_overrun(raw_rows)
        if not self._has_paths or not rows or "_path_id" not in rows[0]:
            return assemble_rows(rows, self._graph_vars)
        out: list[dict] = []
        for path_id, of_path in itertools.groupby(rows, key=lambda row: row["_path_id"]):
            if self._open and self._open[0]["_path_id"] != path_id:
                out.extend(self.end())
            self._open.extend(of_path)
            if path_id is None:  # rows of no path: each is whole on its own
                out.extend(self.end())
        return out

    def end(self) -> list[dict]:
        """The rows of the path still held, assembled; none when none is."""
        rows, self._open = self._open, []
        return assemble_rows(rows, self._graph_vars)


def _assemble_row(row: dict, graph_vars: dict[str, GraphVarKind]) -> dict:
    # graph_vars keys are already lowercased by assemble_rows; match row keys case-insensitively.
    result: dict = {}
    for key, value in row.items():
        kind = graph_vars.get(key.lower())
        if kind is not None:
            result[key] = _deserialize_graph_value(key, value, kind)
        else:
            result[key] = value
    return result


def _json_list(col: str, value: Any) -> Any:
    """A list literal of values of several types, each decoded from the JSON it was encoded to --
    whether the engine hands the list back as a list or as its JSON text."""
    try:
        if isinstance(value, str):
            value = json.loads(value)
        if isinstance(value, list):
            return [json.loads(v) if isinstance(v, str) else v for v in value]
    except json.JSONDecodeError as exc:
        raise CypherAssemblyError(f"Malformed JSON in list column {col!r}: {exc}") from exc
    raise CypherAssemblyError(f"Unexpected list column value type for {col!r}: {type(value)}")


def _answered_json(value: Any) -> Any:
    """A decoded JSON value as the answer holds it: a virtual node by its number, and a value of a
    map the client gave as the value it was (given_maps)."""
    return virtual.numbered(given_maps.decoded(value))


def _deserialize_graph_value(col: str, value: Any, kind: GraphVarKind) -> Any:
    if value is None:
        return None
    if kind == GraphVarKind.JSON_LIST:
        return _answered_json(_json_list(col, value))
    if kind == GraphVarKind.JSON_VALUE:
        try:
            return _answered_json(json.loads(value) if isinstance(value, str) else value)
        except json.JSONDecodeError as exc:
            raise CypherAssemblyError(f"Malformed JSON in column {col!r}: {exc}") from exc
    if kind == GraphVarKind.PROPERTIES:
        try:
            held = json.loads(value) if isinstance(value, str) else value
        except json.JSONDecodeError as exc:
            raise CypherAssemblyError(f"Malformed JSON in column {col!r}: {exc}") from exc
        if not isinstance(held, dict):
            raise CypherAssemblyError(f"properties() in {col!r} is no map: {held!r}")
        return {k: v for k, v in held.items() if v is not None}
    if kind == GraphVarKind.DURATION:  # REQ-2173
        from provisa.gql.temporal import Duration

        if value[0] is None:
            # A null interval's parts are each null: the duration is null (REQ-2173).
            return None
        months, days, micros = (int(v) for v in value)
        return Duration(months, days, micros)
    if kind == GraphVarKind.DURATION_LIST:  # REQ-2173
        from provisa.gql.temporal import Duration

        # A null item's parts are each null.
        return [None if item[0] is None else Duration(*(int(v) for v in item)) for item in value]
    if kind == GraphVarKind.POINT:
        from provisa.gql.spatial import returned

        return returned(list(value))
    if kind == GraphVarKind.ZONED:  # REQ-2173
        from provisa.gql.temporal import zoned_value

        instant, zone = value
        return zoned_value(int(instant), str(zone))
    if kind in (GraphVarKind.MAP, GraphVarKind.TERM):
        # REQ-1991: a declared object column; an engine hands it back as JSON text or decoded.
        # REQ-2135: an RDF term likewise, its IRI built from it by the answer's writer.
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError as exc:
                raise CypherAssemblyError(f"Malformed JSON in map column {col!r}: {exc}") from exc
        return value
    data: Any
    try:
        if isinstance(value, str):
            data = json.loads(value)
        elif isinstance(value, dict):
            data = value
        elif isinstance(value, list) and kind in (
            GraphVarKind.NODE,
            GraphVarKind.EDGE,
            GraphVarKind.ELEMENT,
        ):
            # A list of nodes or relationships the engine hands back as a list of JSON values (a
            # session walk's, REQ-751), each its text or decoded.
            data = [json.loads(v) if isinstance(v, str) else v for v in value]
        else:
            raise CypherAssemblyError(
                f"Unexpected graph column value type for {col!r}: {type(value)}"
            )
    except (json.JSONDecodeError, TypeError) as exc:
        raise CypherAssemblyError(f"Malformed JSON in graph column {col!r}: {exc}") from exc

    if kind == GraphVarKind.NODE:
        if isinstance(data, list):
            return _elements(data, _parse_node)
        return _parse_node(data)
    if kind == GraphVarKind.EDGE:
        if isinstance(data, list):
            return _elements(data, _parse_edge)
        return _parse_edge(data)
    if kind in (GraphVarKind.PASSTHROUGH, GraphVarKind.ELEMENT):
        return _any_element(data)
    if kind == GraphVarKind.PATH:
        return _parse_path(data)


def _any_element(data: Any) -> Any:
    """A value of a column of no one kind (a union's end or relationship, a UNION whose parts return
    several): a list of nodes or relationships, a relationship, a node or a path, as its JSON
    says."""
    if isinstance(data, list):
        return _elements(data, _any_element)
    if "type" in data and ("identity" in data or "startNode" in data or "start_node" in data):
        return _parse_edge(data)
    # A walk's path names its ends alone; a node always names its label.
    if "label" not in data and ("nodes" in data or "start" in data):
        return _parse_path(data)
    return _parse_node(data)


def _parse_path(data: dict) -> Path | None:
    """A path; None where a node or relationship of it is null."""
    if "nodes" in data and "edges" in data:
        nodes = [_parse_node(n) for n in data["nodes"]]
        edges = [_parse_edge(e) for e in data["edges"]]
        # A path through a node or relationship that is null is no path: null.
        if any(n is None for n in nodes) or any(e is None for e in edges):
            return None
        return Path(nodes=_present(nodes), edges=_present(edges))
    # Flat-JOIN path: {start, end, length} — build stub path
    start_id = str(data.get("start", ""))
    end_id = str(data.get("end", ""))
    start_node = Node(id=start_id, label="", table_label="", properties={})
    end_node = Node(id=end_id, label="", table_label="", properties={})
    return Path(nodes=[start_node, end_node], edges=[])


_T = TypeVar("_T")


def _elements(data: list, parse: Callable[[dict], _T | None]) -> list:
    """A list of nodes or relationships, each its JSON (text or decoded): each parsed, an
    OPTIONAL MATCH's null left out; a list in it (collect(nodes(p)): one list per row) is a list
    of them in turn."""
    out: list = []
    for item in data:
        if isinstance(item, str):
            item = json.loads(item)
        if isinstance(item, list):
            out.append(_elements(item, parse))
        elif isinstance(item, dict):
            parsed = parse(item)
            if parsed is not None:
                out.append(parsed)
    return out


def _present(items: list[_T | None]) -> list[_T]:
    """The items that are something: an OPTIONAL MATCH that matched nothing adds no element."""
    return [i for i in items if i is not None]


def _parse_node(data: dict) -> Node | None:
    """A node, or None when its key is null: an OPTIONAL MATCH that matched nothing gives null, as
    Neo4j does, never a node of nulls."""
    if data.get("id") is None:
        return None
    if data.get("virtual") is True:
        return _virtual_node(virtual.parts_read(data))
    raw_props = (
        data["properties"]
        if "properties" in data and isinstance(data["properties"], dict)
        else {k: v for k, v in data.items() if k not in ("id", "label", "tableLabel", "properties")}
    )
    return Node(
        id=str(data.get("id", "")),
        label=str(data.get("label", "")),
        table_label=str(data.get("tableLabel", "")),
        properties={k: v for k, v in raw_props.items() if v is not None},
    )


def _virtual_node(data: dict) -> Node:  # REQ-2168
    labels = data["labels"]
    if labels is None:
        # Made from a node that names its one label (a model node).
        labels = [data["label"]]
    return Node(
        id=virtual.number_of(data["id"]),
        label=data["label"],
        table_label="",
        properties={k: v for k, v in data["properties"].items() if v is not None},
        virtual=True,
        labels=labels,
    )


def _end_of(data: dict, keys: tuple[str, str], id_key: str | None) -> dict | None:
    """One end of an edge as a node's JSON: its node object, or a stub of its id (an edge carrying
    only ``start``/``end``, or a legacy edge naming its end by id). None when the end is null."""
    raw = data.get(keys[0]) or data.get(keys[1])
    if isinstance(raw, dict):
        return raw
    ident = data.get(id_key) if id_key is not None else raw
    if ident is None:
        return None
    return {"id": str(ident), "label": "", "properties": {}}


def _parse_edge(data: dict) -> Edge | None:
    if data.get("virtual") is True:
        data = virtual.parts_read(data)
    # Support both Neo4j format (identity/start/end) and legacy format (id/startNode/endNode).
    has_neo4j = "identity" in data
    edge_id = str(data.get("identity", "")) if has_neo4j else str(data.get("id", ""))
    start_raw = _end_of(data, ("startNode", "start_node"), "start" if has_neo4j else None)
    end_raw = _end_of(data, ("endNode", "end_node"), "end" if has_neo4j else None)
    start_node = _parse_node(start_raw) if start_raw is not None else None
    end_node = _parse_node(end_raw) if end_raw is not None else None
    if start_node is None or end_node is None:
        return None  # a relationship with a null end is null (an OPTIONAL MATCH matched nothing)
    if data.get("virtual") is True:  # REQ-2168
        return Edge(
            id=virtual.number_of(data["identity"]),
            type=data["type"],
            start_node=start_node,
            end_node=end_node,
            properties={k: v for k, v in data["properties"].items() if v is not None},
            virtual=True,
        )
    raw_props = (
        data["properties"]
        if "properties" in data and isinstance(data["properties"], dict)
        else {
            k: v
            for k, v in data.items()
            if k
            not in (
                "id",
                "identity",
                "type",
                "start",
                "end",
                "startNode",
                "endNode",
                "start_node",
                "end_node",
                "properties",
                "junctionTable",
            )
        }
    )
    return Edge(
        id=edge_id,
        type=str(data.get("type", "")),
        start_node=start_node,
        end_node=end_node,
        # A property with no value is no property, as a node's (_parse_node).
        properties={k: v for k, v in raw_props.items() if v is not None},
        junction_table=data.get("junctionTable"),
    )


def _assemble_with_paths(
    raw_rows: list[dict],
    graph_vars: dict[str, GraphVarKind],
    path_cols: set[str],
) -> list[dict]:
    """Group rows by _path_id and collapse into Path objects."""
    # Partition rows that have _path_id from those that don't
    has_path_id = "_path_id" in (raw_rows[0].keys() if raw_rows else set())

    if not has_path_id:
        # No _path_id column — treat each row individually
        return [_assemble_row(row, graph_vars) for row in raw_rows]

    # Group by _path_id
    path_groups: dict[str, list[dict]] = {}
    non_path_rows: list[dict] = []

    for row in raw_rows:
        path_id = row.get("_path_id")
        if path_id is not None:
            path_groups.setdefault(str(path_id), []).append(row)
        else:
            non_path_rows.append(_assemble_row(row, graph_vars))

    result: list[dict] = []

    for path_id, group in path_groups.items():
        # Sort by _depth
        group.sort(key=lambda r: r.get("_depth", 0))
        path_result: dict = {}

        for col in path_cols:
            nodes: list[Node] = []
            edges: list[Edge] = []
            for row in group:
                val = row.get(col)
                if val is not None:
                    if isinstance(val, str):
                        try:
                            data = json.loads(val)
                        except json.JSONDecodeError as exc:
                            raise CypherAssemblyError(
                                f"Malformed JSON in path column {col!r}: {exc}"
                            ) from exc
                    elif isinstance(val, dict):
                        data = val
                    else:
                        continue

                    # Extract nodes and edges arrays from path data
                    if "nodes" in data and "edges" in data:
                        found = [_parse_node(n) for n in data["nodes"]]
                        found_edges = [_parse_edge(e) for e in data["edges"]]
                    elif "id" in data and "label" in data:
                        found, found_edges = [_parse_node(data)], []
                    elif "id" in data and "type" in data:
                        found, found_edges = [], [_parse_edge(data)]
                    else:
                        continue
                    nodes.extend(_present(found))
                    edges.extend(_present(found_edges))

            path_result[col] = Path(nodes=nodes, edges=edges)

        # Include scalar columns from first row
        first_row = group[0]
        for key, value in first_row.items():
            if (
                key.startswith("_path_id")
                or key.startswith("_depth")
                or key.startswith("_direction")
            ):
                continue
            if key not in path_cols and key not in path_result:
                path_result[key] = value

        result.append(path_result)

    result.extend(non_path_rows)
    return result


def _walk_for_nodes(
    v: Any, out: dict[str, tuple[str, dict]], overlaid_labels: frozenset[str] = frozenset()
) -> None:
    """Recursively collect node dicts from serialized graph output.

    A node dict has 'id' (composite string label|pk), 'label', 'properties',
    and no 'startNode' key. One of a label in ``overlaid_labels`` is collected by its identity
    alone: the label and properties it was read with are a graph session's.
    """
    if isinstance(v, dict):
        if (
            "id" in v
            and "label" in v
            and "properties" in v
            and "startNode" not in v
            and isinstance(v["id"], str)
            and "|" in v["id"]
        ):
            if v["label"] not in overlaid_labels:
                out[v["id"]] = (v["label"], v.get("properties") or {})
            else:
                out.setdefault(v["id"], (v["id"].partition("|")[0], {}))
        if "startNode" in v:
            _walk_for_nodes(v["startNode"], out, overlaid_labels)
        if "endNode" in v:
            _walk_for_nodes(v["endNode"], out, overlaid_labels)
        for val in v.values():
            if isinstance(val, (dict, list)):
                _walk_for_nodes(val, out, overlaid_labels)
    elif isinstance(v, list):
        for item in v:
            _walk_for_nodes(item, out, overlaid_labels)


def _apply_id_map(v: Any, id_map: dict[str, int]) -> Any:
    """Replace composite string node IDs with integers from id_map."""
    if isinstance(v, dict):
        if "id" in v and isinstance(v["id"], str) and v["id"] in id_map and "startNode" not in v:
            v = {**v, "id": id_map[v["id"]]}
        if "startNode" in v or "endNode" in v:
            new_v = dict(v)
            if "startNode" in new_v:
                new_v["startNode"] = _apply_id_map(new_v["startNode"], id_map)
            if "endNode" in new_v:
                new_v["endNode"] = _apply_id_map(new_v["endNode"], id_map)
            # Update flat start/end to match integer IDs
            if isinstance(new_v.get("start"), str) and new_v["start"] in id_map:
                new_v["start"] = id_map[new_v["start"]]
            if isinstance(new_v.get("end"), str) and new_v["end"] in id_map:
                new_v["end"] = id_map[new_v["end"]]
            return new_v
        if "label" in v and "properties" in v:
            return v
        # A path, or a map holding nodes ({node1: n, rel: r}): each value's node IDs are
        # replaced, so two nodes a map holds are never one id (0) to the client.
        return {k: _apply_id_map(val, id_map) for k, val in v.items()}
    if isinstance(v, list):
        return [_apply_id_map(item, id_map) for item in v]
    return v


def _walk_for_edges(
    v: Any,
    out: dict[str, tuple[str, dict]],
    overlaid_types: frozenset[str] = frozenset(),
) -> None:
    """Recursively collect edge dicts from serialized graph output.

    An edge dict has 'identity' (composite string "Type:startPk-endPk"), 'type',
    and 'startNode'. One of a type in ``overlaid_types`` is collected by its identity alone: its
    properties may be a graph session's.
    """
    if isinstance(v, dict):
        if "identity" in v and "type" in v and "startNode" in v and isinstance(v["identity"], str):
            kind = str(v.get("type", ""))
            if kind not in overlaid_types:
                out[v["identity"]] = (kind, v.get("properties") or {})
            else:
                out.setdefault(v["identity"], (kind, {}))
        for val in v.values():
            if isinstance(val, (dict, list)):
                _walk_for_edges(val, out, overlaid_types)
    elif isinstance(v, list):
        for item in v:
            _walk_for_edges(item, out, overlaid_types)


def _apply_rel_id_map(v: Any, rel_map: dict[str, int]) -> Any:
    """Replace composite string edge identities with integers from rel_map."""
    if isinstance(v, dict):
        if (
            "identity" in v
            and "type" in v
            and isinstance(v.get("identity"), str)
            and v["identity"] in rel_map
        ):
            v = {**v, "identity": rel_map[v["identity"]]}
        return {k: _apply_rel_id_map(val, rel_map) for k, val in v.items()}
    if isinstance(v, list):
        return [_apply_rel_id_map(item, rel_map) for item in v]
    return v


# Composite ids read per statement: well under every store's bound-parameter limit.
_ID_BATCH = 500


#: REQ-2404: where a request's own reads put the number of each node and of each relationship they
#: register or read, by its identity: what the compiled adapter answers later ones with
#: (provisa/api/http_cypher.py). None when nothing keeps them.
registered_ids: ContextVar[tuple[dict[str, int], dict[str, int]] | None] = ContextVar(
    "provisa_registered_ids", default=None
)


async def _register_ids(
    model_db: Any, table: Any, kind_column: str, found: dict[str, tuple[str, dict]]
) -> dict[str, int]:
    """The durable id of each composite id in ``found`` (its kind and properties), registered in
    ``table`` (node_ids or rel_ids) in batched statements: the held rows are read in one statement
    per batch, and the new rows and the rows whose kind or properties change are written in one
    transaction -- not a read and an upsert per item, which made one Cypher read of a few hundred
    nodes hundreds of control-plane commits, and readers running at once queued on them. A held
    row's properties are merged with the read's, the read's winning (REQ-394).

    Every row is written in the order of its composite id, not the order the read met it: two
    sessions registering the same rows at once lock them in one order, so the second waits for the
    first. In two orders each held a row the other wanted, and PostgreSQL ended one of the reads
    with ``deadlock detected``."""
    wanted = {
        cid: (kind, {k: v for k, v in props.items() if v is not None})
        for cid, (kind, props) in sorted(found.items(), key=lambda item: item[0])
    }
    cids = list(wanted)
    changed_stmt = (
        update(table)
        .where(table.c.composite_id == bindparam("b_composite_id"))
        .values(
            {
                kind_column: bindparam("b_kind"),
                "properties": bindparam("b_properties", type_=table.c.properties.type),
            }
        )
    )

    async def held_rows(of: list[str]) -> dict[str, tuple[int, str, dict]]:
        held: dict[str, tuple[int, str, dict]] = {}
        for at in range(0, len(of), _ID_BATCH):
            result = await conn.execute_core(
                select(
                    table.c.composite_id, table.c.id, table.c[kind_column], table.c.properties
                ).where(table.c.composite_id.in_(of[at : at + _ID_BATCH]))
            )
            held.update({r[0]: (r[1], r[2], r[3] or {}) for r in result.fetchall()})
        return held

    async with model_db.acquire() as conn:
        while True:
            held = await held_rows(cids)
            new = [
                {"composite_id": cid, kind_column: kind, "properties": props}
                for cid, (kind, props) in wanted.items()
                if cid not in held
            ]
            changed = []
            # By ``wanted``, not ``held``: the store returns held rows in an order of its own.
            for cid, (kind, props) in wanted.items():
                if cid not in held:
                    continue
                _id, kind_was, props_was = held[cid]
                merged = {**props_was, **props}
                if kind != kind_was or merged != props_was:
                    changed.append({"b_composite_id": cid, "b_kind": kind, "b_properties": merged})
            try:
                async with conn.transaction():
                    await conn.execute_core_many(table.insert(), new)
                    await conn.execute_core_many(changed_stmt, changed)
            except IntegrityError:
                # Lost a race: another read registered one of the new ids first, so it is held now
                # and the next pass reads it. Only a race leaves one held -- with none, the INSERT
                # was refused by a constraint, and that is raised, not tried again.
                if not await held_rows([row["composite_id"] for row in new]):
                    raise
                continue
            break
        if new:
            held.update(await held_rows([row["composite_id"] for row in new]))
    ids = {cid: row[0] for cid, row in held.items()}
    told = registered_ids.get()
    if told is not None:
        told[0 if table is node_ids else 1].update(ids)
    return ids


async def register_rel_ids(
    serializable_rows: list[dict],
    model_db: Any,
    *,
    overlaid_types: frozenset[str] = frozenset(),
) -> None:
    """Register all graph relationships in rel_ids; replace composite edge identities with ints.

    Mutates serializable_rows in place.  No-op if model_db is None or no edges found.
    Mirrors register_node_ids so relationships get durable IDs the same way nodes do. A graph
    session's own relationship (REQ-2176) has its number already (``seam.identified``); one of a
    type in ``overlaid_types``, which the session holds relationships of too, is registered by
    its identity alone.
    """
    if model_db is None:
        return

    edges: dict[str, tuple[str, dict]] = {}
    for row in serializable_rows:
        for v in row.values():
            _walk_for_edges(v, edges, overlaid_types)

    if not edges:
        return

    rel_map = await _register_ids(model_db, rel_ids, "rel_type", edges)
    for i, row in enumerate(serializable_rows):
        serializable_rows[i] = {k: _apply_rel_id_map(v, rel_map) for k, v in row.items()}


async def register_node_ids(  # REQ-394
    serializable_rows: list[dict], model_db: Any, *, overlaid_labels: frozenset[str] = frozenset()
) -> None:
    """Register all graph nodes in node_ids; replace composite string IDs with integers.

    Mutates serializable_rows in place.  No-op if model_db is None or no nodes found. A graph
    session's own node (REQ-2176) has its number already (``seam.identified``); a model node of a
    label in ``overlaid_labels``, which the session tags or gives properties, is registered by its
    identity alone, never with what the session holds of it.
    """
    if model_db is None:
        return

    nodes: dict[str, tuple[str, dict]] = {}
    for row in serializable_rows:
        for v in row.values():
            _walk_for_nodes(v, nodes, overlaid_labels)

    if not nodes:
        return

    id_map = await _register_ids(model_db, node_ids, "label", nodes)
    for i, row in enumerate(serializable_rows):
        serializable_rows[i] = {k: _apply_id_map(v, id_map) for k, v in row.items()}


async def registered_numbers(  # REQ-394, REQ-2404
    nodes: dict[str, tuple[str, dict]], edges: dict[str, tuple[str, dict]], model_db: Any
) -> tuple[dict[str, int], dict[str, int]]:
    """The number of each of ``nodes`` and ``edges`` (its label or type, and its properties, by
    identity), registered as :func:`register_node_ids` and then :func:`register_rel_ids` do those
    of rows. None has one where there is no ``model_db``, as there."""
    if model_db is None:
        return {}, {}
    node_numbers = await _register_ids(model_db, node_ids, "label", nodes) if nodes else {}
    return node_numbers, (
        await _register_ids(model_db, rel_ids, "rel_type", edges) if edges else {}
    )


@dataclass(frozen=True)
class NumberTexts:  # REQ-778
    """Where a text of an answer is a number: an engine writes a number JSON cannot carry, inside
    JSON it builds, as a string (REQ-1908), which only the registered type tells from a text.
    ``columns``: the answer's columns that are arrays of decimals. ``nodes`` and ``edges``: the
    number properties of each node label and of each junction table's relationships; a label not
    among them has none."""

    columns: frozenset[str] = frozenset()
    nodes: Mapping[str, frozenset[str]] = field(default_factory=dict)
    edges: Mapping[str, frozenset[str]] = field(default_factory=dict)


def non_finite(rows: list[dict], texts: NumberTexts) -> tuple[str, str] | None:
    """The first column of ``rows`` holding Infinity or NaN anywhere in its value, and which it is
    (REQ-778): JSON has neither. ``texts``: where a text is a number. Read before
    ``to_serializable``, which writes a decimal as text."""

    def _held(properties: dict[str, Any], numbers: Collection[str]) -> str | None:
        return next(
            (v for v in (_in(p, name in numbers) for name, p in properties.items()) if v), None
        )

    def _in(value: Any, number: bool) -> str | None:
        if isinstance(value, float):
            if math.isfinite(value):
                return None
            return "NaN" if math.isnan(value) else ("Infinity" if value > 0 else "-Infinity")
        if isinstance(value, Decimal):
            if value.is_finite():
                return None
            return "NaN" if value.is_nan() else ("Infinity" if value > 0 else "-Infinity")
        if isinstance(value, str):
            # Compared, never read as a number: PostgreSQL's money is a number type whose text is
            # its currency's ("$1,234.50").
            return value if number and value in FLOAT_SPECIALS else None
        if isinstance(value, Node):
            return _held(value.properties, texts.nodes.get(value.label, ()))
        if isinstance(value, Edge):
            of_edge = texts.edges.get(value.junction_table or "", ())
            return (
                _held(value.properties, of_edge)
                or _in(value.start_node, False)
                or _in(value.end_node, False)
            )
        if isinstance(value, Path):
            held: Iterable[Any] = (*value.nodes, *value.edges)
        elif isinstance(value, dict):
            held = value.values()
        elif isinstance(value, (list, tuple)):
            held = value
        else:
            return None
        return next((v for v in (_in(each, number) for each in held) if v is not None), None)

    for row in rows:
        for column, value in row.items():
            found = _in(value, column in texts.columns)
            if found is not None:
                return column, found
    return None


def non_finite_message(column: str, value: str) -> str:  # REQ-778
    """What a refusal of an answer holding :func:`non_finite` says, on every Cypher HTTP surface."""
    return f"The answer holds a number JSON cannot carry: {column} is {value}"


def to_serializable(obj: Any, *, keep_values: bool = False) -> Any:  # REQ-349, REQ-350
    """Recursively convert Node/Edge/Path to JSON-serializable dicts. A temporal value is
    written as Cypher writes it, and a decimal (a sized numeric) as the string of its exact
    digits (REQ-1961); a date Python's calendar cannot hold and an infinite one, which openCypher
    has no form for, as PostgreSQL's JSON writes it (REQ-1908); unless ``keep_values`` (Bolt, which sends a temporal value as its own
    structure, REQ-2173, and packs a decimal's digits itself)."""
    import datetime
    from decimal import Decimal

    from provisa.gql.spatial import Point
    from provisa.gql.temporal import Duration

    if isinstance(obj, Node):
        return {
            "id": obj.id,
            "label": obj.label,
            "tableLabel": obj.table_label,
            "properties": to_serializable(obj.properties, keep_values=keep_values),
            # REQ-2168: omitted on any other node, so a consumer tests presence.
            **({"labels": obj.labels, "virtual": True} if obj.virtual else {}),
        }
    if isinstance(obj, Edge):
        return {
            "identity": obj.id,
            "start": obj.start_node.id,
            "end": obj.end_node.id,
            "type": obj.type,
            "properties": to_serializable(obj.properties, keep_values=keep_values),
            "startNode": to_serializable(obj.start_node, keep_values=keep_values),
            "endNode": to_serializable(obj.end_node, keep_values=keep_values),
            # REQ-1586: omitted entirely on an FK/PK edge, so a consumer tests presence, not null.
            **({} if obj.junction_table is None else {"junctionTable": obj.junction_table}),
            **({"virtual": True} if obj.virtual else {}),  # REQ-2168
        }
    if isinstance(obj, Path):
        return {
            "nodes": [to_serializable(n, keep_values=keep_values) for n in obj.nodes],
            "edges": [to_serializable(e, keep_values=keep_values) for e in obj.edges],
        }
    if isinstance(obj, dict):
        return {k: to_serializable(v, keep_values=keep_values) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_serializable(i, keep_values=keep_values) for i in obj]
    if keep_values and isinstance(obj, (datetime.date, datetime.time, Duration, Point, Decimal)):
        # REQ-1961 (amended 2026-11-23): Bolt sends a decimal as the string of its exact digits
        # (bolt.packstream), never rounded through a float here.
        return obj
    if isinstance(obj, Point):
        return obj.as_map()
    if isinstance(obj, Duration):  # REQ-2173: as Cypher writes it
        return obj.iso()
    if isinstance(obj, CalendarText):
        # REQ-1908: a BC date or one past year 9999, in the JSON form every surface writes.
        return obj.iso_text
    if sign := infinity_of(obj):
        return "infinity" if sign > 0 else "-infinity"
    if isinstance(obj, (datetime.date, datetime.time)):  # REQ-2173: as Cypher writes it
        from provisa.gql.temporal import cypher_text

        return cypher_text(obj)
    if isinstance(obj, Decimal):
        # REQ-1961, REQ-2171: its exact digits, never rounded through a float; a JSON answer
        # writes them as its setting says (a number, or their string), any other as their string.
        from provisa.core.numeric_type import DecimalText, decimal_text

        text = decimal_text(obj)
        return DecimalText(text) if obj.is_finite() else text
    return obj
