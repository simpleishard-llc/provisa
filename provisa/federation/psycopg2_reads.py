# Copyright (c) 2026 Kenneth Stott
# Canary: 4d9d75eb-b105-4730-b952-35f5b5bf2753
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How psycopg2 reads a PostgreSQL value (REQ-2171): as the IR value it is, where psycopg2's own
reader gives another. An interval lost its months, a JSON value its digits, money was its display
text, and a date or timestamp Python's calendar does not hold failed the read or answered
9999-12-31 for ``infinity``.

The PostgreSQL engine's reads take :func:`read_as_held`, as do those of an engine reached by a
SQLAlchemy URL over psycopg2 (drivers.postgresql's loaders are the same for a source read through
psycopg, and for a read the PostgreSQL engine lends a connection, REQ-2404)."""

# Requirements: REQ-1867, REQ-2167, REQ-2171

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

import psycopg2
import psycopg2.extensions

from provisa.core.ir_types import (
    calendar_text,
    infinite_date,
    infinite_timestamp,
    interval_value,
)
from provisa.core.pg_money import cash_in
from provisa.core.pg_range import RANGE_TYPES
from provisa.transpiler.pg_type_literals import interval_fields

#: REQ-2171: the types psycopg2 reads into an object whose str() is not PostgreSQL's text form: a
#: range (its Range's bounds in Python's repr), and xml[], which it leaves as the array's text.
_RANGE_OIDS = tuple(oid for r in RANGE_TYPES.values() for oid in (r.oid, r.multirange_oid))
_RANGES_AS_TEXT = psycopg2.extensions.new_type(_RANGE_OIDS, "PG_RANGE_TEXT", lambda text, _: text)
_XML_ARRAY = psycopg2.extensions.new_array_type((143,), "XML_ARRAY", psycopg2.STRING)
#: REQ-1867: json (114) and jsonb (3802) as the text PostgreSQL wrote, as the DuckDB and ADBC
#: reads and the DIRECT driver give them. psycopg2 parses them, and a value parsed here is
#: misread downstream: a jsonb string "5" reads back as the number 5, a number loses its digits
#: past a float, and pgwire and Flight write the parse instead of PostgreSQL's text.
_JSON_AS_TEXT = psycopg2.extensions.new_type((114, 3802), "PG_JSON_TEXT", lambda text, _: text)
_JSON_ARRAY = psycopg2.extensions.new_array_type((199, 3807), "PG_JSON_ARRAY", _JSON_AS_TEXT)


def _written(text: str | bytes) -> str:
    return text.decode() if isinstance(text, bytes) else text


def _interval(text: str | bytes | None, _cur: Any) -> Any:  # noqa: ANN401 -- timedelta | relativedelta
    """An interval as the IR interval it is (ir_types.interval_value), REQ-2167: psycopg2 reads
    one as a timedelta, a month thirty days, so ``3 mons`` answered ``90 days``. Text in the
    ``postgres`` IntervalStyle, which the engine's connections write; any other is refused."""
    if text is None:
        return None
    written = _written(text)
    fields = interval_fields(written)
    if fields is None:
        raise psycopg2.DataError(f"can't read interval {written!r}")
    return interval_value(*fields)


_INTERVAL = psycopg2.extensions.new_type((1186,), "PG_INTERVAL", _interval)
_INTERVAL_ARRAY = psycopg2.extensions.new_array_type((1187,), "PG_INTERVAL_ARRAY", _INTERVAL)


def _bounded(caster: Any) -> Any:
    """``caster``, an array type's reader, leaving an array whose lower bounds are not 1 as the text
    PostgreSQL writes of it ("[1:1][2:3]={...}"), which it refuses ("array does not start with
    '{'") and which no list says."""

    def read(text: str | bytes | None, cur: Any) -> Any:
        return text if isinstance(text, str) and text.startswith("[") else caster(text, cur)

    return psycopg2.extensions.new_type(caster.values, f"{caster.name}_BOUNDED", read)


_BOUNDED_ARRAYS = tuple(
    _bounded(caster)
    for caster in {
        id(c): c for c in psycopg2.extensions.string_types.values() if c.name.endswith("ARRAY")
    }.values()
)


