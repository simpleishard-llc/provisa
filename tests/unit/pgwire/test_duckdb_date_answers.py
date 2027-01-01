# Copyright (c) 2026 Kenneth Stott
# Canary: 7ee4e2b2-7560-47e2-a096-d6113cda0ec0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""THE DATE FAMILY'S WRONG ANSWERS ON DUCKDB (REQ-2236): the statements the function support run
46126662748 had DuckDB answer otherwise than PostgreSQL, through pgwire as a client sends them.
extract of an infinite date or timestamp is an infinity of its sign in a unit PostgreSQL answers so
(NonFiniteTimestampTzPart) and NULL in any other; a number times an interval rounds its
microseconds half to even, as timestamp.c's rint does; age of an infinite instant, whose answer
PostgreSQL 17 gives as an infinite interval DuckDB holds none of, raises the 0A000 its grid row
states, as extract's does of an infinite value that is no literal (no numeric of DuckDB holds an
infinity). Each answer PostgreSQL 17's in a session of TimeZone UTC."""

# Requirements: REQ-2236

# ruff: noqa: F811 -- the fixtures are conn and pgwire of the module they are imported from
from __future__ import annotations

from typing import Any

import duckdb
import pytest
from psycopg import pq

from provisa.core.pg_error import END, MARK, from_engine

from provisa.transpiler.polyfill.duckdb_literals import INFINITE_AGE, INFINITE_EXTRACT
from tests.unit.pgwire.test_type_conversions import conn, pgwire  # noqa: F401

_AT = "'2024-06-15 12:30:45'::timestamp without time zone"
_ATZ = "'2024-06-15 12:30:45+00'::timestamp with time zone"
_TS_INF = "'infinity'::timestamp without time zone"
_TS_NINF = "'-infinity'::timestamp without time zone"
_TZ_INF = "'infinity'::timestamp with time zone"
_TZ_NINF = "'-infinity'::timestamp with time zone"


#: sum of an interval column of the rows given.
_SUM_OF = 'SELECT pg_catalog."sum"(c1) AS v FROM (VALUES {}) AS t(c1)'


def _call(name: str, *args: str) -> str:
    return f'SELECT pg_catalog."{name}"({", ".join(args)}) AS v'


#: statement -> the text PostgreSQL 17 answers (None: NULL).
ANSWERED: dict[str, str | None] = {
    _call("extract", "'year'::text", "'infinity'::date"): "Infinity",
    _call("extract", "'year'::text", "'-infinity'::date"): "-Infinity",
    _call("extract", "'year'::text", _TZ_INF): "Infinity",
    _call("extract", "'year'::text", _TZ_NINF): "-Infinity",
    _call("extract", "'year'::text", _TS_INF): "Infinity",
    _call("extract", "'year'::text", _TS_NINF): "-Infinity",
    _call("extract", "'epoch'::text", _TS_NINF): "-Infinity",
    _call("extract", "'month'::text", _TS_INF): None,
    "SELECT EXTRACT(YEAR FROM 'infinity'::date) AS v": "Infinity",
    "SELECT EXTRACT(CENTURY FROM '-infinity'::timestamp) AS v": "-Infinity",
    _call("extract", "'year'::text", _AT): "2024",
    _call("date_part", "'year'::text", _AT): "2024",
    _call("extract", "'year'::text", "'4713-01-01 00:00:00+00 BC'::timestamp with time zone"): (
        "-4713"
    ),
    _call("mul_d_interval", "0.5::double precision", "'-00:00:00.000001'::interval"): "00:00:00",
    _call("mul_d_interval", "0.5::double precision", "'00:00:00.000001'::interval"): "00:00:00",
    _call("mul_d_interval", "1.5::double precision", "'00:00:00.000001'::interval"): (
        "00:00:00.000002"
    ),
    _call("mul_d_interval", "2.5::double precision", "'00:00:00.000001'::interval"): (
        "00:00:00.000002"
    ),
    _call("interval_mul", "'-00:00:00.000001'::interval", "0.5::double precision"): "00:00:00",
    _call("interval_div", "'00:00:00.000001'::interval", "2::double precision"): "00:00:00",
    _call("mul_d_interval", "0.5::double precision", "'1 day 02:03:04'::interval"): "13:01:32",
    _call("age", _AT, "'2020-01-01 00:00:00'::timestamp without time zone"): (
        "4 years 5 mons 14 days 12:30:45"
    ),
    _SUM_OF.format("('178956970 years'::interval), ('-1 year'::interval)"): "178956969 years",
    _SUM_OF.format("('1 day'::interval), ('25:00:00'::interval)"): "1 day 25:00:00",
}

