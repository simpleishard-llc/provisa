# Copyright (c) 2026 Kenneth Stott
# Canary: f80d3687-c5aa-41e5-a4c9-c01a46f7be19
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The visited-relationship checks the graph compiler writes into a walk (REQ-348, REQ-603).

A variable-length walk keeps Cypher's trail rule: its recursive step refuses an edge already on
the walk's trail. On a relationship of a table to itself that check names two rows of the table
by something other than an equality of their columns, which the relationship guard refuses
(provisa.compiler.join_guard). The maintainer's decision (2026-11-03): the guard exempts the
walk's own trail check, and only it. The compiler records each check it writes, as PostgreSQL
SQL; the guard skips a condition only when it is one of those, written exactly so. A statement
a client writes has no recorded check of its own making.

A walk written out hop by hop reads a node's keys through its relations, where governance puts
each column as the role reads it: masked, a key joins nothing, or everything. The compiler marks
the keys it reads of a table to join on and to name a relationship taken by (:func:`as_key`), and
gives each a column of its own, which nothing the statement answers reads. Governance carries the
real value there (``stage2.approved_join_key``), as it does for a join's own condition (REQ-603).
The mark is keyed (``trusted_mark``): no column a client writes carries it."""

from __future__ import annotations

from collections import OrderedDict

import sqlglot.expressions as exp

from provisa.core.domain_policy import trusted_mark

#: On a column: a walk reads it as a key. On a condition: it is a check the compiler recorded.
_KEY = trusted_mark("provisa_walk_key")  # REQ-039: keyed, as every trusted mark is
_WITHHELD = trusted_mark("provisa_withheld_key")
_CHECK = trusted_mark("provisa_walk_check")  # REQ-039: keyed

#: How many distinct checks are kept: one per walk shape a model's relationships give, and one per
#: pair of a walk and a pattern beside it, named as the statement names them. A translation kept
#: past that records its own again (:func:`recall`).
_KEPT = 4096
_RECORDED: OrderedDict[str, None] = OrderedDict()


def _written(condition: exp.Expr) -> str:
    return condition.sql(dialect="postgres")


def record(condition: exp.Expr) -> exp.Expr:
    """``condition``, recorded as a walk's trail check the compiler wrote."""
    condition.meta[_CHECK] = True
    _keep(_written(condition))
    return condition


def _keep(written: str) -> None:
    _RECORDED[written] = None
    _RECORDED.move_to_end(written)
    while len(_RECORDED) > _KEPT:
        _RECORDED.popitem(last=False)


def record_as_named(tree: exp.Expr) -> None:
    """Record again each check in ``tree``, whose columns were named anew since it was recorded."""
    for condition in list(tree.find_all(exp.EQ)):
        if condition.meta.get(_CHECK):
            record(condition)


def checks_of(tree: exp.Expr) -> tuple[str, ...]:
    """Each check in ``tree``, as it was recorded: what a kept translation of it holds."""
    return tuple(
        _written(condition)
        for condition in tree.find_all(exp.EQ, exp.Or)
        if condition.meta.get(_CHECK)
    )


def recall(checks: tuple[str, ...]) -> None:
    """Record ``checks`` again, a kept translation's (:func:`checks_of`), which is governed anew
    without being translated anew: others recorded since may have taken their place."""
    for written in checks:
        _keep(written)


def as_key(column: exp.Column) -> exp.Column:
    """``column``, of a table, marked as one a walk reads as a key, in place."""
    column.meta[_KEY] = True
    return column


def is_key(column: exp.Expr) -> bool:
    """Whether ``column`` is marked as one a walk reads as a key (:func:`as_key`)."""
    return bool(column.meta.get(_KEY))


def withheld(column: exp.Column) -> exp.Column:
    """``column``, marked in place as a key column the role is not served, read of a derived
    relation that carries none: governance refuses it as the table's own (V003)."""
    column.meta[_WITHHELD] = True
    return column


def not_withheld(column: exp.Column) -> None:
    """Take the mark of :func:`withheld` off ``column``, which no answer holds after all."""
    column.meta.pop(_WITHHELD, None)


def is_withheld(column: exp.Expr) -> bool:
    """Whether ``column`` is marked as a key the role is not served (:func:`withheld`)."""
    return bool(column.meta.get(_WITHHELD))


def keys_marked(tree: exp.Expr) -> list[str]:
    """The place of each column of ``tree`` marked as a key among its columns, in the order read:
    an outcome kept under a statement's text or shape is keyed by these too, since neither says
    which columns are marked."""
    return [str(i) for i, column in enumerate(tree.find_all(exp.Column)) if is_key(column)]


def compiled(condition: exp.Expr) -> bool:
    """Whether ``condition`` is a trail check the compiler wrote, exactly as it wrote it."""
    return _written(condition) in _RECORDED
