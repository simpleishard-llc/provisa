# Copyright (c) 2027 Kenneth Stott
# Canary: 4aa7f7cd-26f6-4108-9345-114a423b7bb4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One relationship is taken once in a whole MATCH (openCypher, REQ-348): by a variable-length walk
and by the patterns beside it.

Within a walk its trail says so (path_functions); between two hops read as joins or as a union of
every relationship, translator_every_rel does. Here a walk is held apart from each of them, and from
another walk. Every relationship of the MATCH is then named as a walk's trail names it
(:func:`edge_name`): its two labels, its type and its two ends' keys, in its stored direction. In a
MATCH of one pattern a walk names its relationships for itself alone."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.compiler import walk_checks
from provisa.gql.ir import PathFunction, PathPattern
from provisa.gql.translator_helpers import _and_all, _both, via_column

if TYPE_CHECKING:
    from provisa.gql.ir import MatchClause
    from provisa.gql.label_map import NodeMapping, RelationshipMapping
    from provisa.gql.path_functions import _WalkHops
    from provisa.gql.translator_every_rel import JoinedEdge

    #: A relationship as the model has it: its source's label, its target's and its type.
    Joined = tuple[str, str, str]


@dataclass(frozen=True)
class WalkTaken:
    """What one walk of a MATCH took."""

    #: Its relationships' names, ``|name|name|``.
    trail: Any
    #: How many it took, and the most it may.
    hops: Any
    most: int
    #: The relationships of the model it may take; None for a walk of a graph session's, whose
    #: trail is of their ids.
    may_take: "frozenset[Joined] | None"
    #: Each name by itself, for a walk read as the joins of its one route.
    names: tuple[Any, ...] = ()


def edge_name_column(rel_col: str) -> str:
    """The all-relationships union's column holding one edge's name (:func:`edge_name`)."""
    return f"{rel_col}__name"


def key_in_name(key: Any, nm: "NodeMapping") -> Any:
    """``key``, the text of a key of ``nm``, as a relationship's name has it: with no ``|``, which
    parts one name of a trail from the next. An integer has none."""
    from provisa.core.ir_types import to_ir
    from provisa.gql.translator_union import _INTEGERS

    if len(nm.key_columns) <= 1:
        named = next((p for p, c in nm.properties.items() if c == nm.id_column), None)
        registered = dict(nm.property_types).get(named) if named is not None else None
        if registered is not None and to_ir(str(registered)) in _INTEGERS:
            return key
    for char, written in (("~", "~0"), ("|", "~1")):
        key = exp.Anonymous(
            this="replace",
            expressions=[key, exp.Literal.string(char), exp.Literal.string(written)],
        )
    return key


def edge_name(
    rel: "RelationshipMapping",
    rel_type: Any,
    source: "tuple[str, NodeMapping]",
    target: "tuple[str, NodeMapping]",
) -> Any:
    """The relationship ``rel`` of ``rel_type`` between the rows ``source`` and ``target``, each an
    alias and what it is read by, as the trail of a walk beside it names it."""
    from provisa.gql.path_functions import _as_keys, _edge_key
    from provisa.gql.select_builder import node_key_text

    first, last = (key_in_name(_as_keys(node_key_text(a, nm)), nm) for a, nm in (source, target))
    return _edge_key(rel, rel_type, first, last, False)


def _may_take(hops: "_WalkHops") -> "frozenset[Joined]":
    taken: set[Joined] = set()
    for rel in hops.rels:
        ends = (rel.source_label, rel.target_label)
        source, target = ends[::-1] if id(rel) in hops.against_stored else ends
        types = hops.types.get(id(rel), {"": rel.rel_type}).values()
        taken |= {(source, target, of) for of in types}
    return frozenset(taken)


def _walks(pattern: Any) -> bool:
    if isinstance(pattern, PathFunction):
        return pattern.func_name.lower() == "allpaths"
    return isinstance(pattern, PathPattern) and any(r.variable_length for r in pattern.rels)


def holds_walk_beside_another(patterns: "list[Any]") -> bool:
    """Whether a walk of ``patterns``, those of one MATCH, is beside another that takes a
    relationship. A shortest path is chosen of all there are, whatever the MATCH takes beside it."""
    taking = [p for p in patterns if _walks(p) or (isinstance(p, PathPattern) and p.rels)]
    return len(taking) > 1 and any(_walks(p) for p in taking)


