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

What is written is what is known to be safe (a type, a constraint, a table, a column, the words of
the error's condition); a message no rule here reads is answered by its condition alone, never as
it came. Only an error a value can cause is written again: a syntax error, a missing table, a lost
connection is the database's as it said it. So is the error of a statement that reads no row, and
one PostgreSQL places at a literal of the statement: the value is the statement's own.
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

from provisa.core.pg_error import END, MARK, driver_sqlstate, from_engine

if TYPE_CHECKING:
    from provisa.compiler.sql_types import CompilationContext, TableMeta
    from provisa.transpiler.bind_style import BoundStatement

#: The SQLSTATE classes an error a value caused is in: cardinality, data, integrity, a routine's
#: own (triggered action, external routine, PL/pgSQL), a foreign server's, WITH CHECK OPTION.
_VALUE_CLASSES = frozenset({"09", "21", "22", "23", "27", "2F", "38", "39", "44", "HV", "P0"})
#: Of those, the classes whose messages PostgreSQL itself writes, a value of a row always quoted.
_POSTGRES_WORDS = frozenset({"21", "22", "44"})
#: The driver classes of an error a value caused, by name: DB-API's two, DuckDB's, Neo4j's, Arrow's.
_VALUE_ERRORS = frozenset(
    {
        "DataError",
        "IntegrityError",
        "ConversionException",
        "OutOfRangeException",
        "ConstraintException",
        "InvalidInputException",
        "ConstraintError",
        "ArrowInvalid",
    }
)
#: Trino's names of the same.
_VALUE_NAMES = frozenset(
    {
        "INVALID_CAST_ARGUMENT",
        "INVALID_FUNCTION_ARGUMENT",
        "NUMERIC_VALUE_OUT_OF_RANGE",
        "DIVISION_BY_ZERO",
        "CONSTRAINT_VIOLATION",
        "SUBQUERY_MULTIPLE_ROWS",
        "GENERIC_USER_ERROR",
        "JSON_INPUT_CONVERSION_ERROR",
        "HIVE_BAD_DATA",
        "ICEBERG_BAD_DATA",
        "PARQUET_BAD_DATA",
        "JDBC_ERROR",
    }
)
#: Trino's names of an error of the statement itself, found before it reads a row.
_STATEMENT_NAMES = frozenset({"TYPE_MISMATCH", "SYNTAX_ERROR", "FUNCTION_NOT_FOUND"})
#: The wordings of the same in an error whose class and code do not say (a connector's remote
#: error, a warehouse that has one class for all).
_SAYS_VALUE = re.compile(
    r"duplicate key \"|duplicate entry '|duplicate key value|failing row contains|\bDETAIL:"
    r"|converting the \w+ value|conversion failed when|error converting"
    r"|truncated (?:incorrect|value)|incorrect [\w ]+ value|out of range value"
    r"|(?:cannot|can't|could not|unable to|failed to) (?:cast|parse|convert|coerce)\b"
    r"|value '.*' (?:is not recognized|of the type)|malformed json|bad \w+ value"
    r"|invalid (?:date|time|timestamp|datetime|number|numeric|interval|uuid|json)\b[^\n]*:"
    r"|column values:|\[CAST_|SQLSTATE[:( ]+2[123]|already exists with label"
    r"|ORA-(?:00001|01400|01407|01438|01722|018\d\d|0229\d|12899)|data exception - |violates \w+",
    re.IGNORECASE | re.DOTALL,
)
#: A statement an attached database's connector ran, quoted with the values written in it.
_RAN = re.compile(
    r"(Failed to (?:execute|prepare) (?:query|statement|COPY)[^\n\"]*?) \".*\":", re.DOTALL
)
#: What PostgreSQL adds under its message.
_ADDED = re.compile(r"\n(?:DETAIL|HINT|CONTEXT|QUERY|WHERE):.*", re.DOTALL)
_CONTEXT = re.compile(r"\n(?:CONTEXT|WHERE|QUERY):.*", re.DOTALL)


class _Failed(NamedTuple):
    """What failed, in the names the database gives it."""

    kind: str
    schema: str | None = None
    table: str | None = None
    column: str | None = None
    constraint: str | None = None
    type: str | None = None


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

#: The start of a database's message that says which error it is and holds no value: DuckDB's kind,
#: Oracle's number.
_OPENING = re.compile(r"(?:[A-Z][A-Za-z]*(?: [A-Za-z]+){0,3} Error|ORA-\d{5}): ")
#: Words, and a type's size: what a message PostgreSQL wrote holds beside its quoted value.
_WORDS = re.compile(r"(?:[A-Za-z_][\w'-]*(?:\(\d+(?:, ?\d+)?\)|\[\]|\(\))?(?:, | |/|\.|; |$))+")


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
    return type(cls.__name__, (_Told, cls), body)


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
def source_errors(statement: BoundStatement | None = None) -> Iterator[None]:
    """Around ``statement`` as a driver or an engine runs it: an error the database raises leaves
    as :func:`told` tells it, with nothing of the database's own exception."""
    try:
        yield
    except Exception as exc:
        failure = told(exc, statement)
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


def told(exc: Exception, statement: BoundStatement | None = None) -> Exception:
    """``exc`` as what a source or an engine raised running ``statement``: itself when it is not a
    database's, or no value of a row can be in it; else the error that stands for it."""
    if _own_values(statement):
        return exc
    said = _told_alone(exc, statement) if _of_a_database(exc) else exc
    if said is exc:
        _tell_what_led_to(exc, statement)
    return said


def _told_alone(exc: Exception, statement: BoundStatement | None) -> Exception:
    """:func:`told` of a database's own ``exc``, whatever it was raised from."""
    if isinstance(exc, _Told):
        return exc
    text = _text(exc)
    marked = from_engine(exc)
    if marked is not None:
        # An error a catalog macro raised (pg_error.raising): its mark stays, which is what tells
        # PostgreSQL's code to the client.
        if marked.sqlstate[:2] not in _VALUE_CLASSES:
            return exc
        said = _postgres_words(marked.sqlstate, str(marked))
        return _made(exc, f"{MARK} {marked.sqlstate}: {said}{END}", None)
    diag = getattr(exc, "diag", None)
    if diag is not None and getattr(diag, "sqlstate", None):
        fields = {name: getattr(diag, name, None) for name in _FIELDS.values()}
        return _told_postgres(exc, fields, text, statement)
    sqlstate = driver_sqlstate(exc)
    if len(text) > 2 * _READ_OF_A_MESSAGE:
        # A value can be of any size, and a database's words are around it.
        text = text[:_READ_OF_A_MESSAGE] + text[-_READ_OF_A_MESSAGE:]
    if not _caused_by_value(exc, sqlstate, text):
        return exc
    failed = _failed(text, sqlstate)
    named = None if failed is None else _served(failed, statement)
    opening = _OPENING.match(text)
    said = _condition(exc, sqlstate) if named is None else _said(named)
    return _made(exc, (opening.group(0) if opening else "") + said, sqlstate)


def _tell_what_led_to(exc: Exception, statement: BoundStatement | None) -> None:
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
                led = _told_alone(led, statement)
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
    b"R": "source_function",
    b"s": "schema_name",
    b"t": "table_name",
    b"c": "column_name",
    b"d": "datatype_name",
    b"n": "constraint_name",
}


