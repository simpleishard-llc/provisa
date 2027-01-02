# Copyright (c) 2026 Kenneth Stott
# Canary: 43aab547-d8b1-49de-bafd-dd9628db73e2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The graph walks as system commands (REQ-2402): ``provisa.shortest_path``, ``provisa.neighbors``
and ``provisa.paths``.

Each is a built-in (core/system_commands.yaml) called through the one command invocation on the
surfaces that have no path form of their own: SQL over pgwire, HTTP and Flight SQL, GraphQL,
gRPC, REST and MCP, whose tools of the same names only call them. Cypher and Bolt have
shortestPath natively, so the commands are not bound there: a call there is refused by name as
any command not offered in the language is.

A walk is never a second walker. Each command writes the Cypher pattern its arguments name
(``shortestPath`` / ``allShortestPaths`` for a shortest path, a variable-length pattern for
neighbors and paths) and runs it as the caller through the pipeline every Cypher read takes: the
same path compiler (provisa/gql), governed as the caller, so a node or relationship the caller
cannot read is never walked. An unbounded shortest path is bounded by the graph depth limit
(REQ-2135), as Cypher's is. A label or relationship the caller's graph does not hold is refused by
name before anything runs; a walk that reaches nothing answers zero rows.

A node's key is answered as text, whatever its column's type: one column type for every label.
"""

from __future__ import annotations

import re
from typing import Any

from provisa.api.errors import ApiError

# Requirements: REQ-2402

#: The directions a walk may follow, each as its pattern writes the relationship.
_ARROWS: dict[str, tuple[str, str]] = {
    "out": ("-", "->"),
    "in": ("<-", "-"),
    "both": ("-", "-"),
}

_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def _graph(state: Any, role: str) -> Any:
    """The caller's graph: the label map every Cypher read of ``role`` compiles over."""
    from provisa.bolt.session import _bolt_label_map  # pyright: ignore[reportPrivateUsage]

    return _bolt_label_map(state.contexts[role], role, True, state)


def _node(graph: Any, label: str) -> Any:
    """The node mapping ``label`` names in the caller's graph; refused by name when it holds none."""
    node = next((n for n in graph.nodes.values() if n.label == label), None)
    if node is None:
        raise ApiError(404, "graph.unknown_label", f"Unknown label {label!r}", label=label)
    return node


def _id_property(node: Any) -> str:
    """The Cypher property ``node``'s key is read by; refused where the role is not served it."""
    return node.property_of(node.id_column)


def _property(name: str) -> str:
    return name if _PLAIN_NAME.match(name) else "`" + name.replace("`", "``") + "`"


def _relationship_types(graph: Any, relationships: str) -> list[str]:
    """The relationship types ``relationships`` (comma-separated; empty for any) names; one the
    caller's graph does not hold is refused by name."""
    named = [r.strip() for r in relationships.split(",") if r.strip()]
    held = {rm.rel_type for rm in graph.relationships.values()} | {
        rm.rel_type for rms in graph.aliases.values() for rm in rms
    }
    for name in named:
        if name not in held:
            raise ApiError(
                404,
                "graph.unknown_relationship",
                f"Unknown relationship {name!r}",
                relationship=name,
            )
    return named


def _arrows(direction: str) -> tuple[str, str]:
    if direction not in _ARROWS:
        raise ApiError(
            400,
            "graph.unknown_direction",
            f"direction must be one of {', '.join(_ARROWS)}, not {direction!r}",
            direction=direction,
        )
    return _ARROWS[direction]


