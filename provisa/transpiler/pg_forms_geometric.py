# Copyright (c) 2026 Kenneth Stott
# Canary: b7d3e1a4-92c6-4f08-8e15-6a0c47d2f931
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL's geometric functions as forms (REQ-2167, REQ-2171), ported from geo_ops.c so a form
does the same floating-point steps in the same order and writes float8out's text.

A shape is its text on the engine (provisa.transpiler.pg_held_types). A form reads that text into
a list of doubles, computes, and writes the answer's text, so one definition serves each
:class:`Engine`. A box is read as high x, high y, low x, low y, whatever order its text gave.

A coordinate is read as float8in reads it, NaN and the infinities in any spelling, and written as
float8out writes it. Each comparison is the one geo_ops.c makes: its FP macros and plain
comparisons are C's, false of a NaN (:func:`_cmp`); float8_lt, float8_eq and the bounding boxes'
float8_min and float8_max sort a NaN above every number (:func:`_float8_lt`); pg_hypot answers
Infinity before NaN. An answer that is not finite of arguments all finite is an overflow, which
float8's arithmetic raises and a form does not check: it is refused by name. An engine with no entry
refuses by name.

Containment of one polygon in another does not recurse as lseg_inside_poly does: each edge of the
inner polygon is split where the outer polygon's boundary meets it, and the midpoint of each piece
must pass point_inside. Where the boxes pass and a coordinate is infinite it is refused by name: an
edge with an infinite end holds every point, which the recursion meets and the splits do not.

Each geo_ops.c helper a form calls more than once is written once, inside a map over its calls, so a
form's size is the sum of its helpers and not their product: line_interpt_line is :func:`_meet`,
lseg_interpt_line :func:`_cut_line`, lseg_interpt_lseg :func:`_cut`, line_closept_point :func:`_foot`,
lseg_closept_line :func:`_near_line`, lseg_closept_point :func:`_near_point`, lseg_closept_lseg
:func:`_near_seg`, box_closept_lseg :func:`_near_box_seg`. A helper that finds a point answers
``[found, x, y]``, one that measures ``[distance, x, y]``, each a list of doubles under names of its
own, so a helper may read another's answer by position. On Trino each helper is a routine the
statement defines at its head (WITH FUNCTION) and calls, a routine calling the ones it needs: Trino's
analysis of a lambda grows with how deep it is nested, and a routine's lambdas are its own.

width_bucket is here because PostgreSQL's catalog groups it here. A numeric's digits are read from
its text into the engine's widest integer, at the scale of the three values, so the bucket is exact;
numeric's division rounds at a scale of its own, so a quotient that close below a whole number is
refused by name, as is a value of more digits than that integer holds."""

# Requirements: REQ-2167, REQ-2171

from __future__ import annotations

import itertools
import re
from collections.abc import Callable
from typing import Any
from dataclasses import dataclass, replace

from sqlglot import exp
from sqlglot.dialects.trino import Trino
from sqlglot.tokens import TokenType

from provisa.core.pg_error import MARK
from provisa.transpiler import bind_style
from provisa.transpiler.pg_forms_types import REFUSED

_FUZZ = "1e-06"  # geo_decls.h's EPSILON
_NUMBER = r"[-+]?(?:[0-9]+[.]?[0-9]*|[.][0-9]+)(?:[eE][-+]?[0-9]+)?"
_NOT_FINITE = "[a-df-zA-DF-Z]"  # inf, nan: a shape's text has no other letter but e
#: A coordinate as float8in reads it: a number, NaN, or an infinity, in any case.
_COORDINATE = r"[-+]?(?:[iI][nN][fF](?:[iI][nN][iI][tT][yY])?|[nN][aA][nN]|[0-9]+[.]?[0-9]*(?:[eE][-+]?[0-9]+)?|[.][0-9]+(?:[eE][-+]?[0-9]+)?)"


@dataclass(frozen=True)
class Engine:
    """An engine's spelling of what a form needs: ``{}`` for each operand."""

    name: str
    let: str  # name, value, body
    map: str  # list, name, body
    filter: str  # list, name, body
    upto: str  # 0 .. n - 1
    size: str
    extract: str  # text: the list of its numbers' texts
    double: str
    text: str  # a value's text, '' for a NULL
    matches: str
    join: str  # list of texts, separator
    part: str  # text, one character, which: '' when there is none
    integer: str
    lpad: str
    rpad: str
    ltrim: str
    rtrim: str
    length: str
    finite: str
    infinity: str
    min_of: str
    max_of: str
    sum_of: str
    flatten: str
    concat: str  # two lists
    sort: str
    raises: str  # condition, sqlstate and message's text, answer
    fold: str  # list, the running value's name, its first value, body
    folds: str  # fold's, the running value any type: its first value's
    bigint: str
    wide: str  # a text or a number, as the engine's widest integer
    quotient: str  # two of those, the second positive: the first's whole number of the second
    type_name: str  # a value's type, in lower case
    nan: str
    is_nan: str
    coordinate: str  # a coordinate's text, as float8in reads it
    array: str = "[{}]"
    types: tuple[str, str, str, str] = ("VARCHAR", "BOOLEAN", "DOUBLE", "INTEGER")
    inline: bool = False  # a name used once is written in place: Trino plans a lambda in time
    # that grows with how deep it is nested, minutes for a form of four
    routines: bool = (
        False  # each helper a routine of the statement, called: no lambda holds another's
    )


#: Each Trino routine a form may call: its name -> its definition, and the routines it calls.
ROUTINES: dict[str, tuple[str, frozenset[str]]] = {}
_ROUTINE = "pg_geo_"
_ARRAY, _NUMBERS = "array(double)", "array(array(double))"


def _routine(
    e: Engine,
    name: str,
    params: tuple[tuple[str, str], ...],
    returns: str,
    args: tuple[str, ...],
    body: Callable[..., str],
) -> str:
    """``body`` of ``args``; where the engine has routines, a call of the routine ``name``, whose
    body is written once over its parameters. A routine its body calls is defined first."""
    if not e.routines:
        return body(e, *args)
    called = _ROUTINE + name
    if called not in ROUTINES:
        text = body(e, *(p for p, _ in params))
        assert _ALL_FINITE not in text, f"{name} checks its answer: a routine reads no argument"
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        calls = frozenset(re.findall(rf"\b{_ROUTINE}\w+", text)) - {called}
        spec = ", ".join(f"{p} {t}" for p, t in params)
        ROUTINES[called] = (f"FUNCTION {called}({spec}) RETURNS {returns} RETURN {text}", calls)
    return f"{called}({', '.join(args)})"


def _hoisted(name: str, params: tuple[str, ...], returns: str) -> Callable[[Callable], Callable]:
    """A helper written as the routine ``name`` where the engine has routines, its parameters of
    the types ``params``, named g1, g2, ...: no name a form binds."""
    named = tuple((f"g{i}", t) for i, t in enumerate(params, 1))

    def wrap(body: Callable[..., str]) -> Callable[..., str]:
        def called(e: Engine, *args: str) -> str:
            return _routine(e, name, named, returns, args, body)

        called.__doc__ = body.__doc__
        return called

    return wrap


_INLINE = "inline"  # the let of _float_text where the engine inlines: every use written in place


def _let(e: Engine, name: str, value: str, body: str) -> str:
    """``body`` with ``name`` bound to ``value``. Where ``e`` inlines, a name its body reads once, or
    every name of _float_text, is written in place, unless the value raises (a let raises whether or
    not the body reads it) or the body binds the name again."""
    if e.inline or e.let == _INLINE:
        used = re.compile(rf"\b{name}\b")
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        uses = len(used.findall(body))
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        rebound = re.search(rf"\b{name}\s*->|\b{name}\b[^()]*\)\s*->", body)
        once = uses == 1 or (e.let == _INLINE and uses > 0)
        if once and not rebound and "fail(" not in value.lower():
            # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
            return used.sub(lambda _: f"({value})", body)
    return (TRINO.let if e.let == _INLINE else e.let).format(name, value, body)


# REQ-913: template a geometric form authored of this module's constants, parsed once by its row
DUCKDB = Engine(
    name="duckdb",
    let="list_transform([{1}], LAMBDA {0} : {2})[1]",
    map="list_transform({0}, LAMBDA {1} : {2})",
    filter="list_filter({0}, LAMBDA {1} : {2})",
    upto="range(CAST({} AS BIGINT))",
    size="len({})",
    extract="regexp_extract_all({}, '" + _COORDINATE + "')",
    double="CAST({} AS DOUBLE)",
    text="CAST({} AS VARCHAR)",
    matches="regexp_matches({}, '{}')",
    join="array_to_string({}, {})",
    part="split_part({}, '{}', {})",
    integer="CAST(replace(coalesce(nullif({}, ''), '0'), '+', '') AS BIGINT)",
    lpad="lpad({}, CAST({} AS INTEGER), '0')",
    rpad="rpad({}, CAST({} AS INTEGER), '0')",
    ltrim="ltrim({}, '0')",
    rtrim="rtrim({}, '0')",
    length="length({})",
    finite="isfinite({})",
    infinity="CAST('Infinity' AS DOUBLE)",
    min_of="list_min({})",
    max_of="list_max({})",
    sum_of="list_sum({})",
    flatten="flatten({})",
    concat="list_concat({}, {})",
    sort="list_sort({})",
    raises=f"CASE WHEN {{0}} THEN error('{MARK} {{1}}') ELSE {{2}} END",
    fold="list_reduce(list_prepend(CAST({2} AS BIGINT), {0}), LAMBDA {1}, _item : {3})",
    folds="list_reduce({0}, LAMBDA {1}, _item : {3}, {2})",
    bigint="CAST({} AS BIGINT)",
    wide="CAST({} AS HUGEINT)",
    quotient="({} // {})",
    type_name="lower(typeof({}))",
    nan="CAST('NaN' AS DOUBLE)",
    is_nan="isnan({})",
    coordinate="CAST({} AS DOUBLE)",
)
# REQ-913: template a geometric form authored of this module's constants, parsed once by its row
TRINO = Engine(
    name="trino",
    let="transform(ARRAY[{1}], {0} -> {2})[1]",
    map="transform({0}, {1} -> {2})",
    filter="filter({0}, {1} -> {2})",
    upto="sequence(0, {} - 1)",
    size="cardinality({})",
    extract="regexp_extract_all({}, '" + _COORDINATE + "')",
    double="CAST({} AS DOUBLE)",
    text="CAST({} AS VARCHAR)",
    matches="regexp_like({}, '{}')",
    join="array_join({}, {})",
    part="coalesce(split_part({}, '{}', {}), '')",
    integer="CAST(replace(coalesce(nullif({}, ''), '0'), '+', '') AS BIGINT)",
    lpad="lpad({}, CAST({} AS BIGINT), '0')",
    rpad="rpad({}, CAST({} AS BIGINT), '0')",
    ltrim="ltrim({}, '0')",
    rtrim="rtrim({}, '0')",
    length="length({})",
    finite="is_finite({})",
    infinity="infinity()",
    min_of="array_min({})",
    max_of="array_max({})",
    sum_of="reduce({}, DOUBLE '0', (_s, _x) -> _s + _x, _s -> _s)",
    flatten="flatten({})",
    concat="concat({}, {})",
    sort="array_sort({})",
    raises=f"CASE WHEN {{0}} THEN fail('{MARK} {{1}}') ELSE {{2}} END",
    fold="reduce({0}, CAST({2} AS BIGINT), ({1}, _item) -> {3}, _s -> _s)",
    folds="reduce({0}, {2}, ({1}, _item) -> {3}, _s -> _s)",
    bigint="CAST({} AS BIGINT)",
    wide="CAST({} AS DECIMAL(38, 0))",
    quotient="(({0} - {0} % {1}) / {1})",
    type_name="lower(typeof({}))",
    nan="nan()",
    is_nan="is_nan({})",
    # Java's parser reads NaN and Infinity in that case only; float8in reads inf and nan too.
    coordinate=(
        "CAST(CASE WHEN lower({0}) LIKE '%nan' THEN 'NaN' WHEN lower({0}) LIKE '-inf%' "
        "THEN '-Infinity' WHEN lower({0}) LIKE '%inf%' THEN 'Infinity' ELSE {0} END AS DOUBLE)"
    ),
    array="ARRAY[{}]",
    inline=True,
    routines=True,
)
CLICKHOUSE = Engine(
    name="clickhouse",
    let="arrayMap({0} -> {2}, [{1}])[1]",
    map="arrayMap({1} -> {2}, {0})",
    filter="arrayFilter({1} -> {2}, {0})",
    upto="arrayMap(_n -> toInt64(_n), range(toUInt64({})))",
    size="toInt64(length({}))",
    extract="extractAll({}, '" + _COORDINATE + "')",
    double="toFloat64({})",
    text="ifNull(toString({}), '')",
    matches="match({}, '{}')",
    join="arrayStringConcat({}, {})",
    part="splitByChar('{1}', {0})[{2}]",
    integer="toInt64OrZero(replace({}, '+', ''))",
    lpad="leftPad({}, toUInt64({}), '0')",
    rpad="rightPad({}, toUInt64({}), '0')",
    ltrim="trimLeft({}, '0')",
    rtrim="trimRight({}, '0')",
    length="toInt64(length({}))",
    finite="isFinite({})",
    infinity="toFloat64('inf')",
    min_of="arrayMin({})",
    max_of="arrayMax({})",
    sum_of="arraySum({})",
    flatten="arrayFlatten({})",
    concat="arrayConcat({}, {})",
    sort="arraySort({})",
    # throwIf inside a lambda runs on every row: it is the condition that decides. A tuple carries
    # the answer once: an `if` of two copies doubles a form at each check, and the analyzer's time.
    raises="tupleElement((throwIf(ifNull({0}, 0), '" + MARK + " {1}'), {2}), 2)",
    fold="arrayFold(({1}, _item) -> toInt64({3}), {0}, toInt64({2}))",
    folds="arrayFold(({1}, _item) -> {3}, {0}, {2})",
    bigint="toInt64({})",
    wide="toInt256OrZero(toString({}))",
    quotient="intDiv({}, {})",
    type_name="lower(toTypeName({}))",
    nan="toFloat64('nan')",
    is_nan="isNaN({})",
    coordinate="toFloat64({})",
    types=("Nullable(String)", "Nullable(Bool)", "Nullable(Float64)", "Nullable(Int32)"),
)
ENGINES = (DUCKDB, TRINO, CLICKHOUSE)


