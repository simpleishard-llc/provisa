# Copyright (c) 2026 Kenneth Stott
# Canary: 4e7d2a96-1b3f-4c58-9e0a-6f2d8b51c734
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An Exasol DECIMAL reaches pgwire as the number it is (REQ-2171, REQ-2236).

Exasol's websocket DBAPI hands a DECIMAL value with a fraction as its text ('37.02'), where
PyMySQL hands a ``decimal.Decimal``. pgwire typed the text value as text, and its money encoder
writes a text value as it is: cash_mul_int2('12.34'::money, 3) answered '37.02' on Exasol where
PostgreSQL (and MySQL) answer '$37.02' (functions conformance, J1388b)."""

from __future__ import annotations

import asyncio
import threading
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from exasol.driver.websocket._cursor import _pyexasol2dbapi
from exasol.driver.websocket.dbapi2 import TypeCode

from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime, exasol_decimals
from provisa.pgwire.cast_types import statement_casts
from provisa.pgwire.client_statement import ClientStatement
from provisa.pgwire.server import BVType, _infer_row_bvtype

#: Exasol's description of SELECT CAST(... AS DECIMAL(21, 4)) AS v, n, s: name, type_code,
#: display_size, internal_size, precision, scale, null_ok.
_DESCRIPTION = (
    ("V", TypeCode.Decimal, None, None, 21, 4, None),
    ("N", TypeCode.Decimal, None, None, 18, 0, None),
    ("S", TypeCode.String, None, 10, None, None, None),
)


def test_the_exasol_dbapi_hands_a_decimal_as_its_text():
    assert _pyexasol2dbapi("37.02", _DESCRIPTION[0]) == "37.02"


def test_an_exasol_decimal_is_read_as_a_decimal():
    row = exasol_decimals(_DESCRIPTION)(("37.02", 3, "37.02"))
    assert row == (Decimal("37.02"), 3, "37.02")
    assert isinstance(row[0], Decimal)
    assert isinstance(row[2], str)


def test_an_exasol_null_decimal_stays_null():
    assert exasol_decimals(_DESCRIPTION)((None, None, None)) == (None, None, None)


def test_an_exasol_money_value_is_served_as_money_of_a_number():
    """pgwire describes cash_mul_flt8's column as money, and the money encoder formats a number
    ('$6.17') where it writes a text value as it is ('6.17'): the row's value is a number."""
    casts = statement_casts(
        ClientStatement(
            "SELECT pg_catalog.\"cash_mul_flt8\"('12.34'::money, 0.5::double precision) AS v"
        )
    )
    assert casts is not None
    (money,) = casts
    assert money is not None and money.bvtype is BVType.MONEY
    (value, _, _) = exasol_decimals(_DESCRIPTION)(("6.17", 1, "x"))
    served = _infer_row_bvtype([(value,)], 0)
    assert served is BVType.DECIMAL
    assert served in money.served_as


class _ExasolCursor:
    description = _DESCRIPTION

    def execute(self, sql: str, params: Any = None) -> None:
        del sql, params

    def fetchall(self) -> list[tuple[Any, ...]]:
        return [("37.02", 3, "37.02")]

    def close(self) -> None:
        pass


class _ExasolConnection:
    def __init__(self) -> None:
        self.dbapi_connection = self
        self.connection = SimpleNamespace(abort_query=lambda: None)  # pyexasol's, for a cancel

    def cursor(self) -> _ExasolCursor:
        return _ExasolCursor()

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


# The runtime names the driver by the DBAPI connection's module, as _driver reads it.
_ExasolConnection.__module__ = "exasol.driver.websocket._connection"


def test_the_runtime_reads_an_exasol_decimal_as_a_decimal():
    runtime = SqlAlchemyFederationRuntime.__new__(SqlAlchemyFederationRuntime)
    runtime._con = _ExasolConnection()  # pyright: ignore[reportAttributeAccessIssue]
    runtime._con_lock = threading.Lock()  # pyright: ignore[reportAttributeAccessIssue]
    runtime._open_side_conn = lambda: None  # pyright: ignore[reportAttributeAccessIssue]
    result = asyncio.run(runtime.run("SELECT 1"))
    assert result.rows == [(Decimal("37.02"), 3, "37.02")]
