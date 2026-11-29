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


def driver_sqlstate(error: BaseException) -> str | None:
    """The SQLSTATE a database driver's error carries itself; None for any other error.
    asyncpg's and psycopg 3's error name it ``sqlstate``; psycopg2's (the pg engine's driver,
    provisa.federation.pg_runtime) names it ``pgcode`` and repeats it on its diagnostics."""
    detail = getattr(error, "diag", None)
    for code in (
        getattr(error, "sqlstate", None),
        getattr(error, "pgcode", None),
        getattr(detail, "sqlstate", None),
    ):
        if isinstance(code, str) and len(code) == 5:
            return code
    return None


def postgres_error(error: Exception) -> PostgresError | None:
    """PostgreSQL's own error, as a statement it ran raised it; None for anything else."""
    cause: BaseException | None = error
    while cause is not None:
        sqlstate = driver_sqlstate(cause)
        if sqlstate is not None:
            detail = getattr(cause, "diag", None)
            message = getattr(detail, "message_primary", None) or str(cause)
            return PostgresError(sqlstate, message)
        cause = cause.__cause__ or cause.__context__
    return None