@_hoisted("float_text", ("DOUBLE",), "VARCHAR")
def _float_text(e: Engine, value: str) -> str:
    """float8out: the engine's shortest digits, written with PostgreSQL's exponent rule. Where the
    engine inlines, each of its names is written in place: the text is longer, but no lambda."""
    if e.inline:
        e = replace(e, let=_INLINE)
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    body = (
        "CASE WHEN _d = '' THEN '0' "
        f"WHEN _p - 1 < -4 OR _p - 1 >= 15 THEN substr(_d, 1, 1) || "
        f"CASE WHEN {e.length.format('_d')} > 1 THEN '.' || substr(_d, 2) ELSE '' END || 'e' || "
        "CASE WHEN _p - 1 < 0 THEN '-' ELSE '+' END || "
        # At least two digits: an lpad to 2 would cut 308 to 30.
        f"CASE WHEN abs(_p - 1) < 10 THEN '0' ELSE '' END || {e.text.format('abs(_p - 1)')} "
        f"WHEN _p <= 0 THEN '0.' || {e.lpad.format(chr(39) * 2, '-_p')} || _d "
        f"WHEN {e.length.format('_d')} <= _p THEN {e.rpad.format('_d', '_p')} "
        "ELSE substr(_d, 1, _p) || '.' || substr(_d, _p + 1) END"
    )
    whole, fraction = e.part.format("_m", ".", 1), e.part.format("_m", ".", 2)
    digits = e.ltrim.format(f"{whole} || {fraction}")
    place = (
        f"{e.length.format(whole)} + {e.integer.format(e.part.format('_u', 'e', 2))} "
        f"- ({e.length.format(whole)} + {e.length.format(fraction)} - {e.length.format('_l')})"
    )
    named = _let(e, "_d", e.rtrim.format("_l"), _let(e, "_p", place, body))
    unsigned = _let(
        e,
        "_u",
        "CASE WHEN substr(_t, 1, 1) = '-' THEN substr(_t, 2) ELSE _t END",
        _let(e, "_m", e.part.format("_u", "e", 1), _let(e, "_l", digits, named)),
    )
    # The first character, so -0 keeps its sign; an exponent's sign is not it.
    sign = "CASE WHEN substr(_t, 1, 1) = '-' THEN '-' ELSE '' END"
    # float8out's NaN and infinities; an engine writes nan (DuckDB -nan), inf or infinity.
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    written = (
        "CASE WHEN _t IN ('nan', '-nan') THEN 'NaN' WHEN _t IN ('inf', 'infinity') THEN 'Infinity' "
        f"WHEN _t IN ('-inf', '-infinity') THEN '-Infinity' ELSE {sign} || {unsigned} END"
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return _let(e, "_t", f"lower({e.text.format(value)})", written)


def _list(e: Engine, *items: str) -> str:
    return e.array.format(", ".join(items))


def _cmp(e: Engine, a: str, op: str, b: str) -> str:
    """C's comparison of two doubles, false of a NaN: DuckDB's NaN equals itself and sorts above
    every number, so its comparison is told the NaN the other engines' comparisons already see."""
    if e is not DUCKDB:
        return f"({a} {op} {b})"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"({a} {op} {b} AND NOT {e.is_nan.format(b if op in ('<', '<=') else a)})"


def _float8_lt(e: Engine, a: str, b: str) -> str:
    """float8_lt: a NaN sorts above every number, as DuckDB's < has it."""
    if e is DUCKDB:
        return f"({a} < {b})"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"(NOT {e.is_nan.format(a)} AND ({e.is_nan.format(b)} OR {a} < {b}))"


def _float8_gt(e: Engine, a: str, b: str) -> str:
    """float8_gt: a NaN sorts above every number, as DuckDB's > has it."""
    if e is DUCKDB:
        return f"({a} > {b})"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"(NOT {e.is_nan.format(b)} AND ({e.is_nan.format(a)} OR {a} > {b}))"


def _fp_eq(e: Engine, a: str, b: str) -> str:
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"({_cmp(e, a, '=', b)} OR abs({a} - {b}) <= {_FUZZ})"


def _fp_lt(e: Engine, a: str, b: str) -> str:
    return _cmp(e, f"{a} + {_FUZZ}", "<", b)


def _fp_le(e: Engine, a: str, b: str) -> str:
    return _cmp(e, a, "<=", f"{b} + {_FUZZ}")


def _fp_gt(e: Engine, a: str, b: str) -> str:
    return _cmp(e, a, ">", f"{b} + {_FUZZ}")


def _fp_ge(e: Engine, a: str, b: str) -> str:
    return _cmp(e, f"{a} + {_FUZZ}", ">=", b)


_FUZZY = {"eq": _fp_eq, "lt": _fp_lt, "le": _fp_le, "gt": _fp_gt, "ge": _fp_ge}


@_hoisted("hypot", ("DOUBLE", "DOUBLE"), "DOUBLE")
def _hypot(e: Engine, dx: str, dy: str) -> str:
    """pg_hypot: infinite if either is, else NaN if either is. On ClickHouse the two are bound
    once; DuckDB's binding of a lambda grows with how deep it is nested, so there they are
    written in place, as a routine's parameters are on Trino."""
    if e is CLICKHOUSE:
        return _let(e, "_hv", _list(e, dx, dy), _hypot_of(e, "_hv[1]", "_hv[2]"))
    return _hypot_of(e, dx, dy)


def _hypot_of(e: Engine, dx: str, dy: str) -> str:
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    larger, smaller = f"greatest(abs({dx}), abs({dy}))", f"least(abs({dx}), abs({dy}))"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    nan = f"{e.is_nan.format(dx)} OR {e.is_nan.format(dy)}"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN abs({dx}) = {e.infinity} OR abs({dy}) = {e.infinity} THEN {e.infinity} "
        f"WHEN {nan} THEN {e.nan} WHEN {smaller} = 0 THEN {larger} ELSE {larger} * "
        f"sqrt(1.0 + ({smaller} / {larger}) * ({smaller} / {larger})) END"
    )


def _dist(e: Engine, a: tuple[str, str], b: tuple[str, str]) -> str:
    return _hypot(e, f"{a[0]} - {b[0]}", f"{a[1]} - {b[1]}")


def _xy(name: str, at: int = 1) -> tuple[str, str]:
    return f"{name}[{at}]", f"{name}[{at + 1}]"


@_hoisted("bounds", (_ARRAY,), _ARRAY)
def _bounds(e: Engine, name: str) -> str:
    """The box of a list of points, make_bound_box's: high x, high y, low x, low y."""
    pairs = e.upto.format(_half(e, e.size.format(name)))
    xs = e.map.format(pairs, "_i", f"{name}[2 * _i + 1]")
    ys = e.map.format(pairs, "_i", f"{name}[2 * _i + 2]")
    return _list(
        e,
        _float8_max_of(e, xs),
        _float8_max_of(e, ys),
        _float8_min_of(e, xs),
        _float8_min_of(e, ys),
    )


def _float8_max_of(e: Engine, values: str) -> str:
    """A fold of float8_max: NaN if any is, as DuckDB's list_max has it."""
    if e is DUCKDB:
        return e.max_of.format(values)
    nans = e.filter.format("_fm", "_x", e.is_nan.format("_x"))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return _let(
        e,
        "_fm",
        values,
        f"CASE WHEN {e.size.format(nans)} > 0 THEN {e.nan} ELSE {e.max_of.format('_fm')} END",
    )


def _float8_min_of(e: Engine, values: str) -> str:
    """A fold of float8_min: a NaN is passed over unless every one is, as DuckDB's list_min has it."""
    if e is DUCKDB:
        return e.min_of.format(values)
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    numbers = e.filter.format(values, "_x", f"NOT {e.is_nan.format('_x')}")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return _let(
        e,
        "_fn",
        numbers,
        f"CASE WHEN {e.size.format('_fn')} = 0 THEN {e.nan} ELSE {e.min_of.format('_fn')} END",
    )


def _float8_max(e: Engine, a: str, b: str) -> str:
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"CASE WHEN {_float8_gt(e, a, b)} THEN {a} ELSE {b} END"


def _float8_min(e: Engine, a: str, b: str) -> str:
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"CASE WHEN {_float8_lt(e, a, b)} THEN {a} ELSE {b} END"


def _half(e: Engine, count: str) -> str:
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return {"duckdb": f"({count} // 2)", "trino": f"({count} / 2)"}.get(
        e.name, f"intDiv({count}, 2)"
    )


def _read(e: Engine, param: str, kind: str) -> str:
    numbers = e.extract.format(e.text.format(param))
    doubles = e.map.format(numbers, "_n", e.coordinate.format("_n"))
    if kind == "line":
        return _line_read(e, doubles)
    if kind != "box":
        return doubles
    # box_in: the corners swap where the first's is float8_lt the second's.
    return _let(e, "_q", doubles, _box_of(e, ("_q[1]", "_q[2]"), ("_q[3]", "_q[4]"), swap=True))


def _is_open(e: Engine, param: str) -> str:
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"substr(ltrim({e.text.format(param)}), 1, 1) = '['"


#: Where a form's arguments are all finite: :func:`_form` writes it in place of this name.
_ALL_FINITE = "_all_finite_"


def _checked(e: Engine, values: str, answer: str, function: str) -> str:
    """``answer`` of ``_r``, the doubles ``values``. One not finite of arguments all finite is an
    overflow, which float8's arithmetic raises and a form does not check: it is refused by name."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    finite = e.filter.format("_r", "_x", f"NOT {e.finite.format('_x')}")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    bad = f"{_ALL_FINITE} AND {e.size.format(finite)} > 0"
    return _let(e, "_r", values, e.raises.format(bad, f"0A000: {function} {REFUSED}", answer))


def _points(e: Engine, name: str) -> str:
    """The points of a list of doubles as ``(x,y)`` texts."""
    pairs = e.upto.format(_half(e, e.size.format(name)))
    x, y = _float_text(e, f"{name}[2 * _i + 1]"), _float_text(e, f"{name}[2 * _i + 2]")
    return e.map.format(pairs, "_i", f"'(' || {x} || ',' || {y} || ')'")


def _shape(e: Engine, values: str, before: str, after: str, function: str) -> str:
    joined = e.join.format(_points(e, "_r"), "','")
    return _checked(e, values, f"'{before}' || {joined} || '{after}'", function)


def _double(e: Engine, value: str, function: str) -> str:
    return _checked(e, _list(e, value), "_r[1]", function)


def _division(e: Engine, divisor: str, answer: str) -> str:
    return e.raises.format(f"{divisor} = 0", "22012: division by zero", answer)


def _box_of(e: Engine, a: tuple[str, str], b: tuple[str, str], swap: bool = False) -> str:
    """box_construct: the corners of two points, ``a`` a coordinate's high only where it is
    float8_gt (on a tie, as of 0 and -0, ``b``'s is). ``swap``: box_in's, ``a`` a coordinate's high
    unless it is float8_lt."""

    def above(x: str, y: str) -> str:
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return f"NOT {_float8_lt(e, x, y)}" if swap else _float8_gt(e, x, y)

    def high(x: str, y: str) -> str:
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return f"CASE WHEN {above(x, y)} THEN {x} ELSE {y} END"

    def low(x: str, y: str) -> str:
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return f"CASE WHEN {above(x, y)} THEN {y} ELSE {x} END"

    return _list(e, high(a[0], b[0]), high(a[1], b[1]), low(a[0], b[0]), low(a[1], b[1]))


def _center(a: str) -> tuple[str, str]:
    return f"({a}[1] + {a}[3]) / 2.0", f"({a}[2] + {a}[4]) / 2.0"


def _mul(p: tuple[str, str], q: tuple[str, str]) -> tuple[str, str]:
    return f"{p[0]} * {q[0]} - {p[1]} * {q[1]}", f"{p[0]} * {q[1]} + {p[1]} * {q[0]}"


def _div(p: tuple[str, str], q: tuple[str, str]) -> tuple[str, str]:
    div = f"({q[0]} * {q[0]} + {q[1]} * {q[1]})"
    return (
        f"({p[0]} * {q[0]} + {p[1]} * {q[1]}) / {div}",
        f"({p[1]} * {q[0]} - {p[0]} * {q[1]}) / {div}",
    )


_ADD = lambda p, q: (f"{p[0]} + {q[0]}", f"{p[1]} + {q[1]}")  # noqa: E731
_SUB = lambda p, q: (f"{p[0]} - {q[0]}", f"{p[1]} - {q[1]}")  # noqa: E731
_MOVES: dict[str, tuple[Callable, bool]] = {
    "add": (_ADD, False),
    "sub": (_SUB, False),
    "mul": (_mul, False),
    "div": (_div, True),
}
_POINT = ("", "")
_BOX = ("", "")
_CLOSED = ("(", ")")
_LSEG = ("[", "]")


@dataclass(frozen=True)
class Row:
    """One overload: its row's name, its PostgreSQL function, its parameters' kinds, what it
    answers (a type of :attr:`Engine.types`, 0 text, 1 boolean, 2 double, 3 integer)."""

    name: str
    params: str
    answers: int
    body: Callable[[Engine, str], str]


def _sum_by(e: Engine, name: str, value: str) -> str:
    return e.sum_of.format(e.map.format(e.upto.format(_half(e, e.size.format(name))), "_i", value))


def _poly_center(e: Engine, name: str) -> tuple[str, str]:
    n = _half(e, e.size.format(name))
    return (
        f"{_sum_by(e, name, f'{name}[2 * _i + 1]')} / {n}",
        f"{_sum_by(e, name, f'{name}[2 * _i + 2]')} / {n}",
    )


def _circle_text(e: Engine, values: str, f: str) -> str:
    x, y, r = (_float_text(e, f"_r[{i}]") for i in (1, 2, 3))
    return _checked(e, values, f"'<(' || {x} || ',' || {y} || '),' || {r} || '>'", f)


def _line_text(e: Engine, values: str, f: str) -> str:
    a, b, c = (_float_text(e, f"_r[{i}]") for i in (1, 2, 3))
    return _checked(e, values, f"'{{' || {a} || ',' || {b} || ',' || {c} || '}}'", f)


def _line_through(e: Engine, f: str) -> str:
    """line_construct_pp of the points ``_a`` and ``_b``: line_construct at point_sl."""
    p, q = _xy("_a"), _xy("_b")
    return e.raises.format(
        _same_point(e, p, q),
        "22023: invalid line specification: must be two distinct points",
        _line_text(e, _line_of(e, p[0], p[1], _point_sl(e, p, q)), f),
    )


def _slope(e: Engine, a: tuple[str, str], b: tuple[str, str], f: str) -> str:
    """point_sl: a vertical line's slope is infinite, and so is that of a point and itself."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    finite = (
        f"CASE WHEN {_fp_eq(e, a[1], b[1])} THEN 0.0 ELSE ({a[1]} - {b[1]}) / ({a[0]} - {b[0]}) END"
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"CASE WHEN {_fp_eq(e, a[0], b[0])} THEN {e.infinity} ELSE {_double(e, finite, f)} END"


def _box_contains(e: Engine, outer: str, inner: str) -> str:
    """box_contain_box, each a list of high x, high y, low x, low y."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"{_fp_ge(e, f'{outer}[1]', f'{inner}[1]')} AND {_fp_le(e, f'{outer}[3]', f'{inner}[3]')} "
        f"AND {_fp_ge(e, f'{outer}[2]', f'{inner}[2]')} AND {_fp_le(e, f'{outer}[4]', f'{inner}[4]')}"
    )


_ON_POLYGON = "99"  # lseg_crossing's POINT_ON_POLYGON


@_hoisted("crossing", (_ARRAY,), "INTEGER")
def _crossing(e: Engine, c: str) -> str:
    """lseg_crossing of ``c``: x, y, previous x, previous y."""
    x, y, prev_x, prev_y = (f"{c}[{i}]" for i in (1, 2, 3, 4))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    zero = lambda a: f"abs({a}) <= {_FUZZ}"  # noqa: E731
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    on_x_axis = (
        f"CASE WHEN {zero(x)} THEN {_ON_POLYGON} "
        f"WHEN {_fp_gt(e, x, '0.0')} THEN "
        f"CASE WHEN {zero(prev_y)} THEN "
        f"CASE WHEN {_fp_gt(e, prev_x, '0.0')} THEN 0 ELSE {_ON_POLYGON} END "
        f"WHEN {_fp_lt(e, prev_y, '0.0')} THEN 1 ELSE -1 END "
        f"WHEN {zero(prev_y)} THEN CASE WHEN {_fp_lt(e, prev_x, '0.0')} THEN 0 ELSE {_ON_POLYGON} END "
        "ELSE 0 END"
    )
    z = f"({x} - {prev_x}) * {y} - ({y} - {prev_y}) * {x}"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    by_z = _let(
        e,
        "_z",
        z,
        f"CASE WHEN {zero('_z')} THEN {_ON_POLYGON} "
        f"WHEN (_g < 0 AND {_fp_lt(e, '_z', '0.0')}) OR (_g > 0 AND {_fp_gt(e, '_z', '0.0')}) THEN 0 "
        "ELSE 2 * _g END",
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    off_x_axis = _let(
        e,
        "_g",
        f"CASE WHEN {_fp_gt(e, y, '0.0')} THEN 1 ELSE -1 END",
        f"CASE WHEN {zero(prev_y)} THEN CASE WHEN {_fp_lt(e, prev_x, '0.0')} THEN 0 ELSE _g END "
        f"WHEN (_g < 0 AND {_fp_lt(e, prev_y, '0.0')}) OR (_g > 0 AND {_fp_gt(e, prev_y, '0.0')}) THEN 0 "
        f"WHEN {_fp_ge(e, x, '0.0')} AND {_fp_gt(e, prev_x, '0.0')} THEN 2 * _g "
        f"WHEN {_fp_lt(e, x, '0.0')} AND {_fp_le(e, prev_x, '0.0')} THEN 0 "
        f"ELSE {by_z} END",
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"CASE WHEN {zero(y)} THEN {on_x_axis} ELSE {off_x_axis} END"


def _vertex(name: str, at: str) -> tuple[str, str]:
    return f"{name}[2 * ({at}) + 1]", f"{name}[2 * ({at}) + 2]"


def _before(e: Engine, name: str, at: str) -> str:
    """The vertex before ``at``, the last one before the first."""
    count = _half(e, e.size.format(name))
    return f"({at} + {count} - 1) % {count}"


@_hoisted("inside", (_ARRAY, "DOUBLE", "DOUBLE"), "BOOLEAN")
def _inside(e: Engine, poly: str, x: str, y: str) -> str:
    """point_inside, not zero: on the boundary is inside."""
    near = _list(
        e,
        f"{_vertex(poly, '_v')[0]} - {x}",
        f"{_vertex(poly, '_v')[1]} - {y}",
        f"{_vertex(poly, _before(e, poly, '_v'))[0]} - {x}",
        f"{_vertex(poly, _before(e, poly, '_v'))[1]} - {y}",
    )
    crossings = e.map.format(
        e.upto.format(_half(e, e.size.format(poly))),
        "_v",
        _let(e, "_c", near, _crossing(e, "_c")),
    )
    on_it = e.filter.format("_k", "_o", f"_o = {_ON_POLYGON}")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return _let(e, "_k", crossings, f"({e.size.format(on_it)} > 0 OR {e.sum_of.format('_k')} <> 0)")


# lseg_inside_poly's recursion as a work list: a frame is a call, [a.x, a.y, b.x, b.y, start]; a
# call's own check fails as the frame [0, 0, 0, 0, -1], which is kept to the end.
_FAILED = "-1e0"


def _touched(a_s0: str, a_s1: str) -> str:
    """touched_lseg_inside_poly of the segment ``_f`` from one end, a, and the edge ``_s``, of
    the flags ``_g`` (``a_s0``, ``a_s1``: whether a is either end of the edge): which end of the edge
    the call it makes runs to (1: s.p[0], 2: s.p[1]), 0 where it makes none."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {a_s0} = 1 THEN CASE WHEN _g[4] = 1 THEN 2 ELSE 0 END "
        f"WHEN {a_s1} = 1 THEN CASE WHEN _g[3] = 1 THEN 1 ELSE 0 END "
        "WHEN _g[3] = 1 THEN 1 WHEN _g[4] = 1 THEN 2 ELSE 0 END"
    )


