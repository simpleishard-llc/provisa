# Copyright (c) 2026 Kenneth Stott
# Canary: 4fe70fa8-9271-4271-9d7a-1321c9a98051
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Relationships left out of a graph statement for its reader (REQ-2426, amended 2026-12-20,
EVERY RELATIONSHIP IS OPTIONAL, NO ATTRIBUTE, and THE ORDER, AND A FAILURE NAMES ONLY WHAT THE
QUERY WROTE).

A hop along a relationship whose far table the reader cannot read (``CypherLabelMap.unserved``)
matches nothing for that reader, as if the relationship had no rows, and the statement runs over
the rest:

- an OPTIONAL MATCH holding one matches nothing: its own variables are null from there on;
- a MATCH holding one keeps the part of its pattern the reader can read, then carries no row on,
  its other variables null;
- ``EXISTS { ... }`` over one is false, ``COUNT { ... }`` 0, ``COLLECT { ... }`` and a pattern
  comprehension empty.

Every IR front end translates through this (the Cypher and SPARQL front ends lower to the same IR).
A pattern naming an unreadable table with no hop to it (a node alone) is no traversal, and stays
refused (``mistakes.refuse_unserved_ends``). An aggregate that computes a value over a left-out
variable is refused by the names the statement wrote alone. Each omission is recorded
(:class:`LeftOut`), server-side only.
"""

# Requirements: REQ-2426

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Callable
from dataclasses import dataclass, field

from provisa.compiler.sql_types import LeftOut
from provisa.gql.expr_ast import (
    CypherExpr,
    FunctionCall,
    ListLiteral,
    Literal,
    MapProjection,
    PatternComprehension,
    Property,
    SubqueryExpr,
    Variable,
    walk,
)
from provisa.gql.ir import (
    CypherAST,
    MatchClause,
    MatchStep,
    NodePattern,
    PathFunction,
    PathPattern,
    ProcedureCall,
    RelPattern,
    ReturnItem,
    UnwindClause,
    WhereClause,
    WithClause,
)
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator_types import CypherTranslateError

#: The aggregates computing a value from their argument's values: over a left-out variable the
#: value cannot be computed (REQ-2426, THE ORDER: SUM(accounts.balance)). A count or a collect of
#: what the reader may see is what row rules give them, and is answered.
_VALUE_AGGREGATES = frozenset(
    {"sum", "avg", "min", "max", "stdev", "stdevp", "percentilecont", "percentiledisc"}
)


class LeftOutNotAvailable(CypherTranslateError):
    """A statement computing a value over a relationship left out for its reader, told by the
    names the statement wrote alone."""


@dataclass
class _Hops:
    """One path's hops: which relationships are left out, and which nodes are unreadable."""

    removed: list[bool]
    unreadable: list[bool]
    found: list[LeftOut] = field(default_factory=list)


def _hops(path: PathPattern, lm: CypherLabelMap) -> _Hops:
    unreadable = [bool(n.labels and lm.unserved_labels(list(n.labels))) for n in path.nodes]
    removed: list[bool] = []
    found: list[LeftOut] = []
    for i, rel in enumerate(path.rels):
        by_type = [n for t in rel.types for n in lm.unserved_type(t)]
        by_label = [
            n
            for end in (path.nodes[i], path.nodes[i + 1])
            if end.labels
            for n in lm.unserved_labels(list(end.labels))
            if not rel.types or n.rel_type in rel.types
        ]
        ends = unreadable[i] or unreadable[i + 1]
        removed.append(bool(by_type) or ends)
        if not (by_type or ends):
            continue
        said = "|".join(rel.types) or ":".join(path.nodes[i + 1 if unreadable[i + 1] else i].labels)
        for n in [*by_type, *by_label]:
            found.append(LeftOut(n.relationship_id, said, n.table_id))
    return _Hops(removed, unreadable, found)


def _path_of(clause: MatchClause) -> PathPattern | None:
    if isinstance(clause.pattern, PathPattern):
        return clause.pattern
    if isinstance(clause.pattern, PathFunction):
        return clause.pattern.pattern
    return None


def _named(path: PathPattern) -> list[str]:
    names = [n.variable for n in path.nodes if n.variable]
    names += [r.variable for r in path.rels if r.variable]
    return list(dict.fromkeys(names))


