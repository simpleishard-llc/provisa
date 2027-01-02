# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2448: provisa._encoders.graph (rust/ops/graph), a projected graph as arrays: what
# provisa/graph_analytics projects, packs into the control plane, keeps between calls and runs its
# algorithms over; and those algorithms. An array goes in as any buffer of 64-bit numbers (32 where said so) and comes out
# as a bytearray numpy reads in place. What is worked out is worked out without the GIL.

from collections.abc import Buffer, Sequence
from typing import Any, final

#: What a node holds of a property: nothing, null or a value.
ABSENT: int
NULL: int
VALUE: int

#: A value for each of some nodes (graph_analytics.arrays.Column), read by its fields.
type _Column = Any
type _Told = tuple[str, bytearray | None, bytearray, bytearray | None]

@final
class Builder:
    """A graph being made: its nodes, then its relationships, a column at a time."""

    def __new__(cls) -> Builder: ...
    def label(self, ids: Buffer, label: str) -> None:
        """Each of ``ids`` a node carrying ``label``, after the labels it has."""

    def rows(self, ids: Buffer, sets: list[Any], set_of: Buffer) -> bytearray:
        """A node for each row, its labels those of ``sets`` that ``set_of`` (32 bits) numbers. A
        node of several rows stands where its first does and is its last: answers each node's last
        row (32 bits)."""

    def first_missing(self, sources: Buffer, targets: Buffer) -> tuple[int, str] | None:
        """The first row one of whose ends is no node, and which: ``source`` or ``target``."""

    def relate(
        self,
        sources: Buffer,
        targets: Buffer,
        types: list[str],
        type_of: Buffer | None,
        orientation: str,
    ) -> None:
        """A relationship for each row whose ends are both nodes, of the type of ``types`` that
        ``type_of`` (32 bits) numbers, the first where it is None. An UNDIRECTED one is held both
        ways, a REVERSE one turned round."""

    def finish(self, properties: Sequence[tuple[str, _Column]]) -> Graph:
        """The graph, each of ``properties`` a value for each node. No more can be added."""

@final
class Graph:
    """A projected graph. It is never changed: what adds to it answers another, which shares its
    arrays."""

    @staticmethod
    def unpacked(data: bytes) -> Graph:
        """The graph ``packed`` made ``data`` of; ValueError when it holds none."""

    def packed(self) -> bytes: ...
    @property
    def node_count(self) -> int: ...
    @property
    def relationship_count(self) -> int: ...
    @property
    def bytes(self) -> int:
        """The memory its arrays take."""

    def labels(self) -> list[str]: ...
    def types(self) -> list[str]: ...
    def has_property(self, name: str) -> bool: ...
    def with_property(self, name: str, ids: Buffer, column: _Column) -> Graph:
        """This graph, each of the nodes ``ids`` given the value of ``column`` as property
        ``name``."""

    def with_relationships(
        self,
        sources: Buffer,
        targets: Buffer,
        kind: str,
        name: str | None,
        values: Buffer | None,
    ) -> Graph:
        """This graph with a relationship of type ``kind`` from each of ``sources`` to each of
        ``targets`` (ids), each holding its one of ``values`` as property ``name``."""

    def relationships(
        self,
    ) -> tuple[bytearray, bytearray, bytearray, list[tuple[str, _Told]]]:
        """Its relationships in their order: the ids of their sources and of their targets, their
        types by their number in ``types`` (32 bits), and each property they hold."""

    def node_schema(self) -> list[tuple[str, list[tuple[str, _Told]]]]:
        """Of each label, each property its nodes hold and the last value of it."""

    def relationship_schema(self) -> list[tuple[str, str]]:
        """Each relationship type and property one of that type holds."""

    def view(self, labels: list[str] | None, types: list[str] | None) -> View:
        """The nodes carrying one of ``labels`` and the relationships of one of ``types`` between
        them (None: every one), without copying any."""

