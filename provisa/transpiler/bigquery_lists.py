# Copyright (c) 2026 Kenneth Stott
# Canary: aeae3616-73d4-4f33-933e-84840c727576
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A value compared with ANY (SOME) or ALL of a list or of a query's rows, which BigQuery does not
have ("Quantified comparisons are not supported"), in the forms it has (REQ-913, REQ-2236:
polyfill.quantified's rows), each answering as PostgreSQL does over no element and over a null:

* of elements the statement writes, as the comparison with each, joined by OR or AND (``x IN (a, b)``
  for ``= ANY`` and ``<> ALL``);
* ``= ANY`` and ``<> ALL`` of any other list as ``x IN UNNEST(list)`` and of a query as
  ``x IN (query)``, and their ``NOT``;
* every other as the comparison with each element, counted (:data:`_ANY`, :data:`_ALL`), a query's
  rows read as a list.

A null list is an empty one to ``UNNEST``, so a computed one is tested for it first and answers null.
A bound one is not: a test of it leaves BigQuery no type to read for a list that names none, and
a statement is written without its values. One bound to a list that holds no value (null, empty, of
nulls) is the constant PostgreSQL answers of it (:func:`without_values`)."""

# Requirements: REQ-913, REQ-2236

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence

import sqlglot.expressions as exp

from provisa.pgcatalog_core.array_text import NotAnArrayLiteral, array_elements
from provisa.pgwire import function_types
from provisa.transpiler.form_templates import fill

_COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)

#: Whether one comparison holds: true where one is, else null where one is unknown. Of no element
#: LOGICAL_OR is null and both counts 0, which is false.
_ANY = (
    "(SELECT CASE WHEN LOGICAL_OR(_held) THEN TRUE WHEN COUNT(_held) = COUNT(*) THEN FALSE END "
    "FROM (SELECT __test AS _held FROM UNNEST(__list) AS _element))"
)
#: Whether every comparison holds: false where one does not, else null where one is unknown.
_ALL = (
    "(SELECT CASE WHEN NOT LOGICAL_AND(_held) THEN FALSE WHEN COUNT(_held) = COUNT(*) THEN TRUE "
    "END FROM (SELECT __test AS _held FROM UNNEST(__list) AS _element))"
)

#: The meta of a form over a bound list: its parameter's number, and whether it is with ALL.
_OF_PARAMETER = "bigquery_list_parameter"


def _compared_with(comparison: exp.Expr) -> tuple[bool, exp.Expr] | None:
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


def _uncast(listed: exp.Expr) -> exp.Expr:
    while isinstance(listed, (exp.Cast, exp.Paren)):
        listed = listed.this
    return listed


def _element_type(value: exp.Expr) -> exp.DataType | None:
    """The type the statement says of ``value``; None where it says none (a column)."""
    said = function_types.argument_type(value)
    return None if said is None else exp.DataType.build(said, dialect="postgres")


def _query(held: exp.Expr) -> exp.Expr | None:
    """The query whose rows ``held`` is, itself or as ``ARRAY(query)``; None for a list."""
    if isinstance(held, exp.Array) and len(held.expressions) == 1:
        held = held.expressions[0].unnest()
    return held if isinstance(held, exp.Query) and not isinstance(held, exp.Values) else None


def _written(held: exp.Expr, value: exp.Expr) -> list[exp.Expr] | None:
    """The elements of a list the statement writes: an ARRAY's, each cast as the list is; a VALUES'
    of one column; those of a list's text, each of the type the statement says of the ``value``
    compared. None for any other list."""
    if isinstance(held, exp.Values):
        return [row.expressions[0].copy() for row in held.expressions]
    if isinstance(held, exp.Literal) and held.is_string:
        try:
            texts = array_elements(held.this)
        except NotAnArrayLiteral:
            return None  # no array's text: BigQuery refuses it, as PostgreSQL does
        if any(isinstance(text, list) for text in texts):
            return None  # of more dimensions, which BigQuery's arrays do not have: refused there
        elements: list[exp.Expr] = [
            exp.null() if t is None else exp.Literal.string(t) for t in texts
        ]
        to = _element_type(value)
    else:
        array = _uncast(held)
        if not isinstance(array, exp.Array) or _query(array) is not None:
            return None
        elements = [element.copy() for element in array.expressions]
        to = held.to.expressions[0] if isinstance(held, exp.Cast) else None
    if to is None:
        return elements
    return [exp.Cast(this=element, to=to.copy()) for element in elements]


def _null() -> exp.Expr:
    return exp.Cast(this=exp.null(), to=exp.DataType.build("boolean"))


def _of_elements(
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
        _null()
        if isinstance(element, exp.Null)
        else type(comparison)(this=value.copy(), expression=element)
        for element in elements
    ]
    joined = (exp.and_ if every else exp.or_)(*each, copy=False)
    return exp.Paren(this=joined)


def _of_query_rows(node: exp.Expr) -> Iterator[exp.Expr]:
    """``node``'s nodes but for those of a query within it."""
    return node.walk(prune=lambda inner: isinstance(inner, exp.Query))


def _counted(comparison: exp.Expr, every: bool, listed: exp.Expr) -> exp.Expr:
    """The comparison with each element of ``listed``, counted; refused where it holds an
    aggregate or a window function."""
    # The grid's rows import this module.
    from provisa.transpiler.polyfill.notation import Refused
    from provisa.transpiler.polyfill.quantified import AGGREGATED

    if any(
        isinstance(inner, (exp.AggFunc, exp.Window))
        for held in (comparison.this, listed)
        for inner in _of_query_rows(held)
    ):
        raise Refused(AGGREGATED)
    test = type(comparison)(this=comparison.this.copy(), expression=exp.column("_element"))
    return fill(_ALL if every else _ANY, test=test, list=listed, dialect="bigquery")


def quantified(node: exp.Expr, _dialect: str) -> exp.Expr | None:
    """A comparison with ANY or ALL as IN, as the comparisons with the elements written, or as the
    comparison with each element counted.

    None for any other node."""
    if not isinstance(node, _COMPARISONS):
        return None
    compared = _compared_with(node)
    if compared is None:
        return None
    every, held = compared
    membership = isinstance(node, exp.NEQ if every else exp.EQ)
    elements = _written(held, node.this)
    if elements is not None:
        return _of_elements(node, every, membership, elements)
    bound = _uncast(held)
    if isinstance(bound, exp.Null):
        return _null()
    rows = _query(held)
    if membership:
        of = (
            {"unnest": exp.Unnest(expressions=[held.copy()])}
            if rows is None
            else {"query": exp.Subquery(this=rows.copy())}
        )
        form: exp.Expr = exp.In(this=node.this.copy(), **of)
        form = exp.Not(this=form) if every else form
    else:
        listed = held if rows is None else exp.Array(expressions=[rows.copy()])
        form = _counted(node, every, listed)
    if rows is None and not isinstance(bound, exp.Parameter):
        told = exp.Not(this=exp.Is(this=held.copy(), expression=exp.Null()))
        return exp.Case(ifs=[exp.If(this=told, true=form)])
    # NOT and IN do not bind as a comparison does.
    if membership and not isinstance(node.parent, exp.Paren):
        form = exp.Paren(this=form)
    if isinstance(bound, exp.Parameter):
        form.meta[_OF_PARAMETER] = (int(bound.name), every)
    return form


def memberships(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each comparison with ANY or ALL in BigQuery's form, in place."""
    # The innermost first: a list that holds a comparison of its own is copied as rewritten.
    for comparison in reversed(list(tree.find_all(*_COMPARISONS))):
        form = quantified(comparison, "bigquery")
        if form is None:
            continue
        if comparison is tree:
            return form
        comparison.replace(form)
    return tree


def _holds_none(value: object) -> bool:  # object-ok: any bound value
    """Whether ``value``, bound as a list, holds no value: it is null, empty, or of nulls."""
    return value is None or (
        isinstance(value, (list, tuple)) and all(element is None for element in value)
    )


def without_values(
    values: Sequence[object],  # object-ok: the statement's bound values, of any bindable type
) -> Callable[[exp.Expr], exp.Expr] | None:
    """A tree wrapper (``bind_style``) that writes each comparison with ANY or ALL of a bound list
    that holds no value as what PostgreSQL answers of it: ANY false and ALL true of an empty one,
    null of a null one and of one of nulls. None where ``values`` ($1 first) hold no such list."""
    holding_none = {n: value for n, value in enumerate(values, start=1) if _holds_none(value)}
    if not holding_none:
        return None

    def wrap(tree: exp.Expr) -> exp.Expr:
        for node in list(tree.find_all(exp.Paren, exp.Not, exp.In, exp.Subquery)):
            number, every = node.meta.get(_OF_PARAMETER, (None, False))
            if number in holding_none:
                value = holding_none[number]
                node.replace(exp.Boolean(this=every) if value in ([], ()) else _null())
        return tree

    return wrap
