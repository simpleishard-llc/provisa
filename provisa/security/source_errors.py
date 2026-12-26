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
function's form raises (REQ-2167, REQ-2171).

A statement can raise an error in words of its client's own (DuckDB's ``error``, Trino's ``fail``),
and make a database quote any text: the words of a message are told only where every one of them is
written here or, of what is raised under Provisa's own mark over a row, in ``raised_sentences``. The
mark is no proof of who raised it: a client can know it.
"""

# Requirements: REQ-2087, REQ-2152

from __future__ import annotations

import functools
import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlglot import exp

from provisa.core.json_refusal import NON_FINITE, NonFiniteNumber
from provisa.core.pg_error import (
    MARK,
    PostgresError,
    driver_sqlstate,
    from_engine,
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
#: The classes a client raises itself for a connection it has not, by name. None is one a statement
#: can raise: DuckDB's HTTPException names the address a statement reads, elastic's and httpx's
#: TransportError is also of a body or a header that is not readable, an InterfaceError also of a
#: value a driver could not write or read, and Flight's are in the server's own words.
_CONNECTIONS = frozenset(
    {
        "ConnectionException",
        "InterruptException",
        "ConnectionError",
        "ConnectionTimeout",
        "NetworkError",
        "ProxyError",
        "TimeoutException",
        "PoolTimeout",
        "ServiceUnavailable",
        "SessionExpired",
        "TrinoConnectionError",
    }
)
_SERVER_CLOSED = (
    r"server closed the connection unexpectedly"
    r"(?:\s+This probably means the server terminated abnormally"
    r"(?:\s+before or while processing the request\.?)?)?\s*"
)
#: What a database says of its connection, whole: words of its own, each written here, since a
#: statement can raise an error that starts as one of these does.
_CONNECTION_SAID = re.compile(
    r"(?:terminating connection|cancell?ing (?:statement|query)|terminating background worker)"
    r"(?: due to| because of) (?:administrator command|user request|conflict with recovery"
    r"|unexpected postmaster exit|crash of another server process"
    r"|(?:statement|lock|transaction|idle-in-transaction|idle-session|authentication|replication)"
    r"(?: session)? timeout)"
    rf"(?:\n{_SERVER_CLOSED})?"
    rf"|{_SERVER_CLOSED}"
    r"|(?:the )?(?:connection|cursor|pool) (?:is|was|has been|already)"
    r" (?:closed|closing|lost|terminated)[!.]?"
    r"|cannot perform operation: another operation is in progress"
    r"|SSL connection has been closed unexpectedly|no connection to the server"
    r"|MySQL server has gone away|Lost connection to MySQL server(?: during query)?"
    r"|Lock wait timeout exceeded(?:; try restarting transaction)?"
    r"|Deadlock found when trying to get lock(?:; try restarting transaction)?|deadlock detected"
    r"|The connection attempt failed\.?|Communications link failure"
    r"|database is locked",
    re.IGNORECASE,
)
#: Oracle's of the same, read of its own driver's errors alone: none of its SQL raises a text.
_ORACLE_SAID = re.compile(
    r"ORA-\d{5}: TNS:[\w ,-]+|ORA-(?:01013|03113|03114|03135): [\w ,-]+"
    r"|DPY-100[12]: [\w ,-]+"
)
_ORACLE = ("oracledb", "cx_Oracle")
#: ODBC's codes of the same, which its driver gives and no statement does: a login refused and a
#: driver or a data source not found among them.
_CONNECTION_STATES = re.compile(r"08\w{3}|HYT0\d|HY008|28000|IM\d{3}")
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
_THROWN = re.compile(r"\bCode: 395\b")
#: Where ClickHouse's parser stopped, and the word it stopped at. A function that parses a value
#: (``formatQuery``) says the same of the value: see :func:`_misplaced`.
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
#: The start of a message that says what happened, the rest of it a name or a value.
_SAID_FIRST = re.compile(
    r"permission denied|Failed: database has been invalidated|Conflict on (?:tuple deletion|update)"
    r"|Catalog write-write conflict|write-write conflict"
    r"|Values were not provided for the following (?:prepared statement )?parameters",
    re.IGNORECASE,
)
#: What a connector of DuckDB says it was doing on the database it reads in place, the statement it
#: ran, with the values written in it, and what that database answered.
_ATTACHED = re.compile(
    r"(?P<doing>Failed to (?:execute|prepare|run|fetch|commit)"
    r"(?: (?:query|statement|COPY|header|data|rows|result|for|from|Postgres|MySQL))*)"
    r"(?: \"(?P<ran>.*)\")?: (?:(?:ERROR|FATAL|PANIC):\s+)?(?P<why>.*)",
    re.DOTALL,
)
_ABSENT = re.compile(
    r"(?:relation|table|schema|column|function) \"(?P<name>[^\"'\n]+)\" does not exist"
)
#: What a database adds under its message: PostgreSQL's fields, and the statement, as it and DuckDB
#: repeat it.
_ADDED = re.compile(r"\s*\n(?:DETAIL|HINT|CONTEXT|QUERY|WHERE|LINE \d+):.*", re.DOTALL)
#: Where DuckDB's and ClickHouse's message starts repeating the statement's expression.
_ECHOED = re.compile(r" when casting from source column |:? In scope ")


class _Failed(NamedTuple):
    """What failed, in the names the database gives it."""

    kind: str
    schema: str | None = None
    table: str | None = None
    column: str | None = None
    constraint: str | None = None
    type: str | None = None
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

_NAME = r"[^'\"`\n]+"
#: A type as a database writes it: its words, its size, its array brackets.
_TYPE = (
    r"(?P<type>(?:[A-Za-z][A-Za-z0-9_]*)(?: (?:precision|varying|with(?:out)? time zone))?"
    r"(?:\(\d+(?:, ?\d+)?\))?(?:\[\d*\])*)"
)
#: How each database words what failed, PostgreSQL's first (as another engine's connector repeats
#: it). A value the message holds is never captured.
_WORDED: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (kind, re.compile(pattern, re.IGNORECASE | re.DOTALL))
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
        ("convert", r"invalid (?P<type>date|time|timestamp|interval|uuid|json)\b"),
        ("convert", r"Malformed (?P<type>JSON)\b"),
        ("convert", r"Bad (?P<type>\w+) value\b"),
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
_NUMBER_OF_ORACLE = re.compile(r"ORA-\d{5}: ")
#: DuckDB's errors of a value, by class.
_DUCKDB_SAYS = {
    "ConversionException": "a value could not be converted",
    "OutOfMemoryException": "out of memory",
    "OutOfRangeException": "value out of range",
}
#: The types a cast's error may name: a database's own, without the size, whose digits a client's
#: own words could take from a value.
_KNOWN_TYPE = re.compile(
    r"(?P<known>(?:u?(?:tiny|small|medium|big|huge)?int(?:eger)?(?:2|4|8|16|32|64|128|256)?"
    r"|bool(?:ean)?|bit|n?(?:var)?char2?|string|n?text|character|numeric|number"
    r"|decimal(?:32|64|128|256)?|money|double|float(?:4|8|32|64)?|real|date(?:32)?"
    r"|(?:small)?datetime(?:2|64|offset)?|time|timetz|timestamp(?:tz|_?[nl]tz|_tz|_s|_ms|_ns)?"
    r"|interval|uuid|uniqueidentifier|jsonb?|xml|(?:var)?binary|bytea|blob|bytes)"
    r"(?: precision| varying| with(?:out)? time zone)?)(?:\([\d, ]+\))?(?:\[\d*\])*",
    re.IGNORECASE,
)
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
    r"division by zero|(?:smallint|integer|bigint|date|timestamp|interval) out of range"
    r"|value (?:overflows numeric format|out of range: (?:over|under)flow)|numeric field overflow"
    r"|negative substring length not allowed|malformed (?:array|range|multirange|record) literal"
    r"|date/time field value out of range|invalid input value for enum [\w.]+"
    r"|more than one row returned by a subquery used as an expression"
    r"|new row violates check option for view"
    r"|cannot take (?:logarithm of (?:zero|a negative number)|square root of a negative number)"
)
#: The function each engine's own error is raised with, by which a form of Provisa's calls it; a
#: PostgreSQL that runs forms has ``provisa_raise`` (``metadata_server_forms.RAISE_FUNCTIONS_SQL``).
_RAISED_WITH = {"duckdb": "error", "trino": "fail", "clickhouse": "throwif"}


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
    if _own_values(statement, _raises_with(exc)) and not _out_of_memory(exc):
        raised = from_engine(exc)
        return _unmarked(exc) if raised is None else _told_as(exc, raised, str(raised))
    names = _Names(statement, of_a_role or (statement is not None and statement.of_a_role))
    said = _told_alone(exc, names) if _of_a_database(exc) else exc
    if said is exc:
        _tell_what_led_to(exc, names)
    return _unmarked(said)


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
    under = getattr(exc, "orig", None)
    if isinstance(under, Exception):
        # SQLAlchemy's, around the driver's: it repeats the statement and its values.
        alone = _told_alone(under, names)
        if alone is under:
            return exc
        made = _made(exc, str(alone), None)
        made.__dict__["sqlstate"] = driver_sqlstate(alone)
        return made
    marked = _of_a_form(from_engine(exc))
    if marked is not None:
        # An error a catalog macro raised (pg_error.raising).
        return _told_as(exc, marked, _macro_said(marked))
    if isinstance(exc, DatabasePostgresError):  # the same, its mark read already
        sqlstate = exc.sqlstate if _of_a_form(exc) is not None else _INTERNAL
        return _made(exc, _macro_said(PostgresError(sqlstate, str(exc))), sqlstate)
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
    if _of_the_connection(exc, text) or _before_a_row(exc, text):
        return exc
    opening = _NUMBER_OF_ORACLE.match(text)
    said = _what_failed(exc, text, names)
    return _made(exc, (opening.group(0) if opening else "") + said, driver_sqlstate(exc))


def _of_a_form(raised: PostgresError | None) -> PostgresError | None:
    """``raised``, read under Provisa's mark, where its SQLSTATE is one Provisa raises with."""
    return raised if raised is not None and raised.sqlstate in STATES else None


