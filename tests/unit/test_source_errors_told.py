# Copyright (c) 2026 Kenneth Stott
# Canary: e8eabc5d-15e5-4673-b8dd-98d108479e73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``security.source_errors``: what each database's error is told as (REQ-2087, REQ-2152)."""

# Requirements: REQ-2087, REQ-2152

from __future__ import annotations

import traceback
import types

import duckdb
import psycopg
import pyarrow as pa
import pytest
import sqlglot

from provisa.core import pg_error
from provisa.executor.drivers.base import DirectDriver, DirectResultStream
from provisa.executor.errors import FederationError
from provisa.security.source_errors import SourceBatches, postgres_said, source_errors, told
from provisa.transpiler.bind_style import BoundStatement


def _database(name: str, *bases: type, **held: object) -> type[Exception]:
    """An error class as a driver declares it, holding what the driver's holds."""
    return type(name, bases or (Exception,), {"__module__": "some_driver.errors", **held})


_Integrity = _database("IntegrityError")
_Data = _database("DataError")
_Operational = _database("OperationalError")

#: Each database's message of a value, 'hid"d\\'en' and hiddentoo what a row holds.
_SAID = [
    (
        _Integrity(1062, "Duplicate entry 'hidden-hiddentoo' for key 'people.uq_people'"),
        "uq_people",
    ),
    (_Data(1366, "Incorrect integer value: 'hidden' for column 'age' at row 1"), "age"),
    (
        _Data(1366, "Incorrect integer value: 'hidden' for column `d`.`people`.`age` at row 1"),
        "age",
    ),
    (_Operational(1292, "Truncated incorrect DOUBLE value: 'hidden'"), None),
    (_Integrity(3819, "Check constraint 'ck_age' is violated."), "ck_age"),
    (
        _Data("Conversion failed when converting the varchar value 'hidden' to data type int."),
        "int",
    ),
    (
        _Integrity(
            "Violation of UNIQUE KEY constraint 'uq_people'. Cannot insert duplicate key in object"
            " 'dbo.people'. The duplicate key value is (hidden)."
        ),
        "uq_people",
    ),
    (
        _Data(
            "String or binary data would be truncated in table 'db.dbo.people', column 'age'."
            " Truncated value: 'hidden'."
        ),
        "age",
    ),
    (
        _Integrity(
            "ORA-00001: unique constraint (HR.UQ_PEOPLE) violated on table HR.PEOPLE columns (SSN)"
            "\nORA-03301: (ORA-00001 details) row with column values (SSN:'hidden') already exists"
        ),
        "ORA-00001: ",
    ),
    (_database("ProgrammingError")("Numeric value 'hidden' is not recognized"), None),
    (_database("BadRequest")("400 Bad int64 value: hidden"), "int64"),
    (
        _database("DatabaseError")(
            "Code: 6. DB::Exception: Cannot parse string 'hidden' as Int32: syntax error at begin"
            " of string. (CANNOT_PARSE_TEXT)"
        ),
        "Int32",
    ),
    (
        _database("ServerOperationError")(
            "[CAST_INVALID_INPUT] The value 'hidden' of the type \"STRING\" cannot be cast to"
            ' "INT" because it is malformed. SQLSTATE: 22018'
        ),
        "INT",
    ),
    (
        FederationError(
            "USER_ERROR", "INVALID_CAST_ARGUMENT", "Cannot cast 'hidden' to INT", "20261224_1"
        ),
        "INT",
    ),
    (
        _database("ConstraintError")(
            "Node(5) already exists with label `P` and property `ssn` = 'hidden'"
        ),
        None,
    ),
    (
        duckdb.IOException(
            "IO Error: Failed to execute query \"INSERT INTO t VALUES ('hidden')\": ERROR:  null"
            ' value in column "age" of relation "people" violates not-null constraint\n'
            "DETAIL:  Failing row contains (hidden, null)."
        ),
        "age",
    ),
    (
        duckdb.ConversionException(
            "Conversion Error: Could not convert string 'hidden' to INT32\n\nLINE 1: SELECT 'hidden'"
        ),
        "INT32",
    ),
    (duckdb.InvalidInputException("Invalid Input Error: hidden"), "Invalid Input Error: "),
]


