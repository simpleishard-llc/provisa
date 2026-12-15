# Copyright (c) 2026 Kenneth Stott
# Canary: e5e82b91-776e-4f46-a618-5486ee44e973
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A value compared with ANY (SOME) or ALL of a list or of a query's rows on DuckDB (REQ-913,
REQ-2236: polyfill.quantified's rows). DuckDB has both, and its own forms answer as PostgreSQL does
but of two lists: a null one, which it reads as an empty one, and one written as text with no cast,
which it does not read."""

# Requirements: REQ-913, REQ-2236

from __future__ import annotations

from collections.abc import Callable, Sequence

import sqlglot.expressions as exp

from provisa.transpiler.quantified_lists import (
    COMPARISONS,
    compared_with,
    filters,
    mark,
    of_elements,
    query_of,
    uncast,
    unknown,
    with_lists_told,
    written_elements,
)


def quantified(node: exp.Expr, _dialect: str) -> exp.Expr | None:
    """A comparison with ANY or ALL of a list that may be null, tested for it first.

    Of a list written as text it is the comparisons with its elements.

    None, or ``node`` itself, where DuckDB's own form stands."""
    if not isinstance(node, COMPARISONS):
        return None
    compared = compared_with(node)
    if compared is None:
        return None
    every, held = compared
    bound = uncast(held)
    if isinstance(bound, exp.Null):
        return unknown()
    if isinstance(held, exp.Literal):
        elements = written_elements(held, node.this)
        if elements is None:
            return None
        return of_elements(node, every, isinstance(node, exp.NEQ if every else exp.EQ), elements)
    if isinstance(bound, exp.Parameter):
        return mark(node, held, every)
    rows = query_of(held)
    if rows is not None and isinstance(held, exp.Array):
        # ARRAY(query), which DuckDB reads here as a query whose one row is the array.
        quantifier = exp.All if every else exp.Any
        return type(node)(
            this=node.this.copy(), expression=quantifier(this=exp.Subquery(this=rows.copy()))
        )
    if rows is not None or isinstance(bound, (exp.Array, exp.Values)):
        return None
    # Of a null list ANY is false there, which a filter reads as the null it should be.
    if not every and filters(node):
        return None
    return _of_a_list(node, held)


def _of_a_list(comparison: exp.Expr, held: exp.Expr) -> exp.Expr:
    """``comparison`` where its list ``held`` is not null; null where it is."""
    told = exp.Not(this=exp.Is(this=held.copy(), expression=exp.Null()))
    return exp.Case(ifs=[exp.If(this=told, true=comparison.copy())])


def _told(form: exp.Expr, _value: object, _every: bool) -> exp.Expr:  # object-ok: bound
    # The parameter stays in the statement: DuckDB refuses a value it does not name.
    compared = compared_with(form)
    assert compared is not None  # only a comparison is marked
    return _of_a_list(form, compared[1])


def without_values(
    values: Sequence[object],  # object-ok: the statement's bound values, of any bindable type
) -> Callable[[exp.Expr], exp.Expr] | None:
    """A tree wrapper (``bind_style``) that writes each comparison with ANY or ALL of a list bound
    to null as null; None where ``values`` hold no null."""
    return with_lists_told(values, lambda value: value is None, _told)
