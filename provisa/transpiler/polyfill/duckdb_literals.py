# Copyright (c) 2026 Kenneth Stott
# Canary: 5996cb14-f2d5-46ac-b7d4-6fbbd49e7c65
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A timestamp or timestamptz literal past what DuckDB holds (REQ-2236, amended 2026-11-23 and
2026-11-24: a value the engine cannot represent is a documented and enforced limitation).

DuckDB's TIMESTAMP and TIMESTAMPTZ hold microseconds since the epoch in 64 bits, to
294247-01-10 04:00:54.775806 (the next microsecond is its infinity); PostgreSQL's hold to
294276-12-31 23:59:59.999999. A text in between DuckDB's cast refuses with an error of its own
(``Conversion Error: timestamp field value out of range``), and a range's bound reader cannot read
it. Each is read where the statement is transpiled, before any form reads the literal: past
PostgreSQL's own range it is PostgreSQL's 22008, as timestamp_in and timestamptz_in raise; past
DuckDB's it is refused by name, the limitation the rows below state."""

# Requirements: REQ-2236

from __future__ import annotations

import calendar
import re

import sqlglot.expressions as exp

from provisa.core.pg_error import PostgresError, raising
from provisa.pgwire import function_types
from provisa.transpiler.polyfill.grid import Feature, Limitation, Rule, Side
from provisa.transpiler.polyfill import trino
from provisa.transpiler.polyfill.matching import graft
from provisa.transpiler.polyfill.notation import Refusal, Refused, Rewrite, replacement
from provisa.transpiler.polyfill import clickhouse
from provisa.transpiler.polyfill.templates import fill
from provisa.transpiler.polyfill.trino_literals import (
    NUMERIC_PAST,
    _decimal_type,
    _plain_text_cast,
    days_from_civil,
)

FAMILY = "literals"

_DUCKDB = "duckdb"
#: The last instant DuckDB's TIMESTAMP and TIMESTAMPTZ hold: 2^63 - 2 microseconds after the
#: epoch (2^63 - 1 is its infinity).
DUCKDB_STAMP_END = "294247-01-10 04:00:54.775806"
_DAY_US = 86_400_000_000
_DUCKDB_END_US = 2**63 - 2
#: The first instant PostgreSQL's timestamp does not hold (END_TIMESTAMP): 294277-01-01.
_PG_PAST_US = days_from_civil(294277, 1, 1) * _DAY_US
#: The last year timestamp_in reads as a date (its Julian day range); a later year is a text its
#: date reader refuses before the range is read, which this leaves to the engine's reading.
_PG_LAST_YEAR = 5874897
#: The widest offset of a zone from UTC: a timestamptz's text without one is past DuckDB's end
#: in every session zone only when it is past by more than this.
_WIDEST_OFFSET_US = 14 * 3_600_000_000

#: A timestamp's text in ISO form after Christ: a year of five digits or more (one of four is
#: within DuckDB's range), a month, a day, optionally a time of day with a fraction of a second,
#: then optionally an offset.
_FAR_STAMP = re.compile(
    r"\s*(\d{5,})-(\d{1,2})-(\d{1,2})"
    r"(?:[ T](\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?)?"
    r"\s*(?:([+-])(\d{1,2})(?::?(\d{2})(?::?(\d{2}))?)?)?\s*",
    re.ASCII,
)
#: Whether a statement may hold a text ``_FAR_STAMP`` reads.
_MENTIONED = re.compile(r"'\s*\d{5,}-\d")

PAST_TIMESTAMP = f"timestamp_in() of a value past {DUCKDB_STAMP_END} has no exact form on duckdb"
PAST_TIMESTAMPTZ = (
    f"timestamptz_in() of a value past {DUCKDB_STAMP_END}+00 has no exact form on duckdb"
)


