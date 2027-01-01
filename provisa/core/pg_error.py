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
reports.

A database's message can quote any text of a statement and any value of a row, so the mark Provisa
raises with holds a secret of this process (REQ-2087), and a client's own words are not read as
Provisa's by chance. The statement is written, run and answered in one process, and the functions an
engine raises with are that process's own (DuckDB's), so no other needs it. It is taken out of what
Provisa writes of a statement (``domain_policy.without_key_marks``), and a client can know it all
the same: a source keeps the text of the statements it ran, and a table over that history serves it
as a value of a row. The rule holds for a client that knows it: whoever wrote the mark, what is told
of a marked error over a row is a fixed sentence of ``security.raised_sentences``, with nothing in
it a statement writes, or its condition's name (``security.source_errors``). Such a client can choose
which of them is told, and no more."""

# Requirements: REQ-2087, REQ-2167

from __future__ import annotations

import re
import secrets

from provisa.security.redaction import note_live_credential

#: What tells this process's mark from any other text: new in each. A client can have read it in a
#: source's own history of statements. Starts with a letter: ClickHouse raises by casting the
#: message to Int32, and its error leaves out a text whose leading digits are more than one holds.
_SECRET = note_live_credential(
    "error_mark", secrets.choice("abcdef") + secrets.token_hex(16)[1:], platform=True
)
#: Starts a message Provisa raises, before its SQLSTATE.
MARK = f"{_SECRET}postgresql-error"
#: Ends it: an engine writes its own words after it (a UDF's traceback, the statement), and a value
#: in the message can hold any others.
END = f"<end of postgresql-error>{_SECRET}"
_MARKED = re.compile(
    rf"{MARK} (?P<sqlstate>[0-9A-Z]{{5}}): (?P<message>(?:(?!{MARK}).)*?){END}", re.DOTALL
)
#: The secret of any process's mark, by where it stands.
_ANY_SECRET = re.compile(
    r"[0-9a-f]{32}(?=postgresql-error)|(?<=<end of postgresql-error>)[0-9a-f]{32}", re.IGNORECASE
)


#: The least of the secret taken out of a text that cuts it: a database repeats a window of the
#: statement, and a log line its start.
_LEAST = 8


def without_secret(text: str) -> str:
    """``text`` with the secret taken out of each mark in it, a mark the text cuts included."""
    text = _ANY_SECRET.sub("", text)
    if _SECRET[:_LEAST] in text or _SECRET[-_LEAST:] in text:
        for held in range(len(_SECRET), _LEAST - 1, -1):
            text = text.replace(_SECRET[:held], "").replace(_SECRET[-held:], "")
    return text


def as_any_process_writes(sql: str) -> str:
    """``sql``, a statement Provisa wrote, as another process writes the same one: what is kept
    under it is found by every worker, and after a restart."""
    return sql.replace(_SECRET, "")


def without_marks(text: str) -> str:
    """``text`` as it reads without Provisa's marks, for a client."""
    return without_secret(text.replace(f"{MARK} ", "").replace(END, ""))


class PostgresError(Exception):
    """An error with the SQLSTATE PostgreSQL reports it with."""

    def __init__(self, sqlstate: str, message: str) -> None:
        super().__init__(without_marks(message))
        self.sqlstate = sqlstate


#: PostgreSQL's SQLSTATE and words for a MERGE in which a second source row updates or deletes one
#: row of the target.
MERGE_WRITES_A_ROW_TWICE = ("21000", "MERGE command cannot affect row a second time")


def raising(sqlstate: str, message_sql: str) -> str:
    """SQL raising PostgreSQL's error ``sqlstate`` with the text of ``message_sql`` (an SQL
    expression), usable where the engine expects a value of any type."""
    return f"error('{MARK} {sqlstate}: ' || {message_sql} || '{END}')"


def raised_text(sqlstate: str, message: str) -> str:
    """The text an engine's own raise carries for PostgreSQL's error ``sqlstate`` with the constant
    ``message``, which :func:`from_engine` reads back."""
    return f"{MARK} {sqlstate}: {message}{END}"


#: Where ClickHouse's message of an error starts writing the statement it ran, and where DuckDB's
#: conversion error starts writing the expression it cast: a mark past it is the statement's text,
#: not what was raised (run 43410717058 read one as a refusal, run 46215941437 another). Read
#: before the mark alone: a value in the message raised can hold the same words.
_STATEMENT_ECHOED = re.compile(r":? In scope | when casting from source column ")


