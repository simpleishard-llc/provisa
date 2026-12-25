# Copyright (c) 2026 Kenneth Stott
# Canary: b2d95c71-3e08-4f6d-8a17-c64f0e2b7d39
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``string_agg(value, delimiter ORDER BY ...)`` and ``array_agg(value ORDER BY ...)`` on ClickHouse
(REQ-2167, REQ-2474).

ClickHouse's aggregates take no order: ``groupConcat(',')(x ORDER BY x)`` is a syntax error. So the
values are grouped beside their sort keys, the pairs sorted by the keys, and the values joined, or
listed. string_agg leaves a null value out and array_agg keeps it; of no value, or no row, the
answer is NULL, as PostgreSQL's is. Each key is sorted behind a flag that places its nulls where the
statement orders them.

One sort goes one way, so keys of both directions are refused by name, and so are the call over a
window and a string_agg whose delimiter is no constant text. An array_agg of arrays in an order is
refused by its grid row (polyfill.clickhouse), whose form of arrays reads them unordered."""

# Requirements: REQ-2167, REQ-2474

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
#: array_agg's: each value in a tuple, which a grouping keeps whatever it holds, a null too.
_LISTED_PAIRS = "groupArrayIf(tuple(__value, __keys), __kept)"
_LISTED_DISTINCT_PAIRS = "groupUniqArrayIf(tuple(__value, __keys), __kept)"
_LISTED = "if(countIf(__kept) = 0, NULL, arrayMap(_t -> _t.1, __sorted))"
_ASCENDING = "arraySort(_t -> _t.2, __pairs)"
_DESCENDING = "arrayReverseSort(_t -> _t.2, __pairs)"


def _form(written: str, **holes: exp.Expr | list[exp.Expr]) -> exp.Expr:
    return fill(written, dialect=_DIALECT, **holes)


def _refused(function: str, what: str) -> Exception:
    from provisa.transpiler.function_macros import RowRefused

    refusal = Refusal("0A000", f"{function}() {what} has no form on clickhouse")
    return RowRefused(function, _DIALECT, refusal)


def _keys(order: exp.Order, descending: bool) -> exp.Expr:
    """The tuple one row's keys sort by: before each, whether it is null (or is not), so that a
    null comes first or last as the statement says, whichever way the pairs are sorted."""
    keys: list[exp.Expr] = []
    for key in order.expressions:
        nulls_sort_last = bool(key.args.get("nulls_first")) is descending
        keys.append(_form("isNull(__k)" if nulls_sort_last else "isNotNull(__k)", k=key.this))
        keys.append(key.this.copy())
    return exp.Anonymous(this="tuple", expressions=keys)


def _descending(function: str, order: exp.Order) -> bool:
    """Whether every key of ``order`` sorts down; keys of both directions are refused by name."""
    directions = {bool(key.args.get("desc")) for key in order.expressions}
    if len(directions) > 1:
        raise _refused(function, "ordered both ascending and descending")
    return directions.pop()


def _sorted_pairs(
    order: exp.Order, value: exp.Expr, pairs: str, kept: exp.Expr, descending: bool
) -> exp.Expr:
    """The pairs of ``value`` and ``order``'s keys, of the rows ``kept`` holds of, in order."""
    grouped = _form(pairs, value=value, keys=_keys(order, descending), kept=kept)
    return _form(_DESCENDING if descending else _ASCENDING, pairs=grouped)


def _joined(call: exp.GroupConcat, order: exp.Order, only: exp.Expr | None) -> exp.Expr:
    """string_agg ``call``, whose value is ordered by ``order``, of the rows ``only`` (its FILTER)
    holds of."""
    descending = _descending("string_agg", order)
    value, pairs = order.this, _PAIRS
    if isinstance(value, exp.Distinct):
        # PostgreSQL orders a DISTINCT call by its own value alone: one pair a value.
        (value,), pairs = value.expressions, _DISTINCT_PAIRS
    kept = _form("isNotNull(__value)", value=value)
    if only is not None:
        kept = _form("__kept AND (__only)", kept=kept, only=only)
    in_order = _sorted_pairs(order, value, pairs, kept, descending)
    delimiter = call.args["separator"]
    if not (isinstance(delimiter, exp.Literal) and delimiter.is_string):
        raise _refused("string_agg", "of an order and a delimiter that is no constant text")
    return _form(_JOINED, kept=kept, sorted=in_order, delimiter=delimiter)


def _listed(order: exp.Order, only: exp.Expr | None) -> exp.Expr:
    """array_agg of ``order``'s value in its order, of the rows ``only`` (its FILTER) holds of."""
    descending = _descending("array_agg", order)
    value, pairs = order.this, _LISTED_PAIRS
    if isinstance(value, exp.Distinct):
        (value,), pairs = value.expressions, _LISTED_DISTINCT_PAIRS
    kept = exp.true() if only is None else only
    in_order = _sorted_pairs(order, value, pairs, kept, descending)
    return _form(_LISTED, kept=kept, sorted=in_order)


def _unqualified(node: exp.Expr) -> exp.Expr:
    """What pg_catalog qualifies: a call, or its FILTER, which sqlglot reads as a column that
    pg_catalog is the table of (its ``this`` a call, not a name)."""
    if isinstance(node, exp.Column) and isinstance(node.this, exp.Filter):
        return node.this if node.table.lower() == "pg_catalog" else node
    if isinstance(node, exp.Dot) and node.this.name.lower() == "pg_catalog":
        return node.expression
    return node


def _array_agg_order(call: exp.Expr) -> exp.Order | None:
    """The order of the array_agg ``call`` calls; None of any other node, and of a call of none."""
    if isinstance(call, exp.ArrayAgg):
        value = call.this
    elif isinstance(call, exp.Anonymous) and call.name.lower() == "array_agg":
        value = call.expressions[0] if len(call.expressions) == 1 else None
    else:
        return None
    return value if isinstance(value, exp.Order) else None


def ordered(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each ordered string_agg and array_agg in ClickHouse's form of it; one of no
    order is as it was."""
    if tree.find(exp.Order) is None:
        return tree

    def written(node: exp.Expr) -> exp.Expr:
        only = None
        call = _unqualified(node)
        if isinstance(call, exp.Filter):
            call, only = _unqualified(call.this), call.expression.this
        elif isinstance(node.parent, exp.Filter) and node.arg_key == "this":
            return node
        over = isinstance(node.parent, exp.Window) and node.arg_key == "this"
        if isinstance(call, exp.GroupConcat) and isinstance(call.this, exp.Order):
            if over:
                raise _refused("string_agg", "of an order over a window")
            return _joined(call, call.this, only)
        order = _array_agg_order(call)
        if order is None:
            return node
        if over:
            raise _refused("array_agg", "of an order over a window")
        return _listed(order, only)

    return tree.transform(written, copy=False)
