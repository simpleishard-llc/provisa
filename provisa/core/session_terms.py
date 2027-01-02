# Copyright (c) 2026 Kenneth Stott
# Canary: b17d4a02-93e6-4c58-8e2f-1a6c0f7d3b45
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A session variable that holds several values, read with IN (REQ-2188).

A session variable is one text value, and ``current_setting('provisa.<name>')`` resolves to one
literal. ``acting_roles`` is several: the roles a caller acts as. A rule reads it the way it reads
any variable, as one member of an IN list::

    team_role IN (current_setting('provisa.acting_roles'))

and the term is expanded here, on the tree, to one literal per value, so the same rule runs on
every engine and in the model store. Read outside an IN list it is the comma-joined text, which
is the one role for a caller acting as one. An unbound variable is left alone: it resolves to
NULL as every unbound variable does (REQ-1682), and the rule matches nothing.
"""

# Requirements: REQ-2188, REQ-1682

from __future__ import annotations

import re
from collections.abc import Mapping

import sqlglot.expressions as exp

from provisa.core.domain_policy import trusted_mark
from provisa.core.request_context import ACTING_ROLES_VAR, OWNED_PRODUCTS_VAR
from provisa.core.secrets import ResolvedReference

#: REQ-2086: what the ``meta`` of a literal made from a role constant's resolved reference says: the
#: constant as the role holds it. A copy of the node has it too.
WRITTEN_AS = trusted_mark("provisa_written_as")

#: The variables holding several values, joined by a comma. A role id holds no comma: a role header
#: names a set of them, comma-separated (security.meta_role); nor does a data product id, which is
#: one SQL name segment.
LIST_SETTINGS = frozenset({ACTING_ROLES_VAR, OWNED_PRODUCTS_VAR})

_SETTING_NAME = re.compile(r"^provisa\.([A-Za-z0-9_]+)$")


def setting_name(node: exp.Expr) -> str | None:  # pyright: ignore[reportPrivateImportUsage]
    """The variable ``current_setting('provisa.<name>')`` reads, or None for any other term. A
    cast the column's type put round the term (REQ-1686) is seen through. The two-argument form
    ``current_setting('provisa.<name>', true)`` (missing_ok) is treated the same as the one-argument
    form: both resolve to the value or NULL."""
    term = node.this if isinstance(node, exp.Cast) else node
    if not isinstance(term, exp.Anonymous) or term.name.lower() != "current_setting":
        return None
    arguments = term.expressions
    if not arguments or not isinstance(arguments[0], exp.Literal):
        return None
    # Accept the missing_ok two-argument form: current_setting('provisa.x', true).
    if len(arguments) == 2:
        second = arguments[1]
        if not (isinstance(second, exp.Boolean) and second.this is True):
            return None
    elif len(arguments) != 1:
        return None
    match = _SETTING_NAME.match(arguments[0].name)
    return None if match is None else match.group(1)


def string_literal(text: str, held: str) -> exp.Literal:
    """``text``, all or part of the value ``held``, as a literal; marked with what the role holds
    when ``held`` is what a constant's reference resolved to (:data:`WRITTEN_AS`)."""
    literal = exp.Literal.string(text)
    if isinstance(held, ResolvedReference):
        literal.meta[WRITTEN_AS] = held.written
    return literal


def holds_reference(tree: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether a role constant's reference was resolved into ``tree`` (:data:`WRITTEN_AS`)."""
    return any(node.meta_get(WRITTEN_AS) is not None for node in tree.find_all(exp.Literal))


def as_written(tree: exp.Expr) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``tree`` as it is shown (REQ-2086): a copy with each role constant's reference in place of
    what it resolved to, told by where the literal came from. A literal that only equals one is its
    author's own, and stays."""

    def written(node: exp.Expression) -> exp.Expression:
        reference = node.meta_get(WRITTEN_AS) if isinstance(node, exp.Literal) else None
        return node if reference is None else exp.Literal.string(reference)

    return tree.transform(written)


def settings_named(tree: exp.Expr) -> frozenset[str]:  # pyright: ignore[reportPrivateImportUsage]
    """Every session variable ``tree`` reads: all a caller's variables can change in it."""
    return frozenset(
        name for call in tree.find_all(exp.Anonymous) if (name := setting_name(call)) is not None
    )


def _value(term: exp.Expression, text: str, held: str) -> exp.Expression:
    literal = string_literal(text, held)
    return (
        exp.Cast(this=literal, to=term.args["to"].copy()) if isinstance(term, exp.Cast) else literal
    )


def expand_list_settings(tree: exp.Expr, session_vars: Mapping[str, str]) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """Replace, in place, each list variable a bound IN list reads with one literal per value."""
    for node in list(tree.find_all(exp.In)):
        expanded: list[exp.Expression] = []
        changed = False
        for term in node.expressions:
            name = setting_name(term)
            value = session_vars.get(name) if name is not None and name in LIST_SETTINGS else None
            if value is None:
                expanded.append(term)
                continue
            changed = True
            expanded.extend(_value(term, v, value) for v in value.split(",") if v)
        if changed:
            node.set("expressions", expanded)


def resolve_session_terms(tree: exp.Expr, session_vars: dict[str, str]) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``tree`` with every ``current_setting`` term a literal, NULL when unbound: for a predicate
    run where the function does not exist (the model store, on any backend)."""
    expand_list_settings(tree, session_vars)

    def literal(node: exp.Expression) -> exp.Expression:
        name = setting_name(node)
        if name is None or isinstance(node, exp.Cast):
            return node
        value = session_vars.get(name)
        return exp.null() if value is None else exp.Literal.string(value)

    return tree.transform(literal)
