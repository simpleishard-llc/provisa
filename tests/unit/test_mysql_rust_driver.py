# Copyright (c) 2026 Kenneth Stott
# Canary: 6a3881ca-3504-4e41-8a0b-6f6f3b7d58f1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Rust MySQL driver's Python side (REQ-2415): the text it sends is the text PyMySQL's cursor
sends, its failures are PyMySQL's exceptions, and the MySQL, MariaDB and SingleStore descriptors
name it. Its answers against a server: tests/integration/test_mysql_rust_driver.py."""

# Requirements: REQ-2415, REQ-913

from __future__ import annotations

import datetime
from decimal import Decimal
from typing import Any

import pymysql
import pymysql.connections
import pymysql.cursors
import pytest
from pymysql.constants import SERVER_STATUS

from provisa.core.source_type_descriptor import descriptor
from provisa.core.sync_pool import PoolTimeout
from provisa.executor.drivers import mysql_rust
from provisa.executor.drivers.mysql import CONVERSIONS
from provisa.transpiler.bind_style import FORMAT, BoundStatement

_VALUES: list[Any] = [
    "plain",
    'o\'brien \\ back \x00 nul \n line \x1a sub "dq"',
    "é 😀",
    b"\x00\xff'\\",
    bytearray(b"ab'c"),
    Decimal("-12.3400"),
    Decimal("1E+3"),
    3,
    -2.5,
    True,
    None,
    datetime.datetime(2024, 2, 29, 1, 2, 3, 456),
    datetime.date(1999, 12, 31),
    datetime.time(23, 59, 1),
    datetime.timedelta(days=-1, seconds=5),
    [1, "a'b"],
]


def _pymysqls(text: str, args: Any, no_backslash: bool) -> bytes:  # noqa: ANN401
    """What PyMySQL's own cursor sends: ``mogrify`` on a connection of the driver's settings."""
    conn = pymysql.connections.Connection(defer_connect=True, charset="utf8mb4", conv=CONVERSIONS)
    conn.server_status = SERVER_STATUS.SERVER_STATUS_NO_BACKSLASH_ESCAPES if no_backslash else 0  # pyright: ignore[reportAttributeAccessIssue]
    return pymysql.cursors.Cursor(conn).mogrify(text, args).encode("utf8", "surrogateescape")


@pytest.mark.parametrize("no_backslash", [False, True])
@pytest.mark.parametrize("value", _VALUES, ids=repr)
def test_a_value_is_written_as_pymysqls_cursor_writes_it(value, no_backslash):
    statement = BoundStatement("SELECT %s, 100%%", (value,), FORMAT)
    expected = _pymysqls("SELECT %s, 100%%", (value,), no_backslash)
    assert mysql_rust.statement_text(statement, no_backslash) == expected


def test_a_statement_with_no_values_is_sent_as_it_is():
    """PyMySQL formats only a statement given values: a doubled percent stays doubled."""
    statement = BoundStatement("SELECT '100%%'", (), FORMAT)
    assert mysql_rust.statement_text(statement, False) == b"SELECT '100%%'"


def _mysql_error(*args: Any) -> Exception:  # noqa: ANN401
    from provisa._encoders import mysqlexec

    return mysqlexec.MySQLError(*args)


@pytest.mark.parametrize(
    ("code", "sqlstate", "cls"),
    [
        (1146, "42S02", pymysql.err.ProgrammingError),
        (1062, "23000", pymysql.err.IntegrityError),
        (1317, "70100", pymysql.err.OperationalError),
        (1045, "28000", pymysql.err.OperationalError),
        (999, None, pymysql.err.InternalError),
        (4000, "HY000", pymysql.err.OperationalError),
    ],
)
def test_a_server_error_is_the_exception_pymysql_raises(code, sqlstate, cls):
    raised = mysql_rust._raised(_mysql_error("server", code, "words é", sqlstate))
    assert type(raised) is cls
    assert raised.args == (code, "words é")
    assert getattr(raised, "sqlstate", None) == sqlstate


def test_a_client_error_and_a_pool_wait_are_the_python_drivers():
    lost = mysql_rust._raised(_mysql_error("client", 2013, "Lost connection", None))
    assert type(lost) is pymysql.err.OperationalError and lost.args == (2013, "Lost connection")
    waited = mysql_rust._raised(_mysql_error("pool_timeout", 0, "p: no connection", None))
    assert type(waited) is PoolTimeout and str(waited) == "p: no connection"


@pytest.mark.parametrize(
    ("source_type", "driver"),
    [
        ("mysql", "provisa.executor.drivers.mysql_rust:MySQLRustDriver"),
        ("mariadb", "provisa.executor.drivers.mysql_rust:MySQLRustDriver"),
        ("singlestore", "provisa.executor.drivers.mysql_rust:singlestore_rust_driver"),
    ],
)
def test_the_mysql_descriptors_name_the_rust_driver(source_type, driver):
    assert descriptor(source_type).driver == driver


def test_singlestore_signs_in_over_tls():
    assert mysql_rust.singlestore_rust_driver()._require_ssl is True
    assert mysql_rust.MySQLRustDriver()._require_ssl is False


def test_an_unreachable_source_is_pymysqls_2003():
    import asyncio
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    driver = mysql_rust.MySQLRustDriver()
    with pytest.raises(pymysql.err.OperationalError) as refused:
        asyncio.run(driver.connect("127.0.0.1", port, "db", "u", "p", 1, 1))
    assert refused.value.args[0] == 2003
    assert refused.value.args[1].startswith("Can't connect to MySQL server on '127.0.0.1' (")