def _edge_id(rel_col: str) -> Any:
    """The id of the edge a union's ``rel_col`` holds."""
    return exp.Anonymous(
        this="JSON_EXTRACT_SCALAR", expressions=[exp.column(rel_col), exp.Literal.string("$.id")]
    )


def _untaken_by(walk: WalkTaken, name: Any) -> Any:
    from provisa.gql.path_functions import _untaken

    return _untaken(walk.trail.copy(), name.copy())


def _either(short: Any, untaken: Any) -> Any:
    """``short``, or ``untaken``: one trail check, which the relationship guard reads whole."""
    return exp.paren(walk_checks.record(exp.Or(this=short, expression=untaken)), copy=False)


def _no_name_shared(walk: WalkTaken, other: WalkTaken) -> list[Any]:
    """That two walks took no relationship in common: none of the shorter's is on the other's
    trail."""
    few, many = walk, other
    if not few.names and (many.names or many.most < few.most):
        few, many = many, few
    if few.names:
        return [_untaken_by(many, name) for name in few.names]
    apart = []
    for n in range(1, few.most + 1):
        # A trail opens with its bar: its nth name is its field n + 1.
        name = exp.SplitPart(
            this=few.trail.copy(),
            delimiter=exp.Literal.string("|"),
            part_index=exp.Literal.number(n + 1),
        )
        short = exp.LT(this=few.hops.copy(), expression=exp.Literal.number(n))
        apart.append(_either(short, _untaken_by(many, name)))
    return apart


