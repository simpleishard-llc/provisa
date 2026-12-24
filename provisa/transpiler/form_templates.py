# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b1d82-9c47-4e25-b0a8-61d2e4f7c935
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A form authored as SQL text, parsed once into a template whose holes take nodes (REQ-913).

A form's text is a constant of its module, or text authored once at import from constants. Each
hole is a column named ``__<name>`` (``__0``, ``__1`` ... for positional holes), a lambda's
parameter of that name, or that name in a unit's place (read as a unit, in upper case), and
:func:`fill` puts a node in each: a subtree of the statement, a number as its literal, or a name (a
column where the template reads a column, an identifier where it names a lambda's parameter). No request's value and no rendered SQL is ever written into the text:
the template is parsed once per text and dialect, and copied for each use."""

# Requirements: REQ-913

from __future__ import annotations

import functools

import sqlglot
import sqlglot.expressions as exp

from provisa.core.pg_error import END, MARK

#: What a hole takes: a node, a number (its literal) or a name; a list of them where the hole is
#: an item of a list (a call's arguments, an array's elements, an IN list), each an item there.
Filling = exp.Expr | int | str | list


@functools.cache
def template(written: str, dialect: str = "postgres") -> exp.Expr:
    """``written`` (a form authored as text) read in ``dialect``, once. The tree is shared: copy it
    to change it (:func:`fill` does)."""
    # REQ-913: template a form authored as SQL text, parsed once per text; its holes take nodes
    return sqlglot.parse_one(written, read=dialect)


def _node(value: Filling, column: bool) -> exp.Expr:
    if isinstance(value, exp.Expr):
        return value.copy()
    if isinstance(value, (bool, list)):
        # A list fills only a list hole, which fill splices before this is reached.
        raise TypeError(f"a hole takes a node, a number or a name, not {value!r}")
    if isinstance(value, int):
        return exp.Literal.number(value)
    return exp.column(value) if column else exp.to_identifier(value)


def fill(written: str, *args: Filling, dialect: str = "postgres", **named: Filling) -> exp.Expr:
    """A copy of the template of ``written`` with each hole its value: ``__0`` the first of
    ``args`` and so on, ``__name`` the value ``named`` gives ``name``. A hole the template holds
    that no value is given for is a mistake in the form, raised."""
    holes = {f"__{at}": value for at, value in enumerate(args)}
    holes.update({f"__{name}": value for name, value in named.items()})
    units = {name.upper(): value for name, value in holes.items()}
    tree = template(written, dialect).copy()
    for hole in list(tree.find_all(exp.Column)):
        items = holes.get(hole.name) if not hole.table else None
        if isinstance(items, list):
            parent, key = hole.parent, hole.arg_key
            # A list hole is an item of its parent's list: the form says so, or it is a mistake.
            assert parent is not None and key is not None, hole.name
            assert isinstance(parent.args.get(key), list), hole.name
            listed = parent.args[key]
            at = next(i for i, item in enumerate(listed) if item is hole)
            parent.set(key, [*listed[:at], *(_node(i, True) for i in items), *listed[at + 1 :]])

    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and not node.table and node.name.startswith("__"):
            return _node(holes[node.name], column=True)
        if (
            isinstance(node, exp.Identifier)
            and node.name.startswith("__")
            and not isinstance(node.parent, exp.Column)
        ):
            return _node(holes[node.name], column=False)
        if isinstance(node, exp.Var) and node.name.startswith("__"):
            # A hole in a unit's place (date_trunc(__unit, ...)) is read as a unit, a Var the
            # parser upper-cases: it takes the value given for its name in any case.
            return _node(units[node.name.upper()], column=False)
        return node

    # transform does not visit what it put: a filled subtree is never read as the template's.
    return tree.transform(put, copy=False)


def concat(*parts: exp.Expr, dialect: str = "postgres") -> exp.Expr:
    """``parts`` joined by ``||``, left to right, as a parser reads ``a || b || c``."""
    joined = parts[0]
    for part in parts[1:]:
        joined = fill("__a || __b", a=joined, b=part, dialect=dialect)
    return joined


def raised(sqlstate: str, *message: exp.Expr, dialect: str = "postgres") -> exp.Expr:
    """provisa.core.pg_error.raising as a node: DuckDB's error() raising PostgreSQL's error
    ``sqlstate`` with the text ``message`` (its parts joined), usable where any type is."""
    mark = exp.Literal.string(f"{MARK} {sqlstate}: ")
    return fill(
        "error(__message)",
        message=concat(mark, *message, exp.Literal.string(END), dialect=dialect),
        dialect=dialect,
    )


def decimal(precision: int, scale: int) -> exp.DataType:
    """DECIMAL(precision, scale) as a type node."""
    return exp.DataType(
        this=exp.DataType.Type.DECIMAL,
        expressions=[
            exp.DataTypeParam(this=exp.Literal.number(precision)),
            exp.DataTypeParam(this=exp.Literal.number(scale)),
        ],
    )
