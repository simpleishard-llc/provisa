# Copyright (c) 2026 Kenneth Stott
# Canary: 31b43683-90fa-4786-802b-7e8310cf63f4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The one path finder (REQ-1955): how any two or more registered tables connect.

A route is the asked tables, the in-between tables that connect them and the registered
relationships that join them. Everything is read from one role's compilation context, which holds
only the tables the role may read and the relationships it may traverse, so every route is a join
the relationship guard (REQ-603) accepts for that role. No query runs.

Two asked tables are answered with every route between them, fewest in-between tables first; more
than two with each smallest set of in-between tables that connects them all. Both stop at the
stated bounds, and the answer says when a bound cut it short.
"""

# Requirements: REQ-1955, REQ-2506

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass

from provisa.compiler.sql_types import CompilationContext, JoinMeta, key_list

#: The most in-between tables a route has.
MAX_BETWEEN = 5
#: The most routes an answer lists.
MAX_ROUTES = 10
#: The most joins one search walks.
MAX_WALKED = 50_000

_REVERSED = {"many-to-one": "one-to-many", "one-to-many": "many-to-one", "one-to-one": "one-to-one"}


@dataclass(frozen=True)
class Joinable:
    """One registered join of two tables on its whole key, whichever relationships declare it.
    ``cardinality`` is read from ``a`` to ``b``."""

    a: int
    a_columns: tuple[str, ...]
    b: int
    b_columns: tuple[str, ...]
    cardinality: str
    relationships: tuple[str, ...]
    #: Whether a relationship of a table to itself declares it (a junction's legs too).
    of_self: bool


@dataclass(frozen=True)
class RouteTable:
    """A table of a route: ``asked`` is its place among the asked tables, None in between."""

    table_id: int
    asked: int | None


@dataclass(frozen=True)
class Step:
    """One join of a route, walked from ``tables[start]`` to ``tables[end]``."""

    start: int
    end: int
    start_columns: tuple[str, ...]
    end_columns: tuple[str, ...]
    cardinality: str
    relationships: tuple[str, ...]


@dataclass(frozen=True)
class Route:
    tables: tuple[RouteTable, ...]
    steps: tuple[Step, ...]


@dataclass(frozen=True)
class Routes:
    routes: tuple[Route, ...]
    #: Whether a bound cut the answer short: there may be routes it does not list.
    cut: bool


def joinables(ctx: CompilationContext) -> list[Joinable]:
    """Each join the registered relationships of ``ctx`` declare, once however many declare it
    (a relationship and its reverse are one join). A junction-backed relationship is its two
    foreign-key joins, the junction table between them (REQ-1586). A join the system adds (a
    table's link to its own registration) and one computed from an expression are none."""
    by_type = {meta.type_name: meta.table_id for meta in ctx.tables.values()}
    held: dict[tuple, Joinable] = {}

    def add(a: int, a_cols: tuple, b: int, b_cols: tuple, card: str, name: str, own: bool) -> None:
        pairs = sorted(zip(a_cols, b_cols, strict=True))
        a_cols, b_cols = tuple(p[0] for p in pairs), tuple(p[1] for p in pairs)
        back = sorted((bc, ac) for ac, bc in pairs)
        flipped = (b, tuple(p[0] for p in back), a, tuple(p[1] for p in back))
        key = (a, a_cols, b, b_cols)
        if flipped in held:
            key = flipped
        elif key not in held:
            held[key] = Joinable(*key, card, (name,), own)
            return
        was = held[key]
        names = was.relationships if name in was.relationships else (*was.relationships, name)
        held[key] = Joinable(*key, was.cardinality, names, was.of_self or own)

    for (type_name, field), jm in ctx.joins.items():
        source = by_type.get(type_name)
        if source is None or not jm.registered or _computed(jm):
            continue
        name = field if jm.cypher_alias is None else jm.cypher_alias
        target = jm.target.table_id
        own = source == target
        source_key, target_key = key_list(jm.source_column), key_list(jm.target_column)
        if jm.via is None:
            add(source, source_key, target, target_key, jm.cardinality, name, own)
            continue
        via = jm.via.table.table_id
        add(source, source_key, via, tuple(jm.via.source_columns), "one-to-many", name, own)
        add(via, tuple(jm.via.target_columns), target, target_key, "many-to-one", name, own)
    return list(held.values())


@dataclass(frozen=True)
class JunctionWay:
    """One way a relationship joins a table to another through its junction table: the first
    table's key and the junction's columns it is joined to, then the junction's columns the
    second is joined to and its key."""

    junction: int
    start_key: tuple[str, ...]
    junction_start: tuple[str, ...]
    junction_end: tuple[str, ...]
    end_key: tuple[str, ...]


def junction_ways(ctx: CompilationContext, start: int, end: int) -> set[JunctionWay]:
    """The ways the registered relationships through a junction table (REQ-1586) join table
    ``start`` to table ``end``, each once however many relationships declare it (one per type of
    the junction's rows) and from whichever end."""
    by_type = {meta.type_name: meta.table_id for meta in ctx.tables.values()}
    ways: set[JunctionWay] = set()
    for (type_name, _), jm in ctx.joins.items():
        source, target = by_type.get(type_name), jm.target.table_id
        if jm.via is None or not jm.registered or _computed(jm):
            continue
        key, far_key = key_list(jm.source_column), key_list(jm.target_column)
        near, far = tuple(jm.via.source_columns), tuple(jm.via.target_columns)
        along = JunctionWay(jm.via.table.table_id, key, near, far, far_key)
        back = JunctionWay(jm.via.table.table_id, far_key, far, near, key)
        if (source, target) == (start, end):
            # A table related to itself is joined the same from either end: one way, not two.
            if back not in ways:
                ways.add(along)
        elif (source, target) == (end, start):
            ways.add(back)
    return ways


def _computed(jm: JoinMeta) -> bool:
    return (
        jm.source_constant is not None
        or jm.source_expr is not None
        or jm.target_expr is not None
        or jm.source_json_key is not None
    )


# A table of the search: an asked one by its place among the asked, one in between by its id.
@dataclass(frozen=True, order=True)
class _End:
    table_id: int
    asked: int  # -1 in between


@dataclass(frozen=True)
class _Link:
    """A join as walked from ``here`` to ``there``."""

    join: Joinable
    here: _End
    there: _End
    forward: bool

    def here_columns(self) -> tuple[str, ...]:
        return self.join.a_columns if self.forward else self.join.b_columns

    def there_columns(self) -> tuple[str, ...]:
        return self.join.b_columns if self.forward else self.join.a_columns

    def back(self) -> _Link:
        return _Link(self.join, self.there, self.here, not self.forward)


class _WalkedOut(Exception):
    """The search walked MAX_WALKED joins."""


class _Search:
    """The routes among nodes: a set of asked tables that count as one, or a table in between."""

    def __init__(self, joins: list[Joinable], ends: dict[int, list[_End]], node: dict[_End, int]):
        self.node = node
        self.asked = len({n for e, n in node.items() if e.asked >= 0})
        self.links: dict[int, list[_Link]] = {n: [] for n in node.values()}
        for j in joins:
            for a in ends.get(j.a, []):
                for b in ends.get(j.b, []):
                    if node[a] != node[b]:
                        link = _Link(j, a, b, True)
                        self.links[node[a]].append(link)
                        self.links[node[b]].append(link.back())
        self.walked = 0
        self.pruned = False

    def weight(self, node: int) -> int:
        """What a node adds to a route's count of in-between tables. The asked nodes come first."""
        return 0 if node < self.asked else 1

    def nearest(self, tree: Collection[int]) -> dict[int, int]:
        """Per node, the fewest in-between tables from ``tree`` to it, itself counted."""
        out = dict.fromkeys(tree, 0)
        queue = deque(out)
        while queue:
            at = queue.popleft()
            for link in self.links[at]:
                to = self.node[link.there]
                cost = out[at] + self.weight(to)
                if to not in out or cost < out[to]:
                    out[to] = cost
                    if self.weight(to):
                        queue.append(to)
                    else:
                        queue.appendleft(to)
        return out

    def trees(
        self, tree: frozenset[int], links: tuple[_Link, ...], budget: int
    ) -> Iterator[tuple[_Link, ...]]:
        """Each way to connect the asked nodes not yet in ``tree`` to it with exactly ``budget``
        more in-between tables, once: a tree is its first missing asked node's one path to
        ``tree``, then the next one's."""
        missing = next((n for n in range(self.asked) if n not in tree), None)
        if missing is None:
            if budget == 0:
                yield links
            return
        near = self.nearest(tree)
        if max(near[n] for n in range(self.asked)) > budget:
            self.pruned = True
            return
        yield from self._paths(missing, tree, near, (missing,), (), links, budget)

    def _paths(
        self,
        at: int,
        tree: frozenset[int],
        near: dict[int, int],
        passed: tuple[int, ...],
        path: tuple[_Link, ...],
        links: tuple[_Link, ...],
        budget: int,
    ) -> Iterator[tuple[_Link, ...]]:
        for link in self.links[at]:
            self.walked += 1
            if self.walked > MAX_WALKED:
                raise _WalkedOut
            to = self.node[link.there]
            if to in passed or (path and _comes_back(path[-1], link)):
                continue
            if to in tree:
                yield from self.trees(tree | set(passed), (*links, *path, link), budget)
                continue
            if near[to] > budget:
                self.pruned = True
                continue
            left = budget - self.weight(to)
            yield from self._paths(to, tree, near, (*passed, to), (*path, link), links, left)


def _comes_back(into: _Link, out: _Link) -> bool:
    """Whether a walk leaves a table on the very key it came in by, to the table it came from:
    the row it reaches is the one it left."""
    return (
        into.there == out.here
        and into.here.table_id == out.there.table_id
        and into.there_columns() == out.here_columns()
        and into.here_columns() == out.there_columns()
    )


def find_routes(
    ctx: CompilationContext,
    asked: Sequence[int],
    *,
    domains: Collection[str] | None = None,
    joined: Sequence[Collection[int]] = (),
) -> Routes:
    """How the ``asked`` tables (registered ids; one may be asked twice) connect.

    ``domains`` limits the in-between tables to those domains; the asked tables are the caller's
    own. ``joined`` holds sets of places in ``asked`` that are joined already: each set counts as
    one table. A table that answers only for a parameter's value is never put in between. When one
    table is asked for with itself, the routes are its relationships to itself."""
    by_id = {meta.table_id: meta for meta in ctx.tables.values()}
    unread = sorted(set(asked) - set(by_id))
    if unread:
        raise ValueError(f"table {unread[0]} is not served to this role")
    group = list(range(len(asked)))
    for places in joined:
        merged = {group[p] for p in places}
        group = [min(merged) if g in merged else g for g in group]
    numbered = {g: n for n, g in enumerate(sorted(set(group)))}
    if len(numbered) < 2:
        raise ValueError("a route connects two or more tables that are not joined already")

    joins = joinables(ctx)
    if len(set(asked)) == 1:
        joins = [j for j in joins if j.of_self]
    node = {_End(tid, i): numbered[group[i]] for i, tid in enumerate(asked)}
    for tid, meta in sorted(by_id.items()):
        needs_value = any(p.required for p in ctx.parameters.get(tid, ()))
        if tid not in asked and not needs_value and (domains is None or meta.domain_id in domains):
            node[_End(tid, -1)] = len(node) - len(asked) + len(numbered)
    ends: dict[int, list[_End]] = {}
    for end in node:
        ends.setdefault(end.table_id, []).append(end)
    search = _Search(joins, ends, node)
    start = frozenset({0})
    if any(n not in search.nearest(start) for n in range(len(numbered))):
        return Routes((), cut=False)

    found: list[Route] = []
    try:
        for budget in range(MAX_BETWEEN + 1):
            search.pruned = False
            for links in search.trees(start, (), budget):
                if len(found) == MAX_ROUTES:
                    return Routes(tuple(found), cut=True)
                found.append(_route(links, node))
            if found and len(numbered) > 2:
                return Routes(tuple(found), cut=False)
    except _WalkedOut:
        return Routes(tuple(found), cut=True)
    return Routes(tuple(found), cut=search.pruned)


def _route(links: tuple[_Link, ...], node: dict[_End, int]) -> Route:
    """The tree ``links`` as a route read from the first asked table outward."""
    by_node: dict[int, list[_Link]] = {}
    for link in links:
        by_node.setdefault(node[link.here], []).append(link)
        by_node.setdefault(node[link.there], []).append(link.back())
    places: dict[_End, int] = {}
    steps: list[Step] = []

    def place(end: _End) -> int:
        return places.setdefault(end, len(places))

    def walk(at: int, came_from: int | None) -> None:
        for link in by_node[at]:
            to = node[link.there]
            if to == came_from:
                continue
            card = link.join.cardinality
            steps.append(
                Step(
                    place(link.here),
                    place(link.there),
                    link.here_columns(),
                    link.there_columns(),
                    card if link.forward else _REVERSED[card],
                    link.join.relationships,
                )
            )
            walk(to, at)

    walk(0, None)
    tables = tuple(RouteTable(e.table_id, None if e.asked < 0 else e.asked) for e in places)
    return Route(tables, tuple(steps))