def from_engine(error: Exception) -> PostgresError | None:
    """The PostgreSQL error a ``raising`` call raised; None for any other engine error, for one
    whose only mark is in the statement the engine's message repeats, and for one cut before its
    end. An error told already (``security.source_errors``) has no mark: its SQLSTATE is its own
    (:func:`postgres_error`). Of pyexasol's error, Exasol's message alone: its verbose text adds
    the statement, whose marks a form wrote and did not raise."""
    exasol = exasol_error(error)
    return raised_in(str(error) if exasol is None else exasol.message)


def raised_in(said: str) -> PostgresError | None:
    """:func:`from_engine` of the message ``said``."""
    marked = _MARKED.search(said)
    if marked is None or _STATEMENT_ECHOED.search(said, 0, marked.start()) is not None:
        return None
    return PostgresError(marked["sqlstate"], marked["message"].strip())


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


def exasol_error(error: BaseException):
    """pyexasol's error Exasol answered a request with, carrying its sqlCode and text; None for
    any other error."""
    from pyexasol.exceptions import ExaRequestError

    return error if isinstance(error, ExaRequestError) else None


def driver_sqlstate(error: BaseException) -> str | None:
    """The SQLSTATE a database driver's error carries itself; None for any other error.
    asyncpg's and psycopg 3's error name it ``sqlstate``; psycopg2's (the pg engine's driver,
    provisa.federation.pg_runtime) names it ``pgcode`` and repeats it on its diagnostics;
    pyexasol's (under Exasol's websocket DBAPI driver, whose own error is empty) names Exasol's
    sqlCode ``code``, read as PostgreSQL's code for it. An error ``security.source_errors`` told
    names its SQLSTATE ``sqlstate``, before any code its driver's held: pyexasol's of a form's raise
    is told under the form's SQLSTATE."""
    detail = getattr(error, "diag", None)
    for code in (
        getattr(error, "sqlstate", None),
        getattr(error, "pgcode", None),
        getattr(detail, "sqlstate", None),
    ):
        if isinstance(code, str) and len(code) == 5:
            return code
    exasol = exasol_error(error)
    if exasol is not None:
        # An Exasol code with no PostgreSQL counterpart listed is reported as the code Exasol
        # stated, never replaced by a guess (REQ-2167; maintainer's accepted option 2026-12-04).
        return _POSTGRES_OF_EXASOL.get(exasol.code, exasol.code)
    return None


def _driver_message(error: BaseException) -> str:
    """The text the driver's error carries: Exasol's own (pyexasol's verbose str adds the
    connection's details), PostgreSQL's primary message, else the error's."""
    exasol = exasol_error(error)
    if exasol is not None:
        return exasol.message
    detail = getattr(error, "diag", None)
    return getattr(detail, "message_primary", None) or str(error)


def postgres_error(error: Exception) -> PostgresError | None:
    """PostgreSQL's own error, as a statement it ran raised it; None for anything else."""
    driver = _driver_error(error)
    if driver is None:
        return None
    raised, sqlstate = driver
    return PostgresError(sqlstate, _driver_message(raised))


def driver_context(error: Exception) -> str | None:
    """The context of the driver's error under ``error``: where in which routine PostgreSQL raised
    it (its ErrorResponse's W field); None where it raised it in no routine, or for an error that
    is no database's. psycopg's and psycopg2's error carry it on their diagnostics, asyncpg's on
    itself."""
    driver = _driver_error(error)
    if driver is None:
        return None
    raised, _ = driver
    detail = getattr(raised, "diag", None)
    return getattr(raised if detail is None else detail, "context", None)


def _driver_error(error: Exception) -> tuple[BaseException, str] | None:
    """The error of ``error``'s chain that carries a SQLSTATE itself, and that SQLSTATE
    (:func:`driver_sqlstate`).
    Each error of the chain is read once: an error re-raised from itself is its own cause
    (trino_flight's engine_error returns a non-ADBC error unchanged), and walking that looped
    until the request's deadline (functions run 47455860441)."""
    seen: list[BaseException] = []
    cause: BaseException | None = error
    while cause is not None and not any(cause is earlier for earlier in seen):
        seen.append(cause)
        sqlstate = driver_sqlstate(cause)
        if sqlstate is not None:
            return cause, sqlstate
        cause = cause.__cause__ or cause.__context__
    return None
