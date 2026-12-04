# Copyright (c) 2026 Kenneth Stott
# Canary: ef7ccae2-bd43-4aa6-8a25-5654ec51d112
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Applying a rule (REQ-2236): a pattern's tree matched against a statement's node, tree against
tree, and the subtrees its holes matched grafted into a replacement's tree.

A node matches a pattern when it is the same kind of node with the same arguments, a hole matching
any subtree and a typed hole a subtree whose said type fits its type. A NULL cast to a type in a
pattern (``NULL::anycompatiblearray``) matches a NULL whose said type fits that type. A hole written
twice matches the same subtree twice. A node that does not match is not the rule's: nothing is
guessed."""

# Requirements: REQ-2236

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import sqlglot
import sqlglot.expressions as exp

from provisa.pgwire import function_types
from provisa.transpiler.polyfill.notation import RuleError, hole_name, typed_hole

#: A hole's name -> the subtree of the statement it matched.
Bindings = dict[str, exp.Expr]


def match(pattern: exp.Expr, node: exp.Expr) -> Bindings | None:
    """The subtrees ``node`` binds to ``pattern``'s holes, or None where it does not match."""
    bindings: Bindings = {}
    return bindings if _matches(pattern, node, bindings) else None


#: The catalog's vector types, which PostgreSQL reads as the array of their element.
_VECTORS = {"int2vector": "smallint[]", "oidvector": "oid[]"}
#: PostgreSQL's implicit casts between numeric types: what a value of each widens to.
_WIDENS = {
    "smallint": frozenset({"integer", "bigint", "numeric", "real", "double precision"}),
    "integer": frozenset({"bigint", "numeric", "real", "double precision"}),
    "bigint": frozenset({"numeric", "real", "double precision"}),
    "numeric": frozenset({"real", "double precision"}),
    "real": frozenset({"double precision"}),
}


def fits(node: exp.Expr, sql_type: str) -> bool:
    """Whether the type a statement says of ``node`` fits ``sql_type``, as function_types fits an
    argument to a parameter: a catalog vector is its array, and a number widens as PostgreSQL's
    implicit casts widen it."""
    said = function_types.argument_type(node)
    said = _VECTORS.get(said or "", said)
    return function_types.fits(said, sql_type) or sql_type in _WIDENS.get(said or "", ())


def _bound(name: str, node: exp.Expr, bindings: Bindings) -> bool:
    seen = bindings.get(name)
    if seen is None:
        bindings[name] = node
        return True
    return seen == node


def _matches(pattern: exp.Expr, node: exp.Expr, bindings: Bindings) -> bool:
    typed = typed_hole(pattern)
    if typed is not None:
        name, sql_type = typed
        return fits(node, sql_type) and _bound(name, node, bindings)
    name = hole_name(pattern)
    if name is not None:
        return _bound(name, node, bindings)
    if isinstance(pattern, exp.Null):
        # A NULL a pattern says no type of is a NULL of any type: a strict function's NULL of a
        # pseudo-type (cstring) that no typed NULL of a pattern can name.
        return _is_null(node)
    if isinstance(pattern, exp.Cast) and isinstance(pattern.this, exp.Null):
        said = function_types.argument_type(pattern)
        if said is None:
            raise RuleError(f"the type {pattern.to.sql('postgres')} is not one PostgreSQL has")
        return _is_null(node) and fits(node.unnest(), said)
    if type(pattern) is not type(node):
        return False
    if isinstance(pattern, exp.Anonymous):
        return pattern.name.lower() == node.name.lower() and _all_match(
            pattern.expressions, node.expressions, bindings
        )
    if isinstance(pattern, exp.Identifier) and isinstance(node, exp.Identifier):
        if pattern.quoted != node.quoted:
            return False
        # An identifier not quoted is folded, as PostgreSQL folds it.
        return pattern.name == node.name or (
            not pattern.quoted and pattern.name.lower() == node.name.lower()
        )
    keys = {k for k, v in pattern.args.items() if not _absent(v)}
    if keys != {k for k, v in node.args.items() if not _absent(v)}:
        return False
    return all(_value_matches(pattern.args[k], node.args[k], bindings) for k in keys)


def _is_null(node: exp.Expr) -> bool:
    """Whether ``node`` is a NULL, of a type said or not."""
    node = node.unnest()
    if isinstance(node, exp.Cast):
        node = node.this.unnest()
    return isinstance(node, exp.Null)


def _absent(value: Any) -> bool:
    """An argument a node does not set: sqlglot's parser writes a flag it does not set as False
    (chr's charset), where a node built by name leaves it out."""
    return value is None or value is False or (isinstance(value, list) and not value)


def _all_match(patterns: list[Any], nodes: list[Any], bindings: Bindings) -> bool:
    return len(patterns) == len(nodes) and all(
        _value_matches(p, n, bindings) for p, n in zip(patterns, nodes)
    )


def _value_matches(pattern: Any, node: Any, bindings: Bindings) -> bool:
    if isinstance(pattern, exp.Expr):
        return isinstance(node, exp.Expr) and _matches(pattern, node, bindings)
    if isinstance(pattern, list):
        return isinstance(node, list) and _all_match(pattern, node, bindings)
    return pattern == node


def graft(replacement: exp.Expr, bindings: Bindings) -> exp.Expr:
    """A copy of ``replacement`` with each hole the subtree bound to it, copied."""

    def put(node: exp.Expr) -> exp.Expr:
        name = hole_name(node)
        if name is None:
            return node
        if name not in bindings:
            raise RuleError(f"${name} is bound to nothing")
        return bindings[name].copy()

    # transform does not visit what it put: a bound subtree is the statement's, never the rule's.
    return replacement.copy().transform(put)


