# Copyright (c) 2026 Kenneth Stott
# Canary: 7ccc0661-2e71-4996-a4b3-2edb0e5d8ada
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A NUMERIC PAST 38 DIGITS IN INT8_SUM, MOD AND NUMERIC_MOD, AND AN EMPTY BIT STRING AS GOVERNANCE
WRITES IT, ON DUCKDB (REQ-2236): the edge calls of the function support measure (run 46338523532).

int8_sum, mod and numeric_mod of a literal numeric of more than 38 digits raised DuckDB's conversion
error (the literal cast to its DECIMAL(18,3)); DuckDB's DECIMAL holds 38 digits, so the call is
refused by name (0A000), as the rows' limitation states. An empty bit string cast to varbit, the
form governance writes ''::bit varying in (CAST('' AS varbit)), was held as text and answered '0'
through varbit(); it is refused by name as ''::bit varying is."""

# Requirements: REQ-2236
# ruff: noqa: F811 -- the fixtures are conn and pgwire of the module they are imported from

from __future__ import annotations

from typing import Any

import pytest
from psycopg import pq

from tests.unit.pgwire.test_type_conversions import conn, pgwire  # noqa: F401

_WIDE = "'123456789012345678901234567890.123456789012345678901234567890'::numeric"
_PAST = ("0A000", "numeric_in() of a value of more than 38 digits has no exact form on duckdb")
_EMPTY_BITS = ("0A000", "an empty bit string has no form on duckdb")


def _call(name: str, *args: str) -> str:
    return f'SELECT pg_catalog."{name}"({", ".join(args)}) AS v'


#: statement -> the text PostgreSQL answers (None: NULL).
ANSWERED: dict[str, str | None] = {
    _call(
        "int8_sum", "'-0.000000000000000000001'::numeric", "3::bigint"
    ): "2.999999999999999999999",
    _call("mod", "2.5::numeric", "'-0.000000000000000000001'::numeric"): "0.000000000000000000000",
    _call("mod", "7.5::numeric", "2::numeric"): "1.5",
    _call("numeric_mod", "7.5::numeric", "2::numeric"): "1.5",
    _call("varbit", "CAST('1011' AS varbit)", "3::integer", "true::boolean"): "101",
}

#: statement -> the SQLSTATE and message it raises.
RAISED: dict[str, tuple[str, str]] = {
    # the measure's engine errors
    _call("int8_sum", _WIDE, "3::bigint"): _PAST,
    _call("mod", _WIDE, "2.5::numeric"): _PAST,
    _call("mod", "2.5::numeric", _WIDE): _PAST,
    _call("numeric_mod", _WIDE, "2.5::numeric"): _PAST,
    _call("numeric_mod", "2.5::numeric", _WIDE): _PAST,
    # the measure's wrong answer, as governance writes the statement
    _call("varbit", "CAST('' AS varbit)", "CAST(3 AS INT)", "CAST(TRUE AS BOOLEAN)"): _EMPTY_BITS,
    "SELECT CAST('' AS varbit) AS v": _EMPTY_BITS,
    "SELECT CAST('' AS VARBIT(3)) AS v": _EMPTY_BITS,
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
def test_a_call_raises_by_name_as_its_row_states(conn: Any, sql: str, raised: tuple[str, str]):
    res = _result(conn, sql)
    assert res.status == pq.ExecStatus.FATAL_ERROR, f"answered {res.get_value(0, 0)!r}"
    said = (
        _field(res, pq.DiagnosticField.SQLSTATE),
        _field(res, pq.DiagnosticField.MESSAGE_PRIMARY),
    )
    assert said == raised
