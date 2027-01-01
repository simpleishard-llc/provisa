# Copyright (c) 2026 Kenneth Stott
# Canary: bdfef325-024f-4323-97e8-b2f9a9321bac
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Two reads of one table that are two rows of it, compared with each other (REQ-345, REQ-603).

A MATCH takes a relationship once, so each two of its hops that could read one row are held apart.
The graph translator says so as a filter over the table, ``NOT EXISTS (SELECT 1 FROM t AS again
WHERE again.k = a.k AND again.k = b.k)``, which the relationship guard judges as it judges any
filter, and marks the condition (:func:`held_apart`). Once the statement is judged, the pipeline
writes each marked condition as the comparison of the two rows it stands for
(:func:`compared_directly`), which reads no table again.

Only the marked node is rewritten, never one that reads like it: the mark is keyed
(``trusted_mark``), so no statement's text carries it, and a comparison a client writes is judged
as written."""

# Requirements: REQ-345, REQ-603, REQ-039

from __future__ import annotations

from typing import cast

import sqlglot.expressions as exp

from provisa.core.domain_policy import trusted_mark

#: On the condition that two reads of one table are two rows of it.
_HELD_APART = trusted_mark("provisa_held_apart")  # REQ-039: keyed, as every trusted mark is


def held_apart(table: exp.Expr, pairs: list[tuple[exp.Expr, exp.Expr, exp.Expr]]) -> exp.Expr:
    """That no row of ``table`` is both of two rows read from it: each of ``pairs`` is a column of
    ``table`` and the same column of the one row and of the other. Marked for
    :func:`compared_directly`."""
    agree = [
        exp.EQ(this=column.copy(), expression=read)
        for column, left, right in pairs
        for read in (left, right)
    ]
    found = exp.select(exp.Literal.number(1)).from_(table).where(exp.and_(*agree))
    condition = exp.Not(this=exp.Exists(this=found))
    condition.meta[_HELD_APART] = True
    return condition


def compared_directly(tree: exp.Expr) -> exp.Expr:
    """``tree``, a statement already judged, with each condition :func:`held_apart` made written as
    the comparison of the two rows themselves, in place."""
    for condition in [n for n in tree.find_all(exp.Not) if n.meta.get(_HELD_APART)]:
        condition.replace(_comparison(condition))
    return tree


def _comparison(condition: exp.Expr) -> exp.Expr:
    """The two rows of a :func:`held_apart` condition, compared: 0 where they are equal in every
    column, else 1. Both rows are of the table, so a row equal to both is each of them, and a null equals
    nothing: the filter finds no row then, and holds, as the CASE falls to its ELSE.

    Equalities alone, as in the filter: a join may read the real value of a key its role reads
    masked or is not served, and only in an equality (``stage2.approved_join_key``), so a test
    that a key is null would read its mask, or be refused.

    Told as not 0, never as 1: PostgreSQL takes an expression equal to a constant to keep few rows
    and one unequal to it to keep nearly all, as this does, and orders its joins by that."""
    agree = condition.this.this.args["where"].this
    # The columns as the statement reads them now: held_apart wrote each pair's two in turn.
    reads = [cast(exp.EQ, equality).expression for equality in agree.flatten()]
    pairs = zip(reads[::2], reads[1::2], strict=True)
    same = exp.and_(*(exp.EQ(this=a.copy(), expression=b.copy()) for a, b in pairs))
    told = exp.Case(
        ifs=[exp.If(this=same, true=exp.Literal.number(0))], default=exp.Literal.number(1)
    )
    return exp.NEQ(this=told, expression=exp.Literal.number(0))
