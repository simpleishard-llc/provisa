# Copyright (c) 2026 Kenneth Stott
# Canary: 9d4e1c7a-2b58-4f63-a0e9-6c3b8f12d7e5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A column compared with a constant ``date ± interval`` that is midnight, compared with that date
(issue #430). PostgreSQL folds the sum to a timestamp, and pg_clickhouse pushes a timestamp
constant to ClickHouse as its text ('1995-01-01 00:00:00'), which a Date column cannot read. A
column compared with a midnight timestamp and with its date gives the same rows whatever the
column's type (a date, a timestamp, a timestamptz: the date is read as that midnight), so the
comparison is written with the typed date literal, which every foreign data wrapper pushes as a
date. A sum that is not midnight, or one not compared with a column, is left as written."""

from __future__ import annotations

import calendar
import datetime

from sqlglot import exp

from provisa.transpiler.interval_input import DAY_US, interval_read

_COMPARISONS = (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE)


def _interval_text(node: exp.Expr) -> str | None:
    """The text of an interval literal (``interval '1' year``, ``interval '1 year'``,
    ``'1 year'::interval``), or None for any other expression."""
    if isinstance(node, exp.Interval) and isinstance(node.this, exp.Literal):
        unit = node.args.get("unit")
        return node.this.name if unit is None else f"{node.this.name} {unit.name}"
    if (
        isinstance(node, exp.Cast)
        and node.to.is_type(exp.DataType.Type.INTERVAL)
        and isinstance(node.this, exp.Literal)
        and node.this.is_string
    ):
        return node.this.name
    return None


def _date_of(node: exp.Expr) -> datetime.date | None:
    """The date of a date literal written in ISO form (``date '1994-01-01'``), else None."""
    if not (
        isinstance(node, exp.Cast)
        and node.to.is_type(exp.DataType.Type.DATE)
        and isinstance(node.this, exp.Literal)
        and node.this.is_string
    ):
        return None
    try:
        return datetime.date.fromisoformat(node.this.name)
    except ValueError:
        return None


def _plus_months(day: datetime.date, months: int) -> datetime.date:
    """timestamp_pl_interval's months: the same day of the month, or that month's last."""
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    last = calendar.monthrange(year, month + 1)[1]
    return datetime.date(year, month + 1, min(day.day, last))


def _midnight_sum(node: exp.Expr) -> datetime.date | None:
    """The date a constant ``date + interval``, ``interval + date`` or ``date - interval`` is,
    added as PostgreSQL's timestamp_pl_interval adds (months, then days, then microseconds);
    None when ``node`` is no such sum or the sum is not midnight."""
    if isinstance(node, exp.Paren):
        return _midnight_sum(node.this)
    if not isinstance(node, (exp.Add, exp.Sub)):
        return None
    day, text = _date_of(node.this), _interval_text(node.expression)
    if day is None and isinstance(node, exp.Add):
        day, text = _date_of(node.expression), _interval_text(node.this)
    if day is None or text is None:
        return None
    fields = interval_read(text)
    if fields is None:
        return None
    sign = -1 if isinstance(node, exp.Sub) else 1
    months, days, micros = (sign * v for v in fields)
    if micros % DAY_US:
        return None
    try:
        moved = _plus_months(day, months)
        return moved + datetime.timedelta(days=days + micros // DAY_US)
    except (ValueError, OverflowError):
        return None  # past Python's calendar: PostgreSQL's own sum, as written


def _date_literal(day: datetime.date) -> exp.Expr:
    return exp.Cast(this=exp.Literal.string(day.isoformat()), to=exp.DataType.build("date"))


def _folded_bound(bound: exp.Expr | None) -> None:
    """``bound`` replaced in its tree by the date it is, when it is a midnight sum."""
    if bound is None:
        return
    day = _midnight_sum(bound)
    if day is not None:
        bound.replace(_date_literal(day))


def folded(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each column's comparison with a midnight ``date ± interval`` made with that
    date (issue #430), changed in place."""
    for node in list(tree.find_all(*_COMPARISONS)):
        if isinstance(node.this, exp.Column):
            _folded_bound(node.expression)
        elif isinstance(node.expression, exp.Column):
            _folded_bound(node.this)
    for node in list(tree.find_all(exp.Between)):
        if isinstance(node.this, exp.Column):
            _folded_bound(node.args.get("low"))
            _folded_bound(node.args.get("high"))
    return tree


__all__ = ["folded"]
