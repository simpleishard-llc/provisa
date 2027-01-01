# Copyright (c) 2026 Kenneth Stott
# Canary: 5293a34d-95dd-471c-a37f-251e6cf40308
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The read of an object column's fields, as the GraphQL front end writes it and Cypher prints it:
``CASE WHEN n.contact IS NULL THEN NULL ELSE {phone: n.contact.phone, …} END``.

The column may hold one object or a list of them, which its declaration does not say, so the read is
told by its shape and answers each item's fields where the value is a list
(``transpiler.object_lists``). Only a read of fields the role is served is: one that names any other
is the CASE it is written as, so a field the role is not served is never read out of an item."""

# Requirements: REQ-1408, REQ-1929

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from provisa.gql.expr_ast import (
    Case,
    CypherExpr,
    IsNull,
    Literal,
    MapLiteral,
    Paren,
    Property,
    Variable,
)

if TYPE_CHECKING:
    from provisa.compiler.object_columns import FieldTree, ServedObject
    from provisa.transpiler.object_lists import Fields


@dataclass
class SelectedFields(CypherExpr):
    """The fields read of ``column``; ``whole``: the role is served every field it declares. Read
    where its JSON is an answer's or a map's value, never written in a statement."""

    column: Property
    fields: Fields
    whole: bool


def selected_fields(
    node: CypherExpr, served_object: Callable[[str, str], ServedObject | None]
) -> SelectedFields | None:
    """What ``node`` reads of an object column, None where it is no such read. ``served_object``:
    what the role is served of a variable's property, None where it is no object column."""
    if not isinstance(node, Case) or node.subject is not None or len(node.whens) != 1:
        return None
    ((condition, absent),) = node.whens
    absent, chosen = _bare(absent), _bare(node.default)
    condition = _bare(condition)
    if (
        not isinstance(condition, IsNull)
        or condition.negated
        or not (isinstance(absent, Literal) and absent.kind == "null")
        or not isinstance(chosen, MapLiteral)
    ):
        return None
    column = _bare(condition.operand)
    path = _path(column)
    if path is None or len(path) != 2 or not isinstance(column, Property):
        return None
    served = served_object(*path)
    if served is None:
        return None
    fields = _fields(chosen, path, served.fields)
    return None if not fields else SelectedFields(column, fields, served.whole)


def _bare(expr: CypherExpr | None) -> CypherExpr | None:
    while isinstance(expr, Paren):
        expr = expr.inner
    return expr


def _path(expr: CypherExpr | None) -> tuple[str, ...] | None:
    """``n.contact.phone`` as ("n", "contact", "phone"), None for anything else."""
    expr = _bare(expr)
    if isinstance(expr, Variable):
        return (expr.name,)
    if not isinstance(expr, Property):
        return None
    above = _path(expr.obj)
    return None if above is None else (*above, expr.name)


def _fields(read: MapLiteral, base: tuple[str, ...], served: FieldTree | None) -> Fields | None:
    """The fields ``read`` takes out of the object at ``base``, None where a value of it is no field
    of that object, or none ``served`` (None: the object declares no fields)."""
    fields: Fields = []
    for key, value in read.entries:
        held = _bare(value)
        nested = isinstance(held, MapLiteral)
        path = _first_path(held) if nested else _path(held)
        if path is None or path[: len(base)] != base or len(path) <= len(base):
            return None
        name = path[len(base)]
        if served is not None and name not in served:
            return None
        below = None if served is None else served[name]
        if isinstance(held, MapLiteral):
            inside = (
                _fields(held, (*base, name), below) if served is None or below is not None else None
            )
            if not inside:
                return None
            fields.append((key, name, inside))
        elif len(path) == len(base) + 1 and below is None:
            fields.append((key, name, None))
        else:
            return None
    return fields


def _first_path(read: CypherExpr | None) -> tuple[str, ...] | None:
    """The path of the first field a map reads, however deep: what object it is read out of."""
    while isinstance(read, MapLiteral):
        read = _bare(read.entries[0][1]) if read.entries else None
    return _path(read)