# --- a value a form reads more than once, evaluated once ---

#: Each engine's call evaluating ``__x`` once and answering ``__body`` of it, ``__name`` the
#: lambda parameter ``__body`` reads it by: a list of the one value, mapped and indexed. A NULL is
#: an element like any other, so the body reads it as it reads the value written in its place.
#: Each is parsed once into a template whose holes (``__x``, ``__body``, ``__name``) take nodes.
_BINDERS = {
    dialect: sqlglot.parse_one(written, read=dialect)  # REQ-913: template binder forms parsed once
    for dialect, written in {
        "duckdb": "list_transform([__x], LAMBDA __name : __body)[1]",
        "trino": "transform(ARRAY[__x], __name -> __body)[1]",
        "clickhouse": "arrayMap(__name -> __body, [__x])[1]",
    }.items()
}
#: The lambda parameters a binder writes: ``_bound`` and its depth.
_BOUND_NAME = re.compile(r"^_bound(\d+)$")
#: What a value as cheap to write twice as once is made of: columns, constants and parameters, cast,
#: negated or gathered in an array or a row; never a call of a function.
_SIMPLE = (
    exp.Column, exp.Identifier, exp.Literal, exp.Null, exp.Boolean, exp.Parameter,
    exp.Placeholder, exp.Var, exp.Paren, exp.Cast, exp.DataType, exp.DataTypeParam, exp.Neg,
    exp.Array, exp.Tuple, exp.Struct, exp.PropertyEQ,
)  # fmt: skip
#: What a lambda's body cannot hold (DuckDB: a subquery, UNNEST): a form holding it writes each
#: operand where it names it.
_NOT_IN_A_LAMBDA = (exp.Select, exp.Unnest, exp.Explode)


def binds(dialect: str) -> bool:
    """Whether ``dialect``'s forms are written in an engine that has a binder (_BINDERS)."""
    from provisa.transpiler.polyfill.grid import written_in  # grid imports this module

    return written_in(dialect) in _BINDERS


def _simple(node: exp.Expr) -> bool:
    return all(
        isinstance(n, _SIMPLE) or (isinstance(n, exp.Anonymous) and n.name.lower() == "row")
        for n in node.walk()
    )


def _depth(nodes: list[exp.Expr]) -> int:
    """The deepest binder's depth among ``nodes`` (0 for none), so a binder around them names its
    parameter apart from theirs."""
    found = (_BOUND_NAME.match(n.name) for v in nodes for n in v.find_all(exp.Identifier))
    return max((int(m.group(1)) for m in found if m), default=0)


def _bind(dialect: str, name: str, value: exp.Expr, body: exp.Expr) -> exp.Expr:
    parts = {"__x": value, "__body": body}

    def put(n: exp.Expr) -> exp.Expr:
        if isinstance(n, exp.Column) and n.name in parts:
            return parts[n.name]
        if isinstance(n, exp.Identifier) and n.name == "__name":
            return exp.to_identifier(name)
        return n

    return _BINDERS[dialect].copy().transform(put)


def once(
    dialect: str, values: Bindings, build: Callable[[Bindings], exp.Expr], beside: Bindings
) -> exp.Expr:
    """What ``build`` writes of ``values`` (each handed it as the value, or as the parameter it is
    read by), each value it writes more than once evaluated once (a lambda's parameter,
    _BINDERS): a nested call's forms then grow with its depth, not by a power of it. A simple
    value (_SIMPLE) is written where it is read. ``beside`` holds the subtrees the form also
    writes, whose binders a new one is named apart from."""
    from provisa.transpiler.polyfill.grid import written_in  # grid imports this module

    engine = written_in(dialect)
    if engine not in _BINDERS:
        raise RuleError(f"{dialect} has no form that evaluates a value once")
    held = {k: v for k, v in values.items() if not _simple(v)}
    first = _depth([*values.values(), *beside.values()]) + 1
    names = {hole: f"_bound{first + i}" for i, hole in enumerate(held)}
    body = build({k: exp.column(names[k]) if k in names else v for k, v in values.items()})
    for hole in reversed(list(held)):
        name, value = names[hole], held[hole]
        reads = [c for c in body.find_all(exp.Column) if not c.table and c.name == name]
        if len(reads) > 1:
            body = _bind(engine, name, value.copy(), body)
        elif reads and reads[0] is body:
            body = value.copy()
        elif reads:
            reads[0].replace(value.copy())
    return body


def graft_once(replacement: exp.Expr, bindings: Bindings, dialect: str) -> exp.Expr:
    """:func:`graft`, each subtree bound to a hole ``replacement`` names more than once evaluated
    once (:func:`once`); a replacement a lambda cannot hold (_NOT_IN_A_LAMBDA) as graft writes it.
    So is one whose subtrees hold it: a binder's body would hold the subtree, or its list would sit
    in an outer binder's body (DuckDB: "subqueries in lambda expressions are not supported")."""
    if replacement.find(*_NOT_IN_A_LAMBDA) is not None or any(
        v.find(*_NOT_IN_A_LAMBDA) is not None for v in bindings.values()
    ):
        return graft(replacement, bindings)
    named = [hole_name(n) for n in replacement.walk()]
    repeated = {h: bindings[h] for h in bindings if named.count(h) > 1}
    return once(
        dialect,
        repeated,
        lambda held: graft(replacement, {**bindings, **held}),
        bindings,
    )
