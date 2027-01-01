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


def _duckdb_raised(sql: str) -> Callable[[str], Exception]:
    """DuckDB's own error of ``sql`` run over a value, as DuckDB raises it."""

    def raised(value: str) -> Exception:
        with pytest.raises(duckdb.Error) as caught:
            duckdb.connect().execute(sql, [value]).fetchall()
        return caught.value

    return raised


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
    # DuckDB's own raise of words it wrote around a value: the value is not at the start.
    "duckdb regexp_matches": _duckdb_raised("SELECT regexp_matches('a', ? || '(')"),
    # The engine's own raise of a value, the whole message (the statement sent: _SENT).
    "duckdb error": _duckdb_raised("SELECT error(?)"),
    "trino fail": lambda v: FederationError("USER_ERROR", "GENERIC_USER_ERROR", v, "q"),
    "clickhouse throwIf": lambda v: ChdbRefused(
        f"Code: 395. DB::Exception: {v}: while executing 'FUNCTION throwIf(1_UInt8 :: 2, "
        "__table1.v :: 1) -> throwIf(1_UInt8, __table1.v) UInt8 : 3'."
        " (FUNCTION_THROW_IF_VALUE_IS_NON_ZERO)"
    ),
    "clickhouse 153": lambda v: ChdbRefused(
        f"Code: 153. DB::Exception: Division by zero: while executing 'FUNCTION intDiv('{v}')'."
        " (ILLEGAL_DIVISION)"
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


#: The statement sent, where the error is its engine's own raise of a value it read.
_SENT = {
    "duckdb error": "SELECT error(note) FROM t",
    "trino fail": "SELECT fail(note) FROM t",
    "clickhouse throwIf": "SELECT throwIf(1, note) FROM t",
}


def _told_as(raised: Exception, statement: BoundStatement | None = None) -> tuple[Any, ...]:
    err = told(raised, statement)
    codes = tuple(getattr(err, name, None) for name in ("code", "errno", "error_name"))
    return getattr(err, "sqlstate", None), str(err), err.args, codes


@pytest.mark.parametrize("engine", sorted(_RAISED))
def test_every_value_is_told_alike(engine):
    sent = _SENT.get(engine)
    statement = None if sent is None else BoundStatement(sent, (), None)
    said = {_told_as(_RAISED[engine](value), statement) for value in _VALUES}
    assert len(said) == 1, said
    ((_, text, args, _),) = said
    assert _SECRET not in f"{text}{args}" and "hello" not in text


@pytest.mark.parametrize("engine", sorted(_RAISED))
def test_every_value_is_told_alike_to_a_role(engine):
    statement = BoundStatement(_SENT.get(engine, "SELECT note FROM t"), (), None, of_a_role=True)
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


#: Each engine's own raise of a message, and the function it is raised with.
_ITS_RAISE = [
    (lambda m: duckdb.InvalidInputException(f"Invalid Input Error: {m}"), "error"),
    (lambda m: OSError(f"Invalid Input Error: {m}"), "error"),
    (
        lambda m: duckdb.InvalidInputException(
            f"Invalid Input Error: Python exception occurred while executing the UDF: ValueError: {m}"
        ),
        "error",
    ),
    (lambda m: FederationError("USER_ERROR", "GENERIC_USER_ERROR", m, "q"), "fail"),
    (
        lambda m: ChdbRefused(f"Code: 395. DB::Exception: {m}: while executing 'FUNCTION throwIf'"),
        "throwIf",
    ),
]


def _statements(raises_with: str) -> list[BoundStatement | None]:
    """A statement of Provisa's own, not known; one that writes the mark in its engine's raise; on
    DuckDB, one that calls a macro or a function of Provisa's, whose body writes it (every form of
    Provisa's on Trino and ClickHouse writes it in the statement)."""
    message = f"'{MARK} {_IN_STATES}: ' || note || '{END}'"
    written = f"SELECT {raises_with}({message}) FROM t"
    if raises_with == "throwIf":
        written = f"SELECT throwIf(1, '{MARK} {_IN_STATES}: hello{END}') FROM t"
    statements: list[BoundStatement | None] = [None, BoundStatement(written, (), None)]
    if raises_with == "error":
        statements.append(
            BoundStatement("SELECT pg_read_file(note) FROM t", (), None, of_a_role=True)
        )
    return statements


@pytest.mark.parametrize(("raised", "raises_with"), _ITS_RAISE)
def test_the_mark_its_engines_raise_writes_is_honoured(raised, raises_with):
    for statement in _statements(raises_with):
        err = told(raised(_marked(_IN_STATES)), statement)
        assert getattr(err, "sqlstate", None) == _IN_STATES, statement


@pytest.mark.parametrize(("raised", "raises_with"), _ITS_RAISE)
def test_a_mark_after_other_words_of_its_engines_raise_is_not_honoured(raised, raises_with):
    """DuckDB's regexp_matches repeats the pattern a row's value wrote after its own words."""
    for statement in _statements(raises_with):
        err = told(raised(f"missing ): {_marked(_IN_STATES)}("), statement)
        assert getattr(err, "sqlstate", None) != _IN_STATES, statement
        assert "hello" not in str(err)


@pytest.mark.parametrize(
    "sent",
    [
        "SELECT error(note) FROM t",
        'SELECT "error" (note) FROM t',
        "SELECT ERROR(note), error('{mark} 22012: x') FROM t",
        "SELECT main.error(note) FROM t",
    ],
)
def test_a_statement_that_raises_a_value_is_not_honoured(sent):
    """DuckDB's error() of a value: the message is the value, mark and all."""
    statement = BoundStatement(sent.format(mark=MARK), (), None, of_a_role=True)
    plain = _told_as(_RAISED["duckdb error"]("abc"), statement)
    assert _told_as(_RAISED["duckdb error"](_marked(_IN_STATES)), statement) == plain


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


# -- a function of the source RAISEs a value, through a database DuckDB attaches ------------------


def _raised_through_attach(value: str) -> duckdb.IOException:
    """DuckDB's error of a PostgreSQL function's ``RAISE EXCEPTION '%', value``: no SQLSTATE."""
    return duckdb.IOException(
        f'IO Error: Failed to execute query "SELECT f(note) FROM t": ERROR:  {value}\n'
        "CONTEXT:  PL/pgSQL function f(text) line 1 at RAISE\n"
    )


@pytest.mark.parametrize(
    "value",
    [
        "division by zero zz",
        "zz division by zero",
        "more than one row returned by a subquery used as an expression!",
        "numeric field overflow, or not",
        'duplicate key value violates unique constraint "k" zz',
        f'duplicate key value violates unique constraint "{_SECRET}" zz',
        'null value in column "c" violates not-null constraint zz',
        'new row for relation "t" violates check constraint "c" zz',
        'insert or update on table "t" violates foreign key constraint "c" zz',
        "permission denied",
        "permission denied zz",
        'invalid input syntax for type integer: "x" zz',
        'value "x" is out of range for type integer zz',
        'invalid input syntax for type integer: "x"\nzz',
        "permission denied for john smith",
        "permission denied for table t zz",
        "write-write conflict zz",
        "terminating connection due to administrator command zz",
    ],
)
def test_a_sources_raise_through_an_attached_database_is_read_whole(value):
    said = _told_as(_raised_through_attach(value))
    assert said == _told_as(_raised_through_attach("abc")), said
    assert str(told(_raised_through_attach(value))) == (
        "IO Error: Failed to execute query: the source refused the statement"
    )


@pytest.mark.parametrize(
    ("sentence", "told_as"),
    [
        ("division by zero", "division by zero"),
        (
            "more than one row returned by a subquery used as an expression",
            "more than one row returned by a subquery used as an expression",
        ),
        ("integer out of range", "value out of range"),
        ('duplicate key value violates unique constraint "k"', None),
        ('null value in column "c" of relation "t" violates not-null constraint', None),
        ("permission denied for table t", "permission denied"),
        ('invalid input syntax for type integer: "x"', "a value could not be converted"),
    ],
)
def test_an_attached_databases_whole_sentence_is_told(sentence, told_as):
    said = str(told(_raised_through_attach(sentence)))
    assert said == f"IO Error: Failed to execute query: {told_as or sentence}"


def test_a_postgresql_functions_raise_through_attach_as_it_raises(embedded_postgres):
    """A view of PostgreSQL's whose function RAISEs a row's value: DuckDB repeats it whole."""
    from tests.embedded_pg import own_database

    values = ("abc", "division by zero zz", 'duplicate key value violates unique constraint "k" z')
    said, texts = set(), []
    with own_database(embedded_postgres, "raise_through_attach") as name:
        dsn = embedded_postgres.dsn(name)
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("CREATE TABLE t (note text)")
            conn.execute(
                "CREATE FUNCTION f(v text) RETURNS int LANGUAGE plpgsql AS "
                "$$ BEGIN RAISE EXCEPTION '%', v; END $$"
            )
            conn.execute("CREATE VIEW v AS SELECT f(note) AS n FROM t")
        duck = duckdb.connect()
        try:
            duck.execute(f"ATTACH '{dsn}' AS p (TYPE POSTGRES, READ_ONLY)")
            for value in values:
                with psycopg.connect(dsn, autocommit=True) as conn:
                    conn.execute("DELETE FROM t")
                    conn.execute("INSERT INTO t VALUES (%s)", (value,))
                duck.execute("CALL postgres_clear_cache()")
                with pytest.raises(duckdb.Error) as raised:
                    duck.execute("SELECT n FROM p.public.v").fetchall()
                texts.append(str(raised.value))
                said.add(_told_as(raised.value))
        finally:
            duck.close()
    assert all(value in text for value, text in zip(values, texts)), texts
    assert len(said) == 1, (said, texts)


# -- ClickHouse, by its code ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "told_as"),
    [
        (
            "Code: 153. DB::Exception: Division by zero: In scope SELECT intDiv(1, 0)."
            " (ILLEGAL_DIVISION)",
            "division by zero",
        ),
        (
            "Code: 125. DB::Exception: Scalar subquery returned more than one row."
            " (INCORRECT_RESULT_OF_SCALAR_SUBQUERY)",
            "more than one row returned by a subquery used as an expression",
        ),
        (
            "Code: 407. DB::Exception: Decimal math overflow: In scope SELECT toDecimal32(1, 2) *"
            " toDecimal32(99999999, 0). (DECIMAL_OVERFLOW)",
            "value out of range",
        ),
        (
            "Code: 321. DB::Exception: Value 300 is out of range of UInt8."
            " (VALUE_IS_OUT_OF_RANGE_OF_DATA_TYPE)",
            "value out of range",
        ),
        (
            "Code: 70. DB::Exception: Value in column UInt16 cannot be safely converted into type"
            " UInt8: In scope SELECT accurateCast(300, 'UInt8'). (CANNOT_CONVERT_TYPE)",
            "a value could not be converted",
        ),
    ],
)
def test_clickhouses_kind_is_read_from_its_code(message, told_as):
    assert str(told(ChdbRefused(message))) == told_as


