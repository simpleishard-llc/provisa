# Copyright (c) 2026 Kenneth Stott
# Canary: a93cec5e-e480-4380-8e4b-3254ed8c2f1f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A metric's condition is also the statement's WHERE where that cannot change the result
(REQ-2462).

A metric has no filter field: its filter is a condition inside its expression, such as
``SUM(CASE WHEN orders.status = 'paid' THEN orders.amount END)``. :func:`with_metric_condition`
adds that condition to the statement's WHERE, so the source skips the rows no aggregate reads.

It does so only where every value and every row stay the same:

- the statement has no grouping, HAVING, QUALIFY, DISTINCT and no window, so it is one row
  whatever rows it reads, and an aggregate over no rows reads as over rows it ignores all of;
- every aggregate of the select list ignores the rows the condition leaves out: an aggregate with
  ``FILTER (WHERE c)``, else a NULL-ignoring aggregate (:data:`_NULL_IGNORING`) of a searched
  CASE (an IF too) whose ELSE is absent, else NULL; its condition is its WHEN conditions joined
  by OR;
- no column, star and no unknown function stands outside those aggregates;
- each condition is built of columns, literals (a literal cast to a type too), comparisons and
  boolean connectives only (:data:`_CONDITION_NODES`): no function, so evaluating it once more
  raises nothing new and reads the same. A function call, a cast of a column and a simple
  ``CASE x WHEN v`` leave the statement as it was.

The conditions of several aggregates are joined by OR. Anything else leaves the statement as it
was. Row rules and masks apply afterwards, to the WHERE as to the select list, through the
governed relation each table is read through (``compiler.governed_relation``).

