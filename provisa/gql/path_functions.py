# Copyright (c) 2026 Kenneth Stott
# Canary: 7e3a9c1f-4b2d-4e8a-9f5c-1d6b8e2a4f7c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PathFunctionsMixin — shortestPath / allShortestPaths translation.

Separated from translator.py to keep that file under 1000 lines.
Mixed into _Translator; relies on _lm, _var_table, _choose,
_recursive_ctes.
"""

from __future__ import annotations

import copy
import dataclasses
import itertools
from typing import TYPE_CHECKING, Any, Literal, cast

import sqlglot.expressions as exp

from provisa.compiler import walk_checks
from provisa.compiler.sql_selection import MOST_JOINED, WALK
from provisa.compiler.sql_types import fill_alias
from provisa.core import settings_registry
from provisa.gql.label_map import (
    GRAPH_ID,
    CypherLabelMap,
    JunctionMapping,
    NodeMapping,
    RelationshipMapping,
)
from provisa.gql.expr_ast import (
    Binary,
    CypherExpr,
    ListLiteral,
    Parameter,
    Paren,
    Property,
    Variable,
)
from provisa.gql.expr_ast import Literal as CypherLiteral
from provisa.gql.expr_ast import walk as expr_nodes
from provisa.gql.ir import MatchClause, NodePattern, PathFunction, RelPattern, WhereClause
from provisa.gql.node_keys import as_told, label_of
from provisa.gql.path_walk import (
    UNLABELLED_ENDS,
    _json_list,
    asks_distinct_ends,
    concat,
    reads_trail,
)
from provisa.gql.shortest_by_length import SEARCHED, _any_in, _tells_short
from provisa.gql.translator_helpers import (  # REQ-1586
    _make_junction_joins,
    composite_key_on,
    is_there,
    via_column,
)
from provisa.gql.translator_union import key_names
from provisa.gql.written_walk import (
    HOPS,
    TRAIL,
    NODES,
    RELS,
    WalkEnd,
    WrittenWalk,
    furthest,
    known_by_its_key,
    on_keys,
    same_key,
    walk_by_keys,
    ways_between,
    written_walk,
)
from provisa.gql.walks_apart import key_in_name

# Requirements: REQ-345, REQ-347, REQ-348, REQ-349, REQ-350, REQ-351, REQ-2376


#: How a walk's trail takes each hop: added after the hops before it, or, for a walk read back
#: to the pattern's first node (_in_pattern_order), before them.
Trail = Literal["append", "prepend"]


# ---------------------------------------------------------------------------
# Module-level pure helpers (no mixin state)
# ---------------------------------------------------------------------------


def _goes_past(
    lm: CypherLabelMap, rels: list[RelationshipMapping], start: str, ends: set[str], limit: int
) -> bool:
    """Whether a walk over ``rels`` from ``start`` to one of ``ends``, as long as the schema says
    (written_walk.furthest), can take more hops than ``limit``, the depth limit, which cuts it
    there (REQ-2135, REQ-348). One of more ways than are joined flat (None) can."""
    rels = [r for r in rels if r.source_label in lm.nodes and r.target_label in lm.nodes]
    return any(
        ways_between(lm, rels, start, end, limit + 1, MOST_JOINED, by_limit=True) != []
        for end in ends
    )


def _extract_path_nodes(
    pf: PathFunction,
    CypherTranslateError: type,
) -> tuple[NodePattern, NodePattern, RelPattern | None]:
    """Validate and extract src/tgt nodes and optional rel from a PathFunction."""
    pattern = pf.pattern
    if len(pattern.nodes) < 2:
        raise CypherTranslateError("Path function requires at least two nodes")
    rel: RelPattern | None = pattern.rels[0] if pattern.rels else None
    src_node = pattern.nodes[0]
    tgt_node = pattern.nodes[-1]
    if rel is not None and rel.direction == "left":
        # (a)<-[...]-(b) is (b)-[...]->(a): the path leaves the node the arrow leaves (#151).
        src_node, tgt_node = tgt_node, src_node
    return src_node, tgt_node, rel


def _in_pattern_order(steps: tuple[list, list], against_walk: bool) -> tuple[list, list]:
    """A path's (nodes, step edges) from the pattern's first node to its last: a walk taken from
    the pattern's last node (``against_walk``: ``(a)<-[...]-(b)`` walked from b) read backward.
    Each step edge keeps its own ends, so it stays the relationship as stored (Neo4j)."""
    nodes, edges = steps
    return (nodes[::-1], edges[::-1]) if against_walk else (nodes, edges)


def _register_path_vars(
    var_table: dict,
    src_var: str | None,
    tgt_var: str | None,
    src_nm: NodeMapping,
    tgt_nm: NodeMapping,
) -> None:
    """Register src/tgt node variables in the var_table if not already present."""
    if src_var and src_var not in var_table:
        var_table[src_var] = (src_var, src_nm)
    if tgt_var and tgt_var not in var_table:
        var_table[tgt_var] = (tgt_var, tgt_nm)


#: The operators a condition on a walk's start may use to narrow the rows it starts from.
_SEED_OPS = frozenset({"=", "<>", "<", "<=", ">", ">=", "IN", "AND", "OR"})


def _conjuncts(expr: CypherExpr) -> list[CypherExpr]:
    """``expr``'s top-level AND operands, through parentheses."""
    if isinstance(expr, Paren):
        return _conjuncts(expr.inner)
    if isinstance(expr, Binary) and expr.op.upper() == "AND":
        return [*_conjuncts(expr.left), *_conjuncts(expr.right)]
    return [expr]


def _on_start_alone(expr: CypherExpr, start: str) -> bool:
    """Whether ``expr`` compares ``start``'s properties with literals and parameters, one value for
    the whole statement each, and reads nothing else."""
    if isinstance(expr, Paren):
        return _on_start_alone(expr.inner, start)
    if isinstance(expr, Binary):
        return (
            expr.op.upper() in _SEED_OPS
            and _on_start_alone(expr.left, start)
            and _on_start_alone(expr.right, start)
        )
    if isinstance(expr, Property):
        return isinstance(expr.obj, Variable) and expr.obj.name == start
    if isinstance(expr, ListLiteral):
        return all(isinstance(i, (CypherLiteral, Parameter)) for i in expr.items)
    return isinstance(expr, (CypherLiteral, Parameter))


def _written_on(name: str, held: str, condition: CypherExpr) -> CypherExpr:
    """``condition``, on the variable ``held``, as one on ``name``."""
    condition = copy.deepcopy(condition)
    for node in expr_nodes(condition):
        if isinstance(node, Variable) and node.name == held:
            node.name = name
    return condition


