# Copyright (c) 2026 Kenneth Stott
# Canary: 25902043-d63b-4f2b-b8f0-e65306a65caa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""shortestPath and allShortestPaths with a hop limit, searched one length at a time (REQ-603).

The search steps out from each end the statement narrows: ``*..4`` between two known people reads
two hops from each and joins them where they meet, not four hops from one. A step keeps a node only
when no shorter way reached it, so its cost follows the nodes near the ends, not the routes between
them. Each length answers only the pairs of ends no shorter one has; between one pair, a length is
not read once a shorter one is found.

Each step is a query of its own (a CTE that no CTE of itself reads), every hop the plain join of a
registered relationship, so governance reads it as it reads any hop.

A node has no shortest path to itself, as in Neo4j; ``*0..n`` answers it its path of no hops.

Between two labels it is the one search there is (``shortest_between``): a recursion over nodes of
several labels names the node it stands at by a key of any of them, which is no relationship's
condition. There a condition on the path keeps every way to a node, not the shortest alone, and the
shortest that meets it is chosen after (shortest_per_pair). A search of more reads than a statement
is written in goes as far as they reach, and a row it has no answer for says so (REQ-2135).
"""

from __future__ import annotations

import dataclasses
import itertools
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.gql.expr_ast import Binary, CypherExpr, Property, Variable
from provisa.gql.ir import MatchStep
from provisa.gql.path_walk import _expressions, _json_list, concat, reads_trail

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from provisa.gql.ir import MatchClause, RelPattern
    from provisa.gql.label_map import NodeMapping, RelationshipMapping
    from provisa.gql.path_functions import Trail

#: On a check of whether a search stopped short (translator._cut_checks): the hops it searched.
SEARCHED = "searched"

#: Ends the name of a CTE of what a step and those before it reached (_Search.reached).
REACHED = "_all"

#: A step's column of the node it stands at, as its JSON object, and of the node its last hop left:
#: each object is written once a way, and the lists and the relationship read it.
AT_NODE, LEFT_NODE = "_at_node", "_left_node"

#: The longest search written in steps, counted as the hops each step takes and, for each hop, the
#: nearer steps it leaves out (``step_reads``). The steps read those as one (``reached``), so what is
#: written grows by the hop limit, not by this count. A search past it is the recursive walk's,
#: which names each relationship once.
_MOST_READS = 180

_FUNCTIONS = frozenset({"shortestpath", "allshortestpaths"})


def _col(name: str, table: str) -> exp.Column:
    return exp.Column(
        this=exp.Identifier(this=name, quoted=name in ("nodes", "rels")),
        table=exp.Identifier(this=table),
    )


def _as(value: Any, name: str) -> Any:
    return exp.alias_(value, name, quoted=name in ("nodes", "rels"))


def _eq(left: Any, right: Any) -> exp.EQ:
    return exp.EQ(this=left, expression=right)


def _read(cte: str, alias: str) -> Any:
    return exp.alias_(exp.Table(this=exp.Identifier(this=cte)), alias, table=True)


def _any_in(cte: str) -> exp.Exists:
    return exp.Exists(this=exp.select(exp.Literal.number(1)).from_(_read(cte, "_s")))


def _none_in(cte: str, *conditions: exp.Expression) -> exp.Not:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    held = exp.select(exp.Literal.number(1)).from_(_read(cte, "_s"))
    return exp.Not(this=exp.Exists(this=held.where(*conditions) if conditions else held))


def _joined(before: Any, after: Any) -> Any:
    return exp.ArrayConcat(null_propagation=False, this=before, expressions=[after])


def _union(queries: list[exp.Select], distinct: bool = False) -> Any:
    result: Any = queries[0]
    for query in queries[1:]:
        result = exp.Union(this=result, expression=query, distinct=distinct)
    return result


def _derived(query: Any, alias: str) -> Any:
    return exp.alias_(exp.Subquery(this=query), alias, table=True)


def _object(keys: tuple[str, ...], said: dict[str, Any]) -> Any:
    """The JSON object of ``keys``, each saying what ``said`` holds for it."""
    pairs = [e for key in keys for e in (exp.Literal.string(key), said[key].copy())]
    return exp.Anonymous(this="JSON_OBJECT", expressions=pairs)


def _reads(value: object, names: set[str]) -> bool:
    return any(isinstance(e, Variable) and e.name in names for e in _expressions(value))


def _names_one(where: Any, var: str | None, nm: NodeMapping) -> bool:
    """Whether ``where`` holds ``var``'s key to one value, so the search has one such end."""
    from provisa.gql.path_functions import _conjuncts, _on_start_alone

    if var is None or where is None or len(nm.key_columns) > 1:
        return False

    def is_key(side: CypherExpr) -> bool:
        return (
            isinstance(side, Property)
            and isinstance(side.obj, Variable)
            and side.obj.name == var
            and nm.properties.get(side.name) == nm.id_column
        )

    return any(
        isinstance(c, Binary)
        and c.op == "="
        and is_key(c.left) != is_key(c.right)
        and _on_start_alone(c, var)
        and not isinstance(c.right if is_key(c.left) else c.left, Property)
        for c in _conjuncts(where.expression)
    )


