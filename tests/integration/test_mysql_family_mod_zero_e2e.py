# Copyright (c) 2026 Kenneth Stott
# Canary: 9e3b5d27-1f4a-4c86-b0d2-6a8e17c4f359
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: mod and % of a divisor that is zero raise PostgreSQL's 22012 on the MySQL family
(REQ-2236, REQ-2171), where the engine's own % answers NULL. The statement is written for the engine
(provisa.transpiler.polyfill.floats._my_mod) and run by the engine's own runtime
(SqlAlchemyFederationRuntime) on a real MySQL, MariaDB and TiDB; the error the engine raises is read
back as pgwire reads it (provisa.core.pg_error.from_engine). Every other divisor answers PostgreSQL's
remainder; a NULL dividend answers NULL (mod is strict); a remainder no row or no CASE branch
reaches raises nothing."""

# Requirements: REQ-2236, REQ-2171

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import pytest

from provisa.core.pg_error import from_engine
from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime
from provisa.transpiler.transpile import transpile

pytestmark = [pytest.mark.integration]

_TABLE = "provisa_mod_zero"
#: Each row: its key, two integers and two numerics; the second and sixth rows' divisors are zero,
#: the sixth row's dividends NULL.
_ROWS = [
    (1, 7, 2, Decimal("7.5"), Decimal("2.0")),
    (2, 7, 0, Decimal("7.5"), Decimal("0.0")),
    (3, -7, 2, Decimal("-7.5"), Decimal("2.0")),
    (4, 7, -2, Decimal("7.5"), Decimal("-2.0")),
    (5, 7, None, Decimal("7.5"), None),
    (6, None, 0, None, Decimal("0.0")),
]

_ENGINES: dict[str, tuple[Callable[[], str], list[Any]]] = {
    "mysql": (
        lambda: f"mysql+pymysql://root:provisa@localhost:{os.environ['MYSQL_PORT']}/provisa",
        [pytest.mark.requires_mysql],
    ),
    "mariadb": (
        lambda: f"mariadb+pymysql://root:provisa@localhost:{os.environ['MARIADB_PORT']}/provisa",
        [pytest.mark.requires_mariadb],
    ),
    "tidb": (
        lambda: f"mysql+pymysql://root@localhost:{os.environ['TIDB_PORT']}/test",
        [pytest.mark.requires_tidb],
    ),
}


@pytest.fixture(params=[pytest.param(kind, marks=marks) for kind, (_, marks) in _ENGINES.items()])
def engine(request: pytest.FixtureRequest) -> Iterator[tuple[str, SqlAlchemyFederationRuntime]]:
    kind: str = request.param
    runtime = SqlAlchemyFederationRuntime(url=_ENGINES[kind][0]())
    try:
        runtime.run_sync(f"DROP TABLE IF EXISTS {_TABLE}")
        runtime.run_sync(
            f"CREATE TABLE {_TABLE} (k INT PRIMARY KEY, a INT, b INT, d DECIMAL(10, 1), "
            "e DECIMAL(10, 1))"
        )
        for row in _ROWS:
            runtime.run_sync(f"INSERT INTO {_TABLE} VALUES (%s, %s, %s, %s, %s)", list(row))
        yield kind, runtime
    finally:
        runtime.run_sync(f"DROP TABLE IF EXISTS {_TABLE}")
        runtime.close()


def _rows(engine: tuple[str, SqlAlchemyFederationRuntime], sql: str) -> list[Any]:
    kind, runtime = engine
    written = transpile(sql, "mysql", generated=False, engine_kind=kind)
    return [row[0] for row in runtime.run_sync(written).rows]


def _raised(engine: tuple[str, SqlAlchemyFederationRuntime], sql: str) -> tuple[str, str]:
    with pytest.raises(Exception) as raised:  # noqa: PT011 -- the engine's own error, read below
        _rows(engine, sql)
    answered = from_engine(raised.value)
    assert answered is not None, str(raised.value)
    return answered.sqlstate, str(answered)


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT a % b FROM {_TABLE} ORDER BY k",
        f"SELECT mod(a, b) FROM {_TABLE} ORDER BY k",
        f"SELECT mod(d, e) FROM {_TABLE} ORDER BY k",
        f"SELECT mod(a, b) FROM {_TABLE} WHERE k = 2",
        f"SELECT a % 0 FROM {_TABLE} WHERE k = 1",
        f"SELECT pg_catalog.\"mod\"(d, '0'::numeric) FROM {_TABLE} WHERE k = 1",
    ],
)
def test_a_zero_divisor_raises_division_by_zero(engine, sql):
    assert _raised(engine, sql) == ("22012", "division by zero")


def test_every_other_divisor_answers_postgresqls_remainder(engine):
    integers = _rows(engine, f"SELECT mod(a, b) FROM {_TABLE} WHERE k <> 2 ORDER BY k")
    assert [None if v is None else int(v) for v in integers] == [1, -1, 1, None, None]
    numerics = _rows(engine, f"SELECT d % e FROM {_TABLE} WHERE k <> 2 ORDER BY k")
    assert [None if v is None else Decimal(v) for v in numerics] == [
        Decimal("1.5"),
        Decimal("-1.5"),
        Decimal("1.5"),
        None,
        None,
    ]
    assert _rows(engine, f"SELECT a % 0 FROM {_TABLE} WHERE k = 6") == [None]


#: The functions measure's widest numeric (scripts/conformance/function_edges.py).
_WIDE = "123456789012345678901234567890.123456789012345678901234567890"


@pytest.mark.parametrize(
    ("call", "remainder"),
    [
        (f"'{_WIDE}'::numeric, 2.5::numeric", "0.12345678901234567890123456789"),
        (f"'-{_WIDE}'::numeric, 2.5::numeric", "-0.12345678901234567890123456789"),
        (f"2.5::numeric, '{_WIDE}'::numeric", "2.5"),
        (f"'{'9' * 65}'::numeric, 7::numeric", "4"),
        (f"d, '{_WIDE}'::numeric", "7.5"),
        (f"'{_WIDE}'::numeric, e", "0.12345678901234567890123456789"),
    ],
)
def test_a_wide_numeric_literals_remainder_is_exact(engine, call, remainder):
    (got,) = _rows(engine, f'SELECT pg_catalog."mod"({call}) AS v FROM {_TABLE} WHERE k = 1')
    assert Decimal(got) == Decimal(remainder)


def test_a_remainder_no_row_reaches_raises_nothing(engine):
    got = _rows(engine, f"SELECT CASE WHEN b = 0 THEN -1 ELSE a % b END FROM {_TABLE} ORDER BY k")
    assert [None if v is None else int(v) for v in got] == [1, -1, -1, 1, None, -1]
    assert _rows(engine, f"SELECT a % 0 FROM {_TABLE} WHERE false") == []
