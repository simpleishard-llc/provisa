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

from provisa.transpiler.form_templates import fill
from provisa.transpiler.quantified_lists import (
    COMPARISONS,
    compared_with,
    holding_none,
    holds_none,
    mark,
    of_elements,
    placed,
    query_of,
    uncast,
    unknown,
    with_lists_told,
    written_elements,
)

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


def _each_cast(held: exp.Expr) -> exp.Expr:
    """``held``, a bound list cast to a list of dates or times, as the list of its elements each
    cast: BigQuery casts no array to one of another type, and the client may give each as text."""
    if not isinstance(held, exp.Cast) or not isinstance(uncast(held), exp.Parameter):
        return held
    to = held.to.expressions[0]
    if to.this == exp.DataType.Type.UUID:
        return uncast(held)  # a STRING to BigQuery, as the client gives it
    if to.this not in exp.DataType.TEMPORAL_TYPES:
        return held
    element = exp.Cast(this=exp.column("_element"), to=to.copy())
    return fill(
        "ARRAY(SELECT __element FROM UNNEST(__list) AS _element)",
        element=element,
        list=uncast(held),
        dialect="bigquery",
    )


def quantified(node: exp.Expr, _dialect: str) -> exp.Expr | None:
    """A comparison with ANY or ALL as IN, as the comparisons with the elements written, or as the
    comparison with each element counted.

    None for any other node."""
    if not isinstance(node, COMPARISONS):
        return None
    compared = compared_with(node)
    if compared is None:
        return None
    every, held = compared
    membership = isinstance(node, exp.NEQ if every else exp.EQ)
    elements = written_elements(held, node.this)
    if elements is not None:
        return of_elements(node, every, membership, elements)
    bound = uncast(held)
    if isinstance(bound, exp.Null):
        return unknown()
    rows = query_of(held)
    listed = _each_cast(held)
    if membership:
        of = (
            {"unnest": exp.Unnest(expressions=[listed.copy()])}
            if rows is None
            else {"query": exp.Subquery(this=rows.copy())}
        )
        form: exp.Expr = exp.In(this=node.this.copy(), **of)
        form = exp.Not(this=form) if every else form
    else:
        listed = listed if rows is None else exp.Array(expressions=[rows.copy()])
        form = _counted(node, every, listed)
    if rows is None and not isinstance(bound, exp.Parameter):
        told = exp.Not(this=exp.Is(this=held.copy(), expression=exp.Null()))
        return exp.Case(ifs=[exp.If(this=told, true=form)])
    # NOT and IN do not bind as a comparison does.
    return mark(placed(form, node) if membership else form, held, every)


def without_values(
    values: Sequence[object],  # object-ok: the statement's bound values, of any bindable type
) -> Callable[[exp.Expr], exp.Expr] | None:
    """A tree wrapper (``bind_style``) that writes each comparison with ANY or ALL of a bound list
    that holds no value as what PostgreSQL answers of it; None where ``values`` hold no such list."""
    return with_lists_told(values, holds_none, holding_none)
