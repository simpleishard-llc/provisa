# Copyright (c) 2026 Kenneth Stott
# Canary: d0c4be68-1bb3-444e-b9bf-12df10ecd19e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REGEXP_COUNT OF AN EMPTY MATCH AND THE REMAINDER AND SUM OF A NUMERIC OF A SCALE PAST 18 ON
DUCKDB (REQ-2236): the statements the function support run 46225372387 had DuckDB answer otherwise
than PostgreSQL, through pgwire as a client sends them, beside values inside the domain.
regexp_count counts an empty match, as PostgreSQL does, and none from a start past the text's end
and the place after it; a literal text of flags is read. mod, numeric_mod and int8_sum of a numeric
of a scale past 18 are exact at the larger scale of their operands, where DuckDB's remainder of two
decimals of more than 38 digits together was a double's, and numeric_mod's and int8_sum's forms
held 18 places. lcm of two integers past an integer raises 22003, where DuckDB's answers a
bigint. array_to_string of an array of NULLs only is the empty text, where DuckDB's answers NULL,
and of an array of more than one dimension joins every element, where DuckDB's joined the
sub-arrays' texts.
Each answer PostgreSQL's, compared as a number, as the measure compares a
numeric (its number-value rule)."""

# Requirements: REQ-2236
# ruff: noqa: F811 -- the fixtures are conn and pgwire of the module they are imported from

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from psycopg import pq

from tests.unit.pgwire.test_type_conversions import conn, pgwire  # noqa: F401

_TINY = "'-0.000000000000000000001'::numeric"


def _call(name: str, *args: str) -> str:
    return f'SELECT pg_catalog."{name}"({", ".join(args)}) AS v'


#: statement -> the number PostgreSQL answers, as its text.
ANSWERED: dict[str, str] = {
    # run 46225372387's wrong answers
    _call("regexp_count", "'abc'::text", "''::text"): "4",
    _call("regexp_count", "'abc'::text", "''::text", "3::integer"): "2",
    _call("regexp_count", "'abc'::text", "''::text", "1::integer", "'i'::text"): "4",
    _call("mod", "2.5::numeric", _TINY): "0.000000000000000000000",
    _call("numeric_mod", _TINY, "2.5::numeric"): "-0.000000000000000000001",
    _call("int8_sum", _TINY, "3::bigint"): "2.999999999999999999999",
    # inside the domain
    _call("regexp_count", "'abc'::text", "''::text", "4::integer"): "1",
    _call("regexp_count", "'abc'::text", "''::text", "5::integer"): "0",
    _call("regexp_count", "'abc'::text", "'b'::text", "9::integer"): "0",
    _call("regexp_count", "'baaac'::text", "'a*'::text"): "4",
    _call("regexp_count", "'ABC'::text", "'b'::text", "1::integer", "'i'::text"): "1",
    _call("regexp_count", "'abcb'::text", "'b'::text", "3::integer"): "1",
    _call("mod", "10.5::numeric", "3::numeric"): "1.5",
    _call(
        "mod", "'0.0000000000000000000007'::numeric", "'0.0000000000000000000003'::numeric"
    ): "0.0000000000000000000001",
    _call("numeric_mod", "7.25::numeric", "2::numeric"): "1.25",
    _call("numeric_mod", "2.5::numeric", _TINY): "0.000000000000000000000",
    _call("int8_sum", "1.5::numeric", "3::bigint"): "4.5",
    _call("int8_sum", "NULL::numeric", "3::bigint"): "3",
    _call("lcm", "'-4'::integer", "6::integer"): "12",
    _call("lcm", "0::integer", "6::integer"): "0",
    _call("lcm", "'2147483647'::integer", "1::integer"): "2147483647",
}

#: statement -> the SQLSTATE and message it raises, as PostgreSQL does.
RAISED: dict[str, tuple[str, str]] = {
    _call("mod", "2.5::numeric", "'0.000000000000000000000'::numeric"): (
        "22012",
        "division by zero",
    ),
    _call("numeric_mod", _TINY, "'0.000000000000000000000'::numeric"): (
        "22012",
        "division by zero",
    ),
    # run 46225372387's wrong answer: an integer's lcm past the type (int4lcm)
    _call("lcm", "'-2147483648'::integer", "3::integer"): ("22003", "integer out of range"),
    _call("lcm", "'-2147483648'::integer", "1::integer"): ("22003", "integer out of range"),
}


def _result(conn: Any, sql: str) -> Any:
    return conn.conn.pgconn.exec_params(f"{sql} LIMIT 1001".encode(), [], result_format=0)


def _field(res: Any, field: pq.DiagnosticField) -> str:
    return (res.error_field(field) or b"").decode()


@pytest.mark.parametrize(("sql", "answer"), list(ANSWERED.items()), ids=list(ANSWERED))
def test_a_call_answers_as_postgresql_answers_it(conn: Any, sql: str, answer: str):
    res = _result(conn, sql)
    assert res.status == pq.ExecStatus.TUPLES_OK, (
        f"raised {_field(res, pq.DiagnosticField.MESSAGE_PRIMARY)}"
    )
    got = res.get_value(0, 0)
    assert got is not None
    assert Decimal(got.decode()) == Decimal(answer), got.decode()


@pytest.mark.parametrize(("sql", "raised"), list(RAISED.items()), ids=list(RAISED))
def test_a_call_raises_as_postgresql_does(conn: Any, sql: str, raised: tuple[str, str]):
    res = _result(conn, sql)
    assert res.status == pq.ExecStatus.FATAL_ERROR, "answered where it raises"
    said = (
        _field(res, pq.DiagnosticField.SQLSTATE),
        _field(res, pq.DiagnosticField.MESSAGE_PRIMARY),
    )
    assert said == raised


_NULLS = "'{NULL}'::integer[]"

#: statement -> the text PostgreSQL answers (None: NULL).
JOINED: dict[str, str | None] = {
    # run 46225372387's wrong answer
    _call("array_to_string", _NULLS, "'abc'::text"): "",
    # inside the domain
    _call("array_to_string", "'{1,NULL,2}'::integer[]", "','::text"): "1,2",
    _call("array_to_string", _NULLS, "'abc'::text", "'*'::text"): "*",
    _call("array_to_string", "'{}'::integer[]", "','::text"): "",
    _call("array_to_string", "NULL::integer[]", "','::text"): None,
    # run 46307805647's wrong answer: an array of two dimensions joins every element
    _call("array_to_string", "'{{1,2},{3,4}}'::integer[]", "'abc'::text"): "1abc2abc3abc4",
    _call("array_to_string", "'{{1,NULL},{3,4}}'::integer[]", "','::text"): "1,3,4",
    _call("array_to_string", "'{{1,NULL},{3,4}}'::integer[]", "','::text", "'*'::text"): "1,*,3,4",
    _call("array_to_string", "'{{{1,2}},{{3,4}}}'::integer[]", "'-'::text"): "1-2-3-4",
}


@pytest.mark.parametrize(("sql", "answer"), list(JOINED.items()), ids=list(JOINED))
def test_an_array_joins_as_postgresql_joins_it(conn: Any, sql: str, answer: str | None):
    res = _result(conn, sql)
    assert res.status == pq.ExecStatus.TUPLES_OK, (
        f"raised {_field(res, pq.DiagnosticField.MESSAGE_PRIMARY)}"
    )
    got = res.get_value(0, 0)
    assert (None if got is None else got.decode()) == answer