def _macro_said(raised: PostgresError) -> str:
    """What is said of the error a macro or a function of Provisa's ``raised`` over a row: its
    message without the value, where that is a sentence Provisa raises, else its condition."""
    message = str(raised)
    if raised_whole(raised.sqlstate, message):
        return message
    message = _unvalued(message)
    return message if raised_whole(raised.sqlstate, message) else _words_of(raised.sqlstate)


def _told_duckdb(exc: Exception, text: str, names: _Names) -> Exception:
    """:func:`_told_alone` of DuckDB's ``exc``: its own, or that of a database it reads in place."""
    opening = _KIND_OF_DUCKDB.match(text)
    kind = opening.group(0) if opening else ""
    attached = None if _of_the_client(exc, text) else _ATTACHED.match(text, len(kind))
    if attached is None:
        said = text[len(kind) :]
        bound = type(exc).__name__ in _BOUND
        if bound or _FILE_SAID.match(text) or _of_the_connection(exc, said):
            return exc
        disabled = _DISABLED.search(said) if type(exc).__name__ == "PermissionException" else None
        words = _what_failed(exc, said, names) if disabled is None else disabled.group(0)
        return _made(exc, kind + words, None)
    doing, why = attached["doing"], _ADDED.sub("", attached["why"]).strip()
    if _CONNECTION_SAID.fullmatch(why) or _absent(doing, attached["ran"], why):
        said = why
    else:
        said = _what_failed(exc, attached["why"], names)
    return _made(exc, f"{kind}{doing}: {said}", None)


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
    if _non_finite(text):
        return str(NonFiniteNumber())
    if len(text) > 2 * _READ_OF_A_MESSAGE:
        # A value can be of any size, and a database's words are around it.
        text = text[:_READ_OF_A_MESSAGE] + text[-_READ_OF_A_MESSAGE:]
    sqlstate = driver_sqlstate(exc)
    failed = None if _of_the_client(exc, text) else _failed(text, sqlstate)
    if failed is not None:
        return _said(_served(failed, names))
    first = _SAID_FIRST.match(text) or _misplaced(text, names)
    return _condition(exc, sqlstate) if first is None else first.group(0)