def _readable_part(path: PathPattern, hops: _Hops, scope: list[str]) -> PathPattern | None:
    """The run of ``path`` the reader can read that a MATCH keeps: the one reaching a variable
    already in scope, else the first. None when no node of it is readable."""
    runs: list[tuple[list[NodePattern], list[RelPattern]]] = []
    current: tuple[list[NodePattern], list[RelPattern]] | None = None
    for i, node in enumerate(path.nodes):
        joined = current is not None and i > 0 and not hops.removed[i - 1]
        if hops.unreadable[i]:
            current = None
            continue
        if joined and current is not None:
            current[1].append(path.rels[i - 1])
            current[0].append(node)
        else:
            current = ([node], [])
            runs.append(current)
    if not runs:
        return None
    reaching = [r for r in runs if any(n.variable in scope for n in r[0] if n.variable)]
    nodes, rels = (reaching or runs)[0]
    return PathPattern(nodes=nodes, rels=rels)


def _carry(scope: list[str], nulls: list[str], none_on: bool) -> WithClause:
    items = [ReturnItem(expression=Variable(v), alias=v, name=v) for v in scope]
    items += [ReturnItem(expression=Literal(None, "null"), alias=v, name=v) for v in nulls]
    where = WhereClause(Literal(False, "boolean")) if none_on else None
    return WithClause(items=items, where=where)


def _step_alone(clauses: list[MatchClause], where: WhereClause | None) -> MatchStep:
    first = dataclasses.replace(clauses[0], continues=False)
    return MatchStep(matches=[first, *clauses[1:]], where=where)


def _split(
    step: MatchStep, lm: CypherLabelMap, scope: list[str], nulled: set[str], found: list[LeftOut]
) -> list[MatchStep | WithClause]:
    out: list[MatchStep | WithClause] = []
    pending: list[MatchClause] = []
    last_removed = False
    for clause in step.matches:
        path = _path_of(clause)
        hops = _hops(path, lm) if path is not None else None
        last_removed = False
        if path is None or hops is None or not any(hops.removed):
            pending.append(clause)
            continue
        named = _named(path) + ([clause.variable] if clause.variable else [])
        kept: PathPattern | None = None
        if not clause.optional:
            kept = _readable_part(path, hops, scope)
            if kept is None:
                pending.append(clause)  # names unreadable tables alone: refused as before
                continue
        if pending:
            out.append(_step_alone(pending, None))
            scope += [v for c in pending if (p := _path_of(c)) for v in _named(p) if v not in scope]
            pending = []
        if kept is not None:
            out.append(_step_alone([MatchClause(pattern=kept, variable=None)], None))
            scope += [v for v in _named(kept) if v not in scope]
        fresh = [v for v in dict.fromkeys(named) if v not in scope]
        out.append(_carry(list(scope), fresh, none_on=not clause.optional))
        scope += fresh
        nulled |= set(fresh)
        found += hops.found
        last_removed = True
    if pending:
        # The step's WHERE conditions its last clause; a left-out last clause takes it with it
        # (an OPTIONAL MATCH's conditions only it; a MATCH carries no row on either way).
        out.append(_step_alone(pending, step.where))
        scope += [v for c in pending if (p := _path_of(c)) for v in _named(p) if v not in scope]
    elif not last_removed:
        out.append(step)
    return out


def _pipeline(ast: CypherAST, lm: CypherLabelMap, scope: list[str], found: list[LeftOut]) -> set:
    nulled: set[str] = set()
    pipeline: list = []
    for step in ast.pipeline:
        if isinstance(step, WithClause):
            scope[:] = [i.alias or i.name for i in step.items if i.alias or i.name]
        elif isinstance(step, UnwindClause):
            scope.append(step.variable)
        elif isinstance(step, ProcedureCall):
            scope += [var for _column, var in step.yields]
        elif isinstance(step, MatchStep):
            pipeline += _split(step, lm, scope, nulled, found)
            continue
        pipeline.append(step)
    ast.pipeline = pipeline
    return nulled


def _left_out_pattern(path: PathPattern, lm: CypherLabelMap, found: list[LeftOut]) -> bool:
    hops = _hops(path, lm)
    if any(hops.removed):
        found += hops.found
        return True
    return False