#: statement -> the SQLSTATE and message it raises.
RAISED: dict[str, tuple[str, str]] = {
    _call("age", _TZ_INF): ("0A000", INFINITE_AGE),
    _call("age", _TZ_NINF): ("0A000", INFINITE_AGE),
    _call("age", _TZ_INF, _ATZ): ("0A000", INFINITE_AGE),
    _call("age", _ATZ, _TZ_INF): ("0A000", INFINITE_AGE),
    _call("age", _TS_INF): ("0A000", INFINITE_AGE),
    _call("age", _TS_NINF): ("0A000", INFINITE_AGE),
    _call("age", _TS_INF, _AT): ("0A000", INFINITE_AGE),
    _call("age", _AT, _TS_INF): ("0A000", INFINITE_AGE),
    # Of a value that is no literal, extract's infinity is refused by name: no numeric of
    # DuckDB holds one.
    "SELECT EXTRACT(YEAR FROM d) AS v FROM (VALUES ('infinity'::date)) AS t(d)": (
        "0A000",
        INFINITE_EXTRACT,
    ),
}


def _result(conn: Any, sql: str) -> Any:
    return conn.conn.pgconn.exec_params(f"{sql} LIMIT 1001".encode(), [], result_format=0)


def _field(res: Any, field: pq.DiagnosticField) -> str:
    return (res.error_field(field) or b"").decode()


@pytest.mark.parametrize(("sql", "answer"), list(ANSWERED.items()), ids=list(ANSWERED))
def test_a_date_call_answers_as_postgresql_answers_it(conn: Any, sql: str, answer: str | None):
    res = _result(conn, sql)
    assert res.status == pq.ExecStatus.TUPLES_OK, (
        f"raised {_field(res, pq.DiagnosticField.MESSAGE_PRIMARY)}"
    )
    got = res.get_value(0, 0)
    assert (None if got is None else got.decode()) == answer


@pytest.mark.parametrize(("sql", "raised"), list(RAISED.items()), ids=list(RAISED))
def test_an_infinite_instant_raises_its_stated_error(conn: Any, sql: str, raised: tuple[str, str]):
    res = _result(conn, sql)
    assert res.status == pq.ExecStatus.FATAL_ERROR, "answered where it raises"
    said = (
        _field(res, pq.DiagnosticField.SQLSTATE),
        _field(res, pq.DiagnosticField.MESSAGE_PRIMARY),
    )
    assert said == raised


#: statement -> the SQLSTATE and message PostgreSQL 17 raises: a sum past an interval's fields
#: (finite_interval_pl), and an infinite factor's product, PostgreSQL 17's infinite interval, which
#: DuckDB holds none of (refused by name).
OUT_OF_RANGE: dict[str, tuple[str, str]] = {
    _SUM_OF.format("('178956970 years'::interval), ('178956970 years'::interval)"): (
        "22008",
        "interval out of range",
    ),
    _SUM_OF.format("('-178956970 years'::interval), ('-178956970 years'::interval)"): (
        "22008",
        "interval out of range",
    ),
    _SUM_OF.format("('2147483647 days'::interval), ('1 day'::interval)"): (
        "22008",
        "interval out of range",
    ),
    _call("interval_mul", "'1 day 02:03:04'::interval", "'-Infinity'::double precision"): (
        "0A000",
        "interval_mul does not read this value",
    ),
    _call("mul_d_interval", "'-Infinity'::double precision", "'1 day 02:03:04'::interval"): (
        "0A000",
        "interval_mul does not read this value",
    ),
}


@pytest.mark.parametrize(("sql", "raised"), list(OUT_OF_RANGE.items()), ids=list(OUT_OF_RANGE))
def test_an_interval_past_its_fields_raises_as_postgresql_does(
    conn: Any, sql: str, raised: tuple[str, str]
):
    res = _result(conn, sql)
    assert res.status == pq.ExecStatus.FATAL_ERROR, "answered where it raises"
    said = (
        _field(res, pq.DiagnosticField.SQLSTATE),
        _field(res, pq.DiagnosticField.MESSAGE_PRIMARY),
    )
    assert said == raised


def test_a_mark_in_the_column_duckdb_echoes_is_no_raise():
    """DuckDB's conversion error writes the expression it cast after "when casting from source
    column": a raising call inside that expression is its text, not what was raised."""
    echoed = duckdb.ConversionException(
        "Conversion Error: Type INT128 with value 4294967280 can't be cast because the value is "
        "out of range for the destination type INT32 when casting from source column "
        f'sum((CASE WHEN (c1 IS NULL) THEN (CAST("error"(\'{MARK} 0A000: extract() of '
        f"an infinite value that is no literal has no form on duckdb{END}') AS BIGINT)) ELSE 1 END))"
    )
    assert from_engine(echoed) is None