class WalksApartMixin:
    """Mixin for _Translator: a walk takes no relationship another pattern of its MATCH takes."""

    #: Whether the MATCH being read holds a walk beside another pattern; what its walks took; and
    #: the edge columns of its hops read as a union of every relationship.
    _walk_beside: bool = False
    _walks_taken: "list[WalkTaken]"
    _edges_beside: list[str]
    #: What the walk being read took, until its joins are the statement's (_hold_walk_apart).
    _walk_read: WalkTaken | None = None

    def _start_walks_apart(self, clauses: "list[MatchClause]", at: int) -> None:
        """A new MATCH, the one ``clauses`` has at ``at`` and each part of it that follows."""
        patterns = [clauses[at].pattern]
        for clause in clauses[at + 1 :]:
            if not clause.continues:
                break
            patterns.append(clause.pattern)
        self._walk_beside = holds_walk_beside_another(patterns)
        self._walks_taken, self._edges_beside, self._walk_read = [], [], None

    def _walk_took(self, trail: Any, count: Any, most: int, hops: "_WalkHops") -> None:
        """The walk being read carries its ``trail`` and how many relationships it took."""
        if self._walk_beside:
            self._walk_read = WalkTaken(trail, count, most, _may_take(hops))

    def _route_took(self, route: "list[RelationshipMapping]", edges: "list[tuple]") -> None:
        """The walk being read is the joins of ``route``, one relationship after another, each of
        ``edges`` the one it takes there (_build_path_join_chain)."""
        from provisa.gql.path_functions import _reversed
        from provisa.gql.path_walk import concat

        if not self._walk_beside:
            return
        names: list[Any] = []
        may_take: set[Joined] = set()
        for rel, (_, near, near_nm, far, far_nm, against, _) in zip(route, edges, strict=True):
            source, target = (near, near_nm), (far, far_nm)
            if against:
                rel, source, target = _reversed(rel), target, source
            names.append(edge_name(rel, rel.rel_type, source, target))
            may_take.add((rel.source_label, rel.target_label, rel.rel_type))
        bar = exp.Literal.string("|")
        trail = concat(bar, *(part for name in names for part in (name.copy(), bar.copy())))
        self._walk_read = WalkTaken(
            trail, exp.Literal.number(len(names)), len(names), frozenset(may_take), tuple(names)
        )

    def _session_walk_took(self, trail: Any, count: Any, most: int) -> None:
        """The walk being read takes a graph session's relationships, its ``trail`` of their ids."""
        if self._walk_beside:
            self._walk_read = WalkTaken(trail, count, most, None)

    def _session_taken(self) -> "list[tuple[str, Any]]":
        """What a graph session's hops and walks before this one in the MATCH took, each a walk's
        trail or an edge's id (path_walk._distinct)."""
        if not self._walk_beside:
            return []
        taken = [("trail", walk.trail) for walk in self._walks_taken if walk.may_take is None]
        for edge in self._joined_edges:  # type: ignore[attr-defined]
            via = edge.rm.via
            if via is not None and via.identity_column is not None:
                taken.append(("edge", via_column(edge.via_alias, via.identity_column)))
        return [*taken, *(("edge", _edge_id(column)) for column in self._edges_beside)]

    def _hold_walk_apart(self, optional: bool, joins: "list[dict]") -> None:
        """The walk just read, its joins the last of ``joins``, takes no relationship the patterns
        before it in the MATCH took."""
        walk, self._walk_read = self._walk_read, None
        if walk is None:
            return
        apart = [c for earlier in self._walks_taken for c in self._walks_differ(walk, earlier)]
        for edge in self._joined_edges:  # type: ignore[attr-defined]
            apart += self._untaken_hop(walk, edge)
        apart += [self._untaken_edge(walk, column) for column in self._edges_beside]
        self._walks_taken.append(walk)
        if not optional:
            self._held_end_conditions.extend(apart)  # type: ignore[attr-defined]
        elif apart and joins:
            last = joins[-1]
            own = last.get("own", last["on"])
            joins[-1] = {**last, "own": own, "on": _both(last["on"], _and_all(apart))}

    def _hop_apart_from_walks(self, edge: "JoinedEdge") -> list[Any]:
        """That ``edge``, a hop read as joins, is on no trail of the MATCH's walks before it."""
        return [c for walk in self._walks_taken for c in self._untaken_hop(walk, edge)]

    def _union_apart_from_walks(self, rel_col: str) -> list[Any]:
        """That the edge ``rel_col`` of a union of every relationship is on no such trail."""
        if self._walk_beside:
            self._edges_beside.append(rel_col)
        return [self._untaken_edge(walk, rel_col) for walk in self._walks_taken]

    def _walks_differ(self, walk: WalkTaken, earlier: WalkTaken) -> list[Any]:
        from provisa.gql.path_walk import _distinct

        if walk.may_take is None or earlier.may_take is None:
            if walk.may_take is not earlier.may_take:
                return []  # a graph session's relationships, and the model's
            return [_distinct(("trail", walk.trail), ("trail", earlier.trail))]
        return _no_name_shared(walk, earlier) if walk.may_take & earlier.may_take else []

    def _untaken_hop(self, walk: WalkTaken, edge: "JoinedEdge") -> list[Any]:
        rm = edge.rm
        if rm.via is not None and rm.via.identity_column is not None:
            if walk.may_take is not None:
                return []
            assert edge.via_alias is not None
            return [_untaken_by(walk, via_column(edge.via_alias, rm.via.identity_column))]
        if walk.may_take is None:
            return []
        rel_type: Any = rm.rel_type
        types = {rm.rel_type}
        named = self._alternation_types.get(id(rm))  # type: ignore[attr-defined]
        if named is not None:
            # A row of a type no relationship declares is none a walk takes.
            via = rm.via
            assert via is not None and via.type_column is not None and edge.via_alias is not None
            types = set(named.values())
            rel_type = exp.Case(
                this=via_column(edge.via_alias, via.read_as(via.type_column)),
                ifs=[
                    exp.If(this=exp.Literal.string(value), true=exp.Literal.string(of))
                    for value, of in named.items()
                ],
                default=exp.Literal.string(""),
            )
        if not {(rm.source_label, rm.target_label, of) for of in types} & walk.may_take:
            return []
        apart = []
        for when, (source, target) in edge.ways():
            untaken = _untaken_by(walk, edge_name(rm, rel_type, source, target))
            if when is not None:
                untaken = _either(exp.not_(when.copy()), untaken)
            apart.append(untaken)
        return apart

    def _untaken_edge(self, walk: WalkTaken, rel_col: str) -> Any:
        if walk.may_take is not None:
            return _untaken_by(walk, exp.column(edge_name_column(rel_col)))
        return _untaken_by(walk, _edge_id(rel_col))
