# Copyright (c) 2026 Kenneth Stott
# Canary: b2d95c71-3e08-4f6d-8a17-c64f0e2b7d39
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``string_agg(value, delimiter ORDER BY ...)`` on ClickHouse (REQ-2167).

ClickHouse's groupConcat takes no order: ``groupConcat(',')(x ORDER BY x)`` is a syntax error. So
the values that are not null are grouped beside their sort keys, the pairs sorted by the keys, and
the values joined; of no value the answer is NULL, as PostgreSQL's is. Each key is sorted behind a
flag that places its nulls where the statement orders them.

One sort goes one way, so keys of both directions are refused by name, and so are the call over a
window and one whose delimiter is no constant text."""

# Requirements: REQ-2167

from __future__ import annotations

import sqlglot.expressions as exp

from provisa.transpiler.form_templates import fill
from provisa.transpiler.polyfill.notation import Refusal

_DIALECT = "clickhouse"
#: The pairs of a value and its keys, those of a null value left out.
_PAIRS = "groupArrayIf(tuple(assumeNotNull(__value), __keys), __kept)"
_DISTINCT_PAIRS = "groupUniqArrayIf(tuple(assumeNotNull(__value), __keys), __kept)"
_JOINED = (
    "if(countIf(__kept) = 0, NULL, arrayStringConcat(arrayMap(_t -> _t.1, __sorted), __delimiter))"
)
_ASCENDING = "arraySort(_t -> _t.2, __pairs)"
_DESCENDING = "arrayReverseSort(_t -> _t.2, __pairs)"


def _form(written: str, **holes: exp.Expr | list[exp.Expr]) -> exp.Expr:
    return fill(written, dialect=_DIALECT, **holes)


def _refused(what: str) -> Exception:
    from provisa.transpiler.function_macros import RowRefused

    refusal = Refusal("0A000", f"string_agg() {what} has no form on clickhouse")
    return RowRefused("string_agg", _DIALECT, refusal)


def _keys(order: exp.Order, descending: bool) -> exp.Expr:
    """The tuple one row's keys sort by: before each, whether it is null (or is not), so that a
    null comes first or last as the statement says, whichever way the pairs are sorted."""
    keys: list[exp.Expr] = []
    for key in order.expressions:
        nulls_sort_last = bool(key.args.get("nulls_first")) is descending
        keys.append(_form("isNull(__k)" if nulls_sort_last else "isNotNull(__k)", k=key.this))
        keys.append(key.this.copy())
    return exp.Anonymous(this="tuple", expressions=keys)


def _written(call: exp.GroupConcat, order: exp.Order, only: exp.Expr | None) -> exp.Expr:
    """``call``, whose value is ordered by ``order``, of the rows ``only`` (its FILTER) holds of."""
    directions = {bool(key.args.get("desc")) for key in order.expressions}
    if len(directions) > 1:
        raise _refused("ordered both ascending and descending")
    (descending,) = directions
    value, pairs = order.this, _PAIRS
    if isinstance(value, exp.Distinct):
        # PostgreSQL orders a DISTINCT call by its own value alone: one pair a value.
        (value,), pairs = value.expressions, _DISTINCT_PAIRS
    kept = _form("isNotNull(__value)", value=value)
    if only is not None:
        kept = _form("__kept AND (__only)", kept=kept, only=only)
    grouped = _form(pairs, value=value, keys=_keys(order, descending), kept=kept)
    in_order = _form(_DESCENDING if descending else _ASCENDING, pairs=grouped)
    delimiter = call.args["separator"]
    if not (isinstance(delimiter, exp.Literal) and delimiter.is_string):
        raise _refused("of an order and a delimiter that is no constant text")
    return _form(_JOINED, kept=kept, sorted=in_order, delimiter=delimiter)


def ordered(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each ordered string_agg in ClickHouse's form of it; one of no order is
    groupConcat as it was."""
    if tree.find(exp.GroupConcat) is None:
        return tree

    def written(node: exp.Expr) -> exp.Expr:
        only = None
        call = node
        if isinstance(node, exp.Filter):
            call, only = node.this, node.expression.this
        elif isinstance(node.parent, exp.Filter):
            return node
        if not isinstance(call, exp.GroupConcat) or not isinstance(call.this, exp.Order):
            return node
        if isinstance(node.parent, exp.Window):
            raise _refused("of an order over a window")
        return _written(call, call.this, only)

    return tree.transform(written, copy=False)
