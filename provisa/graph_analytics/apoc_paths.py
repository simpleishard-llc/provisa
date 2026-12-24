# Copyright (c) 2026 Kenneth Stott
# Canary: c5703e65-57e9-48e1-b399-188968b58251
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""APOC's path procedures over the caller's graph (REQ-2448): ``apoc.path.spanningTree``,
``apoc.algo.dijkstra`` and ``apoc.algo.allSimplePaths``, as built-in commands under APOC's names,
arguments and result columns.

They run on the graph itself, not on a projection. The relationships of the types and directions
asked for are read outward from the start, a step at a time, through the Cypher pipeline as the
caller, so a path holds only nodes and relationships the caller may read, each as a statement
answers it. The paths are then worked out in memory. No read is cut: where a node has more
relationships than the role's row cap answers, the call is refused by name.
"""

# Requirements: REQ-2448, REQ-2168

from __future__ import annotations

import asyncio
import heapq
import itertools
import math
from collections import defaultdict, deque
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from provisa.api.errors import ApiError
from provisa.compiler import temp_tables
from provisa.ephemeral import seam
from provisa.gql.label_map import CypherLabelMap, RelationshipMapping
from provisa.graph_analytics import nodes
from provisa.graph_analytics.path_values import path_of
from provisa.graph_analytics.projection import caller_graph, configured, quoted, read

_OUT, _IN = "out", "in"
#: Nodes whose relationships one statement reads.
_BATCH = 500


@dataclass(frozen=True)
class Step:
    """One relationship, as it is walked: from ``start`` to ``end``, whichever way it points."""

    start: int
    end: int
    edge: dict[str, Any]


def _refused(procedure: str, code: str, says: str, **about: Any) -> ApiError:
    return ApiError(400, code, f"{procedure}: {says}", procedure=procedure, **about)


def _directions(procedure: str, spec: Any) -> list[tuple[str | None, frozenset[str]]]:
    """``A>|<B|C`` as each type (None: any) and the ways it is walked."""
    if spec is None or not str(spec).strip():
        return [(None, frozenset({_OUT, _IN}))]
    if "," in str(spec):
        raise _refused(
            procedure,
            "apoc.sequence",
            f"a sequence of relationship filters ({spec!r}) is not answered; name the types of "
            "every step, separated by |",
        )
    out: list[tuple[str | None, frozenset[str]]] = []
    for part in str(spec).split("|"):
        ways = {_IN} if "<" in part else {_OUT} if ">" in part else {_OUT, _IN}
        name = part.strip().strip("<>:").strip("`")
        out.append((name or None, frozenset(ways)))
    return out


@dataclass
class Reading:
    """The part of the caller's graph read so far: the nodes, and the steps out of each node its
    relationships were read for."""

    procedure: str
    state: Any
    role: str
    walks: list[tuple[str | None, frozenset[str]]]
    nodes: dict[int, dict[str, Any]] = field(default_factory=dict)
    steps: dict[int, list[Step]] = field(default_factory=dict)
    #: The labels of the nodes the call names.
    named: set[str] = field(default_factory=set)

    async def begin(self, ids: Iterable[int]) -> None:
        """Read the nodes a call names; one that is no node the caller reads is refused."""
        wanted = [i for i in ids if i not in self.nodes]
        self.nodes |= await nodes.nodes_of(self.state, self.role, wanted)
        for i in wanted:
            if i not in self.nodes:
                raise ApiError(
                    404,
                    "apoc.node_not_found",
                    f"{self.procedure}: no node has the id {i}",
                    procedure=self.procedure,
                    id=i,
                )
        self.named |= {label for i in wanted for label in _read_under(self.nodes[i])}

    def _ways(self, graph: CypherLabelMap, rm: RelationshipMapping) -> set[str]:
        """The ways ``rm`` is walked. A filter that names no type takes what a pattern's hop of no
        type does: not a link of every row to one (HAS_TABLE), and only within the domains the
        request's filter selects, or to a table the call names a node of (REQ-2376)."""
        if graph.touches_parameterized(rm):
            return set()
        ends = {rm.source_label, rm.target_label}
        named = frozenset(end for end in ends if graph.nodes[end].label in self.named)
        untyped = not rm.constant_source and graph.wildcard_rel(rm, named)
        return {
            way
            for name, ways in self.walks
            if name == rm.rel_type or (name is None and untyped)
            for way in ways
        }

    async def expand(self, ids: Collection[int]) -> list[int]:
        """Read the steps out of each of ``ids``; the nodes they lead to that were not read
        before."""
        # With the relationships of the caller's graph session, each between two labels it holds.
        graph = seam.label_map(caller_graph(self.state, self.role), temp_tables.current())
        by_label: dict[str, list[int]] = defaultdict(list)
        for i in ids:
            self.steps[i] = []
            for label in _read_under(self.nodes[i]):
                by_label[label].append(i)
        found: list[tuple[bool, dict[str, Any]]] = []
        either_way: set[str] = set()
        for rm in graph.relationships.values():
            ends = graph.nodes[rm.source_label].label, graph.nodes[rm.target_label].label
            ways = self._ways(graph, rm)
            if len(ways) == 2:
                # One join declared from each end (SUBMITTED, SUBMITTED_BY) is one relationship
                # to a walk that takes either way, as it is to a pattern's.
                if rm.join in either_way:
                    continue
                either_way.add(rm.join)
            for way in sorted(ways, reverse=True):
                outward = way == _OUT
                asked = by_label.get(ends[0] if outward else ends[1], [])
                for at in range(0, len(asked), _BATCH):
                    batch = asked[at : at + _BATCH]
                    rows = await self._relationships(rm.rel_type, ends, outward, batch)
                    found += [(outward, row) for row in rows]
        known = await nodes.identities_of(
            self.state, (row[end] for _, row in found for end in ("source", "target"))
        )
        new: list[int] = []
        seen: set[tuple[int, Any, int]] = set()
        for outward, row in found:
            start, end = row["source"], row["target"]
            if not outward:
                start, end = end, start
            if end not in self.nodes:
                self.nodes[end] = {**row["n"], "id": known[end][0]}
                new.append(end)
            mark = (start, row["r"]["identity"], end)
            if mark in seen:  # one filter names it twice, or it leads from a node to itself
                continue
            seen.add(mark)
            source, target = self.nodes[row["source"]], self.nodes[row["target"]]
            edge = {
                **row["r"],
                "start": source["id"],
                "end": target["id"],
                "startNode": source,
                "endNode": target,
            }
            self.steps[start].append(Step(start, end, edge))
        return new

    async def _relationships(
        self, kind: str, ends: tuple[str, str], outward: bool, asked: list[int]
    ) -> list[dict[str, Any]]:
        """The relationships of type ``kind`` out of (or, not ``outward``, into) each of
        ``asked``, with the node at the other end."""
        from provisa.compiler.stage2 import resolve_row_cap

        params = {f"i{n}": i for n, i in enumerate(asked)}
        rows = await read(
            self.state,
            self.role,
            f"MATCH (a{_labelled(ends[0])})-[r:{quoted(kind)}]->(b{_labelled(ends[1])}) "
            f"WHERE id({'a' if outward else 'b'}) IN [{', '.join(f'${p}' for p in params)}] "
            f"RETURN id(a) AS source, id(b) AS target, r, {'b' if outward else 'a'} AS n",
            params,
        )
        held = self.state.roles[self.role]
        cap = resolve_row_cap(held, held.get("max_rows"))
        if cap is None or len(rows) < cap:
            return rows
        if len(asked) == 1:
            raise _refused(
                self.procedure,
                "apoc.row_cap",
                f"the node with id {asked[0]} has {cap} or more relationships of type {kind}, "
                "the most rows the role's statements answer",
                id=asked[0],
                cap=cap,
            )
        half = len(asked) // 2
        return [
            *await self._relationships(kind, ends, outward, asked[:half]),
            *await self._relationships(kind, ends, outward, asked[half:]),
        ]

    def path(self, start: int, steps: Sequence[Step]) -> dict[str, Any]:
        return path_of(
            [self.nodes[start], *(self.nodes[s.end] for s in steps)], [s.edge for s in steps]
        )


