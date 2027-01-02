# Copyright (c) 2026 Kenneth Stott
# Canary: 0a04beb7-4b3d-4347-98b6-094b286da1bd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Relationship-resolution and JOIN-building mixin for the Cypher→SQL translator.

Methods operate on _Translator state via self; mixed into _Translator, never
instantiated alone.
"""

from __future__ import annotations

import dataclasses
from itertools import pairwise
from typing import TYPE_CHECKING, Any, cast

import sqlglot.expressions as exp

from provisa.gql.ir import (
    MatchClause,
    NodePattern,
    PathFunction,
    PathPattern,
    RelPattern,
    TriplePattern,
)
from provisa.gql import node_keys
from provisa.gql.label_map import NodeMapping, RelationshipMapping
from provisa.gql.translator_every_rel import JoinedEdge
from provisa.gql.translator_helpers import (
    EitherWay,
    WAY_FORWARD,
    _both,
    _join_alias,
    is_bound,
    is_there,
    _is_bwd_for_candidate,
    either_way_joins,
    _make_rel_joins,
    via_alias_for,
    via_column,
    _node_table_expr,
    _src_col_expr_for_rm,
    _tgt_col_expr_for_rm,
    composite_key_on,
)

from provisa.gql.translator_types import CypherTranslateError

#: The name a variable-length relationship's walk is held under when the pattern names no path
#: (``MATCH (a)-[r*]->(b)``): one no statement can write, so it is never projected or shadowed.
_WALK_OF = "__walk_of__"


def _undeclared_types(rel: "RelPattern", undeclared: list[str]) -> CypherTranslateError:
    return CypherTranslateError(
        f"Relationship type alternation :{'|'.join(rel.types)} names "
        f"{', '.join(undeclared)}, which no relationship of the model is"
    )


def _no_relationship(
    rel: "RelPattern", src_nm: "NodeMapping", tgt_nm: "NodeMapping"
) -> "RelationshipMapping":
    """What stands for the relationship of a hop none joins the ends of: it names them, and its
    columns are never compared (_build_candidate_joins)."""
    return RelationshipMapping(
        rel_type=rel.types[0] if rel.types else "",
        source_label=src_nm.type_name,
        target_label=tgt_nm.type_name,
        join_source_column=src_nm.id_column,
        join_target_column=tgt_nm.id_column,
        field_name="",
    )


def _either_way(clause: MatchClause, candidates: list) -> bool:
    """REQ-348 (amended 2026-11-26): an OPTIONAL undirected hop whose two candidates are one
    self-referential relationship read each way is one outer join matching either direction
    (either_way_joins), not two UNION branches."""
    if not clause.optional or len(candidates) != 2:
        return False
    (first, first_bwd), (second, second_bwd) = candidates
    return first is second and first.source_label == first.target_label and first_bwd != second_bwd


class _RelJoinMixin:  # mixin for _Translator
    if TYPE_CHECKING:
        _clause_from_outer: int | None

        # State and collaborating methods this mixin reads off ``self``. They belong to
        # ``_Translator`` (its ``__init__`` and its other mixins), which is the only class this is
        # ever mixed into; declaring them here tells the checker what the composed object provides.
        # Guarded, because a stub method defined unconditionally would sit ahead of the real one in
        # the MRO -- ``_RelJoinMixin`` precedes ``_UnionMixin`` -- and shadow it at runtime.
        from provisa.gql.label_map import CypherLabelMap, JunctionMapping
        from provisa.gql.written_walk import WrittenWalk
        from provisa.gql.ir import MatchClause as _MatchClause
        from provisa.gql.ir import NodePattern as _NodePattern

        _lm: CypherLabelMap
        _var_table: dict[str, tuple[str, NodeMapping | None]]
        _cte_sources: set[str]
        _domain_nodes: dict[str, str]
        _path_vars: dict[str, tuple[str, str, bool]]
        _path_steps: dict[str, tuple[list, list]]
        _lateral_bound: set[str]
        _lateral_conditions: list[exp.Expression]
        _rel_var_types: dict[str, str]
        _rel_var_type_exprs: dict[str, exp.Expression]
        _alternation_types: dict[int, dict[str, str]]
        _rel_var_endpoints: dict[str, tuple[str, NodeMapping, str, NodeMapping, bool]]
        _rel_var_via: dict[str, tuple[str, JunctionMapping]]
        #: The relationship variables an OPTIONAL MATCH binds: null where it matched none.
        _optional_rel_vars: set[str]
        #: An OPTIONAL relationship between two nodes the statement holds: where it matched (#303).
        _rel_var_matched: dict[str, exp.Expression]
        #: A relationship matched either way by one outer join (REQ-348): where it matched
        #: forward, and backward.
        _rel_var_forward_when: dict[str, EitherWay]
        #: The same, for each hop (id of its RelPattern), named or not: a path's step reads it.
        _rel_step_either_way: dict[int, EitherWay]
        #: A path's steps matched either way (REQ-348): each step edge's, None for one matched one way.
        _path_step_either_way: dict[str, list[EitherWay | None]]
        #: A path an OPTIONAL MATCH names: null where it matched nothing.
        _optional_paths: dict[str, list[exp.Expression]]
        _rel_step_matched: dict[int, exp.Expression]
        #: The conditions of relationships between two nodes the statement holds, which join no
        #: table (#303): the WHERE of the statement _build_from_joins builds the FROM of.
        _held_end_conditions: list[exp.Expression]
        _rel_step_endpoints: dict[int, tuple]
        _hop_names: dict[str, RelPattern]
        _anon_node_aliases: dict[tuple[int, str], str]
        _passthrough_vars: set[str]
        _all_rels_rel_vars: set[str]
        _all_rels_node_vars: set[str]
        _all_rels_alias: str | None
        _all_rels_src_col: str | None
        _all_rels_rel_col: str | None
        _all_rels_tgt_col: str | None
        _varlen_rel_vars: dict[str, str]

        _clause: int
        _clause_aliases: dict[int, set[str]]
        _optional_picks: dict[int, list[tuple[int, exp.Expression]]]

        def _choose(self, candidates: list) -> Any: ...

        def _chose_optional(self, matched: exp.Expression) -> None: ...

        def _register_node(self, node: _NodePattern) -> None: ...

        def _resolve_node_type(self, labels: list[str]) -> tuple[str | None, str | None]: ...

        def _build_first_node_from(self, first_node: _NodePattern) -> exp.Expression | None: ...

        def _leave_union(self, var: str) -> None: ...

        def _build_standalone_node_join(
            self, fv: str | None, clause: _MatchClause
        ) -> dict | None: ...

        def _build_domain_union(
            self,
            var: str,
            domain_name: str,
            only: "NodeMapping | None" = None,
            apart_from: "list[NodeMapping] | None" = None,
            walked: "WrittenWalk | None" = None,
        ) -> exp.Expression: ...

        def _build_all_rels_union(
            self,
            src_var: str | None,
            rel_var: str | None,
            tgt_var: str | None,
            src_domain: str | None = None,
            tgt_domain: str | None = None,
            *,
            src_type: str | None = None,
            tgt_type: str | None = None,
            rel_type: str | None = None,
            alias: str | None = None,
            undirected: bool = False,
            src_props_of: str | None = None,
            tgt_props_of: str | None = None,
            loop: bool = False,
            src_keys: bool = False,
            tgt_keys: bool = False,
            path_var: str | None = None,
        ) -> exp.Expression: ...

        def _translate_path_function(
            self, clause: _MatchClause, joined: set[str] | None = None
        ) -> tuple[exp.Expression, list[dict]]: ...

        def _translate_path_expr(
            self, clause: _MatchClause, nodes: list, rel: RelPattern, joined: set[str]
        ) -> list[dict]: ...

        def _translate_triple(self, clause: _MatchClause, triple: TriplePattern) -> list[dict]: ...

        # translator_every_rel._EveryRelMixin
        def _every_rel_hop(self, *args: Any, **kwargs: Any) -> exp.Expression | None: ...

        def carries_union(self, node: NodePattern) -> bool: ...

        def _is_value_node(self, node: _NodePattern) -> bool: ...

        def _is_typed_rel(self, name: str) -> bool: ...

        def _named_type(self, node: _NodePattern) -> NodeMapping | None: ...

        def _start_every_rel_match(self) -> None: ...

        def _start_every_rel_clause(self) -> None: ...

        _joined_edge_of: dict[str, JoinedEdge]

        def _match_joined_once(
            self, edge: JoinedEdge, optional: bool, joins: list[dict]
        ) -> None: ...

        def _group_every_rel_clause(self, clause: _MatchClause, joins: list[dict]) -> None: ...

    def _node_alias(self, node, nm: "NodeMapping", *, as_source: bool) -> str:
        """REQ-1586: the SQL alias for a pattern node, unique within the query.

        A named node aliases to its variable. An anonymous one aliases to its table name, and
        because a junction edge commonly joins one table to itself, a second anonymous node on the
        same table takes a numbered alias rather than colliding with the first. A node entered as
        one hop's target and re-entered as the next hop's source keeps the alias it was given, so
        a chain of anonymous hops stays joined end to end.
        """
        if node.variable:
            return node.variable
        key = (id(node), nm.table_name)
        cached = self._anon_node_aliases.get(key)
        if cached is not None:
            return cached
        if as_source:
            # The step resolved this node to a mapping it was not entered under; an earlier hop
            # already put that table in the query, so reuse the alias it was given there.
            for (_nid, table), alias in self._anon_node_aliases.items():
                if table == nm.table_name:
                    return alias
        taken = set(self._anon_node_aliases.values()) | set(self._var_table)
        alias = nm.table_name
        n = 2
        while alias in taken:
            alias = f"{nm.table_name}__{n}"
            n += 1
        self._anon_node_aliases[key] = alias
        return alias

    def _register_rel_via(self, rel_var: "str | None", rm: "RelationshipMapping") -> None:
        """REQ-1586: record the junction alias for a named junction-backed relationship."""
        if rel_var and rm.via is not None:
            self._rel_var_via[rel_var] = (via_alias_for(rm, rel_var), rm.via)

    def _type_mappings(
        self, rel: "RelPattern", rel_type: str, src_named: "str | None", tgt_named: "str | None"
    ) -> "list[RelationshipMapping]":
        """The mappings of ``rel_type`` the hop ``rel`` may read between ends naming the tables
        ``src_named`` / ``tgt_named`` (None for a free end), read the way the pattern runs
        (REQ-2135): an end lands on a parameterized table only where it names it (end_reads)."""
        mappings = self._lm.aliases.get(rel_type) or [
            m for m in (self._lm.relationships.get(rel_type),) if m is not None
        ]
        ways = (False, True) if rel.direction == "none" else (rel.direction == "left",)
        return [
            m
            for m in mappings
            if any(
                self._lm.end_reads(first, src_named) and self._lm.end_reads(last, tgt_named)
                for first, last in (
                    (m.target_label, m.source_label) if back else (m.source_label, m.target_label)
                    for back in ways
                )
            )
        ]

    def _end_named(self, node: "NodePattern | None") -> "str | None":
        """The table a pattern's end names, by its label or its binding; None for a free end."""
        nm = self._named_type(node) if node is not None else None
        return nm.type_name if nm is not None else None

    def _resolve_early_rel_mapping(
        self,
        rel: "RelPattern",
        src_node: "NodePattern | None" = None,
        tgt_node: "NodePattern | None" = None,
    ) -> "RelationshipMapping | None":
        """Resolve early rel_mapping for domain-node path and anonymous node inference."""
        src_named, tgt_named = self._end_named(src_node), self._end_named(tgt_node)
        _early_matches = next(
            (
                found
                for rel_type in rel.types
                if (found := self._type_mappings(rel, rel_type, src_named, tgt_named))
            ),
            [],
        )
        if src_named is not None or tgt_named is not None:
            # A type several tables carry (OWNERS of a product and of a relationship): the
            # mapping is the one whose ends are the tables the pattern names, read the way it
            # runs, so a free end is the table that mapping reaches, never another mapping's.
            ways = (False, True) if rel.direction == "none" else (rel.direction == "left",)
            agreeing = [
                m
                for m in _early_matches
                if any(
                    src_named in (None, first) and tgt_named in (None, last)
                    for first, last in (
                        (m.target_label, m.source_label)
                        if back
                        else (m.source_label, m.target_label)
                        for back in ways
                    )
                )
            ]
            _early_matches = agreeing or _early_matches
        if any(m.directed for m in _early_matches):
            # REQ-2176: a stored edge is read along its direction, so the end it infers is the
            # one across from a node the pattern names (_is_bwd_for_candidate); an undirected
            # pattern infers from an edge leaving its first node.
            along = [m for m in _early_matches if self._directed_from(m, rel, src_node, tgt_node)]
            _early_matches = along or _early_matches
        return _early_matches[0] if _early_matches else None

    def _reaches_several_labels(
        self, rel: "RelPattern", src_nm: "NodeMapping | None", tgt_nm: "NodeMapping | None"
    ) -> bool:
        """Whether ``rel``, of one type, from the end the pattern names a type of reaches nodes of
        several labels at its other end, which the pattern names none of (J198)."""
        if len(rel.types) != 1 or (src_nm is None) == (tgt_nm is None):
            return False
        held = src_nm if src_nm is not None else tgt_nm
        assert held is not None
        # The labelled end is the relationship's source read forward from the source, its target
        # read backward; undirected, either.
        forward = (src_nm is not None) == (rel.direction != "left")
        ways = (True, False) if rel.direction == "none" else (forward,)
        mappings = self._type_mappings(
            rel,
            rel.types[0],
            src_nm.type_name if src_nm is not None else None,
            tgt_nm.type_name if tgt_nm is not None else None,
        )
        far = {
            (m.target_label if way else m.source_label)
            for m in mappings
            for way in ways
            if (m.source_label if way else m.target_label) == held.type_name
        }
        return len(far) > 1

    def _stored_edges_of_unnamed_ends(
        self, rel: "RelPattern", src_node: "NodePattern", tgt_node: "NodePattern"
    ) -> bool:
        """Whether ``rel`` is one directed hop of a type of stored edges (REQ-2176) between two
        nodes it names no type of, which no one pair of tables reads."""
        if len(rel.types) != 1 or rel.variable_length or rel.direction == "none":
            return False
        if src_node.labels or tgt_node.labels:
            return False
        for node in (src_node, tgt_node):
            if node.variable and self._var_table.get(node.variable, (None, None))[1] is not None:
                return False
        mappings = self._type_mappings(rel, rel.types[0], None, None)
        return any(m.directed for m in mappings)

    def _either_end_of_unnamed_ends(
        self, rel: "RelPattern", src_node: "NodePattern", tgt_node: "NodePattern"
    ) -> bool:
        """Whether ``rel`` is one undirected hop of a type joining two different node types,
        between two nodes it names no type of (REQ-347): each node is either end, so neither
        takes the type of one end, as a self-referential type's two orientations would."""
        if len(rel.types) != 1 or rel.variable_length or rel.direction != "none":
            return False
        if src_node.labels or tgt_node.labels:
            return False
        for node in (src_node, tgt_node):
            if node.variable and (
                self._var_table.get(node.variable, (None, None))[1] is not None
                or self._domain_nodes.get(node.variable, "__all__") != "__all__"
            ):
                return False
        mappings = self._type_mappings(rel, rel.types[0], None, None)
        return any(m.source_label != m.target_label for m in mappings)

    def _directed_from(
        self,
        m: "RelationshipMapping",
        rel: "RelPattern",
        src_node: "NodePattern | None",
        tgt_node: "NodePattern | None",
    ) -> bool:
        """Whether the directed edge ``m`` runs the way ``rel`` reads it between the nodes it
        names (an end the pattern names no type of agrees with any)."""
        backward = rel.direction == "left"
        src = (
            self._var_table.get(src_node.variable, (None, None))[1]
            if src_node and src_node.variable
            else None
        )
        tgt = (
            self._var_table.get(tgt_node.variable, (None, None))[1]
            if tgt_node and tgt_node.variable
            else None
        )
        first, last = (
            (m.target_label, m.source_label) if backward else (m.source_label, m.target_label)
        )
        return (src is None or src.type_name == first) and (tgt is None or tgt.type_name == last)

    def _infer_src_from_rel(
        self,
        label: str,
        src_var: "str | None",
        current_from_expr: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> "tuple[NodeMapping | None, exp.Expression | None]":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Infer src_nm as ``label``, the relationship's end it is; update from_expr if src was a
        domain union."""
        src_nm = self._lm.nodes.get(label)
        if src_nm and src_var:
            self._var_table[src_var] = (src_var, src_nm)
            if src_var in self._domain_nodes:
                self._leave_union(src_var)
                current_from_expr = _node_table_expr(src_nm, src_var)
        return src_nm, current_from_expr

    def _infer_tgt_from_rel(
        self,
        label: str,
        tgt_var: "str | None",
    ) -> "NodeMapping | None":
        """Infer tgt_nm as ``label``, the relationship's end it is; update var_table/domain_nodes."""
        tgt_nm = self._lm.nodes.get(label)
        if tgt_nm and tgt_var:
            self._var_table[tgt_var] = (tgt_var, tgt_nm)
            self._leave_union(tgt_var)
        return tgt_nm

    def _build_domain_target_join(
        self,
        tgt_var: str,
        rel_mapping: "RelationshipMapping",
        src_var: "str | None",
        src_nm: "NodeMapping | None",
        clause: MatchClause,
    ) -> dict:
        """Build a JOIN for a domain-only target node."""
        join_type = "LEFT" if clause.optional else "INNER"
        tgt_alias = tgt_var
        join_table = self._build_domain_union(tgt_var, self._domain_nodes[tgt_var])
        src_table_ref = (
            self._var_table.get(src_var, (src_var, None))[0] if src_var else src_nm.table_name  # type: ignore[union-attr]
        )
        src_col_expr = _src_col_expr_for_rm(rel_mapping, src_table_ref, src_nm)
        tgt_col_expr = _tgt_col_expr_for_rm(rel_mapping, tgt_alias)
        on_cond = composite_key_on(rel_mapping, src_table_ref, tgt_alias)
        if on_cond is None:
            on_cond = exp.EQ(this=src_col_expr, expression=tgt_col_expr)
        return {"table": join_table, "on": on_cond, "join_type": join_type}

    def _handle_unlabeled_rel_pattern(
        self,
        src_var: "str | None",
        rel_var: "str | None",
        tgt_var: "str | None",
        *,
        src_type: "str | None" = None,
        tgt_type: "str | None" = None,
        rel_type: "str | None" = None,
        direction: str = "right",
        path_var: "str | None" = None,
    ) -> "exp.Expression":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Handle an untyped rel pattern: UNION ALL over the relationship types whose endpoints
        are of the node types the pattern labels (``src_type`` / ``tgt_type``), every type where
        it labels neither; only ``rel_type``'s relationships when it names one. Read along the
        pattern's ``direction``: backward, its last node is each relationship's source;
        undirected, either end is."""
        near, far, near_type, far_type = (
            (tgt_var, src_var, tgt_type, src_type)
            if direction == "left"
            else (src_var, tgt_var, src_type, tgt_type)
        )
        src_domain = self._domain_nodes.get(near) if near else None
        tgt_domain = self._domain_nodes.get(far) if far else None
        # An end a WITH carries is that WITH's node: the union's end is held to it (MATCH (a:A)
        # WHERE a.k = 1 WITH a MATCH (a)-->(b) reads only that a's relationships). It is read on
        # from that WITH's rows, which are beside the union's.
        from provisa.gql.expr_context import graph_identity

        carried = {
            var: graph_identity(self, var)  # type: ignore[arg-type]
            for var in (src_var, tgt_var)
            if var is not None and var in self._cte_sources
        }
        from_expr = self._build_all_rels_union(
            near,
            rel_var,
            far,
            src_domain,
            tgt_domain,
            src_type=near_type,
            tgt_type=far_type,
            rel_type=rel_type,
            undirected=direction == "none",
            path_var=path_var,
        )
        self._union_apart_from_walks(self._all_rels_rel_col)  # type: ignore[attr-defined]
        if path_var is not None:
            # The path: its first node, its relationship and its last node in the pattern's order.
            first, last = self._all_rels_src_col, self._all_rels_tgt_col
            if direction == "left":
                first, last = last, first
            self._hold_union_path(path_var, (first, self._all_rels_rel_col, last))  # type: ignore[attr-defined]
        if src_var and src_var not in carried:
            self._leave_union(src_var)
            self._var_table[src_var] = (src_var, None)
            self._passthrough_vars.add(src_var)
            self._all_rels_node_vars.add(src_var)
        if rel_var:
            self._passthrough_vars.add(rel_var)
            self._all_rels_rel_vars.add(rel_var)
        if tgt_var and tgt_var not in carried:
            self._leave_union(tgt_var)
            self._var_table[tgt_var] = (tgt_var, None)
            self._passthrough_vars.add(tgt_var)
            self._all_rels_node_vars.add(tgt_var)
        union = from_expr.alias_or_name
        for var, identity in carried.items():
            if identity is None:
                continue
            end = exp.Anonymous(
                this="JSON_EXTRACT_SCALAR",
                expressions=[exp.column(var, table=union), exp.Literal.string("$.id")],
            )
            self._held_end_conditions.append(exp.EQ(this=end, expression=identity))
        return from_expr

    def _resolve_typed_rel_candidates(
        self,
        rel: "RelPattern",
        bidir: bool,
        backward: bool,
        src_nm: "NodeMapping | None",
        tgt_nm: "NodeMapping | None",
        src_nm_explicit: bool,
        tgt_nm_explicit: bool,
    ) -> "list[tuple]":
        """Resolve relationship candidates for a typed relationship."""
        alias_matches = self._type_mappings(
            rel,
            rel.types[0],
            src_nm.type_name if src_nm is not None and src_nm_explicit else None,
            tgt_nm.type_name if tgt_nm is not None and tgt_nm_explicit else None,
        )
        if src_nm and tgt_nm and (src_nm_explicit or tgt_nm_explicit):
            # A relationship between other tables is none between these two: its keys are not
            # theirs to be joined on. (Neither end named, each pair of a shared type is read.)
            ends = {src_nm.type_name, tgt_nm.type_name}
            alias_matches = [m for m in alias_matches if {m.source_label, m.target_label} == ends]
        # Filter to exact src/tgt match when multiple aliases share the same rel type
        if src_nm is not None and src_nm_explicit and len(alias_matches) > 1:
            fwd_exact = [
                m
                for m in alias_matches
                if m.source_label == src_nm.type_name
                and (tgt_nm is None or m.target_label == tgt_nm.type_name)
            ]
            bwd_exact = [
                m
                for m in alias_matches
                if m.target_label == src_nm.type_name
                and (tgt_nm is None or m.source_label == tgt_nm.type_name)
            ]
            if bidir and any(m.directed for m in alias_matches):
                # REQ-2176: an undirected pattern reads a stored edge either way it runs: the
                # edges leaving the node and those reaching it are each their own mapping.
                alias_matches = fwd_exact + [m for m in bwd_exact if m not in fwd_exact]
            elif not backward and fwd_exact:
                alias_matches = fwd_exact
            elif bwd_exact:
                alias_matches = bwd_exact
            elif fwd_exact:
                alias_matches = fwd_exact
        if bidir:
            # REQ-575: undirected pattern → UNION ALL of both traversal directions.
            # For each matching mapping, include forward (False) and backward (True) variants
            # so _build_candidate_joins emits both branches.
            candidates: list[tuple] = []
            for m in alias_matches:
                fwd_ok = _is_bwd_for_candidate(m, False, False, src_nm, tgt_nm, tgt_nm_explicit)
                bwd_ok = _is_bwd_for_candidate(m, False, True, src_nm, tgt_nm, tgt_nm_explicit)
                if m.source_label != m.target_label:
                    # Non-self-referential: forward and backward resolve to the same fixed
                    # tables and collapse to an identical join (orientation is derived from
                    # labels in _make_rel_join). Emit a single branch — emitting both would
                    # duplicate every matched path in the UNION ALL.
                    if fwd_ok is not None or bwd_ok is not None:
                        candidates.append((m, False))
                    continue
                if fwd_ok is not None:
                    candidates.append((m, False))
                if bwd_ok is not None:
                    candidates.append((m, True))
            return candidates
        return [
            (m, bwd)
            for m in alias_matches
            if (bwd := _is_bwd_for_candidate(m, bidir, backward, src_nm, tgt_nm, tgt_nm_explicit))
            is not None
        ]

    def _resolve_untyped_rel_candidates(
        self,
        bidir: bool,
        backward: bool,
        src_nm: "NodeMapping",
        tgt_nm: "NodeMapping",
    ) -> "list[tuple]":
        """Resolve relationship candidates for an untyped relationship."""
        if bidir:
            fwd = self._lm.relationships_for(src_nm.type_name, tgt_nm.type_name)
            bwd = self._lm.relationships_for(tgt_nm.type_name, src_nm.type_name)
            return [(m, False) for m in fwd] + [(m, True) for m in bwd]
        if backward:
            fwd_cands = self._lm.relationships_for(tgt_nm.type_name, src_nm.type_name)
            return [(m, True) for m in fwd_cands]
        fwd_cands = self._lm.relationships_for(src_nm.type_name, tgt_nm.type_name)
        return [(m, False) for m in fwd_cands]

    def _resolve_rel_node_types(
        self,
        src_node: "NodePattern",
        tgt_node: "NodePattern",
        rel_mapping: "RelationshipMapping | None",
        from_expr: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        backward: bool,
        undirected: bool,
    ) -> "tuple[NodeMapping | None, NodeMapping | None, bool, bool, exp.Expression | None]":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Resolve src_nm, tgt_nm, explicitness flags, and updated from_expr.

        Returns (src_nm, tgt_nm, src_nm_explicit, tgt_nm_explicit, from_expr).
        """
        src_var = src_node.variable
        tgt_var = tgt_node.variable
        src_nm = self._var_table.get(src_var, (None, None))[1] if src_var else None
        tgt_nm = self._var_table.get(tgt_var, (None, None))[1] if tgt_var else None
        src_nm_explicit = src_nm is not None
        tgt_nm_explicit = tgt_nm is not None

        # An end's own label holds whether or not the pattern names it: (:A)-[r]->(:B) reads
        # only the relationships from an A to a B.
        if src_nm is None and src_node.labels:
            type_label, _ = self._resolve_node_type(src_node.labels)
            src_nm = self._lm.nodes.get(type_label) if type_label else None
            if src_nm and src_var:
                self._var_table[src_var] = (src_var, src_nm)
            src_nm_explicit = src_nm is not None

        if tgt_nm is None and tgt_node.labels:
            type_label, _ = self._resolve_node_type(tgt_node.labels)
            tgt_nm = self._lm.nodes.get(type_label) if type_label else None
            if tgt_nm and tgt_var:
                self._var_table[tgt_var] = (tgt_var, tgt_nm)
            tgt_nm_explicit = tgt_nm is not None

        if (src_nm is None or tgt_nm is None) and rel_mapping:
            # The pattern's first node is the relationship's source, or its target where the
            # pattern reads it backward ((m)<-[:T]-(a): m is T's target, #291).
            first, last = (
                (rel_mapping.target_label, rel_mapping.source_label)
                if backward
                else (rel_mapping.source_label, rel_mapping.target_label)
            )
            if undirected and (src_nm is None) != (tgt_nm is None):
                # REQ-347: undirected, the unnamed end is the one across from the named end,
                # whichever end of the relationship that is ((n:B)-[:T]-(m), T from A to B: m is A).
                named = (src_nm or tgt_nm).type_name  # type: ignore[union-attr]
                ends = (rel_mapping.source_label, rel_mapping.target_label)
                if named in ends:
                    across = ends[1] if named == ends[0] else ends[0]
                    first, last = (named, across) if src_nm is not None else (across, named)
            if src_nm is None:
                src_nm, from_expr = self._infer_src_from_rel(first, src_var, from_expr)
            if tgt_nm is None:
                tgt_nm = self._infer_tgt_from_rel(last, tgt_var)

        return src_nm, tgt_nm, src_nm_explicit, tgt_nm_explicit, from_expr

    def _hop_name(self, rel: "RelPattern", tgt_alias: str) -> str:
        """What names the tables ``rel`` reads besides its ends (via_alias_for): its variable, or
        its far end's alias; a further hop with no variable to the same end has a name of its own."""
        if rel.variable:
            return rel.variable
        name, n = tgt_alias, 0
        while self._hop_names.setdefault(name, rel) is not rel:
            n += 1
            name = f"{tgt_alias}__hop{n}"
        return name

    def _build_candidate_joins(
        self,
        rel: "RelPattern",
        candidates: list,
        src_var: "str | None",
        src_nm: "NodeMapping",
        tgt_nm: "NodeMapping",
        src_alias: str,
        tgt_alias: str,
        clause: MatchClause,
        from_expr: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        joins: "list[dict]",
        read_forward_too: bool,
        joined: bool,
    ) -> "tuple[exp.Expression | None, list[dict]]":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Build and register joins for the hop's candidate: the one this reading of the
        statement takes (_choose), or the two of a hop matched either way by one join.
        ``read_forward_too``: it is a self-referential relationship read backward, which another
        reading reads forward. ``joined``: a relationship joins the hop's ends (_no_relationship)."""
        either_way = _either_way(clause, candidates)
        hop_name = self._hop_name(rel, tgt_alias)
        join_type = "LEFT" if clause.optional else "INNER"
        if src_var and src_var in self._cte_sources:
            src_table_ref = self._var_table.get(src_var, (src_var, None))[0]
        else:
            src_table_ref = src_alias

        primary_rm, primary_bwd = candidates[0]
        # A node a WITH carries is read where the WITH holds it, as the joins read it.
        _src_alias = src_alias and src_table_ref
        _tgt_alias = tgt_alias
        # _make_rel_join derives orientation from labels for non-self-ref rels; mirror that
        # here so the captured edge's start/end nodes match the emitted join.
        _eff_bwd = (
            (src_nm.type_name == primary_rm.target_label)
            if primary_rm.source_label != primary_rm.target_label
            else primary_bwd
        )

        def step_edge(rm: "RelationshipMapping", bwd: bool) -> tuple:
            return (
                rm.rel_type,
                _src_alias,
                src_nm,
                _tgt_alias,
                tgt_nm,
                # _make_rel_join derives orientation from labels for a non-self-referential
                # relationship.
                (src_nm.type_name == rm.target_label)
                if rm.source_label != rm.target_label
                else bwd,
                # REQ-1586: the junction this hop traverses, under the same alias the joins use,
                # so a path step's edge carries the junction's columns as its properties.
                None if rm.via is None else (via_alias_for(rm, hop_name), rm.via),
            )

        if _src_alias and _tgt_alias:
            self._rel_step_endpoints[id(rel)] = step_edge(primary_rm, primary_bwd)
        if rel.variable:
            self._rel_var_types[rel.variable] = primary_rm.rel_type
            if clause.optional:
                self._optional_rel_vars.add(rel.variable)
            if _src_alias and _tgt_alias:
                self._rel_var_endpoints[rel.variable] = (
                    _src_alias,
                    src_nm,
                    _tgt_alias,
                    tgt_nm,
                    _eff_bwd,
                )

        primary_joins = _make_rel_joins(
            primary_rm,
            primary_bwd,
            tgt_nm,
            tgt_alias,
            src_table_ref,
            src_nm,
            join_type,
            hop_name,
        )

        if not joined:
            primary_joins = [{**j, "on": exp.false(), "never": True} for j in primary_joins]

        def same_node() -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            from provisa.gql.select_builder import node_key

            return exp.EQ(
                this=node_keys.as_told(node_key(src_table_ref, src_nm), (src_table_ref, src_nm)),
                expression=node_keys.as_told(node_key(tgt_alias, tgt_nm), (tgt_alias, tgt_nm)),
            )

        if read_forward_too:
            # A self-loop matches both ways and is one relationship, read forward.
            far = primary_joins[-1]
            far["on"] = exp.and_(far["on"], exp.not_(same_node()))
        if either_way:
            other_rm, other_bwd = candidates[1]
            other_joins = _make_rel_joins(
                other_rm,
                other_bwd,
                tgt_nm,
                tgt_alias,
                src_table_ref,
                src_nm,
                join_type,
                hop_name,
            )
            primary_joins, forward_when = either_way_joins(
                primary_joins, other_joins, same_node(), f"{hop_name}__way"
            )
            self._rel_step_either_way[id(rel)] = forward_when
            if rel.variable:
                self._rel_var_forward_when[rel.variable] = forward_when
        self._register_rel_via(rel.variable, primary_rm)

        # REQ-1586: a junction-backed edge emits [junction, target]; the lateral takes the first
        # table as its FROM and its condition as the correlation, the rest stay ordinary joins.
        lateral = bool(src_var and src_var in self._lateral_bound and from_expr is None)
        if lateral:
            self._clause_from_outer = self._clause
            from_expr = primary_joins[0]["table"]
            self._lateral_conditions.append(primary_joins[0]["on"])
            joins.extend(primary_joins[1:])
        else:
            joins.extend(primary_joins)

        return from_expr, joins

    def _process_rel_step(
        self,
        rel: "RelPattern",
        nodes: list,
        i: int,
        clause: MatchClause,
        from_expr: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        joins: "list[dict]",
        held_target: bool = False,
        new_source: bool = False,
        held_source: bool = False,
        replaceable: bool = False,
        clause_index: int = 0,
    ) -> "tuple[exp.Expression | None, list[dict], bool]":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Process a single relationship → update joins/from_expr.

        ``held_target``: the relationship's far end is a node the statement already holds (#303),
        which it reads as a condition between the two rows, never as a second copy of its table.
        ``new_source``: the relationship's near end is a node the statement does not hold yet,
        though it has a FROM (a later MATCH's pattern, #306): its table is joined first.
        ``held_source``: the near end is a node an earlier MATCH or an earlier hop holds.
        ``replaceable``: the FROM is the pattern's first node and nothing else the statement
        reads, which a read of every relationship replaces. ``clause_index``: the MATCH the
        pattern is a part of, within which a relationship is matched once (translator_every_rel).

        Returns (from_expr, joins, did_continue) where did_continue=True means
        caller should skip to the next rel iteration.
        """
        src_node = nodes[i]
        tgt_node = nodes[i + 1]
        src_var = src_node.variable
        tgt_var = tgt_node.variable

        if from_expr is not None and self._bound_rel_hop(
            rel, src_node, tgt_node, clause, from_expr, joins, held_target, new_source
        ):
            # A name in no joined edge is of a hop no relationship joins: it matched nothing, so
            # there is no relationship for another hop to take again.
            if rel.variable in self._joined_edge_of:
                self._match_joined_once(self._joined_edge_of[rel.variable], clause.optional, joins)
            return from_expr, joins, True

        # Variable-length hops take a different path (path_functions) and carry the full list.
        alternation = len(rel.types) > 1 and not rel.variable_length

        # Read as its own union and joined to what the statement holds (translator_every_rel),
        # not as the statement's one read of every relationship: a hop after the first, one to a
        # node already held, a self-loop, a relationship variable already bound, the first hop of
        # a pattern of several.
        joined_hop = (
            not replaceable
            or held_target
            or len(nodes) > 2
            # From a node of no one type a WITH carries: joined to the WITH's rows of one type.
            or self.carries_union(src_node)
            or self.carries_union(tgt_node)
            or bool(
                rel.variable
                and (rel.variable in self._all_rels_rel_vars or rel.variable in self._rel_var_types)
            )
        )

        def every_rel_hop(src_nm: "NodeMapping | None", tgt_nm: "NodeMapping | None"):
            return self._every_rel_hop(
                rel,
                src_node,
                tgt_node,
                clause,
                clause_index,
                from_expr,
                joins,
                held_source=held_source,
                held_target=held_target,
                replaceable=replaceable,
                src_nm=src_nm,
                tgt_nm=tgt_nm,
            )

        ends = (self._named_type(src_node), self._named_type(tgt_node))
        if self._session_hop(rel) and (  # type: ignore[attr-defined]
            len(rel.types) != 1
            or clause.optional
            or any(nm is None or nm.type_name in self._lm.label_sets for nm in ends)
            or any(nm is not None and nm.type_name in self._lm.read_as for nm in ends)
        ):
            # REQ-2176: a graph session's hop of no one type, from or to a node of no one label,
            # or of an OPTIONAL MATCH (one join, which its WHERE conditions), read from its one
            # relationships relation (path_walk). One of one type between labelled nodes joins
            # their relations, each filtered first (ephemeral.read).
            return (
                every_rel_hop(self._named_type(src_node), self._named_type(tgt_node)),
                joins,
                True,
            )
        if any(nm is not None and nm.type_name in self._lm.read_as for nm in ends):
            # REQ-2176: an end named by a label the session gave nodes of other types: its nodes'
            # relationships are those types', each read from the part of the label it is of.
            return every_rel_hop(*ends), joins, True
        if not rel.variable_length and self._reaches_several_labels(rel, *ends):
            # J198: a type that from the one labelled end reaches nodes of several labels, its
            # other end of none: every relationship of it, of each pair of labels it joins.
            return every_rel_hop(*ends), joins, True
        if any(
            held and self._is_value_node(node)
            for node, held in ((src_node, held_source), (tgt_node, held_target))
        ):
            # An end held as a node value of a union, of no one table (a type a relationship
            # would infer for it is not its table).
            return (
                every_rel_hop(self._named_type(src_node), self._named_type(tgt_node)),
                joins,
                True,
            )

        if self._stored_edges_of_unnamed_ends(rel, src_node, tgt_node) and (i == 0 or joined_hop):
            # REQ-2176: stored edges of one type between nodes the pattern names no type of: each
            # edge its own row with its own ends, as a read of every relationship reads them.
            if joined_hop:
                return every_rel_hop(None, None), joins, True
            # Read along the pattern's direction: undirected, from either end.
            from_expr = self._handle_unlabeled_rel_pattern(
                src_var,
                rel.variable,
                tgt_var,
                rel_type=rel.types[0],
                direction=rel.direction,
                path_var=clause.variable,
            )
            return from_expr, joins, True

        if len(nodes) == 2 and self._either_end_of_unnamed_ends(rel, src_node, tgt_node):
            # REQ-347: an undirected hop of a type between two node types, its ends unnamed and
            # no other hop of the pattern fixing either: each relationship is read from both its
            # ends, never only from its source. In a longer pattern the next hop types the node.
            if joined_hop:
                return every_rel_hop(None, None), joins, True
            from_expr = self._handle_unlabeled_rel_pattern(
                src_var,
                rel.variable,
                tgt_var,
                rel_type=rel.types[0],
                direction="none",
                path_var=clause.variable,
            )
            return from_expr, joins, True

        rel_mapping = self._resolve_early_rel_mapping(rel, src_node, tgt_node)
        src_nm, tgt_nm, src_nm_explicit, tgt_nm_explicit, from_expr = self._resolve_rel_node_types(
            src_node,
            tgt_node,
            rel_mapping,
            from_expr,
            backward=rel.direction == "left",
            undirected=rel.direction == "none",
        )

        # A node the outer statement holds is the outer row (#160): this statement reads its hop's
        # first table and is tied to that row by the hop's condition, never reads the node again.
        outer_row = bool(src_var and src_var in self._lateral_bound)
        if from_expr is None and src_nm is not None and not outer_row:
            from_expr = _node_table_expr(src_nm, self._node_alias(src_node, src_nm, as_source=True))

        if (held_target or new_source) and rel.variable_length:
            raise CypherTranslateError(
                "A variable-length relationship from a node a later MATCH starts at, or to a node "
                "the statement already holds, is read between labelled nodes"
            )
        if src_nm is None or tgt_nm is None:
            explicit_src = src_nm if src_nm_explicit else None
            explicit_tgt = tgt_nm if tgt_nm_explicit else None
            if (
                tgt_var
                and tgt_var in self._domain_nodes
                and rel_mapping is not None
                and not held_target
                and not new_source
                and not self._walk_beside  # type: ignore[attr-defined]
            ):
                j = self._build_domain_target_join(tgt_var, rel_mapping, src_var, src_nm, clause)
                joins.append(j)
            elif joined_hop or new_source or (self._walk_beside and rel_mapping is not None):  # type: ignore[attr-defined]
                # Beside a walk of its MATCH, a hop is told from what the walk took by its name.
                from_expr = every_rel_hop(explicit_src, explicit_tgt)
            elif rel_mapping is None:
                # An endpoint's own label holds: (n:Inquiries)-[r]->(m) reads only the
                # relationships from Inquiries, never every relationship of the model. A type
                # none of whose mappings an end may read (only on parameterized tables no label
                # names, REQ-2135) holds too: the hop matches nothing.
                from_expr = self._handle_unlabeled_rel_pattern(
                    src_var,
                    rel.variable,
                    tgt_var,
                    src_type=explicit_src.type_name if explicit_src is not None else None,
                    tgt_type=explicit_tgt.type_name if explicit_tgt is not None else None,
                    rel_type=rel.types[0] if rel.types else None,
                    direction=rel.direction,
                    path_var=clause.variable,
                )
            return from_expr, joins, True

        bidir = rel.direction == "none"
        backward = rel.direction == "left"

        if alternation:
            candidates = self._alternation_candidates(
                rel, bidir, backward, src_nm, tgt_nm, src_nm_explicit, tgt_nm_explicit
            )
        elif rel.types:
            candidates = self._resolve_typed_rel_candidates(
                rel, bidir, backward, src_nm, tgt_nm, src_nm_explicit, tgt_nm_explicit
            )
        else:
            candidates = self._one_join_per_junction(
                self._resolve_untyped_rel_candidates(bidir, backward, src_nm, tgt_nm)
            )

        joined = bool(candidates)
        if not joined:
            # No relationship of the hop joins its two ends: it is joined as any hop is, on a
            # condition no row meets, so it matches nothing (a MATCH) or binds nulls (an OPTIONAL).
            candidates = [(_no_relationship(rel, src_nm, tgt_nm), False)]

        tgt_alias = self._node_alias(tgt_node, tgt_nm, as_source=False)
        matched: exp.Expression | None = None  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        read_forward_too = False
        if not _either_way(clause, candidates):
            several = len(candidates) > 1
            chosen, bwd = self._choose(candidates)
            read_forward_too = (
                bwd
                and chosen.source_label == chosen.target_label
                and any(rm is chosen and not backwards for rm, backwards in candidates)
            )
            candidates = [(chosen, bwd)]
            if several and clause.optional:
                matched = is_there(tgt_alias, tgt_nm)
        from_before, joins_before = from_expr, len(joins)
        from_expr, joins = self._build_candidate_joins(
            rel,
            candidates,
            src_var,
            src_nm,
            tgt_nm,
            self._node_alias(src_node, src_nm, as_source=True),
            tgt_alias,
            clause,
            from_expr,
            joins,
            read_forward_too,
            joined,
        )
        # A node a WITH carries is joined by its key's real value, as its table's row is.
        held = [self._var_table.get(node.variable or "") for node in (src_node, tgt_node)]
        ends = [(row[0], row[1]) for row in held if row is not None and row[1] is not None]
        if any(nm.key_carried for _alias, nm in ends):
            for join in joins[joins_before:]:
                if join["on"] is not None:
                    node_keys.as_told(join["on"], (tgt_alias, tgt_nm), *ends)
        if new_source:
            self._join_new_source(src_node, src_nm, clause, joins, joins_before)
        if held_target:
            from_expr, held = self._held_far_end(
                rel, tgt_alias, from_before, from_expr, joins, joins_before
            )
            if matched is not None and held is not None:
                matched = held
        if matched is not None:
            self._chose_optional(matched)
        if id(candidates[0][0]) in self._alternation_types:
            self._name_alternation_types(rel, candidates[0][0], tgt_alias)
        if joined:
            _type, near, near_nm, far, far_nm, is_reversed, via = self._rel_step_endpoints[id(rel)]
            edge = JoinedEdge(
                candidates[0][0],
                (near, near_nm, far, far_nm, is_reversed),
                None if via is None else via[0],
                self._rel_step_either_way[id(rel)] if _either_way(clause, candidates) else None,
            )
            self._match_joined_once(edge, clause.optional, joins)
            if rel.variable:
                self._joined_edge_of[rel.variable] = edge
        elif rel.variable:
            self._joined_edge_of.pop(rel.variable, None)  # What the name was before a WITH.
        return from_expr, joins, False

    def _bound_rel_hop(
        self,
        rel: "RelPattern",
        src_node: "NodePattern",
        tgt_node: "NodePattern",
        clause: MatchClause,
        from_expr: "exp.Expression",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        joins: "list[dict]",
        held_target: bool,
        new_source: bool,
    ) -> bool:
        """A hop whose relationship variable an earlier MATCH bound, between labelled nodes: it is
        that relationship, never another of its type, so the hop reads no relationship. Its nodes
        are the ends the relationship already has, each joined on its key. False where the hop is
        none of these, and is read as any other."""
        name = rel.variable
        if not name or rel.variable_length or not self._is_typed_rel(name):
            return False
        near_alias, near_nm, far_alias, far_nm, is_reversed = self._rel_var_endpoints[name]
        start, end = (near_alias, near_nm), (far_alias, far_nm)
        if is_reversed:
            start, end = end, start
        # Each way the pattern may lie on the relationship: its first node's end, its second's, and
        # where a row reads the relationship that way.
        ways: list[tuple[tuple, tuple, exp.Expression | None]] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        either_way = self._rel_var_forward_when.get(name)
        if rel.direction == "none":
            ways = [(start, end, None), (end, start, None)]
        else:
            first, last = (end, start) if rel.direction == "left" else (start, end)
            if either_way is None:
                ways = [(first, last, None)]
            else:
                ways = [(first, last, either_way[0]), (last, first, either_way[1])]

        def lies(node: "NodePattern", at: tuple) -> bool:
            nm = self._named_type(node)
            return nm is None or nm.type_name == at[1].type_name

        if any(self._named_type(n) is None and n.labels for n in (src_node, tgt_node)):
            return False  # A label of several tables: its nodes are read as a union's.
        ways = [w for w in ways if lies(src_node, w[0]) and lies(tgt_node, w[1])]
        src_nm = self._named_type(src_node) or (ways[0][0][1] if ways else near_nm)
        tgt_nm = self._named_type(tgt_node) or (ways[0][1][1] if ways else far_nm)
        if any(
            w[0][1].type_name != src_nm.type_name or w[1][1].type_name != tgt_nm.type_name
            for w in ways
        ):
            return False  # A free end that is of one table one way and of another the other way.
        for node, nm in ((src_node, src_nm), (tgt_node, tgt_nm)):
            if node.variable and self._var_table.get(node.variable, (None, None))[1] is None:
                self._var_table[node.variable] = (node.variable, nm)
                self._leave_union(node.variable)
        src_alias = self._node_alias(src_node, src_nm, as_source=True)
        if src_node.variable:
            src_alias = self._var_table[src_node.variable][0]
        tgt_alias = self._node_alias(tgt_node, tgt_nm, as_source=False)

        from provisa.gql.select_builder import node_key

        def is_end(alias: str, nm: "NodeMapping", at: tuple) -> "exp.Expression | None":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            if alias == at[0]:
                return None
            # By the key's real value, which a role may read masked or not at all (as_told).
            return exp.EQ(
                this=node_keys.as_told(node_key(alias, nm), (alias, nm)),
                expression=node_keys.as_told(node_key(at[0], at[1]), (at[0], at[1])),
            )

        kinds: exp.Expression | None = None  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if rel.types:
            kind = self._rel_var_type_exprs.get(name)
            if kind is not None:
                kinds = exp.In(
                    this=kind.copy(), expressions=[exp.Literal.string(t) for t in rel.types]
                )
            elif self._rel_var_types[name] not in rel.types:
                kinds = exp.false()

        def where(with_far: bool) -> "exp.Condition":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            """The hop's condition on its first node, and with ``with_far`` on both."""
            if not ways or isinstance(kinds, exp.Boolean):
                return exp.false()
            lying = [
                exp.and_(
                    *(
                        c
                        for c in (
                            when.copy() if when is not None else None,
                            is_end(src_alias, src_nm, first),
                            is_end(tgt_alias, tgt_nm, last) if with_far else None,
                        )
                        if c is not None
                    ),
                    copy=False,
                )
                for first, last, when in ways
            ]
            held = [c.copy() for c in (kinds, self._rel_var_matched.get(name)) if c is not None]
            return exp.and_(exp.or_(*lying), *held)

        joins_before = len(joins)
        join_type = "LEFT" if clause.optional else "INNER"
        # The hop's own name: what it adds is held apart from what the relationship was read by.
        again = dataclasses.replace(rel, variable=f"{name}__again{len(joins)}")
        if new_source:
            table = _node_table_expr(src_nm, src_alias)
            joins.append({"table": table, "on": where(False), "join_type": join_type})
            joins_before += 1
        table = _node_table_expr(tgt_nm, tgt_alias)
        joins.append({"table": table, "on": where(True), "join_type": join_type})
        if held_target:
            self._held_far_end(again, tgt_alias, from_expr, from_expr, joins, joins_before)
        return True

    def _join_new_source(
        self,
        src_node: "NodePattern",
        src_nm: "NodeMapping",
        clause: MatchClause,
        joins: "list[dict]",
        joins_before: int,
    ) -> None:
        """The near end of a later MATCH's first hop (#306), joined before the hop's own joins:
        beside every row (a required MATCH), or, for an OPTIONAL one, only where the hop matches
        from it -- so a node with no such hop binds nothing, and where none has one the row is
        kept with both ends null."""
        table = _node_table_expr(src_nm, self._node_alias(src_node, src_nm, as_source=True))
        if not clause.optional:
            joins.insert(joins_before, {"table": table, "on": None, "join_type": "CROSS"})
            return
        hop = joins[joins_before:]
        body = exp.select(exp.Literal.number(1)).from_(hop[0]["table"].copy())
        for j in hop[1:]:
            body = body.join(j["table"].copy(), on=j["on"].copy(), join_type="INNER")
        body = body.where(hop[0]["on"].copy())
        joins.insert(
            joins_before, {"table": table, "on": exp.Exists(this=body), "join_type": "LEFT"}
        )

    def _held_far_end(
        self,
        rel: "RelPattern",
        tgt_alias: str,
        from_before: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        from_expr: "exp.Expression | None",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        joins: "list[dict]",
        joins_before: int,
    ) -> "tuple[exp.Expression | None, exp.Expression | None]":  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """The hop just joined, whose far end the statement already holds (#303), with that end's
        table taken back out: its condition goes on the junction the hop joined (a junction-backed
        relationship) or on the statement's WHERE (a required one). An OPTIONAL one that joins no
        table keeps a join of one row on its condition, which the OPTIONAL MATCH's WHERE
        conditions and its other hops are matched whole with (REQ-345), as any join of it; matched
        either way (either_way_joins), that join is the one of the directions it matched.

        Returns the FROM the hop leaves, and where an OPTIONAL one matched (None for any other)."""
        if from_expr is not from_before:
            # The near end is the outer statement's row: the hop's first table became the FROM,
            # its condition the correlation. An FK hop's first table is the far end itself.
            if len(joins) == joins_before:
                return from_before, None
            far = joins.pop()
            self._lateral_conditions.append(far["on"])
            return from_expr, None
        hop = joins[joins_before:]
        del joins[joins_before:]
        far = hop[-1]
        optional = far["join_type"] == "LEFT"
        matched: exp.Expression | None = None  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if far.get("junction_alias") is not None:
            junction = hop[0]
            joins.append({**junction, "on": _both(junction["on"], far["on"])})
            matched = far["on"] if optional else None
        elif not optional:
            self._held_end_conditions.append(far["on"])
        elif len(hop) > 1:
            joins.append(far)
            matched = is_bound(f"{self._hop_name(rel, tgt_alias)}__way", WAY_FORWARD)
        else:
            held = f"{self._hop_name(rel, tgt_alias)}__held"
            one = exp.select(exp.alias_(exp.Literal.number(1), "_one"))
            table = exp.alias_(exp.Subquery(this=one), alias=held, table=True)
            never = far.get("never", False)
            matched = exp.false() if never else is_bound(held, "_one")
            joins.append(
                {
                    "table": table,
                    "on": far["on"],
                    "join_type": "LEFT",
                    "one_row": True,
                    # What holds the match's WHERE and its other hops to it, and is not written:
                    # there is nothing to join (translator._apply_where_and_fold).
                    "never": never,
                    "bound": matched,
                }
            )
        if matched is not None:
            self._rel_step_matched[id(rel)] = matched
            if rel.variable:
                self._rel_var_matched[rel.variable] = matched
        return from_expr, matched

    def _one_join_per_junction(self, candidates: "list[tuple]") -> "list[tuple]":
        """An untyped hop's candidates, the types that are rows of one junction (told apart by its
        type column, between the same ends the same way round) made one join of every row of that
        junction: an untyped relationship is any row, of a declared type or not."""
        out: list[tuple] = []
        at: dict[tuple, int] = {}
        for rm, bwd in candidates:
            via = rm.via
            if via is None or not via.type_column or via.type_value is None:
                out.append((rm, bwd))
                continue
            shape = (rm.source_label, rm.target_label, rm.join_source_column)
            shape += (rm.join_target_column, via.catalog_name, via.schema_name, via.table_name)
            shape += (via.source_columns, via.target_columns, via.type_column, bwd)
            if shape in at:
                combined = out[at[shape]][0]
            else:
                combined = dataclasses.replace(
                    rm, via=dataclasses.replace(via, type_value=None, type_values=())
                )
                at[shape] = len(out)
                out.append((combined, bwd))
                # type(r) is the type its row's discriminator names (_name_alternation_types).
                self._alternation_types[id(combined)] = {}
            self._alternation_types[id(combined)][via.type_value] = rm.rel_type
        return out

    def _declares(self, rel_type: str) -> bool:
        return rel_type in self._lm.aliases or rel_type in self._lm.relationships

    def _alternation_candidates(
        self,
        rel: "RelPattern",
        bidir: bool,
        backward: bool,
        src_nm: "NodeMapping",
        tgt_nm: "NodeMapping",
        src_nm_explicit: bool,
        tgt_nm_explicit: bool,
    ) -> "list[tuple]":
        """``[r:A|B]`` on one hop: a relationship of any of its types. Types that are rows of one
        junction, told apart by its type column, between the same two ends the same way round, are
        one join of that junction whose type column holds any of their values. Any others are each
        a candidate, read as the relationships of one type are (_choose): a row per relationship,
        and under OPTIONAL MATCH one row of nulls for a node with none of any type. A type no
        relationship of the model is, is refused by name."""
        undeclared = [t for t in rel.types if not self._declares(t)]
        if undeclared:
            raise _undeclared_types(rel, undeclared)
        found = []
        for rel_type in dict.fromkeys(rel.types):
            found.extend(
                self._resolve_typed_rel_candidates(
                    dataclasses.replace(rel, types=[rel_type]),
                    bidir,
                    backward,
                    src_nm,
                    tgt_nm,
                    src_nm_explicit,
                    tgt_nm_explicit,
                )
            )
        mappings = [rm for rm, _ in found]
        shared = {
            (
                rm.source_label,
                rm.target_label,
                rm.join_source_column,
                rm.join_target_column,
                rm.via.catalog_name,
                rm.via.schema_name,
                rm.via.table_name,
                rm.via.source_columns,
                rm.via.target_columns,
                rm.via.type_column,
            )
            if rm.via is not None and rm.via.type_column and rm.via.type_value
            else None
            for rm in mappings
        }
        if None in shared or len(shared) != 1 or len({bwd for _, bwd in found}) != 1:
            return found
        primary = mappings[0]
        assert primary.via is not None
        values = tuple(rm.via.type_value for rm in mappings if rm.via is not None)
        combined = dataclasses.replace(
            primary, via=dataclasses.replace(primary.via, type_values=values)
        )
        self._alternation_types[id(combined)] = {
            rm.via.type_value: rm.rel_type for rm in mappings if rm.via is not None
        }
        return [(combined, found[0][1])]

    def _name_alternation_types(
        self, rel: "RelPattern", combined: "RelationshipMapping", tgt_alias: str
    ) -> None:
        """An alternation's type(r) is the type its row's discriminator names. An untyped hop's
        row of a type no relationship declares (its junction read whole) is named by its stored
        value: it has no declared name."""
        via = combined.via
        assert via is not None and via.type_column is not None
        column = via_column(
            via_alias_for(combined, self._hop_name(rel, tgt_alias)), via.read_as(via.type_column)
        )
        whole = via.type_value is None and not via.type_values
        named = exp.Case(
            this=column,
            ifs=[
                exp.If(this=exp.Literal.string(value), true=exp.Literal.string(rel_type))
                for value, rel_type in self._alternation_types[id(combined)].items()
            ],
            default=column.copy() if whole else None,
        )
        if rel.variable:
            self._rel_var_type_exprs[rel.variable] = named
        step = self._rel_step_endpoints.get(id(rel))
        if step is not None:
            self._rel_step_endpoints[id(rel)] = (named, *step[1:])

    def _name_clause_joins(
        self,
        clauses: list[MatchClause],
        starts: list[int],
        from_expr: exp.Expression | None,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        joins: list[dict],
    ) -> None:
        """Name the joins of each clause, by its place: ``starts`` is where each one's begin. A
        statement's opening OPTIONAL MATCH joins its first node too (_optional_start)."""
        for at, (start, end) in enumerate(pairwise([*starts, len(joins)])):
            names = {_join_alias(j["table"]) for j in joins[start:end]}
            if at == 0 and clauses[0].optional and from_expr is not None:
                names.add(_join_alias(from_expr))
            self._clause_aliases[at] = {name for name in names if name is not None}

    # complexity-gate: allow-cc=54 reason="relocated verbatim from translator.py; CC is the per-MATCH-clause FROM/JOIN assembly dispatch (first-node vs rel-step vs standalone vs domain-union across optional/varlen/lateral cases); decomposition is separately-tracked debt"
    def _build_from_joins(
        self, match_clauses: list[MatchClause]
    ) -> tuple[exp.Expression, list[dict]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Process MATCH clauses → (from_expr, [join_dict])."""
        from_expr: exp.Expression | None = None  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        joins: list[dict] = []
        rel_mapping: RelationshipMapping | None = None
        tgt_nm: NodeMapping | None = None
        self._held_end_conditions = []
        clause_index = 0

        # Where each clause's joins start among them all (_name_clause_joins).
        starts: list[int] = []
        # The last MATCH to name each relationship variable.
        bound_by: dict[str, int] = {}

        for clause in match_clauses:
            self._clause = len(starts)
            starts.append(len(joins))
            if not clause.continues:
                clause_index += 1
                self._start_every_rel_match()
                self._start_walks_apart(match_clauses, self._clause)  # type: ignore[attr-defined]
            self._start_every_rel_clause()
            clause = self._walk_named_apart(clause, from_expr is not None)  # type: ignore[attr-defined]
            if isinstance(clause.pattern, TriplePattern):
                if from_expr is None:
                    raise CypherTranslateError(
                        "A variable predicate follows the node pattern that binds its subject"
                    )
                joins.extend(self._translate_triple(clause, clause.pattern))
                continue
            if isinstance(clause.pattern, PathFunction):
                held = self._held_before_walk()  # type: ignore[attr-defined]
                self._hold_walk_ends(  # type: ignore[attr-defined]
                    clause.pattern.pattern.nodes, set(self._var_table), from_expr, joins
                )
                pf_from, pf_joins = self._translate_path_function(clause)
                if from_expr is None:
                    from_expr = pf_from
                else:
                    self._read_walk_start(  # type: ignore[attr-defined]
                        pf_from, held, clause.optional, joins
                    )
                joins.extend(pf_joins)
                self._hold_walk_apart(clause.optional, joins)  # type: ignore[attr-defined]
                continue

            pattern = clause.pattern
            nodes = pattern.nodes
            rels = pattern.rels
            if len(rels) == 1 and rels[0].variable_length and rels[0].direction == "left":
                # (a)<-[*..n]-(b) is (b)-[*..n]->(a): lowered from the node the arrow leaves (#151).
                nodes = list(reversed(nodes))
                rels = [dataclasses.replace(rels[0], direction="right")]

            joined = {v for v in (n.variable for n in nodes) if v and v in self._var_table}
            if (
                from_expr is not None
                and len(rels) == 1
                and not rels[0].variable_length
                and rels[0].path is None
                and nodes[0].variable not in joined
                and nodes[-1].variable in joined
            ):
                # Written from its new end to a node the statement holds: read from the held one.
                nodes = list(reversed(nodes))
                flipped = {"right": "left", "left": "right"}.get(rels[0].direction, "none")
                rels = [dataclasses.replace(rels[0], direction=flipped)]
            # A later MATCH's pattern from a node the statement does not hold yet (#306).
            first = nodes[0].variable if nodes else None
            new_start = (
                from_expr is not None
                and bool(rels)
                and first not in joined
                and first not in self._lateral_bound
            )
            # The nodes this pattern's hops have placed so far: a cycle returns to one.
            placed = set(joined)
            if nodes and nodes[0].variable:
                placed.add(nodes[0].variable)
            for node in nodes:
                self._register_node(node)

            # The pattern's first node read as the statement's FROM, all it reads yet: a read of
            # every relationship from it replaces it.
            own_first = None
            if nodes and not rels and not nodes[0].variable and not nodes[0].labels:
                # MATCH (): every node, as (n) is, read under a name of its own.
                anon = f"_anon_node{len(self._var_table)}"
                nodes = [dataclasses.replace(nodes[0], variable=anon)]
                self._register_node(nodes[0])
            if from_expr is None and nodes:
                new_from = self._build_first_node_from(nodes[0])
                if new_from is not None:
                    from_expr = own_first = new_from
            elif from_expr is not None and nodes and not rels:
                if nodes[0].variable in joined and not nodes[0].labels:
                    # MATCH (a) ... MATCH (a): a node an earlier pattern placed is that node,
                    # never a second read of its table under the same name.
                    j = None
                else:
                    j = self._build_standalone_node_join(nodes[0].variable, clause)
                if j is not None:
                    joins.append(j)

            if self._session_chain(rels):  # type: ignore[attr-defined]
                # REQ-348, REQ-2176: a session's pattern of several hops, variable-length ones
                # among them, read hop by hop (path_walk).
                from_expr = self._translate_session_chain(  # type: ignore[attr-defined]
                    clause,
                    nodes,
                    rels,
                    joined,
                    from_expr,
                    own_first,
                    joins,
                    clause_index,
                    CypherTranslateError,
                )
                continue
            for i, rel in enumerate(rels):
                if i + 1 >= len(nodes):
                    break
                if rel.path is not None:
                    if len(rels) > 1:
                        raise CypherTranslateError(
                            "A path expression is the one relationship of its pattern; join "
                            "further patterns through their shared nodes"
                        )
                    joins.extend(self._translate_path_expr(clause, nodes, rel, joined))
                    break
                if rel.variable_length:
                    if len(rels) > 1:
                        raise CypherTranslateError(
                            "Variable-length patterns (e.g. [*..5]) cannot be mixed with other "
                            "relationships in the same MATCH. Use a separate MATCH clause or "
                            "wrap the full pattern: MATCH p = allPaths((a)-[*..5]->(b)) RETURN p"
                        )
                    # A relationship variable (``[r*]``) is the relationships of the path its
                    # walk takes: with no path variable of its own the path is held under a name
                    # no statement can write, so ``r`` reads its steps all the same.
                    path_variable = clause.variable
                    # A list of relationships a WITH carries is read as carried (REQ-348).
                    carried = self._walks_carried_list(rel)  # type: ignore[attr-defined]
                    if rel.variable and not path_variable and not carried:
                        path_variable = f"{_WALK_OF}{rel.variable}"
                    pf_clause = MatchClause(
                        pattern=PathFunction(
                            func_name="allpaths",
                            # The pattern as written: the walk starts from the node the arrow
                            # leaves (_extract_path_nodes), and its path reads in the pattern's
                            # order (_in_pattern_order).
                            pattern=PathPattern(nodes=pattern.nodes, rels=pattern.rels),
                        ),
                        variable=path_variable,
                        optional=clause.optional,
                    )
                    if rel.variable and path_variable and not carried:
                        self._varlen_rel_vars[rel.variable] = path_variable
                    self._hold_walk_ends(  # type: ignore[attr-defined]
                        pattern.nodes, joined, from_expr, joins
                    )
                    pf_from, pf_joins = self._translate_path_function(pf_clause, joined)
                    if from_expr is None or from_expr is own_first:
                        # The path reads its own start (REQ-348): the end it walks from, which
                        # is not the first node when that one is free.
                        from_expr = pf_from
                    else:
                        self._read_walk_start(  # type: ignore[attr-defined]
                            pf_from, joined | self._lateral_bound, clause.optional, joins
                        )
                    joins.extend(pf_joins)
                    self._hold_walk_apart(clause.optional, joins)  # type: ignore[attr-defined]
                    break
                if rel.variable and bound_by.get(rel.variable) == clause_index:
                    raise CypherTranslateError(
                        f"Relationship variable {rel.variable!r} names two relationships of one "
                        "MATCH, which matches each relationship once: give each a name of its own"
                    )
                if rel.variable:
                    bound_by[rel.variable] = clause_index
                far_var = nodes[i + 1].variable
                if new_start and clause.optional and len(rels) > 1:
                    raise CypherTranslateError(
                        "An OPTIONAL MATCH starting at a node the statement does not hold yet "
                        "is read one relationship at a time; start it at a node already matched"
                    )
                from_expr, joins, did_continue = self._process_rel_step(
                    rel,
                    nodes,
                    i,
                    clause,
                    from_expr,
                    joins,
                    held_target=far_var in placed,
                    new_source=new_start and i == 0,
                    held_source=i > 0 or (bool(nodes[i].variable) and nodes[i].variable in joined),
                    replaceable=i == 0 and (from_expr is None or from_expr is own_first),
                    clause_index=clause_index,
                )
                if far_var:
                    placed.add(far_var)
                if did_continue:
                    continue
                # Capture rel_mapping and tgt_nm for path var registration below
                rel_mapping = self._resolve_early_rel_mapping(rel, nodes[i], nodes[i + 1])
                tgt_var = nodes[i + 1].variable
                tgt_nm = self._var_table.get(tgt_var, (None, None))[1] if tgt_var else None

            self._group_every_rel_clause(clause, joins)

            if clause.variable and nodes:
                _first = nodes[0]
                _last = nodes[-1]
                if _first.variable:
                    _path_src_alias = _first.variable
                elif rels and rel_mapping is not None:
                    _src_nm_for_path = self._lm.nodes.get(rel_mapping.source_label)
                    _path_src_alias = (
                        _src_nm_for_path.table_name
                        if _src_nm_for_path
                        else rel_mapping.source_label.lower()
                    )
                else:
                    _path_src_alias = ""
                if _last.variable:
                    _path_tgt_alias = _last.variable
                elif rels and tgt_nm is not None:
                    _path_tgt_alias = tgt_nm.table_name
                elif rels and rel_mapping is not None:
                    _tgt_nm_for_path = self._lm.nodes.get(rel_mapping.target_label)
                    _path_tgt_alias = (
                        _tgt_nm_for_path.table_name
                        if _tgt_nm_for_path
                        else rel_mapping.target_label.lower()
                    )
                else:
                    _path_tgt_alias = ""
                # A variable-length pattern's path function has recorded whether it recurses
                # (#309: its length reads the walk's hop count); a fixed path does not.
                recursive = self._path_vars.get(clause.variable, ("", "", False))[2]
                self._path_vars[clause.variable] = (_path_src_alias, _path_tgt_alias, recursive)
                if (
                    rels
                    and clause.variable not in self._path_steps
                    and not any(r.variable_length for r in rels)
                ):
                    _step_nodes: list[tuple[str, NodeMapping]] = []
                    _step_edges: list[tuple] = []
                    _step_ways: list[EitherWay | None] = []
                    _seen_aliases: set[str] = set()

                    def _add_step_node(_alias: str, _nm: "NodeMapping | None") -> None:
                        if _nm and _alias and _alias not in _seen_aliases:
                            _seen_aliases.add(_alias)
                            _step_nodes.append((_alias, _nm))

                    for _node in nodes:
                        if _node.variable:
                            _node_info = self._var_table.get(_node.variable)
                            if _node_info and _node_info[1]:
                                _add_step_node(_node_info[0], _node_info[1])
                    for _rel in rels:
                        # Prefer captured per-step endpoints — covers anonymous nodes and
                        # unnamed relationships that have no variable to look up.
                        _ep = self._rel_step_endpoints.get(id(_rel))
                        if _ep is not None:
                            _rt, _sa, _snm, _ta, _tnm, _rev, _via = _ep
                            _add_step_node(_sa, _snm)
                            _add_step_node(_ta, _tnm)
                            _step_edges.append(_ep)
                            _step_ways.append(self._rel_step_either_way.get(id(_rel)))
                        elif _rel.variable and _rel.variable in self._rel_var_endpoints:
                            _vep = self._rel_var_endpoints[_rel.variable]
                            _sa, _snm, _ta, _tnm, _rev = _vep
                            _rt = self._rel_var_types.get(_rel.variable, "")
                            _add_step_node(_sa, _snm)
                            _add_step_node(_ta, _tnm)
                            _step_edges.append(
                                (
                                    _rt,
                                    _sa,
                                    _snm,
                                    _ta,
                                    _tnm,
                                    _rev,
                                    self._rel_var_via.get(_rel.variable),  # REQ-1586
                                )
                            )
                            _step_ways.append(self._rel_var_forward_when.get(_rel.variable))
                    if _step_nodes or _step_edges:
                        self._path_steps[clause.variable] = (_step_nodes, _step_edges)
                        if clause.optional:
                            self._optional_paths[clause.variable] = [
                                self._rel_step_matched[id(r)]
                                for r in rels
                                if id(r) in self._rel_step_matched
                            ]
                        if any(_step_ways):
                            self._path_step_either_way[clause.variable] = _step_ways

        self._name_clause_joins(match_clauses, starts, from_expr, joins)
        if from_expr is None and self._lateral_bound and not joins:
            # Every node matched is the outer statement's row (#160): this statement reads that
            # one row and no table of its own.
            from_expr = cast(
                "exp.Expression",
                exp.alias_(
                    exp.Subquery(this=exp.select(exp.alias_(exp.Literal.number(1), "one"))),
                    alias="_outer_row",
                ),
            )
        if from_expr is None:
            raise CypherTranslateError("No MATCH clause produced a FROM table")

        return from_expr, joins
