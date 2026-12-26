# Copyright (c) 2026 Kenneth Stott
# Canary: 3b9e2d71-58c4-4f0a-a6d3-c1f74e0b92a8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which kind of failure a source's error is told as is chosen by nothing a row holds (REQ-2087).

The kind is read from the error's name, its code or its class first; where words are read, only the
database's own words before the first quoted value are. A value that holds another error's words, a
constraint's sentence, the refusal of a number JSON cannot hold, ClickHouse's code of throwIf, a cut
(``\\nDETAIL: ``) or Provisa's mark chooses nothing: every value is told alike. The mark is honoured
only where Provisa wrote it: at the start of the message its engine's raise writes, or in the
statement it sent."""

# Requirements: REQ-2087

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import duckdb
import psycopg
import pytest
import sqlglot

from provisa.core.json_refusal import NON_FINITE, non_finite_refusal
from provisa.core.pg_error import END, MARK, postgres_error
from provisa.executor.drivers.duckdb_arrow import answered_batches
from provisa.executor.errors import FederationError
from provisa.federation.clickhouse_runtime import ChdbRefused
from provisa.security.raised_sentences import STATES
from provisa.security.source_errors import SourceBatches, postgres_code, postgres_said, told
from provisa.transpiler.bind_style import BoundStatement

_SECRET = "zqsecret"
_IN_STATES = sorted(STATES)[0]

#: What a row's value can hold, each told alike.
_VALUES = (
    "abc",
    f"{_SECRET} division by zero",
    "division by zero",
    "more than one row",
    "out of range",
    "overflow",
    "cast 'x' as INT",
    "convert 'x' to uuid",
    'null value in column "note" violates not-null',
    f'duplicate key value violates unique constraint "{_SECRET}"',
    "Violation of PRIMARY KEY constraint 'pk'",
    "Duplicate entry 'x' for key 't.k'",
    NON_FINITE,
    f"{NON_FINITE}: NaN",
    "Code: 395. DB::Exception: x",
    "permission denied",
    f"{MARK} {_IN_STATES}: hello{END}",
    f"{MARK} XX123: hello{END}",
    "x' ",
    'x" ',
    "x` ",
    "x\nDETAIL: ",
    "x' for key 'z.fake",
    "y" * 3100 + " division by zero",
)


def _of(module: str, name: str, **held: Any) -> type[Exception]:
    return type(name, (Exception,), {"__module__": module, **held})


def _snowflake(value: str) -> Exception:
    raised = _of("snowflake.connector.errors", "ProgrammingError")(
        f"100038 (22018): Numeric value '{value}' is not recognized"
    )
    raised.sqlstate, raised.errno = "22018", 100038
    return raised


#: Each engine's error over a value, as its driver raises it.
_RAISED: dict[str, Callable[[str], Exception]] = {
    "trino INVALID_FUNCTION_ARGUMENT": lambda v: FederationError(
        "USER_ERROR", "INVALID_FUNCTION_ARGUMENT", f"Cannot convert value to JSON: '{v}'", "q"
    ),
    "trino JDBC_ERROR": lambda v: FederationError(
        "EXTERNAL", "JDBC_ERROR", f'ERROR: invalid input syntax for type integer: "{v}"', "q"
    ),
    "trino NUMERIC_VALUE_OUT_OF_RANGE": lambda v: FederationError(
        "USER_ERROR", "NUMERIC_VALUE_OUT_OF_RANGE", f"Value '{v}' is out of range for DECIMAL", "q"
    ),
    "trino INVALID_CAST_ARGUMENT": lambda v: FederationError(
        "USER_ERROR", "INVALID_CAST_ARGUMENT", f"Cannot cast '{v}' to INT", "q"
    ),
    "clickhouse 117": lambda v: ChdbRefused(
        f"Code: 117. DB::Exception: Cannot parse JSON object here: {v}: while executing "
        "'FUNCTION CAST(__table1.v :: 2, 'JSON'_String :: 1) -> CAST(__table1.v :: 2, "
        "'JSON'_String :: 1) JSON : 0'. (INCORRECT_DATA)"
    ),
    "clickhouse 6": lambda v: ChdbRefused(
        f"Code: 6. DB::Exception: Cannot parse string '{v}' as Int32: syntax error at begin of"
        " string. (CANNOT_PARSE_TEXT)"
    ),
    "attached malformed array literal": lambda v: duckdb.IOException(
        f'IO Error: Failed to fetch header for COPY: ERROR:  malformed array literal: "{v}"\n'
        'DETAIL:  Array value must start with "{" or dimension information.\n'
    ),
    "attached time zone": lambda v: duckdb.IOException(
        f'IO Error: Failed to fetch header for COPY: ERROR:  time zone "{v}" not recognized\n'
    ),
    "attached to_date": lambda v: duckdb.IOException(
        f'IO Error: Failed to fetch header for COPY: ERROR:  invalid value "{v}" for "YYYY"\n'
        "DETAIL:  Value must be an integer.\n"
    ),
    "attached invalid input syntax": lambda v: duckdb.IOException(
        "IO Error: Failed to fetch header for COPY: ERROR:  invalid input syntax for type "
        f'integer: "{v}"\n'
    ),
    "duckdb conversion": lambda v: duckdb.ConversionException(
        f"Conversion Error: Could not convert string '{v}' to INT32"
    ),
    "duckdb out of range": lambda v: duckdb.OutOfRangeException(
        f"Out of Range Error: Could not convert string '{v}' to INT8"
    ),
    "mysql 1292": lambda v: _of("pymysql.err", "DataError")(
        1292, f"Truncated incorrect INTEGER value: '{v}'"
    ),
    "mysql 1366": lambda v: _of("pymysql.err", "DataError")(
        1366, f"Incorrect integer value: '{v}' for column 'n' at row 1"
    ),
    "mysql 1062": lambda v: _of("pymysql.err", "IntegrityError")(
        1062, f"Duplicate entry '{v}' for key 't.k'"
    ),
    "mysql 1644": lambda v: _of("pymysql.err", "OperationalError")(1644, v),
    "sql server pyodbc": lambda v: _of("pyodbc", "DataError")(
        "22018",
        "[22018] [Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Conversion failed when "
        f"converting the varchar value '{v}' to data type int. (245) (SQLExecDirectW)",
    ),
    "sql server pyodbc raiserror": lambda v: _of("pyodbc", "ProgrammingError")(
        "42000",
        f"[42000] [Microsoft][ODBC Driver 18 for SQL Server][SQL Server]{v} (50000)"
        " (SQLExecDirectW)",
    ),
    "sql server pymssql": lambda v: _of("pymssql", "OperationalError")(
        245,
        f"Conversion failed when converting the varchar value '{v}' to data type int.DB-Lib error"
        " message 20018, severity 16:\nGeneral SQL Server error: Check messages from the SQL"
        " Server\n".encode(),
    ),
    "oracle raise_application_error": lambda v: _of("oracledb.exceptions", "DatabaseError")(
        f"ORA-20001: {v}"
    ),
    "snowflake": _snowflake,
    "bigquery": lambda v: _of("google.api_core.exceptions", "BadRequest")(
        f"400 Bad int64 value: {v}"
    ),
    "another driver": lambda v: _of("some_driver.errors", "DataError")(
        f"Conversion failed when converting the varchar value '{v}' to data type int."
    ),
}


def _told_as(raised: Exception, statement: BoundStatement | None = None) -> tuple[Any, ...]:
    err = told(raised, statement)
    codes = tuple(getattr(err, name, None) for name in ("code", "errno", "error_name"))
    return getattr(err, "sqlstate", None), str(err), err.args, codes


@pytest.mark.parametrize("engine", sorted(_RAISED))
def test_every_value_is_told_alike(engine):
    said = {_told_as(_RAISED[engine](value)) for value in _VALUES}
    assert len(said) == 1, said
    ((_, text, args, _),) = said
    assert _SECRET not in f"{text}{args}" and "hello" not in text


@pytest.mark.parametrize("engine", sorted(_RAISED))
def test_every_value_is_told_alike_to_a_role(engine):
    statement = BoundStatement("SELECT note FROM t", (), None, of_a_role=True)
    said = {_told_as(_RAISED[engine](value), statement) for value in _VALUES}
    assert len(said) == 1, said


# -- PostgreSQL, through psycopg ------------------------------------------------------------------


def _postgres(sqlstate: str, message: str) -> psycopg.Error:
    info = {ord(b"C"): sqlstate.encode(), ord(b"M"): message.encode()}
    return psycopg.errors.lookup(sqlstate)(message, info=info, encoding="utf-8")


@pytest.mark.parametrize("statement", [None, BoundStatement("SELECT 1", (), None)])
def test_postgresqls_cast_is_told_by_its_sqlstate_alone(statement):
    said = set()
    for type_ in ("integer", "uuid", "date", "double precision"):
        for value in _VALUES:
            message = f'invalid input syntax for type {type_}: "{value}"'
            said.add(_told_as(_postgres("22P02", message), statement))
    assert {text for _, text, _, _ in said} == {"a value could not be converted"}, said


def test_a_value_holding_the_mark_is_not_read_off_the_wire():
    statement = BoundStatement("SELECT note::int FROM t", (), None, of_a_role=True)
    said = set()
    for value in _VALUES:
        fields = {b"C": "22P02", b"M": f'invalid input syntax for type integer: "{value}"'}
        said.add((postgres_code(fields, statement), postgres_said(fields, statement)))
    assert said == {("22P02", "a value could not be converted")}, said


def test_a_value_holding_the_refusal_of_a_number_json_cannot_hold_is_not_read():
    statement = BoundStatement("SELECT note::float8 FROM t", (), None, of_a_role=True)
    message = f'invalid input syntax for type double precision: "{NON_FINITE}: NaN"'
    assert non_finite_refusal(told(_postgres("22P02", message), statement)) is None
    assert NON_FINITE not in postgres_said({b"C": "22P02", b"M": message}, statement)


def test_provisas_refusal_of_a_number_json_cannot_hold_is_read_where_it_wrote_it():
    sql = (
        "SELECT CASE WHEN x <> 'NaN' THEN x ELSE CAST('json.non_finite_number: ' || CAST(x AS TEXT)"
        " AS DOUBLE PRECISION) END FROM t"
    )
    statement = BoundStatement(sql, (), None, of_a_role=True)
    message = f'invalid input syntax for type double precision: "{NON_FINITE}: NaN"'
    assert non_finite_refusal(told(_postgres("22P02", message), statement)) is not None
    assert NON_FINITE in postgres_said({b"C": "22P02", b"M": message}, statement)


# -- Provisa's mark -------------------------------------------------------------------------------


def _marked(sqlstate: str) -> str:
    return f"{MARK} {sqlstate}: hello{END}"


@pytest.mark.parametrize(
    "make",
    [
        lambda v: FederationError("USER_ERROR", "INVALID_CAST_ARGUMENT", f"Cannot cast '{v}'", "q"),
        lambda v: duckdb.ConversionException(
            f"Conversion Error: Could not convert string '{v}' to INT32"
        ),
        lambda v: duckdb.IOException(
            "IO Error: Failed to fetch header for COPY: ERROR:  invalid input syntax for type "
            f'integer: "{v}"\n'
        ),
        lambda v: ChdbRefused(f"Code: 117. DB::Exception: Cannot parse JSON object here: {v}"),
        lambda v: _of("pymysql.err", "DataError")(
            1292, f"Truncated incorrect INTEGER value: '{v}'"
        ),
    ],
)
@pytest.mark.parametrize("sqlstate", [_IN_STATES, "XX123"])
def test_a_value_holding_the_mark_is_not_read_as_provisas(make, sqlstate):
    statement = BoundStatement("SELECT note FROM t", (), None, of_a_role=True)
    plain = _told_as(make("abc"), statement)
    assert _told_as(make(_marked(sqlstate)), statement) == plain
    assert _told_as(make(_marked(sqlstate))) == _told_as(make("abc"))


def test_a_value_holding_the_mark_in_a_later_batch_is_not_read_as_provisas():
    statement = BoundStatement("SELECT note::int FROM t", (), None, of_a_role=True)

    def reader():
        raise OSError(
            f"Conversion Error: Could not convert string '{_marked(_IN_STATES)}' to INT32"
        )
        yield

    with pytest.raises(Exception) as raised:
        next(SourceBatches(answered_batches(reader()), statement))
    assert postgres_error(raised.value) is None
    assert str(raised.value) == "Conversion Error: a value could not be converted"


@pytest.mark.parametrize(
    "raised",
    [
        lambda m: duckdb.InvalidInputException(f"Invalid Input Error: {m}"),
        lambda m: FederationError("USER_ERROR", "GENERIC_USER_ERROR", m, "q"),
        lambda m: ChdbRefused(f"Code: 395. DB::Exception: {m}: while executing 'FUNCTION throwIf'"),
    ],
)
def test_the_mark_its_engines_raise_writes_is_honoured(raised):
    err = told(raised(_marked(_IN_STATES)), BoundStatement("SELECT note FROM t", (), None))
    assert getattr(err, "sqlstate", None) == _IN_STATES


def test_the_mark_a_cast_of_provisas_statement_writes_is_honoured():
    sql = f"SELECT CAST(CAST('{MARK} {_IN_STATES}: ' || 'hello' || '{END}' AS INTEGER) AS TEXT)"
    statement = BoundStatement(
        sql + " FROM t", (), None, lowered=sqlglot.parse_one(sql + " FROM t")
    )
    raised = duckdb.ConversionException(
        f"Conversion Error: Could not convert string '{_marked(_IN_STATES)}' to INT32"
    )
    assert getattr(told(raised, statement), "sqlstate", None) == _IN_STATES
    fields = {
        b"C": "22P02",
        b"M": f'invalid input syntax for type integer: "{_marked(_IN_STATES)}"',
    }
    assert postgres_code(fields, statement) == _IN_STATES


# -- a statement DuckDB ran on a database it attaches, its values written in it --------------------


@pytest.mark.parametrize(
    "value",
    [
        "abc",
        'x": division by zero',
        "x'\": division by zero",
        'x": ERROR:  division by zero',
        'x": invalid input syntax for type uuid: "y',
    ],
)
def test_a_value_in_the_statement_ran_chooses_nothing(value):
    def raised(written: str) -> duckdb.IOException:
        literal = written.replace("'", "''")
        return duckdb.IOException(
            f"IO Error: Failed to execute query \"INSERT INTO t VALUES ('{literal}')\": ERROR:  "
            'duplicate key value violates unique constraint "t_pkey"\nDETAIL:  Key (k)=(1) '
            "already exists.\n"
        )

    assert _told_as(raised(value)) == _told_as(raised("abc"))
    said = str(told(raised(value)))
    assert said == (
        'IO Error: Failed to execute query: duplicate key value violates unique constraint "t_pkey"'
    )


def test_a_sources_own_raise_of_a_value_holding_the_mark_is_not_provisas():
    """A function of the source's RAISEs a row's value: the statement sent writes no mark."""
    message = _marked(_IN_STATES)
    info = {ord(b"C"): b"P0001", ord(b"M"): message.encode(), ord(b"R"): b"exec_stmt_raise"}
    raised = psycopg.errors.lookup("P0001")(message, info=info, encoding="utf-8")
    statement = BoundStatement("SELECT note FROM t", (), None, of_a_role=True)
    err = told(raised, statement)
    assert getattr(err, "sqlstate", None) == "P0001"
    assert "hello" not in str(err)
    fields = {b"C": "P0001", b"M": message, b"R": "exec_stmt_raise"}
    assert postgres_code(fields, statement) == "P0001"
