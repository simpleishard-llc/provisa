# Copyright (c) 2026 Kenneth Stott
# Canary: 8d1c3e7a-5b42-4f0e-9c6d-2a7f4e1b3c58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A list a WITH binds of the client's parameters (``WITH $v AS v``, ``WITH $v + $w AS v``) read as
what it is, that list, wherever the statement reads its variable (REQ-2168).

The list is the same on every row, so the statement need not carry it as a column: a dialect that
holds no list (SQLite, SQL Server, MySQL, Trino) could not bind it as one, and ``x IN v`` is then the
``x IN $v`` every dialect answers (transpiler.bound_lists). A WITH left with nothing to carry, and
nothing to filter, order or page by, is no clause at all."""

# Requirements: REQ-2168

from __future__ import annotations

import copy
import dataclasses
from typing import Any

from provisa.gql.expr_ast import (
    Binary,
    CypherExpr,
    ListComprehension,
    ListLiteral,
    Literal,
    Parameter,
    Paren,
    PatternComprehension,
    Quantifier,
    Reduce,
    SubqueryExpr,
    Variable,
    walk,
)
from provisa.gql.group_by import _has_aggregate
from provisa.gql.ir import CypherAST, MatchStep, ReturnItem, UnwindClause, WithClause


class _NotInlined(Exception):
    """The statement reads a bound list where it is not replaced safely: it is left as written."""


def _given_list(expr: CypherExpr, params: dict[str, Any]) -> bool:
    """Whether ``expr`` is a list built of the client's parameters, and lists the statement writes,
    by ``+``: one parameter at least, each a list or null. A null is held as the list it stands
    for, which reads it as null. A list the statement alone writes stays held as it is: one of
    several types is held as JSON, its items read by their kinds."""
    given = False
    for node in walk(expr):
        if isinstance(node, Parameter):
            if node.name not in params or not isinstance(params[node.name], (list, type(None))):
                return False
            given = True
        elif isinstance(node, Binary):
            if node.op != "+":
                return False
        elif not isinstance(node, (ListLiteral, Literal, Paren)):
            return False
    return given


def _replaced(value: Any, given: dict[str, CypherExpr]) -> Any:
    """``value`` with each variable of ``given`` it reads replaced by its list."""
    if not given:
        return value
    if isinstance(value, Variable):
        if value.name not in given:
            return value
        held = copy.deepcopy(given[value.name])
        return held if isinstance(held, Parameter) else Paren(inner=held)
    if isinstance(value, (SubqueryExpr, PatternComprehension)):
        if _reads(value, set(given)):
            raise _NotInlined  # its own scope's variables are not told apart here
        return value
    if isinstance(value, (ListComprehension, Quantifier, Reduce)):
        shadowed = {value.var} | ({value.accumulator} if isinstance(value, Reduce) else set())
        inner = {k: v for k, v in given.items() if k not in shadowed}
        for f in dataclasses.fields(value):
            # The list a comprehension draws from is read where it is written, not shadowed.
            scope = given if f.name in ("source", "init") else inner
            setattr(value, f.name, _replaced(getattr(value, f.name), scope))
        return value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        for f in dataclasses.fields(value):
            held = getattr(value, f.name)
            replaced = _replaced(held, given)
            if replaced is not held:
                setattr(value, f.name, replaced)
        return value
    if isinstance(value, (list, tuple)):
        items = [_replaced(v, given) for v in value]
        if all(a is b for a, b in zip(items, value, strict=True)):
            return value
        return items if isinstance(value, list) else tuple(items)
    if isinstance(value, dict):
        entries = {k: _replaced(v, given) for k, v in value.items()}
        return value if all(entries[k] is v for k, v in value.items()) else entries
    return value


def _reads(value: Any, names: set[str]) -> bool:
    """Whether ``value``, an expression or a statement, reads a variable of ``names`` anywhere."""
    if isinstance(value, Variable):
        return value.name in names
    if isinstance(value, str):
        return False
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return any(_reads(getattr(value, f.name), names) for f in dataclasses.fields(value))
    if isinstance(value, (list, tuple)):
        return any(_reads(v, names) or (isinstance(v, str) and v in names) for v in value)
    if isinstance(value, dict):
        return any(_reads(v, names) for v in value.values())
    return False


def _named(items: list[ReturnItem], given: dict[str, CypherExpr]) -> list[ReturnItem]:
    """``items`` with their lists replaced, each keeping the name it answers under."""
    out = []
    for item in items:
        replaced = _replaced(item.expression, given)
        if replaced is not item.expression and item.alias is None:
            item.alias = item.name
        item.expression = replaced
        out.append(item)
    return out


def inline_given_lists(ast: CypherAST, params: dict[str, Any]) -> CypherAST:
    """``ast`` with each list a WITH binds of the client's parameters replaced by that list where
    its variable is read, and dropped from the WITH. A statement whose CALL subquery or nested
    query reads such a variable, or that writes, is left as written. Each part of a UNION is a
    statement of its own (translated on its own), so its parts are left to their own reading."""
    if not any(isinstance(s, WithClause) for s in ast.pipeline):
        return ast
    if ast.construct is not None or ast.parts:
        return ast
    if not all(isinstance(s, (MatchStep, WithClause, UnwindClause)) for s in ast.pipeline):
        return ast
    out = copy.deepcopy(ast)
    try:
        return _inlined(out, params) or ast
    except _NotInlined:
        return ast


def _inlined(out: CypherAST, params: dict[str, Any]) -> CypherAST | None:
    given: dict[str, CypherExpr] = {}
    pipeline: list[Any] = []
    every_bound: set[str] = set()
    for step in out.pipeline:
        if not isinstance(step, WithClause):
            if isinstance(step, UnwindClause):
                step.expression = _replaced(step.expression, given)
                given.pop(step.variable, None)
            else:
                _replaced(step, given)
            pipeline.append(step)
            continue
        step.items = _named(step.items, given)
        bound: dict[str, CypherExpr] = {}
        # A grouping key is no constant to drop: with no rows to group, a WITH of an aggregate and
        # a key answers none, and of the aggregate alone one. DISTINCT of a constant beside other
        # values is DISTINCT of them.
        if not any(_has_aggregate(i.expression) for i in step.items):
            for item in step.items:
                name = item.alias or item.name
                if _given_list(item.expression, params):
                    bound[name] = item.expression
        kept = [i for i in step.items if (i.alias or i.name) not in bound]
        paged = step.where or step.order_by or step.skip is not None or step.limit is not None
        if not kept and (paged or step.distinct):
            bound, kept = {}, step.items
        scope = {**given, **bound}
        step.where = _replaced(step.where, scope)
        step.order_by = _replaced(step.order_by, scope)
        step.skip = _replaced(step.skip, scope)
        step.limit = _replaced(step.limit, scope)
        given = bound
        every_bound |= set(bound)
        if kept:
            step.items = kept
            pipeline.append(step)
    if not every_bound:
        return None
    if _reads(out.call_subqueries, every_bound):
        raise _NotInlined
    out.pipeline = pipeline
    if out.return_clause is not None:
        out.return_clause.items = _named(out.return_clause.items, given)
        out.return_clause.group_by = _replaced(out.return_clause.group_by, given)
        out.return_clause.having = _replaced(out.return_clause.having, given)
    if not out.modifiers_of_whole:  # of a UNION's columns, by their names
        out.order_by = _replaced(out.order_by, given)
        out.skip = _replaced(out.skip, given)
        out.limit = _replaced(out.limit, given)
    return out