def _money(text: str | bytes | None, _cur: Any) -> Decimal | None:
    """money's text, as PostgreSQL writes it, as its numeric value: every JSON surface writes
    money as its number (REQ-2171, amended 2026-11-29)."""
    return None if text is None else Decimal(cash_in(_written(text))).scaleb(-2)


_MONEY = psycopg2.extensions.new_type((790,), "PG_MONEY", _money)


def read_as_postgresql_writes(scope: Any) -> None:
    """``scope``, a cursor or a connection, reading a value as PostgreSQL's own text of it, where
    psycopg2 would not, and money as its number, as the DIRECT driver reads it (REQ-2320: the row
    answers the same number by either path)."""
    for bounded in _BOUNDED_ARRAYS:
        psycopg2.extensions.register_type(bounded, scope)
    psycopg2.extensions.register_type(_RANGES_AS_TEXT, scope)
    psycopg2.extensions.register_type(_XML_ARRAY, scope)
    psycopg2.extensions.register_type(_JSON_AS_TEXT, scope)
    psycopg2.extensions.register_type(_JSON_ARRAY, scope)
    psycopg2.extensions.register_type(_INTERVAL, scope)
    psycopg2.extensions.register_type(_MONEY, scope)
    # After the bounded arrays, so it takes 1187 from theirs: an interval[] with its own bounds
    # is not read as one on this engine; its elements are each read as an interval.
    psycopg2.extensions.register_type(_INTERVAL_ARRAY, scope)


_FRACTION_ZEROS = re.compile(r"(?:(\.\d*?[1-9])|\.)0+(?!\d)")


def _without_fraction_zeros(stamp: str) -> str:
    """``stamp``, a timestamp's text, with no zero at the end of its fraction, as PostgreSQL writes
    it; Redshift writes 03.50."""
    return _FRACTION_ZEROS.sub(r"\1", stamp)


#: The last year PostgreSQL's dates reach (5874897-12-31).
_LAST_YEAR = 5874897

#: PostgreSQL's two infinite dates and timestamps, by their text, as the sign ir_types gives them.
_INFINITY_SIGN = {"infinity": 1, "-infinity": -1}


def _calendar(oid: int, name: str, plain: Any, infinite: Any) -> Any:
    """``plain``, psycopg2's reader of a date or timestamp type, with the values Python's calendar
    does not hold: an infinity the IR's (``infinite`` of its sign), a BC one or one past year 9999
    (its date longer than YYYY-MM-DD) the text PostgreSQL writes of it. One past PostgreSQL's own
    last is refused as PostgreSQL refuses it: Greenplum's date arithmetic overflows into one."""

    def read(text: str | bytes | None, cur: Any) -> Any:
        if text is None:
            return None
        written = _written(text)
        if sign := _INFINITY_SIGN.get(written):
            return infinite(sign)
        if written.endswith(" BC") or len(written.split(" ", 1)[0]) > 10:
            if int(written.split("-", 1)[0]) > _LAST_YEAR:
                raise psycopg2.DataError("date out of range")
            return calendar_text(_without_fraction_zeros(written))
        return plain(text, cur)

    return psycopg2.extensions.new_type((oid,), name, read)


def _time(text: str | bytes | None, cur: Any) -> Any:
    """A time of day, with a zone or without, as psycopg2 reads it, but ``24:00:00``, which
    Python's time does not hold, as its text."""
    if text is not None and _written(text).startswith("24:"):
        return _written(text)
    return psycopg2.extensions.PYTIME(text, cur)


_TEMPORAL = (
    _calendar(1082, "PG_DATE", psycopg2.extensions.PYDATE, infinite_date),
    _calendar(
        1114,
        "PG_TIMESTAMP",
        psycopg2.extensions.PYDATETIME,
        lambda sign: infinite_timestamp(sign, aware=False),
    ),
    _calendar(
        1184,
        "PG_TIMESTAMPTZ",
        psycopg2.extensions.PYDATETIMETZ,
        lambda sign: infinite_timestamp(sign, aware=True),
    ),
    psycopg2.extensions.new_type((1083, 1266), "PG_TIME", _time),
)


def read_as_held(con: Any) -> None:
    """``con`` reading every value as the IR value it is: :func:`read_as_postgresql_writes`,
    and every date and time PostgreSQL holds."""
    read_as_postgresql_writes(con)
    for caster in _TEMPORAL:
        psycopg2.extensions.register_type(caster, con)
