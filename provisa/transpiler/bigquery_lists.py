# Copyright (c) 2026 Kenneth Stott
# Canary: aeae3616-73d4-4f33-933e-84840c727576
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A value tested against a list, ``x = ANY(list)`` and ``x <> ALL(list)``, as BigQuery has it
(REQ-913): ``x IN UNNEST(list)`` and ``NOT x IN UNNEST(list)``. Over a list, an empty list and a
list holding a null these answer as PostgreSQL's do. A null list is an empty one to ``UNNEST``, so
a list the statement computes is tested for null first; a bound one that is null is refused where
it is sent (``executor.drivers.bigquery.query_job``)."""

# Requirements: REQ-913

from __future__ import annotations

import sqlglot.expressions as exp


def _list_of(comparison: exp.EQ | exp.NEQ) -> exp.Expr | None:
    """The list ``comparison`` tests its left side against for membership: ``= ANY (list)`` or
    ``<> ALL (list)``; None for any other comparison, one against a query's rows included."""
    held = comparison.expression
    if isinstance(comparison, exp.EQ):
        if not isinstance(held, exp.Any):
            return None
        listed = held.this
    elif isinstance(held, exp.All):
        listed = held.this
    elif isinstance(held, exp.Anonymous) and held.name.upper() == "ALL":
        (listed,) = held.expressions  # sqlglot reads ALL of anything but a query as a call
    else:
        return None
    listed = listed.unnest()
    return None if isinstance(listed, exp.Query) else listed


def _never_null(listed: exp.Expr) -> bool:
    """Whether ``listed`` is a bound list or one the statement writes, cast or not."""
    while isinstance(listed, (exp.Cast, exp.Paren)):
        listed = listed.this
    return isinstance(listed, (exp.Parameter, exp.Placeholder, exp.Array))


def memberships(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each membership test of a list in BigQuery's form, in place."""
    # The innermost first: a list that holds a test of its own is copied as rewritten.
    for comparison in reversed(list(tree.find_all(exp.EQ, exp.NEQ))):
        listed = _list_of(comparison)
        if listed is None:
            continue
        form: exp.Expr = exp.In(
            this=comparison.this, unnest=exp.Unnest(expressions=[listed.copy()])
        )
        if isinstance(comparison, exp.NEQ):
            form = exp.Not(this=form)
        if not _never_null(listed):
            told = exp.Not(this=exp.Is(this=listed.copy(), expression=exp.Null()))
            form = exp.Case(ifs=[exp.If(this=told, true=form)])
        elif not isinstance(comparison.parent, exp.Paren):
            form = exp.Paren(this=form)  # NOT and IN do not bind as = and <> do
        comparison.replace(form)
    return tree