def _hops(name: str, value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ApiError(
            400, "graph.hops_below_one", f"{name} must be a whole number of at least 1", name=name
        )
    return value


def _relationship(types: list[str], low: int | None, high: int | None, direction: str) -> str:
    """The relationship pattern: ``-[:A|B*low..high]->`` as ``direction`` writes it."""
    left, right = _arrows(direction)
    typed = ":" + "|".join(types) if types else ""
    span = f"*{low if low is not None else ''}..{high if high is not None else ''}"
    if low is None and high is None:
        span = "*"
    return f"{left}[{typed}{span}]{right}"


def _anchor(var: str, node: Any, param: str) -> str:
    """The condition that holds ``var`` to the node whose key is ``$param``, compared as text."""
    return f"toString({var}.{_property(_id_property(node))}) = ${param}"


async def _walk(state: Any, role: str, cypher: str, params: dict) -> list[dict]:
    """The paths ``cypher`` (one column, ``p``) answers, run as ``role`` through the pipeline every
    Cypher read takes; each as {nodes, edges}."""
    from provisa.bolt import session

    columns, rows, _redirect = await session._execute_cypher(  # pyright: ignore[reportPrivateUsage]
        cypher, params, role, roles=[role]
    )
    (column,) = columns
    assert column == "p", columns
    return [row[0] for row in rows]


def _key(node: dict, keys: dict[str, str]) -> str:
    return str(node["properties"][keys[node["label"]]])


def _steps(path: dict, keys: dict[str, str]) -> list[tuple[str, str, str | None]]:
    """``path`` as its steps from its start: (label, key, the relationship that reached it)."""
    nodes = path["nodes"]
    rels: list[str | None] = [None, *(e["type"] for e in path["edges"])]
    return [(n["label"], _key(n, keys), r) for n, r in zip(nodes, rels, strict=True)]


def _path_rows(paths: list[dict], keys: dict[str, str]) -> list[dict]:
    """One row per step of each path, the paths in one order on every surface."""
    walked = sorted({tuple(_steps(p, keys)) for p in paths}, key=lambda s: (len(s), s))
    return [
        {"path": n, "step": i, "label": label, "key": key, "relationship": rel}
        for n, steps in enumerate(walked, start=1)
        for i, (label, key, rel) in enumerate(steps)
    ]


def _keys(graph: Any) -> dict[str, str]:
    """Each label's key property, of those whose key the role is served: a path through a node of
    any other is refused."""
    return {n.label: _id_property(n) for n in graph.nodes.values() if n.key_readable}


async def shortest_path(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.shortest_path``: the shortest path (every shortest path with
    ``all_shortest``) from one node to another, one row per step."""
    graph = _graph(state, role)
    start = _node(graph, str(args["start_label"]))
    end = _node(graph, str(args["end_label"]))
    types = _relationship_types(graph, str(args["relationships"]))
    max_hops = args["max_hops"]
    high = None if max_hops is None else _hops("max_hops", max_hops)
    walk = "allShortestPaths" if args["all_shortest"] else "shortestPath"
    rel = _relationship(types, None, high, str(args["direction"]))
    cypher = (
        f"MATCH p = {walk}((a:{start.label}){rel}(b:{end.label})) "
        f"WHERE {_anchor('a', start, 'start')} AND {_anchor('b', end, 'end')} RETURN p"
    )
    params = {"start": str(args["start_key"]), "end": str(args["end_key"])}
    return _path_rows(await _walk(state, role, cypher, params), _keys(graph))


async def paths(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.paths``: every path from one node to another within ``max_hops``,
    one row per step."""
    graph = _graph(state, role)
    start = _node(graph, str(args["start_label"]))
    end = _node(graph, str(args["end_label"]))
    types = _relationship_types(graph, str(args["relationships"]))
    high = _hops("max_hops", args["max_hops"])
    rel = _relationship(types, 1, high, str(args["direction"]))
    cypher = (
        f"MATCH p = (a:{start.label}){rel}(b:{end.label}) "
        f"WHERE {_anchor('a', start, 'start')} AND {_anchor('b', end, 'end')} RETURN p"
    )
    params = {"start": str(args["start_key"]), "end": str(args["end_key"])}
    return _path_rows(await _walk(state, role, cypher, params), _keys(graph))


async def neighbors(args: dict, state: Any, role: str) -> list[dict]:
    """The built-in ``provisa.neighbors``: every node within ``hops`` of one node, one row each:
    how many hops away, its label and key, and the relationship that reached it."""
    graph = _graph(state, role)
    start = _node(graph, str(args["label"]))
    types = _relationship_types(graph, str(args["relationships"]))
    high = _hops("hops", args["hops"])
    rel = _relationship(types, 1, high, str(args["direction"]))
    cypher = f"MATCH p = (a:{start.label}){rel}(n) WHERE {_anchor('a', start, 'start')} RETURN p"
    keys = _keys(graph)
    origin = (start.label, str(args["key"]))
    nearest: dict[tuple[str, str], tuple[int, str]] = {}
    for path in await _walk(state, role, cypher, {"start": origin[1]}):
        steps = _steps(path, keys)
        label, key, reached_by = steps[-1]
        assert reached_by is not None
        if (label, key) == origin:
            continue
        found = (len(steps) - 1, reached_by)
        held = nearest.get((label, key))
        nearest[(label, key)] = found if held is None else min(held, found)
    return [
        {"hops": hops, "label": label, "key": key, "relationship": reached_by}
        for (label, key), (hops, reached_by) in sorted(
            nearest.items(), key=lambda item: (item[1][0], item[0])
        )
    ]