def _misplaced(text: str, names: _Names) -> re.Match[str] | None:
    """Where ClickHouse could not parse a statement of Provisa's own, when the statement has that
    word at that place: what is told is then the statement's, whatever raised it. A role's
    statement is told nothing of it: a role could try its guesses of a value there."""
    statement = names.statement
    if names.of_a_role or statement is None or statement.served is not None:
        return None
    placed = _MISPLACED.search(text)
    if placed is None:
        return None
    start = int(placed["at"]) - 1  # counted in bytes, from one
    written = statement.text.encode()[start : start + len(placed["word"])]
    return placed if written == placed["word"].encode() else None


def _of_the_client(exc: Exception, text: str) -> bool:
    """Whether ``exc`` is what a statement raises by calling the engine's own function for it, or
    can be: its text is then whatever the client wrote. No connector, no constraint and no cast
    raises DuckDB's class of it, Trino's name or ClickHouse's code."""
    if _is_federation(exc):
        return getattr(exc, "error_name") == "GENERIC_USER_ERROR"
    if _is_duckdb(exc):
        return type(exc).__name__ == "InvalidInputException"
    return _THROWN.search(text) is not None


def _non_finite(text: str) -> bool:
    """Whether a backend raised the refusal of NaN and infinity in JSON
    (``json_refusal.non_finite_refusal``), and does not only repeat the statement that can."""
    return NON_FINITE in text and NON_FINITE in _ECHOED.split(_ADDED.sub("", text), maxsplit=1)[0]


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


