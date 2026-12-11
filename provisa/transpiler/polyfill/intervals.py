# Copyright (c) 2026 Kenneth Stott
# Canary: 166110f8-d4a4-40aa-a316-de78d39388ac
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An interval on ClickHouse (REQ-2236; REQ-2167, AN ANSWER WITHIN A STATED BOUND COMES BEFORE A
REFUSAL; design note J1305, representation A, chosen by the maintainer).

ClickHouse has no interval of PostgreSQL's. Here one is held as PostgreSQL holds it: three
integers, months (Int32), days (Int32) and microseconds (Int64), as a ClickHouse
Tuple(Nullable(Int32), Nullable(Int32), Nullable(Int64)); a NULL interval is the tuple of three
NULLs (a ClickHouse tuple is never NULL itself). Every answer below is computed from those three
integers as PostgreSQL's own C code computes it (timestamp.c), so it is exact:

- a literal (a string cast to interval) is read here, as the statement is transpiled, by
  PostgreSQL's DecodeInterval rules (IntervalStyle postgres): amounts and their unit words, a clock
  (h:mm[:ss[.ffffff]]), signs, fractions, '@' and 'ago'. Any other form (ISO 8601, SQL standard,
  a bare number, infinity) is refused by name: it is read nowhere here;
- comparisons read PostgreSQL's order: months * 30 days + days * 24 hours + microseconds, an
  Int128 that holds every interval exactly;
- arithmetic raises PostgreSQL's 22008 (interval out of range) where a field overflows;
- an answer that is an interval and reaches the select list is written as interval_out's text
  (IntervalStyle postgres), which pgwire reads back as the interval it is
  (provisa.pgwire.cast_types.interval_of_text); one that another row here reads stays the tuple;
