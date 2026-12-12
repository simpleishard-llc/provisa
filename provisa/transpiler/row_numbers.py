# Copyright (c) 2026 Kenneth Stott
# Canary: 4adffc5f-0bb1-4e48-9393-0d8b1d315abd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``ROW_NUMBER()`` over rows in no order, as each target takes it (REQ-2405).

The compiler numbers the rows an answer's objects are built of with ``ROW_NUMBER() OVER ()``: the
number only tells one row from another."""

# Requirements: REQ-2405

from __future__ import annotations

import sqlglot.expressions as exp

#: The targets whose ranking functions must name an order, with the one that orders nothing.
_ORDER_OF_NONE = {
    "snowflake": exp.Null(),
    "databricks": exp.Null(),
    "spark": exp.Null(),
    "oracle": exp.Null(),
    # SQL Server takes no constant there, and takes a subquery of one.
    "tsql": exp.Subquery(this=exp.Select(expressions=[exp.Null()])),
}


def ordered(said: str, tree: exp.Expr, target_dialect: str) -> exp.Expr:
    """``tree`` with each unordered ROW_NUMBER() ordered by nothing where ``target_dialect``'s
    ranking functions must name an order."""
    of_none = _ORDER_OF_NONE.get(target_dialect)
    # REQ-913: walk-test, decides only the walk
    if of_none is None or "ROW_NUMBER" not in said.upper():
        return tree
    for window in _unordered(tree):
        order = exp.Ordered(this=of_none.copy(), desc=False, nulls_first=True)
        window.set("order", exp.Order(expressions=[order]))
    return tree


def unwindowed_laterals(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each row a lateral join reads named by a UUID, not numbered: Trino reads a
    lateral join's rows once and cannot decorrelate a window among them."""
    for window in _unordered(tree):
        if not window.args.get("partition_by") and window.find_ancestor(exp.Lateral) is not None:
            window.replace(exp.cast(exp.Uuid(), "varchar"))
    return tree


def _unordered(tree: exp.Expr) -> list[exp.Window]:
    return [
        w
        for w in tree.find_all(exp.Window)
        if isinstance(w.this, exp.RowNumber) and w.args.get("order") is None
    ]