def _of_the_connection(exc: Exception, text: str) -> bool:
    """Whether ``exc`` is of the connection to the database, lost, refused, timed out or
    cancelled, and not of a statement on it."""
    if _is_federation(exc):
        if getattr(exc, "error_name") in _CLUSTER:
            return True
        # A connector's, which repeats what the database it reads said.
    elif any(cls.__name__ in _CONNECTIONS for cls in type(exc).__mro__):
        return "url: " not in text.lower()  # a request's own address can hold a value
    elif _of_libpq(exc):
        if any(cls.__name__ == "OperationalError" for cls in type(exc).__mro__):
            return True
    code = exc.args[0] if exc.args else None
    if _root(exc) == "pyodbc" and isinstance(code, str) and _CONNECTION_STATES.fullmatch(code):
        return True
    said = text.strip()
    if _root(exc) in _ORACLE and _ORACLE_SAID.fullmatch(said):
        return True
    return _CONNECTION_SAID.fullmatch(said) is not None


def _before_a_row(exc: Exception, text: str) -> bool:
    """Whether ``exc`` was raised of the statement itself, before a row was read."""
    if _is_federation(exc):
        return getattr(exc, "error_name") in _ANALYSED and _PLACED.match(text) is not None
    number = exc.args[0] if exc.args else None
    if not isinstance(number, int) or number not in _MYSQL_MISSING_CODES:
        return False
    return _MYSQL_MISSING.fullmatch(text) is not None


def _tell_what_led_to(exc: Exception, names: _Names) -> None:
    """Put in place of a database's error that ``exc``, one of Provisa's own, was raised from (a
    load's ``RowsMayRemain``) the one it is told as."""
    seen: list[BaseException] = []  # an error can be its own cause, through others
    left: list[BaseException] = [exc]
    while left:
        at = left.pop()
        if any(at is earlier for earlier in seen):
            continue
        seen.append(at)
        hides = at.__suppress_context__
        for link in ("__cause__", "__context__"):
            led = getattr(at, link)
            if led is None:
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
    raised = _of_a_form(raised_in(fields.get(b"M", "")))
    if raised is not None:
        return _macro_said(raised)
    named = {name: fields.get(code) for code, name in _FIELDS.items()}
    return without_marks(_postgres_said(named, _Names(statement, of_a_role=True)))


def postgres_code(fields: Mapping[bytes, str]) -> str | None:
    """The SQLSTATE of the same: Provisa's own where a form of its raised the error by a cast."""
    raised = _of_a_form(raised_in(fields.get(b"M", "")))
    return fields.get(b"C") if raised is None else raised.sqlstate