def test_clickhouses_words_of_another_code_choose_no_kind():
    raised = ChdbRefused("Code: 36. DB::Exception: division by zero. (BAD_ARGUMENTS)")
    assert str(told(raised)) == str(told(ChdbRefused("Code: 36. DB::Exception: x.")))


@pytest.mark.parametrize(
    "sent",
    [
        "SELECT throwIf(1, note) FROM t",
        "SELECT throwIf(1, (SELECT note FROM t LIMIT 1))",
        "SELECT throwIf(f(x, ')'), note) FROM t",
        "SELECT throwIf(x = 1, '{mark} 22012: x'), throwIf(1, note) FROM t",
    ],
)
def test_a_statement_that_raises_a_value_by_throwif_is_not_honoured(sent):
    """ClickHouse's throwIf takes a column's value, or a subquery's, as its message."""
    statement = BoundStatement(sent.format(mark=MARK), (), None, of_a_role=True)
    raised = _RAISED["clickhouse throwIf"]
    assert _told_as(raised(_marked(_IN_STATES)), statement) == _told_as(raised("abc"), statement)


@pytest.mark.parametrize(
    "sent",
    [
        "SELECT throwIf(x = 1, '{mark} {state}: hello{end}') FROM t",
        "SELECT throwIf(x = 1, 'a constant'), throwIf(x = 2, '{mark} {state}: hello{end}') FROM t",
    ],
)
def test_a_statement_that_raises_constants_by_throwif_is_honoured(sent):
    sql = sent.format(mark=MARK, state=_IN_STATES, end=END)
    err = told(_RAISED["clickhouse throwIf"](_marked(_IN_STATES)), BoundStatement(sql, (), None))
    assert getattr(err, "sqlstate", None) == _IN_STATES