@pytest.mark.parametrize(("raised", "names"), _SAID, ids=lambda v: type(v).__name__)
def test_each_databases_error_is_told_without_the_value(raised, names):
    said = told(raised)
    assert "hidden" not in f"{said} {said!r} {said.args}"
    assert "ssn" not in str(said).lower()
    assert isinstance(said, type(raised)) and type(said).__name__ == type(raised).__name__
    if names is not None:
        assert names in str(said)
    if isinstance(raised.args[0] if raised.args else None, int):
        assert said.args[0] == raised.args[0]
    if isinstance(raised, FederationError):
        assert (said.error_name, said.query_id) == ("INVALID_CAST_ARGUMENT", "20261224_1")


@pytest.mark.parametrize(
    "raised",
    [
        duckdb.CatalogException("Catalog Error: Table with name x does not exist!"),
        _Operational(2006, "MySQL server has gone away"),
        psycopg.OperationalError("connection failed: Connection refused"),
        FederationError(
            "USER_ERROR",
            "TYPE_MISMATCH",
            "line 1:8: Cannot cast timestamp(1) with time zone to json",
        ),
        ValueError("Provisa's own refusal of 'a value'"),
        TimeoutError("the request's time is up"),
    ],
)
def test_an_error_no_value_caused_is_told_as_it_is(raised):
    assert told(raised) is raised


def _postgres(sqlstate: str, message: str, **fields: str) -> psycopg.Error:
    codes = {"detail": b"D", "context": b"W", "position": b"P", "routine": b"R", "table": b"t"}
    codes |= {"column": b"c", "constraint": b"n", "domain": b"d"}
    info = {ord(b"C"): sqlstate.encode(), ord(b"M"): message.encode()}
    info |= {ord(codes[k]): v.encode() for k, v in fields.items()}
    kind = psycopg.errors.lookup(sqlstate)
    text = "\n".join(
        [message, *(f"{k.upper()}:  {fields[k]}" for k in ("detail", "context") if k in fields)]
    )
    return kind(text, info=info, encoding="utf-8")


@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (
            _postgres("22P02", 'invalid input syntax for type integer: "hi"d\nd"en"'),
            "invalid input syntax for type integer",
        ),
        (
            _postgres("22003", 'value "hidden" is out of range for type integer'),
            "value is out of range for type integer",
        ),
        (_postgres("22001", "value too long for type character varying(5)"), None),
        (_postgres("22012", "division by zero"), None),
        (
            _postgres("22P02", 'invalid input value for enum mood: "hidden"'),
            "invalid input value for enum mood",
        ),
        (_postgres("22023", "hidden: 42"), "invalid parameter value"),
        (
            _postgres("P0001", "no such person hidden", routine="exec_stmt_raise"),
            "a routine of the source refused the statement (SQLSTATE P0001)",
        ),
        (
            _postgres("42501", "not hidden's", routine="exec_stmt_raise"),
            "a routine of the source refused the statement (SQLSTATE 42501)",
        ),
        (
            _postgres("42P01", 'relation "x" does not exist', context="SQL statement 'hidden'"),
            'relation "x" does not exist',
        ),
        (
            _postgres(
                "23514",
                'value for domain d violates check constraint "k"',
                domain="d",
                constraint="k",
            ),
            None,
        ),
        (
            _postgres("23503", "x", table="orders", constraint="fk", detail="Key (a)=(hidden)"),
            'the statement violates foreign key constraint "fk" on table "orders"',
        ),
    ],
)
def test_postgresqls_error_is_told_in_its_words_without_the_value(raised, said):
    result = told(raised)
    assert str(result) == (said or str(raised))
    assert "hidden" not in repr(result)
    assert pg_error.driver_sqlstate(result) == raised.sqlstate
    assert "hidden" not in str(pg_error.postgres_error(result))
    if result is not raised:
        assert result.diag.message_primary == str(result)
        assert result.pgresult is None


def test_a_literal_postgresql_places_in_the_statement_is_told_back():
    raised = _postgres("22P02", 'invalid input syntax for type integer: "abc"', position="8")
    assert "abc" in str(told(raised))


def test_a_statement_that_reads_no_row_is_told_its_own_value():
    raised = duckdb.ConversionException("Conversion Error: Could not convert string 'x' to INT32")

    def _statement(sql: str) -> BoundStatement:
        return BoundStatement(sql, (), None, lowered=sqlglot.parse_one(sql, read="postgres"))

    assert told(raised, _statement("SELECT 'x'::int")) is raised
    for reads in ("SELECT a::int FROM t", "SELECT f(1)::int"):
        assert "'x'" not in str(told(raised, _statement(reads)))


