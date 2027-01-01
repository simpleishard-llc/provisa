# Copyright (c) 2026 Kenneth Stott
# Canary: c2159f6c-469f-4241-9a61-9ab1be4cfadb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Functions of an array of ranges or of an int2vector that a column holds, on DuckDB through a real
pgwire server (the functions conformance run's column calls): DuckDB has neither type. Each answer
is what PostgreSQL 16.11 gave the same statement, recorded and not derived."""

# Requirements: REQ-2167, REQ-2171, REQ-2236
# ruff: noqa: F811 -- the fixtures are conn and pgwire of the module they are imported from

from __future__ import annotations

from typing import Any

import pytest
from psycopg import pq

from tests.unit.pgwire.test_type_conversions import conn, pgwire  # noqa: F401

BYTEA = 17
INT4MULTIRANGE, NUMMULTIRANGE, TSMULTIRANGE = 4451, 4532, 4533
TSTZMULTIRANGE, DATEMULTIRANGE, INT8MULTIRANGE = 4534, 4535, 4536

#: One sample of each vector: its length, a zero lower bound and its int2 elements.
_VECTOR = r"\x000000010000000000000015"

#: (statement, PostgreSQL's result type, its rows' text)
ANSWERS: list[tuple[str, int, list[str | None]]] = [
    (
        'SELECT pg_catalog."datemultirange"(VARIADIC c1) AS v FROM (VALUES '
        """(1, '{"[2024-01-01,2024-02-01)","[2024-03-01,2024-04-01)"}'::daterange[]), """
        "(2, '{}'::daterange[]), (3, NULL::daterange[]), "
        """(4, '{"[2024-03-01,2024-04-01]","(,2024-03-05)",empty}'::daterange[])) """
        "AS t(id, c1) ORDER BY id",
        DATEMULTIRANGE,
        ["{[2024-01-01,2024-02-01),[2024-03-01,2024-04-01)}", "{}", None, "{(,2024-04-02)}"],
    ),
    (
        'SELECT pg_catalog."int4multirange"(VARIADIC c1) AS v FROM (VALUES '
        """(1, '{"[1,5)","[7,9)"}'::int4range[]), (2, '{}'::int4range[]), """
        """(3, NULL::int4range[]), (4, '{"[7,9]","(3,8)"}'::int4range[])) """
        "AS t(id, c1) ORDER BY id",
        INT4MULTIRANGE,
        ["{[1,5),[7,9)}", "{}", None, "{[4,10)}"],
    ),
    (
        'SELECT pg_catalog."int8multirange"(VARIADIC c1) AS v FROM (VALUES '
        """(1, '{"[9007199254740993,9007199254740995)","(,3]"}'::int8range[])) """
        "AS t(id, c1) WHERE id = 1",
        INT8MULTIRANGE,
        ["{(,4),[9007199254740993,9007199254740995)}"],
    ),
    (
        'SELECT pg_catalog."nummultirange"(VARIADIC c1) AS v FROM (VALUES '
        """(1, '{"[1.50,2.5)","[2.5,3]"}'::numrange[])) AS t(id, c1) WHERE id = 1""",
        NUMMULTIRANGE,
        ["{[1.50,3]}"],
    ),
    (
        'SELECT pg_catalog."tsmultirange"(VARIADIC c1) AS v FROM (VALUES '
        """(1, '{"[2024-01-01 00:00,2024-02-01 00:00)"}'::tsrange[])) AS t(id, c1)""",
        TSMULTIRANGE,
        ['{["2024-01-01 00:00:00","2024-02-01 00:00:00")}'],
    ),
    (
        'SELECT pg_catalog."tstzmultirange"(VARIADIC c1) AS v FROM (VALUES '
        """(1, '{"[2024-01-01 00:00+00,2024-02-01 00:00+00)"}'::tstzrange[])) AS t(id, c1)""",
        TSTZMULTIRANGE,
        ['{["2024-01-01 00:00:00+00","2024-02-01 00:00:00+00")}'],
    ),
    # The array a subquery gives, and one built of its elements.
    (
        "SELECT int4multirange(VARIADIC c1) AS v FROM "
        """(SELECT '{"[1,5)","[2,9)"}'::int4range[] AS c1) AS t""",
        INT4MULTIRANGE,
        ["{[1,9)}"],
    ),
    (
        "SELECT int4multirange(VARIADIC c1) AS v FROM "
        "(VALUES (ARRAY['[1,5)','[5,9)']::int4range[])) AS t(c1)",
        INT4MULTIRANGE,
        ["{[1,9)}"],
    ),
    (
        "SELECT pg_catalog.\"int2vectorsend\"(c1) AS v FROM (VALUES (1, '1 2'::int2vector), "
        "(2, ''::int2vector), (3, '3'::int2vector), (4, '-1 300'::int2vector), "
        "(5, NULL::int2vector)) AS t(id, c1) ORDER BY id",
        BYTEA,
        [
            _VECTOR + "0000000200000000000000020001000000020002",
            _VECTOR + "0000000000000000",
            _VECTOR + "0000000100000000000000020003",
            _VECTOR + "000000020000000000000002ffff00000002012c",
            None,
        ],
    ),
    (
        "SELECT int2vectorsend(c1) AS v FROM (SELECT '-1 300'::int2vector AS c1) AS t",
        BYTEA,
        [_VECTOR + "000000020000000000000002ffff00000002012c"],
    ),
]

#: (statement, its rows' text): the arrays themselves, each range in its canonical form. The text
#: alone is compared: pgwire describes the column as text[], where PostgreSQL says int4range[]
#: (3905) or int4multirange[] (6150).
ARRAYS: list[tuple[str, list[str | None]]] = [
    (
        """SELECT c1 AS v FROM (VALUES (1, '{"[1,5]",empty,NULL}'::int4range[])) AS t(id, c1)""",
        ['{"[1,6)",empty,NULL}'],
    ),
    (
        """SELECT '{"[1,5]","(7,)"}'::int4range[] AS v""",
        ['{"[1,6)","[8,)"}'],
    ),
    (
        """SELECT '{"{[1,5],[7,8]}"}'::int4multirange[] AS v""",
        ['{"{[1,6),[7,9)}"}'],
    ),
]

#: (statement, SQLSTATE, message)
REFUSED: list[tuple[str, str, str]] = [
    (
        "SELECT int4multirange(VARIADIC c1) AS v FROM "
        """(VALUES (1, '{"[1,5)",NULL}'::int4range[])) AS t(id, c1)""",
        "22004",
        "multirange values cannot contain null members",
    ),
    (
        """SELECT c1 AS v FROM (VALUES (1, '{"[5,1]"}'::int4range[])) AS t(id, c1)""",
        "22000",
        "range lower bound must be less than or equal to range upper bound",
    ),
]


def _answer(conn: Any, sql: str) -> Any:
    return conn.conn.pgconn.exec_params(sql.encode(), [])


@pytest.mark.parametrize(("sql", "oid", "rows"), ANSWERS, ids=[a[0] for a in ANSWERS])
def test_a_function_reads_the_type_from_a_column(
    conn: Any, sql: str, oid: int, rows: list[str | None]
):
    res = _answer(conn, sql)
    assert res.status == pq.ExecStatus.TUPLES_OK, (res.error_message or b"").decode()
    held = [res.get_value(i, 0) for i in range(res.ntuples)]
    assert [None if v is None else v.decode() for v in held] == rows
    assert res.ftype(0) == oid


@pytest.mark.parametrize(("sql", "rows"), ARRAYS, ids=[a[0] for a in ARRAYS])
def test_an_array_of_ranges_is_its_ranges_texts(conn: Any, sql: str, rows: list[str | None]):
    res = _answer(conn, sql)
    assert res.status == pq.ExecStatus.TUPLES_OK, (res.error_message or b"").decode()
    assert [res.get_value(i, 0).decode() for i in range(res.ntuples)] == rows


@pytest.mark.parametrize(("sql", "state", "message"), REFUSED, ids=[r[0] for r in REFUSED])
def test_a_bad_array_of_ranges_is_refused_as_postgresql_does(
    conn: Any, sql: str, state: str, message: str
):
    res = _answer(conn, sql)
    assert res.status == pq.ExecStatus.FATAL_ERROR
    assert res.error_field(pq.DiagnosticField.SQLSTATE) == state.encode()
    assert res.error_field(pq.DiagnosticField.MESSAGE_PRIMARY) == message.encode()
