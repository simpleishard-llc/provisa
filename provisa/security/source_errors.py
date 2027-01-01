# Copyright (c) 2026 Kenneth Stott
# Canary: 66d1502a-4296-455a-ac36-8cc2739c330c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a source's or an engine's own error says once it has entered Provisa (REQ-2087, REQ-2152).

A database's error can quote what a row holds: PostgreSQL's ``DETAIL: Failing row contains (...)``,
a cast's ``invalid input syntax for type integer: "..."``. The row can be one the role's rules
filter out, and the column one it is not served. :func:`source_errors` is put around every
statement a driver or an engine runs, so the error that leaves it is already the one every
protocol answers with and every log, span and audit record keeps: of the same class, with its
SQLSTATE and its codes, naming what failed -- the constraint, its table and its column, as the role
is served them -- and holding no value. The database's own exception is not kept beside it, as a
cause or a context.

A message is told as the database wrote it only when it is known to hold no value of a row, by where
it was raised: by the connection (lost, refused, timed out, cancelled), or before any row was read --
PostgreSQL places the error in the statement it was sent and in no routine's, DuckDB's binder and
catalog raise it, Trino's analyser places it, Spark's names its class. A SQLSTATE does not say it: 42P01 is a table the
statement names and is a ``::regclass`` of what a row holds. Every other error is told as its
condition's name, with what is known to be safe beside it (a type, a constraint, a table, a column).
So is the operator's log. An error of a statement that reads no row is the database's as it said it:
the value is the statement's own. So is PostgreSQL's refusal of its server's state, which a catalog
function's form raises (REQ-2167, REQ-2171), and Provisa's own of a value a column's registered size
does not hold, which names the column, its table and its type (REQ-826, REQ-1961).

