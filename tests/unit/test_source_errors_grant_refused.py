# Copyright (c) 2026 Kenneth Stott
# Canary: 614bff45-1a2c-4c3a-afb2-cf4d853cb983
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``security.source_errors``: a read a server refuses for a grant its login lacks is told as a
permission refusal on MySQL, SQL Server and Oracle, read from the server's number of it and never
from its text, which names the table and the login (REQ-2087, REQ-2152)."""

# Requirements: REQ-2087, REQ-2152

from __future__ import annotations

import struct

import pymysql.err
import pytest

from provisa.security.source_errors import told


def _of(module: str, name: str) -> type[Exception]:
    return type(name, (Exception,), {"__module__": module})


def _mysql(number: int, message: str, sqlstate: str = "42000") -> Exception:
    """MySQL's error as PyMySQL raises it from the server's error packet."""
    packet = b"\xff" + struct.pack("<h", number) + b"#" + sqlstate.encode() + message.encode()
    try:
        pymysql.err.raise_mysql_exception(packet)
    except pymysql.err.MySQLError as raised:
        return raised
    raise AssertionError("raise_mysql_exception raised nothing")


_ODBC = "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]"


def _sql_server(state: str, *messages: str) -> Exception:
    """SQL Server's error as pyodbc raises it: its SQLSTATE, then each diagnostic record."""
    text = " ".join(f"[{state}] {_ODBC}{m} (SQLExecDirectW)" for m in messages)
    return _of("pyodbc", "ProgrammingError")(state, text)


_Oracle = _of("oracledb.exceptions", "DatabaseError")

_REFUSED = [
    (
        _mysql(1142, "SELECT command denied to user 'hidden'@'%' for table 'hiddentoo'"),
        "permission denied for the table",
    ),
    (
        _mysql(1142, "SELECT command denied to user 'hidden'@'%' for table 'cash_overflow'"),
        "permission denied for the table",
    ),
    (
        _mysql(1143, "SELECT command denied to user 'hidden'@'%' for column 'x' in table 'y'"),
        "permission denied for a column",
    ),
    (
        _mysql(1044, "Access denied for user 'hidden'@'%' to database 'hiddentoo'"),
        "permission denied for the database",
    ),
    (
        _sql_server(
            "42000",
            "The SELECT permission was denied on the object 'hidden', database 'hiddentoo', "
            "schema 'dbo'. (229)",
        ),
        "permission denied on the object",
    ),
    (
        _sql_server(
            "42000",
            "The SELECT permission was denied on the column 'hidden' of the object 'hiddentoo', "
            "database 'support', schema 'dbo'. (230)",
        ),
        "permission denied on a column",
    ),
    (
        _sql_server(
            "42000",
            "The SELECT permission was denied on the object 'hidden', database 'hiddentoo', "
            "schema 'dbo'. (229)",
            "Statement(s) could not be prepared. (8180)",
        ),
        "permission denied on the object",
    ),
    (
        _Oracle('ORA-41900: missing READ privilege on "HIDDEN"."HIDDENTOO"\nHelp: https://x'),
        "ORA-41900: missing privilege on the table",
    ),
    (_Oracle("ORA-01031: insufficient privileges"), "ORA-01031: insufficient privileges"),
    (
        _Oracle('ORA-00942: table or view "HIDDEN"."HIDDENTOO" does not exist'),
        "ORA-00942: table or view does not exist, or the login has no privilege on it",
    ),
]


@pytest.mark.parametrize(("raised", "said"), _REFUSED, ids=lambda v: str(v)[:40])
@pytest.mark.parametrize("of_a_role", [False, True])
def test_a_missing_grant_is_told_as_a_permission_refusal(raised, said, of_a_role):
    result = told(raised, None, of_a_role=of_a_role)
    assert str(result) == said
    assert "hidden" not in f"{result!r} {result.args} {vars(result)}".lower()
    assert type(result).__name__ == type(raised).__name__


def test_mysqls_refusal_keeps_its_number_and_sqlstate():
    result = told(_mysql(1142, "SELECT command denied to user 'hidden'@'%' for table 'h'"))
    assert result.args == (1142, "permission denied for the table")
    assert getattr(result, "sqlstate", None) in (None, "42000")


_NOT_REFUSED = [
    # MySQL's syntax error shares SQLSTATE 42000.
    (
        _mysql(1064, "You have an error in your SQL syntax near 'hidden'"),
        "syntax error or access rule violation (SQLSTATE 42000)",
    ),
    # A SIGNAL's text is the statement's own.
    (
        _mysql(1644, "SELECT command denied to user 'hidden'@'%' for table 'h'", "45000"),
        None,
    ),
    # A conversion quotes a row's value, which can spell the refusal whole.
    (
        _sql_server(
            "22018",
            "Conversion failed when converting the varchar value 'The SELECT permission was "
            "denied on the object 'hidden', database 'd', schema 'dbo'. (229)' to data type int."
            " (245)",
        ),
        None,
    ),
    # An application error raised with a row's value, which can start as Oracle's.
    (_Oracle("ORA-20001: ORA-41900: missing READ privilege on hidden"), None),
]


@pytest.mark.parametrize(("raised", "said"), _NOT_REFUSED, ids=lambda v: str(v)[:40])
def test_a_statements_own_words_are_not_a_permission_refusal(raised, said):
    result = told(raised, None, of_a_role=True)
    text = str(result)
    assert not text.endswith(("permission denied for the table", "missing privilege on the table"))
    assert "permission denied on" not in text
    assert "hidden" not in text
    if said is not None:
        assert text == said