def _told_postgres(exc: Exception, fields: Mapping[str, str | None], names: _Names) -> Exception:
    said = _postgres_said(fields, names)
    if said == fields["message_primary"] and (_of_the_statement(fields) or str(exc) == said):
        return exc
    return _made(exc, said, fields["sqlstate"])


def _of_the_statement(fields: Mapping[str, str | None]) -> bool:
    """Whether PostgreSQL raised the error of the statement it was sent, before it read a row: it
    places it in that statement, or its planner raised it. SQL that a function or a trigger runs
    has its error placed in that SQL, and a context; so has a name or a type read from a value."""
    if fields["context"] or fields["internal_query"] or fields["internal_position"]:
        return False
    return bool(fields["statement_position"]) or fields["source_file"] in _PLANNED_IN


def _postgres_said(fields: Mapping[str, str | None], names: _Names) -> str:
    """What is said of an error with PostgreSQL's ``fields``."""
    sqlstate, message = fields["sqlstate"] or "", fields["message_primary"] or ""
    if sqlstate == _OUT_OF_MEMORY:
        return _words_of(sqlstate)
    if _non_finite(message):
        return str(NonFiniteNumber())
    if fields["source_function"] == "exec_stmt_raise":
        # A trigger's or a function's own RAISE: its author's text, which may quote the row.
        return f"a routine of the source refused the statement (SQLSTATE {sqlstate})"
    if _of_the_statement(fields) or _CONNECTION_SAID.fullmatch(message):
        return message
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
    told_as = (_OF_A_TYPE,) if fields["context"] else (_OF_A_TYPE, _OF_A_VALUE)
    return _postgres_words(sqlstate, message, told_as)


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
    written = re.sub(r"'(?:[^']|'')*'", "''", sql).replace('"', "")
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", written, re.IGNORECASE) is not None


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
_SPARK_CLASS = re.compile(r"\[?(?P<name>[A-Z][A-Z0-9_]*(?:\.[A-Z0-9_]+)*)\b")
#: The statuses of a call that reached no answer, whose details are the call's and no statement's.
_SPARK_CALL = frozenset({"CANCELLED", "DEADLINE_EXCEEDED", "UNAUTHENTICATED", "UNAVAILABLE"})


def spark_said(code: str, details: str, sql: str) -> str:
    """What is told of the ``details`` a Spark cluster failed ``sql`` with, under the gRPC status
    ``code``: the error's class, and each name it quotes that ``sql`` is written with."""
    if code in _SPARK_CALL:
        return details
    stated = _SPARK_CLASS.match(details)
    if stated is None or stated["name"] not in _SPARK_CLASSES:
        return "the source refused the statement"
    quoted = dict.fromkeys(re.findall(r"`([^`]+)`", details))
    named = [f"`{name}`" for name in quoted if _names(sql.replace("`", ""), name)]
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
    """The message of ``exc`` as its database wrote it: Trino's and a numbered error (MySQL's
    ``(1366, "...")``) print as more than that."""
    if _is_federation(exc):
        return getattr(exc, "message")
    if len(exc.args) == 2 and isinstance(exc.args[0], int) and isinstance(exc.args[1], str):
        return exc.args[1]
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


def _failed(text: str, sqlstate: str | None) -> _Failed | None:
    """What failed, read from a database's own words for it; None when none is known."""
    text = _ADDED.sub("", text)
    for kind, worded in _WORDED:
        found = worded.search(text)
        if found is not None:
            named = {k: v for k, v in found.groupdict().items() if v is not None}
            if "type" in named:
                known = _KNOWN_TYPE.fullmatch(named.pop("type"))
                if known is not None:
                    named["type"] = known["known"]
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
        return _Failed(failed.kind, type=failed.type) if names.of_a_role else failed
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
        # The type is the statement's cast; the rest names a table the role has not.
        return _Failed(failed.kind, type=failed.type)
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
        made = re.fullmatch(rf"{re.escape(meta.table_name)}_(.+)_check\d*", constraint)
        return made is not None and made[1].lower() in as_named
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
        return "a value could not be converted" + (f" to {failed.type}" if failed.type else "")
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