def postgres_said(fields: Mapping[bytes, str]) -> str:
    """The message of a PostgreSQL ErrorResponse read off the wire (its fields by their codes),
    as :func:`told` tells the error psycopg raises for it."""
    named = {name: fields.get(code) for code, name in _FIELDS.items()}
    return _postgres_said(named, None)


def _told_postgres(
    exc: Exception, fields: Mapping[str, str | None], text: str, statement: BoundStatement | None
) -> Exception:
    sqlstate = fields["sqlstate"]
    assert sqlstate is not None  # what the caller read the fields for
    said = _postgres_said(fields, statement)
    if said == fields["message_primary"]:
        if sqlstate[:2] not in _VALUE_CLASSES or fields["statement_position"]:
            # The database's own words: without where a routine was, which quotes the statement
            # the routine ran.
            kept = _CONTEXT.sub("", text)
            return exc if kept == text else _made(exc, kept, sqlstate)
        if text.strip() == said:
            return exc
    return _made(exc, said, sqlstate)


def _postgres_said(fields: Mapping[str, str | None], statement: BoundStatement | None) -> str:
    """What is said of an error with PostgreSQL's ``fields``."""
    sqlstate, message = fields["sqlstate"] or "", fields["message_primary"] or ""
    if fields["source_function"] == "exec_stmt_raise":
        # A trigger's or a function's own RAISE: its author's text, which may quote the row.
        return f"a routine of the source refused the statement (SQLSTATE {sqlstate})"
    if sqlstate[:2] not in _VALUE_CLASSES:
        return message
    if sqlstate[:2] == "22" and fields["statement_position"] and not fields["context"]:
        return message  # placed at a literal: the value is written in the statement
    if sqlstate[:2] == "23":
        kind = _KIND_OF_STATE.get(sqlstate)
        if kind is None:
            return _words_of(sqlstate)
        if kind == "check" and fields["datatype_name"] and not fields["table_name"]:
            return message  # a domain's: PostgreSQL names the domain and its constraint alone
        failed = _Failed(
            kind,
            fields["schema_name"],
            fields["table_name"],
            fields["column_name"],
            fields["constraint_name"],
        )
        return _said(_served(failed, statement))
    return _postgres_words(sqlstate, message)