def test_an_error_a_catalog_macro_raised_keeps_its_code_and_not_the_value():
    raised = duckdb.InvalidInputException(
        "Invalid Input Error: postgresql-error 22P02: invalid input syntax for type money:"
        ' "hidden"<end of postgresql-error>\nTraceback: hidden'
    )
    said = pg_error.from_engine(told(raised))
    assert said is not None
    assert (said.sqlstate, str(said)) == ("22P02", "invalid input syntax for type money")


def test_the_databases_own_error_is_not_kept_beside_the_one_told():
    with pytest.raises(duckdb.ConversionException) as raised:
        with source_errors():
            try:
                raise KeyError("hidden")
            except KeyError as cause:
                raise duckdb.ConversionException("Conversion Error: 'hidden'") from cause
    assert "hidden" not in "".join(traceback.format_exception(raised.value))


def test_an_error_of_provisas_own_keeps_no_databases_error_as_its_cause():
    with pytest.raises(RuntimeError) as raised:
        with source_errors():
            try:
                raise _Integrity(1062, "Duplicate entry 'hidden' for key 'uq'")
            except Exception as failure:
                raise RuntimeError("the load failed") from failure
    assert "hidden" not in "".join(traceback.format_exception(raised.value))
    assert isinstance(raised.value.__cause__, _Integrity)


def test_an_error_already_told_is_not_told_again():
    first = told(_Integrity(1062, "Duplicate entry 'hidden' for key 'uq'"))
    own = RuntimeError("the load failed")
    own.__cause__ = first
    assert told(first) is first
    assert told(own) is own and own.__cause__ is first


def test_an_error_that_is_its_own_cause_is_told_once():
    own = RuntimeError("Provisa's own")
    led = _Integrity(1062, "Duplicate entry 'hidden' for key 'uq'")
    own.__cause__, led.__cause__ = led, own
    assert told(own) is own
    assert "hidden" not in str(own.__cause__)


def test_a_value_of_any_size_is_read_past():
    raised = duckdb.ConversionException(
        f"Conversion Error: Could not convert string '{'cast hidden ' * 100_000}' to INT32"
    )
    assert str(told(raised)) == "Conversion Error: a value could not be converted to INT32"


def test_the_wires_domain_is_named_as_postgresql_names_it():
    message = 'value for domain shop.mood violates check constraint "mood_check"'
    fields = {b"C": "23514", b"M": message, b"s": "shop", b"d": "mood", b"n": "mood_check"}
    assert postgres_said(fields) == message


def test_a_streams_batches_are_told_and_end_as_they_do():
    def _batches():
        yield 1
        raise duckdb.ConversionException("Conversion Error: 'hidden'")

    read = SourceBatches(_batches(), None)
    assert next(read) == 1
    with pytest.raises(duckdb.ConversionException) as raised:
        next(read)
    assert "hidden" not in "".join(traceback.format_exception(raised.value))
    assert list(SourceBatches(iter([1, 2]), None)) == [1, 2]


def test_the_wires_error_is_told_as_the_drivers_is():
    fields = {b"C": "22P02", b"M": 'invalid input syntax for type integer: "hidden"'}
    assert postgres_said(fields) == "invalid input syntax for type integer"


async def test_a_new_driver_is_told_for_by_being_one():
    """Every driver's own methods are wrapped where the class is made, not one by one."""

    class _Stream(DirectResultStream):
        async def fetch(self, size):
            raise _Data("hidden")

        async def close(self): ...

    class _Driver(DirectDriver):
        is_connected = True

        async def connect(self, *args, **kwargs): ...

        async def close(self): ...

        async def execute(self, statement):
            raise _Data("hidden")

        async def open_stream(self, statement):
            return _Stream()

    statement = BoundStatement("SELECT a FROM t", (), None)
    driver = _Driver()
    with pytest.raises(_Data) as executed:
        await driver.execute(statement)
    with pytest.raises(_Data) as ddl:
        await driver.execute_ddl(statement)
    stream = await driver.open_stream(statement)
    with pytest.raises(_Data) as fetched:
        await stream.fetch(1)
    for raised in (executed, ddl, fetched):
        assert "hidden" not in str(raised.value)


def _fails(*_: object):
    raise duckdb.ConversionException("Conversion Error: Could not convert string 'hidden' to INT32")


def _fails_as_read(*_: object):
    yield [(1,)]
    _fails()


async def _awaited_failure(*_: object):
    _fails()