def _reads_alias_alone(sql: exp.Expression, alias: str) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``sql`` reads columns of ``alias`` and of nothing else, and no subquery."""
    columns = list(sql.find_all(exp.Column))
    return (
        bool(columns)
        and all(c.table == alias for c in columns)
        and sql.find(exp.Subquery, exp.Select) is None
    )


def _narrowed_to(condition: Any, nm: NodeMapping) -> int:
    """How few of ``nm``'s rows ``condition`` keeps, as far as its form says: 4 where it gives the
    key, 3 a list of keys, 2 another column's value, 1 a list or a range of values, and 0 where it
    may keep them all (``<>``, or no condition). Of several, all of which hold, the narrowest."""
    if condition is None:
        return 0
    given: set[str] = set()

    def of(part: Any) -> int:
        if isinstance(part, exp.Paren):
            return of(part.this)
        if isinstance(part, exp.And):
            return max(of(part.this), of(part.expression))
        if isinstance(part, exp.Or):
            return min(of(part.this), of(part.expression))
        columns = list(part.find_all(exp.Column))
        if len(columns) != 1:
            return 0  # two of its columns compared, or none
        named = [columns[0].name] == key_names(nm)
        if isinstance(part, exp.EQ):
            return 4 if named else 2
        if isinstance(part, exp.In) or part.find(exp.Any) is not None:
            return 3 if named else 1
        return 1 if isinstance(part, (exp.LT, exp.LTE, exp.GT, exp.GTE)) else 0

    for part in condition.flatten() if isinstance(condition, exp.And) else [condition]:
        part = part.unnest()
        if isinstance(part, exp.EQ):
            columns = list(part.find_all(exp.Column))
            given |= {c.name for c in columns} if len(columns) == 1 else set()
    return 4 if given >= set(key_names(nm)) else of(condition)


@dataclasses.dataclass(frozen=True)
class _FromEnd:
    """A walk taken from the pattern's end to its start, which the statement narrows less: the
    relationships it takes that way, and of those the ids ``_build_recursive_cte`` is told."""

    rels: list[RelationshipMapping]
    backward: frozenset[int]
    against_stored: frozenset[int]


def _extract_rel_attrs(
    rel: RelPattern | None,
) -> tuple[list[str] | None, bool, bool, int, int, bool]:
    """Extract rel_types, variable_length, is_undirected, max_hops, min_hops and by_limit from an
    optional RelPattern. A variable-length pattern with no lower bound starts at one hop, as
    Cypher's does; one with no upper bound walks to the operator's depth limit (REQ-2135), and
    ``by_limit`` says so, for the result to say when the walk was cut there."""
    rel_types = list(rel.types) if rel and rel.types else None
    variable_length = bool(rel and rel.variable_length)
    is_undirected = bool(rel and getattr(rel, "direction", "right") == "none")
    by_limit = variable_length and rel is not None and rel.max_hops is None
    max_hops: int = 1
    if by_limit:
        max_hops = settings_registry.value("graph.depth_limit")
    elif variable_length and rel is not None and rel.max_hops is not None:
        max_hops = rel.max_hops
    min_hops = (
        rel.min_hops if variable_length and rel is not None and rel.min_hops is not None else 1
    )
    return rel_types, variable_length, is_undirected, max_hops, min_hops, by_limit


def _filter_allowed_rels(
    lm: CypherLabelMap,
    rel_types: list[str] | None,
    named: frozenset[str] = frozenset(),
) -> list[RelationshipMapping]:
    """Return schema rels matching the given rel_types filter (None = all).

    Relationships with source_constant are synthetic meta-navigation joins
    (e.g. HAS_TABLE).  They anchor every data row to a single registered_tables
    entry via a constant, not a real FK column, so they cannot be traversed as
    intermediate hops in a variable-length path without producing impossible
    contradictory join conditions.  Exclude them unless the caller explicitly
    names them.

    A parameterized table has no rows to walk, named or not (REQ-2135): no relationship touching
    one is taken.

    A walk of no type is a wildcard (REQ-2376): it takes only the relationships whose ends are in
    the domain filter's selection, or are the tables the pattern names (``named``).
    """
    return [
        r
        for r in lm.relationships.values()
        if (rel_types is None or r.rel_type in rel_types)
        and (rel_types is not None or not r.constant_source)
        and not lm.touches_parameterized(r)
        and (rel_types is not None or lm.wildcard_rel(r, named))
    ]


def _hop_of(rel: RelationshipMapping, every_hop: dict[str, Any]) -> RelationshipMapping | None:
    """``rel`` as a hop of a walk whose inline property map is ``every_hop`` (each key's value as
    SQL, REQ-348): its junction's rows that hold the map. A relationship with no such property (no
    junction, or no column for a key) has none, so it takes no hop of the walk (None)."""
    if not every_hop:
        return rel
    via = rel.via
    if via is None or any(key not in via.attributes for key in every_hop):
        return None
    held = tuple((via.attributes[key], value) for key, value in every_hop.items())
    return dataclasses.replace(rel, via=dataclasses.replace(via, hop_conditions=held))


def _hops_of(
    rels: list[RelationshipMapping], every_hop: dict[str, Any]
) -> list[RelationshipMapping]:
    """Each of ``rels`` a walk with the inline property map ``every_hop`` can take (_hop_of)."""
    return [hop for hop in (_hop_of(r, every_hop) for r in rels) if hop is not None]


def _paths_of(
    paths: list[list[RelationshipMapping]], every_hop: dict[str, Any]
) -> list[list[RelationshipMapping]]:
    """Each schema path of ``paths`` whose every hop a walk with the inline property map
    ``every_hop`` can take, each hop filtered by it (_hop_of)."""
    kept = []
    for path in paths:
        hops = _hops_of(path, every_hop)
        if len(hops) == len(path):
            kept.append(hops)
    return kept


def _one_per_join(rels: list[RelationshipMapping]) -> list[RelationshipMapping]:
    """``rels`` with each join once (REQ-2135): an undirected walk takes a relationship either way,
    so a join declared from both ends (SUBMITTED and SUBMITTED_BY) is one edge, not a tie."""
    first: dict[str, RelationshipMapping] = {}
    for r in rels:
        first.setdefault(r.join, r)
    return list(first.values())


def _refuse_parameterized_end(nm: NodeMapping, error: type[Exception]) -> None:
    """A path named to start or end on a parameterized table (REQ-2135): said by name, since a
    search has no way to give it arguments."""
    if nm.parameterized:
        raise error(
            f"a path cannot include {nm.label}: its table is read by arguments, which a path "
            "search has no way to give"
        )


def _rels_between(
    rels: list[RelationshipMapping], src_types: list[str], tgt_types: list[str]
) -> list[RelationshipMapping]:
    """The relationships that lie on some directed path from ``src_types`` to ``tgt_types`` (#157):
    one whose source the path can reach and whose target the path can go on from. A relationship
    elsewhere in the model is no part of the pattern, whatever its shape."""

    def reach(starts: list[str], step_from: str, step_to: str) -> set[str]:
        seen, frontier = set(starts), list(starts)
        while frontier:
            at = frontier.pop()
            for r in rels:
                if getattr(r, step_from) == at and getattr(r, step_to) not in seen:
                    seen.add(getattr(r, step_to))
                    frontier.append(getattr(r, step_to))
        return seen

    from_src = reach(src_types, "source_label", "target_label")
    to_tgt = reach(tgt_types, "target_label", "source_label")
    return [r for r in rels if r.source_label in from_src and r.target_label in to_tgt]


@dataclasses.dataclass(frozen=True)
class _FreeEnd:
    """The end of a path search that no label places and no earlier clause binds to a table
    (REQ-348, ONE END BOUND OR BINDABLE): whatever node the walk reaches. ``var`` names it (None:
    anonymous); ``domain`` is the ad-hoc domain of the labels the walk can reach; ``types`` pairs
    each one's traversal type with its label; ``bound``: an earlier clause holds it, as a union of
    labels, so the walk is tied to that row rather than reading the union again."""

    var: str | None
    domain: str
    types: tuple[tuple[str, str], ...]
    bound: bool


def _one_key_type(nms: list[NodeMapping]) -> bool:
    """Whether the key columns of ``nms``'s tables are of one type, as each registers it
    (integers of any width one type, as translator_union's union_type takes them). A label map
    built from the model registers every column's type (label_map: property_types, the key
    included); a table that registers none -- a label map built by hand -- states no other type,
    so its key is carried as it is."""
    from provisa.core.ir_types import to_ir
    from provisa.gql.translator_union import _INTEGERS

    kinds: set[str] = set()
    for nm in {nm.type_name: nm for nm in nms}.values():
        key = next((p for p, c in nm.properties.items() if c == nm.id_column), None)
        registered = dict(nm.property_types).get(key) if key is not None else None
        if registered is not None:
            kinds.add(to_ir(str(registered)))
    return len(kinds) <= 1 or kinds <= _INTEGERS


def _graph_id(alias: str) -> exp.Column:
    """The graph identity of ``alias``'s node, a row of a graph session's relation."""
    return exp.Column(
        this=exp.Identifier(this=GRAPH_ID, quoted=True), table=exp.Identifier(this=alias)
    )


def _far_alias(nm: NodeMapping, start: str) -> str:
    """The alias a walk's unnamed far end is read under beside its start, ``start``: its table's
    name, or one of its own where the start is an unnamed node of that table too."""
    return nm.table_name if nm.table_name != start else f"{nm.table_name}__far"


def _free_id(var: str) -> exp.Column:
    """The identity column of a free end's union (``label|key``)."""
    return exp.Column(this=exp.Identifier(this="__id"), table=exp.Identifier(this=var))


def _within_reach(
    rels: list[RelationshipMapping], src_types: list[str], depth: int
) -> list[RelationshipMapping]:
    """The relationships a walk from ``src_types`` can take within ``depth`` hops: one whose source
    the walk reaches in fewer. A relationship of the model's other labels -- another domain's --
    is no step of the walk, and a label no relationship touches takes none."""
    seen, frontier = set(src_types), list(src_types)
    for _ in range(depth - 1):
        frontier = [
            r.target_label
            for r in rels
            if r.source_label in frontier and r.target_label not in seen
        ]
        seen.update(frontier)
    return [r for r in rels if r.source_label in seen]


def _needs_recursive_cte(
    variable_length: bool,
    is_undirected: bool,
    src_type: str,
    tgt_type: str,
    allowed_rels: list[RelationshipMapping],
    every_path: bool,
    max_hops: int,
) -> bool:
    """Return True when a recursive CTE is required instead of flat JOINs.

    Recursive is needed when src==tgt label (same-type start/end) OR any
    allowed rel loops back to the same node type (e.g. KNOWS: Person→Person), OR
    the walk takes every path and has the hops to come to a type again.
    ``every_path``: the walk takes every path of the data within its bounds, not a shortest one.
    """
    if is_undirected:
        # #310: a walk from a type back to the same type, either way, recurses. So does one that
        # takes every path between two types: a relationship taken back the way the last one came
        # (to the pet's other owner) is a step no path of the schema repeats. A shortest path
        # between two types follows the schema's, flat.
        return variable_length and (src_type == tgt_type or every_path)
    return variable_length and (
        src_type == tgt_type
        or any(r.source_label == r.target_label for r in allowed_rels)
        or (every_path and _goes_round(allowed_rels, src_type, tgt_type, max_hops))
    )


def _goes_round(rels: list[RelationshipMapping], start: str, end: str, most: int) -> bool:
    """Whether a walk of ``most`` hops or fewer from ``start`` to ``end`` can come to a type it has
    been at: a path no route of the schema, which passes each type once, is."""
    onward: dict[str, set[str]] = {}
    for rel in rels:
        onward.setdefault(rel.source_label, set()).add(rel.target_label)

    def hops_from(at: str) -> dict[str, int]:
        """The fewest hops, one or more, from ``at`` to each type it leads to."""
        found: dict[str, int] = {}
        reached, hops = {at}, 0
        while reached:
            hops += 1
            reached = {t for r in reached for t in onward.get(r, ())} - found.keys()
            found.update(dict.fromkeys(reached, hops))
        return found

    from_start = {**hops_from(start), start: 0}
    for at in from_start:
        ahead = {**hops_from(at)}
        to_end = 0 if at == end else ahead.get(end)
        if to_end is not None and at in ahead and from_start[at] + ahead[at] + to_end <= most:
            return True
    return False


def _known_by(rel: RelationshipMapping, nodes: dict[str, NodeMapping], end: str) -> bool:
    """Whether ``rel`` reaches one node at most at its ``end`` (source or target) from a node at
    the other: it joins the registered key of that end's table."""
    column = rel.join_target_column if end == "target" else rel.join_source_column
    written = rel.target_expr if end == "target" else rel.source_expr
    if rel.via is not None or written is not None or rel.source_constant is not None:
        return False
    return nodes[getattr(rel, f"{end}_label")].pk_columns == [column]


def _one_row_a_pair(
    path: list[RelationshipMapping], nodes: dict[str, NodeMapping], every: bool, optional: bool
) -> bool:
    """Whether the joins along ``path`` answer the shortest paths between two labels it is the one
    route of: each path a row, and one path a pair unless ``every`` is asked for. A pair has one
    where each node between is known by its key from the start or from the end. An ``optional``
    match's joins keep a row for a node between that leads to no end, unless each has one."""
    if len({r.join for r in path}) < len(path):
        return False  # a route that takes one relationship again: a row may take one twice
    between = len(path) - 1
    ahead = itertools.takewhile(lambda r: _known_by(r, nodes, "target"), path)
    known = sum(1 for _ in ahead)
    if optional and known < between:
        return False
    if every:
        return True
    back = itertools.takewhile(lambda r: _known_by(r, nodes, "source"), reversed(path))
    return all(r.via is None for r in path) and known + sum(1 for _ in back) >= between


def _routes(rels: list[RelationshipMapping], start: str, end: str, least: int, most: int) -> int:
    """How many ways through ``rels`` lead from the label ``start`` to ``end`` in ``least`` to
    ``most`` hops, a relationship taken again among them: none, one, or two for more than one."""
    ways, found = {start: 1}, 0
    for hop in range(1, most + 1):
        longer: dict[str, int] = {}
        for r in rels:
            if r.source_label in ways:
                longer[r.target_label] = min(
                    2, longer.get(r.target_label, 0) + ways[r.source_label]
                )
        ways = longer
        found += ways.get(end, 0) if hop >= least else 0
        if found > 1 or not ways:
            break
    return min(found, 2)


def _select_candidate_paths(
    all_paths: list[list[RelationshipMapping]],
    is_all_paths: bool,
    is_undirected: bool,
) -> list[list[RelationshipMapping]]:
    """Choose which schema paths to emit as UNION branches."""
    if is_all_paths and not is_undirected:
        return all_paths
    min_hops = min(len(p) for p in all_paths)
    return [p for p in all_paths if len(p) == min_hops]


def _hop_on(rel: RelationshipMapping, src_ref: str, tgt_alias: str) -> Any:
    """The ON condition of a single FK/PK hop from ``src_ref`` to ``tgt_alias``."""
    composite = composite_key_on(rel, src_ref, tgt_alias)
    if composite is not None:
        return composite
    return exp.EQ(
        this=(
            exp.Literal.string(str(rel.source_constant))
            if rel.source_constant is not None
            else (
                fill_alias(rel.source_expr, src_ref)
                if rel.source_expr is not None
                else exp.Column(
                    this=exp.Identifier(this=rel.source_read, quoted=True),
                    table=exp.Identifier(this=src_ref),
                )
            )
        ),
        expression=(
            fill_alias(rel.target_expr, tgt_alias)
            if rel.target_expr is not None
            else exp.Column(
                this=exp.Identifier(this=rel.target_read, quoted=True),
                table=exp.Identifier(this=tgt_alias),
            )
        ),
    )


def _reversed(rel: RelationshipMapping) -> RelationshipMapping:
    """``rel`` walked from its target to its source: an undirected pattern's step the other way
    (#310). Its key columns, join expressions and junction foreign keys trade places; the constant
    its source is joined by is what its new target is joined by."""
    if rel.source_constant is not None:
        constant = exp.Literal.string(str(rel.source_constant))
        rel = dataclasses.replace(rel, source_constant=None, source_expr=constant)
    via = rel.via
    return dataclasses.replace(
        rel,
        source_label=rel.target_label,
        target_label=rel.source_label,
        join_source_column=rel.join_target_column,
        join_target_column=rel.join_source_column,
        source_published=rel.target_published,
        target_published=rel.source_published,
        source_expr=rel.target_expr,
        target_expr=rel.source_expr,
        via=None
        if via is None
        else dataclasses.replace(
            via,
            source_columns=via.target_columns,
            target_columns=via.source_columns,
            source_types=via.target_types,
            target_types=via.source_types,
        ),
    )


def _text(expr: Any) -> Any:
    return exp.cast(expr, "VARCHAR")


@dataclasses.dataclass(frozen=True)
class _WalkHops:
    """The relationships a walk's step may take, each one read of its relation."""

    rels: list[RelationshipMapping]
    #: The ids of those walked from target to source, and of those taken against their stored way.
    backward: frozenset[int]
    against_stored: frozenset[int]
    #: By the id of a read of several types: each stored value of its junction's type column, and
    #: the type it is.
    types: dict[int, dict[str, str]]

    def type_of(self, rel: RelationshipMapping) -> str | exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The type of the relationship a hop (reaching ``_nxt``) takes: ``rel``'s, or for a read
        of several types the one its junction's row names."""
        named = self.types.get(id(rel))
        if named is None:
            return rel.rel_type
        via = rel.via
        assert via is not None and via.type_column is not None
        return exp.Case(
            this=via_column("_nxt__via", via.read_as(via.type_column)),
            ifs=[
                exp.If(this=exp.Literal.string(value), true=exp.Literal.string(rel_type))
                for value, rel_type in named.items()
            ],
        )


def _one_hop_per_junction(
    rels: list[RelationshipMapping], backward: frozenset[int], against_stored: frozenset[int]
) -> _WalkHops:
    """``rels`` with the types that are rows of one junction, told apart by its type column,
    walked between the same two ends the same way, made one hop whose type column holds any of
    their values (``JunctionMapping.type_values``, as a one-hop ``[r:A|B]`` reads it): a walk over
    the ontology's ten link types reads the links once each way, not once per type, which took
    PostgreSQL over 1 GB to plan. Types whose rows carry different properties stay apart."""
    from provisa.gql.path_expr import _junction_key  # path_expr imports this module

    groups: list[tuple[tuple | None, list[RelationshipMapping]]] = []
    for rel in rels:
        shared, key = _junction_key(rel), None
        if shared is not None:
            assert rel.via is not None  # _junction_key: a typed junction's
            key = (
                shared,
                id(rel) in backward,
                id(rel) in against_stored,
                rel.via.identity_column,
                tuple(rel.via.attributes.items()),
            )
        group = next(
            (
                g
                for k, g in groups
                # A stored value named twice keeps its second hop apart, as it was.
                if key is not None
                and k == key
                and all(m.via.type_value != rel.via.type_value for m in g)  # type: ignore[union-attr]
            ),
            None,
        )
        if group is None:
            groups.append((key, [rel]))
        else:
            group.append(rel)
    merged: list[RelationshipMapping] = []
    back, against, types = set(backward), set(against_stored), {}
    for _, group in groups:
        first = group[0]
        if len(group) == 1:
            merged.append(first)
            continue
        named = {
            m.via.type_value: m.rel_type
            for m in group
            if m.via is not None and m.via.type_value is not None
        }
        assert first.via is not None
        one = dataclasses.replace(
            first, via=dataclasses.replace(first.via, type_values=tuple(named))
        )
        merged.append(one)
        types[id(one)] = named
        if id(first) in backward:
            back.add(id(one))
        if id(first) in against_stored:
            against.add(id(one))
    return _WalkHops(merged, frozenset(back), frozenset(against), types)


def _node_table(nm: NodeMapping, alias: str) -> Any:
    """``nm``'s table, read under ``alias``."""
    table = exp.Table(
        this=exp.Identifier(this=nm.sql_table_name, quoted=True),
        db=exp.Identifier(this=nm.schema_name, quoted=True),
        catalog=exp.Identifier(this=nm.catalog_name, quoted=True),
    )
    return exp.alias_(table, alias=alias)


def _reading(query: Any, names: set[str]) -> Any:
    """``query``, each of its branches giving the columns ``names`` alone."""
    if isinstance(query, exp.Union):
        return exp.Union(
            this=_reading(query.this, names),
            expression=_reading(query.expression, names),
            distinct=False,
        )
    narrowed = query.copy()
    narrowed.set("expressions", [s for s in query.selects if s.alias_or_name in names])
    return narrowed


def _edge_key(
    rel: RelationshipMapping,
    rel_type: str | exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    from_key: Any,
    to_key: Any,
    backward: bool,
    row: str = "_nxt__via",
) -> Any:
    """The edge a hop of ``rel`` walks, named the same whichever way it is walked: the labels it
    joins, its type and its two ends, in the relationship's own direction. One type may join
    several pairs of labels, and two labels' keys be equal. A hop walked backward (``backward``)
    names its ends the other way round, so walking an edge back is walking the same edge. A graph
    session's relationship has an id of its own, which names it, read of its row (``row``): two of
    one type between the same two nodes are two."""
    if rel.via is not None and rel.via.identity_column is not None:
        return _text(via_column(row, rel.via.identity_column))
    return _ends_key(rel, rel_type, from_key, to_key, backward)


def _ends_key(
    rel: RelationshipMapping,
    rel_type: str | exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    from_key: Any,
    to_key: Any,
    backward: bool,
) -> Any:
    """What :func:`_edge_key` names a relationship of no id of its own by."""
    ends = [(rel.source_label, from_key), (rel.target_label, to_key)]
    (from_label, first), (to_label, last) = ends[::-1] if backward else ends
    labels = f"{from_label}>{to_label}:"
    named = (
        [exp.Literal.string(f"{labels}{rel_type}:")]
        if isinstance(rel_type, str)
        else [exp.Literal.string(labels), rel_type, exp.Literal.string(":")]
    )
    return concat(*named, _text(first), exp.Literal.string(">"), _text(last))


def _bar(expr: Any) -> Any:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``|expr|``: one edge of a trail, delimited so one edge's name never matches inside another."""
    return concat(exp.Literal.string("|"), expr, exp.Literal.string("|"))


def _as_keys(key: Any) -> Any:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``key``, a node's key or its text, each column of it read as a walk reads a key."""
    for column in key.find_all(exp.Column):
        walk_checks.as_key(column)
    return key


def _untaken(trail: Any, edge: Any) -> Any:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """True when ``edge`` is not on ``trail`` (``|edge|edge|``): the visited-relationship check a
    recursive walk's step carries, so no path takes a relationship twice (REQ-348)."""
    return walk_checks.record(
        exp.EQ(
            this=exp.StrPosition(this=trail, substr=_bar(edge)), expression=exp.Literal.number(0)
        )
    )


def _once_at_itself(
    rel: RelationshipMapping,
    rel_type: str | exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    from_key: Any,
    to_key: Any,
    backward: bool,
) -> list[Any]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The condition a hop of ``rel`` back over a relationship of a type to itself carries, in a
    walk that takes it either way: that it is not the one the way forward takes between the same
    two rows, which it is where a node is related to itself. None for any other hop."""
    if not backward or rel.source_label != rel.target_label:
        return []
    ways = [_ends_key(rel, rel_type, from_key, to_key, back) for back in (False, True)]
    return [_untaken(_bar(ways[0]), ways[1])]


def _trail_col(name: str, table: str) -> exp.Column:
    return exp.Column(this=exp.Identifier(this=name, quoted=True), table=exp.Identifier(this=table))


def _trail_of(items: list[Any], trail: Trail) -> Any:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """A trail's first nodes or relationships, ``items`` in the walk's order."""
    return _json_list(items[::-1] if trail == "prepend" else items)


def _trail_with(before: Any, item: Any, trail: Trail) -> Any:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The trail ``before`` with the hop's ``item`` taken: after it, or before it (``prepend``)."""
    # Typed as the walk's first step types it: Trino's JSON_OBJECT is text, a list of it no JSON list.
    one = _json_list([item])
    if trail == "prepend":
        return exp.ArrayConcat(null_propagation=False, this=one, expressions=[before])
    return exp.ArrayConcat(null_propagation=False, this=before, expressions=[one])


def _hop_objects(
    rel: RelationshipMapping,
    rel_type: str | exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    from_alias: str,
    from_nm: NodeMapping,
    to_nm: NodeMapping,
    backward: bool,
    with_id: bool,
) -> tuple[Any, Any]:
    """The node a hop reaches (``_nxt``) and the relationship it takes, each its JSON object as a
    flat path's are: the relationship as stored, the hop taking it ``backward`` or not
    (``with_id``: select_builder.path_edge_json)."""
    from provisa.gql.select_builder import node_json, path_edge_json

    via = None if rel.via is None else ("_nxt__via", rel.via)
    edge = path_edge_json(rel_type, from_alias, from_nm, "_nxt", to_nm, backward, via, with_id)
    return node_json("_nxt", to_nm), edge


def _apply_hop(
    select: Any,
    rel: RelationshipMapping,
    src_ref: str,
    tgt_nm: NodeMapping,
    tgt_alias: str,
    tgt_table: Any,
) -> Any:
    """Join one relationship hop onto a recursive-CTE branch.

    REQ-1586: a junction-backed edge joins the junction table first and the target second, with the
    discriminator on the junction hop, so a variable-length pattern counts one hop per edge rather
    than one per half-edge. Both CTE branches walk source to target, so the hop is never backwards.
    """
    if rel.via is not None:
        for d in _make_junction_joins(
            rel, False, tgt_nm, tgt_alias, src_ref, "INNER", f"{tgt_alias}__via"
        ):
            select = select.join(d["table"], on=d["on"], join_type=d["join_type"])
        return select
    return select.join(tgt_table, on=_hop_on(rel, src_ref, tgt_alias), join_type="INNER")


class PathFunctionsMixin:  # REQ-345, REQ-348, REQ-349, REQ-350, REQ-351
    """Mixin for _Translator: translates shortestPath and allShortestPaths."""

    if TYPE_CHECKING:

        def _choose(self, candidates: list) -> Any: ...

        def _chose_optional(self, matched: exp.Expression) -> None: ...

    # Injected by _Translator.__init__
    _lm: CypherLabelMap
    _var_table: dict
    _recursive_ctes: list  # list[(cte_name, exp.Expression)]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    _one_shape: bool
    _walk_rows: set[str]
    _walk_hops: dict  # path_var → the walk's column of its hops
    _path_vars: dict  # path_var → (src_var, tgt_var, is_recursive)
    _varlen_rel_vars: dict[str, str]
    _cut_checks: list  # list[exp.Expression]: true when a walk was cut at the depth limit

    def _translate_path_function(
        self, clause: MatchClause, joined: set[str] | None = None
    ) -> tuple[exp.Expression, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Entry point: route to flat-JOIN or recursive-CTE path. ``joined``: the variables the
        statement holds before this pattern (those the var table holds now, when None)."""
        from provisa.gql.translator_types import (
            CypherTranslateError,
        )  # avoid circular at module level

        pf: PathFunction = clause.pattern  # type: ignore[assignment]
        src_node, tgt_node, rel = _extract_path_nodes(pf, CypherTranslateError)
        # (a)<-[...]-(b) is walked from b: its path is read back to a (Neo4j's pattern order).
        against_walk = rel is not None and rel.direction == "left"
        held = set(self._var_table) if joined is None else joined
        carried = self._walks_carried_list(rel)  # type: ignore[attr-defined]
        if not src_node.labels or not tgt_node.labels or carried:
            walk = self._lm.session_walk
            # REQ-347, REQ-348: a variable an earlier clause bound to a table keeps that table's
            # label, written bare or not.
            src_bound, tgt_bound = self._as_bound(src_node, held), self._as_bound(tgt_node, held)
            on_model = any(self._on_model(n) for n in (src_bound, tgt_bound))
            if walk is not None and not (on_model and self._walks_model_hops(walk, rel)):  # type: ignore[attr-defined]
                # A graph session walks its one relationships relation from any end (path_walk).
                return self._translate_session_walk(  # type: ignore[attr-defined]
                    clause, pf, src_node, tgt_node, rel, walk, held, CypherTranslateError
                )
            if carried:
                # REQ-348: a carried list of relationships is followed by the relationships' own
                # ids, which a graph session's walk takes; a model walk's hop has none.
                raise CypherTranslateError(
                    "A variable-length relationship bound to a list of relationships is walked "
                    "over a graph session's relationships; on the model graph, match the "
                    "relationships' ends instead"
                )
            # A walk from an end the model places takes the model's relationships (REQ-348).
            src_node, tgt_node = src_bound, tgt_bound
            if src_node.variable and src_node.variable == tgt_node.variable:
                # (a:A)-[*]->(a): one node, its labels written once.
                labels = src_node.labels or tgt_node.labels
                src_node = dataclasses.replace(src_node, labels=labels)
                tgt_node = dataclasses.replace(tgt_node, labels=labels)
        if not src_node.labels and not tgt_node.labels:
            # REQ-348: a path search starts from a bound or labelled end; both free is refused,
            # unless the walk's relationship types place both ends on one label (_placed_by_types).
            placed = self._placed_by_types(rel)
            if placed is None:
                raise CypherTranslateError(UNLABELLED_ENDS)
            src_node = dataclasses.replace(src_node, labels=[placed])
            if src_node.variable:
                # A row of that label's table, not of a union of every label's.
                for of_union in (self._var_table, self._domain_nodes, self._union_columns):  # type: ignore[attr-defined]
                    of_union.pop(src_node.variable, None)
        # The walk starts from the end the statement holds, or else from a labelled one: an end
        # held already is joined where it is read, and the other is whatever the walk reaches.
        src_held = bool(src_node.variable and src_node.variable in held)
        tgt_held = bool(tgt_node.variable and tgt_node.variable in held)
        # Unless the statement narrows the other one more: the walk then starts there, and is
        # joined to the end held.
        to_held = (
            pf.func_name.lower() == "allpaths"
            and tgt_held
            and not (src_held or clause.optional or self._call_of is not None)  # type: ignore[attr-defined]
            and self._starts_narrower(src_node, tgt_node, held)
        )
        from_tgt = not src_node.labels or (tgt_held and not src_held and not to_held)

        def of_free_end(from_tgt: bool) -> tuple[exp.Expression, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            return self._translate_free_end_walk(
                clause,
                pf,
                src_node,
                tgt_node,
                rel,
                held,
                from_tgt=from_tgt,
                against_walk=against_walk,
            )

        if from_tgt or not tgt_node.labels:
            return of_free_end(from_tgt)
        is_all_paths = pf.func_name.lower() == "allpaths"
        same_node = tgt_node.variable and tgt_node.variable == src_node.variable
        if is_all_paths and (tgt_held or same_node) and not to_held:
            return self._to_held_end(clause, pf, tgt_node, held)
        src_type, tgt_type, src_nm, tgt_nm = self._resolve_path_node_types(
            src_node, tgt_node, held, CypherTranslateError
        )
        _refuse_parameterized_end(src_nm, CypherTranslateError)
        _refuse_parameterized_end(tgt_nm, CypherTranslateError)
        src_var = src_node.variable
        tgt_var = tgt_node.variable
        _register_path_vars(self._var_table, src_var, tgt_var, src_nm, tgt_nm)

        rel_types, variable_length, is_undirected, max_hops, min_hops, by_limit = (
            _extract_rel_attrs(rel)
        )
        every_hop = self._every_hop_values(rel, CypherTranslateError)
        # REQ-2176: a graph session's label starts and ends the walk as the types its nodes are of.
        src_types, tgt_types = self._lm.types_of(src_type), self._lm.types_of(tgt_type)
        allowed_rels = _hops_of(
            _filter_allowed_rels(self._lm, rel_types, frozenset((*src_types, *tgt_types))),
            every_hop,
        )
        allowed_rels = (
            _one_per_join(allowed_rels)
            if is_undirected
            else _rels_between(allowed_rels, src_types, tgt_types)
        )
        in_parts = src_type in self._lm.read_as or tgt_type in self._lm.read_as
        # Written out hop by hop, a walk needs its start's registered key, and DuckDB fails on it
        # inside a CALL's body: there it is joined flat where that writes every path.
        hops_unread = self._call_of is not None or not known_by_its_key(src_nm)  # type: ignore[attr-defined]
        written_flat = (
            None
            if in_parts or not (variable_length and is_all_paths and hops_unread)
            else self._flat_length(
                (src_type, tgt_type),
                rel_types,
                allowed_rels,
                every_hop,
                is_undirected,
                (min_hops, max_hops),
                by_limit,
            )
        )
        needs_recursive = in_parts or _needs_recursive_cte(
            variable_length,
            is_undirected,
            src_type,
            tgt_type,
            allowed_rels,
            is_all_paths and written_flat is None,
            max_hops,
        )
        if written_flat is not None and not needs_recursive:
            longest, goes_on = written_flat
            if goes_on:
                self._cut_checks.append(exp.true())
            max_hops, by_limit = longest, False

        between = not needs_recursive and self._searched_between(
            clause,
            pf,
            (src_type, tgt_type),
            rel_types,
            allowed_rels,
            every_hop,
            is_undirected,
            (min_hops, max_hops),
            tgt_held,
        )
        walked = needs_recursive or between
        if clause.variable and (walked or (src_var and tgt_var)):
            self._path_vars[clause.variable] = (src_var, tgt_var, walked)

        # #310: an undirected walk takes each relationship either way, a link from a constant
        # (HAS_TABLE's) too where the pattern names it: back from the one row to every row it joins.
        backward: list[RelationshipMapping] = []
        either_way = allowed_rels
        if walked and is_undirected:
            backward = [_reversed(r) for r in allowed_rels]
            either_way = [*allowed_rels, *backward]
            allowed_rels = _within_reach(
                either_way, src_types, max_hops + 1 if by_limit else max_hops
            )

        end_alone = known_by_its_key(tgt_nm) and not (src_held or known_by_its_key(src_nm))
        if to_held and not needs_recursive:
            return of_free_end(from_tgt=True)
        if needs_recursive and is_all_paths and (end_alone or to_held) and not in_parts:
            # A start whose table registers no primary key is the row the walk reaches, not one
            # read again (written_walk): the walk starts from its other end, each relationship
            # taken backward. An end the statement holds is the row it reads too, whichever end
            # the walk is taken from.
            forward = _FromEnd(
                allowed_rels, frozenset(id(r) for r in backward), frozenset(id(r) for r in backward)
            )
            taken = either_way
            if not is_undirected:
                taken = [_reversed(r) for r in allowed_rels]
            stored = backward if is_undirected else taken
            taken = _within_reach(taken, tgt_types, max_hops + 1 if by_limit else max_hops)
            if to_held and not any(r.target_label == src_type for r in taken):
                return of_free_end(from_tgt=True)
            if not any(r.target_label == src_type for r in taken):
                if clause.variable and src_var and tgt_var:
                    self._path_vars[clause.variable] = (src_var, tgt_var, False)
                return self._no_path(
                    clause, src_var, tgt_var, src_nm, tgt_nm, against_walk=against_walk
                )
            return self._translate_path_function_recursive(
                clause,
                tgt_var,
                src_var,
                tgt_nm,
                src_nm,
                tgt_type,
                src_type,
                taken,
                max_hops,
                min_hops,
                by_limit,
                is_all=True,
                suppress_hops_order=True,
                backward=frozenset(id(r) for r in backward),
                against_walk=not against_walk,
                against_stored=frozenset(id(r) for r in stored),
                from_end=forward if to_held else None,
            )

        if between or (needs_recursive and not (in_parts or by_limit)):
            from provisa.gql.shortest_by_length import shortest_by_length

            by_length = shortest_by_length(
                self,
                clause,
                pf.func_name,
                rel,
                ((src_var, src_nm), (tgt_var, tgt_nm)),
                allowed_rels,
                frozenset(id(r) for r in backward),
                (min_hops, max_hops),
                against_walk,
                tgt_held,
                between=between,
                by_limit=by_limit,
            )
            if by_length is not None:
                return by_length
            assert not between, "a search between two labels has a route or is refused"

        if needs_recursive:
            # A walk goes the same ways from either of its ends: from the one the statement
            # narrows more, it meets fewer rows that the other end's join then drops (REQ-603).
            from_end = None
            if is_all_paths and not (in_parts or clause.optional):
                from_end = self._from_narrower_end(
                    (src_var, src_nm),
                    (tgt_var, tgt_nm),
                    allowed_rels if not is_undirected else either_way,
                    frozenset(id(r) for r in backward),
                    min_hops == 0,
                    max_hops,
                    by_limit,
                )
            return self._translate_path_recursive_branch(
                clause,
                pf,
                src_var,
                tgt_var,
                src_nm,
                tgt_nm,
                src_type,
                tgt_type,
                allowed_rels,
                max_hops,
                min_hops,
                by_limit,
                is_all_paths,
                CypherTranslateError,
                backward=frozenset(id(r) for r in backward),
                against_walk=against_walk,
                keeps_walk=tgt_held or in_parts,
                from_end=from_end,
            )

        return self._translate_path_flat_branch(
            clause,
            src_var,
            tgt_var,
            src_nm,
            tgt_nm,
            src_type,
            tgt_type,
            rel_types,
            max_hops,
            min_hops,
            by_limit,
            is_undirected,
            is_all_paths,
            CypherTranslateError,
            every_hop,
            against_walk=against_walk,
        )

    def _flat_length(
        self,
        types: tuple[str, str],
        rel_types: list[str] | None,
        rels: list[RelationshipMapping],
        every_hop: dict[str, Any],
        either_way: bool,
        hops: tuple[int, int],
        by_limit: bool,
    ) -> tuple[int, bool] | None:
        """The hops of the longest path between two labels (``types``) where the schema's own
        paths, joined flat (_translate_path_flat_branch), are every path the data can hold within
        ``hops``, and whether the depth limit cuts longer ones there (``by_limit``, REQ-2135);
        None where a walk may take another, or takes none."""
        if types[0] == types[1] or (either_way and any(r.constant_source for r in rels)):
            return None
        taken = [*rels, *(_reversed(r) for r in rels)] if either_way else rels
        ways = ways_between(self._lm, taken, *types, *hops, by_limit=by_limit)
        if not ways:
            return None
        longest = max(len(way) for way in ways)
        found = _paths_of(
            self._lm.find_paths(*types, rel_types, longest, bidirectional=either_way), every_hop
        )
        paths = [p for p in found if len(p) >= hops[0]]
        if not paths:
            return None
        joined = {
            tuple(r.join for r in p) for p in _select_candidate_paths(paths, True, either_way)
        }
        same = joined == {tuple(r.join for r in way) for way in ways} and len(joined) == len(ways)
        if not same or any(len(set(way)) != len(way) for way in joined):
            return None
        return longest, by_limit and _goes_past(self._lm, taken, types[0], {types[1]}, hops[1])

    def _to_held_end(
        self, clause: MatchClause, pf: PathFunction, end: NodePattern, held: set[str]
    ) -> tuple[exp.Expression, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """A walk to ``end``, a node the statement reads already (``MATCH (a:A), (b:B) MATCH
        (a)-[*]->(b)``) or the walk's own start (``(a)-[*]->(a)``): the walk reads its end under a
        name of its own, the same node by its key, as one to a node a WITH carries does
        (translator._step_anew)."""
        from provisa.gql.translator_union import key_names

        name = end.variable
        assert name is not None
        again = f"__at_{name}"
        while again in self._var_table:
            again = f"{again}_"
        self._again_of[again] = name  # type: ignore[attr-defined]
        nodes = list(pf.pattern.nodes)
        # The end is the pattern's last node, or its first where the arrow points at that one.
        at = 0 if pf.pattern.rels[0].direction == "left" else len(nodes) - 1
        nodes[at] = dataclasses.replace(end, variable=again)
        walked = dataclasses.replace(pf, pattern=dataclasses.replace(pf.pattern, nodes=nodes))
        source, joins = self._translate_path_function(
            dataclasses.replace(clause, pattern=walked), held
        )
        alias, nm = self._var_table[name]
        read_as, read = self._var_table[again]
        same = [
            exp.EQ(
                this=walk_checks.as_key(_trail_col(column, read_as)),
                expression=walk_checks.as_key(_trail_col(own, alias)),
            )
            for column, own in zip(key_names(read), key_names(nm), strict=True)
        ]
        ends = [join for join in joins if join["table"].alias == again]
        for join in ends:
            join["on"] = exp.and_(join["on"], *same)
        if not ends and not clause.optional:
            # A walk of no hop ends where it starts (_zero_hop_path): no row of its own ties it.
            self._held_end_conditions.extend(same)  # type: ignore[attr-defined]
        elif not ends and clause.variable is not None:
            self._optional_paths[clause.variable] = same  # type: ignore[attr-defined]
        return source, joins

    def _searched_between(
        self,
        clause: MatchClause,
        pf: PathFunction,
        types: tuple[str, str],
        rel_types: list[str] | None,
        rels: list[RelationshipMapping],
        every_hop: dict[str, Any],
        either_way: bool,
        hops: tuple[int, int],
        end_held: bool,
    ) -> bool:
        """Whether a shortest path between two labels (``types``) is searched for in the data
        (shortest_by_length): where the model has more than one route from the one to the other
        within ``hops``, whose lengths differ from pair to pair, or the joins along its one route
        are not a row a path (_one_row_a_pair). Else those joins are the answer."""
        function = pf.func_name.lower()
        ends = clause.pattern.pattern.nodes  # type: ignore[union-attr]
        one_node = ends[0].variable is not None and ends[0].variable == ends[-1].variable
        if function == "allpaths" or types[0] == types[1] or one_node:
            return False
        taken = [*rels, *(_reversed(r) for r in rels)]
        routes = _routes(taken if either_way else rels, *types, *hops)
        if routes == 0:
            return False
        if routes > 1 or end_held:
            return True
        longest = min(hops[1], len(rels))
        found = self._lm.find_paths(*types, rel_types, longest, bidirectional=either_way)
        paths = [p for p in _paths_of(found, every_hop) if len(p) >= hops[0]]
        every = function == "allshortestpaths"
        return len(paths) != 1 or not _one_row_a_pair(
            paths[0], self._lm.nodes, every, clause.optional
        )

    def _seed_filter(self, start: str | None) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The required WHERE's conditions on ``start`` alone (a walk's start), over ``_seed``: each
        top-level conjunct comparing ``start``'s properties with literals and parameters
        (``(t {id: 112})``, ``WHERE t.id IN $ids``), lowered as the statement's WHERE lowers it.
        The statement keeps no row whose start fails one, so a walk from such a row is never read:
        the walk starts only from the rows kept, not from every row of the start's table. None when
        there is none.

        A node the walk reads again under a name of its own (``_again_of``) is the one the
        statement holds: what holds of that one, here or where a WITH carried it from
        (``_narrowed``), holds of it."""
        if start is None:
            return None
        kept = [
            lowered
            for conjunct in self._conditions_on(start)
            for lowered in [self._lower_expr(conjunct)]  # type: ignore[attr-defined]
            if _reads_alias_alone(lowered, start)
        ]
        if not kept:
            return None
        on_seed = exp.and_(*kept).transform(
            lambda node: (
                exp.Column(this=node.this.copy(), table=exp.Identifier(this="_seed"))
                if isinstance(node, exp.Column)
                else node
            )
        )
        return on_seed

    def _conditions_on(self, var: str) -> list[CypherExpr]:
        """The conditions the statement keeps rows by on the node ``var`` alone, as _seed_filter
        reads them, each written on ``var``."""
        where: WhereClause | None = self._stage_where  # type: ignore[attr-defined]
        here = [] if where is None else _conjuncts(where.expression)
        on: list[CypherExpr] = []
        name: str | None = var
        while name is not None:
            for conjunct in (*here, *self._narrowed.get(name, ())):  # type: ignore[attr-defined]
                if _on_start_alone(conjunct, name):
                    conjunct = _written_on(var, name, conjunct)
                    if conjunct not in on:
                        on.append(conjunct)
            name = self._again_of.get(name)  # type: ignore[attr-defined]
        return on

    def _every_hop_values(self, rel: RelPattern | None, error: type) -> dict[str, Any]:
        """Each key of ``rel``'s inline property map (``-[:T* {k: v}]->``, RelPattern.every_hop)
        and, as SQL, the value every relationship the walk takes holds under it (REQ-348). The walk
        is read before any row of the statement, so a value is one that reads no variable: a
        literal or a parameter."""
        values: dict[str, Any] = {}
        for key, value in (rel.every_hop if rel is not None else {}).items():
            if any(isinstance(node, Variable) for node in expr_nodes(value)):
                raise error(
                    f"The value of {key} in a variable-length relationship's property map reads "
                    "a variable; each hop is matched before any row holds it. Give a literal or "
                    "a parameter, or state the condition in WHERE"
                )
            values[key] = self._lower_expr(value)  # type: ignore[attr-defined]
        return values

    def _placed_by_types(self, rel: RelPattern | None) -> str | None:
        """The one label a model walk's relationship types reach, which places both its free ends
        (``(t)-[:KIND_OF|PART_OF*]-(n)`` walks only Terms, as Neo4j's would); None when the walk
        names no type, runs in a graph session (whose own relationships may reach other nodes),
        or its types reach several labels."""
        if rel is None or not rel.types or self._lm.session_walk is not None:
            return None
        labels = {
            label
            for r in _filter_allowed_rels(self._lm, list(rel.types))
            for label in (r.source_label, r.target_label)
        }
        if len(labels) != 1:
            return None
        (label,) = labels
        return label if label in self._lm.nodes else None

    def _on_model(self, node: NodePattern) -> bool:
        """Whether ``node``'s labels place it on the model graph: a table's, or a domain's."""
        known = (*self._lm.nodes, *self._lm.domains, *self._lm.nodes_by_table)
        return any(self._lm.canonical_label(label) in known for label in node.labels)

    def _as_bound(self, node: NodePattern, held: set[str]) -> NodePattern:
        """``node`` labelled with the table an earlier clause bound its variable to (REQ-347: a
        bound variable keeps its labels); ``node`` itself when it is labelled or not so bound."""
        if node.labels or not node.variable or node.variable not in held:
            return node
        nm = (self._var_table.get(node.variable) or (None, None))[1]
        if nm is not None and nm.table_name in self._lm.parts:
            # A session's label's part (_hold_part): the label the statement matched it by.
            key = self._lm.parts[nm.table_name][0].label
        else:
            key = None if nm is None else label_of(self._lm.nodes, nm)
        return node if key is None else dataclasses.replace(node, labels=[key])

    def _translate_free_end_walk(
        self,
        clause: MatchClause,
        pf: PathFunction,
        src_node: NodePattern,
        tgt_node: NodePattern,
        rel: RelPattern | None,
        held: set[str],
        *,
        from_tgt: bool,
        against_walk: bool = False,
    ) -> tuple[exp.Expression, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """REQ-348 (ONE END BOUND OR BINDABLE): a path search from one placed end (labelled, or
        bound to a table) to an end that is free, or that only the statement or its labels place.
        The walk starts from the placed end and takes, hop by hop, only the relationships leaving
        the tables it has reached; the far end is whichever node it reaches within the bound, of
        any of those tables its labels admit. ``from_tgt``: the walk starts from the pattern's
        target, each relationship taken backward. ``against_walk``: the pattern's first node is
        ``tgt_node`` (_in_pattern_order)."""
        from provisa.gql.translator_types import CypherTranslateError
        from provisa.gql.translator_union import union_labels

        rel_types, _, is_undirected, max_hops, min_hops, by_limit = _extract_rel_attrs(rel)
        reverse = from_tgt
        anchor, far = (tgt_node, src_node) if reverse else (src_node, tgt_node)
        anchor_type, _ = self._resolve_node_type(anchor.labels)  # type: ignore[attr-defined]
        if anchor_type is None:
            raise CypherTranslateError(
                "shortestPath/allShortestPaths require type-labeled (not domain-only) nodes"
            )
        anchor_type, anchor_nm = self._walked_as(anchor, anchor_type, held)
        _refuse_parameterized_end(anchor_nm, CypherTranslateError)
        _register_path_vars(self._var_table, anchor.variable, None, anchor_nm, anchor_nm)

        every_hop = self._every_hop_values(rel, CypherTranslateError)
        anchor_types = self._lm.types_of(anchor_type)
        named = set(anchor_types)
        far_part: str | None = None  # a session's label naming the far end (REQ-2176)
        if far.labels:
            named_type, named_domain = self._resolve_node_type(far.labels)  # type: ignore[attr-defined]
            named |= (
                set(self._lm.types_of(named_type))
                if named_type
                else set(union_labels(self._lm, named_domain or ""))
            )
            far_part = named_type if named_type in self._lm.read_as else None
        rels = _hops_of(_filter_allowed_rels(self._lm, rel_types, frozenset(named)), every_hop)
        backward: list[RelationshipMapping] = []
        if is_undirected:
            rels = _one_per_join(rels)
            backward = [_reversed(r) for r in rels]
            rels = [*rels, *backward]
        elif reverse:
            rels = [_reversed(r) for r in rels]
        rels = _within_reach(rels, anchor_types, max_hops + 1 if by_limit else max_hops)

        reached = [r.target_label for r in rels] + (anchor_types if min_hops == 0 else [])
        labels = [k for k in dict.fromkeys(reached) if k in self._lm.nodes]
        if far.labels:
            far_type, far_domain = self._resolve_node_type(far.labels)  # type: ignore[attr-defined]
            if far_type:
                _refuse_parameterized_end(self._lm.nodes[far_type], CypherTranslateError)
            admitted = {far_type} if far_type else set(union_labels(self._lm, far_domain or ""))
            labels = [k for k in labels if k in admitted]
        # An anonymous end its labels place is read all the same, to keep only those nodes.
        far_var = far.variable or ("_path_far" if far.labels else None)
        domain = f"__reach_{far_var or 'anon'}__"
        self._lm = self._lm.with_domain(domain, labels)
        bound = bool(far_var and far_var in held)
        far_nm = None if far_part is None or bound else self._lm.nodes[far_part]
        if far_var and far_nm is not None:
            self._var_table[far_var] = (far_var, far_nm)
        elif far_var and not bound:
            self._domain_nodes[far_var] = domain  # type: ignore[attr-defined]
            self._var_table[far_var] = (far_var, None)
        free_end = _FreeEnd(
            var=far_var,
            domain=domain,
            types=tuple((self._lm.nodes[k].type_name, self._lm.nodes[k].label) for k in labels),
            bound=bound,
        )
        if clause.variable:
            self._path_vars[clause.variable] = (src_node.variable, tgt_node.variable, True)
        is_all_paths = pf.func_name.lower() == "allpaths"
        result = self._translate_path_function_recursive(
            clause,
            anchor.variable,
            None if far_nm is None else far_var,
            anchor_nm,
            anchor_nm if far_nm is None else far_nm,
            anchor_type,
            "" if far_part is None else far_part,
            rels,
            max_hops,
            min_hops,
            by_limit,
            is_all=pf.func_name.lower() in ("allshortestpaths", "allpaths"),
            suppress_hops_order=is_all_paths,
            backward=frozenset(id(r) for r in backward),
            free_end=free_end if far_nm is None else None,
            # The walk's trail starts at its anchor: read back where the pattern starts at the
            # other end.
            against_walk=reverse != against_walk,
            against_stored=frozenset(
                id(r) for r in (rels if reverse and not is_undirected else backward)
            ),
        )
        if clause.variable and far_var:
            from provisa.gql.select_builder import node_identity

            anchor_at = (anchor.variable or anchor_nm.table_name, anchor_nm)
            anchor_id = as_told(node_identity(*anchor_at), anchor_at)
            far_id = (
                _free_id(far_var)
                if far_nm is None
                else as_told(node_identity(far_var, far_nm), (far_var, far_nm))
            )
            ends = (far_id, anchor_id) if reverse else (anchor_id, far_id)
            self._walk_paths[clause.variable] = ends  # type: ignore[attr-defined]
        return result

    @staticmethod
    def _reached_identity(free_end: _FreeEnd, walk: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The identity (``label|key``) of the node the walk's row reached: its traversal type
        read as its label, then its key text. ``walk``: the alias the walk is joined under. A walk
        no relationship can take reaches no label: its identity is NULL, matching no node (REQ-603,
        a walk that reaches nothing has no path), never a CASE with no branch, which is no SQL."""
        if not free_end.types:
            return exp.Cast(this=exp.Null(), to=exp.DataType.build("VARCHAR"))
        label = exp.Case(
            this=exp.Column(this=exp.Identifier(this="cur_type"), table=exp.Identifier(this=walk)),
            ifs=[
                exp.If(this=exp.Literal.string(t), true=exp.Literal.string(label))
                for t, label in free_end.types
            ],
        )
        return exp.DPipe(
            safe=True,
            this=exp.DPipe(safe=True, this=label, expression=exp.Literal.string("|")),
            expression=exp.Column(
                this=exp.Identifier(this="cur_id"), table=exp.Identifier(this=walk)
            ),
        )

    def _back_at_start(self, start: str, walk: str, textual: bool) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Whether the walk's row reached the node it started from, one of the type or the
        session's label ``start``: whether one row of its table is both. Said as that row's key,
        which the relationship guard reads as the row itself, where the two ends compared with
        one another are two rows of a table matched by no relationship."""

        def of_walk(name: str) -> exp.Column:
            return exp.Column(this=exp.Identifier(this=name), table=exp.Identifier(this=walk))

        if start in self._lm.read_as:
            # The start is told by its graph identity: compared as the node reached is.
            return self._reached_part(start, "_start", walk).transform(
                lambda n: (
                    of_walk("src_id") if isinstance(n, exp.Column) and n.table == "_start" else n
                )
            )
        nm = self._lm.nodes[start]
        table = exp.Table(
            this=exp.Identifier(this=nm.sql_table_name, quoted=True),
            db=exp.Identifier(this=nm.schema_name, quoted=True),
            catalog=exp.Identifier(this=nm.catalog_name, quoted=True),
        )
        key = self._path_key(nm, "_same", textual)
        return exp.Exists(
            this=exp.select(exp.Literal.number(1))
            .from_(exp.alias_(table, "_same", table=True))
            .where(
                exp.EQ(this=key, expression=of_walk("src_id")),
                exp.EQ(this=key.copy(), expression=of_walk("cur_id")),
                exp.EQ(this=of_walk("cur_type"), expression=exp.Literal.string(start)),
            )
        )

    def _reached_part(self, label: str, alias: str, walk: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """That ``alias``, a node of the session's ``label``, is the node the walk's row reached
        (REQ-2176): its graph identity is the reached node's, a model node's ``label|key`` and a
        created one's own id."""

        def of_walk(name: str) -> exp.Column:
            return exp.Column(this=exp.Identifier(this=name), table=exp.Identifier(this=walk))

        model: dict[str, str] = {}
        created: list[str] = []
        for nm in self._lm.read_as[label]:
            part, _ = self._lm.parts[nm.table_name]
            if part.model:
                model[nm.type_name] = nm.label
            if part.created:
                created.append(nm.type_name)
        ways: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if model:
            # NULL for a type no model node of the label is of, matching no node.
            prefix = exp.Case(
                this=of_walk("cur_type"),
                ifs=[
                    exp.If(this=exp.Literal.string(t), true=exp.Literal.string(f"{name}|"))
                    for t, name in model.items()
                ],
            )
            key = exp.DPipe(safe=True, this=prefix, expression=of_walk("cur_id"))
            ways.append(exp.EQ(this=_graph_id(alias), expression=key))
        if created:
            of_type = exp.In(
                this=of_walk("cur_type"), expressions=[exp.Literal.string(t) for t in created]
            )
            same = exp.EQ(this=_graph_id(alias), expression=of_walk("cur_id"))
            ways.append(exp.And(this=of_type, expression=same))
        return ways[0] if len(ways) == 1 else exp.paren(exp.or_(*ways))

    def _translate_path_recursive_branch(
        self,
        clause: MatchClause,
        pf: PathFunction,
        src_var: str | None,
        tgt_var: str | None,
        src_nm: NodeMapping,
        tgt_nm: NodeMapping,
        src_type: str,
        tgt_type: str,
        allowed_rels: list[RelationshipMapping],
        max_hops: int,
        min_hops: int,
        by_limit: bool,
        is_all_paths: bool,
        CypherTranslateError: type,
        *,
        backward: frozenset[int] = frozenset(),
        against_walk: bool = False,
        keeps_walk: bool = False,
        from_end: _FromEnd | None = None,
    ) -> tuple[exp.Expression, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Dispatch to recursive CTE translation after validating base rels exist. ``backward``:
        the ids of the relationships an undirected walk takes from target to source (#310). A
        walk no relationship leaves the start of takes no hop: it reads no rows (REQ-347).
        ``against_walk``: the walk starts at the pattern's last node (_in_pattern_order).

        REQ-603 (amended 2026-12-07, A WALK THAT REACHES NOTHING ANSWERS): a walk no relationship
        leaves the start of is answered without one. Its paths are the zero-hop ones alone: each
        start node its own path, where the range includes zero and the ends share a label; else
        it has none (_no_path). A far end an earlier clause holds is joined where the walk's own
        rows are read, and a session label's nodes start or end it as several types: such a walk
        keeps its recursive form (``keeps_walk``). ``from_end``: the walk taken from its other end
        (_from_narrower_end)."""
        leaves = keeps_walk or any(
            r.source_label == src_nm.type_name
            and r.source_label in self._lm.nodes
            and r.target_label in self._lm.nodes
            for r in allowed_rels
        )
        if not leaves:
            if clause.variable and src_var and tgt_var:
                self._path_vars[clause.variable] = (src_var, tgt_var, False)
            if min_hops == 0 and src_type == tgt_type:
                return self._zero_hop_path(clause, src_var, tgt_var, src_nm)
            return self._no_path(
                clause, src_var, tgt_var, src_nm, tgt_nm, against_walk=against_walk
            )
        return self._translate_path_function_recursive(
            clause,
            src_var,
            tgt_var,
            src_nm,
            tgt_nm,
            src_type,
            tgt_type,
            allowed_rels,
            max_hops,
            min_hops,
            by_limit,
            is_all=pf.func_name.lower() in ("allshortestpaths", "allpaths"),
            suppress_hops_order=is_all_paths,
            backward=backward,
            against_walk=against_walk,
            from_end=from_end,
        )

    def _starts_narrower(self, start: NodePattern, end: NodePattern, held: set[str]) -> bool:
        """Whether the statement narrows ``start``, which it does not hold yet, more than ``end``,
        which it does (_narrowed_to), each a node of one type told by its registered key."""
        if not (start.labels and end.labels and start.variable):
            return False
        types = [self._resolve_node_type(n.labels)[0] for n in (start, end)]  # type: ignore[attr-defined]
        if any(t is None or t in self._lm.read_as for t in types):
            return False
        end_nm = self._var_table[end.variable][1]
        nm = self._lm.nodes[types[0]]
        if end_nm is None or end_nm.table_name in self._lm.parts:
            return False
        if not (known_by_its_key(nm) and known_by_its_key(end_nm)):
            return False
        # Its conditions are read as its table's columns, which it is not in scope as yet.
        placed = self._var_table.get(start.variable)
        self._var_table[start.variable] = (start.variable, nm)
        try:
            kept = _narrowed_to(self._seed_filter(start.variable), nm)
        finally:
            if placed is None:
                del self._var_table[start.variable]
            else:
                self._var_table[start.variable] = placed
        return kept > _narrowed_to(self._seed_filter(end.variable), end_nm)

    def _from_narrower_end(
        self,
        start: tuple[str | None, NodeMapping],
        end: tuple[str | None, NodeMapping],
        rels: list[RelationshipMapping],
        backward: frozenset[int],
        of_no_hop: bool,
        max_hops: int,
        by_limit: bool,
    ) -> _FromEnd | None:
        """The walk from ``start`` to ``end`` over ``rels`` as taken from its end, where the
        statement narrows that one more (_narrowed_to); None where it starts at ``start``.

        A walk bounded by the depth limit alone fails where it goes on past it (REQ-2135). It is
        taken from its end where that fails no statement it would answer from its start: where the
        schema ends it within the limit, or where every node is of one type and ``start`` is any of
        them, so that a walk that goes on from the end is one that goes on from a start."""
        (src_var, src_nm), (tgt_var, tgt_nm) = start, end
        if not (known_by_its_key(src_nm) and known_by_its_key(tgt_nm)):
            return None  # an end read from the walk's own row (_to_reached_row)
        kept_of_start = _narrowed_to(self._seed_filter(src_var), src_nm)
        if _narrowed_to(self._seed_filter(tgt_var), tgt_nm) <= kept_of_start:
            return None
        src_type, tgt_type = src_nm.type_name, tgt_nm.type_name
        taken, stored = rels, backward
        if not backward:
            taken = [_reversed(r) for r in rels]
            stored = frozenset(id(r) for r in taken)
        taken = _within_reach(taken, [tgt_type], max_hops + 1 if by_limit else max_hops)
        if not any(r.target_label == src_type for r in taken):
            return None
        if by_limit:
            known = [
                r
                for r in taken
                if r.source_label in self._lm.nodes and r.target_label in self._lm.nodes
            ]
            longest = furthest(known, tgt_type, self._lm)
            one_type = {t for r in known for t in (r.source_label, r.target_label)} == {src_type}
            within = longest is not None and longest <= max_hops
            if not within and not (one_type and not self._conditions_on(src_var or "")):
                return None
        return _FromEnd(taken, backward, stored)

    def _translate_path_flat_branch(
        self,
        clause: MatchClause,
        src_var: str | None,
        tgt_var: str | None,
        src_nm: NodeMapping,
        tgt_nm: NodeMapping,
        src_type: str,
        tgt_type: str,
        rel_types: list[str] | None,
        max_hops: int,
        min_hops: int,
        by_limit: bool,
        is_undirected: bool,
        is_all_paths: bool,
        CypherTranslateError: type,
        every_hop: dict[str, Any],
        *,
        against_walk: bool = False,
    ) -> tuple[exp.Expression, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Build flat JOIN path for non-self-referential variable-length or fixed-length.
        ``against_walk``: the walk starts at the pattern's last node (_in_pattern_order).

        Each schema path has a fixed length, so the lower bound keeps the paths at least that long
        (#283). A zero-length path pairs a node with itself, which only a same-typed pattern can do.
        A path bounded by the depth limit is cut there when the schema has a longer path between
        the two types (REQ-2135).
        """
        if min_hops == 0 and src_type == tgt_type:
            raise CypherTranslateError(
                "A zero-length undirected path (e.g. [*0..3]) between nodes of one type is not "
                "supported; give the path a direction or a lower bound of 1"
            )
        all_paths = [
            p
            for p in _paths_of(
                self._lm.find_paths(
                    src_type, tgt_type, rel_types, max_hops, bidirectional=is_undirected
                ),
                every_hop,
            )
            if len(p) >= min_hops
        ]
        if is_undirected:
            one_each: dict[tuple[str, ...], list[RelationshipMapping]] = {}
            for p in all_paths:
                one_each.setdefault(tuple(r.join for r in p), p)
            all_paths = list(one_each.values())
        if by_limit and any(
            len(p) > max_hops
            for p in _paths_of(
                self._lm.find_paths(
                    src_type, tgt_type, rel_types, max_hops + 1, bidirectional=is_undirected
                ),
                every_hop,
            )
        ):
            self._cut_checks.append(exp.true())
        if not all_paths:
            # REQ-347: a pattern no relationship can match answers no rows (null for an OPTIONAL
            # MATCH), never an error.
            return self._no_path(
                clause, src_var, tgt_var, src_nm, tgt_nm, against_walk=against_walk
            )

        candidate_paths = _select_candidate_paths(all_paths, is_all_paths, is_undirected)
        return self._build_flat_join_result(
            clause,
            candidate_paths,
            src_var,
            tgt_var,
            src_nm,
            tgt_nm,
            against_walk=against_walk,
            by_real_key=is_all_paths,
        )

    def _build_flat_join_result(
        self,
        clause: MatchClause,
        candidate_paths: list[list[RelationshipMapping]],
        src_var: str | None,
        tgt_var: str | None,
        src_nm: NodeMapping,
        tgt_nm: NodeMapping,
        *,
        against_walk: bool = False,
        by_real_key: bool = False,
    ) -> tuple[exp.Expression, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The join chain of the candidate path this reading of the statement takes (_choose).
        ``by_real_key``: joined on the real key for a role that reads it masked, wherever the
        statement repeats the condition, as a walk written out hop by hop is (REQ-603)."""
        route = self._choose(candidate_paths)
        primary_from, primary_joins, step_nodes, step_edges = self._build_path_join_chain(
            route, src_var, tgt_var, src_nm, tgt_nm, clause.optional
        )
        found = is_there(tgt_var or tgt_nm.table_name, tgt_nm)
        if by_real_key:
            for join in primary_joins:
                on_keys(join["on"])
            _as_keys(found)
        if clause.optional and len(candidate_paths) > 1:
            self._chose_optional(found)
        if by_real_key:
            self._route_took(route, step_edges)  # type: ignore[attr-defined]
        if clause.variable is not None:
            self._path_steps[clause.variable] = _in_pattern_order(  # type: ignore[attr-defined]
                (step_nodes, step_edges), against_walk
            )
            if clause.optional:
                self._optional_paths[clause.variable] = []  # type: ignore[attr-defined]
        return primary_from, primary_joins

    def _zero_hop_path(
        self,
        clause: MatchClause,
        src_var: str | None,
        tgt_var: str | None,
        src_nm: NodeMapping,
    ) -> tuple[exp.Expression, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """A walk whose only paths are of zero hops: each start node is its own path, so the end
        is the start, read once under the start's alias (REQ-603, amended 2026-12-07)."""
        src_alias = src_var or src_nm.table_name
        if tgt_var is not None and tgt_var != src_var:
            self._var_table[tgt_var] = (src_alias, src_nm)
        if clause.variable is not None:
            self._path_steps[clause.variable] = ([(src_alias, src_nm)], [])  # type: ignore[attr-defined]
        src_from = exp.alias_(
            exp.Table(
                this=exp.Identifier(this=src_nm.sql_table_name, quoted=True),
                db=exp.Identifier(this=src_nm.schema_name, quoted=True),
                catalog=exp.Identifier(this=src_nm.catalog_name, quoted=True),
            ),
            alias=src_alias,
        )
        return cast(exp.Expression, src_from), []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _no_path(
        self,
        clause: MatchClause,
        src_var: str | None,
        tgt_var: str | None,
        src_nm: NodeMapping,
        tgt_nm: NodeMapping,
        *,
        against_walk: bool = False,
    ) -> tuple[exp.Expression, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """A path the schema has no relationships for: the start, and the end read with no row.

        REQ-603 (amended 2026-12-07, A WALK THAT REACHES NOTHING ANSWERS): no relationship
        reaches the end from the start, so the walk answers no rows (the end null for an OPTIONAL
        MATCH), as two nodes with nothing joining them do. The end is read where no row comes out
        (WHERE FALSE), so the statement combines no row of its table with the start's and the
        relationship guard has no pairing to judge; a join of the two tables on nothing would be
        a product of them, which V002 refuses."""
        src_alias = src_var or src_nm.table_name
        tgt_alias = tgt_var or tgt_nm.table_name
        if clause.variable is not None:
            nodes = [(src_alias, src_nm), (tgt_alias, tgt_nm)]
            self._path_steps[clause.variable] = _in_pattern_order((nodes, []), against_walk)  # type: ignore[attr-defined]
            if clause.optional:
                self._optional_paths[clause.variable] = []  # type: ignore[attr-defined]
        no_row = exp.select(exp.Star()).from_(
            exp.Table(
                this=exp.Identifier(this=tgt_nm.sql_table_name, quoted=True),
                db=exp.Identifier(this=tgt_nm.schema_name, quoted=True),
                catalog=exp.Identifier(this=tgt_nm.catalog_name, quoted=True),
            )
        )
        tgt_join = {
            "table": exp.alias_(
                exp.Subquery(this=no_row.where(exp.false())), alias=tgt_alias, table=True
            ),
            "on": exp.true(),
            "join_type": "LEFT" if clause.optional else "INNER",
        }
        src_from = exp.alias_(
            exp.Table(
                this=exp.Identifier(this=src_nm.sql_table_name, quoted=True),
                db=exp.Identifier(this=src_nm.schema_name, quoted=True),
                catalog=exp.Identifier(this=src_nm.catalog_name, quoted=True),
            ),
            alias=src_alias,
        )
        return cast(exp.Expression, src_from), [tgt_join]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _resolve_path_node_types(
        self,
        src_node: NodePattern,
        tgt_node: NodePattern,
        held: set[str],
        CypherTranslateError: type,
    ) -> tuple[str, str, NodeMapping, NodeMapping]:
        """Resolve src/tgt labels to type strings and NodeMappings."""
        src_type, _ = self._resolve_node_type(src_node.labels)  # type: ignore[attr-defined]
        tgt_type, _ = self._resolve_node_type(tgt_node.labels)  # type: ignore[attr-defined]
        if src_type is None or tgt_type is None:
            raise CypherTranslateError(
                "shortestPath/allShortestPaths require type-labeled (not domain-only) nodes"
            )
        src_type, src_nm = self._walked_as(src_node, src_type, held)
        tgt_type, tgt_nm = self._walked_as(tgt_node, tgt_type, held)
        return src_type, tgt_type, src_nm, tgt_nm

    def _walked_as(
        self, node: NodePattern, type_name: str, held: set[str]
    ) -> tuple[str, NodeMapping]:
        """The type a walk starts from, or ends at, ``node`` as, and the mapping it is read by. A
        session's label all of whose nodes are of one type (REQ-2176) is that type's: the walk is
        the one the type's own label takes, its rows those that have the label. ``held``: the
        variables the statement holds before the walk."""
        nm = self._lm.nodes[type_name]
        parts = self._lm.read_as.get(type_name, ())
        if node.variable in held:
            of = (self._var_table.get(node.variable) or (None, None))[1]
            if parts and of is not None and of.table_name in self._lm.parts:
                return of.type_name, of  # held as its part already (_hold_walk_ends)
            return type_name, nm
        if len(parts) != 1:
            return type_name, nm
        part = self._lm.held_part(type_name, parts[0])
        if node.variable:
            self._var_table[node.variable] = (node.variable, part)
        return part.type_name, part

    # ------------------------------------------------------------------
    # Flat JOIN chain (non-self-referential)
    # ------------------------------------------------------------------

    def _build_path_join_chain(
        self,
        path: list[RelationshipMapping],
        src_var: str | None,
        tgt_var: str | None,
        src_nm: NodeMapping,
        _tgt_nm: NodeMapping,
        optional: bool,
    ) -> tuple[
        exp.Expression,  # pyright: ignore[reportPrivateImportUsage]
        list[dict],
        list[tuple[str, NodeMapping]],
        # REQ-1586 added the trailing (junction alias, JunctionMapping) element; the annotation
        # still described the six-element step edge that preceded it.
        list[
            tuple[str, str, NodeMapping, str, NodeMapping, bool, tuple[str, JunctionMapping] | None]
        ],
    ]:
        """Build FROM + JOIN list for a single flat schema path."""
        src_alias = src_var or src_nm.table_name
        from_expr = exp.alias_(
            exp.Table(
                this=exp.Identifier(this=src_nm.sql_table_name, quoted=True),
                db=exp.Identifier(this=src_nm.schema_name, quoted=True),
                catalog=exp.Identifier(this=src_nm.catalog_name, quoted=True),
            ),
            alias=src_alias,
        )
        joins: list[dict] = []
        join_type = "LEFT" if optional else "INNER"
        prev_alias = src_alias
        prev_nm = src_nm
        step_nodes: list[tuple[str, NodeMapping]] = [(src_alias, src_nm)]
        # REQ-1586: the last element is the (junction alias, JunctionMapping) of a
        # junction-backed hop, so the step edge can carry the junction's columns as properties.
        step_edges: list[
            tuple[str, str, NodeMapping, str, NodeMapping, bool, tuple[str, JunctionMapping] | None]
        ] = []

        for i, rel_mapping in enumerate(path):
            nxt_nm = self._lm.nodes[rel_mapping.target_label]
            is_last = i == len(path) - 1
            nxt_alias = (tgt_var or nxt_nm.table_name) if is_last else f"_hop{i + 1}"
            on_cond = exp.EQ(
                this=(
                    exp.Literal.string(str(rel_mapping.source_constant))
                    if rel_mapping.source_constant is not None
                    else (
                        fill_alias(rel_mapping.source_expr, prev_alias)
                        if rel_mapping.source_expr is not None
                        else exp.Column(
                            this=exp.Identifier(this=rel_mapping.source_read, quoted=True),
                            table=exp.Identifier(this=prev_alias),
                        )
                    )
                ),
                expression=(
                    fill_alias(rel_mapping.target_expr, nxt_alias)
                    if rel_mapping.target_expr is not None
                    else exp.Column(
                        this=exp.Identifier(this=rel_mapping.target_read, quoted=True),
                        table=exp.Identifier(this=nxt_alias),
                    )
                ),
            )
            composite = composite_key_on(rel_mapping, prev_alias, nxt_alias)
            if composite is not None:
                on_cond = composite
            join_table = exp.alias_(
                exp.Table(
                    this=exp.Identifier(this=nxt_nm.sql_table_name, quoted=True),
                    db=exp.Identifier(this=nxt_nm.schema_name, quoted=True),
                    catalog=exp.Identifier(this=nxt_nm.catalog_name, quoted=True),
                ),
                alias=nxt_alias,
            )
            if rel_mapping.via is not None:
                # REQ-1586: a junction hop is two joins; the path is already oriented source →
                # target, so the hop is never backwards here.
                joins.extend(
                    _make_junction_joins(
                        rel_mapping,
                        False,
                        nxt_nm,
                        nxt_alias,
                        prev_alias,
                        join_type,
                        f"{nxt_alias}__via",
                    )
                )
            else:
                joins.append({"table": join_table, "on": on_cond, "join_type": join_type})
            step_nodes.append((nxt_alias, nxt_nm))
            # Traversed against its stored direction: an undirected walk's step the model declares
            # no relationship of its type for from this end (find_paths' reverse copy).
            is_reversed = not any(
                r.rel_type == rel_mapping.rel_type
                and r.source_label == rel_mapping.source_label
                and r.target_label == rel_mapping.target_label
                for r in self._lm.relationships.values()
            )
            step_edges.append(
                (
                    rel_mapping.rel_type,
                    prev_alias,
                    prev_nm,
                    nxt_alias,
                    nxt_nm,
                    is_reversed,
                    None if rel_mapping.via is None else (f"{nxt_alias}__via", rel_mapping.via),
                )
            )
            prev_alias = nxt_alias
            prev_nm = nxt_nm

        return cast(exp.Expression, from_expr), joins, step_nodes, step_edges  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    # ------------------------------------------------------------------
    # Recursive CTE (self-referential variable-length paths)
    # ------------------------------------------------------------------

    def _textual_keys(
        self, src_nm: NodeMapping, tgt_nm: NodeMapping, allowed_rels: list[RelationshipMapping]
    ) -> bool:
        """Whether a traversal carries each node's key as text: where a node it can reach has a
        compound key, a node is told apart by every key column (node_key_text), and the one
        frontier column holds keys of every type the walk meets. So too where the walk meets
        keys of several types (an integer term id and a text domain id): the walk's UNION takes
        each key column as one type, as a free end's walk does."""
        reached = [src_nm, tgt_nm]
        for rel in allowed_rels:
            reached += [self._lm.nodes.get(rel.source_label), self._lm.nodes.get(rel.target_label)]
        met = [nm for nm in reached if nm is not None]
        return any(len(nm.key_columns) > 1 for nm in met) or not _one_key_type(met)

    @staticmethod
    def _path_key(nm: NodeMapping, alias: str, textual: bool) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The key a traversal tells ``alias``'s node by: its key column, or its key text."""
        if textual:
            from provisa.gql.select_builder import node_key_text

            return node_key_text(alias, nm)
        return exp.Column(
            this=exp.Identifier(this=nm.id_column, quoted=True), table=exp.Identifier(this=alias)
        )

    def _translate_path_function_recursive(
        self,
        clause: MatchClause,
        src_var: str | None,
        tgt_var: str | None,
        src_nm: NodeMapping,
        tgt_nm: NodeMapping,
        src_type: str,
        tgt_type: str,
        allowed_rels: list[RelationshipMapping],
        max_hops: int,
        min_hops: int,
        by_limit: bool,
        is_all: bool,
        suppress_hops_order: bool = False,
        backward: frozenset[int] = frozenset(),
        free_end: _FreeEnd | None = None,
        against_walk: bool = False,
        against_stored: frozenset[int] | None = None,
        from_end: _FromEnd | None = None,
    ) -> tuple[exp.Expression, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Emit WITH RECURSIVE CTE for paths that may repeat edge traversals in data.

        A named path's walk carries its trail (_build_recursive_cte's ``trail``): every node and
        relationship of it, in the pattern's order (``against_walk``: _in_pattern_order), each
        relationship as stored (``against_stored``: those taken from target to source, the
        ``backward`` ones when not given).

        ``free_end``: the target is whatever node the walk reaches (REQ-348), read from the union
        of the labels it can reach by its identity, so the walk carries every key as text.

        The CTE walks from one hop up to the bound; a lower bound above one keeps only the rows
        that far out (#283), and a lower bound of zero adds each start node as its own target.
        A walk bounded by the depth limit goes one hop further than the limit and keeps only the
        rows within it: a row past it means the walk was cut there (REQ-2135).

        ``from_end``: the same walk taken from the target (_from_narrower_end): its rows name the
        target as their start and the source as the node they reached, and its trail is put
        together the other way. What the statement reads, and joins it by, is as it was.
        """
        # Each walk of the statement is joined under its own alias: a statement of two walks
        # (an OPTIONAL MATCH walking on from the first walk's end) reads each one's rows apart.
        walks = sum(1 for name, _ in self._recursive_ctes if name.startswith(WALK))
        walk = "_t" if walks == 0 else f"_t{walks + 1}"
        # Each walk under a name of its own: two walks from one start (a second pattern walking
        # from a node the first walked from) are two CTEs.
        cte_name = f"{WALK}{src_var or src_type.lower()}"
        if any(name == cte_name for name, _ in self._recursive_ctes):
            cte_name = f"{cte_name}{walk}"
        # A session's label is walked from, or to, as the types its nodes are of (REQ-2176), and
        # tied to its own rows by their graph identity.
        src_parts, tgt_parts = src_type in self._lm.read_as, tgt_type in self._lm.read_as
        textual = (
            free_end is not None
            or src_parts
            or tgt_parts
            or self._textual_keys(src_nm, tgt_nm, allowed_rels)
        )
        trail: Trail | None = None
        if clause.variable is not None and self._reads_what_it_took(clause.variable):
            trail = "prepend" if against_walk else "append"
        forward = _FromEnd(
            allowed_rels, backward, backward if against_stored is None else against_stored
        )
        other_way: dict[Trail | None, Trail | None] = {
            "append": "prepend",
            "prepend": "append",
            None: None,
        }
        # Every path is written out hop by hop; the shortest are chosen from a recursion's rows
        # (shortest_per_pair), or searched for (shortest_by_length).
        written = None
        # From its end where it can be written out so, else from its start.
        for way in (from_end, forward) if from_end is not None else (forward,):
            if not suppress_hops_order or src_parts or tgt_parts:
                break
            written = self._written_out(
                clause,
                (cte_name, walk),
                (src_var or src_nm.table_name, src_nm),
                (tgt_var or tgt_nm.table_name, tgt_nm, tgt_type),
                _one_hop_per_junction(way.rels, way.backward, way.against_stored),
                (min_hops, max_hops),
                trail if way is forward else other_way[trail],
                self._seed_filter(src_var if way is forward else tgt_var),
                free_end,
                by_limit,
                from_end=way is not forward,
            )
            if written is not None:
                break
        if written is not None:
            source, joins, hops_taken = written
            if clause.variable is not None and hops_taken is not None:
                self._walk_hops[clause.variable] = hops_taken
            return source, joins
        # A walk whose rows give nothing of the keys it is joined by: its ends are read from their
        # own tables. The shortest are refused to a role that reads the key masked (REQ-603).
        by_real_key = suppress_hops_order and free_end is None and not (src_parts or tgt_parts)

        def end_key(nm: NodeMapping, alias: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            key = self._path_key(nm, alias, textual)
            return _as_keys(key) if by_real_key else key

        way = forward if from_end is None else from_end
        #: The column of the walk's rows that names the pattern's start, and the one its end.
        at_src, at_tgt = ("src_id", "cur_id") if from_end is None else ("cur_id", "src_id")
        cte_expr = self._build_recursive_cte(
            cte_name,
            src_nm if from_end is None else tgt_nm,
            way.rels,
            max_hops + 1 if by_limit else max_hops,
            zero_length=min_hops == 0,
            textual=textual,
            backward=way.backward,
            trail=trail if from_end is None else other_way[trail],
            against_stored=way.against_stored,
            seed_filter=self._seed_filter(src_var if from_end is None else tgt_var),
            seeds=self._lm.read_as.get(src_type),
            by_real_key=by_real_key,
            beside=suppress_hops_order and self._walk_beside,  # type: ignore[attr-defined]
        )
        self._recursive_ctes.append((cte_name, cte_expr))
        if suppress_hops_order:
            self._walk_took(  # type: ignore[attr-defined]
                _trail_col("trail", walk),
                _trail_col("hops", walk),
                max_hops,
                _WalkHops(way.rels, way.backward, way.against_stored, {}),
            )

        src_alias = src_var or src_nm.table_name
        tgt_alias = tgt_var or _far_alias(tgt_nm, src_alias)

        from_expr = exp.alias_(
            exp.Table(
                this=exp.Identifier(this=src_nm.sql_table_name, quoted=True),
                db=exp.Identifier(this=src_nm.schema_name, quoted=True),
                catalog=exp.Identifier(this=src_nm.catalog_name, quoted=True),
            ),
            alias=src_alias,
        )
        join_type = "LEFT" if clause.optional else "INNER"

        # JOIN _traverse_X AS _t ON _t.src_id = src.id AND _t.cur_type = tgt_label
        traverse_join_on: exp.Expression = exp.EQ(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            this=exp.Column(
                this=exp.Identifier(this=at_src),
                table=exp.Identifier(this=walk),
            ),
            expression=_graph_id(src_alias) if src_parts else end_key(src_nm, src_alias),
        )
        if free_end is None and tgt_parts:
            traverse_join_on = exp.And(
                this=traverse_join_on,
                expression=exp.In(
                    this=exp.Column(
                        this=exp.Identifier(this="cur_type"), table=exp.Identifier(this=walk)
                    ),
                    expressions=[exp.Literal.string(t) for t in self._lm.types_of(tgt_type)],
                ),
            )
        elif free_end is None:
            traverse_join_on = exp.And(
                this=traverse_join_on,
                expression=exp.EQ(
                    this=exp.Column(
                        this=exp.Identifier(this="cur_type"),
                        table=exp.Identifier(this=walk),
                    ),
                    expression=exp.Literal.string(tgt_type if from_end is None else src_type),
                ),
            )
        if by_limit:
            traverse_join_on = exp.And(
                this=traverse_join_on,
                expression=exp.LTE(
                    this=exp.Column(
                        this=exp.Identifier(this="hops"), table=exp.Identifier(this=walk)
                    ),
                    expression=exp.Literal.number(max_hops),
                ),
            )
            self._cut_checks.append(
                exp.Exists(
                    this=exp.select(exp.Literal.number(1))
                    .from_(exp.Table(this=exp.Identifier(this=cte_name)))
                    .where(
                        exp.GT(
                            this=exp.Column(this=exp.Identifier(this="hops")),
                            expression=exp.Literal.number(max_hops),
                        )
                    )
                )
            )
        if min_hops > 1:
            traverse_join_on = exp.And(
                this=traverse_join_on,
                expression=exp.GTE(
                    this=exp.Column(
                        this=exp.Identifier(this="hops"), table=exp.Identifier(this=walk)
                    ),
                    expression=exp.Literal.number(min_hops),
                ),
            )

        # JOIN tgt_table AS tgt_alias ON tgt_alias.id = _t.cur_id
        tgt_join_on: exp.Expression = exp.EQ(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            this=end_key(tgt_nm, tgt_alias),
            expression=exp.Column(
                this=exp.Identifier(this=at_tgt),
                table=exp.Identifier(this=walk),
            ),
        )
        if tgt_parts:
            tgt_join_on = self._reached_part(tgt_type, tgt_alias, walk)

        tgt_join: dict | None = {
            "table": exp.alias_(
                exp.Table(
                    this=exp.Identifier(this=tgt_nm.sql_table_name, quoted=True),
                    db=exp.Identifier(this=tgt_nm.schema_name, quoted=True),
                    catalog=exp.Identifier(this=tgt_nm.catalog_name, quoted=True),
                ),
                alias=tgt_alias,
            ),
            "on": tgt_join_on,
            "join_type": join_type,
        }
        if free_end is not None:
            tgt_join = None
            reached = self._reached_identity(free_end, walk)
            if free_end.var is not None and free_end.bound:
                traverse_join_on = exp.And(
                    this=traverse_join_on,
                    expression=exp.EQ(this=_free_id(free_end.var), expression=reached),
                )
            elif free_end.var is not None:
                tgt_join = {
                    "table": self._build_domain_union(free_end.var, free_end.domain),  # type: ignore[attr-defined]
                    "on": exp.EQ(this=_free_id(free_end.var), expression=reached),
                    "join_type": join_type,
                }
        joins = [
            {
                "table": exp.alias_(
                    exp.Table(this=exp.Identifier(this=cte_name)),
                    alias=walk,
                ),
                "on": traverse_join_on,
                "join_type": join_type,
            },
            *([tgt_join] if tgt_join is not None else []),
        ]

        if clause.variable is not None:
            self._walk_hops[clause.variable] = exp.Column(
                this=exp.Identifier(this="hops", quoted=True), table=exp.Identifier(this=walk)
            )
        if trail is not None:
            assert clause.variable is not None
            # The path: every node and relationship of the walk's trail (REQ-348).
            self._hold_trail(clause.variable, _trail_col("nodes", walk), _trail_col("rels", walk))

        if not suppress_hops_order:
            from provisa.gql.shortest_per_pair import nearest

            assert isinstance(clause.pattern, PathFunction)
            ends = {src_var: [(from_expr, traverse_join_on)]} if src_var else {}
            if tgt_var and tgt_join is not None:
                ends[tgt_var] = [(from_expr, traverse_join_on), (tgt_join["table"], tgt_join["on"])]
            nearest_rows = nearest(
                self,
                clause,
                _extract_path_nodes(clause.pattern, ValueError)[2],
                cte_name,
                walk,
                every=is_all,
                columns=(
                    *("src_id", "cur_type", "cur_id", "hops"),
                    *(("nodes", "rels") if trail is not None else ()),
                ),
                pair=("src_id", "cur_type", "cur_id"),
                least=min_hops,
                loop=None
                if src_var is not None and src_var == tgt_var
                else self._back_at_start(src_type, walk, textual),
                ends={} if free_end is not None and free_end.bound else ends,
            )
            joins[0]["table"] = exp.alias_(nearest_rows, walk, table=True)
        return cast(exp.Expression, from_expr), joins  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _reads_what_it_took(self, path: str) -> bool:
        """Whether the statement reads the nodes or relationships of the walk ``path`` names, by
        its own name or its relationships' variable, which only then does the walk carry: each is
        its JSON object, made again at every hop (REQ-603). Its length is its count of hops."""
        named = [path, *(r for r, of_path in self._varlen_rel_vars.items() if of_path == path)]
        return any(reads_trail(held, name) for held in self._reads() for name in named)  # type: ignore[attr-defined]

    def _hold_trail(self, path: str, nodes: exp.Column, rels: exp.Column) -> None:
        """The columns a walk's nodes and relationships are read as, by the name of its ``path``
        and by the variable its relationships are given (``[r*1..2]``: REQ-751)."""
        named = [r for r, of_path in self._varlen_rel_vars.items() if of_path == path]
        for name in (path, *named):
            self._walk_trails[name] = (nodes.copy(), rels.copy())  # type: ignore[attr-defined]

    def _written_out(
        self,
        clause: MatchClause,
        names: tuple[str, str],
        start: tuple[str, NodeMapping],
        end: tuple[str, NodeMapping, str],
        hops: _WalkHops,
        bounds: tuple[int, int],
        trail: Trail | None,
        seed_filter: exp.Expression | None,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        free_end: _FreeEnd | None,
        by_limit: bool,
        *,
        from_end: bool,
    ) -> tuple[exp.Expression, list[dict], exp.Expression | None] | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The walk written out hop by hop (written_walk), as its start's table, the joins that
        read it, and how many hops it took (None where it reaches no node its end can be: it has
        no path; or where nothing asks); None for one that recurses.
        ``names``: the walk's name and its alias. ``from_end``: ``hops`` lead from ``end`` to
        ``start``, which the walk's rows then name as the node they reached. A free end's union reads, in each type's arm,
        the walks ending at that type (_build_domain_union), and is then the walk itself."""
        if free_end is not None and free_end.bound:
            return None
        (name, walk), (src_alias, src_nm), (tgt_alias, tgt_nm, tgt_type) = names, start, end
        ends = {tgt_type} if free_end is None else {t for t, _ in free_end.types}
        first, at_src, at_tgt = src_nm, "s", "k"
        if from_end:
            first, ends, at_src, at_tgt = tgt_nm, {src_nm.type_name}, "k", "s"
        written = None
        if trail is None and free_end is None and not by_limit:
            last = tgt_alias if not from_end else src_alias
            written = self._by_keys(
                clause,
                f"{WALK}{walk}",
                (first, seed_filter),
                (src_nm if from_end else tgt_nm, last),
                hops,
                bounds,
            )
        written = written or written_walk(
            self._lm,
            f"{WALK}{walk}",
            first,
            ends,
            hops,
            *bounds,
            trail,
            seed_filter,
            self._one_shape,
            free=free_end is not None,
            by_limit=by_limit,
            tells_short=_tells_short(self),
            beside=self._walk_beside,  # type: ignore[attr-defined]
        )
        if written is None:
            return None
        if by_limit and written.searched is None:
            # As far as the schema goes, or as the depth limit does.
            if _goes_past(self._lm, hops.rels, first.type_name, ends, bounds[1]):
                self._cut_checks.append(exp.true())
        if not written.ends and free_end is None:
            if clause.variable:
                self._path_vars[clause.variable] = (src_alias, tgt_alias, False)
            return *self._no_path(clause, src_alias, tgt_alias, src_nm, tgt_nm), None
        self._recursive_ctes += written.relations
        if written.searched is not None and written.past:
            # REQ-348: a walk that goes on past the hops written out fails by name.
            goes_on = exp.or_(*(_any_in(relation) for relation in written.past))
            goes_on.meta[SEARCHED] = written.searched
            self._cut_checks.append(goes_on)
        if free_end is None and not known_by_its_key(tgt_nm):
            self._walk_took(  # type: ignore[attr-defined]
                _trail_col(TRAIL, tgt_alias), _trail_col(HOPS, tgt_alias), bounds[1], hops
            )
            return self._to_reached_row(clause, written, walk, (src_alias, src_nm), end)
        join_type = "LEFT" if clause.optional else "INNER"
        far = None if free_end is None else free_end.var
        read_as = walk if far is None else far
        if far is not None:
            assert free_end is not None
            props = self._referenced_var_props(far)  # type: ignore[attr-defined]
            written = written.beside_named(props)
            table = self._build_domain_union(far, free_end.domain, walked=written)  # type: ignore[attr-defined]
        else:
            # The ends no variable names are read together, by the start alone.
            whole: Any = None if written.ends else written.none(exp.select()).where(exp.false())
            for reached in written.ends.values():
                if free_end is not None:
                    reached = _reading(reached, set(written.carried))
                whole = (
                    reached
                    if whole is None
                    else exp.Union(this=whole, expression=reached, distinct=False)
                )
            self._recursive_ctes.append((name, whole))
            table = exp.alias_(exp.Table(this=exp.Identifier(this=name)), alias=walk)
        joins = [
            {
                "table": table,
                "on": exp.and_(*same_key(src_nm, src_alias, at_src, read_as, written.apart)),
                "join_type": join_type,
            }
        ]
        if free_end is None:
            joins.append(
                {
                    "table": _node_table(tgt_nm, tgt_alias),
                    "on": exp.and_(*same_key(tgt_nm, tgt_alias, at_tgt, walk)),
                    "join_type": join_type,
                }
            )
        if trail is not None:
            assert clause.variable is not None
            nodes, taken = (_trail_col(f"{n}{written.apart}", read_as) for n in (NODES, RELS))
            self._hold_trail(clause.variable, nodes, taken)
        trail_of, count = (_trail_col(f"{n}{written.apart}", read_as) for n in (TRAIL, HOPS))
        self._walk_took(trail_of, count, bounds[1], hops)  # type: ignore[attr-defined]
        return (
            cast(exp.Expression, _node_table(src_nm, src_alias)),
            joins,
            _trail_col(f"{HOPS}{written.apart}", read_as) if written.counted else None,
        )  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _by_keys(
        self,
        clause: MatchClause,
        name: str,
        start: tuple[NodeMapping, exp.Expression | None],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        end: tuple[NodeMapping, str],
        hops: _WalkHops,
        bounds: tuple[int, int],
    ) -> WrittenWalk | None:
        """The walk read by its tables' keys with no trail (walk_by_keys), where the statement asks
        for no more than that gives; None for any other. ``start``: with the conditions on it
        alone; ``end``: with the name it is read under."""
        if self._walk_beside or self._call_of is not None:  # type: ignore[attr-defined]
            return None
        assert isinstance(clause.pattern, PathFunction)
        pattern = clause.pattern.pattern
        taken = {clause.variable, *(rel.variable for rel in pattern.rels)}
        (first, on_first), (last, alias) = start, end
        # What an OPTIONAL MATCH's end is kept by says which rows it gives, not which it reads.
        named = not clause.optional and alias in {node.variable for node in pattern.nodes}
        on_last = self._seed_filter(alias) if named else None
        return walk_by_keys(
            self._lm,
            name,
            WalkEnd(first, on_first, _narrowed_to(on_first, first) == 4),
            WalkEnd(last, on_last, _narrowed_to(on_last, last) == 4),
            hops,
            *bounds,
            distinct=asks_distinct_ends(self._ast, {n for n in taken if n is not None}),  # type: ignore[attr-defined]
        )

    def _to_reached_row(
        self,
        clause: MatchClause,
        written: WrittenWalk,
        walk: str,
        start: tuple[str, NodeMapping],
        end: tuple[str, NodeMapping, str],
    ) -> tuple[exp.Expression, list[dict], exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """_written_out's walk to a labelled end whose table registers no primary key: the end is
        the row the walk reached, its columns the walk's relation's, beside the walk's own."""
        (src_alias, src_nm), (tgt_alias, _, tgt_type) = start, end
        self._walk_rows.add(tgt_alias)
        if clause.variable is not None:
            self._hold_trail(
                clause.variable, _trail_col(NODES, tgt_alias), _trail_col(RELS, tgt_alias)
            )
        reached = exp.Subquery(this=written.ends[tgt_type])
        join = {
            "table": exp.alias_(reached, tgt_alias, table=True),
            "on": exp.and_(*same_key(src_nm, src_alias, "s", tgt_alias)),
            "join_type": "LEFT" if clause.optional else "INNER",
        }
        return (
            cast(exp.Expression, _node_table(src_nm, src_alias)),
            [join],
            _trail_col(HOPS, tgt_alias),
        )  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _one_recursive_term(
        self,
        cte_name: str,
        hops: _WalkHops,
        max_hops: int,
        _tbl: Any,
        textual: bool,
        key_of: Any,
        trail: Trail | None = None,
        beside: bool = False,
    ) -> exp.Select:
        """The recursive step over several relationships as one term: the traversal joined to
        the union of every candidate hop, each a (from_type, from_id, cur_type, cur_id) row, and
        with a ``trail`` the node it reaches and the relationship it takes. ``key_of``: the key a
        node is told by, and ``beside`` (_build_recursive_cte)."""

        def col(name: str, table: str, quoted: bool = False) -> exp.Column:
            return exp.Column(
                this=exp.Identifier(this=name, quoted=quoted), table=exp.Identifier(this=table)
            )

        named_from = hops.against_stored if beside else hops.backward

        def in_name(key: Any, nm: NodeMapping) -> Any:
            return key_in_name(_text(key), nm) if beside else key

        taken_by: exp.Expression | None = None  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        for rel in hops.rels:
            src_node_m = self._lm.nodes.get(rel.source_label)
            tgt_node_m = self._lm.nodes.get(rel.target_label)
            if src_node_m is None or tgt_node_m is None:
                continue
            edge = (
                rel,
                hops.type_of(rel),
                in_name(key_of(src_node_m, "_cur", textual), src_node_m),
                in_name(key_of(tgt_node_m, "_nxt", textual), tgt_node_m),
            )
            hop = exp.select(
                exp.alias_(exp.Literal.string(src_node_m.type_name), alias="from_type"),
                exp.alias_(key_of(src_node_m, "_cur", textual), alias="from_id"),
                exp.alias_(exp.Literal.string(tgt_node_m.type_name), alias="cur_type"),
                exp.alias_(key_of(tgt_node_m, "_nxt", textual), alias="cur_id"),
            ).from_(_tbl(src_node_m, "_cur"))
            hop = hop.select(exp.alias_(_edge_key(*edge, id(rel) in named_from), alias="edge"))
            if trail is not None:
                b_node, edge_obj = _hop_objects(
                    rel,
                    hops.type_of(rel),
                    "_cur",
                    src_node_m,
                    tgt_node_m,
                    id(rel) in hops.against_stored,
                    self._one_shape,
                )
                hop = hop.select(
                    exp.alias_(b_node, alias="b_node"), exp.alias_(edge_obj, alias="edge_obj")
                )
            hop = _apply_hop(hop, rel, "_cur", tgt_node_m, "_nxt", _tbl(tgt_node_m, "_nxt"))
            for once in _once_at_itself(*edge, id(rel) in hops.backward):
                hop = hop.where(once)
            taken_by = (
                hop
                if taken_by is None
                else exp.Union(this=taken_by, expression=hop, distinct=False)
            )
        assert taken_by is not None  # called with more than one branch built from these rels
        taken = exp.alias_(
            concat(col("trail", "t"), col("edge", "_hop"), exp.Literal.string("|")),
            alias="trail",
        )
        step = (
            exp.select(
                col("src_id", "t"),
                col("cur_type", "_hop"),
                col("cur_id", "_hop"),
                exp.alias_(
                    exp.Add(this=col("hops", "t"), expression=exp.Literal.number(1)), alias="hops"
                ),
                taken,
            )
            .from_(exp.alias_(exp.Table(this=exp.Identifier(this=cte_name)), alias="t", table=True))
            .join(
                exp.alias_(exp.Subquery(this=taken_by), alias="_hop", table=True),
                on=exp.And(
                    this=exp.EQ(this=col("from_type", "_hop"), expression=col("cur_type", "t")),
                    expression=exp.EQ(this=col("from_id", "_hop"), expression=col("cur_id", "t")),
                ),
                join_type="INNER",
            )
            .where(exp.LT(this=col("hops", "t"), expression=exp.Literal.number(max_hops)))
            # A walk never takes an edge it has already taken (openCypher: a path repeats no
            # relationship): an undirected walk does not go back over the edge it came by, and a
            # walk round a cycle stops where it would take its first edge again (REQ-348).
            .where(_untaken(col("trail", "t"), col("edge", "_hop")))
        )
        if trail is not None:
            step = step.select(
                exp.alias_(
                    _trail_with(_trail_col("nodes", "t"), col("b_node", "_hop"), trail),
                    alias="nodes",
                    quoted=True,
                ),
                exp.alias_(
                    _trail_with(_trail_col("rels", "t"), col("edge_obj", "_hop"), trail),
                    alias="rels",
                    quoted=True,
                ),
            )
        return step

    def _build_recursive_cte(
        self,
        cte_name: str,
        src_nm: NodeMapping,
        allowed_rels: list[RelationshipMapping],
        max_hops: int,
        zero_length: bool = False,
        textual: bool = False,
        backward: frozenset[int] = frozenset(),
        trail: Trail | None = None,
        against_stored: frozenset[int] = frozenset(),
        seed_filter: exp.Expression | None = None,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        seeds: tuple[NodeMapping, ...] | None = None,
        by_real_key: bool = False,
        beside: bool = False,
    ) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Build the UNION ALL body of the recursive CTE.

        ``seeds``: the parts of the session's label the walk starts from, each its start as the
        type it is read as (label_map.read_as), ``src_id`` its graph identity; None for a start of
        one type.

        ``seed_filter`` (_seed_filter): the statement's conditions on the walk's start alone, over
        ``_seed``, so the walk starts only from the rows the statement keeps.

        ``by_real_key``: the walk is joined, and its relationships told apart, by the real value of
        a key the role reads masked, as a one-hop join is (walk_checks.as_key); nothing the
        statement answers reads the columns that hold it.

        ``beside``: another pattern of its MATCH is held apart from the walk by its trail, which
        then names each relationship as walks_apart does.

        Base case: one branch per allowed rel whose source_label == src_nm.label.
        Recursive step: one branch per allowed rel expanding from any current node type.
        A zero-length path seeds with each source row as its own frontier at hops 0 instead, and
        the recursive step walks every hop from there (#283).

        CTE schema: (src_id, cur_type, cur_id, hops)
          src_id  — source row id (anchored to the start of the path)
          cur_type — label of the current frontier node
          cur_id   — id of the current frontier node
          hops     — number of edges traversed so far (>= 1)
          trail    — the edges it has taken, ``|edge|edge|``, so it takes none twice (REQ-348);
                     ``backward`` names the relationships an undirected walk takes from target to
                     source (#310), each named as its forward edge
          nodes, rels — with a ``trail``: every node and relationship the walk took, each its
                     JSON object, in the walk's order or (``prepend``) the reverse of it;
                     ``against_stored`` names the relationships the walk takes from target to
                     source, each reported as stored
        """

        def key_of(nm: NodeMapping, alias: str, textual: bool) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            key = self._path_key(nm, alias, textual)
            return _as_keys(key) if by_real_key else key

        hops = _one_hop_per_junction(allowed_rels, backward, against_stored)
        named_from = hops.against_stored if beside else hops.backward

        def in_name(key: Any, nm: NodeMapping) -> Any:
            return key_in_name(_text(key), nm) if beside else key

        starts = (src_nm,) if seeds is None else seeds

        def seed_id_of(nm: NodeMapping) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            return key_of(nm, "_seed", textual) if seeds is None else _graph_id("_seed")

        def filtered(select: exp.Select, nm: NodeMapping) -> exp.Select:
            # A part of a session's label need not publish every property its label does: the
            # statement's own WHERE keeps its rows then.
            if seed_filter is None:
                return select
            if seeds is not None and not {c.name for c in seed_filter.find_all(exp.Column)} <= set(
                nm.properties.values()
            ):
                return select
            return select.where(seed_filter.copy())

        def seed_trail(select: exp.Select, nm: NodeMapping) -> exp.Select:
            # A walk of no hops: its one node, and no relationship.
            select = filtered(select, nm)
            if trail is None:
                return select
            from provisa.gql.select_builder import node_json

            return select.select(
                exp.alias_(_json_list([node_json("_seed", nm)]), alias="nodes", quoted=True),
                exp.alias_(_json_list([]), alias="rels", quoted=True),
            )

        def _tbl(nm: NodeMapping, alias: str) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            return cast(
                exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                exp.alias_(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                    exp.Table(
                        this=exp.Identifier(this=nm.sql_table_name, quoted=True),
                        db=exp.Identifier(this=nm.schema_name, quoted=True),
                        catalog=exp.Identifier(this=nm.catalog_name, quoted=True),
                    ),
                    alias=alias,
                ),
            )

        # ------------------------------------------------------------------
        # Base case: seed with 1-hop expansions from the source type
        # ------------------------------------------------------------------
        base_branches: list[exp.Select] = []
        for start in starts if zero_length else ():
            base_branches.append(
                seed_trail(
                    exp.select(
                        exp.alias_(seed_id_of(start), alias="src_id"),
                        exp.alias_(exp.Literal.string(start.type_name), alias="cur_type"),
                        exp.alias_(key_of(start, "_seed", textual), alias="cur_id"),
                        exp.alias_(exp.Literal.number(0), alias="hops"),
                        exp.alias_(exp.Literal.string("|"), alias="trail"),
                    ).from_(_tbl(start, "_seed")),
                    start,
                )
            )
        for rel, start in itertools.product(hops.rels, starts):
            if zero_length:
                break
            if rel.source_label != start.type_name:
                continue
            in_part = start.table_name in self._lm.parts
            src_node_m = start if in_part else self._lm.nodes.get(rel.source_label)
            tgt_node_m = self._lm.nodes.get(rel.target_label)
            if src_node_m is None or tgt_node_m is None:
                continue

            branch = exp.select(
                exp.alias_(seed_id_of(src_node_m), alias="src_id"),
                exp.alias_(exp.Literal.string(tgt_node_m.type_name), alias="cur_type"),
                exp.alias_(key_of(tgt_node_m, "_nxt", textual), alias="cur_id"),
                exp.alias_(exp.Literal.number(1), alias="hops"),
            ).from_(_tbl(src_node_m, "_seed"))
            named = (
                rel,
                hops.type_of(rel),
                in_name(key_of(src_node_m, "_seed", textual), src_node_m),
                in_name(key_of(tgt_node_m, "_nxt", textual), tgt_node_m),
            )
            edge = _edge_key(*named, id(rel) in named_from)
            branch = branch.select(exp.alias_(_bar(edge), alias="trail"))
            if trail is not None:
                from provisa.gql.select_builder import node_json

                b_node, edge_obj = _hop_objects(
                    rel,
                    hops.type_of(rel),
                    "_seed",
                    src_node_m,
                    tgt_node_m,
                    id(rel) in hops.against_stored,
                    self._one_shape,
                )
                branch = branch.select(
                    exp.alias_(
                        _trail_of([node_json("_seed", src_node_m), b_node], trail),
                        alias="nodes",
                        quoted=True,
                    ),
                    exp.alias_(_json_list([edge_obj]), alias="rels", quoted=True),
                )
            branch = _apply_hop(branch, rel, "_seed", tgt_node_m, "_nxt", _tbl(tgt_node_m, "_nxt"))
            for once in _once_at_itself(*named, id(rel) in hops.backward):
                branch = branch.where(once)
            base_branches.append(filtered(branch, src_node_m))

        if not base_branches:
            # No relationship leaves the start: the walk takes no first hop and reads no rows. The
            # traversal keeps its columns, typed as the start's key, for the joins that read it.
            start = starts[0]
            return seed_trail(
                exp.select(
                    exp.alias_(seed_id_of(start), alias="src_id"),
                    exp.alias_(exp.Literal.string(start.type_name), alias="cur_type"),
                    exp.alias_(key_of(start, "_seed", textual), alias="cur_id"),
                    exp.alias_(exp.Literal.number(0), alias="hops"),
                    exp.alias_(exp.Literal.string("|"), alias="trail"),
                ).from_(_tbl(start, "_seed")),
                start,
            ).where(exp.false())

        # ------------------------------------------------------------------
        # Recursive step: extend frontier by one hop for each allowed rel
        # ------------------------------------------------------------------
        rec_branches: list[exp.Select] = []
        for rel in hops.rels:
            src_node_m = self._lm.nodes.get(rel.source_label)
            tgt_node_m = self._lm.nodes.get(rel.target_label)
            if src_node_m is None or tgt_node_m is None:
                continue
            edge = _edge_key(
                rel,
                hops.type_of(rel),
                in_name(key_of(src_node_m, "_cur", textual), src_node_m),
                in_name(key_of(tgt_node_m, "_nxt", textual), tgt_node_m),
                id(rel) in named_from,
            )

            branch = (
                exp.select(
                    exp.Column(
                        this=exp.Identifier(this="src_id"),
                        table=exp.Identifier(this="t"),
                    ),
                    exp.alias_(exp.Literal.string(tgt_node_m.type_name), alias="cur_type"),
                    exp.alias_(key_of(tgt_node_m, "_nxt", textual), alias="cur_id"),
                    exp.alias_(
                        exp.Add(
                            this=exp.Column(
                                this=exp.Identifier(this="hops"),
                                table=exp.Identifier(this="t"),
                            ),
                            expression=exp.Literal.number(1),
                        ),
                        alias="hops",
                    ),
                    exp.alias_(
                        concat(
                            exp.Column(
                                this=exp.Identifier(this="trail"), table=exp.Identifier(this="t")
                            ),
                            edge,
                            exp.Literal.string("|"),
                        ),
                        alias="trail",
                    ),
                )
                .from_(
                    exp.alias_(
                        exp.Table(this=exp.Identifier(this=cte_name)),
                        alias="t",
                    )
                )
                # JOIN current-node table on cur_id + cur_type guard
                .join(
                    _tbl(src_node_m, "_cur"),
                    on=exp.And(
                        this=exp.EQ(
                            this=key_of(src_node_m, "_cur", textual),
                            expression=exp.Column(
                                this=exp.Identifier(this="cur_id"),
                                table=exp.Identifier(this="t"),
                            ),
                        ),
                        expression=exp.EQ(
                            this=exp.Column(
                                this=exp.Identifier(this="cur_type"),
                                table=exp.Identifier(this="t"),
                            ),
                            expression=exp.Literal.string(src_node_m.type_name),
                        ),
                    ),
                    join_type="INNER",
                )
            )
            # JOIN next-node table
            branch = (
                _apply_hop(branch, rel, "_cur", tgt_node_m, "_nxt", _tbl(tgt_node_m, "_nxt"))
                .where(
                    exp.LT(
                        this=exp.Column(
                            this=exp.Identifier(this="hops"),
                            table=exp.Identifier(this="t"),
                        ),
                        expression=exp.Literal.number(max_hops),
                    )
                )
                .where(
                    _untaken(
                        exp.Column(
                            this=exp.Identifier(this="trail"), table=exp.Identifier(this="t")
                        ),
                        edge.copy(),
                    )
                )
            )
            if trail is not None:
                b_node, edge_obj = _hop_objects(
                    rel,
                    hops.type_of(rel),
                    "_cur",
                    src_node_m,
                    tgt_node_m,
                    id(rel) in hops.against_stored,
                    self._one_shape,
                )
                branch = branch.select(
                    exp.alias_(
                        _trail_with(_trail_col("nodes", "t"), b_node, trail),
                        alias="nodes",
                        quoted=True,
                    ),
                    exp.alias_(
                        _trail_with(_trail_col("rels", "t"), edge_obj, trail),
                        alias="rels",
                        quoted=True,
                    ),
                )
            rec_branches.append(branch)

        # A walk that can take no relationship is its start alone, of no recursive term.
        if rec_branches and (len(rec_branches) > 1 or backward or hops.types):
            # One recursive term, reading the traversal once (#158): engines admit a single
            # recursive term, and one that names the traversal a single time. An undirected walk
            # always has two (each relationship either way). A hop of several types is read so too:
            # its trail check stays on the hop's edge column, whose type its row names.
            rec_branches = [
                self._one_recursive_term(
                    cte_name,
                    hops,
                    max_hops,
                    _tbl,
                    textual,
                    key_of,
                    trail=trail,
                    beside=beside,
                )
            ]

        all_branches = base_branches + rec_branches

        result: exp.Expression = all_branches[0]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        for branch in all_branches[1:]:
            result = exp.Union(this=result, expression=branch, distinct=False)
        return result
