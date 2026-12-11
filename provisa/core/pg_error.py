# Copyright (c) 2026 Kenneth Stott
# Canary: 5e1d9b42-7c3a-4f16-8d20-b6a4c9e07f13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL's own error from a catalog macro (REQ-2167, CLIENT-CALLED SERVER FUNCTIONS ANSWER
LIKE POSTGRESQL): a macro raises it with ``raising``, in DuckDB's error(), and a UDF with its
message, each carrying the SQLSTATE; ``from_engine`` reads that back as the error PostgreSQL
reports."""

# Requirements: REQ-2167

from __future__ import annotations

import re

MARK = "postgresql-error"
#: Ends a message a UDF raises: the engine appends the Python traceback to it.
END = "<end of postgresql-error>"
_MARKED = re.compile(rf"{MARK} (?P<sqlstate>[0-9A-Z]{{5}}): (?P<message>.*?)(?:{END}|$)", re.DOTALL)


class PostgresError(Exception):
    """An error with the SQLSTATE PostgreSQL reports it with."""

    def __init__(self, sqlstate: str, message: str) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


def raising(sqlstate: str, message_sql: str) -> str:
    """SQL raising PostgreSQL's error ``sqlstate`` with the text of ``message_sql`` (an SQL
    expression), usable where the engine expects a value of any type."""
    return f"error('{MARK} {sqlstate}: ' || {message_sql})"


#: Where ClickHouse's message of an error starts writing the statement it ran, and where DuckDB's
#: conversion error starts writing the expression it cast: a mark past it is the statement's text,
#: not what was raised (run 43410717058 read one as a refusal, run 46215941437 another).
_STATEMENT_ECHOED = re.compile(r":? In scope | when casting from source column ")
#: What ClickHouse writes after the message it raised, and what Trino writes after its quoted one
#: (message="...", query_id=...): a mark with no end runs to it.
_RAISED_BY = re.compile(r": while executing '|\"?, query_id=")


def from_engine(error: Exception) -> PostgresError | None:
    """The PostgreSQL error a ``raising`` call raised; None for any other engine error, and for
    one whose only mark is in the statement the engine's message repeats."""
    said = _STATEMENT_ECHOED.split(str(error), maxsplit=1)[0]
    marked = _MARKED.search(_RAISED_BY.split(said, maxsplit=1)[0])
    return None if marked is None else PostgresError(marked["sqlstate"], marked["message"].strip())


#: Exasol's sqlCode (pyexasol's ExaRequestError.code) is an SQL-standard SQLSTATE; PostgreSQL
#: reports these alike: division by zero 22012 (exasol-labs/lakehouse-engine-rs#370), numeric
#: value out of range 22003 (exasol/exasol-personal, internal/connect/types/sql_error_test.go).
#: These Exasol codes PostgreSQL names otherwise: 22002 is Exasol's UDF "VM error"
#: (exasol/public-knowledgebase), PostgreSQL's external_routine_exception 38000; R0001 (query
#: timeout) and R0003 (query aborted) are pyexasol's ExaQueryTimeoutError and ExaQueryAbortError,
#: PostgreSQL's query_canceled 57014.
_POSTGRES_OF_EXASOL = {
    "22012": "22012",
    "22003": "22003",
    "22002": "38000",
    "R0001": "57014",
    "R0003": "57014",
}


def _exasol_error(error: BaseException):
    """pyexasol's error Exasol answered a request with, carrying its sqlCode and text; None for
    any other error."""
    from pyexasol.exceptions import ExaRequestError

    return error if isinstance(error, ExaRequestError) else None


def driver_sqlstate(error: BaseException) -> str | None:
    """The SQLSTATE a database driver's error carries itself; None for any other error.
    asyncpg's and psycopg 3's error name it ``sqlstate``; psycopg2's (the pg engine's driver,
    provisa.federation.pg_runtime) names it ``pgcode`` and repeats it on its diagnostics;
    pyexasol's (under Exasol's websocket DBAPI driver, whose own error is empty) names Exasol's
    sqlCode ``code``, read as PostgreSQL's code for it."""
    exasol = _exasol_error(error)
    if exasol is not None:
        # An Exasol code with no PostgreSQL counterpart listed is reported as the code Exasol
        # stated, never replaced by a guess (REQ-2167; maintainer's accepted option 2026-12-04).
        return _POSTGRES_OF_EXASOL.get(exasol.code, exasol.code)
    detail = getattr(error, "diag", None)
    for code in (
        getattr(error, "sqlstate", None),
        getattr(error, "pgcode", None),
        getattr(detail, "sqlstate", None),
    ):
        if isinstance(code, str) and len(code) == 5:
            return code
    return None


def _driver_message(error: BaseException) -> str:
    """The text the driver's error carries: Exasol's own (pyexasol's verbose str adds the
    connection's details), PostgreSQL's primary message, else the error's."""
    exasol = _exasol_error(error)
    if exasol is not None:
        return exasol.message
    detail = getattr(error, "diag", None)
    return getattr(detail, "message_primary", None) or str(error)


def postgres_error(error: Exception) -> PostgresError | None:
    """PostgreSQL's own error, as a statement it ran raised it; None for anything else. Each
    error of the chain is read once: an error re-raised from itself is its own cause
    (trino_flight's engine_error returns a non-ADBC error unchanged), and walking that looped
    until the request's deadline (functions run 47455860441)."""
    seen: list[BaseException] = []
    cause: BaseException | None = error
    while cause is not None and not any(cause is earlier for earlier in seen):
        seen.append(cause)
        sqlstate = driver_sqlstate(cause)
        if sqlstate is not None:
            return PostgresError(sqlstate, _driver_message(cause))
        cause = cause.__cause__ or cause.__context__
    return None