def _edge_end(which: str, axis: int) -> str:
    """The end of the edge ``_s`` a touched call runs to (1: s.p[0], 2: s.p[1])."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"CASE WHEN {which} = 1 THEN _s[{axis}] ELSE _s[{axis + 2}] END"


def _scanned(e: Engine, poly: str, f: str) -> str:
    """lseg_inside_poly's loop of the frame ``f`` over the edges of ``poly`` from its start: for
    each edge i, [i, t inside the edge, the first call's flag and segment, the second's]."""
    n = _half(e, e.size.format(poly))
    edge = _list(
        e,
        *_vertex(poly, _before(e, poly, "_i")),
        *_vertex(poly, "_i"),
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    yes = lambda c: f"CASE WHEN {c} THEN {_ONE} ELSE {_NIL} END"  # noqa: E731
    a, b, s0, s1 = _xy(f), _xy(f, 3), _xy("_s"), _xy("_s", 3)
    # lseg_contain_point of each of the four, of the six distances _d: a to each end of the edge,
    # b to each, the edge's, the segment's. A sum of two doubles is the same in either order.
    distances = _list(
        e, _dist(e, a, s0), _dist(e, a, s1), _dist(e, b, s0), _dist(e, b, s1),
        _dist(e, s0, s1), _dist(e, a, b),
    )  # fmt: skip
    on = lambda one, other, whole: _fp_eq(e, f"(_d[{one}] + _d[{other}])", f"_d[{whole}]")  # noqa: E731
    # _g: a on the edge, b on it, its ends on the segment, a each end, b each end; the X-cross.
    met = e.concat.format(
        _list(
            e,
            yes(on(1, 2, 5)),
            yes(on(3, 4, 5)),
            yes(on(1, 3, 6)),
            yes(on(2, 4, 6)),
            yes(_same_point(e, a, s0)),
            yes(_same_point(e, a, s1)),
            yes(_same_point(e, b, s0)),
            yes(_same_point(e, b, s1)),
        ),
        _cut(e, f, "_s"),
    )
    a_on, b_on, crossed = "_g[1] = 1", "_g[2] = 1", "_g[9] = 1"
    from_a, from_b = f"({_touched('_g[5]', '_g[6]')})", f"({_touched('_g[7]', '_g[8]')})"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    which = f"CASE WHEN {a_on} THEN {from_a} ELSE {from_b} END"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    first = f"CASE WHEN {a_on} OR {b_on} THEN {which} > 0 ELSE {crossed} END"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    first_to = (
        f"CASE WHEN {a_on} OR {b_on} THEN {_edge_end(which, 1)} ELSE _g[10] END",
        f"CASE WHEN {a_on} OR {b_on} THEN {_edge_end(which, 2)} ELSE _g[11] END",
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    first_from = (
        f"CASE WHEN {a_on} THEN {f}[3] ELSE {f}[1] END",
        f"CASE WHEN {a_on} THEN {f}[4] ELSE {f}[2] END",
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    second = f"NOT {a_on} AND NOT {b_on} AND {crossed}"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    item = _list(
        e,
        e.double.format("_i"),
        yes(f"{a_on} AND {b_on}"),
        yes(first),
        *first_from,
        *first_to,
        yes(second),
        f"{f}[3]",
        f"{f}[4]",
        "_g[10]",
        "_g[11]",
    )
    starts = e.filter.format(e.upto.format(n), "_i", f"_i >= {f}[5]")
    scan = _let(e, "_d", distances, _let(e, "_g", met, item))
    return e.map.format(starts, "_i", _let(e, "_s", edge, scan))


@_hoisted("seg_inside", (_ARRAY, _ARRAY), _NUMBERS)
def _seg_inside(e: Engine, poly: str, f: str) -> str:
    """The calls lseg_inside_poly of the frame ``f`` makes, as frames; the frame failed where its own
    check fails. A call returns true at the first edge holding its whole segment, so it makes only
    the calls of the edges before; where it made no X-cross, the segment's middle is inside."""
    n = e.double.format(_half(e, e.size.format(poly)))
    stop = e.min_of.format(
        e.concat.format(
            _list(e, n), e.map.format(e.filter.format("_k", "_y", "_y[2] = 1"), "_y", "_y[1]")
        )
    )
    before = e.filter.format("_k", "_y", "_y[1] < _z")
    crossed = f"{e.size.format(e.filter.format(before, '_y', '_y[8] = 1'))} > 0"
    calls = e.concat.format(
        e.map.format(
            e.filter.format(before, "_y", "_y[3] = 1"),
            "_y",
            _list(e, "_y[4]", "_y[5]", "_y[6]", "_y[7]", "_y[1] + 1"),
        ),
        e.map.format(
            e.filter.format(before, "_y", "_y[8] = 1"),
            "_y",
            _list(e, "_y[9]", "_y[10]", "_y[11]", "_y[12]", "_y[1] + 1"),
        ),
    )
    mid = (f"({f}[1] + {f}[3])", f"({f}[2] + {f}[4])")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    checked = f"_z >= {n} AND NOT ({crossed})"
    # float8_pl of the ends' coordinates: an overflow of two finite ones raises, as it does there.
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    overflow = " OR ".join(
        f"(NOT {e.finite.format(s)} AND {e.finite.format(f'{f}[{i}]')} "
        f"AND {e.finite.format(f'{f}[{i + 2}]')})"
        for s, i in zip(mid, (1, 2))
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    inside = e.raises.format(
        f"{checked} AND ({overflow})",
        "22003: value out of range: overflow",
        _inside(e, poly, f"{mid[0]} / 2.0", f"{mid[1]} / 2.0"),
    )
    failed = _list(e, _list(e, _NIL, _NIL, _NIL, _NIL, _FAILED))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    answer = f"CASE WHEN NOT ({checked}) OR {inside} THEN {calls} ELSE {failed} END"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {f}[5] < 0 THEN {_list(e, f)} ELSE "
        + _let(e, "_k", _scanned(e, poly, f), _let(e, "_z", stop, answer))
        + " END"
    )


@_hoisted("contains", (_ARRAY, _ARRAY), "BOOLEAN")
def _contains(e: Engine, outer: str, inner: str) -> str:
    """poly_contain_poly: the bounding boxes, then lseg_inside_poly of each edge of ``inner``, its
    recursion a list of the calls to make, each round the calls the last made. A call starts past
    the edge of the call that made it, so after one round to an edge of ``outer`` and one more,
    only the failed are left."""
    edges = e.upto.format(_half(e, e.size.format(inner)))
    first = e.map.format(
        edges,
        "_t",
        _list(e, *_vertex(inner, _before(e, inner, "_t")), *_vertex(inner, "_t"), _NIL),
    )
    rounds = e.upto.format(f"{_half(e, e.size.format(outer))} + 1")
    calls = e.map.format("_w", "_f", _seg_inside(e, outer, "_f"))
    # One level: ClickHouse's arrayFlatten flattens to the doubles.
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    step = (
        f"arrayReduce('groupArrayArray', {calls})" if e is CLICKHOUSE else e.flatten.format(calls)
    )
    left = e.folds.format(rounds, "_w", first, step)
    boxes = _let(
        e,
        "_h",
        _bounds(e, outer),
        _let(e, "_l", _bounds(e, inner), _box_contains(e, "_h", "_l")),
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"({boxes} AND {e.size.format(left)} = 0)"


_ONE, _NIL, _MINUS = "1e0", "0e0", "-1e0"


def _fp_zero(a: str) -> str:
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"(abs({a}) <= {_FUZZ})"


def _not_found(e: Engine) -> str:
    return _list(e, _NIL, _NIL, _NIL)


def _at(e: Engine, values: str, index: int) -> str:
    """An element of a list that is not a name: no binding, for a form's depth is sqlglot's stack."""
    return f"({values})[{index}]"


def _any(e: Engine, flags: str) -> str:
    """Whether a helper answered ``found`` for any of a list of its calls."""
    return f"({e.size.format(e.filter.format(flags, '_o', '_o = 1'))} > 0)"


def _sign_free(name: str) -> str:
    """``if (x == 0.0) x = 0.0``: -0 is not written."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"CASE WHEN {name} = 0 THEN {_NIL} ELSE {name} END"


@_hoisted("line_of", ("DOUBLE", "DOUBLE", "DOUBLE"), _ARRAY)
def _line_of(e: Engine, x: str, y: str, slope: str) -> str:
    """line_construct: the line through a point at a slope, infinite for a vertical line."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    fit = f"CASE WHEN {y} - _lm * {x} = 0 THEN {_NIL} ELSE {y} - _lm * {x} END"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return _let(
        e,
        "_lm",
        slope,
        f"CASE WHEN abs(_lm) = {e.infinity} THEN {_list(e, _MINUS, _NIL, x)} "
        f"WHEN _lm = 0 THEN {_list(e, _NIL, _MINUS, y)} ELSE {_list(e, '_lm', _MINUS, fit)} END",
    )


def _seg_slope(e: Engine, s: str) -> str:
    """point_sl of a segment's ends."""
    return _point_sl(e, _xy(s), _xy(s, 3))


def _point_sl(e: Engine, a: tuple[str, str], b: tuple[str, str]) -> str:
    """point_sl: infinite of a vertical line, and of a point and itself."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {_fp_eq(e, a[0], b[0])} THEN {e.infinity} "
        f"WHEN {_fp_eq(e, a[1], b[1])} THEN {_NIL} "
        f"ELSE ({a[1]} - {b[1]}) / ({a[0]} - {b[0]}) END"
    )


def _seg_invslope(e: Engine, s: str) -> str:
    """point_invsl of a segment's ends."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {_fp_eq(e, f'{s}[1]', f'{s}[3]')} THEN {_NIL} "
        f"WHEN {_fp_eq(e, f'{s}[2]', f'{s}[4]')} THEN {e.infinity} "
        f"ELSE ({s}[1] - {s}[3]) / ({s}[4] - {s}[2]) END"
    )


def _line_slope(e: Engine, line: str) -> str:
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {_fp_zero(f'{line}[1]')} THEN {_NIL} "
        f"WHEN {_fp_zero(f'{line}[2]')} THEN {e.infinity} "
        f"ELSE {line}[1] / (-{line}[2]) END"
    )


def _line_invslope(e: Engine, line: str) -> str:
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {_fp_zero(f'{line}[1]')} THEN {e.infinity} "
        f"WHEN {_fp_zero(f'{line}[2]')} THEN {_NIL} "
        f"ELSE {line}[2] / {line}[1] END"
    )


def _line_read(e: Engine, doubles: str) -> str:
    """line_in: ``{A,B,C}``, or the two points of an lseg's text."""
    points = _list(e, "_q[1]", "_q[2]", "_q[3]", "_q[4]")
    through = _let(e, "_qs", points, _line_of(e, "_qs[1]", "_qs[2]", _seg_slope(e, "_qs")))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    same = f"{_fp_eq(e, '_q[1]', '_q[3]')} AND {_fp_eq(e, '_q[2]', '_q[4]')}"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    as_is = e.raises.format(
        f"{e.size.format('_q')} = 3 AND {_fp_zero('_q[1]')} AND {_fp_zero('_q[2]')}",
        "22P02: invalid line specification: A and B cannot both be zero",
        "_q",
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    pair = e.raises.format(
        f"{e.size.format('_q')} = 4 AND {same}",
        "22P02: invalid line specification: must be two distinct points",
        through,
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return _let(
        e, "_q", doubles, f"CASE WHEN {e.size.format('_q')} = 4 THEN {pair} ELSE {as_is} END"
    )


@_hoisted("meet", (_ARRAY, _ARRAY), _ARRAY)
def _meet(e: Engine, one: str, other: str) -> str:
    """line_interpt_line: ``[found, x, y]``; lines that are one line do not meet."""

    def solved(first: str, second: str) -> str:
        a, b, c = (f"{first}[{i}]" for i in (1, 2, 3))
        d, f, g = (f"{second}[{i}]" for i in (1, 2, 3))
        y = f"(-({a} * _mx + {c})) / {b}"
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        point = _list(e, _ONE, _sign_free("_mx"), f"CASE WHEN {y} = 0 THEN {_NIL} ELSE {y} END")
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return (
            f"CASE WHEN {_fp_eq(e, d, f'({a} * ({f} / {b}))')} THEN {_not_found(e)} ELSE "
            + _let(e, "_mx", f"({b} * {g} - {f} * {c}) / ({a} * {f} - {d} * {b})", point)
            + " END"
        )

    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN NOT {_fp_zero(f'{one}[2]')} THEN {solved(one, other)} "
        f"WHEN NOT {_fp_zero(f'{other}[2]')} THEN {solved(other, one)} "
        f"ELSE {_not_found(e)} END"
    )


def _on_seg(e: Engine, s: str, x: str, y: str) -> str:
    """lseg_contain_point."""
    ends = ((f"{s}[1]", f"{s}[2]"), (f"{s}[3]", f"{s}[4]"))
    at = (x, y)
    return _fp_eq(e, f"({_dist(e, at, ends[0])} + {_dist(e, at, ends[1])})", _dist(e, *ends))


def _float8_eq(e: Engine, a: str, b: str) -> str:
    """float8_eq: a NaN equals a NaN and nothing else, as DuckDB's = has it."""
    if e is DUCKDB:
        return f"({a} = {b})"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"(({e.is_nan.format(a)} AND {e.is_nan.format(b)}) OR {a} = {b})"


def _same_point(e: Engine, a: tuple[str, str], b: tuple[str, str]) -> str:
    """point_eq_point: of a NaN coordinate, float8_eq of each; else FPeq of each."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    nan = " OR ".join(e.is_nan.format(v) for v in (*a, *b))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"(CASE WHEN {nan} THEN {_float8_eq(e, a[0], b[0])} AND {_float8_eq(e, a[1], b[1])} "
        f"ELSE {_fp_eq(e, a[0], b[0])} AND {_fp_eq(e, a[1], b[1])} END)"
    )


@_hoisted("cut_line", (_ARRAY, _ARRAY), _ARRAY)
def _cut_line(e: Engine, s: str, line: str) -> str:
    """lseg_interpt_line: ``[found, x, y]``, an end of the segment where it is one."""
    found = ("_cm[2]", "_cm[3]")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    answer = (
        f"CASE WHEN _cm[1] = 0 OR NOT {_on_seg(e, s, *found)} THEN {_not_found(e)} "
        f"WHEN {_same_point(e, _xy(s), found)} THEN {_list(e, _ONE, *_xy(s))} "
        f"WHEN {_same_point(e, _xy(s, 3), found)} THEN {_list(e, _ONE, *_xy(s, 3))} "
        "ELSE _cm END"
    )
    return _let(
        e,
        "_ct",
        _line_of(e, f"{s}[1]", f"{s}[2]", _seg_slope(e, s)),
        _let(e, "_cm", _meet(e, "_ct", line), answer),
    )


@_hoisted("cut", (_ARRAY, _ARRAY), _ARRAY)
def _cut(e: Engine, s: str, t: str) -> str:
    """lseg_interpt_lseg: ``[found, x, y]``."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return _let(
        e,
        "_st",
        _line_of(e, f"{t}[1]", f"{t}[2]", _seg_slope(e, t)),
        _let(
            e,
            "_sm",
            _cut_line(e, s, "_st"),
            f"CASE WHEN _sm[1] = 0 OR NOT {_on_seg(e, t, '_sm[2]', '_sm[3]')} "
            f"THEN {_not_found(e)} ELSE _sm END",
        ),
    )