def _postgres_words(sqlstate: str, message: str) -> str:
    """PostgreSQL's ``message`` without the value it quotes. It writes a value of a row between
    quotes, the value's own quotes as they are: everything from the first to the last goes, and
    what is left must be words."""
    if sqlstate[:2] in _POSTGRES_WORDS:
        opened, closed = message.find('"'), message.rfind('"')
        if opened != -1:
            head, tail = message[:opened].rstrip(" :"), message[closed + 1 :].strip()
            message = f"{head} {tail}".strip()
        if _WORDS.fullmatch(message):
            return message
    failed = _failed(message, sqlstate) if sqlstate[:2] == "23" else None
    return _words_of(sqlstate) if failed is None else _said(failed)


def _words_of(sqlstate: str) -> str:
    """The words of a SQLSTATE's condition name (``invalid text representation``)."""
    from provisa.executor.drivers.postgresql import condition_name

    name = condition_name(sqlstate)
    if name is None:  # a code of a source's own: it names itself
        return f"the source refused the statement (SQLSTATE {sqlstate})"
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).lower()


def _condition(exc: Exception, sqlstate: str | None) -> str:
    """What an error no rule reads is told by: its code, else its class."""
    if sqlstate is not None and re.fullmatch(r"\w{5}", sqlstate):
        return _words_of(sqlstate)
    named = getattr(exc, "error_name", None)
    if isinstance(named, str) and named in _VALUE_NAMES:
        return named.replace("_", " ").lower()
    return "the source could not take a value the statement met"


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


def _of_a_database(exc: Exception) -> bool:
    """Whether ``exc`` is a database's or its driver's: not Provisa's own, whose text it wrote, nor
    Python's."""
    root = type(exc).__module__.partition(".")[0]
    return root not in ("provisa", "builtins", "asyncio", "concurrent", "sqlglot") or (
        _is_federation(exc)
    )


def _caused_by_value(exc: Exception, sqlstate: str | None, text: str) -> bool:
    if sqlstate is not None and sqlstate[:2] in _VALUE_CLASSES:
        return True
    if any(cls.__name__ in _VALUE_ERRORS for cls in type(exc).__mro__):
        return True
    if _is_federation(exc) and getattr(exc, "error_name") in _STATEMENT_NAMES:
        return False
    if getattr(exc, "error_name", None) in _VALUE_NAMES:
        return True
    return _RAN.search(text) is not None or _SAYS_VALUE.search(text) is not None


def _own_values(statement: BoundStatement | None) -> bool:
    """Whether every value ``statement`` can meet is its own: it reads no relation, and calls no
    function that could read one."""
    tree = None if statement is None else statement.lowered
    return tree is not None and tree.find(exp.Table, exp.Command, exp.Anonymous) is None


def _failed(text: str, sqlstate: str | None) -> _Failed | None:
    """What failed, read from a database's own words for it; None when none is known."""
    text = _ADDED.sub("", _RAN.sub(r"\1:", text))
    for kind, worded in _WORDED:
        found = worded.search(text)
        if found is not None:
            return _Failed(kind, **{k: v for k, v in found.groupdict().items() if v is not None})
    kind = _KIND_OF_STATE.get(sqlstate) if sqlstate is not None else None
    return None if kind is None else _Failed(kind)


# -- names ----------------------------------------------------------------------------------------


def _served(failed: _Failed, statement: BoundStatement | None) -> _Failed:
    """``failed`` in the names of the role ``statement`` runs for; as the database names it for a
    statement of Provisa's own, which answers no role."""
    ctx = None if statement is None else statement.served
    if ctx is None:
        return failed
    if failed.table is None:
        # DuckDB's duplicate key and Oracle's constraint name no table: the one written.
        target = _written_table(statement)
        failed = failed._replace(table=target)
    return _in_names(failed, ctx)


def _written_table(statement: BoundStatement | None) -> str | None:
    tree = None if statement is None else statement.lowered
    write = None if tree is None else tree.find(exp.Insert, exp.Update, exp.Delete, exp.Merge)
    table = None if write is None else write.this.find(exp.Table)
    return None if table is None else table.name


def _in_names(failed: _Failed, ctx: CompilationContext) -> _Failed:
    """``failed`` as ``ctx``'s role is served it: the table's and the column's published names, and
    none for one it is not served; a constraint's name unless it holds a name the role is not
    given (``people_ssn_key``)."""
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
    if constraint is not None and not _names_only_served(constraint, meta, ctx):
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


def _names_only_served(constraint: str, meta: TableMeta, ctx: CompilationContext) -> bool:
    """Whether a constraint's name may be told: it is one the role is served (the on_conflict
    constraints of its schema), or it holds the name of no registered column it is not."""
    if any(constraint == name for name, _ in ctx.unique_constraints[meta.table_id]):
        return True
    lowered = constraint.lower()
    return not any(column.lower() in lowered for column in ctx.unserved_columns[meta.table_id])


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
        return f"a value could not be converted to {failed.type}"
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
