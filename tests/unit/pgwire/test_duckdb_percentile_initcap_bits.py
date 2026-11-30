# Copyright (c) 2026 Kenneth Stott
# Canary: f718671c-c6b2-4499-b8d2-0b8486cc2c40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PERCENTILE_CONT OF EQUAL INFINITIES, IN_RANGE OF A TIME, AN EMPTY BIT STRING, JSONB_DELETE OF A
2-D TEXT[] AND INITCAP OF A COMBINING MARK ON DUCKDB (REQ-2236): the edge calls the function support
measure had DuckDB answer otherwise than PostgreSQL, through pgwire as a client sends them, beside
values inside the domain.

percentile_cont of doubles interpolates two equal keys as float8_lerp does, so two equal infinities
answer NaN. in_range of a time adds the offset's time without wrapping past midnight
(in_range_time_interval). An empty bit string, which DuckDB's BIT cannot hold (its cast of '' is
'0'), is refused by name. jsonb_delete of a text[] of two dimensions raises 2202E. initcap starts a
word after any character that is not a letter or a digit, a combining mark among them."""

# Requirements: REQ-2236
# ruff: noqa: F811 -- the fixtures are conn and pgwire of the module they are imported from

from __future__ import annotations

from typing import Any

import pytest
from psycopg import pq

from tests.unit.pgwire.test_type_conversions import conn, pgwire  # noqa: F401


def _call(name: str, *args: str) -> str:
    return f'SELECT pg_catalog."{name}"({", ".join(args)}) AS v'


def _percentile(fraction: str, *keys: str, desc: bool = False) -> str:
    rows = ", ".join(f"({key}::double precision)" for key in keys)
    order = " DESC" if desc else ""
    return (
        f'SELECT pg_catalog."percentile_cont"({fraction}) WITHIN GROUP (ORDER BY c1{order}) AS v '
        f"FROM (VALUES {rows}) AS t(c1)"
    )


_NEG_INF = "'-Infinity'"
_COMBINING = "été"


def _time_in_range(value: str, base: str, offset: str, subtract: bool, less: bool) -> str:
    return _call(
        "in_range",
        f"'{value}'::time",
        f"'{base}'::time",
        f"'{offset}'::interval",
        str(subtract).lower(),
        str(less).lower(),
    )


#: statement -> the text PostgreSQL answers (None: NULL).
ANSWERED: dict[str, str | None] = {
    # the measure's wrong answers
    _percentile("0.25::double precision", _NEG_INF, _NEG_INF): "NaN",
    _percentile("'{0.25,0.5}'::double precision[]", _NEG_INF, _NEG_INF): "{NaN,NaN}",
    _call("initcap", f"'{_COMBINING}'::text"): "ÉTé",
    _time_in_range("24:00:00", "24:00:00", "00:00:00", True, True): "t",
    _time_in_range("01:00:00", "00:30:00", "1 hour", True, True): "f",
    _time_in_range("23:00:00", "23:30:00", "1 hour", False, False): "f",
    # inside the domain
    _percentile("0.25::double precision", "0.5", "(-2.25)", "100"): "-0.875",
    _percentile("0.25::double precision", "0.5", "(-2.25)", "100", desc=True): "50.25",
    _percentile("'{0.25,0.5}'::double precision[]", "0.5", "(-2.25)", "100"): "{-0.875,0.5}",
    _percentile("0::double precision", _NEG_INF, _NEG_INF): "-Infinity",
    _percentile("0.5::double precision", _NEG_INF, "'Infinity'"): "NaN",
    _percentile("0.5::double precision", "NULL"): None,
    _call("initcap", "'hELLO wORLD-x1y'::text"): "Hello World-X1y",
    _call("initcap", "'élan vital'::text"): "Élan Vital",
    _call("initcap", "''::text"): "",
    _call("initcap", "NULL::text"): None,
    _time_in_range("00:00:00", "00:00:00", "00:00:00", True, True): "t",
    _time_in_range("23:59:59.999999", "23:59:59.999999", "178956970 years", True, True): "t",
    _time_in_range("01:00:00", "00:30:00", "1 hour", False, True): "t",
    _time_in_range("23:00:00", "23:30:00", "1 hour", True, False): "t",
    _call("varbit", "'1011'::bit varying", "3::integer", "true::boolean"): "101",
    _call("varbit", "NULL::bit varying", "3::integer", "true::boolean"): None,
    _call("jsonb_delete", '\'{"a": 1, "b": 2, "c": 3}\'::jsonb', "VARIADIC '{a,c}'::text[]"): (
        '{"b": 2}'
    ),
}

_EMPTY_BITS = ("0A000", "an empty bit string has no form on duckdb")

#: statement -> the SQLSTATE and message it raises.
RAISED: dict[str, tuple[str, str]] = {
    # the measure's wrong answers
    _call("jsonb_delete", '\'{"a": 1, "b": [1, 2]}\'::jsonb', "VARIADIC '{{a,b},{c,d}}'::text[]"): (
        "2202E",
        "wrong number of array subscripts",
    ),
    _call("varbit", "''::bit varying", "3::integer", "true::boolean"): _EMPTY_BITS,
    # inside the domain
    "SELECT ''::bit varying AS v": _EMPTY_BITS,
    "SELECT B'' AS v": _EMPTY_BITS,
    _call("bitcat", "''::bit varying", "'1'::bit varying"): _EMPTY_BITS,
    _time_in_range("01:00:00", "02:00:00", "-00:00:00.000001", True, True): (
        "22013",
        "invalid preceding or following size in window function",
    ),
}


def _result(conn: Any, sql: str) -> Any:
    return conn.conn.pgconn.exec_params(f"{sql} LIMIT 1001".encode(), [], result_format=0)


def _field(res: Any, field: pq.DiagnosticField) -> str:
    return (res.error_field(field) or b"").decode()


@pytest.mark.parametrize(("sql", "answer"), list(ANSWERED.items()), ids=list(ANSWERED))
def test_a_call_answers_as_postgresql_answers_it(conn: Any, sql: str, answer: str | None):
    res = _result(conn, sql)
    assert res.status == pq.ExecStatus.TUPLES_OK, (
        f"raised {_field(res, pq.DiagnosticField.MESSAGE_PRIMARY)}"
    )
    got = res.get_value(0, 0)
    assert (None if got is None else got.decode()) == answer


@pytest.mark.parametrize(("sql", "raised"), list(RAISED.items()), ids=list(RAISED))
def test_a_call_raises_as_postgresql_does_or_by_name(conn: Any, sql: str, raised: tuple[str, str]):
    res = _result(conn, sql)
    assert res.status == pq.ExecStatus.FATAL_ERROR, f"answered {res.get_value(0, 0)!r}"
    said = (
        _field(res, pq.DiagnosticField.SQLSTATE),
        _field(res, pq.DiagnosticField.MESSAGE_PRIMARY),
    )
    assert said == raised