@_hoisted("foot", (_ARRAY, "DOUBLE", "DOUBLE"), _ARRAY)
def _foot(e: Engine, line: str, x: str, y: str) -> str:
    """line_closept_point: ``[distance, x, y]``. Two lines drawn perpendicular meet unless a
    coordinate is NaN or infinite: the distance is then NaN, at the point itself."""
    measured = _dist(e, ("_fm[2]", "_fm[3]"), (x, y))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return _let(
        e,
        "_ft",
        _line_of(e, x, y, _line_invslope(e, line)),
        _let(
            e,
            "_fm",
            _meet(e, "_ft", line),
            f"CASE WHEN _fm[1] = 0 THEN {_list(e, e.nan, x, y)} "
            f"ELSE {_list(e, measured, '_fm[2]', '_fm[3]')} END",
        ),
    )


@_hoisted("near_line", (_ARRAY, _ARRAY), _ARRAY)
def _near_line(e: Engine, s: str, line: str) -> str:
    """lseg_closept_line: ``[distance, x, y]`` of the point of the segment nearest the line."""
    ends = _list(e, _list(e, *_xy(s)), _list(e, *_xy(s, 3)))
    each = e.map.format(ends, "_np", _at(e, _foot(e, line, "_np[1]", "_np[2]"), 1))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    nearer = (
        f"CASE WHEN {_cmp(e, '_nd[1]', '<', '_nd[2]')} THEN {_list(e, '_nd[1]', *_xy(s))} "
        f"ELSE {_list(e, '_nd[2]', *_xy(s, 3))} END"
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return _let(
        e,
        "_nm",
        _cut_line(e, s, line),
        f"CASE WHEN _nm[1] = 1 THEN {_list(e, _NIL, '_nm[2]', '_nm[3]')} "
        f"ELSE {_let(e, '_nd', each, nearer)} END",
    )


@_hoisted("near_point", (_ARRAY, "DOUBLE", "DOUBLE"), _ARRAY)
def _near_point(e: Engine, s: str, x: str, y: str) -> str:
    """lseg_closept_point: ``[distance, x, y]`` of the point of the segment nearest a point."""
    measured = _dist(e, ("_pc[2]", "_pc[3]"), (x, y))
    return _let(
        e,
        "_pt",
        _line_of(e, x, y, _seg_invslope(e, s)),
        _let(e, "_pc", _near_line(e, s, "_pt"), _list(e, measured, "_pc[2]", "_pc[3]")),
    )


@_hoisted("least", (_NUMBERS,), _ARRAY)
def _least(e: Engine, candidates: str) -> str:
    """The first of ``[distance, x, y]``s with the smallest distance, as float8_lt keeps it."""
    smallest = _float8_min_of(e, e.map.format(candidates, "_it", "_it[1]"))
    first = e.filter.format(candidates, "_it", _float8_eq(e, "_it[1]", "_lc0")) + "[1]"
    return _let(e, "_lc0", smallest, first)


@_hoisted("near_seg", (_ARRAY, _ARRAY), _ARRAY)
def _near_seg(e: Engine, on: str, to: str) -> str:
    """lseg_closept_lseg: ``[distance, x, y]`` of the point of ``on`` nearest ``to``."""
    pair = lambda seg, point: _list(e, seg, _list(e, *point))  # noqa: E731
    calls = _list(
        e,
        pair(on, _xy(to)),
        pair(on, _xy(to, 3)),
        pair(to, _xy(on)),
        pair(to, _xy(on, 3)),
    )
    each = e.map.format(calls, "_sw", _near_point(e, "_sw[1]", "_sw[2][1]", "_sw[2][2]"))
    candidates = _list(
        e, "_sr[1]", "_sr[2]", _list(e, "_sr[3][1]", *_xy(on)), _list(e, "_sr[4][1]", *_xy(on, 3))
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return _let(
        e,
        "_sq",
        _cut(e, on, to),
        f"CASE WHEN _sq[1] = 1 THEN {_list(e, _NIL, '_sq[2]', '_sq[3]')} ELSE "
        + _let(e, "_sr", each, _least(e, candidates))
        + " END",
    )


def _in_box(e: Engine, box: str, x: str, y: str) -> str:
    """box_contain_point: no fuzz."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"({_cmp(e, f'{box}[1]', '>=', x)} AND {_cmp(e, f'{box}[3]', '<=', x)} "
        f"AND {_cmp(e, f'{box}[2]', '>=', y)} AND {_cmp(e, f'{box}[4]', '<=', y)})"
    )


def _sides(e: Engine, box: str) -> str:
    """The sides of a box as box_closept_point draws them."""
    high, low = _xy(box), _xy(box, 3)
    upper, lower = (low[0], high[1]), (high[0], low[1])
    return _list(
        e,
        _list(e, *low, *upper),
        _list(e, *high, *upper),
        _list(e, *low, *lower),
        _list(e, *high, *lower),
    )


@_hoisted("near_box_point", (_ARRAY, "DOUBLE", "DOUBLE"), _ARRAY)
def _near_box_point(e: Engine, box: str, x: str, y: str) -> str:
    """box_closept_point: ``[distance, x, y]``."""
    each = e.map.format(_sides(e, box), "_bs", _near_point(e, "_bs", x, y))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {_in_box(e, box, x, y)} THEN {_list(e, _NIL, x, y)} "
        f"ELSE {_let(e, '_bq', each, _least(e, '_bq'))} END"
    )


def _boxes_meet(e: Engine, a: str, b: str) -> str:
    """box_ov, each a list of high x, high y, low x, low y."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"({_fp_le(e, f'{a}[3]', f'{b}[1]')} AND {_fp_le(e, f'{b}[3]', f'{a}[1]')} "
        f"AND {_fp_le(e, f'{a}[4]', f'{b}[2]')} AND {_fp_le(e, f'{b}[4]', f'{a}[2]')})"
    )


@_hoisted("box_cut", (_ARRAY, _ARRAY), "BOOLEAN")
def _box_cut(e: Engine, box: str, s: str) -> str:
    """box_interpt_lseg, whether: the segment's box, its ends, then the sides."""
    crossed = e.map.format(_sides(e, box), "_bs", _at(e, _cut(e, "_bs", s), 1))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    ends = f"{_in_box(e, box, *_xy(s))} OR {_in_box(e, box, *_xy(s, 3))}"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return _let(
        e,
        "_lb",
        _bounds(e, s),
        f"({_boxes_meet(e, '_lb', box)} AND ({ends} OR {_any(e, crossed)}))",
    )


def _near_box_seg(e: Engine, box: str, s: str, point: bool = True) -> str:
    """box_closept_lseg, or its distance alone (``point`` false), as :func:`_near_box_seg_of`."""
    return _routine(
        e,
        "near_box_seg" if point else "near_box_seg_apart",
        (("g1", _ARRAY), ("g2", _ARRAY)),
        _ARRAY,
        (box, s),
        lambda e, box, s: _near_box_seg_of(e, box, s, point),
    )


def _near_box_seg_of(e: Engine, box: str, s: str, point: bool) -> str:
    """box_closept_lseg: ``[distance, x, y]`` of the point nearest the box. Where they cross that is
    the segment's point nearest the box's center, at no distance; a form of the distance alone
    leaves that out, for an engine's planning time grows with the square of a form's size."""
    middle = _let(
        e,
        "_mc",
        _list(e, *_center(box)),
        _let(e, "_mp", _near_point(e, s, "_mc[1]", "_mc[2]"), _list(e, _NIL, "_mp[2]", "_mp[3]")),
    )
    each = e.map.format(_sides(e, box), "_bs", _near_seg(e, "_bs", s))
    crossing = middle if point else _not_found(e)
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {_box_cut(e, box, s)} THEN {crossing} "
        f"ELSE {_let(e, '_bq', each, _least(e, '_bq'))} END"
    )


@_hoisted("segments", (_ARRAY, "BOOLEAN"), _NUMBERS)
def _segments(e: Engine, name: str, closed: str) -> str:
    """A path's or polygon's segments, each previous x, y, x, y, index, in geo_ops.c's order: the
    closing segment first, where there is one."""
    each = _list(
        e,
        *_vertex(name, _before(e, name, "_i")),
        *_vertex(name, "_i"),
        e.double.format("_i"),
    )
    every = e.map.format(e.upto.format(_half(e, e.size.format(name))), "_i", each)
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return e.filter.format(every, "_g", f"_g[5] > 0 OR {closed}")


def _is_closed(e: Engine, param: str) -> str:
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"(NOT ({_is_open(e, param)}))"


def _whole(e: Engine, a: str, b: str) -> str:
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return {"duckdb": f"({a} // {b})", "trino": f"({a} / {b})"}.get(e.name, f"intDiv({a}, {b})")


def _pairs(e: Engine, one: str, other: str, body: Callable[[str, str], str]) -> str:
    """``body`` of each segment of ``one`` with each of ``other``: a single list, so a form may
    take its least; arrayFlatten would flatten the segments too. Neither may be empty."""
    width = e.size.format(other)
    size = f"{e.size.format(one)} * {width}"
    pair = _list(e, f"{one}[{_whole(e, '_pk', width)} + 1]", f"{other}[_pk % {width} + 1]")
    return e.map.format(e.upto.format(size), "_pk", _let(e, "_pw", pair, body("_pw[1]", "_pw[2]")))


def _both(e: Engine, one: tuple[str, str], other: tuple[str, str], body: Callable) -> str:
    """``body`` of the segments of two shapes, each its list of doubles and whether it closes."""
    segments = _list(e, _segments(e, *one), _segments(e, *other))
    return _let(e, "_es", segments, body("_es[1]", "_es[2]"))


def _some_pair(e: Engine, flags: str, one: str, other: str) -> str:
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {e.size.format(one)} * {e.size.format(other)} = 0 THEN 1 = 0 "
        f"ELSE {_any(e, flags)} END"
    )


def _least_pair(e: Engine, one: str, other: str, f: str) -> str:
    """path_distance over two lists of segments: NULL when one has none."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {e.size.format(one)} * {e.size.format(other)} = 0 THEN NULL "
        f"ELSE {_double(e, _nearest_pair(e, one, other), f)} END"
    )


@_hoisted("nearest_pair", (_NUMBERS, _NUMBERS), "DOUBLE")
def _nearest_pair(e: Engine, one: str, other: str) -> str:
    """The least lseg_closept_lseg distance of each segment of ``one`` to each of ``other``."""
    return _float8_min_of(e, _pairs(e, one, other, lambda s, t: _at(e, _near_seg(e, s, t), 1)))


@_hoisted("from_polygon", (_ARRAY, "DOUBLE", "DOUBLE"), "DOUBLE")
def _from_polygon(e: Engine, poly: str, x: str, y: str) -> str:
    """dist_ppoly_internal: inside is no distance; its segments are not path's, the first runs from
    the first point to the last."""
    n = _half(e, e.size.format(poly))
    last = _vertex(poly, f"{n} - 1")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    seg = (
        f"CASE WHEN _i = 0 THEN {_list(e, *_vertex(poly, '0'), *last)} "
        f"ELSE {_list(e, *_vertex(poly, '_i - 1'), *_vertex(poly, '_i'))} END"
    )
    segments = e.map.format(e.upto.format(n), "_i", seg)
    each = e.map.format(segments, "_ws", _at(e, _near_point(e, "_ws", x, y), 1))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"CASE WHEN {_inside(e, poly, x, y)} THEN {_NIL} ELSE {_float8_min_of(e, each)} END"


@_hoisted("overlap", (_ARRAY, _ARRAY), "BOOLEAN")
def _overlap(e: Engine, a: str, b: str) -> str:
    """poly_overlap_internal: boxes, then edges, then a vertex of each in the other."""
    crossed = _both(
        e,
        (a, "1 = 1"),
        (b, "1 = 1"),
        lambda p, q: _any(e, _pairs(e, p, q, lambda s, t: _at(e, _cut(e, s, t), 1))),
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    within = f"{_inside(e, b, f'{a}[1]', f'{a}[2]')} OR {_inside(e, a, f'{b}[1]', f'{b}[2]')}"
    boxes = _let(e, "_h", _bounds(e, a), _let(e, "_l", _bounds(e, b), _boxes_meet(e, "_h", "_l")))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"({boxes} AND ({crossed} OR {within}))"


@_hoisted("same_ring", (_ARRAY, _ARRAY), "BOOLEAN")
def _same_ring(e: Engine, a: str, b: str) -> str:
    """plist_same: from each point of ``b`` that is ``a``'s first, forwards or backwards."""
    n = _half(e, e.size.format(a))
    point = lambda at: _vertex(b, at)  # noqa: E731

    def walked(step: str) -> str:
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        wrong = f"NOT {_same_point(e, point(step), _vertex(a, '_ii'))}"
        return f"{e.size.format(e.filter.format(e.upto.format(n), '_ii', wrong))} = 0"

    forward, backward = f"(_st + _ii) % {n}", f"(_st + {n} - _ii) % {n}"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    start = e.filter.format(e.upto.format(n), "_st", f"{walked(forward)} OR {walked(backward)}")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {n} <> {_half(e, e.size.format(b))} THEN 1 = 0 "
        f"ELSE {e.size.format(start)} > 0 END"
    )


