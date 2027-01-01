# Copyright (c) 2026 Kenneth Stott
# Canary: 5e8a2f61-c70b-4d39-9b14-3fd6e1a8c052
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A FROM list with a RIGHT or FULL JOIN beside a comma or a CROSS JOIN, on ClickHouse (REQ-2167).

PostgreSQL joins each item of a FROM list by itself and then takes every pairing of the items:
``FROM n, t RIGHT JOIN w ON ...`` pairs ``n`` with the join of ``t`` and ``w``. ClickHouse takes a
comma for one more join, from left to right, so there ``w`` keeps its rows whatever ``n`` holds. An
inner or a left join reads the same rows either way. The item holding the RIGHT or FULL JOIN is
written first, where both read it alike. ClickHouse has no parentheses around a join, so a list
with two such items is refused by name.

ClickHouse 26 also drops the rows a RIGHT JOIN keeps where a comma or a CROSS JOIN follows it and
no column of its left side is read, and keeps them where the same join is written ``ON TRUE``."""

# Requirements: REQ-2167

from __future__ import annotations

from typing import NamedTuple

import sqlglot.expressions as exp

from provisa.transpiler.polyfill.notation import Refusal

_DIALECT = "clickhouse"


def _refused(what: str) -> Exception:
    from provisa.transpiler.function_macros import RowRefused

    refusal = Refusal("0A000", f"{what} has no form on {_DIALECT}: write each join as a subquery")
    return RowRefused("join", _DIALECT, refusal)


def _is_comma(join: exp.Join) -> bool:
    return not any(value for name, value in join.args.items() if name != "this")


def _keeps_the_right(join: exp.Join) -> bool:
    return (join.args.get("side") or "").upper() in ("RIGHT", "FULL")


class _Item(NamedTuple):
    """One item of a FROM list: the relation it starts with, and the joins hung on it."""

    relation: exp.Expr
    joins: list[exp.Join]

    @property
    def keeps_the_right(self) -> bool:
        """Whether it holds a RIGHT or FULL JOIN."""
        return any(_keeps_the_right(join) for join in self.joins)


def _stars_named(select: exp.Select, items: list[_Item]) -> None:
    """``*`` in ``select``'s list as each relation's own, in the order the statement has them."""
    stars = [shown for shown in select.expressions if isinstance(shown, exp.Star)]
    if not stars:
        return
    joins = [join for item in items for join in item.joins]
    names = [r.alias_or_name for i in items for r in (i.relation, *(j.this for j in i.joins))]
    merged = any(join.args.get("using") or join.args.get("method") for join in joins)
    excepted = any(any(star.args.values()) for star in stars)
    if merged or excepted or not all(names) or len(set(names)) < len(names):
        raise _refused("* of a FROM list with a RIGHT or FULL JOIN after a comma")
    named: list[exp.Expr] = []
    for shown in select.expressions:
        if isinstance(shown, exp.Star):
            named += [
                exp.Column(this=exp.Star(), table=exp.to_identifier(name, quoted=True))
                for name in names
            ]
        else:
            named.append(shown)
    select.set("expressions", named)


def _is_cross(join: exp.Join) -> bool:
    """Whether ``join`` pairs every row: a comma, or a CROSS JOIN of a relation (of an array it is
    ClickHouse's ARRAY JOIN)."""
    plain = not any(v for name, v in join.args.items() if name not in ("this", "kind"))
    kind = (join.args.get("kind") or "").upper()
    return plain and kind in ("", "CROSS") and not isinstance(join.this, exp.Unnest)


def _first_written(select: exp.Select, joins: list[exp.Join]) -> list[exp.Join]:
    """``select``'s joins with the item of its FROM list that holds a RIGHT or FULL JOIN first."""
    listed = select.args["from_"]
    items = [_Item(listed.this, [])]
    for join in joins:
        if _is_comma(join):
            items.append(_Item(join.this, []))
        else:
            items[-1].joins.append(join)
    kept = [item for item in items if item.keeps_the_right]
    if len(kept) > 1:
        raise _refused("a FROM list with a RIGHT or FULL JOIN in two of its items")
    (first,) = kept
    if first is items[0]:
        return joins
    _stars_named(select, items)
    written = list(first.joins)
    for item in items:
        if item is not first:
            written += [exp.Join(this=item.relation), *item.joins]
    listed.set("this", first.relation)
    return written


def ordered(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each FROM list an item of which holds a RIGHT or FULL JOIN written with that
    item first, and every pairing after that join ``ON TRUE``."""
    for select in list(tree.find_all(exp.Select)):
        joins = select.args.get("joins") or []
        if not any(_keeps_the_right(join) for join in joins):
            continue
        written = _first_written(select, joins)
        kept = False
        for at, join in enumerate(written):
            if kept and _is_cross(join):
                written[at] = exp.Join(this=join.this, on=exp.true())
            kept = kept or _keeps_the_right(join)
        select.set("joins", written)
    return tree