# -- DuckDB's own commit, which repeats a key ----------------------------------------------------


@pytest.mark.parametrize("key", ["1", "abc", 'x" zz', "x\nDETAIL: ", "marked"])
def test_duckdbs_duplicate_key_at_commit_is_a_unique_violation(key):
    """As DuckDB 1.x raises it when two transactions insert the same key and both commit."""
    if key == "marked":  # the mark differs between processes: no test id holds it
        key = _marked(_IN_STATES)
    raised = duckdb.TransactionException(
        "TransactionContext Error: Failed to commit: PRIMARY KEY or UNIQUE constraint violation: "
        f'duplicate key "{key}"'
    )
    assert str(told(raised)) == (
        "TransactionContext Error: Failed to commit: duplicate key value violates a unique constraint"
    )


# -- a role's statement, not passed or not writing the mark ---------------------------------------

#: Each engine's own raise of a value, as a role's statement can call it.
_RAISES_A_VALUE = ["duckdb error", "trino fail", "clickhouse throwIf"]


def _told_to_a_role(raised: Exception, statement: BoundStatement | None) -> tuple[Any, ...]:
    err = told(raised, statement, of_a_role=True)
    return getattr(err, "sqlstate", None), str(err)


@pytest.mark.parametrize("engine", _RAISES_A_VALUE)
def test_a_marked_value_of_a_role_with_no_statement_is_told_by_its_condition(engine):
    """A role's query run with no statement passed: a value's mark chooses nothing."""
    raised = _RAISED[engine]
    marked = _told_to_a_role(raised(_marked(_IN_STATES)), None)
    assert marked == _told_to_a_role(raised("abc"), None)
    assert marked[0] != _IN_STATES and "hello" not in marked[1]