A statement can raise an error in words of its client's own (DuckDB's ``error``, Trino's ``fail``),
and make a database quote any text: the words of a message are told only where every one of them is
written here or, of what is raised under Provisa's own mark over a row, in ``raised_sentences``. The
mark is no proof of who raised it: a client can know it. It is read only where Provisa wrote it (at
the start of what its engine's raise writes, or in the statement sent), never where a source's
message quotes a value. Which kind of failure an error is told as is read from its name, its code
or its class first; where words are read, only the database's own before the first value it quotes.
So is an error of the connection: what a client library or a database says of one is read only to
find which of the sentences written here (:data:`_CONNECTION_SAID`) it is told as, beside a code of
its own (an HTTP status, a SQLSTATE, Oracle's number). The text itself is never told, and what a
statement can raise in its client's own words is not read for one.
"""

# Requirements: REQ-2087, REQ-2152

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlglot import exp

from provisa.core.json_refusal import NON_FINITE, NonFiniteNumber
from provisa.core.numeric_type import SIZE_NOT_HELD
from provisa.core.pg_error import (
    MARK,
    PostgresError,
    driver_context,
    driver_sqlstate,
    exasol_error,
    from_engine,
    postgres_error,
    raised_in,
    without_marks,
)
from provisa.security.raised_sentences import STATES, raised_whole

if TYPE_CHECKING:
    from provisa.compiler.sql_types import CompilationContext, TableMeta
    from provisa.transpiler.bind_style import BoundStatement

#: The SQLSTATE classes whose messages PostgreSQL itself writes, a value of a row always quoted.
_POSTGRES_WORDS = frozenset({"21", "22", "44"})
#: PostgreSQL's SQLSTATE of an error of no other kind.
_INTERNAL = "XX000"
#: PostgreSQL's SQLSTATE of a statement past the server's memory.
_OUT_OF_MEMORY = "53200"
#: Where PostgreSQL's rewriter and planner refuse a statement without placing the error in it: a
#: value for a generated column, ON CONFLICT without its constraint. Neither reads a row.
_PLANNED_IN = frozenset({"rewriteHandler.c", "plancat.c"})
#: DuckDB's errors raised as it parses and binds a statement, before it reads a row.
_BOUND = frozenset({"ParserException", "BinderException", "CatalogException"})
#: What DuckDB raises in its bound class while it reads rows, and what each is told as: the path
#: json_each and json_tree are given, which a row's value can write, and the number LIMIT or OFFSET
#: is given, which a row's value can compute.
_BOUND_OF_A_ROW = (
    (re.compile(r"JSON path error"), "JSON path error"),
    (re.compile(r"Max value "), "the value of LIMIT or OFFSET is past its maximum"),
)
#: Trino's names of an error its analyser raises, which places it in the statement (``line 1:8:``).
_ANALYSED = frozenset(
    {
        "AMBIGUOUS_NAME",
        "CATALOG_NOT_FOUND",
        "COLUMN_NOT_FOUND",
        "DUPLICATE_COLUMN_NAME",
        "EXPRESSION_NOT_AGGREGATE",
        "EXPRESSION_NOT_CONSTANT",
        "EXPRESSION_NOT_SCALAR",
        "FUNCTION_NOT_FOUND",
        "MISMATCHED_COLUMN_ALIASES",
        "MISSING_CATALOG_NAME",
        "MISSING_COLUMN_NAME",
        "MISSING_SCHEMA_NAME",
        "NESTED_AGGREGATION",
        "NOT_SUPPORTED",
        "SCHEMA_NOT_FOUND",
        "SYNTAX_ERROR",
        "TABLE_NOT_FOUND",
        "TYPE_MISMATCH",
        "TYPE_NOT_FOUND",
    }
)
_PLACED = re.compile(r"line \d+:\d+: ")
#: Trino's names of a cluster that is not there to answer.
_CLUSTER = frozenset(
    {
        "COORDINATOR_NOT_AVAILABLE",
        "SERVER_SHUTTING_DOWN",
        "SERVER_STARTING_UP",
        "NO_NODES_AVAILABLE",
        "TOO_MANY_REQUESTS_FAILED",
        "REMOTE_TASK_FAILED",
    }
)
_LOST = "the connection to the source failed"
_UNAVAILABLE = "the source is unavailable"
_TIMED_OUT = "the source timed out"
_NONE_FREE = "couldn't get a connection to the source in time"
#: The classes a client raises itself for a connection it has not, by name, and what each is told
#: as. None is one a statement can raise: DuckDB's HTTPException is of the address a statement
#: reads, elastic's and httpx's TransportError is also of a body or a header that is not readable,
#: and an InterfaceError also of a value a driver could not write or read.
_CONNECTIONS = {
    "ConnectionException": "the connection is closed",
    "InterruptException": "the statement was interrupted",
    "ConnectionError": _LOST,
    "ConnectionTimeout": _TIMED_OUT,
    "FlightTimedOutError": _TIMED_OUT,
    "FlightUnavailableError": _UNAVAILABLE,
    "NetworkError": _LOST,
    "PoolTimeout": _NONE_FREE,
    "ProxyError": _LOST,
    "RemoteProtocolError": _LOST,
    "ServiceUnavailable": _UNAVAILABLE,
    "SessionExpired": _LOST,
    "TimeoutException": _TIMED_OUT,
    "TrinoConnectionError": _LOST,
}
#: Why a client has no connection, looked for in its error of one alone (:func:`_no_connection`):
#: what an operator acts on.
_REASONS = tuple(
    (re.compile(pattern, re.IGNORECASE), reason)
    for pattern, reason in (
        # What PostgreSQL answers a connection it refuses; first, as libpq writes every address it
        # tried before it.
        (r"database \"[^\"\n]*\" does not exist", "the database does not exist"),
        (r"no pg_hba\.conf entry", "no pg_hba.conf entry allows the connection"),
        (r"role \"[^\"\n]*\" does not exist", "the role does not exist"),
        (r"the database system is starting up", "the server is starting up"),
        (r"connection refused", "connection refused"),
        (r"connection reset", "connection reset"),
        (r"authentication failed|login failed|access denied", "authentication failed"),
        (r"too many (?:clients|connections)|connection slots are", "too many connections"),
        (
            r"could not translate host name|name or service not known|nodename nor servname"
            r"|name resolution",
            "the host's name was not found",
        ),
        (r"certificate", "its certificate was not accepted"),
        (r"timed out|timeout", "timed out"),
    )
)
_SERVER_CLOSED = "server closed the connection unexpectedly"
_GIVEN_UP = "try restarting transaction"
#: What a database or its driver says of its connection, whole, and the sentence it is told as,
#: whatever its case and its white space are.
_CONNECTION_SAID = tuple(
    (re.compile(pattern, re.IGNORECASE), sentence)
    for pattern, sentence in (
        *(
            (
                rf"{sentence}(?: {_SERVER_CLOSED}(?: This probably means the server terminated"
                r" abnormally(?: before or while processing the request\.?)?)?)?",
                sentence,
            )
            for sentence in (
                "terminating connection due to administrator command",
                "terminating connection due to conflict with recovery",
                "terminating connection due to idle-in-transaction timeout",
                "terminating connection due to idle-session timeout",
                "terminating connection due to transaction timeout",
                "terminating connection due to unexpected postmaster exit",
                "terminating connection because of crash of another server process",
            )
        ),
        (
            rf"{_SERVER_CLOSED}(?: This probably means the server terminated abnormally"
            r"(?: before or while processing the request\.?)?)?",
            _SERVER_CLOSED,
        ),
        *(
            (rf"cancell?ing (?:statement|query) due to {why}", f"canceling statement due to {why}")
            for why in (
                "conflict with recovery",
                "lock timeout",
                "statement timeout",
                "transaction timeout",
                "user request",
            )
        ),
        *(
            (
                rf"(?:the )?{what} (?:is|was|has been|already) (?:closed|closing|lost|terminated)"
                r"[!.]?",
                f"the {what} is closed",
            )
            for what in ("connection", "cursor", "pool")
        ),
        (
            r"cannot perform operation: another operation is in progress",
            "cannot perform operation: another operation is in progress",
        ),
        (r"SSL connection has been closed unexpectedly", _SERVER_CLOSED),
        (r"no connection to the server", "no connection to the server"),
        (r"MySQL server has gone away", "MySQL server has gone away"),
        (
            r"Lost connection to MySQL server(?: during query)?",
            "Lost connection to MySQL server during query",
        ),
        (rf"Lock wait timeout exceeded(?:; {_GIVEN_UP})?", "Lock wait timeout exceeded"),
        (
            rf"Deadlock found when trying to get lock(?:; {_GIVEN_UP})?|deadlock detected",
            "deadlock detected",
        ),
        (r"The connection attempt failed\.?|Communications link failure", _LOST),
        (r"database is locked", "database is locked"),
    )
)
#: The clients, by their module, of a database whose SQL raises an error in a statement's own words
#: (BigQuery's ``ERROR``, Spark's ``raise_error``, Trino's ``fail``) that nothing else on it tells
#: apart.
_RAISES = frozenset({"databricks", "google", "impala", "pyathena", "pyhive", "trino"})
#: Oracle's numbers of the same, read of its own driver's errors alone.
_ORACLE_CONNECTION = re.compile(r"ORA-(?:12[0-9]{3}|01013|03113|03114|03135)|DPY-100[12]")
_ORACLE_SENTENCES = {
    "ORA-01013": "the statement was cancelled",
    "ORA-12170": _TIMED_OUT,
    "ORA-12541": "no listener",
}
_ORACLE = ("oracledb", "cx_Oracle")
#: ODBC's codes of the same, which its driver gives and no statement does: a login refused and a
#: driver or a data source not found among them.
_CONNECTION_STATES = re.compile(r"08[0-9A-Z]{3}|HYT0[0-9]|HY008|28000|IM[0-9]{3}")
_STATE_SENTENCES = {
    "28000": "the source refused the login",
    "HY008": "the statement was cancelled",
    "HYT00": _TIMED_OUT,
    "HYT01": _TIMED_OUT,
    "IM002": "the data source or its driver was not found",
    "IM003": "the data source or its driver was not found",
}
#: ClickHouse's code of a statement past its memory, where its message starts: a later one can be a
#: value's.
_CLICKHOUSE_MEMORY = re.compile(
    r"(?:Received ClickHouse exception, code: 241, server response: )?Code: 241\."
)
#: libpq's whole message where the process reading an answer has no memory to hold it: its own, so
#: it has no SQLSTATE.
_LIBPQ_MEMORY = re.compile(
    r"out of memory(?: for query result)?|cannot allocate memory for (?:in|out)put buffer"
)
#: ClickHouse's code of what throwIf raises.
_THROWN = 395
#: Where ClickHouse's parser stopped, and the word it stopped at. A function that parses a value
#: (``formatQuery``) says the same of the value: see :func:`_misplaced`.
_SYNTAX_ERROR = 62
_MISPLACED = re.compile(r"Syntax error: failed at position (?P<at>\d+) \((?P<word>[A-Za-z_]\w*)\)")
#: What DuckDB says of a file it opens before it reads a row: the lock on it (``file_locks``), and
#: that there is none.
_FILE_SAID = re.compile(r"IO Error: (?:Could not set lock on file |No files found that match )")
#: What DuckDB says of a file or an extension its configuration keeps a statement from. The path
#: before it is not told: a statement can take it from a variable a row's value was read into.
_DISABLED = re.compile(
    r"file system operations are disabled by configuration"
    r"|Loading external extensions is disabled through configuration"
)
#: MySQL's words for a column and a table a statement names. It lets no trigger and no function run
#: SQL a value is written in.
_MYSQL_MISSING = re.compile(r"Unknown column '[\w.$]+' in '[a-z ]+'|Table '[\w.$-]+' doesn't exist")
_MYSQL_MISSING_CODES = frozenset({1054, 1146})
#: What a read refused for a grant its login lacks is told as, by the server's number of it: its
#: text names the table, the column and the login. MySQL's ER_TABLEACCESS_DENIED_ERROR,
#: ER_COLUMNACCESS_DENIED_ERROR and ER_DBACCESS_DENIED_ERROR, which share SQLSTATE 42000 with its
#: syntax error.
_MYSQL_GRANTS = {
    1142: "permission denied for the table",
    1143: "permission denied for a column",
    1044: "permission denied for the database",
}
#: SQL Server's of the same (229, 230) as pyodbc words its first diagnostic record, at its start:
#: a later record, or a value a conversion's record quotes, can spell it too.
_SQL_SERVER_GRANT = re.compile(
    r"\[42000\] (?:\[[^\]\n]*\])+The \w+ permission was denied on the "
    r"(?:object|column) '[^\n]*?\((?P<number>229|230)\) \(SQL\w+\)"
)
_SQL_SERVER_GRANTS = {
    "229": "permission denied on the object",
    "230": "permission denied on a column",
}
#: Oracle's of the same, by its number at the start of its message. ORA-00942 is also what Oracle
#: answers for a table that is not there, which it does not tell apart from one the login may not
#: see.
_ORACLE_GRANTS = {
    "ORA-01031": "insufficient privileges",
    "ORA-41900": "missing privilege on the table",
    "ORA-00942": "table or view does not exist, or the login has no privilege on it",
}
#: The start of a message that says what happened, the rest of it a name or a value: told as it is
#: written here.
_SAID_FIRST = tuple(
    (re.compile(start, re.IGNORECASE), start)
    for start in (
        "permission denied",
        "Failed: database has been invalidated",
        "Conflict on tuple deletion",
        "Conflict on update",
        "Catalog write-write conflict",
        "write-write conflict",
    )
)
#: What a connector of DuckDB says it was doing on the database it reads in place, the statement it
#: ran, with the values written in it, and what that database answered.
_ATTACHED = re.compile(
    r"(?P<doing>Failed to (?:execute|prepare|run|fetch|commit)"
    r"(?: (?:query|statement|COPY|header|data|rows|result|for|from|Postgres|MySQL))*)"
    # The statement ends at the first quote and colon outside the values it writes between single
    # quotes: a value can hold the same.
    r"(?: \"(?P<ran>(?:'(?:[^']|'')*+'|[^'])*?)\")?: (?:(?:ERROR|FATAL|PANIC):\s+)?(?P<why>.*)",
    re.DOTALL,
)
_ABSENT = re.compile(
    r"(?:relation|table|schema|column|function) \"(?P<name>[^\"'\n]+)\" does not exist"
)
#: What a database adds under its message: PostgreSQL's fields, and the statement, as it and DuckDB
#: repeat it.
_ADDED = re.compile(r"\s*\n(?:DETAIL|HINT|CONTEXT|QUERY|WHERE|LINE \d+):.*", re.DOTALL)


#: The line of its statement libpq repeats under an error's message.
_LINE = re.compile(r"\nLINE \d+: ")


class _Failed(NamedTuple):
    """What failed, in the names the database gives it."""

    kind: str
    schema: str | None = None
    table: str | None = None
    column: str | None = None
    constraint: str | None = None
    #: The columns the constraint is over, when the database says them (PostgreSQL's DETAIL).
    covers: tuple[str, ...] | None = None
    #: The other table of a foreign key, when the database says it.
    other: str | None = None


_KIND_OF_STATE = {
    "23502": "not_null",
    "23503": "foreign_key",
    "23505": "unique",
    "23514": "check",
    "23P01": "exclusion",
}

#: The kinds of a constraint's failure, which a code shares and the database's words tell apart.
_INTEGRITY = frozenset({"not_null", "foreign_key", "unique", "check", "exclusion"})
#: What failed, by the SQLSTATE a driver other than PostgreSQL's gives (pyodbc's first, a
#: Snowflake's): an SQLSTATE not here is told by its condition.
_KINDS_OF_STATE = {
    **_KIND_OF_STATE,
    "22018": "convert",
    "22P02": "convert",
    "22007": "convert",
    "22012": "zero",
    "21000": "rows",
    "22003": "range",
    "22001": "column_value",
    "23000": _INTEGRITY,
}
#: MySQL's numbers of the same (its ER_ codes), of the errors whose words are MySQL's own: SIGNAL
#: (1644) raises a statement's.
_MYSQL_KINDS = {
    1062: "unique",
    1586: "unique",
    1048: "not_null",
    3819: "check",
    4025: "check",
    1451: "foreign_key",
    1452: "foreign_key",
    1264: "column_value",
    1265: "column_value",
    1366: "column_value",
    1406: "column_value",
    1292: "convert",
    1365: "zero",
    1242: "rows",
    1690: "range",
}
#: ClickHouse's codes of the same: ILLEGAL_DIVISION, INCORRECT_RESULT_OF_SCALAR_SUBQUERY,
#: DECIMAL_OVERFLOW, VALUE_IS_OUT_OF_RANGE_OF_DATA_TYPE and CANNOT_CONVERT_TYPE. throwIf (395)
#: raises a statement's words.
_CLICKHOUSE_KINDS = {
    153: "zero",
    125: "rows",
    407: "range",
    321: "range",
    70: "convert",
}
_MYSQL_SIGNAL = 1644
_MYSQL = frozenset({"pymysql", "MySQLdb", "mysql", "aiomysql", "asyncmy"})
#: SQL Server's numbers of the same, as pymssql gives them: RAISERROR and THROW raise a statement's
#: words at 50000 and above.
_SQL_SERVER_KINDS = {
    2627: "unique",
    2601: "unique",
    515: "not_null",
    547: frozenset({"check", "foreign_key"}),
    2628: "column_value",
    8152: "column_value",
    241: "convert",
    245: "convert",
    8114: "convert",
    8134: "zero",
    512: "rows",
    220: "range",
    232: "range",
    8115: "range",
}
#: Oracle's numbers of the same: RAISE_APPLICATION_ERROR raises a statement's words as ORA-20000
#: to ORA-20999.
_ORACLE_KINDS = {
    "ORA-00001": "unique",
    "ORA-02290": "check",
    "ORA-02291": "foreign_key",
    "ORA-02292": "foreign_key",
    "ORA-01400": "not_null",
    "ORA-01407": "not_null",
    "ORA-12899": "column_value",
    "ORA-01722": "convert",
    "ORA-01841": "convert",
    "ORA-01843": "convert",
    "ORA-01847": "convert",
    "ORA-01858": "convert",
    "ORA-01861": "convert",
    "ORA-01476": "zero",
    "ORA-01427": "rows",
    "ORA-01426": "range",
    "ORA-01438": "range",
}
#: No kind: the error is told by its condition.
_NO_KIND: frozenset[str] = frozenset()


def _kinds(kind: str | frozenset[str] | None) -> frozenset[str]:
    return _NO_KIND if kind is None else kind if isinstance(kind, frozenset) else frozenset({kind})


_NAME = r"[^'\"`\n]+"
#: A type as a database writes it: its words, its size, its array brackets.
_TYPE = (
    r"(?:[A-Za-z][A-Za-z0-9_]*)(?: (?:precision|varying|with(?:out)? time zone))?"
    r"(?:\(\d+(?:, ?\d+)?\))?(?:\[\d*\])*"
)
#: The quotes a database writes a value of a row between.
_QUOTES = re.compile(r"['\"`]")
#: How each database words what failed, PostgreSQL's first (as another engine's connector repeats
#: it). A value the message holds is never captured. Each is read from the start of the message,
#: past the database's own words alone: none of them is quoted, so a value a message quotes is
#: never read for the kind of failure, only for a name after the words that say it.
_WORDED: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (kind, re.compile(rf"[^'\"`\n]*?(?:{pattern})", re.IGNORECASE | re.DOTALL))
    for kind, pattern in (
        (
            "not_null",
            rf"null value in column \"(?P<column>{_NAME})\"(?: of relation \"(?P<table>{_NAME})\")? "
            r"violates not-null",
        ),
        (
            "check",
            rf"new row for relation \"(?P<table>{_NAME})\" violates check constraint "
            rf"\"(?P<constraint>{_NAME})\"",
        ),
        ("unique", rf"violates unique constraint \"(?P<constraint>{_NAME})\""),
        (
            "foreign_key",
            rf"on table \"(?P<table>{_NAME})\" violates foreign key constraint "
            rf"\"(?P<constraint>{_NAME})\"",
        ),
        ("exclusion", rf"violates exclusion constraint \"(?P<constraint>{_NAME})\""),
        # DuckDB, SQLite
        ("not_null", r"NOT NULL constraint failed: (?P<table>[\w$]+)\.(?P<column>[\w$]+)"),
        ("check", rf"CHECK constraint failed on table \"(?P<table>{_NAME})\""),
        ("check", r"CHECK constraint failed"),
        ("unique", r"UNIQUE constraint failed(?:: (?P<table>[\w$]+)\.[\w$]+)?"),
        ("unique", r"duplicate key \".*violat|constraint violat\w+: duplicate key"),
        ("foreign_key", r"FOREIGN KEY constraint failed|violates foreign key constraint"),
        # MySQL, MariaDB
        (
            "unique",
            r"Duplicate entry '.*' for key '(?:(?P<table>[\w$]+)\.)?(?P<constraint>[\w$]+)'",
        ),
        ("not_null", r"Column '(?P<column>[\w$]+)' cannot be null"),
        ("check", r"Check constraint '(?P<constraint>[\w$]+)' is violated"),
        (
            "check",
            r"CONSTRAINT `(?P<constraint>[^`\n]+)` failed for `(?P<schema>[^`\n]+)`\."
            r"`(?P<table>[^`\n]+)`",
        ),
        (
            "foreign_key",
            r"a foreign key constraint fails \(`(?P<schema>[^`\n]+)`\.`(?P<table>[^`\n]+)`, "
            r"CONSTRAINT `(?P<constraint>[^`\n]+)`",
        ),
        (
            "column_value",
            r"value(?:: '.*')? for column (?:(?:`(?P<schema>[^`\n]+)`\.)?`(?P<table>[^`\n]+)`\.)?"
            r"['`](?P<column>[\w$]+)['`](?= at row|$)",
        ),
        ("column_value", r"Data (?:too long|truncated) for column '(?P<column>[\w$]+)'"),
        # SQL Server
        (
            "unique",
            r"Violation of (?:UNIQUE|PRIMARY) KEY constraint '(?P<constraint>[^'\n]+)'\. Cannot "
            r"insert duplicate key in object '(?P<schema>[^'.\n]+)\.(?P<table>[^'.\n]+)'",
        ),
        (
            "unique",
            r"duplicate key row in object '(?P<schema>[^'.\n]+)\.(?P<table>[^'.\n]+)' with unique "
            r"index '(?P<constraint>[^'\n]+)'",
        ),
        (
            "not_null",
            r"Cannot insert the value NULL into column '(?P<column>[^'\n]+)', table "
            r"'(?:[^'.\n]+\.)?(?P<schema>[^'.\n]+)\.(?P<table>[^'.\n]+)'",
        ),
        (
            "check",
            r"conflicted with the CHECK constraint \"(?P<constraint>[^\"\n]+)\"\. The conflict "
            r"occurred in database \"[^\"\n]+\", table \"(?P<schema>[^\".\n]+)\.(?P<table>[^\".\n]+)\"",
        ),
        (
            "foreign_key",
            r"conflicted with the (?:FOREIGN KEY|REFERENCE) constraint \"(?P<constraint>[^\"\n]+)\"",
        ),
        (
            "column_value",
            r"would be truncated in table '(?:[^'.\n]+\.)?(?P<schema>[^'.\n]+)\.(?P<table>[^'.\n]+)', "
            r"column '(?P<column>[^'\n]+)'",
        ),
        # Oracle
        ("unique", r"unique constraint \((?P<schema>[\w$]+)\.(?P<constraint>[\w$]+)\) violated"),
        ("check", r"check constraint \((?P<schema>[\w$]+)\.(?P<constraint>[\w$]+)\) violated"),
        (
            "foreign_key",
            r"integrity constraint \((?P<schema>[\w$]+)\.(?P<constraint>[\w$]+)\) violated",
        ),
        (
            "not_null",
            r"cannot (?:insert|update) (?:\(?\"?NULL\"?\)? ?)?(?:NULL )?(?:into|to NULL)? ?"
            r"\(\"(?P<schema>[^\"\n]+)\"\.\"(?P<table>[^\"\n]+)\"\.\"(?P<column>[^\"\n]+)\"\)",
        ),
        (
            "column_value",
            r"value too large for column \"(?P<schema>[^\"\n]+)\"\.\"(?P<table>[^\"\n]+)\"\."
            r"\"(?P<column>[^\"\n]+)\"",
        ),
        # A cast, as each database words it: its type is what follows the value.
        (
            "convert",
            rf"(?:convert|cast|parse) .*['\"] (?:to|as) (?:data type )?\"?{_TYPE}\"?"
            r"(?=$|[.:;,)\n]| when | because )",
        ),
        ("convert", rf"cannot be cast to \"{_TYPE}\""),
        ("convert", rf"converting the \w+ value .* to data type {_TYPE}(?=[.\n]|$)"),
        (
            "convert",
            rf"cast(?:ed)? .*(?:destination type|to type) {_TYPE}(?=$|[.:;,)\n]| when | failed)",
        ),
        ("convert", r"invalid (?:date|time|timestamp|interval|uuid|json)\b"),
        ("convert", r"Malformed JSON\b"),
        ("convert", r"Bad \w+ value\b"),
        # Spark's and Databricks' error class, which starts its message
        ("convert", r"\[CAST_INVALID_INPUT\]"),
        ("zero", r"\[DIVIDE_BY_ZERO\]"),
        ("range", r"\[(?:CAST_OVERFLOW|ARITHMETIC_OVERFLOW|NUMERIC_VALUE_OUT_OF_RANGE)\]"),
        ("zero", r"division by zero|divide by zero|divisor is equal to zero"),
        ("rows", r"more than one row|multiple rows|cardinality violation"),
        ("range", r"out of range|overflow"),
    )
)

#: How much of a message is read for what failed, from its start and from its end.
_READ_OF_A_MESSAGE = 1500

#: The start of a message that says which error it is and holds no value: DuckDB's kind (read of
#: DuckDB's own errors alone), and Oracle's number.
_KIND_OF_DUCKDB = re.compile(r"[A-Z][A-Za-z]*(?: [A-Za-z]+){0,3} Error: ")
_NUMBER_OF_ORACLE = re.compile(r"ORA-[0-9]{5}: ")
#: What a value that could not be converted is told as, on every engine. The message that says so
#: quotes the value whole, and the value can name any type and end the message where it chooses:
#: neither the type nor anything else is read from it. Which engine's error it is, is read from what
#: the engine gives apart from its text (DuckDB's class, Trino's name, ClickHouse's code), or from
#: PostgreSQL's words before the value it quotes.
_CONVERTED = "a value could not be converted"
#: Trino's names of a cast that failed over a value.
_TRINO_CASTS = frozenset({"INVALID_CAST_ARGUMENT"})
#: ClickHouse's codes of a value it could not parse as a type: CANNOT_PARSE_TEXT,
#: CANNOT_PARSE_INPUT_ASSERTION_FAILED, CANNOT_PARSE_DATE, CANNOT_PARSE_DATETIME,
#: CANNOT_PARSE_NUMBER, CANNOT_PARSE_UUID, CANNOT_PARSE_BOOL, CANNOT_PARSE_IPV4, CANNOT_PARSE_IPV6
#: and UNKNOWN_ELEMENT_OF_ENUM.
_CLICKHOUSE_CASTS = frozenset({6, 27, 38, 41, 72, 376, 467, 675, 676, 691})
#: The same, where ClickHouse's message starts: a later one can be a value's.
_CLICKHOUSE_CAST = re.compile(
    r"(?:Received ClickHouse exception, code: \d+, server response: )?Code: (?P<code>\d+)\."
)
#: PostgreSQL's sentences of a value it quotes, whole, as DuckDB repeats a database it attaches
#: (the fields PostgreSQL adds under them after), and what each is told as. The value is between
#: the quotes and can hold anything: a source's function can RAISE a row's value as its message,
#: so a message is told as one only where it is the whole sentence.
_POSTGRES_QUOTING = tuple(
    (re.compile(rf"{sentence}(?:{_ADDED.pattern})?\s*", re.DOTALL), told_as)
    for sentence, told_as in (
        (
            r'(?:invalid input syntax for type|invalid input value for enum) (?:"[^"\n]*"|[^:"\n])+?'
            r': ".*"',
            _CONVERTED,
        ),
        (
            r'value ".*" is out of range for type (?:smallint|integer|bigint|oid|real'
            r"|double precision)",
            "value out of range",
        ),
        (r'date/time field value out of range: ".*"', "value out of range"),
    )
)
#: PostgreSQL's sentences of what failed that quote no value, whole, as DuckDB repeats a database
#: it attaches, and the kind each is: as :data:`_POSTGRES_QUOTING`, a source's function's RAISE of
#: a value is read as one only where it is equal to one.
_POSTGRES_SAID = tuple(
    (kind, re.compile(sentence))
    for kind, sentence in (
        (
            "not_null",
            rf'null value in column "(?P<column>{_NAME})"(?: of relation "(?P<table>{_NAME})")? '
            r"violates not-null constraint",
        ),
        (
            "check",
            rf'new row for relation "(?P<table>{_NAME})" violates check constraint '
            rf'"(?P<constraint>{_NAME})"',
        ),
        ("unique", rf'duplicate key value violates unique constraint "(?P<constraint>{_NAME})"'),
        (
            "foreign_key",
            rf'(?:insert or update|update or delete) on table "(?P<table>{_NAME})" violates foreign '
            rf'key constraint "(?P<constraint>{_NAME})"(?: on table "{_NAME}")?',
        ),
        (
            "exclusion",
            rf'conflicting key value violates exclusion constraint "(?P<constraint>{_NAME})"',
        ),
        ("zero", r"division by zero"),
        ("rows", r"more than one row returned by a subquery used as an expression"),
        (
            "range",
            r"numeric field overflow|value overflows numeric format"
            r"|value out of range: (?:over|under)flow"
            r"|(?:smallint|integer|bigint|date|timestamp|interval) out of range",
        ),
    )
)
#: DuckDB's own sentence of a key two transactions both wrote, whole, as its commit says it.
_DUCKDB_DUPLICATE = re.compile(
    r'PRIMARY KEY or UNIQUE constraint violation: duplicate key ".*"', re.DOTALL
)
#: DuckDB's own sentences of a conflict between transactions, whole, as its commit says them
#: after ``Failed to commit``, and what each is told as: the key it names is not told.
_DUCKDB_CONFLICT = (
    (re.compile(r'write-write conflict on key: ".*"', re.DOTALL), "write-write conflict"),
    (
        re.compile(r'Catalog write-write conflict on \w+ with ".*"', re.DOTALL),
        "Catalog write-write conflict",
    ),
    (re.compile(r"Conflict on tuple deletion!?"), "Conflict on tuple deletion"),
    (re.compile(r"Conflict on update!?"), "Conflict on update"),
)
#: PostgreSQL's sentence of a grant a login lacks, whole, told without the name it ends with.
_POSTGRES_DENIED = re.compile(
    r"permission denied for (?:table|view|materialized view|foreign table|sequence|schema"
    r"|database|function|procedure|routine|aggregate|type|domain|language|large object"
    r"|tablespace|foreign-data wrapper|foreign server|column \S+ of relation) \S+"
)
#: DuckDB's errors of a value, by class.
_DUCKDB_SAYS = {
    "ConversionException": _CONVERTED,
    "OutOfMemoryException": "out of memory",
    "OutOfRangeException": "value out of range",
}
#: PostgreSQL's words of a value a type refuses, its quoted value out: the type is the statement's.
_OF_A_TYPE = re.compile(
    r"(?:invalid input syntax for type|value is out of range for type|value too long for type"
    r"|cannot cast jsonb \w+ to type) [\w ]+(?:\[\])*"
)
#: The size a message writes after a type's name, which is told by its name alone.
_SIZE = re.compile(r"(?<=\w)\(-?\d+(?:, ?-?\d+)?\)")
#: PostgreSQL's sentences of a value, its quoted value out, that name nothing of it: an extension's
#: or a function's own can write one with no quotes around it, so no other is told.
_OF_A_VALUE = re.compile(
    r"division by zero"
    r"|value (?:overflows numeric format|out of range: (?:over|under)flow)|numeric field overflow"
    r"|negative substring length not allowed"
    r"|date/time field value out of range"
    r"|more than one row returned by a subquery used as an expression"
    r"|new row violates check option for view"
    r"|cannot take (?:logarithm of (?:zero|a negative number)|square root of a negative number)"
)
#: The same that name a type, or an enum: told to no role (:func:`_untyped`).
_OF_A_TYPED_VALUE = re.compile(
    r"(?:smallint|integer|bigint|date|timestamp|interval) out of range"
    r"|malformed (?:array|range|multirange|record) literal|invalid input value for enum [\w.]+"
)
#: What a role is told of a value a type refused, by its SQLSTATE alone: a statement can choose
#: its cast by a row's value, and read the value back from which of PostgreSQL's sentences of the
#: SQLSTATE is told, each of a type (``integer out of range``, ``numeric field overflow``).
_UNTYPED = {
    "22P02": _CONVERTED,
    "22007": _CONVERTED,
    "22003": "value out of range",
    "22008": "value out of range",
}
#: The other SQLSTATEs of a value that PostgreSQL words in more than one sentence: a role is told
#: their condition's name.
_OF_SEVERAL_SENTENCES = frozenset({"2201E"})

#: The function each engine's own error is raised with, by which a form of Provisa's calls it; a
#: PostgreSQL that runs forms has ``provisa_raise`` (``metadata_server_forms.RAISE_FUNCTIONS_SQL``).
_RAISED_WITH = {"duckdb": "error", "trino": "fail", "clickhouse": "throwif"}
#: The fixed words each engine's own raise opens its message with, by the function it is raised
#: with: the message it was given follows them. DuckDB's error() (its Arrow reader's OSError the
#: same), and the ValueError a Python function of Provisa's raises in it (``duckdb_pg_numeric``);
#: Trino's fail() (none); ClickHouse's throwIf() (its code, as a driver may prefix it).
_OPENED_BY_ITS_RAISE = {
    _RAISED_WITH["duckdb"]: re.compile(
        r"Invalid Input Error: (?:Python exception occurred while executing the UDF: ValueError: )?"
    ),
    _RAISED_WITH["trino"]: re.compile(""),
    _RAISED_WITH["clickhouse"]: re.compile(
        rf"(?:Received ClickHouse exception, code: {_THROWN}, server response: )?"
        rf"Code: {_THROWN}\.\s+DB::Exception: "
    ),
}


class _Told:
    """An error of a source already told as :func:`source_errors` tells it."""

    def __str__(self) -> str:
        return self.__dict__["said"]

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.__dict__['said']!r})"


#: What an instance of a driver's error may hold that is read by its name. Anything else it holds
#: (a response, a parameter list, the server's own fields) goes with it.
_CODES = ("code", "errno", "error_code", "error_name", "error_type", "query_id", "status_code")
#: What a driver's error gives of itself through a property or a slot: hidden, so that nothing
#: reads the database's own answer through the error that replaced it.
_HIDDEN = (
    "diag",
    "pgerror",
    "pgresult",
    "pgconn",
    "cursor",
    "orig",
    "statement",
    "params",
    "detail",
)


@functools.lru_cache(maxsize=None)  # one for each error class of the installed drivers
def _told_class(cls: type[Exception]) -> type[Exception]:
    """``cls`` as an error already told: its subclass, by its name, so what catches or reads it by
    its class or its name does as before."""
    hidden = {name: None for name in (*_HIDDEN, *_CODES, "message") if hasattr(cls, name)}
    states = {name: None for name in ("sqlstate", "pgcode") if hasattr(cls, name)}
    body = {"__module__": cls.__module__, "__qualname__": cls.__qualname__, **hidden, **states}
    # A JDBC driver's is a Java class, which Python cannot extend: the nearest Python class it is
    # of stands for it (DB-API's Error for a java.sql.SQLException).
    base = next(
        of for of in cls.__mro__ if issubclass(of, Exception) and type(of).__module__ != "_jpype"
    )
    return type(cls.__name__, (_Told, base), body)


def _made(of: Exception, said: str, sqlstate: str | None) -> Exception:
    """The error that stands for ``of``: of its class, saying ``said``."""
    cls = _told_class(type(of))
    new = cls.__new__(cls)
    number = of.args[0] if of.args and isinstance(of.args[0], int) else None
    new.args = (said,) if number is None else (number, said)
    held = new.__dict__
    held.update(said=said, message=said)
    for name in _CODES:
        value = getattr(of, name, None)
        if isinstance(value, int) or (isinstance(value, str) and re.fullmatch(r"\w{1,64}", value)):
            held[name] = value
    if sqlstate is not None:
        for name in ("sqlstate", "pgcode"):
            if hasattr(type(of), name) or name in getattr(of, "__dict__", {}):
                held[name] = sqlstate
        if hasattr(type(of), "diag"):
            held["diag"] = SimpleNamespace(sqlstate=sqlstate, message_primary=said)
    return new


@contextmanager
def source_errors(
    statement: BoundStatement | None = None, *, of_a_role: bool = False
) -> Iterator[None]:
    """Around ``statement`` as a driver or an engine runs it: an error the database raises leaves
    as :func:`told` tells it, with nothing of the database's own exception."""
    try:
        yield
    except Exception as exc:
        failure = told(exc, statement, of_a_role=of_a_role)
        if failure is exc:
            raise
        try:
            raise failure
        finally:
            # Set as it was raised here, inside the handling of the database's own.
            failure.__context__ = None


class SourceBatches:
    """``batches`` of ``statement``'s answer, an error met in pulling one told as
    :func:`source_errors` tells it: a stream's rows are read after the call that opened it."""

    __slots__ = ("_batches", "_statement")

    def __init__(self, batches: Iterable[Any], statement: BoundStatement | None) -> None:
        self._batches = iter(batches)
        self._statement = statement

    def __iter__(self) -> Iterator[Any]:
        return self

    def __next__(self) -> Any:
        # Not under source_errors, which would read the end of the batches as an error.
        try:
            return next(self._batches)
        except StopIteration:
            raise
        except Exception as exc:
            failure = told(exc, self._statement)
            if failure is exc:
                raise
            try:
                raise failure
            finally:
                failure.__context__ = None

    def close(self) -> None:
        close = getattr(self._batches, "close", None)
        if close is not None:
            close()


def told_stream(result: Any, statement: BoundStatement | None) -> Any:
    """``result``, the answer an engine gave of ``statement``, its batches pulled through
    :class:`SourceBatches` when it is a stream."""
    from provisa.executor.result import StreamingQueryResult

    if isinstance(result, StreamingQueryResult):
        result.read_through(lambda batches: SourceBatches(batches, statement))
    return result


def told(
    exc: Exception, statement: BoundStatement | None = None, *, of_a_role: bool = False
) -> Exception:
    """``exc`` as what a source or an engine raised running ``statement``: itself when it is not a
    database's, or no value of a row can be in it; else the error that stands for it.
    ``of_a_role``: the statement is a role's, and what the role is served is not known here, so no
    name of the source's is told."""
    names = _Names(statement, of_a_role or (statement is not None and statement.of_a_role))
    return _told(exc, names, _Seen())


class _Seen(dict[int, BaseException]):
    """Each error already told in one call of :func:`told`, by its id, and what it is told as (an
    error can be its own cause, through others, and a group the cause of its own member).
    ``leading_to``: by a group's id, each (error, link) that leads to the group while its members
    are told, pointed at the group told once it is."""

    def __init__(self) -> None:
        super().__init__()
        self.leading_to: dict[int, list[tuple[BaseException, str]]] = {}


def _told(exc: Exception, names: _Names, seen: _Seen) -> Exception:
    """:func:`told` of ``exc``, of a group each of its members."""
    if isinstance(exc, ExceptionGroup):
        said = _told_group(exc, names, seen)
        if not isinstance(said, ExceptionGroup):
            raise TypeError(f"an ExceptionGroup is told as one, not as {type(said).__name__}")
        return said
    under = _wrapped(exc)
    if _own_values(names.statement, _raises_with(exc)) and not _out_of_memory(
        exc if under is None else under
    ):
        raised = from_engine(exc)
        if raised is not None:
            return _told_as(exc, raised, str(raised))
        return _without_notes(_unmarked(exc if under is None else _made_around(exc, under)))
    said = _told_alone(exc, names) if _of_a_database(exc) else exc
    if said is exc:
        _tell_what_led_to(exc, names, seen)
    return _without_notes(_unmarked(said))


def _told_group(group: BaseExceptionGroup, names: _Names, seen: _Seen) -> BaseExceptionGroup:
    """``group`` with each of its members told by the rule every error is: itself where none
    changes, else the same group of the members told, raised from what it was raised from."""
    earlier = seen.get(id(group))
    # A group's id is only ever the group's, or its told.
    if isinstance(earlier, BaseExceptionGroup):
        return earlier
    seen[id(group)] = group  # what a member that leads back to it meets, until it is told
    seen.leading_to[id(group)] = []
    members = [_told_member(member, names, seen) for member in group.exceptions]
    said = group
    if any(told_as is not member for told_as, member in zip(members, group.exceptions)):
        said = group.derive(members)
        said.__cause__, said.__context__ = group.__cause__, group.__context__
        said.__suppress_context__ = group.__suppress_context__
        said.__traceback__ = group.__traceback__
        seen[id(group)] = said
    for at, link in seen.leading_to.pop(id(group)):
        setattr(at, link, said)
    _tell_what_led_to(said, names, seen, again=True)
    return _without_notes(said)


def _told_member(member: BaseException, names: _Names, seen: _Seen) -> BaseException:
    """A member of a group, told: an error by :func:`_told`, a group of a ``BaseExceptionGroup``
    by :func:`_told_group`, and any other (``KeyboardInterrupt``) itself, what led to it told."""
    if isinstance(member, Exception):
        return _told(member, names, seen)
    if isinstance(member, BaseExceptionGroup):
        return _told_group(member, names, seen)
    _tell_what_led_to(member, names, seen)
    return _without_notes(member)


def _without_notes[E: BaseException](exc: E) -> E:
    """``exc`` without the notes added to it (``add_note``): a library's, which can repeat a
    statement or a value. Nothing of Provisa's adds one."""
    if "__notes__" in getattr(exc, "__dict__", ()):
        del exc.__notes__
    return exc


def _wrapped(exc: Exception) -> Exception | None:
    """The driver's own error in SQLAlchemy's ``exc``, whose text repeats the statement and its
    values; pyexasol's under Exasol's websocket DBAPI driver's, whose own is empty and whose
    cause it is (``pg_error.driver_sqlstate``): the error told keeps no cause, so Exasol's code was
    lost with it (functions run 52054943529)."""
    under = getattr(exc, "orig", None)
    under = under if isinstance(under, Exception) else None
    return _exasol_beneath(exc if under is None else under) or under


def _exasol_beneath(exc: Exception) -> Exception | None:
    """pyexasol's error that Exasol's websocket DBAPI driver's empty ``exc`` was raised from."""
    cause = exc.__cause__
    if _root(exc) != "exasol" or exc.args or not isinstance(cause, Exception):
        return None
    return exasol_error(cause)


def _made_around(exc: Exception, alone: Exception) -> Exception:
    """The error that stands for SQLAlchemy's ``exc``, saying what the driver's ``alone`` does."""
    exasol = exasol_error(alone)
    # pyexasol's verbose text adds the connection's details and the statement.
    made = _made(exc, str(alone) if exasol is None else exasol.message, None)
    made.__dict__["sqlstate"] = driver_sqlstate(alone)
    return made


def _told_as(exc: Exception, raised: PostgresError, said: str) -> Exception:
    """The error that stands for ``exc``, by which a macro or a function of Provisa's ``raised``
    PostgreSQL's own: ``said``, with no mark, its SQLSTATE on it as a driver's error has it."""
    made = _made(exc, said, raised.sqlstate)
    made.__dict__["sqlstate"] = raised.sqlstate
    return made


def _unmarked(exc: Exception) -> Exception:
    """``exc``, whose text repeats the statement it is of, without a mark the statement holds."""
    said = str(exc)
    shown = without_marks(said)
    return exc if shown == said else _made(exc, shown, driver_sqlstate(exc))


class _Names(NamedTuple):
    """Whose names an error is told in."""

    statement: BoundStatement | None = None
    of_a_role: bool = False


def _told_alone(exc: Exception, names: _Names) -> Exception:
    """:func:`told` of a database's own ``exc``, whatever it was raised from."""
    from provisa.executor.errors import SystemCatalogUnavailable

    if isinstance(exc, (_Told, SystemCatalogUnavailable)):  # the latter Provisa's own words
        return exc
    under = _wrapped(exc)
    if under is not None:
        return _made_around(exc, _told_alone(under, names))
    marked = _marked(exc, names)
    if marked is not None:
        if _of_a_form(marked) is None:
            # Under the mark with an SQLSTATE no form of Provisa's raises: a statement wrote it,
            # and what it wrote after it is not read.
            return _told_as(exc, PostgresError(_INTERNAL, ""), _words_of(_INTERNAL))
        written = _written_raise(exc, marked, names.statement)
        if written is not None:
            return written
        # An error a catalog macro raised (pg_error.raising).
        return _told_as(exc, marked, _macro_said(marked))
    raised = _of_a_form(_raised_by_provisa_raise(exc))
    if raised is not None:
        written = _written_raise(exc, raised, names.statement)
        if written is not None:
            return written
    if isinstance(exc, DatabasePostgresError):  # the same, its mark read already
        return _told_read(exc, names)
    diag = getattr(exc, "diag", None)
    if diag is not None and getattr(diag, "sqlstate", None):
        fields = {name: getattr(diag, name, None) for name in _FIELDS.values()}
        return _told_postgres(exc, fields, names)
    text = _text(exc)
    if _out_of_memory(exc):
        opening = _KIND_OF_DUCKDB.match(text) if _is_duckdb(exc) else None
        sqlstate = driver_sqlstate(exc)
        said = (opening.group(0) if opening else "") + _condition(exc, sqlstate)
        return _made(exc, said, sqlstate)
    if _is_duckdb(exc):
        return _told_duckdb(exc, text, names)
    if _cast_failed(exc, text):
        return _made(exc, _CONVERTED, driver_sqlstate(exc))
    if _before_a_row(exc, text):
        return exc
    connection = _of_the_connection(exc, text)
    if connection is not None:
        return _made(exc, connection, driver_sqlstate(exc))
    of_oracle = _root(exc) in _ORACLE and not _in_any_words(exc, text)
    opening = _NUMBER_OF_ORACLE.match(text) if of_oracle else None
    said = _what_failed(exc, text, names)
    return _made(exc, (opening.group(0) if opening else "") + said, driver_sqlstate(exc))


def _of_a_form(raised: PostgresError | None) -> PostgresError | None:
    """``raised``, read under Provisa's mark, where its SQLSTATE is one Provisa raises with."""
    return raised if raised is not None and raised.sqlstate in STATES else None


def _marked(exc: Exception, names: _Names) -> PostgresError | None:
    """What a form of Provisa's raised under its mark in ``exc``, read only where Provisa wrote
    the mark: directly after the fixed words its engine's own raise opens the message with
    (:data:`_OPENED_BY_ITS_RAISE`), of a statement that raises no value through it
    (:func:`_raises_a_value`) and, on Trino and ClickHouse, writes the mark with that SQLSTATE
    (every form of Provisa's there writes it in the statement; on DuckDB a macro or a function of
    Provisa's writes it in its body); or where the statement sent
    writes the mark with that SQLSTATE (PostgreSQL's provisa_raise, whose RAISE can be a source's
    function's of a value; a cast's refusal; MySQL's echo of an expression), the mark then where
    the engine quotes a value. A statement not known is honoured only when it is not a role's:
    Provisa's own. A mark in a source's words anywhere else is a value's."""
    text = _text(exc)
    raised = raised_in(text)
    if raised is None:
        return None
    statement = names.statement
    if _raised_by_its_engine(exc, text):
        raises_with = _raises_with(exc)
        opened = _OPENED_BY_ITS_RAISE[raises_with].match(text)
        if opened is None or not text.startswith(MARK, opened.end()):
            return None
        if statement is None:
            return None if names.of_a_role else raised
        if _raises_a_value(statement, raises_with):
            return None
        if raises_with != _RAISED_WITH["duckdb"] and not _writes_the_mark(
            statement, raised.sqlstate
        ):
            return None
        return raised
    return raised if _writes_the_mark(statement, raised.sqlstate) else None


def _raises_a_value(statement: BoundStatement, raises_with: str) -> bool:
    """Whether ``statement`` calls its engine's raise ``raises_with`` on a message that is neither
    a constant nor starts with Provisa's mark: a value it reads can then be the message, mark and
    all (ClickHouse's throwIf takes a column's, or a subquery's). A form of Provisa's writes the
    mark first; a macro or a function of Provisa's that raises is called by its own name, its body
    writing the mark first; a constant holds no row's value. A call written anywhere, a string's
    included, counts: the mark is then not honoured, and nothing is read of the value."""
    call = re.compile(rf'(?<![\w$])"?{raises_with}"?\s*\(\s*', re.IGNORECASE)
    text = statement.text
    for called in call.finditer(text):
        at = _argument(text, called.end(), _MESSAGE_ARGUMENT[raises_with])
        if at is None:
            continue  # no message: the engine raises its own words
        if not text.startswith(f"'{MARK}", at) and _CONSTANT.match(text, at) is None:
            return True
    return False


#: Which argument of each engine's raise is its message, counted from 0.
_MESSAGE_ARGUMENT = {
    _RAISED_WITH["duckdb"]: 0,
    _RAISED_WITH["trino"]: 0,
    _RAISED_WITH["clickhouse"]: 1,
}
#: A string constant that is the whole of a call's argument.
_CONSTANT = re.compile(r"'(?:[^']|'')*'\s*[,)]")
#: What ``_argument`` steps over whole: a string, or a quoted name.
_QUOTED = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")


def _argument(text: str, start: int, index: int) -> int | None:
    """Where argument ``index`` of the call whose arguments start at ``start`` in ``text`` starts;
    None where the call ends before it."""
    depth, at = 0, start
    while index:
        if at >= len(text):
            return None
        quoted = _QUOTED.match(text, at)
        if quoted is not None:
            at = quoted.end()
            continue
        char = text[at]
        if char in "([":
            depth += 1
        elif char in ")]":
            if depth == 0:
                return None
            depth -= 1
        elif char == "," and depth == 0:
            index -= 1
        at += 1
    while at < len(text) and text[at].isspace():
        at += 1
    return at


def _raised_by_its_engine(exc: Exception, text: str) -> bool:
    """Whether ``exc`` is what the raise a form of Provisa's calls raises (:data:`_RAISED_WITH`):
    of :func:`_of_the_client` but for MySQL's SIGNAL, which no form calls, or DuckDB's error as
    its Arrow reader raises it in a later batch."""
    if type(exc) is OSError:
        return text.startswith("Invalid Input Error: ")
    return _of_the_client(exc, text) and _root(exc) not in _MYSQL


def _writes_the_mark(statement: BoundStatement | None, sqlstate: str) -> bool:
    """Whether ``statement`` writes Provisa's mark with ``sqlstate`` after it."""
    if statement is None:
        return False
    return f"{MARK} {sqlstate}" in statement.text


def _told_read(exc: DatabasePostgresError, names: _Names) -> Exception:
    """:func:`_told_alone` of the error DuckDB's Arrow reader raised under the mark, read already
    (``duckdb_arrow.answered_batches``): where the mark is not one Provisa wrote, as the engine's
    own error of the message is told."""
    cause = exc.__cause__
    if isinstance(cause, OSError) and _marked(cause, names) is None:
        from provisa.codehost.duckdb_sql import engine_error

        return _told_alone(engine_error(cause), names)
    sqlstate = _INTERNAL
    if _of_a_form(exc) is not None:
        sqlstate = exc.sqlstate
        # What raised it is in DuckDB's message alone: with no cause it is not known.
        if isinstance(cause, OSError):
            said = _written_words(cause, exc, names.statement)
            if said is not None:
                return _made(exc, said, sqlstate)
    return _made(exc, _macro_said(PostgresError(sqlstate, str(exc))), sqlstate)


def _macro_said(raised: PostgresError) -> str:
    """What is said of the error a macro or a function of Provisa's ``raised`` over a row: its
    message without the value, where that is a sentence Provisa raises, Provisa's refusal of a
    value its registered size does not hold whole, else its condition."""
    message = str(raised)
    if raised_whole(raised.sqlstate, message):
        return message
    if raised.sqlstate == "22003" and SIZE_NOT_HELD.fullmatch(message):
        return message
    message = _unvalued(message)
    return message if raised_whole(raised.sqlstate, message) else _words_of(raised.sqlstate)


def _told_duckdb(exc: Exception, text: str, names: _Names) -> Exception:
    """:func:`_told_alone` of DuckDB's ``exc``: its own, or that of a database it reads in place."""
    opening = _KIND_OF_DUCKDB.match(text)
    kind = opening.group(0) if opening else ""
    if type(exc).__name__ == "ConversionException":
        # The value DuckDB could not convert is quoted whole, and can end the message where it
        # chooses: nothing is read from it, not even the type, which can be the value's words.
        # (A form of Provisa's that raises by a cast writes its mark: _marked has read it.)
        return _made(exc, kind + _CONVERTED, None)
    attached = None if _of_the_client(exc, text) else _ATTACHED.match(text, len(kind))
    if attached is None:
        said = text[len(kind) :]
        bound = type(exc).__name__ in _BOUND
        if bound:
            of_a_row = next(
                (told_as for start, told_as in _BOUND_OF_A_ROW if start.match(said)), None
            )
            if of_a_row is not None:
                return _made(exc, kind + of_a_row, None)
        if bound or _FILE_SAID.match(text):
            return exc
        words = _of_the_connection(exc, said) or _of_a_file(exc, said)
        return _made(exc, kind + (words or _what_failed(exc, said, names)), None)
    doing = attached["doing"]
    committed = _committed(exc, attached["why"].strip(), names)
    if committed is not None:
        return _made(exc, f"{kind}{doing}: {committed}", None)
    quoting = next(
        (said for whole, said in _POSTGRES_QUOTING if whole.fullmatch(attached["why"])), None
    )
    if quoting is not None:
        return _made(exc, f"{kind}{doing}: {quoting}", None)
    why = _ADDED.sub("", attached["why"]).strip()
    if _absent(doing, attached["ran"], why):
        said = why
    else:
        said = _sentence(why) or _attached_said(exc, why, names)
    return _made(exc, f"{kind}{doing}: {said}", None)


def _attached_said(exc: Exception, why: str, names: _Names) -> str:
    """What is said of what a database DuckDB attaches answered, ``why`` without the fields it adds:
    one of its known sentences, whole (:data:`_POSTGRES_SAID`), else the error's condition. A
    source's function can RAISE a row's value, which DuckDB repeats with no SQLSTATE: no start of
    it is read."""
    for kind, said in _POSTGRES_SAID:
        found = said.fullmatch(why)
        if found is not None:
            named = {k: v for k, v in found.groupdict().items() if v is not None}
            return _said(_served(_Failed(kind)._replace(**named), names))
    if _POSTGRES_DENIED.fullmatch(why):
        return "permission denied"
    return _condition(exc, driver_sqlstate(exc))


def _committed(exc: Exception, why: str, names: _Names) -> str | None:
    """What is said of what DuckDB's own commit (its TransactionException) said after ``Failed to
    commit``, ``why`` whole: one of its sentences (:data:`_DUCKDB_CONFLICT`, a duplicate key), the
    key it names not told; None for any other."""
    if type(exc).__name__ != "TransactionException":
        return None
    if _DUCKDB_DUPLICATE.fullmatch(why):
        return _said(_served(_Failed("unique"), names))
    return next((said for whole, said in _DUCKDB_CONFLICT if whole.fullmatch(why)), None)


def _cast_failed(exc: Exception, text: str) -> bool:
    """Whether ``exc`` is Trino's or ClickHouse's of a value it could not convert, read from its
    name or its code, never from its text past ClickHouse's code."""
    if _is_federation(exc):
        return getattr(exc, "error_name") in _TRINO_CASTS
    return _of_clickhouse(exc) and _clickhouse_code(exc, text) in _CLICKHOUSE_CASTS


def _of_a_file(exc: Exception, said: str) -> str | None:
    """What is told of a file DuckDB could not read: that its configuration keeps statements from
    it, or the status its server answered with, read as the number DuckDB holds and never from the
    text, which has the address."""
    if type(exc).__name__ == "PermissionException":
        disabled = _DISABLED.search(said)
        return None if disabled is None else disabled.group(0)
    status = getattr(exc, "status_code", None)
    if type(exc).__name__ != "HTTPException" or not isinstance(status, int):
        return None
    return f"the file's server answered with HTTP status {status}"


def _absent(doing: str, ran: str | None, why: str) -> bool:
    """Whether ``why`` tells that a name the statement ``ran`` is written with is not there, found
    as the database prepared it: a value in it is between single quotes."""
    absent = _ABSENT.fullmatch(why)
    if absent is None or ran is None or not doing.startswith("Failed to prepare"):
        return False
    schema, _, table = absent["name"].rpartition(".")
    # Its schema is the connection's own when the statement does not write it.
    return _names(ran, table) and (schema in ("", "public") or _names(ran, schema))


def _what_failed(exc: Exception, text: str, names: _Names) -> str:
    """What is said of ``exc``, whose ``text`` may hold a value: what failed, where a rule reads it,
    else the error's condition."""
    if _non_finite(exc, text, names.statement):
        return str(NonFiniteNumber())
    if len(text) > 2 * _READ_OF_A_MESSAGE:
        # A value can be of any size, and a database's words are around it.
        text = text[:_READ_OF_A_MESSAGE] + text[-_READ_OF_A_MESSAGE:]
    sqlstate = driver_sqlstate(exc)
    if _of_the_client(exc, text):
        return _condition(exc, sqlstate)
    grant = _grant_missing(exc, text)
    if grant is not None:
        return grant
    kinds = _kinds_of_code(exc, text, sqlstate)
    if kinds != _NO_KIND:
        failed = _failed(text, sqlstate if kinds is None else None, kinds)
        if failed is None and kinds is not None and len(kinds) == 1:
            failed = _Failed(next(iter(kinds)))
        if failed is not None:
            return _said(_served(failed, names))
    first = None
    if kinds is None and not _in_any_words(exc, text):
        first = next((said for start, said in _SAID_FIRST if start.match(text)), None)
    return first or _misplaced(exc, text, names) or _condition(exc, sqlstate)


def _kinds_of_code(exc: Exception, text: str, sqlstate: str | None) -> frozenset[str] | None:
    """The kinds of failure ``exc`` can be, read from its name, its code or its class: what its
    words are then read for, and none where it is told by its condition. None for an error that
    has none of them, whose words alone say what failed. A code no rule reads is told by its
    condition: the words of its message can be a statement's, or a value's unquoted."""
    if _of_clickhouse(exc):
        code = _clickhouse_code(exc, text)  # None: no code at the start, so none is read
        return _NO_KIND if code is None else _kinds(_CLICKHOUSE_KINDS.get(code))
    if _is_federation(exc) or _root(exc) in _RAISES:
        return _NO_KIND
    if _is_duckdb(exc):
        return _NO_KIND if type(exc).__name__ in _DUCKDB_SAYS else None
    root, number = _root(exc), exc.args[0] if exc.args else None
    if root in _MYSQL and isinstance(number, int):
        return _kinds(_MYSQL_KINDS.get(number))
    if root == "pymssql" and isinstance(number, int):
        return _kinds(_SQL_SERVER_KINDS.get(number))
    if root in _ORACLE:
        opening = _NUMBER_OF_ORACLE.match(text)
        return _kinds(None if opening is None else _ORACLE_KINDS.get(opening.group(0)[:-2]))
    state = number if root == "pyodbc" and isinstance(number, str) else sqlstate
    if state is not None and re.fullmatch(r"\w{5}", state):
        return _kinds(_KINDS_OF_STATE.get(state))
    return None


def _grant_missing(exc: Exception, text: str) -> str | None:
    """What is told of a read MySQL, SQL Server or Oracle refused for a grant its login lacks, read
    from the server's number of it and never from the names its message holds; None for any other
    error."""
    root, number = _root(exc), exc.args[0] if exc.args else None
    if root == "pymysql" and isinstance(number, int):
        return _MYSQL_GRANTS.get(number)
    if root == "pyodbc" and number == "42000" and len(exc.args) > 1:
        granted = _SQL_SERVER_GRANT.match(str(exc.args[1]))
        return None if granted is None else _SQL_SERVER_GRANTS[granted["number"]]
    if root in _ORACLE:
        opening = _NUMBER_OF_ORACLE.match(text)
        return None if opening is None else _ORACLE_GRANTS.get(opening.group(0)[:-2])
    return None


def _misplaced(exc: Exception, text: str, names: _Names) -> str | None:
    """Where ClickHouse could not parse a statement of Provisa's own (its SYNTAX_ERROR), when the
    statement has that word at that place: what is told is then the statement's, whatever raised
    it. A role's statement is told nothing of it: a role could try its guesses of a value there."""
    statement = names.statement
    if names.of_a_role or statement is None or statement.served is not None:
        return None
    if not _of_clickhouse(exc) or _clickhouse_code(exc, text) != _SYNTAX_ERROR:
        return None
    placed = _MISPLACED.search(text)
    if placed is None:
        return None
    start = int(placed["at"]) - 1  # counted in bytes, from one
    written = statement.text.encode()[start : start + len(placed["word"])]
    if written != placed["word"].encode():
        return None
    return f"Syntax error: failed at position {start + 1} ({placed['word']})"


def _of_the_client(exc: Exception, text: str) -> bool:
    """Whether ``exc`` is what a statement raises by calling the engine's own function for it, or
    can be: its text is then whatever the client wrote. No connector, no constraint and no cast
    raises DuckDB's class of it, Trino's name or ClickHouse's code."""
    if _is_federation(exc):
        return getattr(exc, "error_name") == "GENERIC_USER_ERROR"
    if _is_duckdb(exc):
        return type(exc).__name__ == "InvalidInputException"
    if _of_clickhouse(exc):
        return _clickhouse_code(exc, text) == _THROWN
    # MySQL's SIGNAL, which a trigger raises in its own words.
    return _root(exc) in _MYSQL and bool(exc.args) and exc.args[0] == _MYSQL_SIGNAL


def _clickhouse_code(exc: Exception, text: str) -> int | None:
    """ClickHouse's code of ``exc``: as its driver holds it, else where its message starts."""
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code
    started = _CLICKHOUSE_CAST.match(text)
    return None if started is None else int(started["code"])


def _in_any_words(exc: Exception, text: str) -> bool:
    """Whether the text of ``exc`` can start as its client chose: :func:`_of_the_client`, or its
    database is one of :data:`_RAISES`."""
    return _of_the_client(exc, text) or _root(exc) in _RAISES


def _non_finite(exc: Exception, text: str, statement: BoundStatement | None) -> bool:
    """Whether a backend's form of Provisa's raised the refusal of NaN and infinity in JSON
    (``json_refusal.non_finite_refusal``, ``native_json``), read where Provisa wrote it: the
    message its engine's own raise writes (DuckDB's error, Trino's fail) starts with it, and the
    statement, when it is known, holds it. A value a message quotes, or a raise of a value's, is
    not read for it."""
    if not _raised_by_its_engine(exc, text):
        return False
    if not text.startswith(NON_FINITE):
        return False
    if statement is None:
        return True  # a statement of Provisa's own, whose raise wrote the message
    return NON_FINITE in statement.text


#: PostgreSQL's words of the same, as the cast its form raises it by writes them
#: (``native_json._POSTGRES_FINITE``): the refused element after the refusal.
_NON_FINITE_CAST = re.compile(
    rf'invalid input syntax for type double precision: "{re.escape(NON_FINITE)}: '
    r'(?:NaN|-?Infinity)"'
)


def _non_finite_cast(message: str, statement: BoundStatement | None) -> bool:
    """Whether PostgreSQL's ``message`` is the cast by which a form of Provisa's raises the refusal
    of NaN and infinity in JSON: the statement sent holds the form. A value in its place cannot be
    told from it, so a statement not known is not read for it."""
    if statement is None:
        return False
    if NON_FINITE not in statement.text:
        return False
    return _NON_FINITE_CAST.fullmatch(message) is not None


def _out_of_memory(exc: Exception) -> bool:
    """Whether a database ended the statement for the memory, or another resource, it took, or
    libpq had none to hold its answer in. A database's message says how much was asked for, which a
    statement can compute from a row: it is told by its condition alone, whatever the statement
    reads, since the limit is the server's."""
    if _is_federation(exc):
        return getattr(exc, "error_type") == "INSUFFICIENT_RESOURCES"
    if _is_duckdb(exc):
        return type(exc).__name__ == "OutOfMemoryException"
    if _of_clickhouse(exc):
        return _CLICKHOUSE_MEMORY.match(_text(exc)) is not None
    if _of_libpq(exc):
        return _LIBPQ_MEMORY.fullmatch(_text(exc).strip()) is not None
    return driver_sqlstate(exc) == _OUT_OF_MEMORY


def _of_libpq(exc: Exception) -> bool:
    """Whether ``exc`` is libpq's own: what the server answers a statement with has a SQLSTATE."""
    return _root(exc) in ("psycopg", "psycopg2") and driver_sqlstate(exc) is None


def _of_clickhouse(exc: Exception) -> bool:
    """Whether ``exc`` is of one of ClickHouse's drivers, or of the engine in this process
    (``clickhouse_runtime.ChdbRefused``)."""
    return _root(exc).startswith("clickhouse_") or type(exc).__name__ == "ChdbRefused"


def _of_the_connection(exc: Exception, text: str) -> str | None:
    """What is told of ``exc`` when it is of the connection to the database, lost, refused, timed
    out or cancelled, and not of a statement on it; None for any other."""
    if _of_the_client(exc, text):
        return None
    if _is_federation(exc):
        if getattr(exc, "error_name") in _CLUSTER:
            return _condition(exc, None)
        return _sentence(text)  # a connector's, which repeats what the database it reads said
    for cls in type(exc).__mro__:
        if cls.__name__ in _CONNECTIONS:
            return _no_connection(_CONNECTIONS[cls.__name__], text)
    root, code = _root(exc), exc.args[0] if exc.args else None
    if root == "adbc_driver_manager" and "[FlightSQL]" in text:
        if getattr(getattr(exc, "status_code", None), "name", None) == "TIMEOUT":
            return _TIMED_OUT
    if root == "pyodbc" and isinstance(code, str) and _CONNECTION_STATES.fullmatch(code):
        return f"{_STATE_SENTENCES.get(code, _LOST)} (SQLSTATE {code})"
    if root in _ORACLE:
        number = _ORACLE_CONNECTION.match(text)
        if number is not None:
            return f"{number.group(0)}: {_ORACLE_SENTENCES.get(number.group(0), _LOST)}"
    sentence = None if _in_any_words(exc, text) else _sentence(text)
    if sentence is None and _of_libpq(exc):
        if any(cls.__name__ == "OperationalError" for cls in type(exc).__mro__):
            return _no_connection(_LOST, text)
    return sentence


def _sentence(text: str) -> str | None:
    """The sentence that what a database says of its connection is told as; None when ``text`` is
    not that, whole."""
    said = " ".join(text.split())
    return next((told_as for words, told_as in _CONNECTION_SAID if words.fullmatch(said)), None)


def _no_connection(sentence: str, text: str) -> str:
    """``sentence`` of a connection a client has not, with why when its ``text`` has a reason
    written here."""
    if sentence != _LOST and sentence != _UNAVAILABLE:
        return sentence
    reason = next((reason for words, reason in _REASONS if words.search(text)), None)
    return sentence if reason is None else f"{sentence}: {reason}"


def _before_a_row(exc: Exception, text: str) -> bool:
    """Whether ``exc`` was raised of the statement itself, before a row was read."""
    if _is_federation(exc):
        return getattr(exc, "error_name") in _ANALYSED and _PLACED.match(text) is not None
    number = exc.args[0] if exc.args else None
    if not isinstance(number, int) or number not in _MYSQL_MISSING_CODES:
        return False
    return _MYSQL_MISSING.fullmatch(text) is not None


#: An engine's refusal of a statement that names what is not there, whole: DuckDB's of anything in
#: its catalog, Trino's and PostgreSQL's of a table. A name of other characters is not read.
_NOT_THERE = (
    re.compile(
        r'Catalog Error: (?P<kind>[A-Z][A-Za-z ]*) with name "?(?P<name>[\w$.-]+)"? does not exist'
        r'(?:!| because schema "[\w$.-]+" does not exist\.)'
    ),
    re.compile(r"line \d+:\d+: (?P<kind>Table) '(?P<name>[\w$.-]+)' does not exist"),
    re.compile(r'(?P<kind>relation) "(?P<name>[\w$.-]+)" does not exist'),
)


def not_there(exc: BaseException) -> str | None:
    """What a statement names that its engine does not have, where ``exc`` is the engine's refusal
    of it: the kind of thing and its name, and no other word of the engine's (its suggestions and
    the statement it repeats). None for any other error. The refusal is of the statement itself,
    before a row was read, so the name is the statement's and no row's."""
    if not isinstance(exc, Exception):
        return None
    diag = getattr(exc, "diag", None)
    if diag is not None:
        fields = {name: getattr(diag, name, None) for name in _FIELDS.values()}
        if not _of_the_statement(fields):
            return None
        text = fields["message_primary"] or ""
    elif _is_duckdb(exc):
        if type(exc).__name__ not in _BOUND:
            return None
        text = _text(exc)
    elif _is_federation(exc) and _before_a_row(exc, _text(exc)):
        text = _text(exc)
    else:
        return None
    first = text.partition("\n")[0]
    found = next((m for said in _NOT_THERE if (m := said.fullmatch(first))), None)
    return None if found is None else f'{found["kind"].lower()} "{found["name"]}" does not exist'


def _tell_what_led_to(
    exc: BaseException, names: _Names, seen: _Seen, *, again: bool = False
) -> None:
    """Put in place of a database's error that ``exc``, one of Provisa's own, was raised from (a
    load's ``RowsMayRemain``) the one it is told as, and of a group the group told; drop the notes
    of each. ``seen``: what was told already, which is not told again but for ``exc`` when
    ``again`` (a group, marked seen as its members were told)."""
    left: list[BaseException] = [exc]
    while left:
        at = left.pop()
        if id(at) in seen and not (again and at is exc):
            continue
        seen.setdefault(id(at), at)
        _without_notes(at)
        hides = at.__suppress_context__
        for link in ("__cause__", "__context__"):
            led = getattr(at, link)
            if led is None:
                continue
            if isinstance(led, BaseExceptionGroup):
                if id(led) in seen.leading_to:  # its members are being told: the group told later
                    seen.leading_to[id(led)].append((at, link))
                    continue
                setattr(at, link, _told_group(led, names, seen))
                continue
            if isinstance(led, Exception) and _of_a_database(led):
                led = _told_alone(led, names)
                setattr(at, link, led)
            left.append(led)
        at.__suppress_context__ = hides


#: The fields of PostgreSQL's ErrorResponse read here, as the wire and psycopg's Diagnostic name
#: them.
_FIELDS = {
    b"C": "sqlstate",
    b"M": "message_primary",
    b"D": "message_detail",
    b"W": "context",
    b"P": "statement_position",
    b"p": "internal_position",
    b"q": "internal_query",
    b"F": "source_file",
    b"R": "source_function",
    b"s": "schema_name",
    b"t": "table_name",
    b"c": "column_name",
    b"d": "datatype_name",
    b"n": "constraint_name",
}


def postgres_said(fields: Mapping[bytes, str], statement: BoundStatement) -> str:
    """The message of a PostgreSQL ErrorResponse read off the wire (its fields by their codes),
    as :func:`told` tells the error psycopg raises for it, the role's ``statement`` having met
    it."""
    raised = _of_a_form(_marked_on_the_wire(fields, statement))
    if raised is not None:
        return _macro_said(raised)
    named = {name: fields.get(code) for code, name in _FIELDS.items()}
    return without_marks(_postgres_said(named, _Names(statement, of_a_role=True)))


def postgres_code(fields: Mapping[bytes, str], statement: BoundStatement) -> str | None:
    """The SQLSTATE of the same: Provisa's own where a form of its raised the error by a cast
    ``statement`` writes."""
    raised = _of_a_form(_marked_on_the_wire(fields, statement))
    return fields.get(b"C") if raised is None else raised.sqlstate


def _marked_on_the_wire(
    fields: Mapping[bytes, str], statement: BoundStatement
) -> PostgresError | None:
    """What a form of Provisa's raised under its mark in PostgreSQL's message: by provisa_raise or
    a cast ``statement`` writes it in, never by a RAISE of a source's own function."""
    raised = raised_in(fields.get(b"M", ""))
    if raised is None:
        return None
    return raised if _writes_the_mark(statement, raised.sqlstate) else None


def _told_postgres(exc: Exception, fields: Mapping[str, str | None], names: _Names) -> Exception:
    said = _postgres_said(fields, names)
    # A driver's text of an error placed in the statement can repeat the line it is in.
    quoted = _LINE.search(str(exc)) is not None and _may_hold_rows(names)
    whole = _of_the_statement(fields) and not quoted
    if said == fields["message_primary"] and (whole or str(exc) == said):
        return exc
    return _made(exc, said, fields["sqlstate"])


def _of_the_statement(fields: Mapping[str, str | None]) -> bool:
    """Whether PostgreSQL raised the error of the statement it was sent, before it read a row: it
    places it in that statement, or its planner raised it. SQL that a function or a trigger runs
    has its error placed in that SQL, and a context; so has a name or a type read from a value."""
    if fields["context"] or fields["internal_query"] or fields["internal_position"]:
        return False
    return bool(fields["statement_position"]) or fields["source_file"] in _PLANNED_IN


def _of_a_value_written_in(sqlstate: str, names: _Names) -> bool:
    """Whether an error placed in a statement may be of a row's value: one of a value (class 22),
    of a statement a table's rows are written in, or of a role's that is not known here."""
    if sqlstate[:2] != "22" or (names.statement is None and not names.of_a_role):
        return False
    return _may_hold_rows(names)


def _may_hold_rows(names: _Names) -> bool:
    """Whether the text of the statement an error is of may have a row's values in it: a table's
    rows are written there, or the statement is not known here. A driver that writes the values it
    is given into the text it sends (psycopg2) has each of them there, as a constant is."""
    from provisa.cache.values_cte import holds_rows

    return names.statement is None or holds_rows(names.statement.text)


def _postgres_said(fields: Mapping[str, str | None], names: _Names) -> str:
    """What is said of an error with PostgreSQL's ``fields``."""
    sqlstate, message = fields["sqlstate"] or "", fields["message_primary"] or ""
    if sqlstate == _OUT_OF_MEMORY:
        return _words_of(sqlstate)
    if _non_finite_cast(message, names.statement):
        return str(NonFiniteNumber())
    if fields["source_function"] == "exec_stmt_raise":
        # A trigger's or a function's own RAISE: its author's text, which may quote the row.
        return f"a routine of the source refused the statement (SQLSTATE {sqlstate})"
    if _of_the_statement(fields) and not _of_a_value_written_in(sqlstate, names):
        return message
    connection = _sentence(message)
    if connection is not None:
        return connection
    if not fields["context"] and _denied(message, names.statement):
        return message
    if sqlstate[:2] == "23":
        kind = _KIND_OF_STATE.get(sqlstate)
        if kind is None:
            return _words_of(sqlstate)
        if kind == "check" and fields["datatype_name"] and not fields["table_name"]:
            # A domain's: PostgreSQL names the domain and its constraint alone.
            named = _domain_named(fields, names)
            return message if named else "a value violates a check constraint"
        covers, other = _key_of(fields["message_detail"] or "")
        failed = _Failed(
            kind,
            fields["schema_name"],
            fields["table_name"],
            fields["column_name"],
            fields["constraint_name"],
            covers=covers,
            other=other,
        )
        return _said(_served(failed, names))
    # One raised inside another statement or an input function (its context) has words that are not
    # known to be PostgreSQL's: only a type's refusal is read.
    typed = (_OF_A_TYPE,) if fields["context"] else (_OF_A_TYPE, _OF_A_TYPED_VALUE)
    told_as = typed if fields["context"] else (*typed, _OF_A_VALUE)
    if sqlstate in _UNTYPED:
        # A statement can choose its cast by a row's value: no type is told, to any statement.
        return _UNTYPED[sqlstate]
    said = _postgres_words(sqlstate, message, told_as)
    return _untyped(sqlstate, said, typed) if _of_a_role(names) else said


def _of_a_role(names: _Names) -> bool:
    """Whether the statement is a role's: Provisa's own is served to no role."""
    statement = names.statement
    return names.of_a_role or (statement is not None and statement.served is not None)


def _untyped(sqlstate: str, said: str, typed: tuple[re.Pattern[str], ...]) -> str:
    """What a role is told of PostgreSQL's words of a value, ``said`` as they are told: of its
    SQLSTATE alone where PostgreSQL has more than one sentence for it, or names a type in it."""
    if sqlstate in _UNTYPED:
        return _UNTYPED[sqlstate]
    if sqlstate in _OF_SEVERAL_SENTENCES or any(sentence.fullmatch(said) for sentence in typed):
        return _words_of(sqlstate)
    return said


#: PostgreSQL's refusal of a table or a function, which it raises as it starts the statement.
_DENIED = re.compile(r"permission denied for (?:table|view|function) (?P<name>[\w$]+)")


def _denied(message: str, statement: BoundStatement | None) -> bool:
    """Whether ``message`` refuses what ``statement`` itself names: one read from a value is not
    written there."""
    denied = _DENIED.fullmatch(message)
    return denied is not None and statement is not None and _names(statement.text, denied["name"])


def _names(sql: str, name: str) -> bool:
    """Whether the statement ``sql`` is written with ``name`` outside its single-quoted values, in
    whatever case its writer gave it."""
    return _named_at(sql, name) is not None


def _named_at(sql: str, name: str) -> int | None:
    """Where the statement ``sql`` is first written with ``name``, as :func:`_names` reads it."""
    written = re.sub(r"'(?:[^']|'')*'", "''", sql).replace('"', "")
    found = re.search(rf"(?<!\w){re.escape(name)}(?!\w)", written, re.IGNORECASE)
    return None if found is None else found.start()


def _domain_named(fields: Mapping[str, str | None], names: _Names) -> bool:
    """Whether a domain may be named: the role's statement names it."""
    if fields["context"]:
        return False  # a routine's own cast
    statement, domain = names.statement, fields["datatype_name"]
    if not names.of_a_role and (statement is None or statement.served is None):
        return True  # a statement of Provisa's own
    return domain is not None and statement is not None and _names(statement.text, domain)


#: What PostgreSQL adds of a key: its columns, the values, and the other table of a foreign key.
_KEY = re.compile(r"Key \((?P<columns>[^()]+)\)=\(")
_OTHER = re.compile(r"\) is not present in table \"(?P<table>[^\"]+)\"\.$")


def _key_of(detail: str) -> tuple[tuple[str, ...] | None, str | None]:
    """The columns PostgreSQL's DETAIL says a key is of, none for an expression's, and the table a
    foreign key's value is missing from."""
    key, other = _KEY.match(detail), _OTHER.search(detail)
    covers = None if key is None else tuple(c.strip('"') for c in key["columns"].split(", "))
    return covers, None if other is None else other["table"]


def _unvalued(message: str) -> str:
    """``message`` without the value it quotes and the size of a type it names. PostgreSQL writes a
    value of a row between quotes, the value's own quotes as they are: everything from the first to
    the last goes."""
    opened, closed = message.find('"'), message.rfind('"')
    if opened != -1:
        head, tail = message[:opened].rstrip(" :"), message[closed + 1 :].strip()
        message = f"{head} {tail}".strip()
    return _SIZE.sub("", message)


def _postgres_words(sqlstate: str, message: str, told_as: tuple[re.Pattern[str], ...]) -> str:
    """PostgreSQL's ``message`` without the value it quotes and the size of a type it names,
    where what is left is one of ``told_as``."""
    if sqlstate[:2] in _POSTGRES_WORDS:
        message = _unvalued(message)
        if any(sentence.fullmatch(message) for sentence in told_as):
            return message
    failed = _failed(message, sqlstate) if sqlstate[:2] == "23" else None
    return _words_of(sqlstate) if failed is None else _said(failed)


def _words_of(sqlstate: str) -> str:
    """The words of a SQLSTATE's condition name, and the SQLSTATE (``undefined table (SQLSTATE
    42P01)``)."""
    from provisa.executor.drivers.postgresql import condition_name

    name = condition_name(sqlstate)
    if name is None:  # a code of a source's own: it names itself
        return f"the source refused the statement (SQLSTATE {sqlstate})"
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name.rstrip("_")).lower()
    return f"{words} (SQLSTATE {sqlstate})"


#: The names of Spark's error classes that are told: its parser's and analyser's, a command's, and a
#: value's. One not listed is not, since a statement can raise an error in words of its own.
_SPARK_CLASSES = frozenset(
    {
        "AMBIGUOUS_COLUMN_OR_FIELD",
        "AMBIGUOUS_REFERENCE",
        "ARITHMETIC_OVERFLOW",
        "CAST_INVALID_INPUT",
        "CAST_OVERFLOW",
        "COLUMN_NOT_FOUND",
        "DATATYPE_MISMATCH",
        "DELTA_CANNOT_RESTORE_TABLE_VERSION",
        "DELTA_CANNOT_RESTORE_TIMESTAMP_EARLIER",
        "DELTA_CANNOT_RESTORE_TIMESTAMP_GREATER",
        "DELTA_MISSING_DELTA_TABLE",
        "DELTA_ONLY_OPERATION",
        "DELTA_TABLE_NOT_FOUND",
        "DELTA_TABLE_ONLY_OPERATION",
        "DIVIDE_BY_ZERO",
        "FIELD_NOT_FOUND",
        "GROUPING_SIZE_LIMIT_EXCEEDED",
        "INSUFFICIENT_PERMISSIONS",
        "INVALID_PARAMETER_VALUE",
        "MISSING_AGGREGATION",
        "MISSING_CATALOG_ABILITY",
        "MISSING_CATALOG_ABILITY.PROCEDURES",
        "NOT_NULL_CONSTRAINT_VIOLATION",
        "NUMERIC_VALUE_OUT_OF_RANGE",
        "PARSE_EMPTY_STATEMENT",
        "PARSE_SYNTAX_ERROR",
        "REQUIRES_SINGLE_PART_NAMESPACE",
        "ROUTINE_NOT_FOUND",
        "SCALAR_SUBQUERY_TOO_MANY_ROWS",
        "SCHEMA_NOT_FOUND",
        "TABLE_OR_VIEW_ALREADY_EXISTS",
        "TABLE_OR_VIEW_NOT_FOUND",
        "UNRESOLVED_COLUMN",
        "UNRESOLVED_COLUMN.WITHOUT_SUGGESTION",
        "UNRESOLVED_COLUMN.WITH_SUGGESTION",
        "UNRESOLVED_ROUTINE",
        "UNSUPPORTED_FEATURE",
        "UNSUPPORTED_FEATURE.TABLE_OPERATION",
        "WRONG_NUM_ARGS",
    }
)
#: Those of a value, whose text quotes it: no name is read there.
_SPARK_OF_A_VALUE = frozenset(
    {
        "ARITHMETIC_OVERFLOW",
        "CAST_INVALID_INPUT",
        "CAST_OVERFLOW",
        "DIVIDE_BY_ZERO",
        "INVALID_PARAMETER_VALUE",
        "NUMERIC_VALUE_OUT_OF_RANGE",
    }
)
_SPARK_CLASS = re.compile(r"\[?(?P<name>[A-Z][A-Z0-9_]*(?:\.[A-Z0-9_]+)*)\b")
#: The statuses of a call that reached no answer, which are no statement's, and what each is told as.
_SPARK_CALL = {
    "CANCELLED": "the statement was cancelled",
    "DEADLINE_EXCEEDED": _TIMED_OUT,
    "UNAUTHENTICATED": "the source refused the login",
    "UNAVAILABLE": _UNAVAILABLE,
}


def spark_said(code: str, details: str, sql: str) -> str:
    """What is told of the ``details`` a Spark cluster failed ``sql`` with, under the gRPC status
    ``code``: the error's class, and each name it quotes that ``sql`` is written with, in the
    order ``sql`` is: the order the error lists them in can be a statement's own words."""
    if code in _SPARK_CALL:
        return _no_connection(_SPARK_CALL[code], details)
    stated = _SPARK_CLASS.match(details)
    if stated is None or stated["name"] not in _SPARK_CLASSES:
        return "the source refused the statement"
    if stated["name"] in _SPARK_OF_A_VALUE:
        return f"[{stated['name']}]"
    written = sql.replace("`", "")
    at = {name: _named_at(written, name) for name in re.findall(r"`([^`]+)`", details)}
    placed = sorted((a, n) for n, a in at.items() if a is not None)
    named = [f"`{name}`" for _, name in placed]
    return " ".join([f"[{stated['name']}]", ", ".join(named)]).strip()


def _condition(exc: Exception, sqlstate: str | None) -> str:
    """What an error no rule reads is told by: its code, else its class."""
    if sqlstate is not None and re.fullmatch(r"\w{5}", sqlstate):
        return _words_of(sqlstate)
    if _is_federation(exc) and re.fullmatch(r"[A-Z_]+", getattr(exc, "error_name") or ""):
        return getattr(exc, "error_name").replace("_", " ").lower()
    if _is_duckdb(exc) and type(exc).__name__ in _DUCKDB_SAYS:
        return _DUCKDB_SAYS[type(exc).__name__]
    if (_of_clickhouse(exc) or _of_libpq(exc)) and _out_of_memory(exc):
        return "out of memory"
    number = exc.args[0] if exc.args else None
    said = "the source refused the statement"
    return f"{said} (error {number})" if isinstance(number, int) else said


def _text(exc: Exception) -> str:
    """The message of ``exc`` as its database wrote it: Trino's, pyexasol's (with the connection's
    details and the statement) and a numbered error (MySQL's ``(1366, "...")``, pymssql's
    ``(245, b"...")``, pyodbc's ``("22018", "...")``) print as more than that."""
    if _is_federation(exc):
        return getattr(exc, "message")
    exasol = exasol_error(exc)
    if exasol is not None:
        return exasol.message
    if len(exc.args) == 2:
        code, said = exc.args
        numbered = isinstance(code, int) or (_root(exc) == "pyodbc" and isinstance(code, str))
        if numbered and isinstance(said, bytes):
            return said.decode("utf-8", errors="replace")
        if numbered and isinstance(said, str):
            return said
    return str(exc)


def _is_federation(exc: Exception) -> bool:
    from provisa.executor.errors import FederationError

    return isinstance(exc, FederationError)


def _root(exc: Exception) -> str:
    return type(exc).__module__.partition(".")[0]


def _is_duckdb(exc: Exception) -> bool:
    return _root(exc) in ("duckdb", "_duckdb")


class SaidByDatabase:
    """Beside the base of an exception class of Provisa's own whose text is a database's: it is told
    as the database's error is, whoever's class carries it."""


class DatabasePostgresError(SaidByDatabase, PostgresError):
    """PostgreSQL's error as a macro raised it over a row (``pg_error.raising``), read back from the
    engine's message. A :class:`PostgresError` alone is one Provisa wrote."""


def _of_a_database(exc: Exception) -> bool:
    """Whether a database or its driver wrote the text of ``exc``: not Provisa (FastAPI's
    HTTPException is Provisa's own refusal), nor Python. The class says it, but for Arrow's: an
    error a stream meets as it produces a batch is Python's bare ``OSError`` with the database's
    message, where the system's own has its number."""
    if isinstance(exc, SaidByDatabase) or _is_federation(exc):
        return True
    if type(exc) is OSError:
        return exc.errno is None
    own = ("provisa", "fastapi", "starlette", "builtins", "asyncio", "concurrent", "sqlglot")
    return _root(exc) not in (*own, "socket", "ssl")


def _written_raise(
    exc: Exception, raised: PostgresError, statement: BoundStatement | None
) -> Exception | None:
    """The error that stands for ``exc`` where a form of Provisa's ``raised`` it in words
    ``statement`` writes whole, as constants (REQ-2167): told in them, under their SQLSTATE. A
    constant the statement writes says no more than the choice of error does (REQ-2087, REQ-2167,
    amended 2026-12-26): a role's CASE already picks between errors row by row. A text a raise under
    the same SQLSTATE could write from a row's value is told by its condition: telling its words
    would say whether a row's value made it (review F1 of fix/r522-732922-1). None for any other
    error. ``raised`` is read as :func:`_marked` reads it, or, on the control plane, as
    :func:`_raised_by_provisa_raise` does: PL/pgSQL's provisa_raise's message has no mark, so it is
    known by its context, and by the marked SQLSTATE beside it."""
    said = _written_words(exc, raised, statement)
    return None if said is None else _told_as(exc, raised, said)


def _written_words(
    exc: Exception, raised: PostgresError, statement: BoundStatement | None
) -> str | None:
    """The words :func:`_written_raise` tells ``exc`` in; None where it tells none."""
    if statement is None or statement.lowered is None:
        return None
    tree = statement.lowered
    if _raised_by_a_udf(exc):
        said = str(raised)
        refused = raised.sqlstate == "0A000" and said in _refused_by_udfs(tree)
        return said if refused else None
    if _marked_unwritten(statement.text, tree, raised.sqlstate):
        return None
    written = _raises_written(tree)
    if written is None or raised.sqlstate not in written:
        return None
    said = str(raised)
    constants, opens = written[raised.sqlstate]
    # Each side trimmed: an engine's message is read trimmed (pg_error.raised_in), so a row's
    # raise whose value is blank writes its leading text trimmed.
    if said not in constants or any(said.strip().startswith(lead) for lead in opens):
        return None
    return said


#: What DuckDB's message says before the error where a Python UDF raised it
#: (provisa.federation.duckdb_pg_scalars and its kin): the UDF writes its words from the values it
#: is given, a row's among them, and the statement holds none of its raise (review 2, B).
_RAISED_BY_A_UDF = "Python exception occurred while executing the UDF"


def _raised_by_a_udf(exc: Exception) -> bool:
    """Whether a Python UDF raised the marked error ``exc``."""
    return _RAISED_BY_A_UDF in str(exc).partition(MARK)[0]


#: The Python UDFs that refuse a value by name (provisa.federation.duckdb_pg_numeric), and the
#: function each names: its own, or the text of the argument at that place. No client's statement
#: calls one (transpiler.server_functions.OWN_PREFIX).
_REFUSING_UDFS: dict[str, str | int] = {"provisa_to_number": "to_number", "provisa_en_us_key": 1}


def _refused_by_udfs(tree: exp.Expr) -> set[str]:
    """The refusals by name the UDF calls in ``tree`` can raise, each naming a function the
    statement writes as a constant. Empty where a call names one by any other expression, whose
    value could be a row's."""
    from provisa.transpiler.pg_forms_types import REFUSED

    refusals: set[str] = set()
    for call in tree.find_all(exp.Anonymous):
        named = _REFUSING_UDFS.get(call.name.lower())
        if isinstance(named, int):
            named = _constant_text(call.expressions[named])
            if named is None:
                return set()
        if named is not None:
            refusals.add(f"{named} {REFUSED}")
    return refusals


def _marked_unwritten(text: str, tree: exp.Expr, sqlstate: str) -> bool:
    """Whether the statement's ``text`` holds more marks of ``sqlstate`` than the lowered ``tree``
    it was written from: a raise the generator wrote at emission
    (semantic_dialect._duckdb_regexp_count), whose words are not read here (review 2, B)."""

    def marks(texts: Iterable[str]) -> int:
        return sum(
            1
            for each in texts
            for mark in _MARKED_STATE.finditer(each)
            if mark["sqlstate"] == sqlstate
        )

    literals = (literal.name for literal in tree.find_all(exp.Literal) if literal.is_string)
    return marks([text]) > marks(literals)


#: Where PostgreSQL places an error the control plane's provisa_raise raises, called by the
#: statement itself (metadata_server_forms.RAISE_FUNCTIONS_SQL): its context names no other routine.
_RAISED_BY_PROVISA_RAISE = re.compile(
    r"PL/pgSQL function provisa_raise\(text,text(?:,text)?\) line \d+ at RAISE"
)


def _raised_by_provisa_raise(exc: Exception) -> PostgresError | None:
    """PostgreSQL's error ``exc`` where provisa_raise raised it; None for any other, its own among
    them, whose words can hold a row's value."""
    context = driver_context(exc)
    if context is None or _RAISED_BY_PROVISA_RAISE.fullmatch(context) is None:
        return None
    return postgres_error(exc)


#: The first argument of the control plane's provisa_raise: the mark and the SQLSTATE
#: (metadata_server_forms.marked_state).
_MARKED_STATE = re.compile(rf"{re.escape(MARK)} (?P<sqlstate>[0-9A-Z]{{5}})")


class _Raises(NamedTuple):
    """The raises of a statement under one SQLSTATE: the messages it writes whole, as constants,
    and the text each other raise's message starts with before its first part that is not a
    string literal, trimmed ('' where nothing of it is known), which a row's value could carry on."""

    constants: set[str]
    opens: set[str]


def _raises_written(tree: exp.Expr) -> dict[str, _Raises] | None:
    """The raises calls and casts in ``tree`` make under the mark, by SQLSTATE: a marked text, or
    provisa_raise's marked SQLSTATE and its message. None in place of all where the statement
    calls provisa_raise with no marked SQLSTATE: the control plane's drops the mark, so what that
    call raises under any SQLSTATE is no different."""
    from provisa.transpiler.pg_forms_types import REFUSED

    written: dict[str, _Raises] = {}

    def under(sqlstate: str) -> _Raises:
        return written.setdefault(sqlstate, _Raises(set(), set()))

    read: set[int] = set()  # the marked literals of the raises read here
    for call in tree.find_all(exp.Anonymous):
        texts = [_constant_text(argument) for argument in call.expressions]
        for argument, text in zip(call.expressions, texts):
            raised = None if text is None else raised_in(text)
            if raised is not None:
                under(raised.sqlstate).constants.add(str(raised))
                read.update(id(literal) for literal in argument.find_all(exp.Literal))
            elif text is None:
                _read_open_raise(argument, under, read)
        state = None if not texts or texts[0] is None else _MARKED_STATE.fullmatch(texts[0])
        if state is None:
            if call.name.lower() == "provisa_raise":
                return None
            continue
        read.update(id(literal) for literal in call.expressions[0].find_all(exp.Literal))
        if len(texts) < 2:
            under(state["sqlstate"]).opens.add("")
        elif texts[1] is not None:
            under(state["sqlstate"]).constants.add(without_marks(texts[1]))
            read.update(id(literal) for literal in call.expressions[1].find_all(exp.Literal))
        else:
            lead, literals = _leading_text(call.expressions[1])
            under(state["sqlstate"]).opens.add(without_marks(lead).strip())
            read.update(literals)
    for cast in tree.find_all(exp.Cast):
        # A form raises by a cast to an integer too, of a text that is none (form_templates.fails):
        # it always fails, so nothing reads the text after it. Only a refusal by name is read, whose
        # words name a function. Any other can quote its argument, which can be a constant of a row
        # rule, a session value or a view body: it is left to the marks below, as is one a value is
        # part of.
        if isinstance(cast, exp.TryCast) or not cast.to.is_type(*exp.DataType.INTEGER_TYPES):
            continue
        text = _constant_text(cast.this)
        raised = None if text is None else raised_in(text)
        if raised is None or raised.sqlstate != "0A000":
            continue
        if str(raised).endswith(f" {REFUSED}"):
            under(raised.sqlstate).constants.add(str(raised))
            read.update(id(literal) for literal in cast.this.find_all(exp.Literal))
    for literal in tree.find_all(exp.Literal):
        if literal.is_string and id(literal) not in read:
            for state in _MARKED_STATE.finditer(literal.name):
                # A mark whose raise is not read here: any text under its SQLSTATE could be its.
                under(state["sqlstate"]).opens.add("")
    return written


def _read_open_raise(argument: exp.Expr, under: Callable[[str], _Raises], read: set[int]) -> None:
    """The raise ``argument`` makes where it is a marked text not written whole as constants:
    the text its message starts with, under the SQLSTATE its leading mark names."""
    lead, literals = _leading_text(argument)
    marked = _MARKED_STATE.match(lead)
    if marked is None:
        return
    rest = lead[marked.end() :]
    # A message no leading text of is known, such as one after a mark and a value, could be any.
    under(marked["sqlstate"]).opens.add(
        without_marks(rest[2:]).strip() if rest.startswith(": ") else ""
    )
    read.update(literals)


def _leading_text(node: exp.Expr) -> tuple[str, set[int]]:
    """The string literals ``node`` is joined from up to its first other part, joined, and those
    literals. A cast or a number is not taken: the engine can write it otherwise (review 2, A)."""
    parts: list[exp.Expr] = []

    def flatten(part: exp.Expr) -> None:
        if isinstance(part, exp.Paren):
            flatten(part.this)
        elif isinstance(part, exp.DPipe):
            flatten(part.this)
            flatten(part.expression)
        elif isinstance(part, exp.Concat):
            for each in part.expressions:
                flatten(each)
        else:
            parts.append(part)

    flatten(node)
    lead: list[str] = []
    literals: set[int] = set()
    for part in parts:
        if not (isinstance(part, exp.Literal) and part.is_string):
            break
        lead.append(part.name)
        literals.add(id(part))
    return "".join(lead), literals


def _constant_text(node: exp.Expr) -> str | None:
    """The text ``node`` is when it is constants alone: literals, joined, and cast; None for any
    other. A cast to a number of a whole number is written as that number; any text it gives that
    is not the engine's is compared with what was raised, and differs from it."""
    if isinstance(node, exp.Paren):
        return _constant_text(node.this)
    if isinstance(node, exp.Literal):
        return node.name
    if isinstance(node, exp.DPipe):
        parts = [_constant_text(node.this), _constant_text(node.expression)]
    elif isinstance(node, exp.Concat):
        parts = [_constant_text(part) for part in node.expressions]
    elif isinstance(node, (exp.Cast, exp.TryCast)):
        inner = _constant_text(node.this)
        if inner is not None and node.to.is_type(*exp.DataType.INTEGER_TYPES):
            whole = re.fullmatch(r"\s*([+-]?\d+)\s*", inner)
            return str(int(whole.group(1))) if whole else None
        return inner
    else:
        return None
    joined = [part for part in parts if part is not None]
    return "".join(joined) if len(joined) == len(parts) else None


def _own_values(statement: BoundStatement | None, raises_with: str) -> bool:
    """Whether every value ``statement`` can meet is its own: it reads no relation, and calls no
    function that could read one. ``raises_with``: the function its engine raises an error with."""
    tree = None if statement is None else statement.lowered
    if tree is None or tree.find(exp.Table, exp.Command) is not None:
        return False
    return all(_raises(call, raises_with) for call in tree.find_all(exp.Anonymous))


def _raises_with(exc: Exception) -> str:
    """The function a form raises with on the engine that raised ``exc``, by the class of it."""
    under = getattr(exc, "orig", None)
    if isinstance(under, Exception):
        return _raises_with(under)
    if _is_federation(exc):
        return _RAISED_WITH["trino"]
    if _of_clickhouse(exc):
        return _RAISED_WITH["clickhouse"]
    # A later batch of DuckDB's is Arrow's OSError, or what was read of it (duckdb_arrow).
    if _is_duckdb(exc) or isinstance(exc, (OSError, DatabasePostgresError)):
        return _RAISED_WITH["duckdb"]
    from provisa.transpiler.metadata_server_forms import SERVER_FORM_RAISE

    return SERVER_FORM_RAISE


def _raises(call: exp.Anonymous, raises_with: str) -> bool:
    """Whether ``call`` is how a form raises PostgreSQL's error, which reads nothing but its
    arguments: the engine's own function for it, named with no schema, since a source can give a
    function of its own that name in one, with the mark at the start of an argument (the message, or
    the SQLSTATE of ``provisa_raise``)."""
    return (
        call.name.lower() == raises_with
        and not isinstance(call.parent, exp.Dot)
        and any(_starts_marked(argument) for argument in call.expressions)
    )


def _starts_marked(text: exp.Expr) -> bool:
    """Whether the leftmost piece of ``text`` starts with the mark Provisa raises with."""
    while isinstance(text, (exp.DPipe, exp.Concat, exp.Paren)):
        text = text.expressions[0] if isinstance(text, exp.Concat) else text.this
    return isinstance(text, exp.Literal) and text.name.startswith(MARK)


def _failed(text: str, sqlstate: str | None, kinds: frozenset[str] | None = None) -> _Failed | None:
    """What failed, read from a database's own words for it at the start of ``text``, of one of
    ``kinds`` when its code says those; None when none is known. A value the message holds can
    write ``\\nDETAIL: ``: nothing is cut there."""
    for kind, worded in _WORDED:
        if kinds is not None and kind not in kinds:
            continue
        found = worded.match(text)
        if found is not None:
            named = {k: v for k, v in found.groupdict().items() if v is not None}
            return _Failed(kind)._replace(**named)
    kind = _KIND_OF_STATE.get(sqlstate) if sqlstate is not None else None
    return None if kind is None else _Failed(kind)


# -- names ----------------------------------------------------------------------------------------


def _served(failed: _Failed, names: _Names) -> _Failed:
    """``failed`` in the names of the role the statement runs for; as the database names it for a
    statement of Provisa's own, which answers no role."""
    statement = names.statement
    ctx = None if statement is None else statement.served
    if ctx is None:
        return _Failed(failed.kind) if names.of_a_role else failed
    target = _written_table(statement)
    if failed.table is None:
        # DuckDB's duplicate key and Oracle's constraint name no table: the one written.
        failed = failed._replace(table=target)
    elif failed.kind == "foreign_key" and _table_served(failed, ctx) is None:
        # The other table's, of a key it holds on the one written.
        failed = _Failed(failed.kind, table=target)
    return _in_names(failed, ctx)


def _written_table(statement: BoundStatement | None) -> str | None:
    tree = None if statement is None else statement.lowered
    write = None if tree is None else tree.find(exp.Insert, exp.Update, exp.Delete, exp.Merge)
    table = None if write is None else write.this.find(exp.Table)
    return None if table is None else table.name


def _in_names(failed: _Failed, ctx: CompilationContext) -> _Failed:
    """``failed`` as ``ctx``'s role is served it: the table's and the column's published names, and
    none for one it is not served; a constraint's name when the role is served all it covers."""
    from provisa.compiler.sql_rewrite import semantic_table_name

    meta = _table_served(failed, ctx)
    if meta is None:
        # It names a table the role has not.
        return _Failed(failed.kind)
    published = {
        phys.lower(): named
        for (table_id, phys), named in ctx.physical_to_sql.items()
        if table_id == meta.table_id
    }
    column = None if failed.column is None else published.get(failed.column.lower())
    constraint = failed.constraint
    if constraint is not None and not _covers_only_served(failed, meta, ctx, published):
        constraint = None
    return failed._replace(
        schema=None, table=semantic_table_name(meta), column=column, constraint=constraint
    )


def _table_served(failed: _Failed, ctx: CompilationContext) -> TableMeta | None:
    """The one table the role is served under the database's name for it; None when it is served
    none, or the name is two tables'."""
    if failed.table is None:
        return None
    table, schema = failed.table.lower(), failed.schema and failed.schema.lower()
    named = {
        meta.table_id: meta for meta in ctx.tables.values() if meta.table_name.lower() == table
    }
    if schema and len(named) > 1:
        named = {i: m for i, m in named.items() if m.schema_name.lower() == schema}
    return next(iter(named.values())) if len(named) == 1 else None


def _covers_only_served(
    failed: _Failed, meta: TableMeta, ctx: CompilationContext, published: Mapping[str, str]
) -> bool:
    """Whether a constraint's name may be told: the role is served every column and table it
    covers, each by the name the source has for it, which the constraint's can hold. What it covers
    is read from the model (the on_conflict constraints of the role's schema), or from the name
    PostgreSQL itself makes of the table and the columns. One named by hand can cover more than
    PostgreSQL says of its key (an index's WHERE), and is not named."""
    from provisa.compiler.sql_rewrite import semantic_table_name

    constraint = failed.constraint
    assert constraint is not None  # what the caller asks of
    if any(constraint == name for name, _ in ctx.unique_constraints[meta.table_id]):
        return True
    if semantic_table_name(meta) != meta.table_name:
        return False
    as_named = {phys for phys, named in published.items() if phys == named.lower()}
    if failed.kind == "check":
        # As it is spelled here: the message it is read from can hold a value in its place.
        return constraint in {f"{meta.table_name}_{column}_check" for column in as_named}
    if failed.covers is None or not all(column.lower() in as_named for column in failed.covers):
        return False
    if failed.kind == "foreign_key" and (
        failed.other is None or _table_served(_Failed("", table=failed.other), ctx) is None
    ):
        return False
    columns = "_".join(failed.covers)
    made = rf"{re.escape(meta.table_name)}(?:_pkey|_{re.escape(columns)}_(?:key|idx|excl|fkey)\d*)"
    return re.fullmatch(made, constraint) is not None


# -- words ----------------------------------------------------------------------------------------


def _said(failed: _Failed) -> str:
    """What failed, in PostgreSQL's words where it has them."""
    table = f' of relation "{failed.table}"' if failed.table else ""
    if failed.kind == "not_null":
        column = f'column "{failed.column}"' if failed.column else "a column"
        return f"null value in {column}{table} violates not-null constraint"
    if failed.kind == "column_value":
        column = f'column "{failed.column}"' if failed.column else "a column"
        return f"a value does not fit {column}{table}"
    if failed.kind == "convert":
        return _CONVERTED
    if failed.kind == "zero":
        return "division by zero"
    if failed.kind == "rows":
        return "more than one row returned by a subquery used as an expression"
    if failed.kind == "range":
        return "value out of range"
    named = f'constraint "{failed.constraint}"' if failed.constraint else "constraint"
    a = "" if failed.constraint else "a "
    whose = "" if failed.constraint else table
    if failed.kind == "unique":
        return f"duplicate key value violates {a}unique {named}{whose}"
    if failed.kind == "exclusion":
        return f"conflicting key value violates {a and 'an '}exclusion {named}{whose}"
    relation = f' for relation "{failed.table}"' if failed.table else ""
    if failed.kind == "check":
        return f"new row{relation} violates {a}check {named}"
    assert failed.kind == "foreign_key", failed.kind
    on = f' on table "{failed.table}"' if failed.table else ""
    return f"the statement violates {a}foreign key {named}{on}"