@final
class View:
    """What a call runs over, and the algorithms: each knows a node by its position in the view,
    answers by position, and takes at most four cores."""

    def stop(self) -> None:
        """End the view's algorithm, and any begun after: it raises RuntimeError."""

    def degrees(self, leaving: bool, leading: bool) -> bytearray:
        """The relationships that leave each node, that lead to it, or both (floats)."""

    def page_rank(
        self, damping: float, iterations: int, tolerance: float, article: bool
    ) -> tuple[bytearray, int, bool]:
        """The scores (floats), the iterations run, and whether they converged."""

    def eigenvector(self, iterations: int, tolerance: float) -> tuple[bytearray, int, bool]: ...
    def closeness(self, by_share: bool) -> bytearray: ...
    def harmonic(self) -> bytearray: ...
    def components(self, strong: bool, consecutive: bool) -> bytearray:
        """Each node's component: the position of its first node or, ``consecutive``, its rank."""

    def triangles(self, most: int, labels: list[str]) -> bytearray:
        """The triangles each node is in, -1 for one of more than ``most`` relationships;
        ``labels``: up to 3, each carried by a node of its own in those that count."""

    def clustering(self, triangles: Buffer) -> bytearray:
        """The local clustering coefficient of each node, of the triangles each is in."""

    def visited(
        self, source: int, targets: list[int], most: int | None, depth_first: bool
    ) -> bytearray:
        """The nodes (32 bits) in the order they are visited from ``source``, to the first of
        ``targets`` and at most ``most`` relationships away."""

    def shortest(self, source: int, targets: list[int]) -> tuple[bytearray, bytearray]:
        """A shortest path to each of ``targets`` that ``source`` reaches, the nearest first:
        where each ends, and their nodes (32 bits)."""

    def spanning_tree(self, source: int) -> bytearray:
        """The node before each in a spanning tree from ``source``, its own before it; -1 for one
        it does not reach."""

    def distances(self, most: int) -> list[bytearray] | None:
        """The source, the target and the distance (32 bits each) of every two nodes of which the
        first reaches the second; None where they are more than ``most``."""

    def ids(self) -> bytearray: ...
    def joined(self, by_position: bool) -> list[bytearray]:
        """Where the relationships of each node begin and the position of each node it leads to
        (32 bits each), and how many lead there (a float)."""

    def label_sets(self) -> tuple[list[list[str]], bytearray]:
        """The sets of labels nodes carry, and each node's (32 bits)."""

    def property(self, name: str) -> _Told | None:
        """Each node's value of property ``name``; None where no node of the graph holds one."""

@final
class Steps:
    """The steps an APOC procedure read, each known by its number, and each node too. Paths are
    answered as where each ends, and their steps (32 bits)."""

    def __new__(cls, nodes: int, begins: Buffer, ends: Buffer) -> Steps:
        """Step ``i`` goes from node ``begins[i]`` to node ``ends[i]`` (32 bits each)."""

    def stop(self) -> None:
        """End the search, and any begun after: it raises RuntimeError."""

    def tree(
        self,
        starts: list[int],
        verdicts: Buffer,
        most: int | None,
        limit: int | None,
        depth_first: bool,
    ) -> tuple[bytearray, tuple[bytearray, bytearray]]:
        """A path to each node once, from one of ``starts``: the start of each (32 bits), and the
        paths. ``verdicts``: of each node, a byte: 1, a path that starts there is answered, 2, goes
        on, 4, one that comes there is answered, 8, goes on."""

    def cheapest(
        self, costs: Buffer, start: int, end: int, count: int
    ) -> tuple[bytearray, tuple[bytearray, bytearray]]:
        """The ``count`` paths of least cost from ``start`` to ``end``: the cost of each (floats),
        and the paths."""

    def simple(self, start: int, end: int, most: int) -> tuple[bytearray, bytearray]:
        """Every path from ``start`` to ``end`` of at most ``most`` steps, the shortest first."""

@final
class Kept:
    """Copies of graphs, each given for the version it was kept as alone; the least used are let
    go of first."""

    def __new__(cls, limit: int) -> Kept: ...
    def get(self, owner: str, name: str, version: str) -> Graph | None: ...
    def put(self, owner: str, name: str, version: str, graph: Graph) -> None: ...
    def forget(self, owner: str, name: str | None = None, version: str | None = None) -> None:
        """Let go of ``owner``'s copy of ``name`` (None: of each), unless it is as of ``version``."""

    def size(self) -> tuple[int, int]:
        """How many copies are kept, and the bytes they take."""