def _matched_nothing(node: CypherExpr, lm: CypherLabelMap, found: list[LeftOut]) -> CypherExpr:
    """``node`` as it reads when the pattern under it hops along a left-out relationship."""
    if isinstance(node, PatternComprehension) and _left_out_pattern(node.pattern, lm, found):
        return ListLiteral([])
    if isinstance(node, SubqueryExpr):
        body = node.body
        required = [
            p
            for c in body.match_clauses
            if not c.optional and (p := _path_of(c)) is not None and any(_hops(p, lm).removed)
        ]
        if required:
            for p in required:
                _left_out_pattern(p, lm, found)
            if node.kind == "EXISTS":
                return Literal(False, "boolean")
            if node.kind == "COUNT":
                return Literal(0, "number")
            return ListLiteral([])
    return node


def _expressions(
    obj: object,  # object-ok: any node of the statement's IR tree, walked by its dataclass fields
    replace: Callable[[CypherExpr], CypherExpr],
) -> None:
    """Each expression under ``obj`` replaced by what ``replace`` gives for it (itself, where it
    gives it back, walked further)."""
    if isinstance(obj, list):
        for i, item in enumerate(obj):
            if isinstance(item, CypherExpr):
                obj[i] = replace(item)
                if obj[i] is not item:
                    continue
            _expressions(obj[i], replace)
        return
    if isinstance(obj, tuple):
        for item in obj:
            _expressions(item, replace)
        return
    if not dataclasses.is_dataclass(obj) or isinstance(obj, type):
        return
    for f in dataclasses.fields(obj):
        value = getattr(obj, f.name)
        if isinstance(value, CypherExpr):
            replaced = replace(value)
            if replaced is not value:
                setattr(obj, f.name, replaced)
                continue
        _expressions(value, replace)


def _nulled_reads(ast: CypherAST, nulled: set[str]) -> None:
    """A property or projection of a variable left out reads null, as the variable is."""

    def replace(node: CypherExpr) -> CypherExpr:
        if (
            isinstance(node, Property)
            and isinstance(node.obj, Variable)
            and node.obj.name in nulled
        ) or (isinstance(node, MapProjection) and node.var in nulled):
            return Literal(None, "null")
        return node

    for part in (ast.pipeline, ast.return_clause, ast.order_by):
        _expressions(part, replace)


def _refuse_value_aggregates(ast: CypherAST, nulled: set[str]) -> None:
    items = [*(ast.return_clause.items if ast.return_clause else [])]
    items += [i for w in ast.with_clauses for i in w.items]
    for item in items:
        for node in walk(item.expression):
            if not (isinstance(node, FunctionCall) and node.name.lower() in _VALUE_AGGREGATES):
                continue
            for arg in node.args:
                for inner in walk(arg):
                    if isinstance(inner, Variable) and inner.name in nulled:
                        written = (
                            f"{inner.name}.{arg.name}"
                            if isinstance(arg, Property) and arg.obj is inner
                            else inner.name
                        )
                        raise LeftOutNotAvailable(
                            f"{inner.name} is not available to you, so {node.name}({written}) "
                            "cannot be computed"
                        )


def _statement(ast: CypherAST, lm: CypherLabelMap, scope: list[str], found: list[LeftOut]) -> None:
    nulled = _pipeline(ast, lm, scope, found)
    if nulled:
        _refuse_value_aggregates(ast, nulled)
        _nulled_reads(ast, nulled)
    for part, _all in ast.union_parts:
        _statement(part, lm, [], found)
    for call in ast.call_subqueries:
        _statement(call.body, lm, list(call.imported_vars), found)
    if ast.parts is not None:
        _statement(ast.parts, lm, [], found)


def leave_out(ast: CypherAST, lm: CypherLabelMap) -> tuple[CypherAST, tuple[LeftOut, ...]]:
    """``ast`` with every hop along a relationship left out for the reader matching nothing, and
    what was left out, once each."""
    if not lm.unserved:
        return ast, ()
    out = copy.deepcopy(ast)
    found: list[LeftOut] = []
    _expressions(out, lambda node: _matched_nothing(node, lm, found))
    _statement(out, lm, [], found)
    return out, tuple(dict.fromkeys(found))