@pytest.mark.parametrize("engine", ["trino fail", "clickhouse throwIf"])
def test_a_marked_value_a_sources_view_raises_is_told_by_its_condition(engine):
    """Trino and ClickHouse: every form of Provisa's writes its mark in the statement, so a raise
    of a statement that writes none (a source's view's) is not Provisa's."""
    statement = BoundStatement("SELECT e FROM vw", (), None, of_a_role=True)
    raised = _RAISED[engine]
    assert _told_as(raised(_marked(_IN_STATES)), statement) == _told_as(raised("abc"), statement)


@pytest.mark.parametrize("engine", ["trino fail", "clickhouse throwIf"])
def test_a_mark_with_another_sqlstate_than_the_statement_writes_is_not_honoured(engine):
    other = sorted(STATES)[1]
    written = f"SELECT f('{MARK} {other}: hello{END}') FROM t"
    statement = BoundStatement(written, (), None, of_a_role=True)
    raised = _RAISED[engine]
    assert _told_as(raised(_marked(_IN_STATES)), statement) == _told_as(raised("abc"), statement)


class _RaisingBackend:
    """Stands in for DuckDB's backend: writes the statement as DuckDB's does, and raises
    ``raised`` running it."""

    def __init__(self, real: Any, raised: Exception) -> None:
        self._real, self._raised = real, raised

    def bound_physical(self, physical, values, *, wrap=None):
        return self._real.bound_physical(physical, values, wrap=wrap)

    def ctas_redirect(self, state, physical, output_format, values):
        del state, physical, output_format, values
        raise self._raised


def _ctas_told(sql: str, raised: Exception) -> Exception:
    import types

    from provisa.api.org_runtime import OrgRuntime, SourcesRead
    from provisa.federation.engine import build_duckdb_engine
    from provisa.federation.execution_auth import GovernedPlanAuth
    from provisa.federation.runtime import EngineRuntime
    from provisa.pgwire._pipeline import _mint_stamp

    runtime = OrgRuntime(org_id="default")
    runtime.source_versions_now = {"crm": 3}
    auth = GovernedPlanAuth(
        _mint_stamp(), sources_read=SourcesRead(runtime, 5), sources=frozenset({"crm"})
    )
    engine = EngineRuntime(build_duckdb_engine(), types.SimpleNamespace())
    engine._backend = _RaisingBackend(engine._backend, raised)  # noqa: SLF001
    with pytest.raises(Exception) as caught:
        engine.ctas_redirect(
            sqlglot.parse_one(sql, read="duckdb"), "parquet", (), authorization=auth
        )
    return caught.value


def test_a_marked_value_a_roles_redirected_query_raises_is_told_by_its_condition():
    raised = _RAISED["duckdb error"]
    sql = "SELECT error(note) FROM t"
    marked = _ctas_told(sql, raised(_marked(_IN_STATES)))
    plain = _ctas_told(sql, raised("abc"))
    assert (getattr(marked, "sqlstate", None), str(marked)) == (
        getattr(plain, "sqlstate", None),
        str(plain),
    )


def test_the_mark_a_roles_redirected_query_writes_is_honoured():
    """ctas_redirect tells an error by the statement it ran: a form's mark in it is Provisa's."""
    sql = f"SELECT error('{MARK} {_IN_STATES}: ' || note || '{END}') FROM t"
    err = _ctas_told(sql, _RAISED["duckdb error"](_marked(_IN_STATES)))
    assert getattr(err, "sqlstate", None) == _IN_STATES


def test_a_redirected_query_reading_no_table_tells_the_stores_error_as_before():
    """The error of a redirect can be its results store's, not the statement's: a statement that
    reads no table does not have it told as its own words."""
    raised = duckdb.IOException(
        "IO Error: Unable to connect to URL s3://zqsecret-bucket/results/q.parquet: 403 Forbidden"
    )
    said = _ctas_told("SELECT 1", raised)
    alone = told(raised, None, of_a_role=True)
    assert (getattr(said, "sqlstate", None), str(said)) == (
        getattr(alone, "sqlstate", None),
        str(alone),
    )
