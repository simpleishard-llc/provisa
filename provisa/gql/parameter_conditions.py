# Copyright (c) 2026 Kenneth Stott
# Canary: 9b6f2f0e-54c1-4d0a-8a86-2f7a1c3be94d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher condition on a name that is both a table's parameter and its result column
(REQ-2518, THE NAME IS ONE THING).

``n.employeeId = 3`` gives the parameter its value and is still the condition the rows returned
meet: each conjunct of a WHERE that names such a property is written beside itself reading the
parameter's column, which the statement's one binding step (``compiler.nf_extractor``) assigns by
the rules it has for every parameter (REQ-1986). The conjunct as written stays, and is what a code
source's function reads through its read context (REQ-2100).
"""

# Requirements: REQ-2518, REQ-1986, REQ-2100

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator
from typing import Any

from provisa.gql.expr_ast import (
    Binary,
    CypherExpr,
    Index,
    ListComprehension,
    ListLiteral,
    Literal,
    Parameter,
    Paren,
    PatternComprehension,
    Property,
    Quantifier,
    Reduce,
    SubqueryExpr,
    Unary,
    Variable,
)

#: A property as (its variable, its name).
Named = tuple[str, str]
#: The ``ParameterFact`` a property's name shares with a column; None where it shares none.
Shared = Callable[[str, str], Any]


def _named(expr: CypherExpr) -> Named | None:
    """``expr`` as the property of a variable the statement writes (``n.k``, ``n['k']``)."""
    if isinstance(expr, Property) and expr.written and isinstance(expr.obj, Variable):
        return expr.obj.name, expr.name
    if (
        isinstance(expr, Index)
        and isinstance(expr.obj, Variable)
        and isinstance(expr.index, Literal)
        and expr.index.kind == "string"
    ):
        return expr.obj.name, str(expr.index.value)
    return None


def _own_names(node: Any) -> set[str]:
    """The names a comprehension, quantifier or reduce binds for its own items."""
    if isinstance(node, Reduce):
        return {node.accumulator, node.var}
    return {node.var} if isinstance(node, (ListComprehension, Quantifier)) else set()


def _properties(node: Any, hidden: frozenset[str] = frozenset()) -> Iterator[Named]:
    """The properties ``node`` reads, but those of an embedded statement (which has conditions of
    its own) and those of an item it names itself."""
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _properties(item, hidden)
    if not isinstance(node, CypherExpr) or isinstance(node, (SubqueryExpr, PatternComprehension)):
        return
    named = _named(node)
    if named is not None:
        if named[0] not in hidden:
            yield named
        return
    hidden = hidden | _own_names(node)
    for f in dataclasses.fields(node):  # type: ignore[arg-type]
        yield from _properties(getattr(node, f.name), hidden)


def _reading(node: Any, columns: dict[Named, str], hidden: frozenset[str] = frozenset()) -> Any:
    """``node`` with each property of ``columns`` read from the parameter column given there."""
    if isinstance(node, (list, tuple)):
        return type(node)(_reading(item, columns, hidden) for item in node)
    if not isinstance(node, CypherExpr) or isinstance(node, (SubqueryExpr, PatternComprehension)):
        return node
    named = _named(node)
    if named is not None:
        if named[0] in hidden or named not in columns:
            return node
        return Property(obj=Variable(named[0]), name=columns[named])
    hidden = hidden | _own_names(node)
    return dataclasses.replace(
        node,  # type: ignore[type-var]
        **{
            f.name: _reading(getattr(node, f.name), columns, hidden)
            for f in dataclasses.fields(node)  # type: ignore[arg-type]
        },
    )


def _is_value(expr: CypherExpr) -> bool:
    if isinstance(expr, Paren):
        return _is_value(expr.inner)
    if isinstance(expr, Unary):
        return expr.op == "-" and _is_value(expr.operand)
    return isinstance(expr, (Literal, Parameter))


def _assigns(expr: CypherExpr, named: Named, required: bool) -> bool:
    """Whether ``expr`` gives ``named`` a value on each of its branches: by equality with a value,
    by membership of a list of them, and for a ``required`` one by a join too."""
    if isinstance(expr, Paren):
        return _assigns(expr.inner, named, required)
    if not isinstance(expr, Binary):
        return False
    if expr.op in ("AND", "OR"):
        sides = [_assigns(side, named, required) for side in (expr.left, expr.right)]
        return any(sides) if expr.op == "AND" else all(sides)
    if expr.op == "=":
        return any(
            _named(side) == named
            and (_is_value(other) or (required and isinstance(other, Property)))
            for side, other in ((expr.left, expr.right), (expr.right, expr.left))
        )
    if expr.op == "IN" and _named(expr.left) == named:
        listed = expr.right
        return isinstance(listed, Parameter) or (
            isinstance(listed, ListLiteral) and all(_is_value(i) for i in listed.items)
        )
    return False


def with_parameters(condition: CypherExpr, shared: Shared) -> CypherExpr:
    """``condition`` with each conjunct that names a parameter by a name it shares with a result
    column (``shared``) beside itself reading the parameter's column. An opaque parameter's every
    condition is so read, for the binding step to assign or refuse; one that is a real column of
    its table keeps its comparators, and is read so only where the conjunct gives it a value."""
    if isinstance(condition, Paren):
        inner = with_parameters(condition.inner, shared)
        # A conjunction needs no brackets of its own under the AND that holds it.
        return condition if inner is condition.inner else inner
    if isinstance(condition, Binary) and condition.op == "AND":
        left, right = (with_parameters(c, shared) for c in (condition.left, condition.right))
        if left is condition.left and right is condition.right:
            return condition
        return dataclasses.replace(condition, left=left, right=right)
    columns: dict[Named, str] = {}
    for named in _properties(condition):
        fact = shared(*named)
        if fact is not None and (fact.opaque or _assigns(condition, named, fact.required)):
            columns[named] = fact.column
    if not columns:
        return condition
    return Binary("AND", condition, _reading(condition, columns))
