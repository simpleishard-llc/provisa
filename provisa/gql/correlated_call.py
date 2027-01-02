# Copyright (c) 2026 Kenneth Stott
# Canary: 2d9f5b3c-7a1e-4c8d-6f2b-9e4a1c7d3b5f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""CALL { } subquery translation mixin (REQ-573, REQ-2168).

What a body returns goes on in the statement as what a WITH carries does: a stage (a CTE) of each
row the statement held beside each row the body answers for it. So a node, relationship or path a
body returns is read, matched and returned after it as one a WITH carries.

- A body the statement opens with, no UNION, is the statement's own clauses, its RETURN a WITH.
- Any other is a subquery of its stage: a LATERAL one where it imports variables, which goes on
  from its row of the stage before it as from a WITH of those variables. Each node, relationship
  and path of a UNION is its one JSON value, whatever each part reads it from.
- A body of labelled hops from the nodes it imports, returning values alone right before the
  RETURN, reads the statement's own tables, beside its joins (REQ-573):
      CROSS JOIN LATERAL (SELECT n."prop" AS n_prop FROM tbl AS n WHERE x."pk" = n."fk") AS _call0

Mixed into _Translator.
"""

# Requirements: REQ-573, REQ-2168

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

import sqlglot.expressions as exp

from provisa.gql import node_keys
from provisa.gql.expr_ast import CypherExpr, FunctionCall, Index, Paren, Variable
from provisa.gql.ir import (
    CallSubquery,
    CypherAST,
    MatchStep,
    PathFunction,
    PathPattern,
    ReturnItem,
    WithClause,
)
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator_types import CUT_COLUMN, CypherTranslateError, GraphVarKind

if TYPE_CHECKING:
    from provisa.gql.translator import _Translator


def _all_optional(call: CallSubquery) -> bool:
    """Whether every MATCH of ``call``'s body is OPTIONAL."""
    matches = [
        m for step in call.body.pipeline if isinstance(step, MatchStep) for m in step.matches
    ]
    return bool(matches) and all(m.optional for m in matches)


