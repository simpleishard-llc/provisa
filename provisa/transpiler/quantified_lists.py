# Copyright (c) 2026 Kenneth Stott
# Canary: cc261289-e96e-4738-a21d-c88b67a891ad
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A value compared with ANY (SOME) or ALL of a list or of a query's rows: how one is read, the forms
every dialect writes of it, and what a bound list turns out to be (REQ-913, REQ-2236:
polyfill.quantified's rows). The dialects' own forms are in bigquery_lists, clickhouse_quantified
and duckdb_quantified; each writes them with :func:`rewritten`.

A statement is written without its values, so a form over a bound list is of one that holds a value.
A list bound to none (null, empty, of nulls) is told when the values are (:func:`with_lists_told`)."""

# Requirements: REQ-913, REQ-2236

from __future__ import annotations

from collections.abc import Callable, Sequence

import sqlglot.expressions as exp

from provisa.pgcatalog_core.array_text import NotAnArrayLiteral, array_elements
from provisa.pgwire import function_types

COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)


def compared_with(comparison: exp.Expr) -> tuple[bool, exp.Expr] | None:
    """Whether ``comparison`` is with ALL, and what it is compared with; None for a comparison with
    neither ANY nor ALL."""
    held = comparison.args.get("expression")
    if isinstance(held, (exp.Any, exp.All)):
        return isinstance(held, exp.All), held.this.unnest()
    # sqlglot reads ALL and SOME of anything but a query as a call.
    if isinstance(held, exp.Anonymous) and held.name.upper() in ("ALL", "SOME"):
        (of,) = held.expressions
        return held.name.upper() == "ALL", of.unnest()
    return None


def uncast(listed: exp.Expr) -> exp.Expr:
    while isinstance(listed, (exp.Cast, exp.Paren)):
        listed = listed.this
    return listed


def _element_type(value: exp.Expr) -> exp.DataType | None:
    """The type the statement says of ``value``; None where it says none (a column)."""
    said = function_types.argument_type(value)
    return None if said is None else exp.DataType.build(said, dialect="postgres")


def query_of(held: exp.Expr) -> exp.Expr | None:
    """The query whose rows ``held`` is, itself or as ``ARRAY(query)``; None for a list."""
    if isinstance(held, exp.Array) and len(held.expressions) == 1:
        held = held.expressions[0].unnest()
    return held if isinstance(held, exp.Query) and not isinstance(held, exp.Values) else None


def written_elements(held: exp.Expr, value: exp.Expr) -> list[exp.Expr] | None:
    """The elements of a list the statement writes: an ARRAY's, each cast as the list is; a VALUES'
    of one column; those of a list's text, each of the type the statement says of the ``value``
    compared. None for any other list."""
    if isinstance(held, exp.Values):
        return [row.expressions[0].copy() for row in held.expressions]
    if isinstance(held, exp.Literal) and held.is_string:
        try:
            texts = array_elements(held.this)
        except NotAnArrayLiteral:
            return None  # no array's text: the engine refuses it, as PostgreSQL does
        if any(isinstance(text, list) for text in texts):
            return None  # of more dimensions, which BigQuery's arrays do not have: refused there
        elements: list[exp.Expr] = [
            exp.null() if t is None else exp.Literal.string(t) for t in texts
        ]
        to = _element_type(value)
    else:
        array = uncast(held)
        if not isinstance(array, exp.Array) or query_of(array) is not None:
            return None
        elements = [element.copy() for element in array.expressions]
        to = held.to.expressions[0] if isinstance(held, exp.Cast) else None
    if to is None:
        return elements
    return [exp.Cast(this=element, to=to.copy()) for element in elements]


def unknown() -> exp.Expr:
    return exp.Cast(this=exp.null(), to=exp.DataType.build("boolean"))


def of_elements(
    comparison: exp.Expr, every: bool, membership: bool, elements: list[exp.Expr]
) -> exp.Expr:
    """The comparison with each of ``elements``, which the statement writes."""
    value = comparison.this
    if not elements:
        return exp.Boolean(this=every)
    if membership:
        form: exp.Expr = exp.In(this=value.copy(), expressions=elements)
        return exp.Paren(this=exp.Not(this=form) if every else form)
    # BigQuery refuses a comparison with NULL written out, whose answer is null.
    each = [
        unknown()
        if isinstance(element, exp.Null)
        else type(comparison)(this=value.copy(), expression=element)
        for element in elements
    ]
    joined = (exp.and_ if every else exp.or_)(*each, copy=False)
    return exp.Paren(this=joined)


def filters(comparison: exp.Expr) -> bool:
    """Whether a null answer of ``comparison`` is a false one: it is what a WHERE, a HAVING or a
    join's ON asks, or an operand of an AND or OR that is."""
    node = comparison
    while isinstance(node.parent, (exp.And, exp.Or, exp.Paren)):
        node = node.parent
    return isinstance(node.parent, (exp.Where, exp.Having)) or (
        isinstance(node.parent, exp.Join) and node.arg_key == "on"
    )


def placed(form: exp.Expr, comparison: exp.Expr) -> exp.Expr:
    """``form``, which does not bind as ``comparison`` does, to stand in its place."""
    return form if isinstance(comparison.parent, exp.Paren) else exp.Paren(this=form)


#: The meta of a form over a bound list: its parameter's number, and whether it is with ALL.
_OF_PARAMETER = "quantified_list_parameter"


def mark(form: exp.Expr, held: exp.Expr, every: bool) -> exp.Expr:
    """``form``, marked as one over the list ``held`` where that is bound."""
    bound = uncast(held)
    if isinstance(bound, exp.Parameter):
        form.meta[_OF_PARAMETER] = (int(bound.name), every)
    return form


def rewritten(
    tree: exp.Expr, dialect: str, form_of: Callable[[exp.Expr, str], exp.Expr | None]
) -> exp.Expr:
    """``tree`` with each comparison with ANY or ALL, and each IN, in ``dialect``'s form, in
    place."""
    # The innermost first: a list that holds a comparison of its own is copied as rewritten.
    for comparison in reversed(list(tree.find_all(*COMPARISONS, exp.In))):
        form = form_of(comparison, dialect)
        if form is None or form is comparison:
            continue
        if comparison is tree:
            return form
        comparison.replace(form)
    return tree


def holds_none(value: object) -> bool:  # object-ok: any bound value
    """Whether ``value``, bound as a list, holds no value: it is null, empty, or of nulls."""
    return value is None or (
        isinstance(value, (list, tuple)) and all(element is None for element in value)
    )


def lists_of(tree: exp.Expr) -> frozenset[int]:
    """The numbers of the parameters ``tree``'s forms are over as lists."""
    marks = (node.meta_get(_OF_PARAMETER) for node in tree.walk())
    return frozenset(mark[0] for mark in marks if mark is not None)


def with_lists_told(
    values: Sequence[object],  # object-ok: the statement's bound values, of any bindable type
    told_of: Callable[[object], bool],  # object-ok: any bound value
    told: Callable[[exp.Expr, object, bool], exp.Expr | None],  # object-ok: any bound value
) -> Callable[[exp.Expr], exp.Expr] | None:
    """A tree wrapper (``bind_style``) that writes each form over a bound list whose value
    ``told_of`` picks as ``told`` answers of it, the list's value and whether it is with ALL (None:
    the form stands). None where ``values`` ($1 first) hold no such list."""
    lists = {n: value for n, value in enumerate(values, start=1) if told_of(value)}
    if not lists:
        return None

    def wrap(tree: exp.Expr) -> exp.Expr:
        # The innermost first: an answer copies the value it compares, as that is written.
        for node in reversed(list(tree.walk())):
            number, every = node.meta_get(_OF_PARAMETER) or (None, False)
            if number in lists:
                answer = told(node, lists[number], every)
                if answer is not None:
                    node.replace(answer)
        return tree

    return wrap


def holding_none(_form: exp.Expr, value: object, every: bool) -> exp.Expr:  # object-ok: bound
    """What PostgreSQL answers of a list that holds no value: ANY false and ALL true of an empty
    one, null of a null one and of one of nulls."""
    return exp.Boolean(this=every) if value in ([], ()) else unknown()