def _lines(add: Callable) -> None:
    """line and lseg against their own kind."""
    a, b, c = "_a[1]", "_a[2]", "_a[3]"
    d, f_, g = "_b[1]", "_b[2]", "_b[3]"

    def same(e: Engine, _: str) -> str:
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        ratio = (
            f"CASE WHEN NOT {_fp_zero(d)} THEN {a} / {d} WHEN NOT {_fp_zero(f_)} THEN {b} / {f_} "
            f"WHEN NOT {_fp_zero(g)} THEN {c} / {g} ELSE {_ONE} END"
        )
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        equal = " AND ".join(_fp_eq(e, x, f"(_lr * {y})") for x, y in ((a, d), (b, f_), (c, g)))
        # Of a NaN, float8_eq of each: the ratio would answer false.
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        nan = " OR ".join(e.is_nan.format(v) for v in (a, b, c, d, f_, g))
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        exact = " AND ".join(_float8_eq(e, x, y) for x, y in ((a, d), (b, f_), (c, g)))
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return f"CASE WHEN {nan} THEN {exact} ELSE {_let(e, '_lr', ratio, f'({equal})')} END"

    def apart(e: Engine, f: str) -> str:
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        ratio = (
            f"CASE WHEN NOT {_fp_zero(a)} AND NOT {_fp_zero(d)} THEN {a} / {d} "
            f"WHEN NOT {_fp_zero(b)} AND NOT {_fp_zero(f_)} THEN {b} / {f_} ELSE {_ONE} END"
        )
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        gap = _let(e, "_lr", ratio, f"abs({c} - _lr * {g}) / {_hypot(e, a, b)}")
        met = _let(e, "_lm0", _meet(e, "_a", "_b"), "_lm0[1]")
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return _double(e, f"CASE WHEN {met} = 1 THEN {_NIL} ELSE {gap} END", f)

    def found(e: Engine, f: str, values: str) -> str:
        """A helper's point, NULL where it found none."""
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return _let(
            e,
            "_v",
            values,
            "CASE WHEN _v[1] = 0 THEN NULL ELSE "
            + _shape(e, _list(e, "_v[2]", "_v[3]"), *_POINT, f)
            + " END",
        )

    add("line_eq", "a:line, b:line", 1, same)
    add("line_distance", "a:line, b:line", 2, apart)
    add("line_interpt", "a:line, b:line", 0, lambda e, f: found(e, f, _meet(e, "_a", "_b")))
    add(
        "line_intersect",
        "a:line, b:line",
        1,
        lambda e, _: f"{_at(e, _meet(e, '_a', '_b'), 1)} = 1",
    )
    add("lseg_interpt", "a:lseg, b:lseg", 0, lambda e, f: found(e, f, _cut(e, "_a", "_b")))
    add(
        "lseg_intersect",
        "a:lseg, b:lseg",
        1,
        lambda e, _: f"{_at(e, _cut(e, '_a', '_b'), 1)} = 1",
    )
    add(
        "lseg_distance",
        "a:lseg, b:lseg",
        2,
        lambda e, f: _double(e, _at(e, _near_seg(e, "_a", "_b"), 1), f),
    )


def _distances(add: Callable) -> None:
    """dist_: each pair in both orders, ``a`` the same kind in each."""

    def both(there: str, back: str, kinds: tuple[str, str], value: Callable) -> None:
        body = lambda e, f: _double(e, value(e), f)  # noqa: E731
        add(there, f"a:{kinds[0]}, b:{kinds[1]}", 2, body)
        add(back, f"b:{kinds[1]}, a:{kinds[0]}", 2, body)

    both(
        "dist_pl",
        "dist_lp",
        ("point", "line"),
        lambda e: _at(e, _foot(e, "_b", "_a[1]", "_a[2]"), 1),
    )
    both(
        "dist_ps",
        "dist_sp",
        ("point", "lseg"),
        lambda e: _at(e, _near_point(e, "_b", "_a[1]", "_a[2]"), 1),
    )
    both(
        "dist_pb",
        "dist_bp",
        ("point", "box"),
        lambda e: _at(e, _near_box_point(e, "_b", "_a[1]", "_a[2]"), 1),
    )
    both("dist_sl", "dist_ls", ("lseg", "line"), lambda e: _at(e, _near_line(e, "_a", "_b"), 1))
    both(
        "dist_sb",
        "dist_bs",
        ("lseg", "box"),
        lambda e: _at(e, _near_box_seg(e, "_b", "_a", point=False), 1),
    )
    both(
        "dist_ppoly",
        "dist_polyp",
        ("point", "polygon"),
        lambda e: _from_polygon(e, "_b", "_a[1]", "_a[2]"),
    )

    def to_circle(e: Engine) -> str:
        gap = f"({_from_polygon(e, '_b', '_a[1]', '_a[2]')}) - _a[3]"
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return _let(e, "_g0", gap, f"CASE WHEN _g0 < 0 THEN {_NIL} ELSE _g0 END")

    both("dist_cpoly", "dist_polyc", ("circle", "polygon"), to_circle)

    def to_path(e: Engine) -> str:
        """dist_ppath_internal: a path of one open point has no segment and answers 0."""
        each = e.map.format("_sg", "_w", _at(e, _near_point(e, "_w", "_a[1]", "_a[2]"), 1))
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return _let(
            e,
            "_sg",
            _segments(e, "_b", _is_closed(e, "b")),
            f"CASE WHEN {e.size.format('_sg')} = 0 THEN {_NIL} ELSE {_float8_min_of(e, each)} END",
        )

    both("dist_ppath", "dist_pathp", ("point", "path"), to_path)


def _closest(add: Callable) -> None:
    """close_: the point itself. A pair that close_ls and close_lseg call parallel answers NULL."""

    def point(e: Engine, values: str, f: str) -> str:
        """The point a helper found; NULL where its distance is NaN, as close_ answers."""
        found = _shape(e, _list(e, "_v[2]", "_v[3]"), *_POINT, f)
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return _let(
            e, "_v", values, f"CASE WHEN {e.is_nan.format('_v[1]')} THEN NULL ELSE {found} END"
        )

    def unless_parallel(e: Engine, one: str, other: str, answer: str) -> str:
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return _let(
            e,
            "_k1",
            one,
            _let(
                e,
                "_k2",
                other,
                f"CASE WHEN {_cmp(e, '_k1', '=', '_k2')} THEN NULL ELSE {answer} END",
            ),
        )

    add(
        "close_pl",
        "a:point, b:line",
        0,
        lambda e, f: point(e, _foot(e, "_b", "_a[1]", "_a[2]"), f),
    )
    add(
        "close_ps",
        "a:point, b:lseg",
        0,
        lambda e, f: point(e, _near_point(e, "_b", "_a[1]", "_a[2]"), f),
    )
    add(
        "close_pb",
        "a:point, b:box",
        0,
        lambda e, f: point(e, _near_box_point(e, "_b", "_a[1]", "_a[2]"), f),
    )
    add(
        "close_lseg",
        "a:lseg, b:lseg",
        0,
        lambda e, f: unless_parallel(
            e, _seg_slope(e, "_a"), _seg_slope(e, "_b"), point(e, _near_seg(e, "_b", "_a"), f)
        ),
    )
    add(
        "close_ls",
        "a:line, b:lseg",
        0,
        lambda e, f: unless_parallel(
            e, _seg_slope(e, "_b"), _line_slope(e, "_a"), point(e, _near_line(e, "_b", "_a"), f)
        ),
    )
    add(
        "close_sb",
        "a:lseg, b:box",
        0,
        lambda e, f: point(e, _near_box_seg(e, "_b", "_a"), f),
    )


def _on_line(line: str, x: str, y: str) -> str:
    """line_contain_point."""
    return _fp_zero(f"{line}[1] * {x} + {line}[2] * {y} + {line}[3]")


def _on(add: Callable) -> None:
    """on_ and inter_."""
    add("on_pl", "a:point, b:line", 1, lambda e, _: _on_line("_b", "_a[1]", "_a[2]"))
    add("on_ps", "a:point, b:lseg", 1, lambda e, _: _on_seg(e, "_b", "_a[1]", "_a[2]"))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    add(
        "on_sl",
        "a:lseg, b:line",
        1,
        lambda e, _: f"{_on_line('_b', *_xy('_a'))} AND {_on_line('_b', *_xy('_a', 3))}",
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    add(
        "on_sb",
        "a:lseg, b:box",
        1,
        lambda e, _: f"{_in_box(e, '_b', *_xy('_a'))} AND {_in_box(e, '_b', *_xy('_a', 3))}",
    )
    add(
        "inter_sl",
        "a:lseg, b:line",
        1,
        lambda e, _: f"{_at(e, _cut_line(e, '_a', '_b'), 1)} = 1",
    )
    add("inter_sb", "a:lseg, b:box", 1, lambda e, _: _box_cut(e, "_b", "_a"))
    add(
        "inter_lb",
        "b:line, a:box",
        1,
        lambda e, _: _any(
            e, e.map.format(_sides(e, "_a"), "_bs", _at(e, _cut_line(e, "_bs", "_b"), 1))
        ),
    )


def _on_path(e: Engine) -> str:
    """on_ppath of the point ``_a`` and the path ``_b``: inside if closed, on a segment if open."""
    on = e.filter.format(_segments(e, "_b", "1 = 0"), "_w", _on_seg(e, "_w", "_a[1]", "_a[2]"))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {_is_closed(e, 'b')} THEN {_inside(e, '_b', '_a[1]', '_a[2]')} "
        f"ELSE {e.size.format(on)} > 0 END"
    )


def _paths_and_polygons(add: Callable) -> None:
    add("on_ppath", "a:point, b:path", 1, lambda e, _: _on_path(e))
    add("path_contain_pt", "b:path, a:point", 1, lambda e, _: _on_path(e))
    add(
        "poly_contain_pt",
        "a:polygon, b:point",
        1,
        lambda e, _: _inside(e, "_a", "_b[1]", "_b[2]"),
    )
    add("poly_same", "a:polygon, b:polygon", 1, lambda e, _: _same_ring(e, "_a", "_b"))
    add("poly_overlap", "a:polygon, b:polygon", 1, lambda e, _: _overlap(e, "_a", "_b"))

    def apart(e: Engine, f: str) -> str:
        far = _both(e, ("_a", "1 = 1"), ("_b", "1 = 1"), lambda p, q: _least_pair(e, p, q, f))
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return f"CASE WHEN {_overlap(e, '_a', '_b')} THEN 0e0 ELSE {far} END"

    add("poly_distance", "a:polygon, b:polygon", 2, apart)

    def inter(e: Engine, _: str) -> str:
        edges = _both(
            e,
            ("_a", _is_closed(e, "a")),
            ("_b", _is_closed(e, "b")),
            lambda p, q: _some_pair(
                e, _pairs(e, p, q, lambda s, t: _at(e, _cut(e, s, t), 1)), p, q
            ),
        )
        boxes = _let(
            e, "_h", _bounds(e, "_a"), _let(e, "_l", _bounds(e, "_b"), _boxes_meet(e, "_h", "_l"))
        )
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return f"({boxes} AND {edges})"

    add("path_inter", "a:path, b:path", 1, inter)
    add(
        "path_distance",
        "a:path, b:path",
        2,
        lambda e, f: _both(
            e,
            ("_a", _is_closed(e, "a")),
            ("_b", _is_closed(e, "b")),
            lambda p, q: _least_pair(e, p, q, f),
        ),
    )


_INT_MAX = "2147483647"
_DIGITS_HELD = 27  # 38 digits of the widest integer less a difference's one and a count's ten
#: How near a whole number numeric's division may round a quotient: select_div_scale keeps 16
#: significant digits past the first base-10000 digit, 16 places below 10000, 8 up to 2^31.
_ROUNDED_AWAY = ("1e-15", "1e-7")
_NO_COUNT = "2201G: count must be greater than zero"
_SAME_BOUNDS = "2201G: lower bound cannot equal upper bound"
_BUCKET_NAN = "2201G: operand, lower bound, and upper bound cannot be NaN"
#: NaN's text on each engine (nan, NaN): no number's text holds an n.
_NAN = "[nN][aA][nN]"
_INFINITE_BOUNDS = "2201G: lower and upper bounds must be finite"
_OUT_OF_RANGE = "22003: integer out of range"