def _aggregates(lateral: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether the lateral's body aggregates its rows into one (a collect, a count, ...)."""
    select = lateral.find(exp.Select)
    if select is None:
        return False
    return any(
        isinstance(n, exp.AggFunc)
        or (isinstance(n, exp.Anonymous) and n.name.lower() in _AGGREGATES)
        for e in select.expressions
        for n in e.walk()
    )


# The aggregates a lowered body names as plain calls (expr_visitor builds ARRAY_AGG by name).
_AGGREGATES = frozenset({"array_agg", "count", "sum", "avg", "min", "max"})


#: The functions that answer a node or relationship of what they are given.
_ELEMENT_OF = frozenset({"startnode", "endnode", "head", "last", "coalesce"})

#: What a returned graph column is, where its expression names no one kind.
_KIND_OF = {
    GraphVarKind.NODE: "node",
    GraphVarKind.EDGE: "rel",
    GraphVarKind.PATH: "path",
    GraphVarKind.PASSTHROUGH: "element",
    GraphVarKind.ELEMENT: "element",
}

#: What a body's translation, going on from the statement's variables, holds of its own.
_OF_ITS_OWN = (
    "_ast",
    "_param_order",
    "_param_seen",
    "_graph_vars",
    "_recursive_ctes",
    "_cut_checks",
    "_answered",
    "_stage_orders",
    "_stage_prefix",
    "_one_shape",
    "_answers",
    "_all_rels_name",
    "_all_rels_alias",
    "_call_of",
    "_call_items",
    "_call_elements",
    "_call_parts",
    "_typed_stages",
)


def _may_be_element(expr: CypherExpr) -> bool:
    """Whether ``expr`` may be a node, relationship or path, by how it is written."""
    while isinstance(expr, Paren):
        expr = expr.inner
    if isinstance(expr, FunctionCall):
        return expr.name.lower() in _ELEMENT_OF
    return isinstance(expr, (Variable, Index))


def _paths(steps: list) -> list[PathPattern] | None:
    """The patterns of ``steps``' MATCHes; None where one is no plain path."""
    found = [m.pattern for s in steps if isinstance(s, MatchStep) for m in s.matches]
    paths = [p for p in found if isinstance(p, PathPattern)]
    return paths if len(paths) == len(found) else None


def union_imports(part: CypherAST) -> tuple[list[str], CypherAST]:
    """The variables a later part of a body's UNION imports, by the WITH of bare variables it
    opens with, and the part after that WITH."""
    first = part.pipeline[0] if part.pipeline else None
    if (
        not isinstance(first, WithClause)
        or part.steps[0] is not first
        or first != WithClause(items=first.items)
        or any(not isinstance(i.expression, Variable) or i.alias for i in first.items)
    ):
        return [], part
    calls = [replace(c, at=None if c.at is None else c.at - 1) for c in part.call_subqueries]
    names = [cast(Variable, i.expression).name for i in first.items]
    return names, replace(part, pipeline=part.pipeline[1:], call_subqueries=calls)


def _of_whole_rows(body: CypherAST) -> bool:
    """Whether what ``body`` answers is its rows put together, not a WITH's: a UNION's, or the
    shortest path's, which its ORDER BY and LIMIT pick."""
    return bool(body.union_parts) or any(
        isinstance(m.pattern, PathFunction) for m in body.match_clauses
    )


def _items(names: list[str]) -> list[ReturnItem]:
    return [ReturnItem(Variable(n), name=n) for n in names]


def _as_with(body: CypherAST) -> WithClause:
    """What ``body`` answers, as a WITH into the statement it stands in."""
    returned = body.return_clause
    if returned is None:
        raise CypherTranslateError("A CALL { } subquery ends with a RETURN: CALL { ... RETURN n }")
    return WithClause(
        items=returned.items,
        order_by=body.order_by,
        skip=body.skip,
        limit=body.limit,
        distinct=returned.distinct,
        nodes_apart=True,
    )


class CorrelatedCallMixin:  # REQ-573, REQ-2168
    """Mixin for _Translator: translates CALL { } subqueries."""

    _ast: CypherAST
    _lm: CypherLabelMap
    _params: dict
    _var_table: dict
    _cte_sources: set
    _call_var_to_lateral: dict
    _param_order: list
    _param_seen: set
    _cut_checks: list
    _one_shape: bool
    _nodes_apart: bool
    _stage_prefix: str
    _first_stages: list
    #: Of a CALL { } body's translation: the statement it stands in, and the stage before it there.
    _call_of: "tuple[_Translator, str | None] | None" = None
    #: Whether the body being read goes on from the statement's row (it imports variables).
    _call_lateral: bool = False
    #: What the body returns; each graph element among it, by its name: what each part of its
    #: UNION returns it as, and the node types it is drawn from.
    _call_items: list[ReturnItem] = []
    _call_elements: dict[str, tuple[set[str], list[str]]] = {}
    #: How many later parts of the body's UNION have been read.
    _call_parts: int = 0

    # -- where each CALL is read ------------------------------------------------------------- #

    def _calls_beside_return(self) -> list[tuple[int, CallSubquery]]:
        """The CALLs read beside the RETURN's own joins, each with its place among the
        statement's: the last ones, as far as each reads the statement's tables."""
        calls, steps = self._ast.call_subqueries, self._ast.steps
        beside: list[tuple[int, CallSubquery]] = []
        for n in range(len(calls) - 1, -1, -1):
            if steps[-1] is not calls[n]:
                break
            steps = steps[:-1]
            beside.insert(0, (n, calls[n]))
        if any(isinstance(s, (WithClause, CallSubquery)) for s in steps):
            return []
        return beside if all(self._reads_tables(call, steps) for _, call in beside) else []

    def _reads_tables(self, call: CallSubquery, before: list) -> bool:
        """Whether ``call``'s body goes on from the tables the clauses ``before`` it read: each
        variable it imports is a node of one label there, each hop it takes is of one type to a
        labelled node, and what it returns is no graph element."""
        body = call.body
        if not call.imported_vars or body.union_parts or body.call_subqueries:
            return False
        if body.return_clause is None or not all(isinstance(s, MatchStep) for s in body.pipeline):
            return False
        if any(_may_be_element(i.expression) for i in body.return_clause.items):
            return False
        outer, inner = _paths(before), _paths(body.pipeline)
        if not outer or not inner:
            return False
        labelled = {
            n.variable
            for p in outer
            for n in p.nodes
            if n.labels and self._resolve_node_type(n.labels)[0] is not None  # type: ignore[attr-defined]
        }
        imported = set(call.imported_vars)
        return imported <= labelled and all(
            p.nodes[0].variable in imported
            and all(n.variable in imported or n.labels for n in p.nodes)
            and all(len(r.types) == 1 and not r.variable_length and r.path is None for r in p.rels)
            for p in inner
        )

    def _call_steps(self) -> list:
        """The statement's clauses, less the CALLs read beside its RETURN."""
        beside = [call for _, call in self._calls_beside_return()]
        return [s for s in self._ast.steps if not any(s is c for c in beside)]

    def _opened(self, ast: CypherAST) -> CypherAST:
        """``ast`` with a body it opens with read as clauses of its own."""
        steps = ast.steps
        while not self._first_stages and steps and isinstance(steps[0], CallSubquery):
            call = steps[0]
            if call.imported_vars or _of_whole_rows(call.body):
                break
            steps = [*call.body.steps, _as_with(call.body), *steps[1:]]
        pipeline: list = []
        calls: list[CallSubquery] = []
        for step in steps:
            if isinstance(step, CallSubquery):
                calls.append(replace(step, at=len(pipeline)))
            else:
                pipeline.append(step)
        return replace(ast, pipeline=pipeline, call_subqueries=calls)

    # -- a CALL as a stage ------------------------------------------------------------------- #

    def _call_stage(self, call: CallSubquery, carried: str | None, name: str) -> exp.Select:
        """The stage ``name``: the rows of the stage ``carried`` beside those ``call`` answers for
        each. This translation then knows of what it returns what the body's does."""
        names = call.returned
        held = sorted(set(names) & self._cte_sources)
        if held:
            raise CypherTranslateError(
                f"CALL {{ }} returns {', '.join(held)}, which the statement already binds: "
                f"return it under another name (RETURN {held[0]} AS other)"
            )
        self._call_lateral = False
        rows, reader = self._call_rows(call, carried, name)
        self._nodes_apart = reader._nodes_apart = True
        self._update_var_table_for_with(_items(sorted(self._cte_sources)), name)  # type: ignore[attr-defined]
        reader._update_var_table_for_with(reader._call_items, name)
        self._know(reader, set(names))
        for key, (kinds, types) in reader._call_elements.items():
            self._hold_value(key, kinds, types, name)
        cut = f"{name}{CUT_COLUMN}"
        if any(e.alias_or_name == cut for e in rows.expressions):
            # REQ-348: a walk of the body cut at the depth limit is the statement's.
            self._cut_checks.append(
                exp.Exists(
                    this=exp.select(exp.Literal.number(1))
                    .from_(exp.Table(this=exp.to_identifier(name)))
                    .where(exp.EQ(this=exp.column(cut), expression=exp.Literal.number(1)))
                )
            )
        if carried is None:
            return rows
        alias = f"{name}_call"
        body: exp.Expr = exp.Subquery(this=rows)
        if self._call_lateral:
            body = exp.Lateral(outer=False, view=False, this=body)
        return (
            exp.select(
                *(exp.Column(this=exp.Star(), table=exp.to_identifier(t)) for t in (carried, alias))
            )
            .from_(exp.Table(this=exp.to_identifier(carried)))
            .join(exp.alias_(body, alias, table=True), join_type="CROSS")
        )

    def _call_rows(
        self, call: CallSubquery, carried: str | None, name: str
    ) -> "tuple[exp.Select, _Translator]":
        """What ``call``'s body answers, and the translation that read it."""
        body = call.body
        if _of_whole_rows(body):
            reader = self._body_reader(body, call.imported_vars, carried, name)
            reader._one_shape = any(not is_all for _, is_all in body.union_parts)
            returned = _as_with(body).items
            reader._call_items, reader._call_elements = returned, {}
            union = reader._statement()
            reader._note_elements(reader, returned)
            return self._union_rows(union, reader, name), reader
        form = replace(
            body,
            pipeline=[*body.pipeline, _as_with(body)],
            call_subqueries=[
                replace(c, at=len(body.pipeline) if c.at is None else c.at)
                for c in body.call_subqueries
            ],
            return_clause=None,
            order_by=[],
            skip=None,
            limit=None,
        )
        reader = self._body_reader(form, call.imported_vars, carried, name)
        reader._call_items, reader._call_elements = _items(call.returned), {}
        rows = reader._statement()
        if reader._cut_checks:
            cut = exp.alias_(reader._cut_column().this, f"{name}{CUT_COLUMN}")
            read = exp.select(exp.Star(), cut)
            read.set("with_", rows.args.get("with_"))
            rows.set("with_", None)
            rows = read.from_(exp.alias_(exp.Subquery(this=rows), alias="_rows", table=True))
        return cast(exp.Select, rows), reader

    def _union_rows(
        self, union: "exp.Select | exp.Union", reader: "_Translator", name: str
    ) -> exp.Select:
        """The rows of a body put together (_of_whole_rows), each node, relationship and path its one JSON value, a
        relationship's properties beside it (as a WITH carries it)."""
        from provisa.gql.graph_rewriter import apply_graph_rewrites
        from provisa.gql.translator import _answered_names
        from provisa.gql.translator_helpers import edge_properties_column, edge_type_column

        built = apply_graph_rewrites(union, reader._graph_vars, self._lm)
        columns: list[exp.Expr] = []
        for held in _answered_names(built):
            read = exp.column(held.copy(), table="_parts")
            if held.name == CUT_COLUMN:
                columns.append(exp.alias_(read, f"{name}{CUT_COLUMN}"))
                continue
            columns.append(exp.alias_(read, held.name, quoted=True))
            if held.name in reader._call_elements:
                path = exp.Literal.string("$.properties")
                properties = exp.Anonymous(this="JSON_EXTRACT", expressions=[read.copy(), path])
                beside = edge_properties_column(held.name)
                columns.append(exp.alias_(properties, beside, quoted=True))
                kind = exp.Anonymous(
                    this="JSON_EXTRACT_SCALAR",
                    expressions=[read.copy(), exp.Literal.string("$.type")],
                )
                columns.append(exp.alias_(kind, edge_type_column(held.name), quoted=True))
        return exp.select(*columns).from_(
            exp.alias_(exp.Subquery(this=built), alias="_parts", table=True)
        )

    def _know(self, reader: "_Translator", names: set[str]) -> None:
        """Hold of each variable in ``names`` what ``reader`` does, and nothing held before."""

        def named(key: Any) -> bool:
            # A map's keys are held by the column of each (translator_types.map_key_column).
            return isinstance(key, str) and (key in names or key.split(".#")[0] in names)

        for held, theirs in vars(reader).items():
            if held in _OF_ITS_OWN:
                continue
            # What translator_every_rel records of its hops is empty until it reads one.
            if isinstance(theirs, dict):
                mine = getattr(self, held, {})
                kept = {k: v for k, v in mine.items() if not named(k)}
                setattr(self, held, kept | {k: v for k, v in theirs.items() if named(k)})
            elif isinstance(theirs, set):
                mine = getattr(self, held, set())
                kept = {k for k in mine if not named(k)}
                setattr(self, held, kept | {k for k in theirs if named(k)})
        mappings = self._all_rels_mappings  # type: ignore[attr-defined]
        mappings.extend(m for m in reader._all_rels_mappings if m not in mappings)

    def _hold_value(self, key: str, kinds: set[str], types: list[str], cte: str) -> None:
        """Know ``key``, a column of a body's UNION, as the JSON value the stage ``cte`` carries:
        a node, relationship or path, as each of its parts returns it (``kinds``)."""
        t = cast("_Translator", self)
        for held in (t._split_carried, t._union_columns, t._element_vars, t._all_rels_ends):
            held.pop(key, None)
        for held in (t._all_rels_rel_vars, t._all_rels_node_vars, t._carried_paths, t._of_any_kind):
            held.discard(key)
        t._var_table[key] = (cte, None)
        t._cte_sources.add(key)
        if kinds == {"path"}:
            t._carried_paths.add(key)
            return
        t._passthrough_vars.add(key)
        t._all_rels_var_alias[key] = cte
        if kinds == {"rel"}:
            t._all_rels_rel_vars.add(key)
            return
        # A column of several kinds is read as its JSON says, as an item of a path's elements is.
        t._all_rels_node_vars.add(key)
        if kinds != {"node"}:
            t._of_any_kind.add(key)
        t._all_rels_ends[key] = types

    def _note_elements(self, part: "_Translator", items: list[ReturnItem]) -> None:
        """Note what each graph element among the ``items`` a ``part`` of this body returns is."""
        for item in items:
            name, expr = item.alias or item.name.strip(), item.expression
            bare = expr.name if isinstance(expr, Variable) else None
            kind = part._element_kind(bare) if bare is not None else part._element_item_kind(expr)
            kind = kind or _KIND_OF.get(part._graph_vars.get(name, GraphVarKind.MAP))
            if kind is None:
                continue
            kinds, types = self._call_elements.setdefault(name, (set(), []))
            kinds.add(kind)
            drawn = part._element_types(bare) if bare is not None else part._endpoint_types(expr)
            types.extend(t for t in drawn if t not in types)

    def _reads(self) -> list[CypherAST]:
        """The statement, and those a CALL { } body stands in, which read what it returns."""
        around = self._call_of[0]._reads() if self._call_of is not None else []
        return [self._ast, *around]

    # -- the body's own translation ---------------------------------------------------------- #

    def _body_reader(
        self, body: CypherAST, imported: list[str], carried: str | None, name: str
    ) -> "_Translator":
        """The translation of ``body``, going on from this statement's row of the stage
        ``carried`` as from a WITH of the variables it ``imported``."""
        from provisa.gql.translator import _null_bound_matches, _Translator

        reader = _Translator(_null_bound_matches(body), self._lm, self._params)
        # One statement, one numbering of its parameters.
        reader._param_order, reader._param_seen = self._param_order, self._param_seen
        reader._all_rels_name = self._embedded_rels_name()  # type: ignore[attr-defined]
        reader._stage_prefix = f"{name}_"
        reader._one_shape = self._one_shape
        reader._call_of = (cast("_Translator", self), carried)
        if not imported:
            return reader
        unbound = [n for n in imported if n not in self._cte_sources]
        if unbound:
            raise CypherTranslateError(
                f"CALL {{ WITH {', '.join(imported)} ... }}: the statement binds no "
                f"{', '.join(unbound)} before it"
            )
        self._call_lateral = True
        own = {held: getattr(reader, held) for held in _OF_ITS_OWN}
        vars(reader).update(self._state())  # type: ignore[attr-defined]
        vars(reader).update(own)
        items, first = _items(imported), f"{name}_in"
        reader._nodes_apart = True
        split = {key: cte for key, (cte, _) in reader._split_carried.items()}
        row = exp.select(*reader._build_with_select_items(items))
        for column in row.find_all(exp.Column):
            key = column.table
            if key in split:
                # A node the stage carries is its columns there, "a.id".
                column.set("this", node_keys.identifier(node_keys.beside(key, column.name)))
                column.set("table", exp.to_identifier(split[key]))
        reader._update_var_table_for_with(items, first)
        reader._first_stages = [(first, row)]
        return reader

    def _call_part(
        self, part: CypherAST
    ) -> "tuple[exp.Select | exp.Union, dict[str, GraphVarKind]]":
        """A later part of this body's UNION, and its graph columns' kinds: read, as the body's
        first is, in the statement the body stands in."""
        assert self._call_of is not None
        outer, carried = self._call_of
        imported, rest = union_imports(part)
        self._call_parts += 1
        name = f"{self._stage_prefix}u{self._call_parts}"
        reader = outer._body_reader(rest, imported, carried, name)
        reader._one_shape = self._one_shape
        query = reader._statement()
        self._note_elements(reader, _as_with(rest).items)
        return query, reader._graph_vars

    # -- a CALL beside the RETURN ------------------------------------------------------------ #

    def _translate_correlated_calls(self, calls: list[tuple[int, CallSubquery]]) -> list[dict]:
        """Return CROSS LATERAL join dicts for each CALL read beside the RETURN."""
        lateral_joins: list[dict] = []
        for i, call in calls:
            lateral_alias = f"_call{i}"
            lateral_expr = self._build_lateral(call, lateral_alias)
            # A body of OPTIONAL MATCHes yields a row of nulls where nothing matches, so the
            # outer row is kept: the lateral is a LEFT join, never a CROSS one that drops it.
            # (An aggregating body yields its one row either way.)
            optional = _all_optional(call) and not _aggregates(lateral_expr)
            lateral_joins.append(
                {
                    "table": lateral_expr,
                    "on": exp.true() if optional else None,
                    "join_type": "LEFT" if optional else "CROSS",
                }
            )
            # Register return variables so the outer RETURN can qualify them
            for var_name in call.returned:
                self._call_var_to_lateral[var_name] = lateral_alias
        return lateral_joins

    def _build_lateral(
        self,
        call: CallSubquery,
        alias: str,
    ) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Translate one correlated CALL body to a LATERAL subquery."""
        from provisa.gql.translator import _Translator

        # Build inner translator with outer _var_table pre-loaded for imported vars
        outer_bindings = {v: self._var_table[v] for v in call.imported_vars}
        inner_translator = _Translator(call.body, self._lm, self._params)
        inner_translator._all_rels_name = self._embedded_rels_name()  # type: ignore[attr-defined]
        # Pre-populate inner _var_table and mark vars as lateral-bound
        inner_translator._var_table.update(outer_bindings)
        inner_translator._lateral_bound = set(outer_bindings)
        # One statement, one numbering of its parameters.
        inner_translator._param_order = self._param_order
        inner_translator._param_seen = self._param_seen
        inner_select = inner_translator._statement()

        # A list of graph elements the body returns (collect(c)[..2]) is their JSON values: the
        # outer statement reads its items as the body's elements (translator._element_list_kind).
        returned = call.body.return_clause.items if call.body.return_clause else []
        for item in returned:
            held = inner_translator._element_list_kind(item.expression)
            name = item.alias or item.name.strip()
            if held is not None and name:
                self._element_list_vars[name] = held  # type: ignore[attr-defined]
                labels = inner_translator._element_list_types(item.expression)
                self._element_list_labels[name] = labels  # type: ignore[attr-defined]

        return exp.alias_(  # type: ignore[return-value]
            exp.Lateral(outer=False, view=False, this=exp.Subquery(this=inner_select)),
            alias=alias,
        )