def _read_under(node: dict[str, Any]) -> list[str]:
    """The labels a relationship of ``node`` may name it by: a session node's own, ``""`` for one
    with none; a model node's one, which its graph identity starts with."""
    if "labels" in node:
        return node["labels"] or [""]
    return [node["id"].partition("|")[0]]


def _labelled(label: str) -> str:
    return f":{quoted(label)}" if label else ""


def _whole(procedure: str, key: str, value: Any, least: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < least:
        raise _refused(
            procedure,
            "apoc.argument_value",
            f"{key} is a whole number of at least {least}, not {value!r}",
            key=key,
        )
    return value


def _node_ids(procedure: str, key: str, value: Any) -> list[int]:
    """The ids of the nodes given as ``key``: one node, or a list of them."""
    if value is None:
        return []
    listed = value if isinstance(value, list) else [value]
    for one in listed:
        if not isinstance(one, int) or isinstance(one, bool):
            raise _refused(
                procedure, "apoc.argument_value", f"{key} is a node or its id, not {one!r}", key=key
            )
    return listed


def _one_node(procedure: str, args: dict, key: str) -> int:
    given = _node_ids(procedure, key, args.get(key))
    if len(given) != 1:
        raise _refused(procedure, "apoc.argument_value", f"{key} is one node", key=key)
    return given[0]


# --- apoc.path.spanningTree --------------------------------------------------------------------------

_TREE_CONFIG: dict[str, Any] = {
    "minLevel": -1,
    "maxLevel": -1,
    "relationshipFilter": None,
    "labelFilter": None,
    # Where a sequence begins; none is answered (see _directions), so it changes nothing.
    "beginSequenceAtStart": True,
    # APOC reads it and walks to each node once whatever it says.
    "uniqueness": "NODE_GLOBAL",
    "bfs": True,
    "filterStartNode": False,
    "limit": -1,
    "optional": False,
    "endNodes": None,
    "terminatorNodes": None,
    "allowlistNodes": None,
    "denylistNodes": None,
    # The names the two lists had before, which APOC still reads where the new one is not given.
    "whitelistNodes": None,
    "blacklistNodes": None,
}

#: Whether a path to a node is answered, and whether the walk goes on from it.
type Verdict = tuple[bool, bool]


@dataclass(frozen=True)
class _Labels:
    """A labelFilter: the labels each operator names, a compound one (``A:B``) as all of them."""

    allowed: list[frozenset[str]]
    denied: list[frozenset[str]]
    ends: list[frozenset[str]]
    terminators: list[frozenset[str]]

    @classmethod
    def of(cls, procedure: str, spec: Any) -> _Labels:
        found: dict[str, list[frozenset[str]]] = {op: [] for op in "+->/"}
        if "," in str(spec or ""):
            raise _refused(
                procedure,
                "apoc.sequence",
                f"a sequence of label filters ({spec!r}) is not answered; name the labels of "
                "every step, separated by |",
            )
        for part in str(spec or "").strip().split("|"):
            if part:
                op, names = (part[0], part[1:]) if part[0] in found else ("+", part)
                found[op].append(frozenset(n for n in names.split(":") if n))
        return cls(found["+"], found["-"], found[">"], found["/"])

    @property
    def ends_only(self) -> bool:
        return bool(self.ends or self.terminators)

    def verdict(self, labels: frozenset[str]) -> Verdict:
        def named(by: list[frozenset[str]]) -> bool:
            return any(wanted == {"*"} or wanted <= labels for wanted in by)

        if named(self.denied):
            return False, False
        if named(self.terminators):
            return True, False
        if named(self.ends):
            return True, True
        if not self.allowed or named(self.allowed):
            return not self.ends_only, True
        return False, False


def _tree_verdicts(
    procedure: str, config: dict[str, Any], labels_of: Callable[[int], frozenset[str]]
) -> Callable[[int, int], Verdict]:
    """Whether a path to a node at a depth is answered, and whether the walk goes on from it: what
    every filter of ``config`` agrees to."""

    def given(*keys: str) -> set[int]:
        for key in keys:
            if config[key]:
                return set(_node_ids(procedure, key, config[key]))
        return set()

    by_label = _Labels.of(procedure, config["labelFilter"])
    ends, terminators = given("endNodes"), given("terminatorNodes")
    allowed = given("allowlistNodes", "whitelistNodes")
    denied = given("denylistNodes", "blacklistNodes")
    least, filter_start = config["minLevel"], bool(config["filterStartNode"])

    def verdict(node: int, depth: int) -> Verdict:
        if depth == 0 and not filter_start:
            answered = not by_label.ends_only and not ends and not terminators
            return answered and depth >= least, True
        answered, goes_on = by_label.verdict(labels_of(node))
        if depth < least and answered:
            answered, goes_on = False, True
        if ends or terminators:
            if depth < least:
                answered = False
            else:
                answered = answered and node in ends | terminators
                goes_on = goes_on and node not in terminators
        if node in denied or (allowed and node not in allowed | ends | terminators):
            return False, False
        return answered and depth >= least, goes_on

    return verdict


def _tree(
    starts: list[int],
    steps: dict[int, list[Step]],
    verdict: Callable[[int, int], Verdict],
    most: float,
    breadth: bool,
) -> Iterator[tuple[int, list[Step]]]:
    """The path to each node the walk answers, each node walked to once: its start and steps."""
    reached: set[int] = set()
    waiting: deque[Iterator[tuple[int, tuple[Step, ...]]]] = deque(
        [iter([(start, ()) for start in starts])]
    )
    while waiting:
        # Breadth first, the paths found first go on first; depth first, the one found last.
        branch = waiting[0] if breadth else waiting[-1]
        found = next(branch, None)
        if found is None:
            if breadth:
                waiting.popleft()
            else:
                waiting.pop()
            continue
        start, walked = found
        node = walked[-1].end if walked else start
        if node in reached:
            continue
        reached.add(node)
        answered, goes_on = verdict(node, len(walked))
        if answered:
            yield start, list(walked)
        if goes_on and len(walked) < most:
            onward = [(start, (*walked, step)) for step in steps[node]]
            waiting.append(iter(onward))


async def spanning_tree(args: dict, state: Any, role: str) -> list[dict]:
    """``apoc.path.spanningTree(startNode, config) YIELD path``."""
    procedure = "apoc.path.spanningTree"
    config = configured(procedure, args.get("config"), _TREE_CONFIG)
    least = _whole(procedure, "minLevel", config["minLevel"], -1)
    if least > 1:
        raise _refused(
            procedure, "apoc.argument_value", "minLevel can only be 0 or 1", key="minLevel"
        )
    bound = _whole(procedure, "maxLevel", config["maxLevel"], -1)
    limit = _whole(procedure, "limit", config["limit"], -1)
    most = math.inf if bound == -1 else bound
    starts = _node_ids(procedure, "startNode", args.get("startNode"))
    reading = Reading(procedure, state, role, _directions(procedure, config["relationshipFilter"]))

    def labels_of(node: int) -> frozenset[str]:
        held = _read_under(reading.nodes[node])
        return frozenset(name for label in held for name in label.split(":") if name)

    verdict = _tree_verdicts(procedure, config, labels_of)
    await reading.begin(starts)
    frontier, depth = list(dict.fromkeys(starts)), 0
    while frontier and depth < most:
        onward = [n for n in frontier if verdict(n, depth)[1]]
        frontier, depth = await reading.expand(onward), depth + 1
    found = await asyncio.to_thread(
        lambda: list(
            itertools.islice(
                _tree(starts, reading.steps, verdict, most, bool(config["bfs"])),
                None if limit == -1 else limit,
            )
        )
    )
    if not found and config["optional"]:
        return [{"path": None}]
    return [{"path": reading.path(start, steps)} for start, steps in found]


# --- apoc.algo ---------------------------------------------------------------------------------------


def _to_end(
    steps: dict[int, list[Step]], end: int, cost: Callable[[Step], float]
) -> dict[int, float]:
    """The least cost from each node that reaches ``end`` to it."""
    into: dict[int, list[Step]] = defaultdict(list)
    for out in steps.values():
        for step in out:
            into[step.end].append(step)
    least: dict[int, float] = {}
    queue = [(0.0, end)]
    while queue:
        so_far, node = heapq.heappop(queue)
        if node in least:
            continue
        least[node] = so_far
        for step in into[node]:
            if step.start not in least:
                heapq.heappush(queue, (so_far + cost(step), step.start))
    return least


def _cheapest(
    steps: dict[int, list[Step]], start: int, end: int, cost: Callable[[Step], float], count: int
) -> list[tuple[float, list[Step]]]:
    """The ``count`` paths of least cost from ``start`` to ``end``, no node in one twice. A path
    begun is taken up in the order of what it costs at the least once it reaches ``end``."""
    least = _to_end(steps, end, cost)
    if start not in least:
        return []
    order = itertools.count()
    queue: list[tuple[float, int, float, tuple[Step, ...]]] = [(least[start], 0, 0.0, ())]
    out: list[tuple[float, list[Step]]] = []
    while queue and len(out) < count:
        _, _, so_far, walked = heapq.heappop(queue)
        node = walked[-1].end if walked else start
        if node == end:
            out.append((so_far, list(walked)))
            continue
        passed = {start, *(s.end for s in walked)}
        for step in steps.get(node, ()):
            if step.end in least and step.end not in passed:
                spent = so_far + cost(step)
                queued = (spent + least[step.end], -next(order), spent, (*walked, step))
                heapq.heappush(queue, queued)
    return out


def _weigher(procedure: str, prop: str, otherwise: Any) -> Callable[[Step], float]:
    """What a relationship costs: its property ``prop``, or ``otherwise`` where it has none."""

    def cost(step: Step) -> float:
        value = step.edge["properties"].get(prop)
        if value is None:
            value = otherwise
        about = f"a relationship of type {step.edge['type']}"
        if value is None:
            raise _refused(
                procedure,
                "apoc.weight_missing",
                f"{about} has no property `{prop}`; give a defaultWeight for those that have none",
                property=prop,
            )
        if not isinstance(value, (int, float, Decimal)) or isinstance(value, bool) or value < 0:
            raise _refused(
                procedure,
                "apoc.weight_value",
                f"`{prop}` of {about} is {value!r}, and a weight is a number of at least 0",
                property=prop,
            )
        return float(value)

    return cost


async def dijkstra(args: dict, state: Any, role: str) -> list[dict]:
    """``apoc.algo.dijkstra(startNode, endNode, relTypesAndDirections, weightPropertyName,
    defaultWeight, numberOfWantedPaths) YIELD path, weight``."""
    procedure = "apoc.algo.dijkstra"
    start, end = (_one_node(procedure, args, key) for key in ("startNode", "endNode"))
    count = _whole(procedure, "numberOfWantedPaths", args["numberOfWantedPaths"], 1)
    cost = _weigher(procedure, str(args["weightPropertyName"]), args.get("defaultWeight"))
    reading = Reading(
        procedure, state, role, _directions(procedure, args.get("relTypesAndDirections"))
    )
    await reading.begin([start, end])
    # Outward from the start, as far as a path could still be among those wanted: for the one of
    # least cost, no further than the least cost to the end found so far.
    spent = {start: 0.0}
    frontier = {start}
    while frontier:
        await reading.expand([n for n in frontier if n not in reading.steps])
        changed: set[int] = set()
        for node in frontier:
            for step in reading.steps[node]:
                there = spent[node] + cost(step)
                if there < spent.get(step.end, math.inf):
                    spent[step.end] = there
                    changed.add(step.end)
        bound = spent.get(end, math.inf) if count == 1 else math.inf
        frontier = {n for n in changed if n != end and spent[n] < bound}
    found = await asyncio.to_thread(_cheapest, reading.steps, start, end, cost, count)
    return [{"path": reading.path(start, steps), "weight": weight} for weight, steps in found]


def _simple(steps: dict[int, list[Step]], start: int, end: int, most: int) -> Iterator[list[Step]]:
    """Every path from ``start`` to ``end`` of at most ``most`` relationships, no node in one
    twice."""
    hops = _to_end(steps, end, lambda _step: 1.0)
    walked: list[Step] = []
    passed = {start}

    def onward(node: int) -> Iterator[Step]:
        return iter(
            [
                s
                for s in steps.get(node, ())
                if s.end in hops and len(walked) + 1 + hops[s.end] <= most
            ]
        )

    if start == end:
        yield []
        return
    branches = [onward(start)]
    while branches:
        step = next(branches[-1], None)
        if step is None:
            branches.pop()
            if walked:
                passed.discard(walked.pop().end)
            continue
        if step.end in passed:
            continue
        if step.end == end:
            yield [*walked, step]
            continue
        walked.append(step)
        passed.add(step.end)
        branches.append(onward(step.end))


async def all_simple_paths(args: dict, state: Any, role: str) -> list[dict]:
    """``apoc.algo.allSimplePaths(startNode, endNode, relTypesAndDirections, maxNodes) YIELD
    path``, the shortest first."""
    procedure = "apoc.algo.allSimplePaths"
    start, end = (_one_node(procedure, args, key) for key in ("startNode", "endNode"))
    most = _whole(procedure, "maxNodes", args["maxNodes"], 0)
    reading = Reading(
        procedure, state, role, _directions(procedure, args.get("relTypesAndDirections"))
    )
    await reading.begin([start, end])
    frontier = [start]
    reached = {start, end}
    for _ in range(most):
        await reading.expand(frontier)
        found = dict.fromkeys(s.end for n in frontier for s in reading.steps[n])
        frontier = [n for n in found if n not in reached]
        reached.update(frontier)
        if not frontier:
            break
    paths = await asyncio.to_thread(
        lambda: sorted(_simple(reading.steps, start, end, most), key=len)
    )
    return [{"path": reading.path(start, steps)} for steps in paths]