def _instants_us(read: re.Match[str], zoned: bool) -> tuple[int, int | None] | None:
    """The microseconds since the epoch of a text's own fields, and of its instant in UTC where it
    is a timestamptz that states its offset (a timestamp's offset is dropped, as timestamp_in
    drops it; one stated by none is in the session's zone); None for a day no calendar has."""
    year, month, day = int(read[1]), int(read[2]), int(read[3])
    if not 1 <= month <= 12 or not 1 <= day <= calendar.monthrange(year % 400 + 2000, month)[1]:  # noqa: PLR2004
        return None
    seconds = int(read[4] or 0) * 3600 + int(read[5] or 0) * 60 + int(read[6] or 0)
    micros = int((read[7] or "0")[:6].ljust(6, "0"))
    fields = days_from_civil(year, month, day) * _DAY_US + seconds * 1_000_000 + micros
    if not zoned or read[8] is None:
        return fields, None
    offset = int(read[9]) * 3600 + int(read[10] or 0) * 60 + int(read[11] or 0)
    return fields, fields - (offset if read[8] == "+" else -offset) * 1_000_000


def stamp_cast(node: exp.Expr) -> tuple[str, bool] | None:
    """The text a node casts to a timestamp (``zoned``: a timestamptz), and whether it is zoned;
    None for any other node, a cast that answers NULL on failure among them."""
    if not isinstance(node, exp.Cast) or isinstance(node, exp.TryCast):
        return None
    zoned = node.to.is_type(exp.DataType.Type.TIMESTAMPTZ)
    if not zoned and not node.to.is_type(exp.DataType.Type.TIMESTAMP):
        return None
    if not isinstance(node.this, exp.Literal) or not node.this.is_string:
        return None
    return node.this.this, zoned


def far_stamp(text: str, zoned: bool) -> tuple[bool, bool] | None:
    """Of a timestamp's text in ISO form of a year of five digits or more: whether it is past
    PostgreSQL's range (timestamp_in's and timestamptz_in's 22008), and whether past the last
    microsecond a 64-bit count from the epoch holds (DuckDB's TIMESTAMP, ClickHouse's
    DateTime64(6)). None for a text not read here, which the engine's reading is left."""
    read = _FAR_STAMP.fullmatch(text)
    if read is None or int(read[1]) > _PG_LAST_YEAR:
        return None
    held = _instants_us(read, zoned)
    if held is None:
        return None
    fields, utc = held
    # PostgreSQL's range is of the instant: one in the session's zone is past it in every zone
    # only when it is past by the widest offset.
    pg_instant = fields if not zoned else (fields - _WIDEST_OFFSET_US if utc is None else utc)
    # The engine reads the text's own fields into its type before it takes an offset off.
    past_held = fields > _DUCKDB_END_US or (utc is not None and utc > _DUCKDB_END_US)
    return pg_instant >= _PG_PAST_US, past_held