- a timestamp or a date plus an interval is computed in integers (months, with the day clamped to
  the month's last day, then days, then microseconds), and a result, or a step of it, outside
  DateTime64's bound raises 0A000, as the other bounded rows do.

Every other dialect keeps what it had: no row here has a form outside ClickHouse."""

# Requirements: REQ-2236, REQ-2167

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

import sqlglot.expressions as exp
from provisa.transpiler.node_names import pg_call_name

from provisa.transpiler.interval_input import (
    DAY_US as _DAY_US,
    HOUR_US as _HOUR_US,
    I32_MAX as _I32_MAX,
    I32_MIN as _I32_MIN,
    I64_MAX as _I64_MAX,
    I64_MIN as _I64_MIN,
    INPUT_UNITS as _INPUT_UNITS,
    MINUTE_US as _MINUTE_US,
    SECOND_US as _SECOND_US,
    canonical,
    duckdb_reads_alike,
    interval_read,
    past_the_type,
    rejected,
)
from provisa.transpiler.polyfill import clocks, held_instants, instants, trino
from provisa.transpiler.polyfill.grid import DIALECTS, NATIVE, Feature, Limitation, Rule, Side
from provisa.transpiler.polyfill.notation import Refusal, Refused, Rewrite
from provisa.transpiler.polyfill.numbers import ch_raised
from provisa.transpiler.polyfill.templates import fill

FAMILY = "interval on ClickHouse"

_CLICKHOUSE = "clickhouse"
#: The meta key of a node this module wrote whose value is a held interval (the tuple).
HELD = "provisa_interval"

#: An interval's order: a month is 30 days, a day 24 hours (interval_cmp_value).
_MONTH_US = 30 * _DAY_US


def interval_text(months: int, days: int, micros: int) -> str:
    """interval_out under IntervalStyle postgres (EncodeInterval), in Python: what the written
    form computes on ClickHouse, for the oracle and the tests."""
    parts: list[str] = []
    before = False
    years, rest = int(months / 12), months - int(months / 12) * 12
    for count, word in ((years, "year"), (rest, "mon"), (days, "day")):
        if count:
            plus = "+" if before and count > 0 else ""
            parts.append(f"{plus}{count} {word}{'' if count == 1 else 's'}")
            before = count < 0
    if micros or not parts:
        sign = "-" if micros < 0 else ("+" if before else "")
        whole, fraction = divmod(abs(micros), _SECOND_US)
        clock = f"{whole // 3600:02d}:{whole // 60 % 60:02d}:{whole % 60:02d}"
        if fraction:
            clock += f".{fraction:06d}".rstrip("0")
        parts.append(sign + clock)
    return " ".join(parts)


# --- ClickHouse's SQL of a held interval ----------------------------------------------------------
#
# REQ-913: every form below is a tree. Its text is a constant of this module, parsed once into a
# template (polyfill.templates); each hole takes a node: a held interval, a value another row
# wrote, a number's literal (_n), a let's name, or a constant's literal.

#: What a hole of a form here takes: a node, a number (its literal, _n) or a let's name.
_Filling = exp.Expr | int | float | str

_NULL_HELD = (
    "tuple(CAST(NULL AS Nullable(Int32)), CAST(NULL AS Nullable(Int32)), "
    "CAST(NULL AS Nullable(Int64)))"
)
_RANGE = "interval out of range"


def _n(value: int | float) -> exp.Expr:
    """A number's literal as ClickHouse's parser reads it: a negative one is a minus of it."""
    literal = exp.Literal.number(abs(value))
    return exp.Neg(this=literal) if value < 0 else literal


def _f(written: str, **holes: _Filling) -> exp.Expr:
    """The form ``written`` (a constant of this module) on ClickHouse, each hole ``__name`` its
    filling: a node, a number's literal, or a let's name (a lambda's parameter where the form
    names one, an identifier of it where the form reads it)."""
    return fill(
        written,
        _CLICKHOUSE,
        **{
            name: (
                _n(value)
                if isinstance(value, (int, float)) and not isinstance(value, bool)
                else value
            )
            for name, value in holes.items()
        },
    )


def _chain(written: str, items: list[exp.Expr]) -> exp.Expr:
    """``items`` joined left to right by the binary form ``written`` (``__a OR __b``), as the
    parser reads ``a OR b OR c``."""
    joined = items[0]
    for item in items[1:]:
        joined = _f(written, a=joined, b=item)
    return joined


#: The ends of the fields' types, as holes of the forms that test them.
_BOUNDS: dict[str, _Filling] = {
    "lo32": _I32_MIN,
    "hi32": _I32_MAX,
    "lo64": _I64_MIN,
    "hi64": _I64_MAX,
}


def _literal(months: int, days: int, micros: int) -> exp.Expr:
    return _f(
        "tuple(toNullable(toInt32(__m)), toNullable(toInt32(__d)), toNullable(toInt64(__u)))",
        m=months,
        d=days,
        u=micros,
    )


def _field(held: _Filling, index: int) -> exp.Expr:
    return _f("tupleElement(__h, __i)", h=held, i=index)


def _key(held: _Filling) -> exp.Expr:
    """An interval's place in PostgreSQL's order (interval_cmp_value), exact in Int128."""
    m, d, u = (_field(held, i) for i in (1, 2, 3))
    return _f(
        "(toInt128(__m) * __mu + toInt128(__d) * __du + toInt128(__u))",
        m=m,
        d=d,
        u=u,
        mu=_MONTH_US,
        du=_DAY_US,
    )


def _outside(months: _Filling, days: _Filling, micros: _Filling) -> exp.Expr:
    """Whether fields computed past their types hold no interval: a field past its type, or the
    fields of an infinity, which PostgreSQL 17 raises for a finite operation's result."""
    return _f(
        "(__m < __lo32 OR __m > __hi32 OR __d < __lo32 OR __d > __hi32 OR __u < __lo64 "
        "OR __u > __hi64 OR (__m = __hi32 AND __d = __hi32 AND __u = __hi64) "
        "OR (__m = __lo32 AND __d = __lo32 AND __u = __lo64))",
        m=months,
        d=days,
        u=micros,
        **_BOUNDS,
    )


def _raise(sqlstate: str, message: str, condition: exp.Expr) -> exp.Expr:
    return ch_raised(sqlstate, message, condition)


def _checked_tuple(months: _Filling, days: _Filling, micros: _Filling) -> exp.Expr:
    """The interval of computed fields, raising 22008 where they hold none."""
    raised = _raise("22008", _RANGE, _outside(months, days, micros))
    return _fields_raising(months, days, micros, raised)


def _fields_raising(
    months: _Filling, days: _Filling, micros: _Filling, *raised: exp.Expr
) -> exp.Expr:
    """The interval of three fields, ``raised`` (throwIfs, each 0 where it does not raise) added
    to its microseconds: a cast to Int32 that holds a raise is written as accurateCast
    (transpile.clickhouse_semantics)."""
    return _f(
        "tuple(CAST(__m AS Nullable(Int32)), CAST(__d AS Nullable(Int32)), "
        "CAST(__u AS Nullable(Int64)))",
        m=months,
        d=days,
        u=_chain("__a + __b", [_f("__u", u=micros), *raised]),
    )


def _decimal(number: exp.Expr, scale: int) -> exp.Expr:
    """An Int128's text as a numeric of ``scale`` digits past the point."""
    if scale == 0:
        return _f("toString(__x)", x=number)
    return _f(
        "concat(if(__x < 0, '-', ''), toString(intDiv(abs(__x), __unit)), '.', "
        "leftPad(toString(abs(__x) % __unit), __scale, '0'))",
        x=number,
        unit=10**scale,
        scale=scale,
    )


def _named(name: str) -> exp.Expr:
    """A let's name where its body reads it: an identifier, as the parser reads a lambda's
    parameter in its body."""
    return exp.to_identifier(name)


#: A let of one value to five, by their count: ClickHouse has no let, so a lambda over
#: one-element arrays.
_LETS = {
    1: "arrayElement(arrayMap(__n0 -> __body, [__v0]), 1)",
    2: "arrayElement(arrayMap((__n0, __n1) -> __body, [__v0], [__v1]), 1)",
    3: "arrayElement(arrayMap((__n0, __n1, __n2) -> __body, [__v0], [__v1], [__v2]), 1)",
    4: (
        "arrayElement(arrayMap((__n0, __n1, __n2, __n3) -> __body, [__v0], [__v1], [__v2], "
        "[__v3]), 1)"
    ),
    5: (
        "arrayElement(arrayMap((__n0, __n1, __n2, __n3, __n4) -> __body, [__v0], [__v1], "
        "[__v2], [__v3], [__v4]), 1)"
    ),
}


class _Sql:
    """The names of the lets a row writes, numbered in the order the row writes them."""

    def __init__(self) -> None:
        self.names = 0

    def name(self) -> str:
        self.names += 1
        return f"provisa_iv{self.names}"

    def let(self, values: list[exp.Expr], body: Callable[..., exp.Expr]) -> exp.Expr:
        """``body`` of names each bound to one of ``values``, so a value written once is read
        many times (ClickHouse has no let: a lambda over a one-element array)."""
        names = [self.name() for _ in values]
        holes: dict[str, _Filling] = {f"n{at}": name for at, name in enumerate(names)}
        holes.update({f"v{at}": value for at, value in enumerate(values)})
        return _f(_LETS[len(values)], body=body(*(_named(n) for n in names)), **holes)

    def text(self, held: exp.Expr) -> exp.Expr:
        """interval_out of a held interval (EncodeInterval, IntervalStyle postgres)."""

        def written(x: exp.Expr) -> exp.Expr:
            m, d, u = (_field(x, i) for i in (1, 2, 3))
            years, months = _f("intDiv(__m, 12)", m=m), _f("(__m % 12)", m=m)

            def part(count: exp.Expr, word: str, before: exp.Expr) -> exp.Expr:
                plus = _f("if((__b) AND __c > 0, '+', '')", b=before, c=count)
                plural = _f("if(__c = 1, '', 's')", c=count)
                return _f(
                    "if(__c = 0, '', concat(__plus, toString(__c), __word, __plural))",
                    c=count,
                    plus=plus,
                    word=exp.Literal.string(" " + word),
                    plural=plural,
                )

            before_day = _f("if(__mo != 0, __mo < 0, __y < 0)", mo=months, y=years)
            before_clock = _f("if(__d != 0, __d < 0, __bd)", d=d, bd=before_day)
            a = _f("abs(toInt128(__u))", u=u)
            hours = _f("intDiv(__a, __hu)", a=a, hu=_HOUR_US)
            clock = _f(
                "concat(if(__h < 10, '0', ''), toString(__h), ':', "
                "leftPad(toString(intDiv(__a, __mu) % 60), 2, '0'), ':', "
                "leftPad(toString(intDiv(__a, __su) % 60), 2, '0'), "
                "if(__a % __su = 0, '', concat('.', replaceRegexpOne("
                "leftPad(toString(__a % __su), 6, '0'), '0+$', ''))))",
                h=hours,
                a=a,
                mu=_MINUTE_US,
                su=_SECOND_US,
            )
            shown = _f("__u != 0 OR (__m = 0 AND __d = 0)", u=u, m=m, d=d)
            sign = _f("if(__u < 0, '-', if(__bc, '+', ''))", u=u, bc=before_clock)
            parts = [
                part(years, "year", _f("false")),
                part(months, "mon", _f("__y < 0", y=years)),
                part(d, "day", before_day),
                _f("if(__s, concat(__sign, __clock), '')", s=shown, sign=sign, clock=clock),
            ]
            p = self.name()
            joined = _f(
                "arrayStringConcat(arrayFilter(__p -> __q != '', [__a, __b, __c, __d]), ' ')",
                p=p,
                q=_named(p),
                a=parts[0],
                b=parts[1],
                c=parts[2],
                d=parts[3],
            )
            return _f("if(isNull(__m), CAST(NULL AS Nullable(String)), __j)", m=m, j=joined)

        return self.let([held], written)


# --- what a row reads of its arguments ----------------------------------------------------------


def _said(node: exp.Expr) -> str | None:
    said = trino.said(node)
    return None if said is None else said.split("(")[0]


def _string(node: exp.Expr) -> str | None:
    return node.this if isinstance(node, exp.Literal) and node.is_string else None


#: A held interval read of an argument: its tree, None where the row does not read it.
def _interval(argument: exp.Expr, sql: _Sql, untyped: bool = False) -> exp.Expr | None:
    """The held interval ``argument`` is: a literal read here, a NULL, a column of a VALUES list
    of them, or a call or an operator another row here answers. ``untyped``: an untyped string is
    the interval's input (the call's only overload takes an interval there)."""
    value = argument.unnest()
    if value.meta.get(HELD):
        return value
    if isinstance(value, exp.Null):
        return _f(_NULL_HELD)
    if untyped and _string(value) is not None:
        return _read_literal(_string(value) or "")
    if isinstance(value, exp.Cast):
        if _said(value) != "interval":
            return None
        inner = value.this.unnest()
        if isinstance(inner, exp.Null):
            return _f(_NULL_HELD)
        text = _string(inner)
        return None if text is None else _read_literal(text)
    if isinstance(value, exp.Interval):
        read = keyword_read(value)
        return None if read is None else _literal(*read)
    if isinstance(value, exp.Column):
        return _values_column(value)
    return _written(value, sql)


def _read_literal(text: str) -> exp.Expr | None:
    read = interval_read(text)
    return None if read is None else _literal(*read)


def keyword_read(node: exp.Interval) -> tuple[int, int, int] | None:
    """The fields of sqlglot's INTERVAL 'n' UNIT, an amount of one unit (the parser keeps one
    such literal so, pg_syntax): None for one of no unit read here (a span, a quarter)."""
    amount, unit = node.this, node.args.get("unit")
    if not isinstance(amount, exp.Literal) or not isinstance(unit, exp.Var):
        return None
    return interval_read(f"{amount.name} {unit.name}")


#: A cell of a VALUES list already written as a held interval (the walk reads a statement twice).
_WRITTEN = "written"


def _cell(cell: exp.Expr) -> exp.Expr | str | None:
    """A cell of a VALUES list read as an interval: a NULL, or a literal cast to one."""
    value = cell.unnest()
    if value.meta.get(HELD):
        return _WRITTEN
    if isinstance(value, exp.Null):
        return _f(_NULL_HELD)
    if isinstance(value, exp.Cast) and _said(value) == "interval":
        inner = value.this.unnest()
        if isinstance(inner, exp.Null):
            return _f(_NULL_HELD)
        text = _string(inner)
        return None if text is None else _read_literal(text)
    return None


def _values_column(column: exp.Column) -> exp.Expr | None:
    """A column of the VALUES list the statement reads, each of its cells an interval literal or a
    NULL: the cells are written as held intervals, where every reference to the column is a call
    of a row here."""
    select = column.find_ancestor(exp.Select)
    if select is None or select.args.get("joins"):
        return None
    source = select.args.get("from_")
    values = source.this if source is not None else None
    if not isinstance(values, exp.Values) or values.args.get("alias") is None:
        return None
    names = [c.name for c in values.args["alias"].columns]
    if column.name not in names or column.table not in ("", values.alias):
        return None
    index = names.index(column.name)
    cells = [row.expressions[index] for row in values.expressions]
    written = [_cell(cell) for cell in cells]
    if any(w is None for w in written) or not any(
        isinstance(c.unnest(), exp.Cast) or c.unnest().meta.get(HELD) for c in cells
    ):
        return None
    for other in select.find_all(exp.Column):
        if other.name == column.name and not _read_by_a_row(other):
            return None  # the column is read as it is elsewhere: the select list's own value
    for cell, held in zip(cells, written):
        if isinstance(held, exp.Expr):
            held.meta[HELD] = True
            cell.replace(held)
    return column


def _held_column(column: exp.Column) -> bool:
    """Whether ``column`` is one of a VALUES list whose cells a row here wrote as intervals."""
    select = column.find_ancestor(exp.Select)
    source = select.args.get("from_") if select is not None else None
    values = source.this if source is not None else None
    if not isinstance(values, exp.Values) or values.args.get("alias") is None:
        return False
    names = [c.name for c in values.args["alias"].columns]
    if column.name not in names:
        return False
    index = names.index(column.name)
    return any(row.expressions[index].meta.get(HELD) for row in values.expressions)


def _read_by_a_row(column: exp.Column) -> bool:
    """Whether ``column`` is an argument of a call or an operator a row here reads."""
    node = column.parent
    while node is not None and not isinstance(node, exp.Select):
        if isinstance(node, exp.Values):
            return True
        call = trino.called(node)
        if call is not None and call[0] & _NAMES:
            return True
        if type(node) in _OPERATORS:
            return True
        node = node.parent
    return False


def _instant_literal(text: str, day: bool) -> int | None:
    """A timestamp's or a date's literal, read as PostgreSQL holds it (polyfill.held_instants): its
    microseconds from the epoch, a year BC and one past 9999 among them; None for any other text
    and for an infinity, which no row here reads."""
    value = held_instants.date_value(text) if day else held_instants.stamp_value(text, False)
    if not isinstance(value, int):
        return None
    return value * _DAY_US if day else value


#: A timestamp, a date, a time of day or a factor that is NULL, as a row reads it.
_NULL = "NULL"


def _instant(argument: exp.Expr, kind: str, untyped: bool) -> int | str | None:
    """A timestamp or a date ``argument``, read here: its wall time's microseconds from the epoch
    (a literal in ISO form), or _NULL. None for any other value, which no row here reads."""
    value = argument.unnest()
    if isinstance(value, exp.Cast):
        if _said(value) not in _KIND_TYPES[kind]:
            return None
        value = value.this.unnest()
    elif not untyped and not isinstance(value, exp.Null):
        return None
    if isinstance(value, exp.Null):
        return _NULL
    text = _string(value)
    if text is None:
        return None
    return _instant_literal(text, kind == "date")


_KIND_TYPES = {
    "timestamp": frozenset({"timestamp", "timestamp without time zone"}),
    "date": frozenset({"date"}),
    "time": frozenset({"time", "time without time zone"}),
}


# --- the forms of each row ------------------------------------------------------------------------


def _strict(fields: list[exp.Expr], answer: exp.Expr, null: exp.Expr) -> exp.Expr:
    """``answer``, or ``null`` where any of ``fields`` is NULL (a STRICT function's answer)."""
    test = _chain("__a OR __b", [_f("isNull(__f)", f=f) for f in fields])
    return _f("if(__t, __null, __answer)", t=test, null=null, answer=answer)


_BOOL_NULL = "CAST(NULL AS Nullable(Bool))"
_COMPARISONS = {"eq": "=", "ne": "!=", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}
#: Each comparison's form, by its operator.
_COMPARED = {
    "=": "CAST(__a = __b AS Nullable(Bool))",
    "!=": "CAST(__a != __b AS Nullable(Bool))",
    "<": "CAST(__a < __b AS Nullable(Bool))",
    "<=": "CAST(__a <= __b AS Nullable(Bool))",
    ">": "CAST(__a > __b AS Nullable(Bool))",
    ">=": "CAST(__a >= __b AS Nullable(Bool))",
}


def _compared(op: str) -> Callable[[_Sql, list[exp.Expr]], exp.Expr]:
    def form(sql: _Sql, args: list[exp.Expr]) -> exp.Expr:
        return _f(_COMPARED[op], a=_key(args[0]), b=_key(args[1]))

    return form


def _cmp(sql: _Sql, args: list[exp.Expr]) -> exp.Expr:
    def body(x: exp.Expr, y: exp.Expr) -> exp.Expr:
        kx, ky = _key(x), _key(y)
        answer = _f("multiIf(__x < __y, -1, __x > __y, 1, 0)", x=kx, y=ky)
        return _f("CAST(__s AS Nullable(Int32))", s=_strict([kx, ky], answer, _f("NULL")))

    return sql.let(args, body)


#: interval_larger's (>) and interval_smaller's (<) choice.
_CHOSEN = {">": "if(__a > __b, __x, __y)", "<": "if(__a < __b, __x, __y)"}


def _chosen(op: str) -> Callable[[_Sql, list[exp.Expr]], exp.Expr]:
    """interval_larger (op >) and interval_smaller (<): the first where it compares so, else the
    second (a tie answers the second, as PostgreSQL's does)."""

    def form(sql: _Sql, args: list[exp.Expr]) -> exp.Expr:
        def body(x: exp.Expr, y: exp.Expr) -> exp.Expr:
            answer = _f(_CHOSEN[op], a=_key(x), b=_key(y), x=x, y=y)
            return _strict([_field(x, 1), _field(y, 1)], answer, _f(_NULL_HELD))

        return sql.let(args, body)

    return form


#: interval_pl's (+) and interval_mi's (-) fields: months and days in Int64, time in Int128.
_FIELD_ARITHMETIC = {
    "+": ("toInt64(__a) + toInt64(__b)", "toInt128(__a) + toInt128(__b)"),
    "-": ("toInt64(__a) - toInt64(__b)", "toInt128(__a) - toInt128(__b)"),
}


def _arithmetic(op: str) -> Callable[[_Sql, list[exp.Expr]], exp.Expr]:
    """interval_pl (+) and interval_mi (-): field by field, 22008 where one overflows."""
    narrow, wide = _FIELD_ARITHMETIC[op]

    def form(sql: _Sql, args: list[exp.Expr]) -> exp.Expr:
        def body(x: exp.Expr, y: exp.Expr) -> exp.Expr:
            m = _f(narrow, a=_field(x, 1), b=_field(y, 1))
            d = _f(narrow, a=_field(x, 2), b=_field(y, 2))
            u = _f(wide, a=_field(x, 3), b=_field(y, 3))
            return sql.let([m, d, u], _checked_tuple)

        return sql.let(args, body)

    return form


def _negated(sql: _Sql, args: list[exp.Expr]) -> exp.Expr:
    def body(x: exp.Expr) -> exp.Expr:
        m, d = _f("-toInt64(__a)", a=_field(x, 1)), _f("-toInt64(__a)", a=_field(x, 2))
        u = _f("-toInt128(__a)", a=_field(x, 3))
        return sql.let([m, d, u], _checked_tuple)

    return sql.let(args, body)


def _outside32(value: exp.Expr) -> exp.Expr:
    return _f("(__v < __lo32 OR __v > __hi32)", v=value, **_BOUNDS)


def _outside64(value: exp.Expr) -> exp.Expr:
    return _f("(__v < __lo64 OR __v > __hi64)", v=value, **_BOUNDS)


def _justify_days(sql: _Sql, args: list[exp.Expr]) -> exp.Expr:
    def body(x: exp.Expr) -> exp.Expr:
        whole = _f("intDiv(__d, 30)", d=_field(x, 2))
        days = _f("toInt64(__d) - __w * 30", d=_field(x, 2), w=whole)
        months = _f("toInt64(__m) + __w", m=_field(x, 1), w=whole)

        def adjusted(m: exp.Expr, d: exp.Expr, u: exp.Expr) -> exp.Expr:
            up = _f("(__m > 0 AND __d < 0)", m=m, d=d)
            down = _f("(__m < 0 AND __d > 0)", m=m, d=d)
            m2 = _f("multiIf(__up, __m - 1, __down, __m + 1, __m)", up=up, down=down, m=m)
            d2 = _f("multiIf(__up, __d + 30, __down, __d - 30, __d)", up=up, down=down, d=d)
            raised = _raise("22008", _RANGE, _outside32(m))
            return _fields_raising(m2, d2, u, raised)

        return sql.let([months, days, _field(x, 3)], adjusted)

    return sql.let(args, body)


def _justify_hours(sql: _Sql, args: list[exp.Expr]) -> exp.Expr:
    def body(x: exp.Expr) -> exp.Expr:
        whole = _f("intDiv(__u, __du)", u=_field(x, 3), du=_DAY_US)
        micros = _f("toInt64(__u) - __w * __du", u=_field(x, 3), w=whole, du=_DAY_US)
        days = _f("toInt64(__d) + __w", d=_field(x, 2), w=whole)

        def adjusted(d: exp.Expr, u: exp.Expr, m: exp.Expr) -> exp.Expr:
            up = _f("(__d > 0 AND __u < 0)", d=d, u=u)
            down = _f("(__d < 0 AND __u > 0)", d=d, u=u)
            d2 = _f("multiIf(__up, __d - 1, __down, __d + 1, __d)", up=up, down=down, d=d)
            u2 = _f(
                "multiIf(__up, __u + __du, __down, __u - __du, __u)",
                up=up,
                down=down,
                u=u,
                du=_DAY_US,
            )
            raised = _raise("22008", _RANGE, _outside32(d))
            return _fields_raising(m, d2, u2, raised)

        return sql.let([days, micros, _field(x, 1)], adjusted)

    return sql.let(args, body)


def _justify_interval(sql: _Sql, args: list[exp.Expr]) -> exp.Expr:
    """interval_justify_interval (PostgreSQL 17): days to months first where days and time share a
    sign, then time to days, days to months, and the signs made one."""

    def body(x: exp.Expr) -> exp.Expr:
        m0, d0, u0 = (_f("toInt64(__f)", f=_field(x, i)) for i in (1, 2, 3))
        pre = _f("((__d > 0 AND __u > 0) OR (__d < 0 AND __u < 0))", d=d0, u=u0)
        m1 = _f("if(__p, __m + intDiv(__d, 30), __m)", p=pre, m=m0, d=d0)
        d1 = _f("if(__p, __d - intDiv(__d, 30) * 30, __d)", p=pre, d=d0)

        def step(m: exp.Expr, d: exp.Expr, u: exp.Expr) -> exp.Expr:
            first = _outside32(m)
            wholeday = _f("intDiv(__u, __du)", u=u, du=_DAY_US)
            u2 = _f("__u - __w * __du", u=u, w=wholeday, du=_DAY_US)
            d2 = _f("__d + __w", d=d, w=wholeday)

            def months(d3: exp.Expr, u3: exp.Expr) -> exp.Expr:
                over_days = _outside32(d3)
                m4 = _f("__m + intDiv(__d, 30)", m=m, d=d3)
                d4 = _f("__d - intDiv(__d, 30) * 30", d=d3)

                def signs(mm: exp.Expr, dd: exp.Expr, uu: exp.Expr) -> exp.Expr:
                    over = _f(
                        "(__first OR __days OR __m < __lo32 OR __m > __hi32)",
                        first=first,
                        days=over_days,
                        m=mm,
                        **_BOUNDS,
                    )
                    up = _f("(__m > 0 AND (__d < 0 OR (__d = 0 AND __u < 0)))", m=mm, d=dd, u=uu)
                    down = _f("(__m < 0 AND (__d > 0 OR (__d = 0 AND __u > 0)))", m=mm, d=dd, u=uu)
                    m5 = _f("multiIf(__up, __m - 1, __down, __m + 1, __m)", up=up, down=down, m=mm)
                    d5 = _f(
                        "multiIf(__up, __d + 30, __down, __d - 30, __d)", up=up, down=down, d=dd
                    )

                    def last(m6: exp.Expr, d6: exp.Expr) -> exp.Expr:
                        up2 = _f("(__d > 0 AND __u < 0)", d=d6, u=uu)
                        down2 = _f("(__d < 0 AND __u > 0)", d=d6, u=uu)
                        d7 = _f(
                            "multiIf(__up, __d - 1, __down, __d + 1, __d)",
                            up=up2,
                            down=down2,
                            d=d6,
                        )
                        u7 = _f(
                            "multiIf(__up, __u + __du, __down, __u - __du, __u)",
                            up=up2,
                            down=down2,
                            u=uu,
                            du=_DAY_US,
                        )
                        raised = _raise("22008", _RANGE, over)
                        return _fields_raising(m6, d7, u7, raised)

                    return sql.let([m5, d5], last)

                return sql.let([m4, d4, u3], signs)

            return sql.let([d2, u2], months)

        return sql.let([m1, d1, u0], step)

    return sql.let(args, body)


def _isfinite(sql: _Sql, args: list[exp.Expr]) -> exp.Expr:
    """isfinite: no interval held here is infinite (an infinity's literal is refused by name)."""
    return _f(
        "if(isNull(__f), CAST(NULL AS Nullable(Bool)), CAST(true AS Nullable(Bool)))",
        f=_field(args[0], 1),
    )


# --- extract and date_part of an interval ------------------------------------------------------

#: The units extract and date_part read of an interval (deltatktbl and datetktbl), by the first
#: ten characters, as interval_part_common reads them.
_PART_UNITS = {
    **{k: v for k, v in _INPUT_UNITS.items()},
    **dict.fromkeys(("qtr", "quarter"), "quarter"),
    "epoch": "epoch",
}
#: Words PostgreSQL knows as a unit that an interval has no part of: 0A000.
_NOT_SUPPORTED = frozenset(
    {"dow", "doy", "isodow", "isoyear", "julian", "timezone", "timezone_h", "timezone_m"}
)


def _units_of(text: str) -> str:
    """downcase_truncate_identifier's text of a unit, as PostgreSQL's errors name it."""
    return text.lower()[:63]


def _parts_form(unit: str, x: exp.Expr, numeric: bool) -> exp.Expr:
    """A part of the held interval ``x`` (interval2itm, then interval_part_common): text of a
    numeric (extract) or a Float64 (date_part)."""
    m, d, u = (_field(x, i) for i in (1, 2, 3))
    hours = _f("intDiv(__u, __hu)", u=u, hu=_HOUR_US)
    minutes = _f("intDiv(__u - __h * __hu, __mu)", u=u, h=hours, hu=_HOUR_US, mu=_MINUTE_US)
    seconds_us = _f("(__u % __mu)", u=u, mu=_MINUTE_US)  # tm_sec * 1000000 + tm_usec
    years = _f("intDiv(__m, 12)", m=m)
    integers = {
        "microsecond": lambda: seconds_us,
        "minute": lambda: minutes,
        "hour": lambda: hours,
        "day": lambda: d,
        "week": lambda: _f("intDiv(__d, 7)", d=d),
        "month": lambda: _f("(__m % 12)", m=m),
        # -month wraps in PostgreSQL's int32 where month is its least: -(-8 / 3 + 1) = 1
        "quarter": lambda: _f(
            "multiIf(__m >= 0, intDiv(__m % 12, 3) + 1, __m = __lo32, 1, "
            "-(intDiv((-toInt64(__m)) % 12, 3) + 1))",
            m=m,
            **_BOUNDS,
        ),
        "year": lambda: years,
        "decade": lambda: _f("intDiv(__y, 10)", y=years),
        "century": lambda: _f("intDiv(__y, 100)", y=years),
        "millennium": lambda: _f("intDiv(__y, 1000)", y=years),
    }
    if unit in integers:
        value = _f("toInt128(__v)", v=integers[unit]())
        return _decimal(value, 0) if numeric else _f("toFloat64(__v)", v=value)
    if unit in ("millisecond", "second"):
        scale = 3 if unit == "millisecond" else 6
        if numeric:
            return _decimal(_f("toInt128(__v)", v=seconds_us), scale)
        whole = _f("intDiv(__s, __su)", s=seconds_us, su=_SECOND_US)
        fraction = _f("(__s % __su)", s=seconds_us, su=_SECOND_US)
        if unit == "millisecond":
            return _f("(toFloat64(__w) * 1000.0 + toFloat64(__f) / 1000.0)", w=whole, f=fraction)
        return _f("(toFloat64(__w) + toFloat64(__f) / 1000000.0)", w=whole, f=fraction)
    assert unit == "epoch"
    if numeric:
        seconds = _f(
            "((toInt128(1461) * intDiv(__m, 12) + toInt128(120) * (__m % 12) "
            "+ toInt128(4) * __d) * 21600)",
            m=m,
            d=d,
        )
        return _decimal(_f("(__s * __su + toInt128(__u))", s=seconds, su=_SECOND_US, u=u), 6)
    return _f(
        "(toFloat64(__u) / 1000000.0 + (365.25 * 86400) * toFloat64(intDiv(__m, 12)) "
        "+ toFloat64(30 * 86400) * toFloat64(__m % 12) + 86400.0 * toFloat64(__d))",
        u=u,
        m=m,
        d=d,
    )


#: extract's (numeric, its text) and date_part's (a Float64) forms: its NULL, its answer, and
#: its raise of a unit an interval has no part of.
_PART_FORMS = {
    True: (
        "CAST(NULL AS Nullable(String))",
        "if(__p, CAST(__a AS Nullable(String)), CAST(NULL AS Nullable(String)))",
        "CAST(if(__p, __r, NULL) AS Nullable(String))",
    ),
    False: (
        "CAST(NULL AS Nullable(Float64))",
        "if(__p, CAST(__a AS Nullable(Float64)), CAST(NULL AS Nullable(Float64)))",
        "CAST(if(__p, __r, NULL) AS Nullable(Float64))",
    ),
}


def _part(numeric: bool) -> Callable[[_Sql, list[exp.Expr], str | None], exp.Expr]:
    null, answered, refused = _PART_FORMS[numeric]

    def form(sql: _Sql, args: list[exp.Expr], unit_text: str | None) -> exp.Expr:
        if unit_text is None:
            return _f(null)
        lowered = _units_of(unit_text)
        unit = _PART_UNITS.get(lowered[:10])

        def body(x: exp.Expr) -> exp.Expr:
            present = _f("isNotNull(__f)", f=_field(x, 1))
            if unit is None or lowered in _NOT_SUPPORTED:
                known = lowered in _NOT_SUPPORTED
                state, verb = ("0A000", "supported") if known else ("22023", "recognized")
                message = f'unit "{lowered}" not {verb} for type interval'
                return _f(refused, p=present, r=_raise(state, message, present))
            return _f(answered, p=present, a=_parts_form(unit, x, numeric))

        return sql.let(args, body)

    return form


# --- aggregates ---------------------------------------------------------------------------------

#: max's (Max) and min's (Min) choices: the largest row by the key then its fields, and by the
#: key then its fields negated.
_EXTREME_FORMS = {
    "Max": (
        "argMaxIf(__h, tuple(__k, toInt64(__m), toInt64(__d), toInt128(__u)), __p)",
        "argMaxIf(__h, tuple(__k, -toInt64(__m), -toInt64(__d), -toInt128(__u)), __p)",
    ),
    "Min": (
        "argMinIf(__h, tuple(__k, toInt64(__m), toInt64(__d), toInt128(__u)), __p)",
        "argMinIf(__h, tuple(__k, -toInt64(__m), -toInt64(__d), -toInt128(__u)), __p)",
    ),
}


def _extreme(function: str, op: str) -> Callable[[_Sql, list[exp.Expr]], exp.Expr]:
    """max (op 'Max') and min ('Min') of a column of intervals. PostgreSQL answers a tie's last
    row in its scan, which ClickHouse does not keep: a tie of intervals that are equal but written
    apart ('1 mon', '30 days') raises 0A000."""
    first_form, other_form = _EXTREME_FORMS[op]
    message = (
        f"{function}() of intervals that are equal but written apart has no exact form on "
        f"{_CLICKHOUSE}"
    )

    def form(sql: _Sql, args: list[exp.Expr]) -> exp.Expr:
        h = args[0]
        m, d, u = (_field(h, i) for i in (1, 2, 3))
        present = _f("isNotNull(__m)", m=m)
        key = _key(h)
        fields = {"h": h, "k": key, "m": m, "d": d, "u": u, "p": present}
        first = _f(first_form, **fields)
        other = _f(other_form, **fields)
        count = _f("countIf(__p)", p=present)

        def body(a: exp.Expr, b: exp.Expr, n: exp.Expr) -> exp.Expr:
            tie = _f("(__n > 0 AND __a != __b)", n=n, a=a, b=b)
            raised = _raise("0A000", message, tie)
            held = _fields_raising(_field(a, 1), _field(a, 2), _field(a, 3), raised)
            return _f("if(__n = 0, __null, __held)", n=n, null=_f(_NULL_HELD), held=held)

        return sql.let([first, other, count], body)

    return form


def _sum(sql: _Sql, args: list[exp.Expr]) -> exp.Expr:
    """sum: each field's total. PostgreSQL raises 22008 where a running total overflows, which
    depends on the rows' order: a total outside its field raises 22008 (every order overflows);
    a total inside, where the rows of one sign alone could reach the field's end, raises 0A000."""
    h = args[0]
    present = _f("isNotNull(__f)", f=_field(h, 1))
    totals, ends = [], []
    for index, (low, high) in enumerate(((_I32_MIN, _I32_MAX),) * 2 + ((_I64_MIN, _I64_MAX),)):
        value = _f("toInt128(__f)", f=_field(h, index + 1))
        totals.append(_f("sumIf(__v, __p)", v=value, p=present))
        rising = _f("sumIf(__v, __p AND __v > 0)", v=value, p=present)
        falling = _f("sumIf(__v, __p AND __v < 0)", v=value, p=present)
        ends.append(_f("(__r >= __hi OR __f <= __lo)", r=rising, f=falling, hi=high, lo=low))
    count = _f("countIf(__p)", p=present)
    message = (
        f"sum() of intervals whose running total may reach a field's end has no exact form on "
        f"{_CLICKHOUSE}"
    )

    def body(m: exp.Expr, d: exp.Expr, u: exp.Expr, n: exp.Expr, reach: exp.Expr) -> exp.Expr:
        over = _outside(m, d, u)
        overflow = _raise("22008", _RANGE, _f("(__n > 0 AND __o)", n=n, o=over))
        bounded = _raise(
            "0A000", message, _f("(__n > 0 AND NOT __o AND __r)", n=n, o=over, r=reach)
        )
        held = _fields_raising(m, d, u, overflow, bounded)
        return _f("if(__n = 0, __null, __held)", n=n, null=_f(_NULL_HELD), held=held)

    return sql.let([*totals, count, _chain("__a OR __b", ends)], body)


# --- a timestamp or a date and an interval -------------------------------------------------------


def _days_from_civil(y: exp.Expr, m: exp.Expr, d: exp.Expr) -> exp.Expr:
    """Days from 1970-01-01 of a proleptic Gregorian date (Hinnant's days_from_civil), in Int64."""
    yy = _f("(toInt64(__y) - if(__m <= 2, 1, 0))", y=y, m=m)
    era = _f("intDiv(__yy - if(__yy < 0, 399, 0), 400)", yy=yy)
    yoe = _f("(__yy - __era * 400)", yy=yy, era=era)
    doy = _f("(intDiv(153 * (__m + if(__m > 2, -3, 9)) + 2, 5) + __d - 1)", m=m, d=d)
    doe = _f("(__yoe * 365 + intDiv(__yoe, 4) - intDiv(__yoe, 100) + __doy)", yoe=yoe, doy=doy)
    return _f("(__era * 146097 + __doe - 719468)", era=era, doe=doe)


_NULL_STAMP = "CAST(NULL AS Nullable(DateTime64(6, 'UTC')))"


def _shifted(function: str, negate: bool) -> Callable[[_Sql, int | str, exp.Expr], exp.Expr]:
    """timestamp_pl_interval (and _mi_, the interval negated first, 22008 where a field cannot
    be): the months added, the day clamped to its month's last day, then the days, then the
    microseconds; a step outside PostgreSQL's range raises 22008 (timestamp out of range), as
    timestamp.c does. The timestamp is a literal, so its calendar is read here (a year BC too);
    the answer is DateTime64(6, 'UTC') of its microseconds (polyfill.held_instants), and one past
    the last an Int64 from 1970 holds raises 0A000."""
    message = (
        f"{function}() of a timestamp past {held_instants.HELD_LAST} has no exact form on "
        f"{_CLICKHOUSE}"
    )

    def form(sql: _Sql, stamp: int | str, interval: exp.Expr) -> exp.Expr:
        if isinstance(stamp, str):
            return _f(_NULL_STAMP)
        t = stamp
        year, month, day_of_month = held_instants.civil(t // _DAY_US)
        tod = t - (t // _DAY_US) * _DAY_US
        start = year * 12 + month - 1

        def body(x: exp.Expr) -> exp.Expr:
            m0, d0 = (_f("toInt64(__f)", f=_field(x, i)) for i in (1, 2))
            u0 = _f("toInt128(__f)", f=_field(x, 3))
            negation = _f("0")
            if negate:
                m0, d0, u0 = _f("(-__v)", v=m0), _f("(-__v)", v=d0), _f("(-__v)", v=u0)
                negation = _raise(
                    "22008",
                    _RANGE,
                    _f(
                        "(__m > __hi32 OR __d > __hi32 OR __u > __hi64 "
                        "OR (__m = __hi32 AND __d = __hi32 AND __u = __hi64))",
                        m=m0,
                        d=d0,
                        u=u0,
                        **_BOUNDS,
                    ),
                )

            def calendar(total: exp.Expr) -> exp.Expr:
                ny = _f("intDiv(__t - if(__t < 0, 11, 0), 12)", t=total)

                def day(y: exp.Expr, m: exp.Expr) -> exp.Expr:
                    leap = _f("((__y % 4 = 0 AND __y % 100 != 0) OR __y % 400 = 0)", y=y)
                    last = _f(
                        "if(__m = 2 AND __leap, 29, arrayElement("
                        "[31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31], toUInt8(__m)))",
                        m=m,
                        leap=leap,
                    )
                    nd = _f("least(__dom, __last)", dom=day_of_month, last=last)
                    first = _f(
                        "toInt128(__days) * __du + __tod",
                        days=_days_from_civil(y, m, nd),
                        du=_DAY_US,
                        tod=tod,
                    )
                    s1 = _f("if(__m = 0, toInt128(__t), __first)", m=m0, t=t, first=first)

                    def steps(one: exp.Expr, two: exp.Expr, three: exp.Expr) -> exp.Expr:
                        past = _chain(
                            "__a OR __b",
                            [
                                _f(
                                    "(__s < __first OR __s >= __end)",
                                    s=s,
                                    first=held_instants.PG_FIRST_US,
                                    end=held_instants.PG_STAMP_END_US,
                                )
                                for s in (one, two, three)
                            ],
                        )
                        unheld = _f(
                            "(NOT (__past) AND __three > __last)",
                            past=past,
                            three=three,
                            last=held_instants.HELD_LAST_US,
                        )
                        outside = _f("((__past) OR __unheld)", past=past, unheld=unheld)
                        raised = [
                            _raise("22008", "timestamp out of range", _f("(__p)", p=past)),
                            _raise("0A000", message, unheld),
                        ]
                        held = _f(
                            "toInt64(if(__outside, 0, __three))", outside=outside, three=three
                        )
                        return _f(
                            "fromUnixTimestamp64Micro(__micros, 'UTC')",
                            micros=_chain("__a + __b", [held, *raised, negation]),
                        )

                    def after(one: exp.Expr) -> exp.Expr:
                        two = _f("(__one + toInt128(__d) * __du)", one=one, d=d0, du=_DAY_US)
                        return sql.let(
                            [two],
                            lambda second: steps(one, second, _f("(__s + __u)", s=second, u=u0)),
                        )

                    return sql.let([s1], after)

                return sql.let([ny, _f("(__t - __ny * 12 + 1)", t=total, ny=ny)], day)

            answer = sql.let([_f("(toInt64(__s) + __m)", s=start, m=m0)], calendar)
            return _f(
                "if(isNull(__f), __null, __answer)",
                f=_field(x, 1),
                null=_f(_NULL_STAMP),
                answer=answer,
            )

        return sql.let([interval], body)

    return form


# --- an interval and a time of day ---------------------------------------------------------------

#: A time of day, held as an Int64 of its microseconds of the day (polyfill.clocks): a NULL of it.
_NULL_TIME = clocks.NULL_HELD


def _day() -> exp.Expr:
    """A day's microseconds, signed: ClickHouse's remainder of an Int64 by a UInt64 is unsigned.
    Its remainder takes the dividend's sign, as C's does (r -= r / D * D in timestamp.c)."""
    return _f("toInt64(__d)", d=_DAY_US)


#: A time of day's literal PostgreSQL's time input reads (time_in): hours and minutes, seconds,
#: and a fraction of up to six digits. Any other text (a zone, AM or PM, 'allballs', a seventh
#: digit, which PostgreSQL rounds) is read by no row here, and refused by name.
_CLOCK = re.compile(r"\s*(\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?\s*", re.ASCII)


def _clock_literal(text: str) -> int | None:
    """The microseconds of the day of a time literal; 24:00:00 is PostgreSQL's last."""
    matched = _CLOCK.fullmatch(text)
    if matched is None:
        return None
    hour, minute = int(matched.group(1)), int(matched.group(2))
    second = int(matched.group(3) or 0)
    fraction = int((matched.group(4) or "").ljust(6, "0"))
    if minute > 59 or second > 59 or hour > 24:
        return None
    micros = ((hour * 60 + minute) * 60 + second) * _SECOND_US + fraction
    return micros if micros <= _DAY_US else None


def _clock(argument: exp.Expr, untyped: bool) -> int | str | None:
    """A time of day ``argument``, read here: its microseconds of the day (a literal), or
    _NULL. None for any other value, which no row here reads."""
    value = argument.unnest()
    if isinstance(value, exp.Cast):
        if _said(value) not in _KIND_TYPES["time"]:
            return None
        value = value.this.unnest()
    elif not untyped and not isinstance(value, exp.Null):
        return None
    if isinstance(value, exp.Null):
        return _NULL
    text = _string(value)
    if text is None:
        return None
    return _clock_literal(text)


def _time_of(micros: _Filling) -> exp.Expr:
    """A time of day of its microseconds, an Int64 in [0, a day): held as that Int64
    (polyfill.clocks), exact."""
    return _f("toInt64(__u)", u=micros)


#: time_pl_interval's (+) and time_mi_interval's (-) microseconds, added in Int64.
_MOVED = {False: "(toInt64(__t) + toInt64(__u))", True: "(toInt64(__t) - toInt64(__u))"}


def _time_moved(negate: bool) -> Callable[[_Sql, int | str, exp.Expr], exp.Expr]:
    """time_pl_interval and time_mi_interval (timestamp.c): the interval's microseconds added in
    int64, as its C adds them, then brought into the day; its months and days are not read."""

    def form(sql: _Sql, time: int | str, interval: exp.Expr) -> exp.Expr:
        if isinstance(time, str):
            return _f(_NULL_TIME)

        def body(x: exp.Expr) -> exp.Expr:
            micros = _field(x, 3)
            moved = _f(_MOVED[negate], t=time, u=micros)

            def within(r: exp.Expr) -> exp.Expr:
                rest = _f("(__r % __day)", r=r, day=_day())
                return _time_of(_f("if(__r < 0, __r + __day, __r)", r=rest, day=_day()))

            return _f(
                "if(isNull(__u), __null, __moved)",
                u=micros,
                null=_f(_NULL_TIME),
                moved=sql.let([moved], within),
            )

        return sql.let([interval], body)

    return form


def _time_interval(sql: _Sql, args: list[int | str]) -> exp.Expr:
    """interval of a time (time_interval): its microseconds, no months and no days."""
    del sql
    time = args[0]
    if isinstance(time, str):
        return _f(_NULL_HELD)
    return _literal(0, 0, time)


def _time_mi_time(sql: _Sql, args: list[int | str]) -> exp.Expr:
    """A time of day less a time of day (time_mi_time): the difference of their microseconds, no
    months and no days."""
    del sql
    first, second = args
    if isinstance(first, str) or isinstance(second, str):
        return _f(_NULL_HELD)
    return _literal(0, 0, first - second)


def _interval_time(sql: _Sql, args: list[exp.Expr]) -> exp.Expr:
    """time of an interval (interval_time): its microseconds brought into the day, its months and
    days not read."""

    def body(x: exp.Expr) -> exp.Expr:
        micros = _field(x, 3)
        rest = _f("(toInt64(__u) % __day)", u=micros, day=_day())
        within = _f("if(__r < 0, __r + __day, __r)", r=rest, day=_day())
        return _f(
            "if(isNull(__u), __null, __time)",
            u=micros,
            null=_f(_NULL_TIME),
            time=_time_of(within),
        )

    return sql.let([args[0]], body)


#: overlaps' overloads of an interval (pg_proc's SQL functions: ($1, $1 + $2) overlaps ($3, $4),
#: and so on), by their arguments' kinds: of timestamps (t), or of times of day (T); and overlaps
#: of four times (overlaps_time), whose ends are the times themselves.
_OVERLAPS_KINDS = frozenset({"titi", "titt", "ttti", "TiTi", "TiTT", "TTTi", "TTTT"})


def _overlapped(s1: exp.Expr, e1: exp.Expr, s2: exp.Expr, e2: exp.Expr) -> exp.Expr:
    """overlaps_timestamp's (and overlaps_time's) answer, timestamp.c's steps: each period's start
    the earlier of its ends, a NULL start its end's place, then the comparisons and their NULLs."""

    def period(start: exp.Expr, end: exp.Expr) -> tuple[exp.Expr, exp.Expr]:
        swapped = _f("(isNotNull(__e) AND __s > __e)", s=start, e=end)
        first = _f("if(isNull(__s), __e, if(__w, __e, __s))", s=start, e=end, w=swapped)
        last = _f("if(isNull(__s), NULL, if(__w, __s, __e))", s=start, e=end, w=swapped)
        return first, last

    (t1, u1), (t2, u2) = period(s1, e1), period(s2, e2)
    return _f(
        "multiIf(isNull(__t1) OR isNull(__t2), CAST(NULL AS Nullable(Bool)), "
        "__t1 > __t2, if(isNull(__u2), CAST(NULL AS Nullable(Bool)), if(__t1 < __u2, true, "
        "if(isNull(__u1), CAST(NULL AS Nullable(Bool)), false))), "
        "__t1 < __t2, if(isNull(__u1), CAST(NULL AS Nullable(Bool)), if(__t2 < __u1, true, "
        "if(isNull(__u2), CAST(NULL AS Nullable(Bool)), false))), "
        "if(isNull(__u1) OR isNull(__u2), CAST(NULL AS Nullable(Bool)), true))",
        t1=t1,
        u1=u1,
        t2=t2,
        u2=u2,
    )


def _overlaps(sql: _Sql, kinds: str, read: list[exp.Expr | int | str]) -> exp.Expr:
    """overlaps of two periods, either end of each an interval from its start: that end is the
    start plus the interval, as PostgreSQL's SQL function computes it."""
    clock = kinds[0] == "T"
    moved = _time_moved(False) if clock else _shifted("overlaps", False)

    def value(micros: exp.Expr | int | str) -> exp.Expr:
        if isinstance(micros, str):
            return _f(_NULL_TIME) if clock else _f(_NULL_STAMP)
        assert isinstance(micros, int)
        if clock:
            return _time_of(micros)
        return _f("fromUnixTimestamp64Micro(toInt64(__u), 'UTC')", u=micros)

    def end(start: exp.Expr | int | str, kind: str, given: exp.Expr | int | str) -> exp.Expr:
        if kind != "i":
            return value(given)
        assert not isinstance(start, exp.Expr) and isinstance(given, exp.Expr)
        return moved(sql, start, given)

    ends = [
        value(read[0]),
        end(read[0], kinds[1], read[1]),
        value(read[2]),
        end(read[2], kinds[3], read[3]),
    ]
    return sql.let(ends, _overlapped)


# --- an interval times or divided by a number ---------------------------------------------------

#: A float8 literal's text, as ClickHouse's Float64 reads it: a special value by its name.
_SPECIAL_FLOATS = {
    "nan": "nan",
    "infinity": "inf",
    "+infinity": "inf",
    "inf": "inf",
    "+inf": "inf",
    "-infinity": "-inf",
    "-inf": "-inf",
}
#: The numeric types a factor's literal may be cast to: its double's value is the literal's.
_DOUBLES = frozenset({"double precision", "float", "float8", "double", "numeric", "decimal"})
_INTEGERS = frozenset({"integer", "int", "int4", "bigint", "int8", "smallint", "int2"})
_REALS = frozenset({"real", "float4"})


def _number_text(node: exp.Expr) -> str | None:
    """A numeric literal's text, its sign kept (-2.25 is a minus of a literal)."""
    value = node.unnest()
    if isinstance(value, exp.Neg):
        inner = _number_text(value.this)
        return None if inner is None else ("-" + inner).replace("--", "")
    if isinstance(value, exp.Literal) and not value.is_string:
        return value.this
    return None


def _float(text: str) -> exp.Expr | None:
    """ClickHouse's Float64 of a float8's input text, as float8in reads it; None for no number."""
    lowered = text.strip().lower()
    if lowered in _SPECIAL_FLOATS:
        return _f("toFloat64(__t)", t=exp.Literal.string(_SPECIAL_FLOATS[lowered]))
    try:
        float(lowered)
    except ValueError:
        return None
    if not re.fullmatch(r"[+-]?[0-9.e+-]+", lowered):
        return None
    return _f("toFloat64(__t)", t=exp.Literal.string(lowered))


def _factor(argument: exp.Expr, untyped: bool) -> exp.Expr | str | None:
    """A factor read here: its Float64 (a numeric literal, one cast to a number, an untyped
    string where the call takes a float8), _NULL for a NULL; None for any other value."""
    value = argument.unnest()
    if isinstance(value, exp.Null):
        return _NULL
    if isinstance(value, exp.Neg):
        inner = _factor(value.this, untyped=False)
        return None if not isinstance(inner, exp.Expr) else _f("(-__x)", x=inner)
    if isinstance(value, exp.Cast):
        said = _said(value)
        inner = value.this.unnest()
        if isinstance(inner, exp.Null):
            return _NULL
        text = _number_text(inner) if _string(inner) is None else _string(inner)
        if text is None or said not in _DOUBLES | _INTEGERS | _REALS:
            return None
        if said in _INTEGERS:
            if not re.fullmatch(r"[+-]?\d+", text.strip()):
                return None
            return _f("toFloat64(__x)", x=int(text))
        read = _float(text)
        if read is not None and said in _REALS:
            return _f("toFloat64(toFloat32(__x))", x=read)
        return read
    if untyped and _string(value) is not None:
        return _float(_string(value) or "")
    text = _number_text(value)
    return None if text is None else _float(text)


def _fits(value: exp.Expr, bits: int) -> exp.Expr:
    """FLOAT8_FITS_IN_INT32 / _INT64: the double inside the integer's range, NaN not."""
    low = -(2 ** (bits - 1))
    return _f("(__v >= __lo AND __v < __hi)", v=value, lo=float(low), hi=float(-low))


#: interval_mul's (*) and interval_div's (/) forms: a field scaled, the time scaled with the
#: seconds, and the factor's test of a number the arithmetic reads.
_SCALED_FORMS = {
    False: (
        "(toFloat64(__x) * __g)",
        "roundBankers(toFloat64(__u) * __g + __s * 1000000.0)",
        "(NOT __nan AND NOT __inf)",
    ),
    True: (
        "(toFloat64(__x) / __g)",
        "roundBankers(toFloat64(__u) / __g + __s * 1000000.0)",
        "(NOT __nan AND NOT __inf AND NOT __zero)",
    ),
}


def _scaled(function: str, divide: bool) -> Callable[[_Sql, list[exp.Expr | str]], exp.Expr]:
    """interval_mul and interval_div (PostgreSQL 17, timestamp.c), in Float64 as its C does them
    in doubles: months and days scaled and truncated, their fractions cascaded down (a month's to
    days at 30, rounded to a microsecond; a day's to seconds at 86400, rounded so), whole days of
    the seconds carried, then the time scaled with the seconds and rounded half to even (rint).
    22008 where a field overflows or the factor is NaN; 22012 for a division by zero; an
    infinite factor's infinite answer (PostgreSQL 17's) has no form here: 0A000."""
    field_form, time_form, sane_form = _SCALED_FORMS[divide]
    infinite = (
        f"{function}() of an infinite factor answers an infinite interval, which has no form on "
        f"{_CLICKHOUSE}"
    )

    def tests(f: exp.Expr) -> tuple[exp.Expr, exp.Expr, exp.Expr]:
        return _f("isNaN(__f)", f=f), _f("isInfinite(__f)", f=f), _f("(__f = 0)", f=f)

    def form(sql: _Sql, args: list[exp.Expr | str]) -> exp.Expr:
        held, factor = args
        if isinstance(factor, str):
            return _f(_NULL_HELD)
        assert isinstance(held, exp.Expr)

        def body(x: exp.Expr, f: exp.Expr) -> exp.Expr:
            nan, inf, zero = tests(f)
            sane = _f(sane_form, nan=nan, inf=inf, zero=zero)
            return sql.let([_f("if(__s, __f, 1.0)", s=sane, f=f)], lambda g: scaled(x, f, g, sane))

        def scaled(x: exp.Expr, f: exp.Expr, g: exp.Expr, sane: exp.Expr) -> exp.Expr:
            """``g`` the factor where it is a number the arithmetic reads, else 1 (its answer is
            then a raise): ClickHouse converts a NaN or an infinity to no integer."""
            m, d, u = (_field(x, i) for i in (1, 2, 3))
            nan, inf, zero = tests(f)
            rm, rd = _f(field_form, x=m, g=g), _f(field_form, x=d, g=g)
            ok_m, ok_d = _fits(rm, 32), _fits(rd, 32)
            rm_ = _f("if(__ok, __r, 0.0)", ok=ok_m, r=rm)
            rd_ = _f("if(__ok, __r, 0.0)", ok=ok_d, r=rd)

            def whole(mm: exp.Expr, dd: exp.Expr, fm: exp.Expr, fd: exp.Expr) -> exp.Expr:
                mrd = _f(
                    "(roundBankers((__fm - toFloat64(__mm)) * 30 * 1000000.0) / 1000000.0)",
                    fm=fm,
                    mm=mm,
                )

                def remainders(mr: exp.Expr) -> exp.Expr:
                    sr = _f(
                        "(roundBankers((__fd - toFloat64(__dd) + __mr - trunc(__mr)) * 86400 "
                        "* 1000000.0) / 1000000.0)",
                        fd=fd,
                        dd=dd,
                        mr=mr,
                    )

                    def carried(s: exp.Expr) -> exp.Expr:
                        over = _f("(abs(__s) >= 86400)", s=s)
                        whole_days = _f("toInt64(trunc(__s / 86400))", s=s)
                        days_carry = _f("if(__o, __w, 0)", o=over, w=whole_days)
                        s2 = _f(
                            "if(__o, __s - toFloat64(__w * 86400), __s)",
                            o=over,
                            s=s,
                            w=whole_days,
                        )

                        def last(d2: exp.Expr, s3: exp.Expr) -> exp.Expr:
                            d3 = _f("(__d + toInt64(trunc(__mr)))", d=d2, mr=mr)
                            rt = _f(time_form, u=u, g=g, s=s3)
                            ok_t = _fits(rt, 64)
                            micros = _f("toInt128(toInt64(if(__ok, __r, 0.0)))", ok=ok_t, r=rt)
                            bad = _f(
                                "(NOT __okm OR NOT __okd OR NOT __okt OR "
                                "__d < __lo32 OR __d > __hi32 OR __out)",
                                okm=ok_m,
                                okd=ok_d,
                                okt=ok_t,
                                d=d2,
                                out=_outside(mm, d3, micros),
                                **_BOUNDS,
                            )
                            checked = _f("(__s AND __b)", s=sane, b=bad)
                            if divide:
                                raised = [
                                    _raise("22012", "division by zero", zero),
                                    _raise("22008", _RANGE, nan),
                                    _raise("22008", _RANGE, checked),
                                ]
                            else:
                                raised = [
                                    _raise(
                                        "22008",
                                        _RANGE,
                                        _f(
                                            "(__nan OR (__inf AND __k = 0))",
                                            nan=nan,
                                            inf=inf,
                                            k=_key(x),
                                        ),
                                    ),
                                    _raise(
                                        "0A000",
                                        infinite,
                                        _f("(__inf AND __k != 0)", inf=inf, k=_key(x)),
                                    ),
                                    _raise("22008", _RANGE, checked),
                                ]
                            zeroed = _f("(NOT __s)", s=sane)  # by an infinity: a zero interval
                            return _fields_raising(
                                _f("if(__z, 0, __v)", z=zeroed, v=mm),
                                _f("if(__z, 0, __v)", z=zeroed, v=d3),
                                _f("if(__z, 0, __v)", z=zeroed, v=micros),
                                *raised,
                            )

                        return sql.let([_f("(__d + __c)", d=dd, c=days_carry), s2], last)

                    return sql.let([sr], carried)

                return sql.let([mrd], remainders)

            answer = sql.let(
                [
                    _f("toInt64(trunc(__r))", r=rm_),
                    _f("toInt64(trunc(__r))", r=rd_),
                    rm_,
                    rd_,
                ],
                whole,
            )
            return _f(
                "if(isNull(__m) OR isNull(__f), __null, __answer)",
                m=m,
                f=f,
                null=_f(_NULL_HELD),
                answer=answer,
            )

        return sql.let([held, factor], body)

    return form


# --- the rows -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Row:
    """A function of intervals: its PostgreSQL name, its arguments' kinds (i: an interval,
    t: a timestamp, d: a date, u: a unit's text), what it answers (interval, or another type's
    ClickHouse value) and its form."""

    names: frozenset[str]
    kinds: str
    form: Callable[..., exp.Expr]
    interval: bool
    untyped: bool = False
    aggregate: bool = False


def _make_interval(sql: _Sql, args: list[exp.Expr | str]) -> exp.Expr:
    """make_interval(years, months, weeks, days, hours, mins, secs) (PostgreSQL 17, timestamp.c):
    each step checked as its C checks it (pg_mul and pg_add overflow), 22008 where one overflows,
    the seconds NaN or infinite, or the answer an infinity's fields; the seconds scaled to
    microseconds and rounded half to even (rint). NULL of any NULL argument."""
    del sql
    if any(isinstance(a, str) for a in args):
        return _f(_NULL_HELD)
    y, mo, w, d, h, mi = (_f("toInt128(__a)", a=a) for a in args[:6])
    secs = args[6]
    year_months, week_days = _f("(__y * 12)", y=y), _f("(__w * 7)", w=w)
    months = _f("(__a + __b)", a=year_months, b=mo)
    days = _f("(__a + __b)", a=week_days, b=d)
    scaled = _f("(if(isNaN(__s) OR isInfinite(__s), 0.0, __s) * 1000000.0)", s=secs)
    seconds_us = _f("toInt128(roundBankers(if(__ok, __s, 0.0)))", ok=_fits(scaled, 64), s=scaled)
    hours_us = _f("(__h * __hu)", h=h, hu=_HOUR_US)
    mins_us = _f("(__m * __mu)", m=mi, mu=_MINUTE_US)
    micros = _f("(__h + __m + __s)", h=hours_us, m=mins_us, s=seconds_us)
    steps = _chain(
        "__a OR __b",
        [
            _f("isNaN(__s)", s=secs),
            _f("isInfinite(__s)", s=secs),
            _f("NOT __ok", ok=_fits(scaled, 64)),
            _outside32(year_months),
            _outside32(week_days),
            _outside64(hours_us),
            _outside64(mins_us),
            _outside64(_f("(__h + __m)", h=hours_us, m=mins_us)),
        ],
    )
    raised = _raise("22008", _RANGE, steps)
    checked = _raise("22008", _RANGE, _outside(months, days, micros))
    return _fields_raising(months, days, micros, raised, checked)


def _rows() -> dict[str, _Row]:
    rows: dict[str, _Row] = {}
    for name, op in _COMPARISONS.items():
        rows[f"interval_{name}"] = _Row(
            frozenset({f"interval_{name}"}), "ii", _compared(op), False, untyped=True
        )
    rows["interval_cmp"] = _Row(frozenset({"interval_cmp"}), "ii", _cmp, False, untyped=True)
    rows["interval_larger"] = _Row(
        frozenset({"interval_larger"}), "ii", _chosen(">"), True, untyped=True
    )
    rows["interval_smaller"] = _Row(
        frozenset({"interval_smaller"}), "ii", _chosen("<"), True, untyped=True
    )
    rows["interval_pl"] = _Row(
        frozenset({"interval_pl"}), "ii", _arithmetic("+"), True, untyped=True
    )
    rows["interval_mi"] = _Row(
        frozenset({"interval_mi"}), "ii", _arithmetic("-"), True, untyped=True
    )
    rows["interval_um"] = _Row(frozenset({"interval_um"}), "i", _negated, True, untyped=True)
    rows["justify_days"] = _Row(frozenset({"justify_days"}), "i", _justify_days, True, untyped=True)
    rows["justify_hours"] = _Row(
        frozenset({"justify_hours"}), "i", _justify_hours, True, untyped=True
    )
    rows["justify_interval"] = _Row(
        frozenset({"justify_interval"}), "i", _justify_interval, True, untyped=True
    )
    rows["isfinite"] = _Row(frozenset({"isfinite"}), "i", _isfinite, False)
    rows["extract"] = _Row(frozenset({"extract"}), "ui", _part(True), False)
    rows["date_part"] = _Row(frozenset({"date_part"}), "ui", _part(False), False)
    rows["max"] = _Row(frozenset({"max"}), "i", _extreme("max", "Max"), True, aggregate=True)
    rows["min"] = _Row(frozenset({"min"}), "i", _extreme("min", "Min"), True, aggregate=True)
    rows["sum"] = _Row(frozenset({"sum"}), "i", _sum, True, aggregate=True)
    rows["interval_mul"] = _Row(
        frozenset({"interval_mul"}), "if", _scaled("interval_mul", False), True, untyped=True
    )
    rows["mul_d_interval"] = _Row(
        frozenset({"mul_d_interval"}), "fi", _scaled("mul_d_interval", False), True, untyped=True
    )
    rows["interval_div"] = _Row(
        frozenset({"interval_div"}), "if", _scaled("interval_div", True), True, untyped=True
    )
    for function, kinds, negate in (
        ("timestamp_pl_interval", "ti", False),
        ("timestamp_mi_interval", "ti", True),
        ("interval_pl_timestamp", "it", False),
        ("date_pl_interval", "di", False),
        ("date_mi_interval", "di", True),
        ("interval_pl_date", "id", False),
    ):
        rows[function] = _Row(
            frozenset({function}), kinds, _shifted(function, negate), False, untyped=True
        )
    for function, kinds, negate in (
        ("time_pl_interval", "Ti", False),
        ("time_mi_interval", "Ti", True),
        ("interval_pl_time", "iT", False),
    ):
        rows[function] = _Row(
            frozenset({function}), kinds, _time_moved(negate), False, untyped=True
        )
    rows["overlaps_timestamp"] = _Row(
        frozenset({"overlaps_timestamp", "overlaps"}), "????", _overlaps, False
    )
    rows["interval"] = _Row(frozenset({"interval"}), "T", _time_interval, True)
    rows["time_mi_time"] = _Row(frozenset({"time_mi_time"}), "TT", _time_mi_time, True)
    rows["time"] = _Row(frozenset({"time"}), "i", _interval_time, False)
    rows["make_interval"] = _Row(frozenset({"make_interval"}), "fffffff", _make_interval, True)
    return rows


_ROWS = _rows()
_NAMES = frozenset(_ROWS)
#: The rows whose answer is a time of day (held as polyfill.clocks holds one).
_TIME_ANSWERS = frozenset({"time_pl_interval", "time_mi_interval", "interval_pl_time", "time"})

#: PostgreSQL's operators of intervals, by sqlglot's node: the row each is, by its operands'
#: kinds (unary minus has one).
_OPERATORS: dict[type[exp.Expr], dict[str, str]] = {
    exp.EQ: {"ii": "interval_eq"},
    exp.NEQ: {"ii": "interval_ne"},
    exp.LT: {"ii": "interval_lt"},
    exp.LTE: {"ii": "interval_le"},
    exp.GT: {"ii": "interval_gt"},
    exp.GTE: {"ii": "interval_ge"},
    exp.Add: {
        "ii": "interval_pl",
        "ti": "timestamp_pl_interval",
        "it": "interval_pl_timestamp",
        "di": "date_pl_interval",
        "id": "interval_pl_date",
        "Ti": "time_pl_interval",
        "iT": "interval_pl_time",
    },
    exp.Sub: {
        "ii": "interval_mi",
        "ti": "timestamp_mi_interval",
        "di": "date_mi_interval",
        "Ti": "time_mi_interval",
        "TT": "time_mi_time",
    },
    exp.Neg: {"i": "interval_um"},
    exp.Mul: {"if": "interval_mul", "fi": "mul_d_interval"},
    exp.Div: {"if": "interval_div"},
}


def _kind(argument: exp.Expr) -> str | None:
    """An operand's kind, as the statement says it: i, t or d; None for any other."""
    value = argument.unnest()
    if value.meta.get(HELD):
        return "i"
    said = _said(value)
    if said == "interval" or isinstance(value, exp.Interval):
        return "i"
    if isinstance(value, exp.Column) and _held_column(value):
        return "i"
    if said in _KIND_TYPES["time"]:
        return "T"
    if _factor(value, untyped=False) is not None and not isinstance(value, exp.Null):
        return "f"
    if said in _KIND_TYPES["timestamp"]:
        return "t"
    if said == "date":
        return "d"
    call = trino.called(value)
    if call is not None:
        named = call[0] & _NAMES
        if named and _ROWS[next(iter(named))].interval:
            return "i"
    if type(value) in _OPERATORS:
        operands = _operands(value)
        if operands is not None and _OPERATORS[type(value)].get(operands[0]) in _INTERVAL_ROWS:
            return "i"
    return None


_INTERVAL_ROWS = frozenset(name for name, row in _ROWS.items() if row.interval)


def _operands(node: exp.Expr) -> tuple[str, list[exp.Expr]] | None:
    args = [node.this] if isinstance(node, exp.Neg) else [node.this, node.expression]
    kinds = [_kind(a) for a in args]
    if None in kinds:
        return None
    return "".join(k for k in kinds if k is not None), args


def _mentions_interval(node: exp.Expr) -> bool:
    """Whether ``node`` may hold an interval: a type of interval, a value a row here wrote, a call
    of a row here, or a column of a VALUES list of intervals. Read before any operand's type,
    which is costly to read of a deep expression (function_types reads every call it holds)."""
    for inner in node.walk():
        if inner.meta.get(HELD):
            return True
        if isinstance(inner, exp.DataType) and inner.this in _INTERVAL_OR_CLOCK:
            return True  # a time less a time is an interval (time_mi_time)
        if isinstance(inner, (exp.Interval, exp.MakeInterval)):
            return True
        if isinstance(inner, exp.Anonymous) and inner.name.lower() in _NAMES - _SHARED:
            return True
        if isinstance(inner, exp.Column) and _interval_column(inner):
            return True
    return False


_INTERVAL_OR_CLOCK = frozenset({exp.DataType.Type.INTERVAL, exp.DataType.Type.TIME})
#: The names of rows here that other types' calls have too: a call of one says no interval.
_SHARED = frozenset(
    {"max", "min", "sum", "extract", "date_part", "isfinite", "time", "overlaps_timestamp"}
)
#: The rows of a type's own name, each of one overload: a call of another is another row's.
_CASTS = frozenset({"interval", "time"})


def _interval_column(column: exp.Column) -> bool:
    """Whether ``column`` is one of a VALUES list whose cells are intervals (cast, or written)."""
    select = column.find_ancestor(exp.Select)
    source = select.args.get("from_") if select is not None else None
    values = source.this if source is not None else None
    if not isinstance(values, exp.Values) or values.args.get("alias") is None:
        return False
    names = [c.name for c in values.args["alias"].columns]
    if column.name not in names:
        return False
    index = names.index(column.name)
    for row in values.expressions:
        cell = row.expressions[index].unnest()
        if cell.meta.get(HELD) or (
            isinstance(cell, exp.Cast) and cell.to.this == exp.DataType.Type.INTERVAL
        ):
            return True
    return False


def _may_be(node: exp.Expr, name: str) -> bool:
    """Whether ``node`` may be a call of the row ``name``: its operator is one of that row's, or
    it calls that name. Read before _mentions_interval, which walks the node's every descendant:
    every row asks of every node, so a deep form (range_agg's on ClickHouse) is read once a row,
    not once a row and a node, for each of its operators."""
    operators = _OPERATORS.get(type(node))
    if operators is not None:
        if name == "time_mi_time":
            # a time less a time: both operands say time, read without a walk (no interval in it)
            return all(_said(o.unnest()) in _KIND_TYPES["time"] for o in node.iter_expressions())
        return name in operators.values()
    call = trino.called(node)
    return call is not None and name in call[0]


def _call(node: exp.Expr, name: str | None = None) -> tuple[str, _Row, list[exp.Expr]] | None:
    """The row ``node`` is a call of, by its name or its operator, and its arguments; with
    ``name``, None for a call of any other row."""
    if name is not None and not _may_be(node, name):
        return None
    if not _mentions_interval(node):
        return None
    if type(node) in _OPERATORS:
        operands = _operands(node)
        if operands is None:
            return None
        name = _OPERATORS[type(node)].get(operands[0])
        return None if name is None else (name, _ROWS[name], operands[1])
    call = trino.called(node)
    if call is None:
        return None
    named = call[0] & _NAMES
    if not named:
        return None
    name = next(iter(named))
    row = _ROWS[name]
    args = call[1]
    if len(args) != len(row.kinds):
        return None
    return name, row, args


def _past_the_type(argument: exp.Expr) -> None:
    """PostgreSQL's 22008 of a literal of interval whose months, its years' and its own together,
    pass int32 ('178956971 years'): interval_in raises it as the statement is read, before any
    call reads the value (REQ-2236, amended 2026-11-23, as on DuckDB)."""
    value = argument.unnest()
    if not isinstance(value, exp.Cast) or _said(value) != "interval":
        return
    text = _string(value.this.unnest())
    if text is not None and past_the_type(text):
        raise Refused(Refusal("22008", _RANGE), ruling=True)


def _written(node: exp.Expr, sql: _Sql) -> exp.Expr | None:
    """The ClickHouse tree of ``node``, a call of a row here, its arguments read; None where the row
    does not read them. An interval answer is the held tuple."""
    found = _call(node)
    if found is None:
        return None
    name, row, args = found
    if row.aggregate and not _plain_aggregate(node):
        return None
    if (name == "isfinite" or row.aggregate) and _said_kinds(args) != "i":
        return None  # max, min, sum and isfinite of another type are other rows'
    if name in _CASTS and _said_kinds(args) != row.kinds:
        return None  # interval(interval, integer), time(timestamp): other overloads
    if name == "overlaps_timestamp":
        return _overlaps_written(sql, args)
    read: list[exp.Expr | int | str] = []
    unit: str | None = None
    for kind, argument in zip(row.kinds, args):
        if kind == "i":
            value = _interval(argument, sql, untyped=row.untyped)
            if value is None:
                _past_the_type(argument)
            if value is None and name not in _SHARED and isinstance(argument.unnest(), exp.Column):
                # a table's column: ClickHouse holds no interval of it to read (and the call's
                # name says the column is one, which no other row answers)
                raise _refused_literal(f"{name}() of a table's interval column", _CLICKHOUSE)
        elif kind == "u":
            text = _unit(argument)
            if text is False:
                return None
            unit = text if isinstance(text, str) else None
            continue
        elif kind == "f":
            value = _factor(argument, row.untyped)
        elif kind == "T":
            value = _clock(argument, row.untyped)
        else:
            value = _instant(argument, "timestamp" if kind == "t" else "date", row.untyped)
        if value is None:
            return None
        read.append(value)
    if row.kinds == "ui":
        return row.form(sql, read, unit)
    if row.kinds in ("ti", "di", "Ti"):
        return row.form(sql, read[0], read[1])
    if row.kinds in ("it", "id", "iT"):
        return row.form(sql, read[1], read[0])
    if row.kinds == "fi":
        return row.form(sql, [read[1], read[0]])
    return row.form(sql, read)


def _period_kind(argument: exp.Expr) -> str:
    """An end of a period's kind, by the type the statement says of it (a NULL's too)."""
    said = _said(argument.unnest())
    if said == "interval":
        return "i"
    if said in _KIND_TYPES["timestamp"]:
        return "t"
    if said in _KIND_TYPES["time"]:
        return "T"
    return "?"


def _overlaps_written(sql: _Sql, args: list[exp.Expr]) -> exp.Expr | None:
    """overlaps of an interval, its arguments read: None for overlaps of four timestamps or four
    times, which are other rows', and for an argument no row here reads."""
    kinds = "".join(_period_kind(a) for a in args)
    if kinds not in _OVERLAPS_KINDS:
        return None
    read: list[exp.Expr | int | str] = []
    for kind, argument in zip(kinds, args):
        if kind == "i":
            value = _interval(argument, sql)
        elif kind == "T":
            value = _clock(argument, untyped=False)
        else:
            value = _instant(argument, "timestamp", untyped=False)
        if value is None:
            return None
        read.append(value)
    return _overlaps(sql, kinds, read)


def _said_kinds(args: list[exp.Expr]) -> str:
    return "".join(_kind(a) or "?" for a in args)


def _plain_aggregate(node: exp.Expr) -> bool:
    """An aggregate of its rows: no window, no DISTINCT, no FILTER, which this row does not read."""
    if isinstance(node.parent, (exp.Window, exp.Filter)):
        return False
    return not any(isinstance(a, exp.Distinct) for a in node.iter_expressions())


def _unit(argument: exp.Expr) -> str | None | bool:
    """extract's and date_part's unit: a literal's text, None for a NULL, False for one a row
    computes (refused by name)."""
    value = argument.unnest()
    if isinstance(value, exp.Cast):
        value = value.this.unnest()
    if isinstance(value, exp.Null):
        return None
    text = _string(value)
    if text is None and isinstance(value, exp.Var):
        text = value.name  # extract(year from x): its unit a keyword
    return False if text is None else text


def _answered_as_text(node: exp.Expr) -> bool | None:
    """Where an interval answer goes: True to the client (the select list), False to another row
    here, None anywhere else (the call is refused by name)."""
    parent = node.parent
    while isinstance(parent, exp.Paren):
        parent = parent.parent
    if isinstance(parent, exp.Alias):
        parent = parent.parent
        return True if isinstance(parent, exp.Select) else None
    if isinstance(parent, exp.Select):
        return True if node.arg_key == "expressions" or isinstance(node.parent, exp.Paren) else None
    if parent is None:
        # a copy of a pattern rule's argument, read by that rule (function_macros._polyfilled):
        # the walk's first reading (inline's) saw where it stands, and refused it anywhere else
        return False
    if type(parent) in _OPERATORS:
        return False
    if isinstance(parent, exp.Cast) and _said(parent) in _TEXT_TYPES:
        return True  # f(..)::text: interval_out's text is the cast's answer
    call = trino.called(parent)
    if call is not None and call[0] & _NAMES:
        return False
    return None


#: The text types a cast of an interval's answer to is that answer's text (interval_out).
_TEXT_TYPES = frozenset({"text", "varchar", "character varying"})


def _rewrite(name: str) -> Callable[[exp.Expr, str], exp.Expr | None]:
    """The rewrite of the row ``name``: a call of it (or of its operator) held as
    Tuple(months, days, microseconds), in PostgreSQL's arithmetic."""

    def rewrite(node: exp.Expr, dialect: str) -> exp.Expr | None:
        if dialect != _CLICKHOUSE or (type(node) not in _OPERATORS and trino.called(node) is None):
            return None
        found = _call(node, name)
        if found is None or found[0] != name:
            return None
        sql = _Sql()
        written = _written(node, sql)
        if written is None:
            return None
        shown = _answered_as_text(node) if found[1].interval else False
        if shown is None and type(node) in _OPERATORS:
            # an operator names no function, so no older refusal reads it (engine_refusals): its
            # interval would reach ClickHouse as a type it has none of
            raise Refused(Refusal("0A000", f"{name}() has no form on {_CLICKHOUSE}"), ruling=True)
        if shown is None:
            return None
        tree = sql.text(written) if shown else written
        if found[1].interval and not shown:
            tree.meta[HELD] = True
        if found[0] in _TIME_ANSWERS:
            tree.meta[clocks.HELD] = True  # shown as its text where it reaches the client
        return tree

    rewrite.__doc__ = f"{name} of intervals held as Tuple(months, days, microseconds)."
    rewrite.__qualname__ = rewrite.__name__ = f"{name}_of_intervals"
    return rewrite


#: What a statement a row may rewrite holds where it names no function: an interval's operator.
_MENTIONS = r"\binterval\b"

_HELD_STATED = (
    "Held as Tuple(months Int32, days Int32, microseconds Int64), PostgreSQL's own fields: exact. "
    "A literal is read as PostgreSQL's interval input reads it (IntervalStyle postgres): amounts "
    "and their units, a clock, signs, fractions, '@' and 'ago'. ISO 8601 and SQL standard input, "
    "a bare number, infinity, and a value whose type no statement says (a table's column) are "
    "refused by name."
)
_TEXT_STATED = (
    " An interval answer in the select list is interval_out's text (IntervalStyle postgres); one "
    "anywhere else but another interval call is refused by name."
)
_RANGE_STATED = (
    " A field that overflows is PostgreSQL's error 22008 (interval out of range), where PostgreSQL"
    " raises it."
)


@dataclass(frozen=True)
class _Doc:
    feature: str
    summary: str
    stated: str = ""


_DOCS: dict[str, _Doc] = {
    "interval_eq": _Doc("interval_eq(interval, interval)", "Whether two intervals are equal (=)."),
    "interval_ne": _Doc("interval_ne(interval, interval)", "Whether two intervals differ (<>)."),
    "interval_lt": _Doc("interval_lt(interval, interval)", "Whether an interval is less (<)."),
    "interval_le": _Doc("interval_le(interval, interval)", "Whether an interval is not more (<=)."),
    "interval_gt": _Doc("interval_gt(interval, interval)", "Whether an interval is more (>)."),
    "interval_ge": _Doc("interval_ge(interval, interval)", "Whether an interval is not less (>=)."),
    "interval_cmp": _Doc(
        "interval_cmp(interval, interval)", "btree's comparison of two intervals."
    ),
    "interval_larger": _Doc(
        "interval_larger(interval, interval)", "The larger of two intervals.", _TEXT_STATED
    ),
    "interval_smaller": _Doc(
        "interval_smaller(interval, interval)", "The smaller of two intervals.", _TEXT_STATED
    ),
    "interval_pl": _Doc(
        "interval_pl(interval, interval)",
        "The sum of two intervals (+).",
        _TEXT_STATED + _RANGE_STATED,
    ),
    "interval_mi": _Doc(
        "interval_mi(interval, interval)",
        "The difference of two intervals (-).",
        _TEXT_STATED + _RANGE_STATED,
    ),
    "interval_um": _Doc(
        "interval_um(interval)", "An interval negated (unary -).", _TEXT_STATED + _RANGE_STATED
    ),
    "justify_days": _Doc(
        "justify_days(interval)",
        "An interval with each 30 days as a month.",
        _TEXT_STATED + _RANGE_STATED,
    ),
    "justify_hours": _Doc(
        "justify_hours(interval)",
        "An interval with each 24 hours as a day.",
        _TEXT_STATED + _RANGE_STATED,
    ),
    "justify_interval": _Doc(
        "justify_interval(interval)",
        "An interval justified by days and hours, its signs one.",
        _TEXT_STATED + _RANGE_STATED,
    ),
    "isfinite": _Doc(
        "isfinite(interval)",
        "Whether an interval is finite.",
        " No interval held here is infinite: an infinity's literal is refused by name.",
    ),
    "extract": _Doc(
        "extract(text, interval)",
        "A part of an interval, as a numeric.",
        " The unit is read as the statement writes it, a literal or a NULL; one a row computes is "
        "refused by name. A unit an interval has no part of raises 0A000, and one PostgreSQL does "
        "not know 22023, as PostgreSQL's do.",
    ),
    "date_part": _Doc(
        "date_part(text, interval)",
        "A part of an interval, as a double precision.",
        " The unit is read as the statement writes it, a literal or a NULL; one a row computes is "
        "refused by name. A unit an interval has no part of raises 0A000, and one PostgreSQL does "
        "not know 22023, as PostgreSQL's do.",
    ),
    "max": _Doc(
        "max(interval)",
        "The largest of a group's intervals.",
        _TEXT_STATED + " PostgreSQL answers the last of intervals that are equal but written "
        "apart ('1 mon' and '30 days'), in its scan's order, which ClickHouse does not keep: such "
        "a tie for the largest raises 0A000. A window, DISTINCT or FILTER is refused by name.",
    ),
    "min": _Doc(
        "min(interval)",
        "The smallest of a group's intervals.",
        _TEXT_STATED + " PostgreSQL answers the last of intervals that are equal but written "
        "apart, in its scan's order, which ClickHouse does not keep: such a tie for the smallest "
        "raises 0A000. A window, DISTINCT or FILTER is refused by name.",
    ),
    "sum": _Doc(
        "sum(interval)",
        "The sum of a group's intervals.",
        _TEXT_STATED
        + " A total past a field is PostgreSQL's error 22008 (interval out of range). PostgreSQL "
        "raises it where a running total overflows, which depends on its scan's order: where the "
        "rows of one sign alone reach a field's end and the total does not, 0A000 is raised. A "
        "window, DISTINCT or FILTER is refused by name.",
    ),
}
_SCALED_STATED = (
    _TEXT_STATED
    + " PostgreSQL 17's arithmetic, in Float64 as its C does it in doubles: months and "
    "days scaled and truncated, their fractions cascaded down (a month at 30 days, a day at 86400 "
    "seconds, each rounded to a microsecond), then the time rounded half to even. The factor is "
    "read as the statement writes it: a number, a NULL, or one cast to a number; one a row "
    "computes is refused by name. A field that overflows, or a NaN factor, is PostgreSQL's error "
    "22008, and a division by zero its 22012, where PostgreSQL raises them; an infinite factor's "
    "infinite answer is refused (0A000), and a division by an infinite one answers a zero "
    "interval, as PostgreSQL 17's does."
)
_DOCS["interval_mul"] = _Doc(
    "interval_mul(interval, double precision)", "An interval times a number (*).", _SCALED_STATED
)
_DOCS["mul_d_interval"] = _Doc(
    "mul_d_interval(double precision, interval)", "A number times an interval (*).", _SCALED_STATED
)
_DOCS["make_interval"] = _Doc(
    "make_interval(integer, integer, integer, integer, integer, integer, double precision)",
    "An interval of years, months, weeks, days, hours, minutes and seconds.",
    " Of its seven arguments written, each a number literal or a NULL; any other is refused by "
    "name." + _TEXT_STATED + _RANGE_STATED,
)
_DOCS["interval_div"] = _Doc(
    "interval_div(interval, double precision)",
    "An interval divided by a number (/).",
    _SCALED_STATED,
)
_SHIFT_STATED = (
    " The {} is read as a literal in ISO form (a year BC and one past 9999 too) or a NULL; any "
    "other, and infinity, is refused by name. The answer is held as DateTime64(6, 'UTC') of its "
    "microseconds: an answer, or the step of it after the months or after the days, outside "
    "PostgreSQL's range raises 22008 (timestamp out of range), as PostgreSQL does; one past "
    f"{held_instants.HELD_LAST}, the last an Int64 from 1970 holds, raises 0A000 ({{}}() of a "
    f"timestamp past {held_instants.HELD_LAST} has no exact form on clickhouse)."
)
for _name, _what, _summary in (
    ("timestamp_pl_interval", "timestamp", "A timestamp plus an interval (+)."),
    ("timestamp_mi_interval", "timestamp", "A timestamp less an interval (-)."),
    ("interval_pl_timestamp", "timestamp", "An interval plus a timestamp (+)."),
    ("date_pl_interval", "date", "A date plus an interval, a timestamp (+)."),
    ("date_mi_interval", "date", "A date less an interval, a timestamp (-)."),
    ("interval_pl_date", "date", "An interval plus a date, a timestamp (+)."),
):
    _types = ", ".join("interval" if k == "i" else _what for k in _ROWS[_name].kinds)
    _DOCS[_name] = _Doc(f"{_name}({_types})", _summary, _SHIFT_STATED.format(_what, _name))
_CLOCK_STATED = (
    " The time is read as a literal (hours and minutes, seconds, a fraction of up to six digits, "
    "24:00:00 the last) or a NULL; any other, and a time of a table's column, is refused by name. "
    "A time answer is held as an Int64 of its microseconds of the day, exact, and shown in the "
    "select list as time_out's text."
)
_MOVED_STATED = (
    _CLOCK_STATED + " The interval's microseconds are added in int64 as PostgreSQL's C adds them, "
    "then brought into the day; its months and days are not read, as PostgreSQL does not read them."
)
_DOCS["time_pl_interval"] = _Doc(
    "time_pl_interval(time, interval)", "A time of day plus an interval (+).", _MOVED_STATED
)
_DOCS["time_mi_interval"] = _Doc(
    "time_mi_interval(time, interval)", "A time of day less an interval (-).", _MOVED_STATED
)
_DOCS["interval_pl_time"] = _Doc(
    "interval_pl_time(interval, time)", "An interval plus a time of day (+).", _MOVED_STATED
)
_DOCS["time_mi_time"] = _Doc(
    "time_mi_time(time, time)",
    "A time of day less a time of day, an interval (-).",
    " Each time is read as a literal (hours and minutes, seconds, a fraction of up to six digits, "
    "24:00:00 the last) or a NULL; any other, and a time of a table's column, is refused by name. "
    "The answer is the difference of their microseconds, no months and no days.",
)
_DOCS["overlaps_timestamp"] = _Doc(
    "overlaps(timestamp, interval, timestamp, interval)",
    "Whether two periods overlap, an end of either given as an interval from its start: "
    "overlaps(timestamp, interval, timestamp, interval), (timestamp, interval, timestamp, "
    "timestamp), (timestamp, timestamp, timestamp, interval), the same of times of day, and "
    "overlaps of four times of day (overlaps_time).",
    " Each end given as an interval is its start plus the interval, as PostgreSQL's SQL function "
    "computes it: a timestamp's as timestamp_pl_interval's row writes it (a literal in ISO form "
    "or a NULL; the answer, or a step of it, outside "
    f"{instants.STAMP_BOUND} raises 0A000), a time's as time_pl_interval's."
    + _CLOCK_STATED
    + " Then timestamp.c's comparisons, with its NULLs.",
)
_DOCS["interval"] = _Doc(
    "interval(time)",
    "The interval of a time of day: its microseconds, no months and no days.",
    _TEXT_STATED + _CLOCK_STATED,
)
_DOCS["time"] = _Doc(
    "time(interval)",
    "The time of day of an interval: its microseconds brought into the day.",
    _CLOCK_STATED + " The interval's months and days are not read, as PostgreSQL does not read "
    "them.",
)


# --- an interval's literal where no call reads it -------------------------------------------------

#: The row of a literal of interval: a string cast to interval, sqlglot's INTERVAL 'n' UNIT, or a
#: NULL cast to interval.
LITERAL = "interval literal"
_TRINO_DIALECTS = ("trino", "presto", "athena")


def _literal_fields(node: exp.Expr) -> tuple[int, int, int] | str | None:
    """The fields of a literal of interval ``node``; "null" for a NULL; the text read for a
    literal of no form read here (refused by name); None for a node that is no such literal."""
    if isinstance(node, exp.Interval):
        read = keyword_read(node)
        return read if read is not None else node.sql(dialect="postgres")
    if not isinstance(node, exp.Cast) or node.to.this != exp.DataType.Type.INTERVAL:
        return None
    inner = node.this.unnest()
    if isinstance(inner, exp.Null):
        return "null"
    text = _string(inner)
    if text is None:
        return None
    read = interval_read(text)
    return read if read is not None else text


def _standing(node: exp.Expr) -> str | None:
    """Where a value stands: "shown" in the select list (or cast to text there), "read" as an
    argument of a call (the call reads it, or refuses it, as its own), "operand" of an interval's
    operator (on ClickHouse its row's), "cell" in a VALUES list, None anywhere else (a predicate, a
    CASE, an ORDER BY)."""
    child, parent = node, node.parent
    while isinstance(parent, (exp.Paren, exp.Alias)):
        child, parent = parent, parent.parent
    if parent is None:
        return "read"  # a copy of a pattern rule's argument, which that rule reads
    if isinstance(parent, exp.Select):
        return "shown" if child.arg_key == "expressions" else None
    if isinstance(parent, exp.Cast):
        return "shown" if _said(parent) in _TEXT_TYPES else None
    if isinstance(parent, exp.Tuple) and isinstance(parent.parent, exp.Values):
        return "cell"
    if type(parent) in _OPERATORS:
        return "operand"
    if isinstance(parent, (exp.If, exp.Case)):
        return None  # a branch: CASE's answer is the select list's, and no row reads it
    if isinstance(parent, exp.Anonymous):
        return "read"
    if isinstance(parent, exp.Func) and not isinstance(parent, (exp.Binary, exp.Unary)):
        return "read"
    return None


def _reading_call(node: exp.Expr) -> str | None:
    """The name of the call a value ``node`` stands in, as the statement wrote it
    (``percentile_cont(..) WITHIN GROUP (ORDER BY v)``, ``string_agg(.. ORDER BY v)``); for a cell
    of a VALUES list, of the first call reading its column; None where no call holds it."""
    if isinstance(node.parent, exp.Tuple) and isinstance(node.parent.parent, exp.Values):
        return next(filter(None, map(_reading_call, _cell_columns(node))), None)
    parent = node.parent
    while parent is not None and not isinstance(parent, (exp.Select, exp.Values)):
        if isinstance(parent, exp.WithinGroup):
            parent = parent.this
        if isinstance(parent, exp.Anonymous):
            return parent.name.lower()
        if isinstance(parent, exp.Func) and not isinstance(parent, (exp.Binary, exp.Unary)):
            if not isinstance(parent, exp.Cast):
                return pg_call_name(parent)
        parent = parent.parent
    return None


def _refused_value(node: exp.Expr, what: str, dialect: str) -> Refused:
    """The refusal of an interval value ``node`` no row reads: by the name of the call it stands
    in, where one holds it; ``what`` it is otherwise."""
    called = _reading_call(node)
    if called is not None:
        return _refused_literal(f"{called}() of an interval", dialect)
    return _refused_literal(what, dialect)


def _cell_columns(node: exp.Expr) -> list[exp.Column]:
    """The references to the VALUES column of the cell ``node``, outside the VALUES list."""
    tuple_ = node.find_ancestor(exp.Tuple)
    values = tuple_.parent if tuple_ is not None else None
    alias = values.args.get("alias") if isinstance(values, exp.Values) else None
    select = values.find_ancestor(exp.Select) if values is not None else None
    if tuple_ is None or alias is None or select is None or not alias.columns:
        return []
    at = next(i for i, cell in enumerate(tuple_.expressions) if cell is node or node in cell.walk())
    name = alias.columns[at].name
    return [
        column
        for column in select.find_all(exp.Column)
        if column.name == name and column.find_ancestor(exp.Values) is None
    ]


def _cell_readers(node: exp.Expr) -> list[str | None]:
    """Where each reference to the VALUES column of the cell ``node`` stands."""
    readers = [
        "read" if _read_by_a_row(column) else _standing(column) for column in _cell_columns(node)
    ]
    return readers or [None]


def _refused_literal(what: str, dialect: str) -> Refused:
    return Refused(Refusal("0A000", f"{what} has no form on {dialect}"), ruling=True)


def _literal_rewrite(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """A literal of interval where no call reads it, on ClickHouse: its text (interval_out,
    IntervalStyle postgres) in the select list or a VALUES column it alone reads; refused by name
    anywhere else, or for an input form not read here. A call or an operator reads its own."""
    if dialect != _CLICKHOUSE or node.meta.get(HELD):
        return None
    if isinstance(node, exp.Cast) and _said(node) in _TEXT_TYPES:
        inner = node.this.unnest()
        if _literal_fields(inner) is None:
            return None  # a cast of any other value to text is not this row's
        node = inner  # '1 day'::interval::text: the literal's text is the cast's answer
    fields = _literal_fields(node)
    if fields is None:
        return None
    where = _standing(node)
    if where in ("read", "operand"):
        return None
    if where == "cell":
        readers = _cell_readers(node)
        if all(r == "read" for r in readers):
            return None  # the rows read the column (_values_column)
        where = "shown" if all(r == "shown" for r in readers) else None
    if isinstance(fields, str) and fields != "null":
        raise _refused_literal(f"interval input '{fields}'", dialect)
    if where is None:
        raise _refused_value(
            node, "an interval value outside an interval call or the select list", dialect
        )
    if fields == "null":
        return exp.cast(exp.null(), exp.DataType.build("Nullable(String)", dialect=_CLICKHOUSE))
    return exp.Literal.string(interval_text(*fields))


def _trino_rewrite(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """A literal of interval on Trino where no call reads it. Trino has no type named interval,
    holds months and days in two interval types, and a day and its time as one count of
    milliseconds, so an interval it answers may be written otherwise than PostgreSQL's
    ('25:00:00' is its 1 day 01:00:00). Only a timestamp plus or minus the literal is written
    (a date's answers a date on Trino, a timestamp in PostgreSQL), as Trino's INTERVAL 'n' UNIT (the answer is a timestamp, the same): a value of months
    alone, or of days and whole seconds. Anywhere else, and for any other value, the literal is
    refused by name. A NULL is a NULL of Trino's day to second; a literal a call reads is the
    call's, as before."""
    if dialect not in _TRINO_DIALECTS or not isinstance(node, exp.Cast):
        return None
    fields = _literal_fields(node)
    where = _standing(node)
    if fields is None or where == "read":
        return None
    if fields == "null":  # Trino has no type named interval: a NULL of its day to second
        return exp.cast(exp.null(), exp.DataType.build("INTERVAL DAY TO SECOND", dialect="trino"))
    if isinstance(fields, str):
        raise _refused_literal(f"interval input '{fields}'", dialect)
    months, days, micros = fields
    text = interval_text(*fields)
    if not _shifts_an_instant(node):
        raise _refused_value(
            node, f"interval '{text}' anywhere but a timestamp's plus or minus", dialect
        )
    if days == 0 and micros == 0:
        return exp.Interval(this=exp.Literal.string(str(months)), unit=exp.Var(this="MONTH"))
    if months == 0 and micros == 0:
        return exp.Interval(this=exp.Literal.string(str(days)), unit=exp.Var(this="DAY"))
    if months == 0 and micros % _SECOND_US == 0:
        seconds = days * 86400 + micros // _SECOND_US
        return exp.Interval(this=exp.Literal.string(str(seconds)), unit=exp.Var(this="SECOND"))
    raise _refused_literal(f"interval '{text}', which no one interval of Trino holds", dialect)


def _shifts_an_instant(node: exp.Expr) -> bool:
    """Whether ``node`` is the interval a timestamp is moved by: an operand of + with a timestamp,
    or the right one of - from one. Not a date's: Trino answers a date, PostgreSQL a timestamp."""
    child, parent = node, node.parent
    while isinstance(parent, exp.Paren):
        child, parent = parent, parent.parent
    if not isinstance(parent, (exp.Add, exp.Sub)):
        return False
    other = parent.expression if child is parent.this else parent.this
    if isinstance(parent, exp.Sub) and child is not parent.expression:
        return False
    return _kind(other) == "t"


_LITERAL_STATED = (
    " A literal of interval where no call reads it (`'1 day 02:03'::interval`, "
    "`interval '1 day 02:03'`) is its text (interval_out, IntervalStyle postgres) in the select "
    "list, or in a VALUES column read only there; anywhere else it is refused by name, as is an "
    "input form not read here."
)
_TRINO_LITERAL_STATED = (
    "A literal of interval where no call reads it is written only where a timestamp is moved by "
    "it (+, -), as Trino's INTERVAL 'n' UNIT: a value of months alone, or of days and "
    "whole seconds. Anywhere else, or of any other value, it is refused by name: Trino holds "
    "months and days in two interval types, and a day and its time as one count of milliseconds, "
    "which it writes otherwise than PostgreSQL."
)


def _duckdb_rewrite(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """A string cast to interval on DuckDB, wherever it stands. DuckDB's own interval input reads
    whole amounts of the common units and one clock as PostgreSQL does (interval_input.
    duckdb_reads_alike), and those are kept as written. It rounds a fraction of a microsecond
    otherwise, fails on '+3 hours' and '1 day 02:03 ago', and answers '1 day 1 day' and
    '1 quarter', which PostgreSQL refuses: any other text read here is sent as its three fields'
    text, which DuckDB reads exactly. A bare whole number (seconds) is DuckDB's own reading, which
    is PostgreSQL's; any other text not read here is refused by name: DuckDB fails on ISO 8601 and
    the SQL standard's forms, and answers what PostgreSQL refuses for a unit given twice."""
    if dialect != "duckdb" or not isinstance(node, exp.Cast):
        return None
    fields = _literal_fields(node)
    if fields is None or fields == "null":
        return None
    text = node.this.unnest().name
    if duckdb_reads_alike(text) or text == (
        canonical(*fields) if isinstance(fields, tuple) else None
    ):
        return None
    if not isinstance(fields, tuple):
        if _BARE_SECONDS.fullmatch(fields) and not rejected(fields):
            return None  # a whole number of seconds: DuckDB's own reading is PostgreSQL's
        if past_the_type(fields):
            # REQ-2236 (amended 2026-11-23): interval_in's own error for months past int32.
            raise Refused(Refusal("22008", "interval out of range"), ruling=True)
        raise _refused_literal(f"interval input '{fields}'", dialect)
    return exp.Cast(this=exp.Literal.string(canonical(*fields)), to=node.to.copy())


#: A bare whole number, an interval's seconds in PostgreSQL's input and DuckDB's alike.
_BARE_SECONDS = re.compile(r"\s*[+-]?\d+\s*", re.ASCII)

_DUCKDB_LITERAL_STATED = (
    "A string cast to interval is read as PostgreSQL's interval input reads it (IntervalStyle "
    "postgres). Whole amounts of year, month, week, day, hour, minute and second and one clock "
    "are sent as written, which DuckDB reads alike; any other text is sent as the text of its "
    "three fields, which DuckDB reads exactly. A bare whole number of seconds is DuckDB's own "
    "reading, which is PostgreSQL's. A text whose months, its years' and its own together, pass "
    "int32 ('178956971 years') raises PostgreSQL's 22008 'interval out of range'; any other text "
    "not read here (ISO 8601, the SQL standard's, infinity, a unit given twice) is refused by "
    "name: DuckDB fails on it or answers otherwise."
)


def _literal_feature() -> Feature:
    forms: dict[str, Rewrite] = {
        _CLICKHOUSE: Rewrite(_literal_rewrite, mentions=_MENTIONS),
        "duckdb": Rewrite(_duckdb_rewrite, mentions=_MENTIONS),
    }
    forms.update({d: Rewrite(_trino_rewrite, mentions=_MENTIONS) for d in _TRINO_DIALECTS})
    limitations = {
        _CLICKHOUSE: (Limitation(_HELD_STATED + _LITERAL_STATED),),
        "duckdb": (Limitation(_DUCKDB_LITERAL_STATED),),
        **{d: (Limitation(_TRINO_LITERAL_STATED),) for d in _TRINO_DIALECTS},
    }
    return Feature(
        LITERAL,
        FAMILY,
        "A literal of interval where no call reads it.",
        read=Side(rules=(Rule(None, forms),), limitations=limitations),
    )


def _isfinite_rewrite() -> Callable[[exp.Expr, str], exp.Expr | None]:
    """isfinite's rewrite: instants' row reads every isfinite by its pattern, so this row's pattern
    is read first, and a call of no interval is that row's."""
    of_intervals = _rewrite("isfinite")
    of_instants = next(
        rule.forms[_CLICKHOUSE]
        for feature in instants.FEATURES
        if feature.name == "isfinite(timestamptz)"
        for rule in feature.read.rules
    )
    assert isinstance(of_instants, Rewrite)

    def rewrite(node: exp.Expr, dialect: str) -> exp.Expr | None:
        return of_intervals(node, dialect) or of_instants.function(node, dialect)

    rewrite.__doc__ = of_intervals.__doc__
    rewrite.__qualname__ = rewrite.__name__ = of_intervals.__name__
    return rewrite


def _overlaps_rewrite() -> Callable[[exp.Expr, str], exp.Expr | None]:
    """overlaps' rewrite: instants' row reads every overlaps by its pattern, so this row's pattern
    is read first, and a call of no interval is that row's."""
    of_intervals = _rewrite("overlaps_timestamp")
    of_instants = next(
        rule.forms[_CLICKHOUSE]
        for feature in instants.FEATURES
        if feature.name == "overlaps(timestamptz)"
        for rule in feature.read.rules
    )
    assert isinstance(of_instants, Rewrite)

    def rewrite(node: exp.Expr, dialect: str) -> exp.Expr | None:
        return of_intervals(node, dialect) or of_instants.function(node, dialect)

    rewrite.__doc__ = of_intervals.__doc__
    rewrite.__qualname__ = rewrite.__name__ = of_intervals.__name__
    return rewrite


def _feature(name: str) -> Feature:
    doc = _DOCS[name]
    stated = _HELD_STATED + doc.stated
    if name == "isfinite":
        forms = {
            **{d: trino.KEPT for d in DIALECTS if d not in NATIVE},
            _CLICKHOUSE: Rewrite(_isfinite_rewrite()),
        }
        rule = Rule("isfinite($a)", forms, unlisted_keep=True)
    elif name == "overlaps_timestamp":
        forms = {
            **{d: trino.KEPT for d in DIALECTS if d not in NATIVE},
            _CLICKHOUSE: Rewrite(_overlaps_rewrite()),
        }
        rule = Rule("overlaps($a, $b, $c, $d)", forms, unlisted_keep=True)
    else:
        mentions = _MENTIONS if name != "time_mi_time" else r"\binterval\b|\btime\b"
        rule = Rule(None, {_CLICKHOUSE: Rewrite(_rewrite(name), mentions=mentions)})
    return Feature(
        doc.feature,
        FAMILY,
        doc.summary,
        read=Side(rules=(rule,), limitations={_CLICKHOUSE: (Limitation(stated),)}),
    )


#: The family's place in the grid (polyfill.GRID), which tries the rules of one function in
#: the order of their families.
ORDER = 300
#: The rows. isfinite's is read before instants' (this family's ORDER is below instants').
FEATURES: tuple[Feature, ...] = (*(_feature(name) for name in _ROWS), _literal_feature())

__all__ = ["FEATURES", "HELD", "LITERAL", "interval_read", "interval_text", "keyword_read"]