def _read(stream) -> None:
    for _ in stream.batches():
        pass


@pytest.mark.parametrize(
    ("terminal", "lazy"),
    [
        *((t, False) for t in ("sync", "async", "stream", "read", "arrow", "describe")),
        *((t, True) for t in ("sync", "stream", "read", "arrow")),
    ],
)
async def test_an_engines_error_is_told_on_every_terminal(monkeypatch, otel_spans, terminal, lazy):
    """REQ-2087: what an engine raises, as a statement starts or as its rows are read, is told
    before the stage that ran it keeps it in its span."""
    from sqlglot import exp

    from provisa.executor.result import StreamingQueryResult
    from provisa.federation.engine import build_duckdb_engine
    from provisa.federation.execution_auth import system_auth
    from provisa.federation.runtime import EngineRuntime

    def _streams(*_: object) -> StreamingQueryResult:
        return StreamingQueryResult(_fails_as_read(), ["n"])

    runtime = types.SimpleNamespace(
        run=_awaited_failure,
        describe_sync=_fails,
        run_sync=_streams if lazy else _fails,
    )
    engine = EngineRuntime(build_duckdb_engine(), types.SimpleNamespace(source_catalogs={}))

    async def _attached(state, statement):
        return runtime

    monkeypatch.setattr(engine._backend, "_reading", lambda state, statement: runtime)
    monkeypatch.setattr(engine._backend, "_attached_runtime", _attached)
    monkeypatch.setattr(engine._backend, "_runtime_call", lambda statement: ())
    statement = engine.bound(exp.select(exp.column("n")).from_("t"), [])
    auth = system_auth("test", statement.text)
    otel_spans.clear()
    with pytest.raises(duckdb.ConversionException) as raised:
        if terminal == "sync":
            _read(engine.execute_engine_sync(statement, authorization=auth))
        elif terminal == "async":
            await engine.execute_engine(statement, authorization=auth)
        elif terminal == "stream":
            list(engine.execute_engine_stream(statement, authorization=auth)[1])
        elif terminal == "read":
            _read(engine.execute_engine_read(statement, kept=False, authorization=auth))
        elif terminal == "arrow":
            engine.execute_engine_arrow(statement, authorization=auth)
        else:
            engine.describe_engine_sync(statement)
    assert "hidden" not in "".join(traceback.format_exception(raised.value))
    assert "hidden" not in "".join(span.to_json() for span in otel_spans.get_finished_spans())


_TRINO_SAID = "Cannot cast 'hidden' to INT"


class _Cursor:
    """A Flight cursor whose statement fails as it runs, or as its rows are read."""

    def __init__(self, as_read: bool) -> None:
        self.as_read = as_read

    def adbc_cancel(self) -> None: ...

    def close(self) -> None: ...

    def execute(self, sql: str) -> None:
        if not self.as_read:
            self.fail()

    def fail(self) -> None:
        raise FederationError("USER_ERROR", "INVALID_CAST_ARGUMENT", _TRINO_SAID, "20261224_1")

    def fetch_arrow_table(self) -> None:
        self.fail()

    def fetch_record_batch(self) -> pa.RecordBatchReader:
        def _batches():
            yield pa.record_batch({"n": [1]})
            self.fail()

        return pa.RecordBatchReader.from_batches(pa.schema({"n": pa.int64()}), _batches())


@pytest.mark.parametrize("as_read", [False, True])
@pytest.mark.parametrize("terminal", ["table", "sync", "arrow", "stream"])
def test_trinos_error_is_told_on_every_transport(monkeypatch, otel_spans, terminal, as_read):
    from provisa.executor import trino_flight

    monkeypatch.setattr(trino_flight, "_open_cursor", lambda conn, ctx, sql: _Cursor(as_read))
    statement = BoundStatement("SELECT a FROM t", (), None)
    otel_spans.clear()
    with pytest.raises(Exception) as raised:
        if terminal == "table":
            trino_flight.execute_trino_flight(None, statement)
        elif terminal == "sync":
            _read(trino_flight.execute_trino_flight_sync(None, statement))
        elif terminal == "arrow":
            trino_flight.execute_trino_flight_arrow(None, statement)
        else:
            list(trino_flight.execute_trino_flight_stream(None, statement)[1])
    assert "hidden" not in "".join(traceback.format_exception(raised.value))
    assert "hidden" not in "".join(span.to_json() for span in otel_spans.get_finished_spans())
