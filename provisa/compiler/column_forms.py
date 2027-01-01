# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6d0b52-9a1e-4c87-b7e4-2d85c1f09a36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The column forms only DuckDB has, refused by name (REQ-039, amended 2026-12-29).

Client SQL and a view's body are PostgreSQL. The parser also reads forms DuckDB alone gives a
meaning, each standing for columns the statement does not name: ``COLUMNS(..)``, a star with a
pattern (``* LIKE 'a%'``) and a bare star where PostgreSQL has none (``(*)``, ``ORDER BY *``,
``ROW(*)``, ``* AS x``). They are refused on every table and every engine, whatever the role may
read. PostgreSQL's own forms stand: ``*``, ``t.*``, ``count(*)``, ``ROW(t.*)`` and
``(column).*``; so does a star that leaves out, replaces or renames columns, where ``*`` stands."""

# Requirements: REQ-039

from __future__ import annotations

import sqlglot.expressions as exp

_PATTERNS: dict[type[exp.Expr], str] = {
    exp.Like: "LIKE",
    exp.ILike: "ILIKE",
    exp.SimilarTo: "SIMILAR TO",
    exp.Glob: "GLOB",
    exp.RegexpLike: "a regular expression",
    exp.RegexpILike: "a regular expression",
    exp.RegexpFullMatch: "a regular expression",
}


def _holds_star(node: object) -> bool:
    """Whether ``node`` is ``*``, ``t.*`` or ``(column).*``, in parentheses or not."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Column):
        node = node.this
    elif isinstance(node, exp.Dot):
        node = node.expression
    return isinstance(node, exp.Star)


def _only_argument(star: exp.Star, call: exp.Func) -> bool:
    """Whether ``call`` is written ``f(*)``: a cast and an array are functions to the parser alone."""
    named = call.this if isinstance(call, exp.Anonymous) else None  # quoted: pg_catalog."count"(*)
    others = [arg for arg in call.iter_expressions() if arg is not star and arg is not named]
    return not others and not isinstance(call, (exp.Cast, exp.Array))


def _star_form(star: exp.Star) -> str | None:
    """The form a star is by where it stands; None where PostgreSQL has one."""
    if star.args.get("ilike"):  # the one pattern the parser keeps on the star itself
        return "* with ILIKE"
    parent = star.parent
    if isinstance(parent, (exp.Column, exp.Dot)):  # t.*, (column).*
        return None
    if isinstance(parent, (exp.Select, exp.Returning)) and star.arg_key == "expressions":
        return None
    if isinstance(parent, exp.Columns):  # named by the COLUMNS(..) it is in
        return None
    if type(parent) in _PATTERNS and star.arg_key == "this":  # named by its operator
        return None
    if isinstance(parent, exp.Paren):
        return "(*)"
    if isinstance(parent, exp.Ordered):
        return "ORDER BY *"
    if isinstance(parent, exp.Alias):
        return "* AS a name"
    if isinstance(parent, exp.Anonymous) and parent.name.upper() == "ROW":
        return "ROW(*)"
    if isinstance(parent, exp.Func) and _only_argument(star, parent):  # count(*)
        return None
    return "* outside a select list"


def _form(node: exp.Expr) -> str | None:
    """The form ``node`` is, as its refusal names it; None when it is none of them."""
    if isinstance(node, exp.Star):
        return _star_form(node)
    if type(node) in _PATTERNS:
        return f"* with {_PATTERNS[type(node)]}" if _holds_star(node.this) else None
    if isinstance(node, exp.Anonymous):  # t.COLUMNS(..), read as a call in a schema
        return "COLUMNS(..)" if node.name.upper() == "COLUMNS" else None
    if isinstance(node, exp.Columns) and not isinstance(node.parent, exp.Table):
        return "COLUMNS(..)"  # in FROM, columns(..) is a table function's name
    return None


def column_forms(tree: exp.Expr) -> list[str]:
    """What refuses each of these forms ``tree`` holds, at any depth, each form once."""
    forms = dict.fromkeys(form for node in tree.walk() if (form := _form(node)) is not None)
    return [f"{form} is not PostgreSQL and is not served; name the columns" for form in forms]
