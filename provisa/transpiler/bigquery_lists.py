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
have, in the forms it has (REQ-913, REQ-2236: polyfill.quantified's rows):

* ``= ANY`` and ``<> ALL`` as membership, ``x IN UNNEST(list)`` and ``x IN (query)``, and its
  ``NOT``, which answer as PostgreSQL's do over no element and over a null;
* every other as the comparison with each element, counted (:data:`_ANY`, :data:`_ALL`), a query's
  rows read as a list.

A null list is an empty one to ``UNNEST``, so one that may be null is tested for it first, and
answers null as PostgreSQL's does."""

# Requirements: REQ-913, REQ-2236

from __future__ import annotations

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


def _element_type(value: exp.Expr) -> exp.DataType | None:
    """The type the statement says of ``value``; None where it says none (a column)."""
    said = function_types.argument_type(value)
    return None if said is None else exp.DataType.build(said, dialect="postgres")


def _listed(held: exp.Expr, value: exp.Expr) -> exp.Expr:
    """``held``, not a query, as a list: the text of one as its elements, each of the type the
    statement says of the ``value`` compared, and a VALUES of one column as its values."""
    if isinstance(held, exp.Values):
        return exp.Array(expressions=[row.expressions[0].copy() for row in held.expressions])
    if not (isinstance(held, exp.Literal) and held.is_string):
        return held
    try:
        texts = array_elements(held.this)
    except NotAnArrayLiteral:
        return held  # no array's text: BigQuery refuses it, as PostgreSQL does
    elements = [exp.null() if t is None else exp.Literal.string(t) for t in texts]
    to = _element_type(value)
    if to is not None:
        elements = [exp.Cast(this=e, to=to.copy()) for e in elements]
    return exp.Array(expressions=elements)


def _never_null(listed: exp.Expr) -> bool:
    """Whether ``listed`` is a list the statement writes, cast or not."""
    while isinstance(listed, (exp.Cast, exp.Paren)):
        listed = listed.this
    return isinstance(listed, exp.Array)


def quantified(node: exp.Expr, _dialect: str) -> exp.Expr | None:
    """A comparison with ANY or ALL as IN, or as the comparison with each element counted.

    None for any other node."""
    if not isinstance(node, _COMPARISONS):
        return None
    compared = _compared_with(node)
    if compared is None:
        return None
    every, held = compared
    value = node.this
    rows = isinstance(held, exp.Query)
    if isinstance(node, exp.NEQ if every else exp.EQ):
        if rows:
            form: exp.Expr = exp.In(this=value.copy(), query=exp.Subquery(this=held.copy()))
            return exp.Paren(this=exp.Not(this=form) if every else form)
        listed = _listed(held, value)
        form = exp.In(this=value.copy(), unnest=exp.Unnest(expressions=[listed.copy()]))
        form = exp.Not(this=form) if every else form
    else:
        listed = exp.Array(expressions=[held.copy()]) if rows else _listed(held, value)
        test = type(node)(this=value.copy(), expression=exp.column("_element"))
        form = fill(_ALL if every else _ANY, test=test, list=listed, dialect="bigquery")
    if _never_null(listed):
        # NOT and IN do not bind as a comparison does.
        return form if isinstance(form, exp.Subquery) else exp.Paren(this=form)
    told = exp.Not(this=exp.Is(this=listed.copy(), expression=exp.Null()))
    return exp.Case(ifs=[exp.If(this=told, true=form)])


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
