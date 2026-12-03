# Copyright (c) 2026 Kenneth Stott
# Canary: 15072fd9-ca95-4a0e-9f26-29a632e1f9fc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A form written as SQL text once, parsed once into a template whose holes take nodes (REQ-913).

A form's text is a constant of its module. Each hole is a column named ``__<name>`` (or a lambda
parameter, or a type's parameter, of that name), and :func:`fill` puts a node in each: a subtree of the statement, a
number as its literal, or a name (a column where the template reads a column, an identifier where
it names a lambda's parameter). No request's value and no rendered SQL is ever written into the
text: the template is parsed once per text and dialect and copied for each use."""

# Requirements: REQ-913

from __future__ import annotations

import functools

import sqlglot
import sqlglot.expressions as exp
from sqlglot.dialects.dialect import DialectType

#: What a hole takes: a node, a number (its literal) or a name.
Filling = exp.Expr | int | str


@functools.cache
def template(written: str, dialect: DialectType) -> exp.Expr:
    """``written`` (a module's constant form) read in ``dialect``, once. The tree is shared: copy
    it to change it (:func:`fill` does)."""
    # REQ-913: template a constant form authored as SQL text, parsed once; its holes take nodes
    return sqlglot.parse_one(written, read=dialect)


def _node(value: Filling, column: bool) -> exp.Expr:
    if isinstance(value, exp.Expr):
        return value.copy()
    if isinstance(value, bool):
        raise TypeError(f"a hole takes a node, a number or a name, not {value!r}")
    if isinstance(value, int):
        return exp.Literal.number(value)
    return exp.column(value) if column else exp.to_identifier(value)


def fill(written: str, dialect: DialectType, **holes: Filling) -> exp.Expr:
    """A copy of ``written``'s template with each hole ``__<name>`` the node ``holes[name]``."""
    return _filled(template(written, dialect), holes)


@functools.cache
def _type_template(written: str, dialect: DialectType) -> exp.DataType:
    return exp.DataType.build(written, dialect=dialect)


def data_type(written: str, dialect: DialectType, **holes: Filling) -> exp.DataType:
    """A copy of the type ``written`` (a module's constant type, read once) with each of its
    parameters named ``__<name>`` the node ``holes[name]``: ``Decimal(__precision, __scale)``."""
    typed = _filled(_type_template(written, dialect), holes)
    assert isinstance(typed, exp.DataType)
    return typed


def _filled(tree: exp.Expr, holes: dict[str, Filling]) -> exp.Expr:
    named = {f"__{name}": value for name, value in holes.items()}

    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and not node.table and node.name in named:
            return _node(named[node.name], column=True)
        if isinstance(node, exp.Identifier) and node.name in named:
            return _node(named[node.name], column=False)
        if isinstance(node, exp.Var) and isinstance(node.parent, exp.DataTypeParam):
            # A type's parameter (Decimal(__p, __s)): the parser reads it as a word, upper-cased.
            hole = node.name.lower()
            if hole in named:
                return _node(named[hole], column=True)
        return node

    # transform does not visit what it put: a filled subtree is never read as the template's.
    return tree.copy().transform(put)