def _labels_by_step(start: str, rels: list[RelationshipMapping], steps: int) -> list[set[str]]:
    """The labels a walk from ``start`` can be at after each number of hops."""
    at = [{start}]
    for _ in range(steps):
        at.append({r.target_label for r in rels if r.source_label in at[-1]})
    return at


@dataclasses.dataclass
class _Side:
    """The steps out from one end. A step is a CTE for each label it can be at, so a column of
    keys is one table's: one row per way to a node that many hops from the end and no nearer, of
    ``end_id``, ``cur_id`` and with a ``trail`` the path's nodes and relationships so far."""

    name: str
    start: NodeMapping
    seed_filter: Any
    rels: list[RelationshipMapping]
    against_stored: frozenset[int]
    trail: Trail | None
    #: Whether the trail holds the node each step reaches, or only those before it: where two
    #: sides meet, the node is one of the path's nodes, not two.
    holds_reached: bool
    #: The labels each step can be at from which the other end is within the hops left.
    at: list[set[str]]
    #: Whether each relationship is taken either way: one from a node to itself is then one way.
    both_ways: bool = False

    def step(self, n: int, label: str) -> str:
        labels = sorted(self.at[n])
        return f"{self.name}{n}" if len(labels) == 1 else f"{self.name}{n}_{labels.index(label)}"


def _key(nm: NodeMapping, alias: str) -> Any:
    from provisa.gql.path_functions import PathFunctionsMixin

    return PathFunctionsMixin._path_key(nm, alias, len(nm.key_columns) > 1)


def _keyed(nm: NodeMapping, alias: str) -> Any:
    """That ``alias``, a row of ``nm``'s, has its key. A step joins the last by that key, which a
    role may read masked, where every row would be the one node or none: a masked column in a
    condition is refused by name (sql_validator V005), so such a role is refused, not answered
    paths the data does not hold (REQ-603)."""
    return exp.not_(exp.Is(this=_key(nm, alias), expression=exp.null()))


def _table(nm: NodeMapping, alias: str) -> Any:
    return exp.alias_(
        exp.Table(
            this=exp.Identifier(this=nm.sql_table_name, quoted=True),
            db=exp.Identifier(this=nm.schema_name, quoted=True),
            catalog=exp.Identifier(this=nm.catalog_name, quoted=True),
        ),
        alias,
        table=True,
    )


def _by(ways: int) -> Any:
    """What tells one way from another: the node it comes by, as text where those are of several
    labels, whose keys may be of several types."""
    came = _col("cur_id", "_a")
    return _as(came if ways == 1 else exp.cast(came, "VARCHAR"), "_by")