def _when(when: str, condition: str) -> str:
    """A refusal of one path of a form: ClickHouse runs both paths of a lambda's if."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"({when}) AND ({condition})"


def _bucket_float(e: Engine, when: str) -> str:
    """width_bucket_float8: a value not finite is refused by name, operand and bounds alike."""
    x, lo, hi = "_b[1]", "_b[2]", "_b[3]"
    up = f"{lo} < {hi}"

    def fraction(top: tuple[str, str], bottom: tuple[str, str], whole: str) -> str:
        halves = f"({top[0]} / 2 - {top[1]} / 2) / ({bottom[0]} / 2 - {bottom[1]} / 2)"
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return (
            f"CASE WHEN {e.finite.format(whole)} "
            f"THEN ({top[0]} - {top[1]}) / ({bottom[0]} - {bottom[1]}) ELSE {halves} END"
        )

    rising = fraction((x, lo), (hi, lo), f"{hi} - {lo}")
    falling = fraction((lo, x), (lo, hi), f"{lo} - {hi}")
    # Equal bounds or a NaN divide to no number, and ClickHouse runs this path before its refusal,
    # where converting that to an integer raises an error of its own instead.
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    fraction_of = _let(
        e,
        "_w",
        f"CASE WHEN {up} THEN {rising} ELSE {falling} END",
        f"CASE WHEN {e.finite.format('_w')} THEN _w ELSE {_NIL} END",
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    bucket = _let(
        e,
        "_c",
        e.bigint.format(f"floor(_n * ({fraction_of}))"),
        "least(_c, _n - 1) + 1",
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    below = f"({up} AND {x} < {lo}) OR (NOT ({up}) AND {x} > {lo})"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    above = f"({up} AND {x} >= {hi}) OR (NOT ({up}) AND {x} <= {hi})"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    answer = f"CASE WHEN {below} THEN 0 WHEN {above} THEN _n + 1 ELSE {bucket} END"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    guarded = e.raises.format(
        _when(when, f"{lo} = {hi}"),
        _SAME_BOUNDS,
        e.raises.format(_when(when, f"_n = {_INT_MAX} AND ({above})"), _OUT_OF_RANGE, answer),
    )
    values = _list(e, *(e.double.format(p) for p in ("x", "lo", "hi")))
    return _let(e, "_b", values, guarded)


def _bucket_numeric(e: Engine, when: str) -> str:
    """width_bucket_numeric over each value's digits, at the scale of the three."""
    whole = lambda i: e.part.format(f"_t[{i}]", ".", 1)  # noqa: E731
    fraction = lambda i: e.part.format(f"_t[{i}]", ".", 2)  # noqa: E731
    sizes = lambda of: ", ".join(e.length.format(of(i)) for i in (1, 2, 3))  # noqa: E731
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    scaled = lambda i: e.wide.format(  # noqa: E731
        f"replace({whole(i)} || {e.rpad.format(fraction(i), '_sc')}, '+', '')"
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    digits = f"greatest({sizes(whole)}) + _sc > {_DIGITS_HELD}"
    x, lo, hi = "_z[1]", "_z[2]", "_z[3]"
    up = f"{lo} < {hi}"
    wide_count = e.wide.format("_n")
    # The divisor is never 0 where its answer is read: ClickHouse's intDiv raises on one all the same.
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    span = f"CASE WHEN {lo} = {hi} THEN {e.wide.format(1)} WHEN {up} THEN {hi} - {lo} ELSE {lo} - {hi} END"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    numerator = f"(CASE WHEN {up} THEN {x} - {lo} ELSE {lo} - {x} END) * {wide_count}"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    below = f"({up} AND {x} < {lo}) OR (NOT ({up}) AND {x} > {lo})"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    above = f"({up} AND {x} >= {hi}) OR (NOT ({up}) AND {x} <= {hi})"
    left = "(_d - _m % _d)"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    rounded = (
        f"_m % _d <> {e.wide.format(0)} AND NOT ({below}) AND NOT ({above}) AND "
        f"{e.double.format(left)} / {e.double.format('_d')} < "
        f"CASE WHEN _n < 10000 THEN {_ROUNDED_AWAY[0]} ELSE {_ROUNDED_AWAY[1]} END"
    )
    quotient = e.quotient.format("_m", "_d")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    answer = (
        f"CASE WHEN {below} THEN 0 WHEN {above} THEN _n + 1 "
        f"ELSE {e.bigint.format(quotient)} + 1 END"
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    guarded = e.raises.format(
        _when(when, f"{lo} = {hi}"),
        _SAME_BOUNDS,
        e.raises.format(
            _when(when, f"_n = {_INT_MAX} AND ({above})"),
            _OUT_OF_RANGE,
            e.raises.format(_when(when, rounded), f"0A000: width_bucket {REFUSED}", answer),
        ),
    )
    worked = _let(e, "_d", span, _let(e, "_m", numerator, guarded))
    read = _let(e, "_z", _list(e, scaled(1), scaled(2), scaled(3)), worked)
    held = e.raises.format(_when(when, digits), f"0A000: width_bucket {REFUSED}", read)
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    places = _let(e, "_sc", f"greatest({sizes(fraction)})", held)
    texts = _list(e, *(e.text.format(p) for p in ("x", "lo", "hi")))
    return _let(e, "_t", texts, places)


def _bucket_kind(e: Engine) -> str:
    """Whether the engine holds a numeric here: a statement's casts have chosen a row already. On
    ClickHouse a literal with a fraction is a Float64, which says nothing of what the others are."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    named = lambda p, word: f"{e.type_name.format(p)} LIKE '%{word}%'"  # noqa: E731
    params = ("x", "lo", "hi")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    decimal = " OR ".join(named(p, "decimal") for p in params)
    if e.name == "clickhouse":
        return f"({decimal})"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    floats = " OR ".join(named(p, w) for p in params for w in ("double", "real", "float"))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"(({decimal}) AND NOT ({floats}))"


def _bucket(e: Engine, kind: str) -> str:
    """Each width_bucket of four arguments, by which of float8's and numeric's it is."""
    texts = [e.text.format(p) for p in ("x", "lo", "hi")]
    numeric = {"numeric": "1 = 1", "float8": "1 = 0"}.get(kind, _bucket_kind(e))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    nan = " OR ".join(e.matches.format(t, _NAN) for t in texts)
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    finite = " OR ".join(f"({e.matches.format(t, _NOT_FINITE)})" for t in texts)
    # An exponent's e is not a digit either, where the digits are what a numeric is read from.
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    spelled = " OR ".join(e.matches.format(t, "[a-zA-Z]") for t in texts)
    answers = {
        "numeric": _bucket_numeric(e, "1 = 1"),
        "float8": _bucket_float(e, "1 = 1"),
    }
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    answer = answers.get(kind) or (
        f"CASE WHEN {numeric} THEN {_bucket_numeric(e, numeric)} "
        f"ELSE {_bucket_float(e, f'NOT {numeric}')} END"
    )
    if e.name == "clickhouse":
        answer = _bucket_float_checked(e, texts, numeric, answer)
        counted = _let(e, "_n", e.bigint.format("n"), e.raises.format("_n <= 0", _NO_COUNT, answer))
        # A float8's infinite operand is answered (below or above every bucket), and a NaN or an
        # infinite bound raises PostgreSQL's error (_bucket_float_checked); a numeric's is read
        # from its digits, which an infinity has none of.
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        refused = f"({numeric}) AND (({finite}) OR ({spelled}))"
        return e.raises.format(refused, f"0A000: width_bucket {REFUSED}", counted)
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    refused = e.raises.format(
        f"({finite}) OR (({numeric}) AND ({spelled}))",
        f"0A000: width_bucket {REFUSED}",
        _let(e, "_n", e.bigint.format("n"), answer),
    )
    # REQ-2236 (amended 31776071a3): float.c's and numeric.c's width_bucket check the count first,
    # then a NaN among the three values (2201G), before any other.
    return e.raises.format(
        f"{e.bigint.format('n')} <= 0",
        _NO_COUNT,
        e.raises.format(nan, _BUCKET_NAN, refused),
    )


def _bucket_float_checked(e: Engine, texts: list[str], numeric: str, answer: str) -> str:
    """width_bucket_float8's checks of its values, past its count's (float.c): a NaN of the three
    raises 2201G, then an infinite bound; an infinite operand is allowed."""
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    held = f"NOT ({numeric}) AND n > 0"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    nan = " OR ".join(e.matches.format(t, "(?i)nan") for t in texts)
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    infinite = " OR ".join(e.matches.format(t, _NOT_FINITE) for t in texts[1:])
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return e.raises.format(
        f"({held}) AND ({nan})",
        _BUCKET_NAN,
        e.raises.format(f"({held}) AND NOT ({nan}) AND ({infinite})", _INFINITE_BOUNDS, answer),
    )


def _bucket_of_list(e: Engine) -> str:
    """width_bucket_array: PostgreSQL's binary search, which a list out of order steers too: the
    running value is left * 2^32 + right. Text compares as the collation does for what is below."""
    shift = "4294967296"
    left, right = _whole(e, "_s", shift), f"(_s % {shift})"
    middle = _whole(e, f"({left} + {right})", "2")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    step = (
        f"CASE WHEN {left} >= {right} THEN _s "
        f"WHEN x < t[{middle} + 1] THEN {left} * {shift} + {middle} "
        f"ELSE ({middle} + 1) * {shift} + {right} END"
    )
    start = f"{e.size.format('t')}"
    search = e.fold.format(e.upto.format(32), "_s", start, step)
    answer = _whole(e, search, shift)
    empty_left = e.bigint.format(answer)
    nulls = e.filter.format("t", "_y", "_y IS NULL")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    named = lambda p, word: f"{e.type_name.format(p)} LIKE '%{word}%'"  # noqa: E731
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    is_text = f"({named('x', 'char')} OR {named('x', 'string')})"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    numbers = e.filter.format(
        "t", "_y", e.matches.format(f"lower({e.text.format('_y')})", "^[-+]?(nan|inf)")
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    plain = e.filter.format(
        "t", "_y", f"NOT {e.matches.format(e.text.format('_y'), '^[a-z0-9]*$')}"
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    finite = (
        f"NOT {is_text} AND ({e.size.format(numbers)} > 0 OR "
        f"{e.matches.format(f'lower({e.text.format(chr(120))})', '^[-+]?(nan|inf)')})"
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    collated = (
        f"{is_text} AND ({e.size.format(plain)} > 0 OR "
        f"NOT {e.matches.format(e.text.format('x'), '^[a-z0-9]*$')})"
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return e.raises.format(
        f"{e.size.format(nulls)} > 0",
        "22004: thresholds array must not contain NULLs",
        e.raises.format(f"{finite} OR {collated}", f"0A000: width_bucket {REFUSED}", empty_left),
    )


def _buckets(add: Callable) -> None:
    params = "x:number, lo:number, hi:number, n:integer"
    add("width_bucket", params, 3, lambda e, _: _bucket(e, "either"))
    add("width_bucket_float8", params, 3, lambda e, _: _bucket(e, "float8"))
    add("width_bucket_numeric", params, 3, lambda e, _: _bucket(e, "numeric"))
    add("width_bucket", "x:number, t:array", 3, lambda e, _: _bucket_of_list(e))
    add(
        "width_bucket_nested",
        "x:number, t:array",
        3,
        lambda e, _: e.raises.format(
            "1 = 1", "2202E: thresholds must be one-dimensional array", "0"
        ),
    )


def _circles(add: Callable) -> None:
    ax, ay, ar = "_a[1]", "_a[2]", "_a[3]"
    bx, by, br = "_b[1]", "_b[2]", "_b[3]"
    centers = lambda e: _dist(e, (ax, ay), (bx, by))  # noqa: E731
    area_a, area_b = f"({ar} * {ar} * pi())", f"({br} * {br} * pi())"

    def on_two(name: str, test: Callable[[Engine], str]) -> None:
        add(f"circle_{name}", "a:circle, b:circle", 1, lambda e, _: test(e))

    for name, fuzzy in _FUZZY.items():
        on_two(name, lambda e, fuzzy=fuzzy: fuzzy(e, area_a, area_b))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    on_two("ne", lambda e: f"(NOT {_fp_eq(e, area_a, area_b)})")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    on_two(
        "same",
        lambda e: (
            f"(({e.is_nan.format(ar)} AND {e.is_nan.format(br)}) OR {_fp_eq(e, ar, br)}) "
            f"AND {_same_point(e, (ax, ay), (bx, by))}"
        ),
    )
    on_two("overlap", lambda e: _fp_le(e, centers(e), f"({ar} + {br})"))
    on_two("contain", lambda e: _fp_le(e, centers(e), f"({ar} - {br})"))
    on_two("contained", lambda e: _fp_le(e, centers(e), f"({br} - {ar})"))
    on_two("left", lambda e: _fp_lt(e, f"({ax} + {ar})", f"({bx} - {br})"))
    on_two("overleft", lambda e: _fp_le(e, f"({ax} + {ar})", f"({bx} + {br})"))
    on_two("right", lambda e: _fp_gt(e, f"({ax} - {ar})", f"({bx} + {br})"))
    on_two("overright", lambda e: _fp_ge(e, f"({ax} - {ar})", f"({bx} - {br})"))
    on_two("below", lambda e: _fp_lt(e, f"({ay} + {ar})", f"({by} - {br})"))
    on_two("overbelow", lambda e: _fp_le(e, f"({ay} + {ar})", f"({by} + {br})"))
    on_two("above", lambda e: _fp_gt(e, f"({ay} - {ar})", f"({by} + {br})"))
    on_two("overabove", lambda e: _fp_ge(e, f"({ay} - {ar})", f"({by} - {br})"))
    q = _xy("_b")
    out = lambda e: _dist(e, (ax, ay), q) + f" - {ar}"  # noqa: E731

    def clear(e: Engine, gap: str, f: str) -> str:
        return _double(e, _let(e, "_g", gap, "CASE WHEN _g < 0 THEN 0.0 ELSE _g END"), f)

    add(
        "circle_distance",
        "a:circle, b:circle",
        2,
        lambda e, f: clear(e, f"{centers(e)} - ({ar} + {br})", f),
    )
    add("dist_cpoint", "a:circle, b:point", 2, lambda e, f: clear(e, out(e), f))
    add("dist_pc", "b:point, a:circle", 2, lambda e, f: clear(e, out(e), f))
    add(
        "circle_contain_pt", "a:circle, b:point", 1, lambda e, _: f"{_dist(e, (ax, ay), q)} <= {ar}"
    )
    add("diameter", "a:circle", 2, lambda e, f: _double(e, f"{ar} * 2.0", f))
    add(
        "circle_of",
        "a:point, r:double",
        0,
        lambda e, f: _circle_text(e, _list(e, "_a[1]", "_a[2]", e.double.format("r")), f),
    )
    size = lambda e: _hypot(e, q[0], q[1])  # noqa: E731
    for verb, radius in (
        ("add", "{r}"),
        ("sub", "{r}"),
        ("mul", "{r} * {s}"),
        ("div", "{r} / {s}"),
    ):

        def moved(e: Engine, f: str, verb: str = verb, radius: str = radius) -> str:
            center = _MOVES[verb][0]((ax, ay), q)
            text = _circle_text(e, _list(e, *center, radius.format(r=ar, s=size(e))), f)
            return (
                _division(e, f"{q[0]} * {q[0]} + {q[1]} * {q[1]}", text) if verb == "div" else text
            )

        add(f"circle_{verb}_pt", "a:circle, b:point", 0, moved)


def _circle_poly(e: Engine, f: str, n: str = "n") -> str:
    """circle_poly: ``n`` points of the circle ``_a``, as doubles. The points are drawn of a count
    PostgreSQL would draw, none otherwise: ClickHouse builds every branch, raised or not."""
    # geo_ops.c sizes the polygon in an int before it allocates: 40 bytes and 16 a point. Past
    # INT_MAX it is 54000; past MaxAllocSize (1 GB - 1) palloc's XX000, naming the size.
    size = f"(40 + 16 * {e.bigint.format(n)})"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    drawn = f"(CASE WHEN {n} < 2 OR {size} > 1073741823 THEN 0 ELSE {n} END)"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    step = f"2.0 * pi() / {drawn}"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    points = e.map.format(
        e.upto.format(drawn),
        "_i",
        _list(
            e,
            f"_a[1] - _a[3] * cos(({step}) * _i)",
            f"_a[2] + _a[3] * sin(({step}) * _i)",
        ),
    )
    text = e.join.format(
        e.map.format(
            points,
            "_c",
            f"'(' || {_float_text(e, '_c[1]')} || ',' || {_float_text(e, '_c[2]')} || ')'",
        ),
        "','",
    )
    alloc = "XX000: invalid memory alloc request size"
    if e is not CLICKHOUSE:  # ClickHouse's throwIf takes a constant message, so no size
        alloc += f" ' || {e.text.format(size)} || '"
    built = e.raises.format(
        f"{size} > 2147483647",
        "54000: too many points requested",
        e.raises.format(f"{size} > 1073741823", alloc, f"'(' || {text} || ')'"),
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return e.raises.format(
        f"abs(_a[3]) <= {_FUZZ}",
        "0A000: cannot convert circle with radius zero to polygon",
        e.raises.format(f"{n} < 2", "22023: must request at least 2 points", built),
    )


def _lists(add: Callable) -> None:
    """lseg's comparisons, and what path and polygon answer from their points alone."""
    p0, p1 = _xy("_a"), _xy("_a", 3)
    q0, q1 = _xy("_b"), _xy("_b", 3)

    def same(e: Engine) -> str:
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return f"{_same_point(e, p0, q0)} AND {_same_point(e, p1, q1)}"

    add("lseg_eq", "a:lseg, b:lseg", 1, lambda e, _: same(e))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    add("lseg_ne", "a:lseg, b:lseg", 1, lambda e, _: f"NOT ({same(e)})")
    for name, fuzzy in _FUZZY.items():
        if name != "eq":
            add(
                f"lseg_{name}",
                "a:lseg, b:lseg",
                1,
                lambda e, _, fuzzy=fuzzy: fuzzy(e, _dist(e, p0, p1), _dist(e, q0, q1)),
            )
    box = lambda e, name: _bounds(e, name)  # noqa: E731
    count = lambda e, name: _half(e, e.size.format(name))  # noqa: E731
    for name, (one, op, other) in (
        ("left", ("_x[1]", "<", "_y[3]")),
        ("overleft", ("_x[1]", "<=", "_y[1]")),
        ("right", ("_x[3]", ">", "_y[1]")),
        ("overright", ("_x[3]", ">=", "_y[3]")),
        ("below", ("_x[2]", "<", "_y[4]")),
        ("overbelow", ("_x[2]", "<=", "_y[2]")),
        ("above", ("_x[4]", ">", "_y[2]")),
        ("overabove", ("_x[4]", ">=", "_y[4]")),
    ):
        add(
            f"poly_{name}",
            "a:polygon, b:polygon",
            1,
            lambda e, _, test=(one, op, other): _let(
                e, "_x", box(e, "_a"), _let(e, "_y", box(e, "_b"), _cmp(e, *test))
            ),
        )
    add(
        "poly_circle",
        "a:polygon",
        0,
        lambda e, f: _let(
            e,
            "_c",
            _list(e, *_poly_center(e, "_a")),
            _circle_text(
                e,
                _list(
                    e,
                    "_c[1]",
                    "_c[2]",
                    _sum_by(e, "_a", _dist(e, ("_a[2 * _i + 1]", "_a[2 * _i + 2]"), _xy("_c")))
                    + f" / {count(e, '_a')}",
                ),
                f,
            ),
        ),
    )
    add("poly_npoints", "a:polygon", 3, lambda e, _: count(e, "_a"))
    add("path_npoints", "a:path", 3, lambda e, _: count(e, "_a"))
    for name, op in (("lt", "<"), ("le", "<="), ("eq", "="), ("ge", ">="), ("gt", ">")):
        add(
            f"path_n_{name}",
            "a:path, b:path",
            1,
            lambda e, _, op=op: f"{count(e, '_a')} {op} {count(e, '_b')}",
        )
    add("poly_path", "a:polygon", 0, lambda e, f: _shape(e, "_a", *_CLOSED, f))
    add("pclose", "a:path", 0, lambda e, f: _shape(e, "_a", *_CLOSED, f))
    add("popen", "a:path", 0, lambda e, f: _shape(e, "_a", *_LSEG, f))
    add(
        "path_poly",
        "a:path",
        0,
        lambda e, f: e.raises.format(
            _is_open(e, "a"),
            "22023: open path cannot be converted to polygon",
            _shape(e, "_a", *_CLOSED, f),
        ),
    )
    add("circle_poly", "n:integer, a:circle", 0, _circle_poly)
    add("circle_poly12", "a:circle", 0, lambda e, f: _circle_poly(e, f, "12"))
    for verb, (move, divides) in _MOVES.items():

        def moved(e: Engine, f: str, move: Callable = move, divides: bool = divides) -> str:
            at = ("_a[2 * _i + 1]", "_a[2 * _i + 2]")
            x, y = move(at, _xy("_b"))
            pairs = e.upto.format(count(e, "_a"))
            joined = e.map.format(pairs, "_i", _list(e, x, y))
            # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
            flat = {
                "duckdb": f"flatten({joined})",
                "trino": f"flatten({joined})",
                "clickhouse": f"arrayFlatten({joined})",
            }[e.name]
            text = _kept_open(e, flat, f)
            b = _xy("_b")
            return _division(e, f"{b[0]} * {b[0]} + {b[1]} * {b[1]}", text) if divides else text

        add(f"path_{verb}_pt", "a:path, b:point", 0, moved)
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    add(
        "path_add",
        "a:path, b:path",
        0,
        lambda e, f: (
            f"CASE WHEN NOT ({_is_open(e, 'a')} AND {_is_open(e, 'b')}) THEN NULL ELSE "
            + _shape(
                e,
                {
                    "duckdb": "list_concat(_a, _b)",
                    "trino": "concat(_a, _b)",
                    "clickhouse": "arrayConcat(_a, _b)",
                }[e.name],
                *_LSEG,
                f,
            )
            + " END"
        ),
    )


def _kept_open(e: Engine, values: str, f: str) -> str:
    """A path's new points, open or closed as the path ``a`` was."""
    joined = e.join.format(_points(e, "_r"), "','")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    opens = f"CASE WHEN {_is_open(e, 'a')} THEN '[' ELSE '(' END"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    closes = f"CASE WHEN {_is_open(e, 'a')} THEN ']' ELSE ')' END"
    return _checked(e, values, f"{opens} || {joined} || {closes}", f)


def _rows() -> list[Row]:
    rows: list[Row] = []

    def add(name: str, params: str, answers: int, body: Callable[[Engine, str], str]) -> None:
        rows.append(Row(name, params, answers, body))

    def on_two(name: str, kind: str, test: Callable[[Engine], str]) -> None:
        add(name, f"a:{kind}, b:{kind}", 1, lambda e, _: test(e))

    # point
    p, q = _xy("_a"), _xy("_b")
    on_two("point_eq", "point", lambda e: _same_point(e, p, q))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    on_two("point_ne", "point", lambda e: f"NOT {_same_point(e, p, q)}")
    on_two("point_left", "point", lambda e: _fp_lt(e, p[0], q[0]))
    on_two("point_right", "point", lambda e: _fp_gt(e, p[0], q[0]))
    on_two("point_above", "point", lambda e: _fp_gt(e, p[1], q[1]))
    on_two("point_below", "point", lambda e: _fp_lt(e, p[1], q[1]))
    on_two("point_vert", "point", lambda e: _fp_eq(e, p[0], q[0]))
    on_two("point_horiz", "point", lambda e: _fp_eq(e, p[1], q[1]))
    add("point_distance", "a:point, b:point", 2, lambda e, f: _double(e, _dist(e, p, q), f))
    add("slope", "a:point, b:point", 2, lambda e, f: _slope(e, p, q, f))
    for verb, (move, divides) in _MOVES.items():

        def moved(e: Engine, f: str, move: Callable = move, divides: bool = divides) -> str:
            text = _shape(e, _list(e, *move(p, q)), *_POINT, f)
            return _division(e, f"{q[0]} * {q[0]} + {q[1]} * {q[1]}", text) if divides else text

        def boxed(
            e: Engine, f: str, move: Callable = move, divides: bool = divides, verb: str = verb
        ) -> str:
            hi, lo = _xy("_a"), _xy("_a", 3)
            # box_add and box_sub move each corner; box_mul and box_div construct the box anew.
            corners = (
                _list(e, *move(hi, q), *move(lo, q))
                if verb in ("add", "sub")
                else _box_of(e, move(hi, q), move(lo, q))
            )
            text = _shape(e, corners, *_BOX, f)
            return _division(e, f"{q[0]} * {q[0]} + {q[1]} * {q[1]}", text) if divides else text

        add(f"point_{verb}", "a:point, b:point", 0, moved)
        add(f"box_{verb}", "a:box, b:point", 0, boxed)

    # box: _a and _b are high x, high y, low x, low y
    hx, hy, lx, ly = (f"_a[{i}]" for i in (1, 2, 3, 4))
    bhx, bhy, blx, bly = (f"_b[{i}]" for i in (1, 2, 3, 4))

    def overlap(e: Engine) -> str:
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return (
            f"{_fp_le(e, lx, bhx)} AND {_fp_le(e, blx, hx)} "
            f"AND {_fp_le(e, ly, bhy)} AND {_fp_le(e, bly, hy)}"
        )

    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    tests: tuple[tuple[str, Callable[[Engine], str]], ...] = (
        ("left", lambda e: _fp_lt(e, hx, blx)),
        ("overleft", lambda e: _fp_le(e, hx, bhx)),
        ("right", lambda e: _fp_gt(e, lx, bhx)),
        ("overright", lambda e: _fp_ge(e, lx, blx)),
        ("below", lambda e: _fp_lt(e, hy, bly)),
        ("overbelow", lambda e: _fp_le(e, hy, bhy)),
        ("above", lambda e: _fp_gt(e, ly, bhy)),
        ("overabove", lambda e: _fp_ge(e, ly, bly)),
        ("below_eq", lambda e: _fp_le(e, hy, bly)),
        ("above_eq", lambda e: _fp_ge(e, ly, bhy)),
        ("overlap", overlap),
        ("contain", lambda e: _box_contains(e, "_a", "_b")),
        ("contained", lambda e: _box_contains(e, "_b", "_a")),
        (
            "same",
            lambda e: (
                f"{_same_point(e, _xy('_a'), _xy('_b'))} "
                f"AND {_same_point(e, _xy('_a', 3), _xy('_b', 3))}"
            ),
        ),
    )
    for name, test in tests:
        on_two(f"box_{name}", "box", test)
    area_a, area_b = f"(({hx} - {lx}) * ({hy} - {ly}))", f"(({bhx} - {blx}) * ({bhy} - {bly}))"
    for name, fuzzy in _FUZZY.items():
        on_two(f"box_{name}", "box", lambda e, fuzzy=fuzzy: fuzzy(e, area_a, area_b))
    add(
        "box_distance",
        "a:box, b:box",
        2,
        lambda e, f: _double(e, _dist(e, _center("_a"), _center("_b")), f),
    )
    add(
        "bound_box",
        "a:box, b:box",
        0,
        lambda e, f: _shape(
            e,
            _list(
                e,
                _float8_max(e, hx, bhx),
                _float8_max(e, hy, bhy),
                _float8_min(e, lx, blx),
                _float8_min(e, ly, bly),
            ),
            *_BOX,
            f,
        ),
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    add(
        "box_intersect",
        "a:box, b:box",
        0,
        lambda e, f: (
            f"CASE WHEN {overlap(e)} THEN "
            + _shape(
                e,
                _list(
                    e,
                    _float8_min(e, hx, bhx),
                    _float8_min(e, hy, bhy),
                    _float8_max(e, lx, blx),
                    _float8_max(e, ly, bly),
                ),
                *_BOX,
                f,
            )
            + " END"
        ),
    )
    add("box_contain_pt", "a:box, b:point", 1, lambda e, _: _in_box(e, "_a", "_b[1]", "_b[2]"))
    add("on_pb", "b:point, a:box", 1, lambda e, _: _in_box(e, "_a", "_b[1]", "_b[2]"))
    add(
        "point_box",
        "a:point",
        0,
        lambda e, f: _shape(e, _list(e, p[0], p[1], p[0], p[1]), *_BOX, f),
    )
    add("points_box", "a:point, b:point", 0, lambda e, f: _shape(e, _box_of(e, p, q), *_BOX, f))
    add("box_center", "a:box", 0, lambda e, f: _shape(e, _list(e, *_center("_a")), *_POINT, f))
    add("lseg_center", "a:lseg", 0, lambda e, f: _shape(e, _list(e, *_center("_a")), *_POINT, f))
    add("box_diagonal", "a:box", 0, lambda e, f: _shape(e, "_a", *_LSEG, f))
    add("lseg_of", "a:point, b:point", 0, lambda e, f: _shape(e, _list(e, *p, *q), *_LSEG, f))
    add("line_through", "a:point, b:point", 0, _line_through)
    add(
        "box_poly",
        "a:box",
        0,
        lambda e, f: _shape(e, _list(e, lx, ly, lx, hy, hx, hy, hx, ly), *_CLOSED, f),
    )
    add(
        "box_circle",
        "a:box",
        0,
        lambda e, f: _let(
            e,
            "_c",
            _list(e, *_center("_a")),
            _circle_text(e, _list(e, "_c[1]", "_c[2]", _dist(e, _xy("_c"), p)), f),
        ),
    )
    add("point_of_circle", "a:circle", 0, lambda e, f: _shape(e, _list(e, *p), *_POINT, f))
    add(
        "point_of",
        "x:double, y:double",
        0,
        lambda e, f: _shape(e, _list(e, e.double.format("x"), e.double.format("y")), *_POINT, f),
    )
    add("poly_box", "a:polygon", 0, lambda e, f: _shape(e, _bounds(e, "_a"), *_BOX, f))
    add(
        "poly_center",
        "a:polygon",
        0,
        lambda e, f: _shape(e, _list(e, *_poly_center(e, "_a")), *_POINT, f),
    )
    add(
        "circle_box",
        "a:circle",
        0,
        lambda e, f: _let(
            e,
            "_w",
            "_a[3] / sqrt(2.0)",
            _shape(
                e,
                _list(e, "_a[1] + _w", "_a[2] + _w", "_a[1] - _w", "_a[2] - _w"),
                *_BOX,
                f,
            ),
        ),
    )
    _circles(add)
    _lists(add)
    add("poly_contain", "a:polygon, b:polygon", 1, lambda e, _: _contains(e, "_a", "_b"))
    add("poly_contained", "a:polygon, b:polygon", 1, lambda e, _: _contains(e, "_b", "_a"))
    _lines(add)
    _distances(add)
    _closest(add)
    _on(add)
    _paths_and_polygons(add)
    _buckets(add)
    return rows


ROWS = tuple(_rows())
#: What pg_catalog's width_bucket(anycompatible, anycompatiblearray) is told of two dimensions, by
#: the statement: a form could not compare a value with a list.
NESTED = "two dimensions"
#: PostgreSQL's overloads of a name its arguments' types tell apart -> the row of each.
OVERLOADS: dict[tuple[str, int, str], str] = {
    ("box", 1, "point"): "point_box",
    ("box", 1, "circle"): "circle_box",
    ("box", 1, "polygon"): "poly_box",
    ("circle", 1, "box"): "box_circle",
    ("circle", 1, "polygon"): "poly_circle",
    ("point", 1, "box"): "box_center",
    ("point", 1, "circle"): "point_of_circle",
    ("point", 1, "lseg"): "lseg_center",
    ("point", 1, "polygon"): "poly_center",
    ("polygon", 1, "box"): "box_poly",
    ("polygon", 1, "circle"): "circle_poly12",
    ("polygon", 1, "path"): "path_poly",
    ("npoints", 1, "path"): "path_npoints",
    ("npoints", 1, "polygon"): "poly_npoints",
    ("path", 1, "polygon"): "poly_path",
    ("lseg", 1, "box"): "box_diagonal",
    ("width_bucket", 4, "double precision"): "width_bucket_float8",
    ("width_bucket", 4, "real"): "width_bucket_float8",
    ("width_bucket", 4, "decimal"): "width_bucket_numeric",
    ("width_bucket", 2, NESTED): "width_bucket_nested",
}
#: A name whose form is its only overload of that many arguments.
ALIASES = {
    ("box", "a, b"): "points_box",
    ("point", "x, y"): "point_of",
    ("lseg", "a, b"): "lseg_of",
    ("line", "a, b"): "line_through",
    ("circle", "a, r"): "circle_of",
    ("polygon", "n, a"): "circle_poly",
}
BARE = (
    ("box", "a"),
    ("circle", "a"),
    ("point", "a"),
    ("polygon", "a"),
    ("npoints", "a"),
    ("path", "a"),
    ("lseg", "a"),
)


_NOT_READ = ("double", "integer", "number", "array")  # what a form takes as the engine holds it


def _form(e: Engine, row: Row) -> str:
    kinds = [tuple(p.split(":")) for p in row.params.split(", ")]
    shapes = [(p, kind) for p, kind in kinds if kind not in _NOT_READ]
    body = row.body(e, row.name)
    for param, kind in reversed(shapes):
        body = _let(e, f"_{param}", _read(e, param, kind), body)
    unread = [e.matches.format(e.text.format(p), _NOT_FINITE) for p, _ in shapes]
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    unread += [f"NOT {e.finite.format(e.double.format(p))}" for p, k in kinds if k == "double"]
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    finite = f"(NOT ({' OR '.join(unread)}))" if unread else "(1 = 1)"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    body = body.replace(_ALL_FINITE, finite)
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    nulls = " OR ".join(f"{p} IS NULL" for p, _ in kinds)
    sql_type = e.types[row.answers]
    # A cast of a boolean or an integer: ClickHouse's comparisons are UInt8, a size is a BIGINT.
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    typed = f"CAST({body} AS {sql_type})" if row.answers in (1, 3) else body
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"CASE WHEN {nulls} THEN CAST(NULL AS {sql_type}) ELSE {typed} END"


def routines_head(tree: exp.Expr) -> str:
    """The routine definitions a Trino statement calling a form's routines is written after (WITH
    FUNCTION ...), each after the routines it calls; '' where it calls none."""
    if not ROUTINES:  # a routine is written as the forms are
        forms(TRINO)
    order: list[str] = []

    def define(name: str) -> None:
        if name not in order:
            for callee in sorted(ROUTINES[name][1]):
                define(callee)
            order.append(name)

    called = {n.name.lower() for n in tree.find_all(exp.Anonymous)}
    for name in sorted(called & ROUTINES.keys()):
        define(name)
    if not order:
        return ""
    # REQ-913: writer -- a Trino routine definition, which SQLGlot cannot parse or write, is
    # written once at emission ahead of the statement.
    return "WITH " + ", ".join(ROUTINES[name][0] for name in order) + " "


class RoutinesHead(exp.Expression):
    """A Trino statement (``this``) written after the routine definitions it calls (WITH FUNCTION
    ...): the writer node at the root of an engine's physical tree. Its head is computed from its
    own subtree when it is written, so a step that changes the statement changes its head."""

    arg_types = {"this": True}


def _routines_head_sql(self: Any, node: RoutinesHead) -> str:  # noqa: ANN401 -- the generator
    # REQ-913: writer -- a Trino routine definition, which SQLGlot cannot parse or write, is
    # written once at emission ahead of the statement it heads, from that statement's own subtree.
    statement = node.this
    return routines_head(statement) + self.sql(node, "this")


bind_style.register_writer(Trino, RoutinesHead, _routines_head_sql)


#: What begins the statement after its routine definitions: nothing a routine's RETURN writes
#: outside parentheses.
_QUERY_STARTS = frozenset({TokenType.SELECT, TokenType.WITH, TokenType.VALUES, TokenType.TABLE})
_OPENS = frozenset({TokenType.L_PAREN, TokenType.L_BRACKET})
_CLOSES = frozenset({TokenType.R_PAREN, TokenType.R_BRACKET})


def routines_apart(sql: str) -> tuple[str, str]:
    """A Trino statement's routine definitions (its WITH FUNCTION head, '' where it has none) and
    the statement after them. A step that has parsed and written the statement again keeps the
    head, in its own spelling, so the head is found by its tokens."""
    # REQ-913: walk-test a read of the written text that decides only whether a head is sought
    if not re.match(r"\s*WITH\s+FUNCTION\b", sql, re.IGNORECASE):
        return "", sql
    depth = 0
    for token in Trino().tokenize(sql)[2:]:
        depth += (token.token_type in _OPENS) - (token.token_type in _CLOSES)
        if depth == 0 and token.token_type in _QUERY_STARTS:
            return sql[: token.start], sql[token.start :]
    raise ValueError(f"no statement after the routines of: {sql[:200]}")


def around(sql: str, wrap: Callable[[str], str]) -> str:
    """``wrap`` of a statement, as Trino takes it: what wraps it in parentheses holds no routine
    definition, so the statement's head (:func:`routines_apart`) is put back in front."""
    head, statement = routines_apart(sql)
    return head + wrap(statement)


#: What DuckDB evaluates whenever it evaluates the node holding it (a list function's list, not its
#: lambda): a name reached from a run's body through these alone is computed whenever the body is.
_EVALUATED = (
    exp.Paren,
    exp.Bracket,
    exp.Add,
    exp.Sub,
    exp.Mul,
    exp.Div,
    exp.IntDiv,
    exp.Mod,
    exp.Neg,
    exp.Abs,
    exp.Sqrt,
    exp.Greatest,
    exp.Least,
    exp.DPipe,
    exp.Array,
    exp.Struct,
    exp.PropertyEQ,
    exp.EQ,
    exp.NEQ,
    exp.LT,
    exp.LTE,
    exp.GT,
    exp.GTE,
    exp.Cast,
    exp.TryCast,
    exp.Length,
    exp.Typeof,
    exp.StructExtract,
    exp.Like,
    exp.Not,
    exp.Transform,
    exp.ArrayFilter,
)


def _named(node: exp.Expr) -> tuple[str, exp.Expr, exp.Expr] | None:
    """(name, value, body) of DuckDB's let, ``list_transform([value], name -> body)[1]``."""
    if not isinstance(node, exp.Bracket) or len(node.expressions) != 1:
        return None
    at, call = node.expressions[0], node.this
    if not (isinstance(at, exp.Literal) and not at.is_string and at.this == "0"):
        return None  # sqlglot holds DuckDB's [1] as offset 0
    if not isinstance(call, exp.Transform):
        return None
    items, fn = call.this, call.expression
    if not (isinstance(items, exp.Array) and len(items.expressions) == 1):
        return None
    if not (isinstance(fn, exp.Lambda) and len(fn.expressions) == 1):
        return None
    return fn.expressions[0].name, items.expressions[0], fn.this


def _raises(node: exp.Expr) -> bool:
    return any(isinstance(n, exp.Anonymous) and n.name.lower() == "error" for n in node.walk())


def _evaluated_name(
    body: exp.Expr, taken: set[str]
) -> tuple[exp.Expr, str, exp.Expr, exp.Expr] | None:
    """The first let DuckDB evaluates whenever it evaluates ``body`` (:data:`_EVALUATED`), not
    inside a lambda of its own: (the let, its name, value, body). One whose value raises is left in
    place, so a refusal is raised in the order the form wrote it."""
    named = _named(body)
    if named is not None:
        name, value, _ = named
        return None if name in taken or _raises(value) else (body, *named)
    if not isinstance(body, _EVALUATED):
        return None
    for key, held in body.args.items():
        if isinstance(body, (exp.Transform, exp.ArrayFilter)) and key != "this":
            continue  # the lambda: evaluated once for each item, if any
        for child in held if isinstance(held, list) else [held]:
            if isinstance(child, exp.Expr):
                found = _evaluated_name(child, taken)
                if found is not None:
                    return found
    return None


def _read_from(node: exp.Expr, fields: dict[str, exp.Expr]) -> exp.Expr:
    """``node`` with each name of ``fields`` it reads replaced by its field: a lambda's parameter is
    a bare identifier, a column is not; a lambda binding the name again keeps it."""
    if isinstance(node, exp.Lambda):
        bound = {p.name for p in node.expressions}
        node.set("this", _read_from(node.this, {k: v for k, v in fields.items() if k not in bound}))
        return node
    if (
        isinstance(node, exp.Identifier)
        and node.name in fields
        and type(node.parent) is not exp.Column
    ):
        return fields[node.name].copy()
    for key, held in list(node.args.items()):
        if isinstance(held, exp.Expr):
            node.set(key, _read_from(held, fields))
        elif isinstance(held, list):
            node.set(key, [_read_from(c, fields) if isinstance(c, exp.Expr) else c for c in held])
    return node


def _pipelined(tree: exp.Expr) -> exp.Expr:
    """A DuckDB statement with each run of names a pipeline. DuckDB 2.0 keeps a list lambda's body
    twice, the bound argument and its bind data's copy (1.5 moved it), so a body nested n lambdas
    deep is held 2^n times: poly_contain's form, a name inside a name thirteen deep, bound in 3.7GB
    where 1.5.5 took 106MB. A run -- a name whose body is the next name, or holds one it always
    evaluates -- is one stage to a name, each stage's lambda over the list the stage before
    answered, beside it rather than inside: the names so far ride in a struct, read by field. Each
    value is computed once, in the run's order, where it was before."""
    taken = [i.name for i in tree.find_all(exp.Identifier)]
    prefix = "_run"
    while any(prefix in name for name in taken):
        prefix += "_"
    stages = itertools.count(1)

    def lam(body: exp.Expr, name: str) -> exp.Lambda:
        return exp.Lambda(this=body, expressions=[exp.to_identifier(name)], colon=True)

    def struct(fields: list[tuple[str, exp.Expr]]) -> exp.Struct:
        return exp.Struct(
            expressions=[
                exp.PropertyEQ(this=exp.Literal.string(k), expression=v) for k, v in fields
            ]
        )

    # Its own walker, not Expression.transform: a run is read across a chain of nodes (a name
    # whose body is the next name), each rewritten after the ones it holds, which a pre-order
    # transform of one node at a time does not give.
    def rewritten(node: exp.Expr) -> exp.Expr:
        named = _named(node)
        if named is None:
            for key, held in list(node.args.items()):
                if isinstance(held, exp.Expr):
                    node.set(key, rewritten(held))
                elif isinstance(held, list):
                    node.set(key, [rewritten(c) if isinstance(c, exp.Expr) else c for c in held])
            return node
        run: list[tuple[str, exp.Expr]] = []
        body: exp.Expr = node
        while named is not None and named[0] not in {n for n, _ in run}:
            run.append((named[0], named[1]))
            body = named[2]
            named = _named(body)
        while (found := _evaluated_name(body, {n for n, _ in run})) is not None:
            let, name, value, rest = found
            run.append((name, value))
            if let is body:
                body = rest
            else:
                let.replace(rest)
        run = [(n, rewritten(v)) for n, v in run]
        body = rewritten(body)
        if len(run) == 1:
            ((name, value),) = run
            return exp.Bracket(
                this=exp.Transform(this=exp.Array(expressions=[value]), expression=lam(body, name)),
                expressions=[exp.Literal.number(0)],
            )
        names = [n for n, _ in run]
        (first, first_value), (second, second_value) = run[0], run[1]
        stage: exp.Expr = exp.Transform(
            this=exp.Array(expressions=[first_value]),
            expression=lam(
                struct([(first, exp.to_identifier(first)), (second, second_value)]), first
            ),
        )

        def fields(row: str, upto: int) -> dict[str, exp.Expr]:
            return {
                n: exp.func("struct_extract", exp.to_identifier(row), exp.Literal.string(n))
                for n in names[:upto]
            }

        for at in range(2, len(run)):
            row = f"{prefix}{next(stages)}"
            held = fields(row, at)
            name, value = run[at]
            kept = [(n, held[n].copy()) for n in names[:at]]
            stage = exp.Transform(
                this=stage, expression=lam(struct([*kept, (name, _read_from(value, held))]), row)
            )
        row = f"{prefix}{next(stages)}"
        return exp.Bracket(
            this=exp.Transform(
                this=stage, expression=lam(_read_from(body, fields(row, len(run))), row)
            ),
            expressions=[exp.Literal.number(0)],
        )

    return rewritten(tree)


def _holds_a_shape_form(tree: exp.Expr) -> bool:
    """Whether ``tree`` holds a shape's form: a reading of a shape's coordinates, or width_bucket's
    check of a number's letters."""
    return any(
        node.is_string and (_COORDINATE in node.this or node.this == _NOT_FINITE)
        for node in tree.find_all(exp.Literal)
    )


#: What a ClickHouse statement holding a shape's form is planned with (:func:`planned`).
_CLICKHOUSE_PLAN = (("allow_experimental_analyzer", 0), ("precise_float_parsing", 1))


def planned(tree: exp.Expr, dialect: str) -> exp.Expr:
    """A statement holding a shape's form, as its engine plans it in seconds. Trino's analysis of a
    lambda grows with how deep it is nested, minutes for a helper inside a helper: each helper is a
    routine the statement defines. A ClickHouse one is planned by its old analyzer: the new one takes
    most of a minute over the deepest forms, the old one about a second (24.3: close_sb 45.9s and
    1.3s), with the same answers. A DuckDB one has each run of names a pipeline (:func:`_pipelined`):
    its deepest forms bound in gigabytes. A form is known by its reading of a shape's coordinates,
    or width_bucket's by its check of a number's letters."""
    if dialect == "trino" or not _holds_a_shape_form(tree):
        return tree  # Trino's routines are written ahead of the statement (routines_head)
    if dialect == "duckdb":
        return _pipelined(tree)
    if dialect != "clickhouse" or tree.args.get("settings"):
        return tree
    if "settings" not in tree.arg_types:
        raise ValueError(f"a shape's form on ClickHouse in a {tree.key} statement")
    # A shape's text is read into doubles by toFloat64, which reads '0.3' a unit off its nearest
    # double unless the precise parser reads it: float8in's double is the nearest.
    tree.set(
        "settings",
        [
            exp.EQ(this=exp.column(name), expression=exp.Literal.number(value))
            for name, value in _CLICKHOUSE_PLAN
        ],
    )
    return tree


def bounding_box(e: Engine, param: str) -> str:
    """spg_poly_quad_compress of the polygon ``param``: its make_bound_box box, poly_box's."""
    row = Row(
        "spg_poly_quad_compress",
        f"{param}:polygon",
        0,
        lambda e, f: _shape(e, _bounds(e, f"_{param}"), *_BOX, f),
    )
    return _form(e, row)


def forms(e: Engine) -> dict[tuple[str, str], str]:
    """Each row's form on ``e``: (name, its parameters) -> the SQL."""
    return {
        (r.name, ", ".join(p.split(":")[0] for p in r.params.split(", "))): _form(e, r)
        for r in ROWS
    }


# --- measures: written for an engine whose old table has no form of them ---------------------------


def _in_order(e: Engine, values: str) -> str:
    """The sum of a list of doubles from 0.0, each added in turn, as a loop of float8_pl adds."""
    if e.name == "clickhouse":
        # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
        return f"arrayFold((_s, _t) -> _s + _t, {values}, toFloat64(0))"
    return e.sum_of.format(values)


def _path_area(e: Engine, f: str) -> str:
    """path_area: NULL of an open path; else half the absolute of a loop that adds x_i * y_j and
    takes y_i * x_j, j the next point, the last's the first."""
    n = _half(e, e.size.format("_a"))
    j = f"((_i + 1) % {n})"
    terms = e.map.format(
        e.upto.format(n),
        "_i",
        _list(
            e,
            f"_a[2 * _i + 1] * _a[2 * {j} + 2]",
            f"-(_a[2 * _i + 2] * _a[2 * {j} + 1])",
        ),
    )
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    area = f"abs({_in_order(e, e.flatten.format(terms))}) / 2.0"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return f"CASE WHEN {_is_open(e, 'a')} THEN NULL ELSE {_double(e, area, f)} END"


def _path_length(e: Engine, f: str) -> str:
    """path_length: point_dt of each point and the one before it, from the second point; a closed
    path's first point and its last first."""
    n = _half(e, e.size.format("_a"))
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    kept = e.filter.format(e.upto.format(n), "_i", f"_i > 0 OR {_is_closed(e, 'a')}")
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    before = f"(CASE WHEN _i = 0 THEN {n} - 1 ELSE _i - 1 END)"
    lengths = e.map.format(
        kept,
        "_i",
        _dist(
            e,
            (f"_a[2 * {before} + 1]", f"_a[2 * {before} + 2]"),
            ("_a[2 * _i + 1]", "_a[2 * _i + 2]"),
        ),
    )
    return _double(e, _in_order(e, lengths), f)


def _inverse_slope(e: Engine, a: tuple[str, str], b: tuple[str, str], f: str) -> str:
    """point_invsl: of a vertical line 0, of a horizontal one infinite."""
    finite = f"({a[0]} - {b[0]}) / ({b[1]} - {a[1]})"
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {_fp_eq(e, a[0], b[0])} THEN 0.0 WHEN {_fp_eq(e, a[1], b[1])} THEN {e.infinity} "
        f"ELSE {_double(e, finite, f)} END"
    )


def _line_perp(e: Engine, f: str) -> str:
    """line_perp: of a line with no A or no B, whether the other has no B or no A; else whether
    A1 * A2 / (B1 * B2) is -1."""
    a1, b1, a2, b2 = "_a[1]", "_a[2]", "_b[1]", "_b[2]"
    ratio = _double(e, f"({a1} * {a2}) / ({b1} * {b2})", f)
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        f"CASE WHEN {_fp_zero(a1)} THEN {_fp_zero(b2)} WHEN {_fp_zero(a2)} THEN {_fp_zero(b1)} "
        f"WHEN {_fp_zero(b1)} THEN {_fp_zero(a2)} WHEN {_fp_zero(b2)} THEN {_fp_zero(a1)} "
        f"ELSE {_fp_eq(e, ratio, _MINUS)} END"
    )


def _measures() -> tuple[Row, ...]:
    """The measures of a shape geo_ops.c answers, each by its own row's name (PostgreSQL's
    function, as pg_proc names it); a row of ``ROWS`` that answers the same, under its name."""
    rows = {r.name: r for r in ROWS}
    p0, p1 = _xy("_a"), _xy("_a", 3)
    q0, q1 = _xy("_b"), _xy("_b", 3)
    # REQ-913: template a geometric form authored of this module's constants, parsed once by its row
    return (
        Row(
            "box_area", "a:box", 2, lambda e, f: _double(e, "(_a[1] - _a[3]) * (_a[2] - _a[4])", f)
        ),
        Row("circle_area", "a:circle", 2, lambda e, f: _double(e, "(_a[3] * _a[3]) * pi()", f)),
        Row("path_area", "a:path", 2, _path_area),
        replace(rows["point_of_circle"], name="circle_center"),
        rows["box_diagonal"],
        Row("box_height", "a:box", 2, lambda e, f: _double(e, "_a[2] - _a[4]", f)),
        Row("box_width", "a:box", 2, lambda e, f: _double(e, "_a[1] - _a[3]", f)),
        Row("circle_radius", "a:circle", 2, lambda e, f: _double(e, "_a[3]", f)),
        Row("path_isclosed", "a:path", 1, lambda e, _: _is_closed(e, "a")),
        Row("path_isopen", "a:path", 1, lambda e, _: _is_open(e, "a")),
        rows["point_horiz"],
        rows["point_vert"],
        Row("line_horizontal", "a:line", 1, lambda e, _: _fp_zero("_a[1]")),
        Row("line_vertical", "a:line", 1, lambda e, _: _fp_zero("_a[2]")),
        Row(
            "line_parallel",
            "a:line, b:line",
            1,
            lambda e, _: f"NOT ({_at(e, _meet(e, '_a', '_b'), 1)} = 1)",
        ),
        Row("line_perp", "a:line, b:line", 1, _line_perp),
        Row("lseg_horizontal", "a:lseg", 1, lambda e, _: _fp_eq(e, p0[1], p1[1])),
        Row("lseg_vertical", "a:lseg", 1, lambda e, _: _fp_eq(e, p0[0], p1[0])),
        Row(
            "lseg_parallel",
            "a:lseg, b:lseg",
            1,
            lambda e, f: _fp_eq(e, _slope(e, p0, p1, f), _slope(e, q0, q1, f)),
        ),
        Row(
            "lseg_perp",
            "a:lseg, b:lseg",
            1,
            lambda e, f: _fp_eq(e, _slope(e, p0, p1, f), _inverse_slope(e, q0, q1, f)),
        ),
        Row("lseg_length", "a:lseg", 2, lambda e, f: _double(e, _dist(e, p0, p1), f)),
        Row("path_length", "a:path", 2, _path_length),
        replace(rows["circle_contain_pt"], name="pt_contained_circle", params="b:point, a:circle"),
        replace(rows["poly_contain_pt"], name="pt_contained_poly", params="b:point, a:polygon"),
    )


#: The measures ``ROWS`` has no row of: an engine's form of each is written from these where its
#: old table has none (provisa.transpiler.polyfill.geometric: ClickHouse's).
MEASURES = _measures()


def measure_form(e: Engine, row: Row) -> tuple[str, tuple[str, ...]]:
    """A measure's form on ``e``, and its parameters' names in the order a call gives them."""
    return _form(e, row), tuple(p.split(":")[0] for p in row.params.split(", "))