The added condition is marked (:data:`METRIC_CONDITION`), so the caller's own WHERE stays
distinguishable from it (``compiler.prepared`` splices only the caller's literals).
"""

# Requirements: REQ-2462

from __future__ import annotations

from sqlglot import expressions as exp

from provisa.core.domain_policy import trusted_mark

#: Meta key on the condition node :func:`with_metric_condition` adds to a WHERE: keyed with this
#: process's secret, so no statement's text can mark its own WHERE as a metric's condition (a
#: ``/* sqlglot.meta ... */`` comment sets node meta from text).
METRIC_CONDITION = trusted_mark("provisa_metric_condition")

#: Aggregates whose value ignores a row whose argument is NULL; over no rows each is NULL, COUNT 0.
_NULL_IGNORING: tuple[type[exp.Expr], ...] = (
    exp.Sum,
    exp.Avg,
    exp.Min,
    exp.Max,
    exp.Count,
    exp.Stddev,
    exp.StddevPop,
    exp.StddevSamp,
    exp.Variance,
    exp.VariancePop,
)

#: What a condition may be built of to be added to the WHERE.
_CONDITION_NODES: tuple[type[exp.Expr], ...] = (
    exp.Column,
    exp.Identifier,
    exp.Literal,
    exp.Boolean,
    exp.Null,
    exp.Neg,
    exp.Paren,
    exp.Tuple,
    exp.EQ,
    exp.NEQ,
    exp.GT,
    exp.GTE,
    exp.LT,
    exp.LTE,
    exp.NullSafeEQ,
    exp.NullSafeNEQ,
    exp.And,
    exp.Or,
    exp.Not,
    exp.In,
    exp.Between,
    exp.Like,
    exp.ILike,
    exp.Is,
)

#: Clauses under which the statement is not one row of its aggregates.
_REFUSING_CLAUSES = ("group", "having", "qualify", "distinct", "windows", "connect", "pivots")

#: Nodes that, outside an aggregate, may read a row the condition leaves out.
_OUTSIDE_REFUSED: tuple[type[exp.Expr], ...] = (
    exp.Column,
    exp.Star,
    exp.Anonymous,
    exp.Window,
    exp.Subquery,
    exp.Select,
)


def in_metric_condition(node: exp.Expr) -> bool:
    """Whether ``node`` lies within a condition :func:`with_metric_condition` added."""
    current: exp.Expr | None = node
    while current is not None:
        if current.meta.get(METRIC_CONDITION):
            return True
        current = current.parent
    return False


def _plain_condition(condition: exp.Expr) -> bool:
    """Whether ``condition`` is built of :data:`_CONDITION_NODES` only, a literal cast to a type
    (``DATE '2026-01-01'``) counting as a literal."""
    if isinstance(condition, exp.Cast):
        return isinstance(condition.this, exp.Literal)
    if not isinstance(condition, _CONDITION_NODES):
        return False
    return all(_plain_condition(child) for child in condition.iter_expressions())


def _reads_no_row(value: exp.Expr | None) -> bool:
    """A CASE's ELSE (an IF's false branch) that reads no row: absent, else NULL."""
    if value is None:
        return True
    return isinstance(value, exp.Null)


def _argument_condition(argument: exp.Expr) -> exp.Expr | None:
    """The condition under which ``argument`` is not NULL, where it is a searched CASE (an IF
    too) whose every other outcome is NULL: its WHEN conditions joined by OR. None otherwise."""
    while isinstance(argument, exp.Paren):
        argument = argument.this
    if isinstance(argument, exp.Case):
        if argument.args.get("this") is not None:
            return None  # a simple CASE x WHEN v: its conditions are not written out
        if not _reads_no_row(argument.args.get("default")):
            return None
        whens = [when.this for when in argument.args["ifs"]]
        return whens[0] if len(whens) == 1 else exp.or_(*[w.copy() for w in whens])
    if isinstance(argument, exp.If) and _reads_no_row(argument.args.get("false")):
        return argument.this
    return None


def _aggregate_condition(node: exp.Expr) -> exp.Expr | None:
    """The condition of the one aggregate ``node``: every row it reads satisfies it. None where
    the aggregate may read a row whatever it holds."""
    if isinstance(node, exp.Filter):
        where = node.expression
        if not isinstance(node.this, exp.AggFunc) or not isinstance(where, exp.Where):
            return None
        return where.this
    if not isinstance(node, _NULL_IGNORING) or node.expressions:
        return None
    argument = node.this
    if isinstance(argument, exp.Distinct):
        if len(argument.expressions) != 1:
            return None
        argument = argument.expressions[0]
    if argument is None or isinstance(argument, exp.Star):
        return None
    return _argument_condition(argument)


def _is_aggregate(node: exp.Expr) -> bool:
    """An aggregate of a select item: a FILTER with its aggregate, else an aggregate no FILTER
    wraps."""
    if isinstance(node, exp.Filter):
        return True
    return isinstance(node, exp.AggFunc) and not isinstance(node.parent, exp.Filter)


def _aggregates(item: exp.Expr) -> list[exp.Expr] | None:
    """The outermost aggregates of select item ``item``; None where a column, star, unknown
    function, window and subquery stands outside them, and where a window, subquery is inside."""
    found: list[exp.Expr] = []
    pending: list[exp.Expr] = [item]
    while pending:
        node = pending.pop()
        if _is_aggregate(node):
            if any(isinstance(n, (exp.Window, exp.Subquery, exp.Select)) for n in node.walk()):
                return None
            found.append(node)
            continue
        if isinstance(node, _OUTSIDE_REFUSED):
            return None
        pending.extend(node.iter_expressions())
    return found


def with_metric_condition(select: exp.Select) -> exp.Select:
    """``select`` with its aggregates' conditions joined by OR added to its WHERE, where that
    cannot change any value and any row of its result (see the module docstring); ``select`` as
    it is otherwise. Changes ``select`` in place and returns it."""
    if any(select.args.get(clause) for clause in _REFUSING_CLAUSES):
        return select
    conditions: list[exp.Expr] = []
    for item in select.expressions:
        aggregates = _aggregates(item)
        if aggregates is None:
            return select
        for aggregate in aggregates:
            condition = _aggregate_condition(aggregate)
            if condition is None:
                return select
            if not _plain_condition(condition):
                return select
            if condition not in conditions:
                conditions.append(condition)
    if not conditions:
        return select
    if len(conditions) == 1:
        joined = conditions[0].copy()
    else:
        joined = exp.or_(*[c.copy() for c in conditions])
    added = exp.Paren(this=joined)
    added.meta[METRIC_CONDITION] = True
    where = select.args.get("where")
    if where is None:
        select.set("where", exp.Where(this=added))
        return select
    own = where.this
    caller = own if isinstance(own, exp.Paren) else exp.Paren(this=own)
    select.set("where", exp.Where(this=exp.And(this=caller, expression=added)))
    return select