@dataclasses.dataclass
class _Search:
    translator: Any
    #: Every shortest path of a pair (allShortestPaths), or one of them.
    every: bool
    #: Whether a step keeps every way to a node that takes no relationship twice, whatever nearer
    #: step reached it: a condition on the path may be met by a longer one alone.
    trails: bool = False
    #: Whether the ends are of two labels (shortest_by_length).
    between: bool = False
    ctes: list[tuple[str, Any]] = dataclasses.field(default_factory=list)
    #: The hops into each step, by its CTE's name.
    into: dict[str, Any] = dataclasses.field(default_factory=dict)
    #: The CTEs ``reached`` has written.
    held: set[str] = dataclasses.field(default_factory=set)

    def reads(self, side: _Side, count: int) -> Iterator[int]:
        """What each of ``side``'s steps up to ``count`` reads, told before any is written."""
        for n in range(1, count + 1):
            yield from self.step_reads(side, n)

    def step_reads(self, side: _Side, n: int) -> Iterator[int]:
        """What ``side``'s step ``n`` reads, for each label it can be at."""
        from provisa.gql.path_functions import _one_hop_per_junction

        for label in sorted(side.at[n]):
            taken = [
                r for r in side.rels if r.target_label == label and r.source_label in side.at[n - 1]
            ]
            hops = _one_hop_per_junction(taken, frozenset(), side.against_stored)
            self.into[side.step(n, label)] = hops
            nearer = 0 if self.trails else sum(label in side.at[before] for before in range(n))
            yield len(hops.rels) * (1 + nearer)

    def reached(self, steps: list[str], keys: tuple[str, str]) -> str:
        """The CTE of the ``keys`` of every row of ``steps``: the one there is, or those of all but
        the last and the last's. What each step, and each length, leaves out is then one read, not
        one of each before it: a search's reads grow by its hops, not by their square."""
        if len(steps) == 1:
            return steps[0]
        name = f"{steps[-1]}{REACHED}"
        if name not in self.held:
            self.held.add(name)
            before = self.reached(steps[:-1], keys)
            rows = [
                exp.select(*(_col(c, "_s") for c in keys)).from_(_read(cte, "_s"))
                for cte in (before, steps[-1])
            ]
            self.ctes.append((name, _union(rows)))
        return name

    def add(
        self,
        name: str,
        ways: list[exp.Select],
        by: tuple[str, ...],
        keep: list[exp.Expression],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> None:
        """The rows of ``ways`` as the CTE ``name``, ``keep`` read of each (``_r``): every one, or
        one for each value of ``by``."""
        if self.every or self.trails:
            if all(isinstance(e, exp.Column) for e in keep):
                rows: Any = _union(ways)
            else:
                rows = exp.select(*keep).from_(_derived(_union(ways), "_r"))
            self.ctes.append((name, rows))
            return
        if not any(e.alias_or_name == "nodes" for e in keep):
            # Rows of one value of ``by`` are the same row: no way is chosen of them.
            for way in ways:
                way.set("expressions", [e for e in way.expressions if e.alias != "_by"])
            only = ways[0].distinct(copy=False) if len(ways) == 1 else _union(ways, distinct=True)
            self.ctes.append((name, only))
            return
        if len(ways) == 1:
            held = {e.alias_or_name: e.unalias() for e in ways[0].expressions}
            rows = [e for e in ways[0].expressions if e.alias != "_by"]
            numbered = ways[0].select(*rows, append=False, copy=False)
        else:
            held = {c: _col(c, "_w") for c in (*by, "_by")}
            numbered = exp.select(exp.Star()).from_(_derived(_union(ways), "_w"))
        number = exp.Window(
            this=exp.RowNumber(),
            partition_by=[held[c].copy() for c in by],
            order=exp.Order(expressions=[exp.Ordered(this=held["_by"].copy())]),
        )
        one = (
            exp.select(*keep)
            .from_(_derived(numbered.select(exp.alias_(number, "_n"), copy=False), "_r"))
            .where(_eq(_col("_n", "_r"), exp.Literal.number(1)))
        )
        self.ctes.append((name, one))

    def walk(self, side: _Side, count: int) -> None:
        """Write ``side``'s steps, up to ``count``."""
        from provisa.gql.select_builder import node_json

        seed = exp.select(
            _as(_key(side.start, "_seed"), "end_id"), _as(_key(side.start, "_seed"), "cur_id")
        ).from_(_table(side.start, "_seed"))
        if side.seed_filter is not None:
            seed.where(side.seed_filter.copy(), copy=False)
        if self.between:
            seed.where(_keyed(side.start, "_seed"), copy=False)
        columns: tuple[str, ...] = ("end_id", "cur_id")
        if side.trail is not None:
            held = [node_json("_seed", side.start)] if side.holds_reached else []
            seed.select(
                _as(_json_list(held), "nodes"),
                _as(_json_list([]), "rels"),
                _as(node_json("_seed", side.start), AT_NODE),
                copy=False,
            )
        if self.trails:
            seed.select(_as(exp.Literal.string("|"), "trail"), copy=False)
            columns += ("trail",)
        self.ctes.append((side.step(0, side.start.type_name), seed))
        for n, label in ((n, label) for n in range(1, count + 1) for label in sorted(side.at[n])):
            hops = self.into[side.step(n, label)]
            sources = len({r.source_label for r in hops.rels})
            ways = [self.way(side, n, rel, hops, sources) for rel in hops.rels]
            keep: list[Any] = [_col(c, "_r") for c in columns]
            if side.trail is not None:
                keep += self.taken(side, hops, ways)
            self.add(side.step(n, label), ways, ("end_id", "cur_id"), keep)

    def way(self, side: _Side, n: int, rel: RelationshipMapping, hops: Any, sources: int) -> Any:
        """The rows of ``side``'s step ``n`` that come by ``rel``."""
        from provisa.gql.path_functions import _apply_hop, _untaken
        from provisa.gql.select_builder import node_json

        nodes = self.translator._lm.nodes
        near, far = nodes[rel.source_label], nodes[rel.target_label]
        way = (
            exp.select(_col("end_id", "_a"), _as(_key(far, "_nxt"), "cur_id"))
            .from_(_read(side.step(n - 1, rel.source_label), "_a"))
            .join(
                _table(near, "_cur"),
                on=_eq(_key(near, "_cur"), _col("cur_id", "_a")),
                join_type="INNER",
                copy=False,
            )
        )
        way = _apply_hop(way, rel, "_cur", far, "_nxt", _table(far, "_nxt"))
        if self.between:
            way.where(_keyed(far, "_nxt"), copy=False)
        if self.trails:
            edge_key = self.edge(rel, hops, near, far)
            way.select(
                _as(concat(_col("trail", "_a"), edge_key, exp.Literal.string("|")), "trail"),
                copy=False,
            )
            taken: Any = _col("trail", "_a")
            if (
                side.both_ways
                and id(rel) in hops.against_stored
                and rel.source_label == rel.target_label
            ):
                # From a node to itself, back is the way forward took: one relationship.
                forward = self.edge(rel, hops, near, far, turned=True)
                taken = concat(taken, forward, exp.Literal.string("|"))
            way.where(_untaken(taken, edge_key.copy()), copy=False)
        label = rel.target_label
        before = [side.step(i, label) for i in range(n) if label in side.at[i]]
        if before and not self.trails:
            # A node reached in fewer hops is on no shortest path at this many.
            nearer = _none_in(
                self.reached(before, ("end_id", "cur_id")),
                _eq(_col("end_id", "_s"), _col("end_id", "_a")),
                _eq(_col("cur_id", "_s"), _key(far, "_nxt")),
            )
            way.where(nearer, copy=False)
        if side.trail is not None:
            way.select(
                _col("nodes", "_a"),
                _col("rels", "_a"),
                _as(_col(AT_NODE, "_a"), LEFT_NODE),
                _as(node_json("_nxt", far), AT_NODE),
                copy=False,
            )
        return way if self.every or self.trails else way.select(_by(sources), copy=False)

    def taken(self, side: _Side, hops: Any, ways: list[exp.Select]) -> list[Any]:
        """The path's nodes and relationships with the hop of ``ways`` taken, and the node it
        reaches, read of the row ``_r`` of any of them. A relationship's ends are the nodes the row
        holds; what else its object says that is not the same of every way is given each way's
        rows as a column."""
        from provisa.gql.path_functions import _trail_with

        edges = [self.relationship(rel, hops) for rel in hops.rels]
        backward = [id(rel) in hops.against_stored for rel in hops.rels]
        at, left = _col(AT_NODE, "_r"), _col(LEFT_NODE, "_r")
        said: dict[str, Any] = {}
        for key in dict.fromkeys(key for edge in edges for key in edge):
            if key in ("startNode", "endNode"):
                continue
            of_each = [edge.get(key) for edge in edges]
            first = of_each[0]
            if (
                first is not None
                and first.find(exp.Column) is None
                and all(value == first for value in of_each)
            ):
                said[key] = first
                continue
            for way, value in zip(ways, of_each, strict=True):
                way.select(_as(exp.null() if value is None else value, f"_edge_{key}"), copy=False)
            said[key] = _col(f"_edge_{key}", "_r")
        if len(set(backward)) == 1:
            start, end = (at, left) if backward[0] else (left, at)
        else:
            for way, back in zip(ways, backward, strict=True):
                way.select(_as(exp.Literal.number(int(back)), "_back"), copy=False)
            back = _eq(_col("_back", "_r"), exp.Literal.number(1))
            start, end = (
                exp.Case(ifs=[exp.If(this=back.copy(), true=one)], default=other)
                for one, other in ((at, left), (left, at))
            )
        said |= {"startNode": start, "endNode": end}
        shapes = list(dict.fromkeys(tuple(edge) for edge in edges))
        objects = [_object(shape, said) for shape in shapes]
        taken = objects[0]
        if len(shapes) > 1:
            # A relationship read of a junction names its table, and one of a key has none.
            for way, edge in zip(ways, edges, strict=True):
                shape = exp.Literal.number(shapes.index(tuple(edge)))
                way.select(_as(shape, "_shape"), copy=False)
            taken = exp.Case(
                ifs=[
                    exp.If(this=_eq(_col("_shape", "_r"), exp.Literal.number(i)), true=built)
                    for i, built in enumerate(objects[:-1])
                ],
                default=objects[-1],
            )
        node = at if side.holds_reached else left
        assert side.trail is not None  # the caller's: only a carried path has objects
        return [
            _as(_trail_with(_col("nodes", "_r"), node.copy(), side.trail), "nodes"),
            _as(_trail_with(_col("rels", "_r"), taken, side.trail), "rels"),
            at.copy(),
        ]

    def relationship(self, rel: RelationshipMapping, hops: Any) -> dict[str, Any]:
        """What a flat path's object of the relationship a hop takes says, by its keys, each read
        where the hop is joined (select_builder.path_edge_json)."""
        from provisa.gql.path_functions import _hop_objects

        nodes = self.translator._lm.nodes
        _, edge = _hop_objects(
            rel,
            hops.type_of(rel),
            "_cur",
            nodes[rel.source_label],
            nodes[rel.target_label],
            id(rel) in hops.against_stored,
            self.translator._one_shape,
        )
        pairs = edge.expressions
        return {key.name: value for key, value in zip(pairs[::2], pairs[1::2], strict=True)}

    def edge(
        self,
        rel: RelationshipMapping,
        hops: Any,
        near: NodeMapping,
        far: NodeMapping,
        turned: bool = False,
    ) -> Any:
        """The relationship a hop takes (path_functions._edge_key). ``turned``: named as if taken
        the other way."""
        from provisa.gql.path_functions import _edge_key

        back = (id(rel) in hops.against_stored) != turned
        return _edge_key(rel, hops.type_of(rel), _key(near, "_cur"), _key(far, "_nxt"), back)


def _fits(search: _Search, steps: list[tuple[_Side, int]]) -> bool:
    """Whether ``steps`` are written in no more reads than ``_MOST_READS``."""
    reads = 0
    for more in itertools.chain(*(search.reads(side, count) for side, count in steps)):
        reads += more
        if reads > _MOST_READS:
            return False
    return True


def _searched(
    search: _Search, steps_of: Callable[[int], list[tuple[_Side, int]]], most: int
) -> int:
    """The longest path, up to ``most``, a search of no more reads than ``_MOST_READS`` finds."""
    reads, written = 0, {id(side): 0 for side, _ in steps_of(most)}
    for length in range(1, most + 1):
        for side, count in steps_of(length):
            if count > written[id(side)]:
                reads += sum(search.step_reads(side, count))
                written[id(side)] = count
        if reads > _MOST_READS:
            return length - 1
    return most


def _tells_short(t: Any) -> bool:
    """Whether the statement can say its search stopped short with no row to say it on
    (translator._told_when_short): its rows are the answer, in no order a row put beside them
    would lose."""
    ast = t._ast
    return (
        t._answers
        and t._call_of is None
        and not ast.modifiers_of_whole
        and not ast.order_by
        and ast.construct is None
    )


def _too_many_routes(
    function: str, src_nm: NodeMapping, tgt_nm: NodeMapping, written: int, least: int
) -> Exception:
    from provisa.gql.translator_types import CypherTranslateError

    named = {name.lower(): name for name in ("shortestPath", "allShortestPaths")}[function.lower()]
    limit = f"an upper limit of {written} hops or fewer, or " if written >= max(least, 1) else ""
    return CypherTranslateError(
        f"{named} from {src_nm.label} to {tgt_nm.label} has more ways through the model's "
        f"relationships than one statement can search: give its relationship {limit}"
        "the types it may take"
    )


def shortest_by_length(
    translator: Any,
    clause: MatchClause,
    function: str,
    rel: RelPattern | None,
    ends: tuple[tuple[str | None, NodeMapping], tuple[str | None, NodeMapping]],
    rels: list[RelationshipMapping],
    backward: frozenset[int],
    hops: tuple[int, int],
    against_walk: bool,
    end_held: bool,
    *,
    between: bool = False,
    by_limit: bool = False,
) -> tuple[exp.Expression, list[dict]] | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The statement's rows of a shortest path search from ``ends[0]`` to ``ends[1]`` over
    ``rels`` (``backward``: the ids of those walked against their stored way), of ``hops`` (least,
    most). ``end_held``: an earlier clause holds ``ends[1]``'s row.

    ``between``: the ends are of two labels, which this search alone answers. Its routes are every
    way through the relationships from the one label to the other, a hop limit past the longest
    being that one's; one with no route to write is refused by name, as is a search the statement
    can neither write whole nor say it is short of (``_searched``). ``by_limit``: the most hops are
    the depth limit, not the pattern's, so a path past them is one the search is short of.

    None where the recursive walk answers it instead: a condition on the path or its
    relationships, which a longer path may meet and the shortest not; neither end narrowed; one
    node named as both ends; or a search of more reads than ``_MOST_READS``, which is told before any
    of it is written."""
    from provisa.gql.path_functions import _far_alias, _reversed

    t = translator
    limit = hops[1]
    (src_var, src_nm), (tgt_var, tgt_nm) = ends
    least, most = hops
    if function.lower() not in _FUNCTIONS or most < 1:
        return None
    if not between and (least > 1 or most > _MOST_READS):
        return None
    if src_var is not None and src_var == tgt_var:
        return None
    of_path = {n for n in (clause.variable, rel.variable if rel is not None else None) if n}
    where = t._stage_where
    conditions = [s.where for s in t._ast.pipeline if isinstance(s, MatchStep)]
    rel_named = rel is not None and rel.variable is not None
    conditional = _reads([where, *conditions], of_path)
    if conditional and not between:
        return None
    src_filter, tgt_filter = t._seed_filter(src_var), t._seed_filter(tgt_var)
    if src_filter is None and tgt_filter is None and not between:
        return None
    rels = [r for r in rels if r.source_label in t._lm.nodes and r.target_label in t._lm.nodes]
    back = [_reversed(r) for r in rels]
    if between:
        # Of the limit, what the routes can take; no more steps than can be written are followed.
        steps_ahead = _MOST_READS + 1 if by_limit else min(most, _MOST_READS + 1)
        ahead = _labels_by_step(src_nm.type_name, rels, steps_ahead)
        most = max((n for n, at in enumerate(ahead) if tgt_nm.type_name in at), default=0)
        if most < max(least, 1):
            raise _too_many_routes(function, src_nm, tgt_nm, 0, least)
    from_src = _labels_by_step(src_nm.type_name, rels, most)
    from_tgt = _labels_by_step(tgt_nm.type_name, back, most)

    def useful(at: list[set[str]], other: list[set[str]], most: int) -> list[set[str]]:
        # At a label the other end is within the hops left of, whatever way the search takes.
        return [
            labels & set().union(*other[: most - n + 1]) for n, labels in enumerate(at[: most + 1])
        ]

    src_at, tgt_at = useful(from_src, from_tgt, most), useful(from_tgt, from_src, most)
    if not src_at[0] or not tgt_at[0]:
        return None  # no relationships lead from the one label to the other in so many hops
    walks = sum(1 for name, _ in t._recursive_ctes if name.startswith("_traverse_"))
    walk = "_t" if walks == 0 else f"_t{walks + 1}"
    name = f"_traverse_{src_var or src_nm.type_name.lower()}"
    if any(held == name for held, _ in t._recursive_ctes):
        name = f"{name}{walk}"
    in_order: Trail = "prepend" if against_walk else "append"
    reverse: Trail = "append" if against_walk else "prepend"
    # The nodes and relationships are carried only where the statement reads them; its length is
    # the walk's own hops (expr_context).
    named = clause.variable is not None and (
        rel_named or any(reads_trail(held, clause.variable) for held in t._reads())
    )
    trails = conditional or least > 1
    search = _Search(t, function.lower() == "allshortestpaths", trails, between)
    both = src_filter is not None and tgt_filter is not None and not trails
    from_start = _Side(
        name=f"_near{walk}_",
        start=src_nm,
        seed_filter=src_filter,
        rels=rels,
        against_stored=frozenset(id(r) for r in rels if id(r) in backward),
        trail=in_order if named else None,
        holds_reached=True,
        at=src_at,
        both_ways=bool(backward),
    )
    from_end = _Side(
        name=f"_far{walk}_",
        start=tgt_nm,
        seed_filter=tgt_filter,
        rels=back,
        against_stored=frozenset(
            id(b) for b, r in zip(back, rels, strict=True) if id(r) not in backward
        ),
        trail=reverse if named else None,
        holds_reached=not both,
        at=tgt_at,
        both_ways=bool(backward),
    )
    one_side = from_start if tgt_filter is None or (trails and src_filter is not None) else from_end

    def steps_of(length: int) -> list[tuple[_Side, int]]:
        if both:
            return [(from_start, (length + 1) // 2), (from_end, length // 2)]
        return [(one_side, length)]

    written = most
    if between:
        written = _searched(search, steps_of, min(most, limit))
        if written < most and (written < max(least, 1) or not _tells_short(t)):
            # The longest hop limit a statement holds: one leaves out what leads nowhere in it.
            holds = written
            while holds < min(most, limit):
                start = dataclasses.replace(from_start, at=useful(from_src, from_tgt, holds + 1))
                end = dataclasses.replace(from_end, at=useful(from_tgt, from_src, holds + 1))
                steps = [
                    (start if side is from_start else end, n) for side, n in steps_of(holds + 1)
                ]
                if not _fits(search, steps):
                    break
                holds += 1
            raise _too_many_routes(function, src_nm, tgt_nm, holds, least)
    elif not _fits(search, steps_of(most)):
        return None
    steps = steps_of(written)
    meets = (
        [sorted(src_at[(n + 1) // 2] & tgt_at[n // 2]) for n in range(written + 1)] if both else []
    )
    for side, count in steps:
        search.walk(side, count)
    columns = (
        *("src_id", "cur_id", "hops"),
        *(("nodes", "rels") if named else ()),
        *(("trail",) if trails else ()),
    )
    answers: list[exp.Select] = []
    if both:
        one_pair = _names_one(where, src_var, src_nm) and _names_one(where, tgt_var, tgt_nm)
        halves = [("_a", "_b"), ("_b", "_a")][against_walk]
        found: list[str] = []
        for length, meet in enumerate(meets):
            i, j = (length + 1) // 2, length // 2
            ways = []
            for label in meet:
                way = (
                    exp.select(
                        _as(_col("end_id", "_a"), "src_id"),
                        _as(_col("end_id", "_b"), "cur_id"),
                        _as(exp.Literal.number(length), "hops"),
                    )
                    .from_(_read(from_start.step(i, label), "_a"))
                    .join(
                        _read(from_end.step(j, label), "_b"),
                        on=_eq(_col("cur_id", "_b"), _col("cur_id", "_a")),
                        join_type="INNER",
                        copy=False,
                    )
                )
                if found:
                    pair = (
                        _eq(_col("src_id", "_s"), _col("end_id", "_a")),
                        _eq(_col("cur_id", "_s"), _col("end_id", "_b")),
                    )
                    shorter = search.reached(found, ("src_id", "cur_id"))
                    way.where(_none_in(shorter, *(() if one_pair else pair)), copy=False)
                if named:
                    way.select(
                        *(
                            _as(_joined(*(_col(c, h) for h in halves)), c)
                            for c in ("nodes", "rels")
                        ),
                        copy=False,
                    )
                ways.append(way if search.every else way.select(_by(len(meet)), copy=False))
            if not ways:
                continue
            met = f"_met{walk}_{length}"
            search.add(met, ways, ("src_id", "cur_id"), [_col(c, "_r") for c in columns])
            found.append(met)
            if length >= least:
                answers.append(
                    exp.select(*(_col(c, "_m") for c in columns)).from_(_read(met, "_m"))
                )
    else:
        side, other = one_side, tgt_nm if one_side is from_start else src_nm
        start, end = ("end_id", "cur_id") if side is from_start else ("cur_id", "end_id")
        answers = [
            exp.select(
                _as(_col(start, "_m"), "src_id"),
                _as(_col(end, "_m"), "cur_id"),
                _as(exp.Literal.number(length), "hops"),
                *(_col(c, "_m") for c in columns[3:]),
            ).from_(_read(side.step(length, other.type_name), "_m"))
            for length in range(least, written + 1)
            if other.type_name in side.at[length]
        ]
    if not answers:
        if between:
            raise _too_many_routes(function, src_nm, tgt_nm, 0, least)
        return None
    search.ctes.append((name, _union(answers)))
    if written < most:
        # A step of the last length holds a node a longer path may go on from.
        ahead_of = [
            exp.or_(*(_any_in(side.step(count, label)) for label in sorted(side.at[count])))
            for side, count in steps
        ]
        if both and _names_one(where, src_var, src_nm) and _names_one(where, tgt_var, tgt_nm):
            ahead_of += [exp.not_(_any_in(name))]
        short = exp.and_(*ahead_of)
        short.meta[SEARCHED] = written
        t._cut_checks.append(short)
    t._recursive_ctes += search.ctes

    src_alias = src_var or src_nm.table_name
    tgt_alias = tgt_var or _far_alias(tgt_nm, src_alias)
    join_type = "LEFT" if clause.optional else "INNER"
    from_start_row = _eq(_col("src_id", walk), _key(src_nm, src_alias))
    met_at: Any = from_start_row
    to_end = _eq(_key(tgt_nm, tgt_alias), _col("cur_id", walk))
    if end_held:
        # The far end is a row the statement holds: the path is one to that row.
        met_at = exp.and_(met_at, to_end)
    joins = [{"table": _read(name, walk), "on": met_at, "join_type": join_type}]
    if not end_held:
        joins.append({"table": _table(tgt_nm, tgt_alias), "on": to_end, "join_type": join_type})
    if clause.variable is not None:
        t._walk_hops[clause.variable] = exp.Column(
            this=exp.Identifier(this="hops", quoted=True), table=exp.Identifier(this=walk)
        )
    if named:
        t._walk_trails[clause.variable] = (_col("nodes", walk), _col("rels", walk))
    source = _table(src_nm, src_alias)
    if trails:
        from provisa.gql.shortest_per_pair import nearest

        ends_read: dict[str, list[tuple[Any, Any]]] = {}
        if src_var is not None:
            ends_read[src_var] = [(source, from_start_row)]
        if tgt_var is not None:
            ends_read[tgt_var] = [(_table(tgt_nm, tgt_alias), to_end)]
        chosen = nearest(
            t,
            clause,
            rel,
            name,
            walk,
            every=search.every,
            columns=columns[:-1],
            pair=("src_id", "cur_id"),
            least=least,
            loop=None,
            ends=ends_read,
        )
        joins[0]["table"] = exp.alias_(chosen, walk, table=True)
    return source, joins