def past_stamp(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """A text cast to a timestamp or a timestamptz past what DuckDB holds: PostgreSQL's 22008 past
    its own range, refused by name past DuckDB's. None for any other node: DuckDB reads it."""
    cast = stamp_cast(node)
    far = None if cast is None else far_stamp(*cast)
    if cast is None or far is None:
        return None
    text, zoned = cast
    past_pg, past_held = far
    if past_pg:
        raise Refused(Refusal("22008", f'timestamp out of range: "{text}"'), ruling=True)
    if past_held:
        raise Refused(Refusal("0A000", PAST_TIMESTAMPTZ if zoned else PAST_TIMESTAMP), ruling=True)
    return None


def refuse_past_stamps(said: str, tree: exp.Expr) -> None:
    """Raise, for the first text cast to a timestamp or a timestamptz in ``pg_sql`` past what
    DuckDB holds, its row's error (``past_stamp``): before any form reads the literal, as
    PostgreSQL reads a literal when it parses the statement (a range's bound reader among them)."""
    if _MENTIONED.search(said) is None:  # REQ-913: walk-test, decides only the walk
        return
    for node in tree.find_all(exp.Cast):
        try:
            past_stamp(node, _DUCKDB)
        except Refused as refused:
            raise PostgresError(refused.refusal.sqlstate, refused.refusal.message) from refused


def _row(name: str, summary: str, limitation: str) -> Feature:
    return Feature(
        name,
        FAMILY,
        summary,
        read=Side(
            rules=(Rule(None, {_DUCKDB: Rewrite(past_stamp, mentions=_MENTIONED.pattern)}),),
            limitations={_DUCKDB: (Limitation(limitation),)},
        ),
    )


FEATURES: tuple[Feature, ...] = (
    _row(
        "a timestamp literal on duckdb",
        "A text cast to a timestamp.",
        f"Held to {DUCKDB_STAMP_END}, the last microsecond DuckDB's TIMESTAMP holds: a text past "
        f"it raises 0A000 ({PAST_TIMESTAMP}), one past PostgreSQL's range raises 22008 as "
        "timestamp_in does.",
    ),
    _row(
        "a timestamptz literal on duckdb",
        "A text cast to a timestamp with time zone.",
        f"Held to {DUCKDB_STAMP_END}+00, the last microsecond DuckDB's TIMESTAMPTZ holds: a text "
        f"past it raises 0A000 ({PAST_TIMESTAMPTZ}), one past PostgreSQL's range raises 22008 as "
        "timestamptz_in does.",
    ),
)


#: The refusal of an empty bit string: DuckDB's BIT holds at least one bit, and reads '' as '0'.
EMPTY_BITS = "an empty bit string has no form on duckdb"
_EMPTY_BITS_MENTIONED = r"\bb''|''\s*::\s*(?:bit|varbit)\b|\bcast\s*\(\s*''\s+as\s+(?:bit|varbit)\b"


def _of_bits(node: exp.Expr) -> bool:
    """Whether ``node`` is a type of bit strings: bit, or bit varying (pg_syntax's varbit)."""
    # sqlglot's is_type of USERDEFINED compares the whole type, so the kind is read itself: CAST(''
    # AS varbit), which governance writes ''::bit varying as, is one (polyfill.bits._bit_type).
    return node.is_type(exp.DataType.Type.BIT) or (
        node.this == exp.DataType.Type.USERDEFINED
        and str(node.args.get("kind")).lower() == "varbit"
    )


def empty_bits(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """An empty bit string the statement writes (B'', or '' cast to bit or bit varying), refused by
    name: DuckDB's BIT holds none, and its cast of '' answers the one bit '0'. None for any
    other node."""
    if isinstance(node, exp.BitString):
        empty = node.this == ""
    else:
        empty = (
            isinstance(node, exp.Cast)
            and not isinstance(node, exp.TryCast)
            and _of_bits(node.to)
            and isinstance(node.this, exp.Literal)
            and node.this.is_string
            and node.this.this == ""
        )
    if empty:
        raise Refused(Refusal("0A000", EMPTY_BITS), ruling=True)
    return None


FEATURES += (
    Feature(
        "an empty bit string on duckdb",
        FAMILY,
        "A bit string of no bits.",
        read=Side(
            # Read case-blind (function_macros._grid_mentioned): B'', or '' cast to a bit type.
            rules=(Rule(None, {_DUCKDB: Rewrite(empty_bits, mentions=_EMPTY_BITS_MENTIONED)}),),
            limitations={
                _DUCKDB: (
                    Limitation(
                        "A bit string of one bit or more. An empty one the statement writes raises "
                        f"0A000 ({EMPTY_BITS}): DuckDB's BIT holds at least one bit.",
                        Refusal("0A000", EMPTY_BITS),
                    ),
                )
            },
        ),
    ),
)


def _infinite_difference(name: str, sql_type: str) -> Feature:
    """``name``, the interval between two instants, on DuckDB: PostgreSQL 17 answers an infinite
    interval where either is infinite, which DuckDB holds none of (its subtraction raises its own
    error), so it is refused by name there, as its limitation states."""
    refused = INFINITE_DIFFERENCE.format(name=name)
    # REQ-913: template rule form of constant pieces, authored once per feature
    a, b = (f"CAST(${hole} AS {sql_type})" for hole in "ab")
    # REQ-913: template rule form of constant pieces, authored once per feature
    form = (
        f"CASE WHEN NOT isfinite({a}) OR NOT isfinite({b}) "
        f"THEN {raising('0A000', exp.Literal.string(refused).sql(dialect=_DUCKDB))} "
        f"ELSE {a} - {b} END"
    )
    pattern = f"{name}($a, $b)"

    def difference(node: exp.Expr, dialect: str) -> exp.Expr | None:
        call = trino.called(node)
        if call is None or name not in call[0] or len(call[1]) != 2:  # noqa: PLR2004
            return None
        return graft(replacement(form, _DUCKDB, pattern), {"a": call[1][0], "b": call[1][1]})

    difference.__doc__ = f"{name} on DuckDB: an infinite value's difference refused by name."
    difference.__qualname__ = f"infinite_{name}"
    return Feature(
        f"{name} on duckdb",
        "dates",
        "The interval between two instants.",
        read=Side(
            rules=(Rule(None, {_DUCKDB: Rewrite(difference, mentions=rf"\b{name}\b")}),),
            limitations={
                _DUCKDB: (
                    Limitation(
                        "Of two finite values DuckDB's difference. Of an infinite one, whose "
                        f"difference PostgreSQL 17 answers as an infinite interval, it raises 0A000 "
                        f"({refused}): DuckDB holds no infinite interval."
                    ),
                )
            },
        ),
    )


#: The refusal of an instant's difference where either is infinite.
INFINITE_DIFFERENCE = "{name}() of an infinite value has no form on duckdb"

FEATURES += (
    _infinite_difference("timestamp_mi", "TIMESTAMP"),
    _infinite_difference("timestamptz_mi", "TIMESTAMPTZ"),
)

#: The refusal of age where either instant is infinite.
INFINITE_AGE = "age() of an infinite value has no form on duckdb"
#: An instant DuckDB writes as infinity: its text, which every type the call may hold has (an
#: xid's column among them, which isfinite would not bind).
_INFINITE_TEXT = "CAST({value} AS VARCHAR) IN ('infinity', '-infinity')"


def _age(holes: str) -> tuple[str, str]:
    """age's pattern of ``holes``, and its form: an infinite instant refused by name."""
    # REQ-913: template age's forms of constant pieces, authored once at import
    infinite = " OR ".join(_INFINITE_TEXT.format(value=f"${hole}") for hole in holes)
    # REQ-913: template age's forms of constant pieces, authored once at import
    pattern = f"age({', '.join(f'${hole}' for hole in holes)})"
    # REQ-913: template age's forms of constant pieces, authored once at import
    form = (
        f"CASE WHEN {infinite} "
        f"THEN {raising('0A000', exp.Literal.string(INFINITE_AGE).sql(dialect=_DUCKDB))} "
        f"ELSE {pattern} END"
    )
    return pattern, form


#: age of one instant and of two: its pattern and its form.
_AGES = {1: _age("a"), 2: _age("ab")}


def infinite_age(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """age of one or two instants on DuckDB: PostgreSQL 17 answers an infinite interval where
    either is infinite, which DuckDB holds none of (its own age answers NULL or a wrong interval),
    so it is refused by name there; DuckDB's age answers any other. age of an xid is not this
    row's (pg_functions writes its form)."""
    call = trino.called(node)
    if call is None or "age" not in call[0] or len(call[1]) not in (1, 2):
        return None
    args = call[1]
    if trino.said(args[0]) == "xid":
        return None
    holes = "ab"[: len(args)]
    pattern, form = _AGES[len(args)]
    return graft(replacement(form, _DUCKDB, pattern), dict(zip(holes, args, strict=True)))


FEATURES += (
    Feature(
        "age on duckdb",
        "dates",
        "The interval between two instants, or between midnight today and one, in years, months "
        "and days.",
        read=Side(
            rules=(Rule(None, {_DUCKDB: Rewrite(infinite_age, mentions=r"\bage\b")}),),
            limitations={
                _DUCKDB: (
                    Limitation(
                        "Of finite instants DuckDB's age. Of an infinite one, whose age "
                        "PostgreSQL 17 answers as an infinite interval, it raises 0A000 "
                        f"({INFINITE_AGE}): DuckDB holds no infinite interval.",
                        Refusal("0A000", INFINITE_AGE),
                    ),
                )
            },
        ),
    ),
)

#: The units PostgreSQL's extract answers of an infinite date or timestamp as an infinity of its
#: sign (NonFiniteTimestampTzPart), in each spelling it reads; it answers NULL of any other.
_INFINITE_UNITS = frozenset(
    {
        "y", "yr", "yrs", "year", "years", "dec", "decade", "decades", "decs", "c", "cent",
        "centuries", "century", "mil", "millennia", "millennium", "millenniums", "mils", "j",
        "jd", "julian", "isoyear", "epoch",
    }
)  # fmt: skip
#: The types whose value may be infinite, and a text each reads as its infinity of a sign.
_INFINITE_TYPES = (
    exp.DataType.Type.DATE,
    exp.DataType.Type.TIMESTAMP,
    exp.DataType.Type.TIMESTAMPTZ,
)
_INFINITIES = {"infinity": "Infinity", "+infinity": "Infinity", "-infinity": "-Infinity"}
#: The refusal of extract of an infinite value that is no literal.
INFINITE_EXTRACT = "extract() of an infinite value that is no literal has no form on duckdb"
# REQ-913: template extract's form of constant pieces, authored once at import
_EXTRACT_FORM = (
    "CASE WHEN NOT $v IS NULL AND $e IS NULL "
    f"THEN {raising('0A000', exp.Literal.string(INFINITE_EXTRACT).sql(dialect=_DUCKDB))} "
    "ELSE $e END"
)


def infinite_extract(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """extract (``numeric``) of an infinite date or timestamp on DuckDB, in a unit PostgreSQL
    answers an infinity of its sign: of a literal, that infinity (a double, the one value of the
    call); of any other value, DuckDB's answer, which is NULL of an infinite one, raises 0A000 by
    name there, as no numeric of DuckDB holds an infinity. DuckDB answers NULL in another unit,
    as PostgreSQL does."""
    if not isinstance(node, exp.Extract) or not isinstance(node.this, exp.Var):
        return None
    if node.this.name.lower() not in _INFINITE_UNITS:
        return None
    value = node.expression
    if (
        isinstance(value, exp.Cast)
        and value.to.this in _INFINITE_TYPES
        and isinstance(value.this, exp.Literal)
        and value.this.is_string
    ):
        sign = _INFINITIES.get(value.this.this.strip().lower())
        if sign is None:
            return None  # a finite literal: DuckDB's answer is PostgreSQL's
        return fill("CAST(__sign AS DOUBLE)", _DUCKDB, sign=exp.Literal.string(sign))
    return graft(replacement(_EXTRACT_FORM, _DUCKDB, "f($v, $e)"), {"v": value, "e": node})


FEATURES += (
    Feature(
        "extract on duckdb",
        "dates",
        "A field of a date or a timestamp, as a numeric.",
        read=Side(
            rules=(Rule(None, {_DUCKDB: Rewrite(infinite_extract, mentions=r"\bextract\b")}),),
            limitations={
                _DUCKDB: (
                    Limitation(
                        "Of an infinite date or timestamp, in a unit PostgreSQL answers an "
                        "infinity of its sign (year, decade, century, millennium, julian, isoyear, "
                        "epoch): a literal's is that infinity; any other value's raises 0A000 "
                        f"({INFINITE_EXTRACT}), as no numeric of DuckDB holds an infinity.",
                        Refusal("0A000", INFINITE_EXTRACT),
                    ),
                )
            },
        ),
    ),
)


#: The decimal digits DuckDB's DECIMAL holds.
_MOST_DIGITS = 38
#: The digits of a bigint.
_BIGINT_DIGITS = 19
#: The scale the numeric_mod and int8_sum forms hold (pg_forms_types, pg_forms_type_io).
_FORM_SCALE = 18


#: The refusal of a numeric past DuckDB's DECIMAL (trino_literals.numeric_read's, on DuckDB).
NUMERIC_PAST_DUCKDB = f"{NUMERIC_PAST} {_DUCKDB}"


def _refuse_past_digits(args: list[exp.Expr]) -> None:
    """A numeric text the statement writes of more than 38 digits, which no DECIMAL of DuckDB holds
    (its cast of a numeric of no precision is a DECIMAL(18,3) and raises its conversion error),
    refused by name; PostgreSQL's numeric holds it."""
    for arg in args:
        plain = _plain_text_cast(arg.unnest(), exp.DataType.Type.DECIMAL)
        if plain is None:
            continue
        value = clickhouse._numeric_of_text(plain[1])  # noqa: SLF001 -- numeric_in's one reader
        if value is None or not value.is_finite():
            continue  # its own input's error, or a value no row here reads
        _, digits, exponent = value.as_tuple()
        if max(len(digits), -int(exponent)) > _MOST_DIGITS:
            raise Refused(Refusal("0A000", NUMERIC_PAST_DUCKDB), ruling=True)


def _remainder(dialect: str, a: exp.Expr, b: exp.Expr, scale: int) -> exp.Expr:
    """The remainder of ``a`` by ``b``, each a DECIMAL(38, ``scale``): DuckDB's remainder of two
    decimals of one type is exact. A zero divisor raises PostgreSQL's 22012 by the guard DuckDB's
    every remainder takes (transpile._postgres_semantics_for_duckdb)."""
    form = "CAST(__a AS DECIMAL(__digits, __scale)) % CAST(__b AS DECIMAL(__digits, __scale))"
    return fill(form, dialect, a=a, b=b, digits=_MOST_DIGITS, scale=scale)


def scaled_remainder(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """mod or numeric_mod of two numerics the statement says the scales of, past what DuckDB's
    own holds: the remainder at the larger of the two scales (_remainder). DuckDB's remainder of
    two decimals whose digits together are more than 38 is a double's, and numeric_mod's form
    holds 18 places. Any other keeps its form."""
    if isinstance(node, exp.Mod):  # sqlglot's node of mod(a, b) and of a % b, which are one
        names, args = frozenset({"mod"}), [node.this, node.expression]
    else:
        call = trino.called(node)
        if call is None or "numeric_mod" not in call[0] or len(call[1]) != 2:  # noqa: PLR2004
            return None
        names, args = call
    _refuse_past_digits(list(args))
    said = [_decimal_type(a) for a in args]
    if None in said:
        return None
    typed = [t for t in said if t is not None]
    scale = max(s for _, s in typed)
    whole = max(p - s for p, s in typed)
    if "numeric_mod" in names:
        if scale <= _FORM_SCALE:
            return None
    elif whole + scale <= _MOST_DIGITS:
        return None
    return _remainder(dialect, args[0], args[1], scale)


def scaled_int8_sum(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """int8_sum(numeric, bigint) of a numeric the statement says is of a scale past 18, which the
    form's DECIMAL(38, 18) of the bigint drops: the bigint and the sum at the numeric's scale, a
    DECIMAL(38, scale), exact. Any other keeps the form."""
    call = trino.called(node)
    if call is None or "int8_sum" not in call[0] or len(call[1]) != 2:  # noqa: PLR2004
        return None
    state, value = call[1]
    _refuse_past_digits([state])
    said = _decimal_type(state)
    if said is None or said[1] <= _FORM_SCALE:
        return None
    form = (
        "CASE WHEN __a IS NULL AND __b IS NULL THEN NULL "
        "WHEN __a IS NULL THEN CAST(__b AS DECIMAL(__digits, __scale)) "
        "WHEN __b IS NULL THEN CAST(__a AS DECIMAL(__digits, __scale)) "
        "ELSE CAST(__a AS DECIMAL(__digits, __scale)) + CAST(__b AS DECIMAL(__digits, __scale)) END"
    )
    return fill(form, dialect, a=state, b=value, digits=_MOST_DIGITS, scale=said[1])


_PAST_DIGITS = (
    f"A numeric the statement writes of more than {_MOST_DIGITS} digits, which no DECIMAL of DuckDB "
    f"holds, raises 0A000 ({NUMERIC_PAST_DUCKDB})."
)

FEATURES += (
    Feature(
        "a remainder of a numeric's scale on duckdb",
        FAMILY,
        "mod and numeric_mod of two numerics.",
        read=Side(
            rules=(
                Rule(
                    None,
                    {
                        _DUCKDB: Rewrite(
                            scaled_remainder, mentions=r"\bmod\b|%|\bnumeric_mod\b", first=True
                        )
                    },
                ),
            ),
            limitations={
                _DUCKDB: (
                    Limitation(
                        "Of numerics the statement says the scales of, where DuckDB's own "
                        f"remainder would hold more than {_MOST_DIGITS} digits (numeric_mod: a "
                        f"scale past {_FORM_SCALE}), computed at the larger scale in a "
                        f"DECIMAL({_MOST_DIGITS}, scale). {_PAST_DIGITS}"
                    ),
                )
            },
        ),
    ),
    Feature(
        "int8_sum of a numeric's scale on duckdb",
        FAMILY,
        "A step of a bigint's sum: a numeric plus a bigint.",
        read=Side(
            rules=(
                Rule(
                    None, {_DUCKDB: Rewrite(scaled_int8_sum, mentions=r"\bint8_sum\b", first=True)}
                ),
            ),
            limitations={
                _DUCKDB: (
                    Limitation(
                        f"Of a numeric the statement says is of a scale past {_FORM_SCALE}, the "
                        f"bigint and the sum at that scale in a DECIMAL({_MOST_DIGITS}, scale). "
                        f"{_PAST_DIGITS}"
                    ),
                )
            },
        ),
    ),
)


#: The integer types whose lcm is an integer's (int4lcm; a smallint is read as an integer).
_INTEGER_LCM = frozenset({"smallint", "integer"})
_INTEGER_LARGEST = 2147483647
_LCM_PAST = raising("22003", "'integer out of range'")


def integer_lcm(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """lcm of two integers the statement says are integers or smallints: an integer, and past it
    PostgreSQL's 22003 (int4lcm), where DuckDB's answers the bigint. Any other keeps DuckDB's."""
    call = trino.called(node)
    if call is None or "lcm" not in call[0] or len(call[1]) != 2:  # noqa: PLR2004
        return None
    if not all(function_types.argument_type(a) in _INTEGER_LCM for a in call[1]):
        return None
    # REQ-913: template rule form of constant pieces, authored once per feature
    form = (
        f"CASE WHEN LCM($a, $b) > {_INTEGER_LARGEST} THEN {_LCM_PAST} "
        "ELSE CAST(LCM($a, $b) AS INTEGER) END"
    )
    return graft(replacement(form, dialect, "f($a, $b)"), {"a": call[1][0], "b": call[1][1]})


FEATURES += (
    Feature(
        "an integer's lcm on duckdb",
        FAMILY,
        "The least common multiple of two integers.",
        read=Side(
            rules=(Rule(None, {_DUCKDB: Rewrite(integer_lcm, mentions=r"\blcm\b", first=True)}),),
        ),
    ),
)

#: The family's place in the grid (polyfill.GRID): read before any row reads it as a value.
ORDER = 13
