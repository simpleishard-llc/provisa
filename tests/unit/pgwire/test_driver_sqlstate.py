# Copyright (c) 2026 Kenneth Stott
# Canary: 7a3c1e58-2b94-4d6f-9e01-c58d2f7b4a36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An error PostgreSQL raised reaches the client with PostgreSQL's SQLSTATE, whichever driver
carried it: psycopg2 (the pg engine's, provisa.federation.pg_runtime) names it ``pgcode`` and
repeats it on ``diag.sqlstate``; psycopg 3 and asyncpg name it ``sqlstate``. Each read as
XX000 before (polyfill triage 2026-11-22, G1)."""

# Requirements: REQ-2167

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.core.pg_error import driver_sqlstate, postgres_error
from provisa.pgwire.server import _sqlstate_of


class _Psycopg2Error(Exception):
    """psycopg2's error shape: ``pgcode`` and ``diag``, no ``sqlstate``."""

    def __init__(self, message: str, pgcode: str | None, diag_sqlstate: str | None) -> None:
        super().__init__(message)
        self.pgcode = pgcode
        self.diag = SimpleNamespace(sqlstate=diag_sqlstate, message_primary=message)


class _SqlstateError(Exception):
    """psycopg 3's and asyncpg's error shape: ``sqlstate`` on the error itself."""

    def __init__(self, message: str, sqlstate: str) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


_SHAPES = {
    "psycopg2 pgcode": lambda: _Psycopg2Error(
        "argument must be empty or one-dimensional array", "22000", None
    ),
    "psycopg2 diag.sqlstate": lambda: _Psycopg2Error(
        "argument must be empty or one-dimensional array", None, "22000"
    ),
    "psycopg3/asyncpg sqlstate": lambda: _SqlstateError(
        "argument must be empty or one-dimensional array", "22000"
    ),
}


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_each_driver_s_code_is_read(shape):
    error = _SHAPES[shape]()
    assert driver_sqlstate(error) == "22000"
    assert _sqlstate_of(error) == "22000"
    answered = postgres_error(error)
    assert answered is not None
    assert (answered.sqlstate, str(answered)) == (
        "22000",
        "argument must be empty or one-dimensional array",
    )


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_the_code_is_read_through_the_chain_that_carried_it(shape):
    try:
        try:
            raise _SHAPES[shape]()
        except Exception as cause:
            raise RuntimeError("statement failed") from cause
    except RuntimeError as wrapped:
        assert _sqlstate_of(wrapped) == "22000"


def test_an_error_with_no_driver_code_is_none():
    assert driver_sqlstate(ValueError("no code")) is None
    assert driver_sqlstate(_Psycopg2Error("no code", None, None)) is None
    assert _sqlstate_of(_Psycopg2Error("no code", None, None)) == "XX000"


# Exasol (REQ-2167): the websocket DBAPI driver raises an empty exasol.driver.websocket Error from
# pyexasol's ExaQueryError, which carries Exasol's sqlCode and text; SQLAlchemy wraps both. Exasol's
# sqlCode is an SQL-standard SQLSTATE: division by zero is 22012, numeric value out of range 22003.
# Both read as XX000 with an empty message before (functions run 47408674008).


def _exasol_chain(code: str, text: str, query: str = "SELECT 1") -> Exception:
    """The error the Exasol engine's statement ``query`` raises: SQLAlchemy's, from the driver's
    empty one, from pyexasol's ExaQueryError."""
    from exasol.driver.websocket._errors import Error as WebsocketError
    from pyexasol.exceptions import ExaQueryError
    from sqlalchemy.exc import DBAPIError

    connection = SimpleNamespace(
        options={"verbose_error": True, "dsn": "exasol:8563", "user": "sys"},
        current_schema=lambda: "",
        session_id=lambda: "1",
    )
    try:
        try:
            try:
                raise ExaQueryError(connection, query, code, text)
            except ExaQueryError as exa:
                raise WebsocketError() from exa
        except WebsocketError as driver:
            raise DBAPIError.instance(query, None, driver, WebsocketError) from driver
    except DBAPIError as wrapped:
        return wrapped


@pytest.mark.parametrize(
    ("code", "text", "sqlstate"),
    [
        ("22012", "data exception - division by zero", "22012"),
        ("22003", "data exception - numeric value out of range", "22003"),
    ],
)
def test_exasol_s_code_and_text_are_read(code, text, sqlstate):
    error = _exasol_chain(code, text)
    assert _sqlstate_of(error) == sqlstate
    answered = postgres_error(error)
    assert answered is not None
    assert (answered.sqlstate, str(answered)) == (sqlstate, text)


@pytest.mark.parametrize(
    ("code", "sqlstate"),
    [("22002", "38000"), ("R0001", "57014"), ("R0003", "57014")],
)
def test_an_exasol_code_postgresql_names_otherwise_is_mapped(code, sqlstate):
    assert _sqlstate_of(_exasol_chain(code, "said")) == sqlstate


def test_an_unmapped_exasol_code_stays_exasol_s():
    answered = postgres_error(_exasol_chain("42000", "syntax error, unexpected IDENTIFIER_"))
    assert answered is not None
    assert (answered.sqlstate, str(answered)) == ("42000", "syntax error, unexpected IDENTIFIER_")


# A source's failure re-raised from itself -- trino_flight._batches raises engine_error(exc) from
# exc, and engine_error returns a non-ADBC error (pyarrow's ArrowInvalid) unchanged -- is its own
# cause. Walking that chain looped until the request's deadline, once per such error, and the trino
# legs of functions run 47455860441 ran out of their 6300s.


def _caused_by_itself() -> Exception:
    error = ValueError("Value cannot be cast to timestamp: infinity")
    try:
        try:
            raise error
        except ValueError as exc:
            raise exc from exc
    except ValueError as raised:
        return raised


def test_an_error_that_is_its_own_cause_is_walked_once():
    error = _caused_by_itself()
    assert error.__cause__ is error
    assert postgres_error(error) is None
    assert _sqlstate_of(error) == "XX000"


def test_a_chain_that_returns_to_an_earlier_error_is_walked_once():
    outer = RuntimeError("statement failed")
    inner = ValueError("no code")
    outer.__cause__ = inner
    inner.__cause__ = outer
    assert postgres_error(outer) is None
