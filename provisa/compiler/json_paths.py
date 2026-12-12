# Copyright (c) 2026 Kenneth Stott
# Canary: 56734330-9def-41f2-a221-ea49eb28ff9d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How far into a natively array column a JSON path, or a chain of PostgreSQL's operators, reads
(REQ-2320, json-columns-design section 6.3).

A column's recorded depth says how many array steps reach a scalar. An extraction that names a
type and takes fewer reads an array, which no type but JSON holds: it is refused when the statement
is compiled (:class:`JsonPathNotScalar`). ``->>`` alone names no type: its text is PostgreSQL's."""

# Requirements: REQ-2320

from __future__ import annotations

import re

import sqlglot.expressions as exp

from provisa.core.json_refusal import JsonPathNotScalar
from provisa.transpiler.native_json import NestedColumn
from provisa.transpiler.sqlglot_nodes import SqlJsonExists, SqlJsonValue

#: ``lax $[0][*]``: array steps alone.
_STEPS = re.compile(r"\s*(?:lax\s+|strict\s+)?\$((?:\s*\[\s*(?:\d+|\*)\s*\])*)\s*")
_STEP = re.compile(r"\[\s*(\d+|\*)\s*\]")
#: ``$[*] ? (@ == $v)``, or a string or number in ``$v``'s place.
_HOLDS = re.compile(
    r"\s*(?:lax\s+)?\$\s*\[\s*\*\s*\]\s*\?\s*\(\s*@\s*==\s*"
    r"(?:\$(?P<name>\w+)|\"(?P<text>[^\"\\]*)\"|(?P<number>-?\d+(?:\.\d+)?))\s*\)\s*"
)
_OPERATORS = (
    exp.JSONExtract,
    exp.JSONExtractScalar,
    exp.JSONBExtract,
    exp.JSONBExtractScalar,
)
_TO_TEXT = (exp.JSONExtractScalar, exp.JSONBExtractScalar)
#: Types every JSON value has a form of.
_ANY_VALUE = ("json", "jsonb", "text", "varchar")


def steps_of(path: exp.Expr) -> list[str] | None:
    """The array steps of a path that is nothing else; None for any other path, and one that is
    not written in the statement."""
    if not isinstance(path, exp.Literal) or not path.is_string:
        return None
    whole = _STEPS.fullmatch(path.name)
    return None if whole is None else _STEP.findall(whole[1])


def held_value(call: SqlJsonExists) -> exp.Expr | None:
    """The value whose presence in a depth-1 array ``JSON_EXISTS(c, '$[*] ? (@ == $v)')`` asks;
    None for any other path."""
    path = call.args["path"]
    asked = _HOLDS.fullmatch(path.name) if isinstance(path, exp.Literal) else None
    if asked is None or call.args.get("on_error") is not None:
        return None
    if asked["text"] is not None:
        return exp.Literal.string(asked["text"])
    if asked["number"] is not None:
        digits = exp.Literal.number(asked["number"].lstrip("-"))
        return exp.Neg(this=digits) if asked["number"].startswith("-") else digits
    for variable in call.args.get("passing") or []:
        if variable.alias == asked["name"]:
            return variable.this.copy()
    return None


def _operator_steps(operator: exp.Expr) -> int | None:
    """How many array steps one of PostgreSQL's operators takes; None where the statement does not
    say, or it reads a member."""
    path = operator.expression
    if isinstance(path, exp.JSONPath):
        steps = [p for p in path.expressions if not isinstance(p, exp.JSONPathRoot)]
        return len(steps) if all(isinstance(p, exp.JSONPathSubscript) for p in steps) else None
    if isinstance(path, exp.Literal) and path.is_string:  # #>> '{0,1}'
        parts = [p for p in path.name.strip("{} ").split(",") if p.strip()]
        return len(parts) if all(p.strip().lstrip("-").isdigit() for p in parts) else None
    return 1 if isinstance(path, exp.Literal) else None


def refuse_short_read(column: exp.Column, nested: NestedColumn) -> None:
    """Refuse a typed extraction of ``column``, or a subscript of it, that reads an array."""
    parent = column.parent
    if isinstance(parent, SqlJsonValue):
        steps = steps_of(parent.args["path"])
        if steps is not None and len(steps) < nested.array_depth:
            raise JsonPathNotScalar(column.name, nested.array_depth, len(steps))
        return
    node: exp.Expr = column
    taken = 0
    while isinstance(node.parent, (*_OPERATORS, exp.Paren)) and node.arg_key == "this":
        node = node.parent
        if isinstance(node, exp.Paren):
            continue
        steps_here = _operator_steps(node)
        if steps_here is None:
            return
        taken += steps_here
    cast = node.parent
    if (
        isinstance(node.unnest(), _TO_TEXT)
        and isinstance(cast, exp.Cast)
        and not cast.to.is_type(*_ANY_VALUE)
        and taken < nested.array_depth
    ):
        raise JsonPathNotScalar(column.name, nested.array_depth, taken)


def refuse_short_subscript(column: exp.Column, nested: NestedColumn, levels: int) -> None:
    """Refuse ``grid[1]`` of a two-level array: no scalar, and PostgreSQL, whose arrays have no
    inner array, answers none."""
    if 0 < levels < nested.array_depth:
        raise JsonPathNotScalar(column.name, nested.array_depth, levels)
