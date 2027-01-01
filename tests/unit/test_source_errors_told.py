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

import dataclasses
import http.server
import io
import logging
import sqlite3
import threading
import traceback
import types
from types import SimpleNamespace

import duckdb
import httpx
import psycopg
import psycopg_pool
import pyarrow as pa
import pytest
import sqlalchemy.exc
import sqlglot
from adbc_driver_manager import AdbcStatusCode

from provisa._encoders import json as encoders
from provisa.core import pg_error
from provisa.core.cypher_refusal import (
    LIST_COMPARE_TOO_DEEP,
    RANGE_STEP_ZERO,
    arithmetic_refusal,
    conversion_refusal,
)
from provisa.observability.redaction_otel import RedactingFilter
from provisa.core.json_refusal import NON_FINITE, non_finite_refusal
from provisa.executor.drivers.base import DirectDriver, DirectResultStream
from provisa.executor.drivers.duckdb_arrow import answered_batches
from provisa.executor.drivers.postgresql import failed_statement
from provisa.executor.errors import FederationError
from provisa.federation.exact_numeric import WideTable, _kept
from provisa.security.source_errors import (
    _words_of,
    SourceBatches,
    postgres_code,
    postgres_said,
    source_errors,
    spark_said,
    told,
)
from provisa.transpiler.bind_style import DOLLAR, FORMAT, NAMED, BoundStatement
from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.transpile import duckdb_lowered, lowered_statement, transpile_to_duckdb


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
        "a value could not be converted",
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
        # Oracle's number is read of Oracle's driver's errors alone.
        type("IntegrityError", (Exception,), {"__module__": "oracledb.exceptions"})(
            "ORA-00001: unique constraint (HR.UQ_PEOPLE) violated on table HR.PEOPLE columns (SSN)"
            "\nORA-03301: (ORA-00001 details) row with column values (SSN:'hidden') already exists"
        ),
        "ORA-00001: ",
    ),
    (_database("ProgrammingError")("Numeric value 'hidden' is not recognized"), None),
    (_database("BadRequest")("400 Bad int64 value: hidden"), "a value could not be converted"),
    (
        _database("DatabaseError")(
            "Code: 6. DB::Exception: Cannot parse string 'hidden' as Int32: syntax error at begin"
            " of string. (CANNOT_PARSE_TEXT)"
        ),
        "a value could not be converted",
    ),
    (
        _database("ServerOperationError")(
            "[CAST_INVALID_INPUT] The value 'hidden' of the type \"STRING\" cannot be cast to"
            ' "INT" because it is malformed. SQLSTATE: 22018'
        ),
        "a value could not be converted",
    ),
    (
        FederationError(
            "USER_ERROR", "INVALID_CAST_ARGUMENT", "Cannot cast 'hidden' to INT", "20261224_1"
        ),
        "a value could not be converted",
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
        "a value could not be converted",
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
        FederationError(
            "USER_ERROR",
            "TYPE_MISMATCH",
            "line 1:8: Cannot cast timestamp(1) with time zone to json",
        ),
        ValueError("Provisa's own refusal of 'a value'"),
        encoders.EncodeError("a nested row holds what is no number where its statement read one"),
        TimeoutError("the request's time is up"),
    ],
)
def test_an_error_no_value_caused_is_told_as_it_is(raised):
    assert told(raised) is raised


def _role(sql: str) -> BoundStatement:
    """A role's statement whose served names are not at hand."""
    return BoundStatement(sql, (), None, of_a_role=True)


def _postgres(sqlstate: str, message: str, **fields: str) -> psycopg.Error:
    codes = {"detail": b"D", "context": b"W", "position": b"P", "routine": b"R", "table": b"t"}
    codes |= {"internal": b"p", "query": b"q", "file": b"F"}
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
            "a value could not be converted",
        ),
        (
            _postgres("22003", 'value "hidden" is out of range for type integer'),
            "value out of range",
        ),
        (
            _postgres("22001", "value too long for type character varying(5)"),
            "value too long for type character varying",
        ),
        (_postgres("22012", "division by zero"), None),
        (
            _postgres("22P02", 'invalid input value for enum mood: "hidden"'),
            "a value could not be converted",
        ),
        (
            _postgres("22023", "no such person hidden"),
            "invalid parameter value (SQLSTATE 22023)",
        ),
        (_postgres("22003", "integer out of range"), "value out of range"),
        (_postgres("22023", "hidden: 42"), "invalid parameter value (SQLSTATE 22023)"),
        (
            _postgres("P0001", "no such person hidden", routine="exec_stmt_raise"),
            "a routine of the source refused the statement (SQLSTATE P0001)",
        ),
        (
            _postgres("42501", "not hidden's", routine="exec_stmt_raise"),
            "a routine of the source refused the statement (SQLSTATE 42501)",
        ),
        (
            _postgres(
                "42P01", 'relation "hidden" does not exist', context="SQL statement 'hidden'"
            ),
            "undefined table (SQLSTATE 42P01)",
        ),
        (
            _postgres("42P01", 'relation "hidden" does not exist'),
            "undefined table (SQLSTATE 42P01)",
        ),
        (
            _postgres(
                "42703", 'column "hidden" does not exist', internal="8", query="SELECT hidden"
            ),
            "undefined column (SQLSTATE 42703)",
        ),
        (
            _postgres(
                "42601", 'syntax error at or near "hidden"', position="3", context="type name"
            ),
            "syntax error (SQLSTATE 42601)",
        ),
        (
            _postgres("42601", 'syntax error in tsquery: "hidden x"'),
            "syntax error (SQLSTATE 42601)",
        ),
        (_postgres("XX000", 'parse error near "hidden"'), "internal error (SQLSTATE XX000)"),
        (
            _postgres("08003", 'connection "hidden" not available'),
            "connection does not exist (SQLSTATE 08003)",
        ),
        (_postgres("42P01", 'relation "x" does not exist', position="15"), None),
        (_postgres("57014", "canceling statement due to statement timeout"), None),
        (_postgres("40P01", "deadlock detected", detail="hidden"), "deadlock detected"),
        (
            _postgres(
                "428C9",
                'cannot insert a non-DEFAULT value into column "id"',
                file="rewriteHandler.c",
            ),
            None,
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


@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (
            duckdb.NotImplementedException(
                "Not implemented Error: Unknown TimeZone 'hidden'!\n\nCandidate time zones: \"UTC\""
            ),
            "Not implemented Error: the source refused the statement",
        ),
        (
            duckdb.TransactionException(
                'TransactionContext Error: Failed to commit: write-write conflict on key: "hidden"'
            ),
            "TransactionContext Error: Failed to commit: write-write conflict",
        ),
        # A PostgreSQL that DuckDB reads in place.
        (
            duckdb.IOException(
                "IO Error: Failed to fetch header for COPY: ERROR:  invalid input syntax for type"
                ' integer: "hidden"\n'
            ),
            "IO Error: Failed to fetch header for COPY: a value could not be converted",
        ),
        *(
            (
                duckdb.IOException(f"IO Error: Failed to fetch header for COPY: ERROR:  {why}\n"),
                "IO Error: Failed to fetch header for COPY: the source refused the statement",
            )
            for why in (
                'syntax error in tsquery: "hidden x"',
                'relation "hidden" does not exist',
            )
        ),
        (
            duckdb.IOException(
                "IO Error: Failed to fetch header for COPY: FATAL:  terminating connection due to"
                " administrator command\n"
            ),
            "IO Error: Failed to fetch header for COPY: terminating connection due to"
            " administrator command",
        ),
        (
            duckdb.Error(
                'Failed to prepare COPY "COPY (SELECT "id" FROM "public"."gone" WHERE a = \'hidden\')'
                ' TO STDOUT (FORMAT "binary");": ERROR:  relation "public.gone" does not exist\n'
                'LINE 1: COPY (SELECT "id" FROM "public"."gone" ) TO STDOUT (FORMAT "...\n    ^\n'
            ),
            'Failed to prepare COPY: relation "public.gone" does not exist',
        ),
        (
            duckdb.Error(
                'Failed to prepare COPY "COPY (SELECT "id" FROM "t" WHERE r = \'hidden\')'
                ' TO STDOUT": ERROR:  relation "hidden" does not exist\n'
            ),
            "Failed to prepare COPY: the source refused the statement",
        ),
        # What DuckDB's configuration keeps a statement from: the path it was given is not told.
        (
            duckdb.PermissionException(
                'Permission Error: Cannot access file "/hidden.csv" - file system operations are'
                " disabled by configuration\n\nLINE 1: SELECT * FROM read_csv('/hidden.csv')"
            ),
            "Permission Error: file system operations are disabled by configuration",
        ),
        (
            duckdb.PermissionException(
                "Permission Error: Loading external extensions is disabled through configuration"
            ),
            "Permission Error: Loading external extensions is disabled through configuration",
        ),
        (
            duckdb.PermissionException("Permission Error: hidden"),
            "Permission Error: the source refused the statement",
        ),
        (_Operational(1105, "XPATH syntax error: '~hidden'"), None),
        (_database("InternalError")("Cannot load time zone hidden"), None),
    ],
)
def test_an_error_no_rule_reads_is_told_by_its_condition(raised, said):
    result = told(raised)
    assert "hidden" not in f"{result} {result!r} {result.args}"
    assert type(result).__name__ == type(raised).__name__
    if said is not None:
        assert str(result) == said


def _of(module: str, name: str, *bases: type) -> type[Exception]:
    return type(name, bases or (Exception,), {"__module__": module})


_BLOCK = (
    "Out of Memory Error: could not allocate block of size 331.8 MiB (1.0 MiB/128.0 MiB used)"
    "\n\nPossible solutions:\n* Reducing the number of threads (SET threads=X)"
)
_OFFLOAD = (
    "Out of Memory Error: failed to offload data block of size 331.8 KiB (896.0 KiB/976.5 KiB used)."
    "\nThis limit was set by the 'max_temp_directory_size' setting."
)


@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (duckdb.OutOfMemoryException(_BLOCK), "Out of Memory Error: out of memory"),
        (duckdb.OutOfMemoryException(_OFFLOAD), "Out of Memory Error: out of memory"),
        *(
            (
                FederationError("INSUFFICIENT_RESOURCES", name, message, "20261225_1"),
                name.replace("_", " ").lower(),
            )
            for name, message in (
                (
                    "EXCEEDED_LOCAL_MEMORY_LIMIT",
                    "Query exceeded per-node memory limit of 1GB [Allocated: 331.8MB, Delta: 5MB]",
                ),
                (
                    "EXCEEDED_GLOBAL_MEMORY_LIMIT",
                    "Query exceeded distributed user memory limit of 331.8MB",
                ),
                ("CLUSTER_OUT_OF_MEMORY", "Query killed because the cluster is out of memory 331"),
                ("EXCEEDED_SCAN_LIMIT", "Exceeded scan limit of 331.8MB"),
            )
        ),
        (
            _postgres("53200", "out of memory", detail="Failed on request of size 331 in memory"),
            "out of memory (SQLSTATE 53200)",
        ),
        (
            _postgres("53200", "out of memory (331)", position="8"),
            "out of memory (SQLSTATE 53200)",
        ),
        *(
            (
                _of(module, "DatabaseError")(
                    f"{opening}DB::Exception: Memory limit (for query) exceeded: would use"
                    " 331.8 MiB, maximum: 19.07 MiB. (MEMORY_LIMIT_EXCEEDED)"
                ),
                "out of memory",
            )
            for module, opening in (
                ("clickhouse_driver.errors", "Code: 241.\n"),
                (
                    "clickhouse_connect.driver.exceptions",
                    "Received ClickHouse exception, code: 241, server response: Code: 241. ",
                ),
            )
        ),
        (
            _database("ProgrammingError", sqlstate="53200")(
                "300005: Function evaluation ran out of memory: 331 bytes"
            ),
            "out of memory (SQLSTATE 53200)",
        ),
        # libpq's own, of the memory of the process that reads the answer: it has no SQLSTATE.
        *(
            (kind(message), "out of memory")
            for kind in (psycopg.DatabaseError, _of("psycopg2", "DatabaseError"))
            for message in (
                "out of memory for query result",
                "out of memory\n",
                "cannot allocate memory for input buffer",
            )
        ),
    ],
)
def test_an_error_of_memory_is_told_by_its_condition(raised, said):
    """Of a role's statement and of one that reads no row alike: the limit is the server's."""
    alone = BoundStatement("SELECT 1", (), None, lowered=sqlglot.parse_one("SELECT 1"))
    for statement in (None, _role("SELECT 1"), alone):
        result = told(raised, statement)
        assert type(result).__name__ == type(raised).__name__
        assert str(result) == said
        assert "331" not in f"{result} {result!r} {result.args}"


@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (
            _postgres("53400", "temporary file size exceeds temp_file_limit (331kB)"),
            "configuration limit exceeded (SQLSTATE 53400)",
        ),
        (
            _postgres("XX000", "invalid memory alloc request size 331"),
            "internal error (SQLSTATE XX000)",
        ),
        (
            _database("ProgrammingError", sqlstate="XX000")(
                "100298: JavaScript out of memory error: UDF thread memory limit exceeded: 331"
            ),
            "internal error (SQLSTATE XX000)",
        ),
        (
            _Operational(1038, "Out of sort memory: 331"),
            "the source refused the statement (error 1038)",
        ),
        # libpq's words are an error's whole message: one that goes on may hold a value.
        (psycopg.DatabaseError("out of memory: 331"), "the source refused the statement"),
        # Another database's words of a value start as ClickHouse's error does.
        (
            _database("DatabaseError")("Code: 241. 331"),
            "the source refused the statement",
        ),
    ],
)
def test_an_error_that_holds_a_size_is_told_by_its_condition(raised, said):
    result = told(raised, _role("SELECT 1"))
    assert str(result) == said
    assert "331" not in f"{result} {result!r} {result.args}"


@pytest.mark.parametrize("value", ["zq", "Aq"])
def test_a_memory_error_duckdb_raises_says_nothing_of_the_row(value):
    connection = duckdb.connect(config={"memory_limit": "64MB"})
    connection.execute("CREATE TABLE people AS SELECT ? AS note", [value])
    sql = "SELECT list_sort([repeat('a', ascii(note) * 3000000)]) FROM people"
    try:
        with pytest.raises(duckdb.OutOfMemoryException) as raised, source_errors(_role(sql)):
            connection.execute(sql).fetchall()
    finally:
        connection.close()
    assert str(raised.value) == "Out of Memory Error: out of memory"


def test_a_memory_error_an_embedded_clickhouse_raises_is_its_condition():
    pytest.importorskip("chdb")
    from provisa.federation.clickhouse_runtime import ChdbRefused, _EmbeddedBackend

    sql = (
        "SELECT length(groupArray(repeat('a', 1000))) FROM numbers(1000000)"
        " SETTINGS max_memory_usage = 20000000"
    )
    backend = _EmbeddedBackend()
    try:
        with pytest.raises(ChdbRefused) as raised, source_errors(_role(sql)):
            backend.query(sql)
    finally:
        backend.close()
    assert str(raised.value) == "out of memory"


_Transport = _of("elastic_transport", "TransportError")


@pytest.mark.parametrize(
    "raised",
    [
        duckdb.HTTPException('HTTP Error: Unable to connect to URL "https://h/hidden": 404'),
        _of("http.client", "InvalidURL", _of("http.client", "HTTPException"))("in '/hidden'"),
        _of("elastic_transport", "SerializationError", _Transport)(
            "Unable to deserialize as JSON: b'hidden'"
        ),
        httpx.LocalProtocolError("Illegal header value b'hidden'"),
        _of("asyncpg.exceptions", "DataError", _of("asyncpg.exceptions", "InterfaceError"))(
            "invalid input for query argument $1: 'hidden' ('str' object cannot be interpreted)"
        ),
        _of("psycopg2", "InterfaceError")("failed to parse range: 'hidden'"),
        _of("pyarrow._flight", "FlightCancelledError")("Query exceeded its limit: hidden"),
    ],
    ids=lambda raised: type(raised).__name__,
)
def test_an_error_a_statement_can_raise_is_not_the_connections(raised):
    result = told(raised)
    assert "hidden" not in f"{result} {result!r} {result.args}"
    assert str(result).endswith("the source refused the statement")


_LOST = "the connection to the source failed"
_FLIGHT = _of("pyarrow._flight", "FlightError")


def _with_code(raised: Exception, **codes: object) -> Exception:
    vars(raised).update(codes)
    return raised


@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (
            duckdb.ConnectionException("Connection Error: Connection already closed!"),
            "Connection Error: the connection is closed",
        ),
        (
            duckdb.InterruptException("INTERRUPT Error: Interrupted!"),
            "INTERRUPT Error: the statement was interrupted",
        ),
        (psycopg.InterfaceError("the connection is closed"), "the connection is closed"),
        (psycopg.InterfaceError("the cursor is closed"), "the cursor is closed"),
        (
            psycopg.OperationalError("connection failed: hidden: Connection refused"),
            f"{_LOST}: connection refused",
        ),
        (
            psycopg.OperationalError('FATAL:  password authentication failed for user "hidden"'),
            f"{_LOST}: authentication failed",
        ),
        (psycopg.OperationalError("hidden"), _LOST),
        (
            psycopg.OperationalError(
                "terminating connection due to administrator command\nserver closed the connection"
                " unexpectedly\n\tThis probably means the server terminated abnormally\n\tbefore or"
                " while processing the request."
            ),
            "terminating connection due to administrator command",
        ),
        (
            _of("asyncpg.exceptions", "InterfaceError")("connection is closed"),
            "the connection is closed",
        ),
        (_of("asyncpg.exceptions", "InterfaceError")("pool is closing"), "the pool is closed"),
        (_Operational(2006, "MySQL server has gone away"), "MySQL server has gone away"),
        (
            _of("oracledb.exceptions", "InterfaceError")("DPY-1001: not connected to database"),
            f"DPY-1001: {_LOST}",
        ),
        (
            _of("oracledb.exceptions", "DatabaseError")("ORA-12541: TNS:no listener at hidden"),
            "ORA-12541: no listener",
        ),
        (
            _of("pyodbc", "InterfaceError")("28000", "[28000] Login failed for user 'hidden'."),
            "the source refused the login (SQLSTATE 28000)",
        ),
        (
            _of("pyodbc", "InterfaceError")("IM002", "[IM002] Data source name not found"),
            "the data source or its driver was not found (SQLSTATE IM002)",
        ),
        (
            _of("pyodbc", "OperationalError")("08001", "[08001] TCP Provider: hidden"),
            f"{_LOST} (SQLSTATE 08001)",
        ),
        (
            _of("elastic_transport", "ConnectionTimeout", _Transport)("Connection timed out"),
            "the source timed out",
        ),
        (httpx.ConnectError("[Errno 61] Connection refused"), f"{_LOST}: connection refused"),
        (httpx.ReadTimeout("timed out"), "the source timed out"),
        (
            psycopg_pool.PoolTimeout("couldn't get a connection after 10.00 sec hidden"),
            "couldn't get a connection to the source in time",
        ),
        (
            _of("neo4j.exceptions", "ServiceUnavailable")("Couldn't connect to hidden:7687"),
            "the source is unavailable",
        ),
        (
            _of("botocore.exceptions", "ConnectionError")(
                'Could not connect to the endpoint URL: "https://h/hidden"'
            ),
            _LOST,
        ),
        (
            _of("pyarrow._flight", "FlightUnavailableError", _FLIGHT)("the server said hidden"),
            "the source is unavailable",
        ),
        (
            _of("pyarrow._flight", "FlightTimedOutError", _FLIGHT)("the server said hidden"),
            "the source timed out",
        ),
        (
            _with_code(
                _of("adbc_driver_manager", "OperationalError")(
                    "TIMEOUT: [FlightSQL] hidden (DeadlineExceeded; ExecuteQuery)"
                ),
                status_code=AdbcStatusCode.TIMEOUT,
            ),
            "the source timed out",
        ),
        (
            FederationError("INTERNAL_ERROR", "NO_NODES_AVAILABLE", "No nodes hidden", "q"),
            "no nodes available",
        ),
        (
            _with_code(
                duckdb.HTTPException(
                    "HTTP Error: HTTP GET error on 'https://h/hidden (HTTP 121)' (HTTP 403)"
                ),
                status_code=403,
            ),
            "HTTP Error: the file's server answered with HTTP status 403",
        ),
    ],
    ids=lambda value: type(value).__name__,
)
def test_an_error_of_the_connection_is_told_in_words_of_provisas(raised, said):
    result = told(raised, _role("SELECT a FROM t"))
    assert str(result) == said
    assert "hidden" not in f"{result!r} {result.args} {vars(result)}"
    assert isinstance(result, type(raised)) and type(result).__name__ == type(raised).__name__


def test_provisas_own_refusal_is_told_as_it_is():
    raised = _of("fastapi.exceptions", "HTTPException")("Provisa's own refusal")
    assert told(raised) is raised


@pytest.mark.parametrize("status", [403, 404, 503])
def test_the_status_a_files_server_answers_with_is_told(status):
    """Of DuckDB's own error, from a server on this machine."""

    class _Answers(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_HEAD = do_GET

        def log_message(self, format: str, *args: object) -> None: ...

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Answers) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with duckdb.connect() as connection:
                connection.execute("LOAD httpfs")
                connection.execute("SET http_retries = 0")
                sql = f"SELECT * FROM read_text('http://127.0.0.1:{server.server_port}/hidden')"
                with pytest.raises(duckdb.HTTPException) as raised, source_errors(_role(sql)):
                    connection.execute(sql).fetchall()
        finally:
            server.shutdown()
    said = f"HTTP Error: the file's server answered with HTTP status {status}"
    assert str(raised.value) == said
    assert "hidden" not in f"{raised.value.args} {vars(raised.value)}"


#: What a client library says of a connection, or a database of its state, in full.
_OF_A_CONNECTION = (
    "connection is closed",
    "the connection was lost",
    "cursor is closed",
    "pool is closing",
    "deadlock detected",
    "database is locked",
    "server closed the connection unexpectedly",
    "terminating connection due to administrator command",
    "cannot perform operation: another operation is in progress",
    "permission denied",
    "Values were not provided for the following parameters",
)


@pytest.mark.parametrize("words", _OF_A_CONNECTION)
@pytest.mark.parametrize(
    "written",
    [
        lambda words: words + " " * 9,
        lambda words: "\t" * 9 + words,
        lambda words: words.replace(" ", " " * 9),
        lambda words: words.upper(),
        lambda words: words,
    ],
    ids=["after", "before", "between", "case", "as_is"],
)
def test_a_statements_own_words_are_not_the_connections(words, written):
    """An error a statement raises in words of its own is told by its condition alone."""
    text = written(words)
    for raised, said in (
        (
            duckdb.InvalidInputException(f"Invalid Input Error: {text}"),
            "Invalid Input Error: the source refused the statement",
        ),
        (FederationError("USER_ERROR", "GENERIC_USER_ERROR", text, "q"), "generic user error"),
        (
            _of("google.api_core.exceptions", "BadRequest")(text),
            "the source refused the statement",
        ),
    ):
        assert str(told(raised, _role("SELECT a FROM t"))) == said


@pytest.mark.parametrize("words", _OF_A_CONNECTION)
def test_an_error_duckdb_raises_for_a_statement_says_the_same_of_every_row(words):
    sql = f"SELECT error('{words}' || repeat(' ', ascii(x))) FROM t"
    said = set()
    for held in ("a", "z"):
        with duckdb.connect() as connection:
            connection.execute("CREATE TABLE t AS SELECT ? AS x", [held])
            with pytest.raises(duckdb.Error) as raised, source_errors(_role(sql)):
                connection.execute(sql).fetchall()
        said.add("".join(traceback.format_exception_only(raised.value)))
    assert len(said) == 1


@pytest.mark.parametrize("words", _OF_A_CONNECTION[:9])
def test_the_connections_words_are_told_in_one_spelling(words):
    """Of a driver whose statements raise none of their own: its spelling is not told."""
    said = {
        str(told(_Operational(text)))
        for text in (words, words + " " * 9, words.upper(), words.replace(" ", "\t " * 3))
    }
    assert len(said) == 1
    assert not said & {"the source refused the statement"}


@pytest.mark.parametrize("number", ["ORA-00122: x", "ORA-12122: TNS:x"])
def test_oracles_number_is_read_of_no_error_a_statement_raises(number):
    raised = FederationError("USER_ERROR", "GENERIC_USER_ERROR", number, "q")
    assert str(told(raised, _role("SELECT a FROM t"))) == "generic user error"
    for module in ("google.api_core.exceptions", "pyathena.error", "databricks.sql.exc"):
        said = str(told(_of(module, "DatabaseError")(number), _role("SELECT a FROM t")))
        assert said == "the source refused the statement"


@pytest.mark.parametrize("cut", ["\nLINE 1: ", "\nDETAIL: "])
def test_a_type_is_told_in_one_spelling(cut):
    """A value that ends the message where it chooses names no type it is told with."""
    said = set()
    for spelled in ("integer", "InTeGeR", "INTEGER", "uuid", "date", "ubigint8 precision"):
        with duckdb.connect() as connection:
            connection.execute("CREATE TABLE t AS SELECT ? AS x", [f"x' to {spelled}{cut}y"])
            sql = "SELECT CAST(x AS INT) FROM t"
            with pytest.raises(duckdb.ConversionException) as raised, source_errors(_role(sql)):
                connection.execute(sql).fetchall()
        said.add(str(raised.value))
    assert said == {"Conversion Error: a value could not be converted"}


def test_a_value_duckdb_could_not_convert_is_read_for_no_other_failure():
    value = 'new row for relation "t" violates check constraint "t_x_check"'
    raised = duckdb.ConversionException(
        f"Conversion Error: Could not convert string '{value}' to INT32"
    )
    assert str(told(raised)) == "Conversion Error: a value could not be converted"


@pytest.mark.parametrize(
    ("details", "said"),
    [
        ("[CAST_INVALID_INPUT] The value 'x `a`' of the type", "[CAST_INVALID_INPUT]"),
        ("[UNRESOLVED_COLUMN] A column `a` cannot be resolved", "[UNRESOLVED_COLUMN] `a`"),
    ],
)
def test_a_name_is_read_of_no_spark_error_of_a_value(details, said):
    assert spark_said("INTERNAL", details, "SELECT a, b FROM t") == said


@pytest.mark.parametrize(
    ("under", "said"),
    [
        (sqlite3.OperationalError("database is locked"), "database is locked"),
        (
            psycopg.OperationalError("server closed the connection unexpectedly"),
            "server closed the connection unexpectedly",
        ),
        (psycopg.OperationalError("the connection is closed"), "the connection is closed"),
        (httpx.ConnectError("Connection refused"), f"{_LOST}: connection refused"),
        (duckdb.CatalogException("Catalog Error: no table x"), "Catalog Error: no table x"),
    ],
    ids=lambda value: type(value).__name__,
)
@pytest.mark.parametrize("sql", ["SELECT a FROM t WHERE r = 'hidden'", "SELECT 'hidden'"])
def test_an_error_sqlalchemy_wraps_is_told_without_its_statement(under, said, sql):
    raised = sqlalchemy.exc.OperationalError(sql, {"p1": "hidden"}, under)
    statement = BoundStatement(sql, (), None, lowered=sqlglot.parse_one(sql), of_a_role=True)
    result = told(raised, statement)
    assert isinstance(result, sqlalchemy.exc.OperationalError)
    # A statement that reads no row is told the driver's own words.
    assert str(result) == (said if "FROM" in sql else str(under))
    assert "hidden" not in f"{result!r} {result.args} {vars(result)}"


def test_a_wrapped_error_of_memory_is_told_by_its_condition():
    alone = BoundStatement("SELECT 1", (), None, lowered=sqlglot.parse_one("SELECT 1"))
    raised = sqlalchemy.exc.OperationalError("SELECT 1", {}, duckdb.OutOfMemoryException(_BLOCK))
    assert str(told(raised, alone)) == "Out of Memory Error: out of memory"


@pytest.mark.parametrize(
    ("code", "said"),
    [
        ("UNAVAILABLE", "the source is unavailable: connection refused"),
        ("DEADLINE_EXCEEDED", "the source timed out"),
    ],
)
def test_a_call_that_reached_no_spark_cluster_is_told_in_words_of_provisas(code, said):
    assert spark_said(code, "hidden: Connection refused", "SELECT 1") == said


def test_a_refusal_names_what_the_statement_names():
    raised = _postgres("42501", "permission denied for function hidden")
    named = BoundStatement("SELECT HIDDEN() FROM t", (), None, lowered=None)
    quoted = BoundStatement("SELECT f('hidden') FROM t", (), None, lowered=None)
    assert told(raised, named) is raised
    for statement in (quoted, None):
        assert str(told(raised, statement)) == "insufficient privilege (SQLSTATE 42501)"


def test_duckdbs_error_of_the_statement_itself_is_told_as_it_is():
    with duckdb.connect() as conn:
        conn.execute("CREATE TABLE t (a int)")
        for sql in ("SELECT * FROM nowhere", "SELECT b FROM t", "SELECT nofn(a) FROM t", "SELEC 1"):
            with pytest.raises(duckdb.Error) as raised:
                conn.execute(sql)
            assert told(raised.value) is raised.value


def test_the_refusal_of_a_number_json_cannot_hold_is_still_recognised():
    """REQ-1965: read from the error as it was, and not from a statement that only repeats it."""
    held = 'invalid input syntax for type double precision: "json.non_finite_number: NaN"'
    # PostgreSQL raises it by a cast, the refusal where the cast quotes a value: read where the
    # statement sent writes it (native_json._POSTGRES_FINITE).
    writes = _role(
        "SELECT CAST('json.non_finite_number: ' || CAST(x AS TEXT) AS DOUBLE PRECISION) FROM t"
    )
    for raised, statement in (
        (duckdb.InvalidInputException("Invalid Input Error: json.non_finite_number"), None),
        (_postgres("22P02", held), writes),
    ):
        assert non_finite_refusal(told(raised, statement)) is not None
    assert NON_FINITE in postgres_said({b"C": "22P02", b"M": held}, writes)
    assert NON_FINITE not in postgres_said({b"C": "22P02", b"M": held}, _role("SELECT 1 FROM t"))
    repeated = duckdb.ConversionException(
        "Conversion Error: Could not convert string 'x' to INT32\n\n"
        "LINE 1: SELECT error('json.non_finite_number')"
    )
    assert non_finite_refusal(told(repeated)) is None


def test_a_name_is_not_told_where_what_the_role_is_served_is_not_known():
    raised = _postgres("23505", "x", table="people", constraint="people_ssn_key")
    assert "people_ssn_key" in str(told(raised))
    said = str(told(raised, of_a_role=True))
    assert said == "duplicate key value violates a unique constraint"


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
        f"Invalid Input Error: {pg_error.MARK} 22P02: invalid input syntax for type money:"
        f' "hidden"{pg_error.END}\nTraceback: hidden'
    )
    said = pg_error.postgres_error(told(raised))
    assert said is not None
    words = "invalid text representation (SQLSTATE 22P02)"
    assert (said.sqlstate, str(said)) == ("22P02", words)


def _raised_by_duckdb(sql: str, rows: str) -> pg_error.PostgresError:
    """PostgreSQL's error the client's ``sql`` over t(x), holding ``rows``, is told on DuckDB."""
    statement = lowered_statement(sql, "duckdb", generated=False).bound(DOLLAR, [])
    connection = duckdb.connect()
    connection.execute(f"CREATE TABLE t AS SELECT * FROM (VALUES {rows}) AS v(x)")
    with pytest.raises(duckdb.Error) as raised:
        with source_errors(statement):
            connection.execute(statement.text).fetchall()
    said = pg_error.postgres_error(raised.value)
    assert said is not None, raised.value
    return said


@pytest.mark.parametrize(
    ("sql", "rows", "words"),
    [
        (
            "SELECT regexp_replace(x, '^a', 'x', 1, 1) FROM t",
            "('abc')",
            "regexp_replace does not read this value",
        ),
        (
            "SELECT extract(year FROM x) FROM t",
            "(TIMESTAMP 'infinity')",
            "extract() of an infinite value that is no literal has no form on duckdb",
        ),
    ],
)
def test_a_refusal_by_name_over_a_table_is_told_whole(sql, rows, words):
    """REQ-2236's refusal names a function, and no value: a constant the statement writes, told in
    its words wherever the statement reads (REQ-2087, REQ-2167, amended 2026-12-26)."""
    said = _raised_by_duckdb(sql, rows)
    assert (said.sqlstate, str(said)) == ("0A000", words)


def _size_refusal(column: str, table: str, data_type: str) -> str:
    return (
        f"column {column!r} of {table} holds a value its registered type {data_type} does not "
        "hold: register the column as numeric(p,s), s the most decimals and p - s the most digits "
        "before the point a value of it can have"
    )


@pytest.mark.parametrize(
    ("column", "table", "data_type"),
    [
        ("amount", "sales-pg.public.measures", "numeric(20,5)"),
        ("owner's cut", "sales-pg.public.My Table", "DECIMAL(38, 6)"),
    ],
)
def test_a_value_the_registered_size_does_not_hold_is_told_naming_the_column(
    column, table, data_type
):
    """REQ-826, REQ-1961: the read DuckDB refuses names the column, the table, the registered type
    and what to do, whether the error is raised by the statement or in a later batch of it."""
    held = WideTable((column,), {column: data_type}, table)
    read = sqlglot.exp.select(_kept(held, column)).from_("sent").sql(dialect="duckdb")
    connection = duckdb.connect()
    connection.execute(
        f'CREATE TABLE sent AS SELECT 0.123456 AS "{column}", true AS provisa_rounds_0'
    )
    with pytest.raises(duckdb.Error) as raised:
        connection.execute(read).fetchall()
    for met in (raised.value, OSError(str(raised.value))):
        said = pg_error.postgres_error(told(met, _role("SELECT amount FROM t")))
        assert said is not None
        assert (said.sqlstate, str(said)) == ("22003", _size_refusal(column, table, data_type))


def test_a_size_refusal_is_told_only_as_provisa_raised_it():
    """The sentence with no mark is a client's or a source's own; one with more in it than the
    names and the type can hold a value."""
    sentence = _size_refusal("amount", "sales-pg.public.measures", "numeric(20,5)")
    marked = f"{pg_error.MARK} 22003: {sentence}: 331{pg_error.END}"
    for raised in (sentence, marked):
        said = str(told(duckdb.InvalidInputException(f"Invalid Input Error: {raised}")))
        assert "measures" not in said
        assert "331" not in said


@pytest.mark.parametrize(
    ("typed", "told_as"),
    [
        ("character varying(122)", "character varying"),
        ("character(122)", "character"),
        ("bit varying(122)", "bit varying"),
        ("numeric(122,-3)", "numeric"),
        ("numeric(122, 3)[]", "numeric[]"),
        ("timestamp(122) without time zone", "timestamp without time zone"),
    ],
)
@pytest.mark.parametrize(
    ("sqlstate", "words"),
    [
        ("22001", "value too long for type"),
        ("22003", 'value "hidden" is out of range for type'),
        ("22P02", "invalid input syntax for type"),
        ("22023", "cannot cast jsonb string to type"),
    ],
)
def test_a_type_is_told_by_its_name_where_the_database_raised_it(sqlstate, words, typed, told_as):
    message = f"{words} {typed}"
    said = f"{words} {told_as}".replace('"hidden" ', "")
    marked = f"{pg_error.MARK} {sqlstate}: {message}{pg_error.END}"
    # Of a value a cast refused, no type is told to any statement: one can choose its cast by a
    # row's value.
    untyped = {
        "22001": _words_of("22001"),
        "22003": "value out of range",
        "22P02": "a value could not be converted",
        "22023": _words_of("22023"),
    }[sqlstate]
    own = untyped if sqlstate in ("22003", "22P02") else said
    assert str(told(_postgres(sqlstate, message))) == own
    assert str(told(_postgres(sqlstate, message, context="SQL function"))) == own
    # A role is told no type at all.
    statement = _role("SELECT 1 FROM t")
    assert postgres_said({b"C": sqlstate, b"M": message}, statement) == untyped
    assert str(told(_postgres(sqlstate, message), statement)) == untyped
    # Under Provisa's mark, which a client can write round a type of its choosing, it is not.
    of_a_form = str(told(duckdb.InvalidInputException(f"Invalid Input Error: {marked}")))
    assert of_a_form == _words_of(sqlstate)
    # provisa_raise's RAISE, read where the statement writes its mark.
    raised = {b"C": sqlstate, b"M": marked, b"R": "exec_stmt_raise"}
    writes = _role(f"SELECT CAST(provisa_raise('{pg_error.MARK} {sqlstate}', 'x') AS INT) FROM t")
    assert postgres_said(raised, writes) == of_a_form


@pytest.mark.parametrize("form", ["varcharin", "bpcharin"])
def test_a_forms_error_that_names_a_type_is_told_by_its_condition(form):
    said = _raised_by_duckdb(
        f"SELECT {form}(repeat('a', 900)::cstring, 0::oid, ascii(x) + 4) FROM t", "('z')"
    )
    words = "string data right truncation (SQLSTATE 22001)"
    assert (said.sqlstate, str(said)) == ("22001", words)


def test_a_macros_message_written_from_a_row_is_its_condition():
    said = _raised_by_duckdb("SELECT chr(x) FROM t", "(1234567)")
    assert (said.sqlstate, str(said)) == ("54000", "program limit exceeded (SQLSTATE 54000)")


def test_a_client_learns_nothing_by_raising_the_message_it_guesses():
    guess = "postgresql-error 54000: requested character too large for encoding: 1234567"
    said = _raised_by_duckdb(
        f"SELECT CASE WHEN x = 0 THEN error('{guess}') ELSE chr(x) END, '{guess}' FROM t",
        "(1234567)",
    )
    assert "1234567" not in str(said)


@pytest.mark.parametrize(
    "call",
    [
        "error('42')",
        "error(f(1))",
        "error()",
        *(
            f"{name}('postgresql-error 55000: x')"
            for name in ("people", "error", "public.fail", "throwIf")
        ),
        "provisa_raise('55000', 'x')",
    ],
)
def test_only_a_raise_provisa_writes_is_known_to_read_no_row(call):
    raised = duckdb.InvalidInputException("Invalid Input Error: hidden")
    statement = BoundStatement(
        call, (), None, lowered=sqlglot.parse_one(f"SELECT {call}", read="duckdb")
    )
    assert "hidden" not in str(told(raised, statement))


def test_a_constant_refusal_in_a_later_batch_is_told_whole():
    message = f"{pg_error.MARK} 55000: recovery is not in progress {pg_error.END}"
    statement = lowered_statement(
        "SELECT pg_is_wal_replay_paused()", "duckdb", generated=False
    ).bound(DOLLAR, [])

    def reader():
        yield "a batch"
        raise OSError(f"Invalid Input Error: {message}")

    batches = SourceBatches(answered_batches(reader()), statement)
    assert next(batches) == "a batch"
    with pytest.raises(pg_error.PostgresError) as raised:
        next(batches)
    assert (raised.value.sqlstate, str(raised.value)) == ("55000", "recovery is not in progress")


# -- a Cypher refusal an engine raises where a row reaches it (REQ-345) ----------------------------

_CYPHER_REFUSALS = [
    ("22023", RANGE_STEP_ZERO),
    ("54001", LIST_COMPARE_TOO_DEEP),
]
#: One names a function, a kind or an operator of the statement's, so its condition is told.
_CYPHER_NAMES = [
    ("42804", arithmetic_refusal("*")),
    ("42804", conversion_refusal("toInteger", "list or map")),
    ("42804", conversion_refusal("toBoolean", "float")),
]


@pytest.mark.parametrize(
    ("sqlstate", "raised_as", "words"),
    [
        *((sqlstate, words, words) for sqlstate, words in _CYPHER_REFUSALS),
        *(
            (sqlstate, words, "datatype mismatch (SQLSTATE 42804)")
            for sqlstate, words in _CYPHER_NAMES
        ),
    ],
)
def test_a_cypher_refusal_is_told_alike_on_every_engine(sqlstate, raised_as, words):
    marked = pg_error.raised_text(sqlstate, raised_as)
    # PostgreSQL's provisa_raise is read where the statement writes its mark.
    statement = _role(
        f"SELECT CAST(provisa_raise('{pg_error.MARK} {sqlstate}', 'x') AS INT) FROM t"
    )
    for raised in (
        duckdb.InvalidInputException(f"Invalid Input Error: {marked}"),
        FederationError("USER_ERROR", "GENERIC_USER_ERROR", marked, "q"),
        _postgres(sqlstate, marked, routine="exec_stmt_raise", context="PL/pgSQL function"),
    ):
        said = told(raised, statement)
        assert str(getattr(said, "message", said)) == words
        assert getattr(said, "sqlstate") == sqlstate
    fields = {b"C": sqlstate, b"M": marked, b"R": "exec_stmt_raise"}
    assert postgres_said({k: str(v) for k, v in fields.items()}, statement) == words


@pytest.mark.parametrize(("sqlstate", "words"), [*_CYPHER_REFUSALS, *_CYPHER_NAMES])
def test_the_same_words_a_statement_raises_itself_are_not_told(sqlstate, words):
    for raised in (
        duckdb.InvalidInputException(f"Invalid Input Error: {words}"),
        FederationError("USER_ERROR", "GENERIC_USER_ERROR", words, "q"),
        _postgres(sqlstate, words, routine="exec_stmt_raise"),
    ):
        assert words not in str(told(raised, _role("SELECT a FROM t")))


def test_a_step_of_zero_read_from_a_row_is_told_by_its_own_message():
    statement = _role(transpile_to_duckdb("SELECT RANGE_STEP(s) AS i FROM t", generated=False))
    with duckdb.connect() as connection:
        connection.execute("CREATE TABLE t AS SELECT 0 AS s")
        with pytest.raises(duckdb.InvalidInputException) as raised:
            with source_errors(statement):
                connection.execute(statement.text).fetchall()
    assert str(raised.value) == RANGE_STEP_ZERO


# -- a client that writes what Provisa or a database would -----------------------------------------

_END = "<end of postgresql-error>"


@pytest.mark.parametrize(
    "value",
    [
        # Provisa's mark, as it is without its secret.
        *(
            form
            for state, start, rest in (
                ("0A000", "", " does not read this value"),
                ("0A000", "f() of ", " has no form on x"),
                ("22000", "", ""),
            )
            for form in (
                f"CAST('postgresql-error {state}: {start}' || x || '{rest}{_END}' AS int)",
                f"error('postgresql-error {state}: {start}' || x || '{rest}{_END}')",
                f"provisa_raise('{state}', '{start}' || x || '{rest}')",
                f"provisa_raise('{state}', 'x', '{start}' || x || '{rest}')",
                f"provisa_raise('P0001', 'postgresql-error {state}: {start}' || x || '{rest}{_END}')",
            )
        ),
        # A value that ends Provisa's own message where the client says.
        f"CAST(x || '{_END}' AS money)",
        """CAST('x" ' || x || ' In scope ' AS money)""",
        """CAST('"' || x || ' when casting from source column ' AS money)""",
        # A database's words.
        "error('terminating connection due to ' || x)",
        "error('ORA-12541: TNS:' || x)",
        "error('Values were not provided for the following parameters: ' || x)",
        "error('cast ''x'' to timestamp' || x)",
        "error('Table with name ' || x || ' does not exist!')",
        """error('null value in column "' || x || '" violates not-null constraint')""",
        """error('Failed to prepare query "' || x || '": relation "' || x || '" does not exist')""",
    ],
)
@pytest.mark.parametrize("held", ["zqhidden", "4111222"])
def test_no_words_a_client_writes_have_a_value_told(value, held):
    statement = lowered_statement(f"SELECT {value} FROM t", "duckdb", generated=False).bound(
        DOLLAR, []
    )
    with duckdb.connect() as connection:
        connection.execute(f"CREATE TABLE t AS SELECT '{held}' AS x")
        with pytest.raises(duckdb.Error) as raised:
            with source_errors(statement):
                connection.execute(statement.text).fetchall()
    assert held not in "".join(traceback.format_exception(raised.value)) + repr(raised.value.args)


@pytest.mark.parametrize("words", ["ORA-12541: TNS:zqhidden", "cast 'x' to numeric(4111222)"])
def test_a_clients_words_are_told_of_no_database(words):
    for raised in (
        FederationError("USER_ERROR", "GENERIC_USER_ERROR", words, "q"),
        _database("DatabaseError")(f"Code: 395. DB::Exception: {words}: while executing"),
        _database("BadRequest")(words),
    ):
        assert not any(held in str(told(raised)) for held in ("zqhidden", "4111222"))


@pytest.mark.parametrize("name", ["fail", "error", "throwif", "other"])
def test_a_function_of_the_source_named_as_a_raise_is_is_a_function_of_the_source(name):
    """It can read a table, whatever its name and its arguments are."""
    sql = f"SELECT public.{name}('postgresql-error 55000: x')"
    statement = BoundStatement(sql, (), None, lowered=sqlglot.parse_one(sql, read="postgres"))
    raised = _postgres(
        "22P02", 'invalid input syntax for type integer: "hidden"', context="SQL function"
    )
    assert "hidden" not in str(told(raised, statement))


def _secret_of(text: str) -> list[str]:
    secret = pg_error.END.removeprefix(_END)
    return [secret[at : at + 8] for at in range(25) if secret[at : at + 8] in text]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT pg_is_wal_replay_paused()",
        "SELECT chr(x) FROM t",
        "SELECT chr(1234567)",
        # DuckDB repeats a window of the statement, which can cut the mark.
        *(f"SELECT {'1 + ' * n}nowhere, chr(x) FROM t" for n in range(12)),
        *(f"SELECT chr(x), {'1 + ' * n}nowhere FROM t" for n in range(12)),
        "SELECT chr(1/0)",
    ],
)
def test_no_error_shows_the_mark(sql):
    statement = lowered_statement(sql, "duckdb", generated=False).bound(DOLLAR, [])
    with duckdb.connect() as connection:
        connection.execute("CREATE TABLE t AS SELECT 1234567 AS x")
        with pytest.raises(duckdb.Error) as raised:
            with source_errors(statement):
                connection.execute(statement.text).fetchall()
    said = "".join(traceback.format_exception(raised.value))
    assert not _secret_of(said)
    if not isinstance(raised.value, duckdb.BinderException):
        assert "postgresql-error" not in said


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT chr(x) || 'a' FROM t",
        "SELECT (SELECT chr(x)), abs(length(chr(x))) FROM t",
        "SELECT CASE WHEN chr(x) = 'a' THEN (SELECT chr(x) || 'b') END FROM t",
        "SELECT to_json(s) FROM (SELECT chr(x) || 'a', (SELECT chr(x)) FROM t) s",
        "SELECT s FROM (SELECT ARRAY[chr(x)] FROM t) s",
        "WITH a AS (SELECT chr(x) || 'a' FROM t UNION ALL SELECT 'b') SELECT * FROM a",
        "SELECT ROW(chr(x)), max(chr(x)) OVER () FROM t",
        "SELECT regexp_replace(chr(x), 'a(b)?', 'x', 'g') || 'q' FROM t",
    ],
)
def test_no_answer_holds_the_mark_its_statement_raises_with(sql):
    """DuckDB names an unaliased result, and the field of a row it is read as, by its text."""
    statement = lowered_statement(sql, "duckdb", generated=False).bound(DOLLAR, [])
    assert _secret_of(statement.text)
    with duckdb.connect() as connection:
        connection.execute("CREATE TABLE t AS SELECT 65 AS x")
        run = connection.execute(statement.text)
        assert not _secret_of(f"{run.description}{run.fetchall()}")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT alias(chr(x)) FROM t",
        'SELECT 1 FROM t WHERE length("alias"(chr(x))) > 0',
        "SELECT (chr(x)).alias() FROM t",
        "SELECT main.alias(chr(x)) FROM t",
    ],
)
def test_a_function_that_says_the_statement_is_not_served(sql):
    with pytest.raises(FunctionRefused):
        lowered_statement(sql, "duckdb", generated=False)


def test_postgresqls_own_text_of_a_statement_is_not_answered_with_the_mark():
    marked = "SELECT pg_catalog.\"intervaltypmodout\"('0'::integer)"
    assert _secret_of(lowered_statement(marked, "postgres", generated=False).text())
    said = "SELECT current_query()"
    assert "CURRENT_QUERY()" in lowered_statement(said, "postgres", generated=False).text()
    with pytest.raises(FunctionRefused):
        lowered_statement(f"{marked}, current_query()", "postgres", generated=False)


def test_no_text_that_leaves_the_server_shows_the_marks_secret():
    from provisa.cache.key import raw_sql_cache_key
    from provisa.core.domain_policy import value_without_key_marks

    written = lowered_statement("SELECT chr(x) FROM t", "duckdb", generated=False).text()
    assert _secret_of(written)
    for shown in (written, written[: written.index(pg_error.MARK) + 20]):
        assert not _secret_of(str(value_without_key_marks({"sql": [shown]})))
    other = written.replace(pg_error.END.removeprefix(_END), "0" * 32)
    assert "0" * 32 not in str(value_without_key_marks(other))  # another process's
    of_any = written.replace(pg_error.END.removeprefix(_END), "")
    keys = {raw_sql_cache_key(sql, [], "r", wire_formats=None) for sql in (written, of_any)}
    assert len(keys) == 1


def test_a_refusal_raised_by_a_cast_is_read_off_the_wire():
    message = (
        f'invalid input syntax for type integer: "{pg_error.MARK} 0A000: make_date does not'
        f' read this value{pg_error.END}"'
    )
    fields = {b"C": "22P02", b"M": message}
    writes = _role(
        f"SELECT CAST(CAST('{pg_error.MARK} 0A000: ' || 'make_date does not read this value'"
        f" || '{pg_error.END}' AS INTEGER) AS TEXT) FROM t"
    )
    said = postgres_said(fields, writes)
    assert said == "feature not supported (SQLSTATE 0A000)"
    assert postgres_code(fields, writes) == "0A000"
    # The same where the statement writes no mark: a value of a row held it.
    reads = _role("SELECT 1 FROM t")
    assert (postgres_code(fields, reads), postgres_said(fields, reads)) == (
        "22P02",
        "a value could not be converted",
    )


@pytest.mark.parametrize(
    ("dialect", "style"), [("mysql", FORMAT), ("sqlite", NAMED), ("duckdb", DOLLAR)]
)
def test_a_statement_with_a_bound_list_keeps_what_its_role_is_served(dialect, style):
    served = object()
    statement = dataclasses.replace(
        lowered_statement("UPDATE t SET a = NULL WHERE b = ANY($1)", dialect, generated=False),
        served=served,
    )
    assert statement.bound(style, [[1, 2]]).served is served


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
    assert str(told(raised)) == "Conversion Error: a value could not be converted"


def test_a_domain_is_named_to_a_role_whose_statement_names_it():
    message = 'value for domain shop.mood violates check constraint "mood_check"'
    fields = {b"C": "23514", b"M": message, b"s": "shop", b"d": "mood", b"n": "mood_check"}
    unnamed = "a value violates a check constraint"
    assert postgres_said(fields, _role("SELECT CAST($1 AS shop.mood)")) == message
    assert postgres_said(fields, _role("SELECT 1 FROM t")) == unnamed
    raised = _postgres("23514", message, domain="mood", constraint="mood_check")
    for said in (told(raised, of_a_role=True), told(raised, _role("SELECT 1 FROM t"))):
        assert str(said) == unnamed
    assert told(raised) is raised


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
    # A role's statement is told no type (it can choose its cast by a row's value).
    statement = _role("SELECT 1 FROM t")
    assert postgres_said(fields, statement) == "a value could not be converted"
    assert str(told(_postgres("22P02", fields[b"M"]), statement)) == postgres_said(
        fields, statement
    )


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


def test_the_adapters_error_of_the_statement_is_told_as_the_drivers_is():
    """The compiled adapter gives the SQLSTATE apart from the other fields."""
    said = 'relation "x" does not exist'
    fields = [(ord("M"), said.encode()), (ord("P"), b"8")]
    raised = failed_statement("42P01", f"ERROR:  {said} at character 8", fields)
    assert (str(raised), raised.sqlstate) == (f"{said} at character 8", "42P01")
    raised = failed_statement("42P01", f"ERROR:  {said}", fields[:1])
    assert str(raised) == "undefined table (SQLSTATE 42P01)"


def test_the_adapters_lost_connection_is_told_as_the_drivers_is():
    raised = failed_statement(None, "consuming input failed: FATAL:  hidden", [])
    assert type(raised).__name__ == "OperationalError"
    assert str(raised) == _LOST


def test_a_connection_that_could_not_be_opened_for_the_adapter_is_told_as_the_drivers_is(
    monkeypatch,
):
    from provisa.api import kept_reads
    from provisa.executor.drivers.postgresql import PostgreSQLDriver

    def open_for(_lender):
        raise psycopg_pool.PoolTimeout("couldn't get a connection after 10.00 sec hidden")

    given = []
    opening = SimpleNamespace(
        lender=None, failed=lambda said, error: given.append((said, error)) or True
    )
    monkeypatch.setattr(PostgreSQLDriver, "open_for", open_for)
    kept_reads.open_for(opening)
    [(said, error)] = given
    assert said == str(error) == "couldn't get a connection to the source in time"
    assert isinstance(error, psycopg_pool.PoolTimeout) and error.__context__ is None


# -- an error of Provisa's or Python's class, in a database's words ---------------------------------


def _pulled(message: str) -> Exception:
    """What a stream's reader is told of the error DuckDB's Arrow reader raises for ``message``."""

    def reader():
        yield "a batch"
        raise OSError(message)

    batches = SourceBatches(answered_batches(reader()), None)
    assert next(batches) == "a batch"
    with pytest.raises(Exception) as raised:
        next(batches)
    assert "hidden" not in "".join(traceback.format_exception(raised.value))
    return raised.value


def test_a_macros_error_in_a_later_batch_keeps_its_code_and_not_the_value():
    said = _pulled(
        f"Invalid Input Error: {pg_error.MARK} 22P02: invalid input syntax for type money:"
        f' "hidden"{pg_error.END}'
    )
    assert isinstance(said, pg_error.PostgresError)
    words = "invalid text representation (SQLSTATE 22P02)"
    assert (said.sqlstate, str(said)) == ("22P02", words)


@pytest.mark.parametrize(
    ("message", "cls", "words"),
    [
        (
            "Conversion Error: Could not convert string 'hidden' to INT32",
            duckdb.ConversionException,
            "Conversion Error: a value could not be converted",
        ),
        ("could not read 'hidden'", OSError, "the source refused the statement"),
        (
            "Out of Memory Error: failed to pin block of size hidden KiB (1.0 MiB/64.0 MiB used)",
            duckdb.OutOfMemoryException,
            "Out of Memory Error: out of memory",
        ),
    ],
)
def test_an_engines_error_in_a_later_batch_is_told_without_the_value(message, cls, words):
    said = _pulled(message)
    assert isinstance(said, cls) and words in str(said)


def test_an_error_provisa_or_the_system_wrote_is_told_as_it_is():
    for own in (
        pg_error.PostgresError("22023", 'time zone "nowhere" not recognized'),
        FileNotFoundError(2, "No such file or directory", "people.db"),
        OSError(28, "No space left on device"),
        TimeoutError("the request ran past its time"),
    ):
        assert told(own) is own


@pytest.mark.parametrize("runs", ["run_arrow_stream", "run_sync"])
def test_an_engine_streams_error_in_a_later_batch_holds_no_value(runs):
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
    from tests.bound_statements import duck

    runtime = DuckDBFederationRuntime()
    try:
        statement = duck(
            "SELECT CAST(CASE WHEN n = 1999999 THEN 'hidden' ELSE '7' END AS INT) AS v"
            " FROM range(2000000) AS t(n)"
        )
        answer = getattr(runtime, runs)(statement)
        batches = answer[1] if runs == "run_arrow_stream" else answer.batches()
        with pytest.raises(duckdb.ConversionException) as raised:
            for _ in SourceBatches(batches, None):
                pass
    finally:
        runtime.close()
    assert "hidden" not in "".join(traceback.format_exception(raised.value))
    assert str(raised.value) == "Conversion Error: a value could not be converted"


def test_an_embedded_clickhouses_error_holds_no_value():
    pytest.importorskip("chdb")
    from provisa.federation.clickhouse_runtime import ChdbRefused, _EmbeddedBackend

    sql = "SELECT toInt32(v) FROM (SELECT arrayJoin(['1', 'hidden']) AS v)"
    backend = _EmbeddedBackend()
    try:
        with pytest.raises(ChdbRefused) as raised:
            with source_errors():
                backend.query(sql)
    finally:
        backend.close()
    assert "hidden" not in "".join(traceback.format_exception(raised.value))
    assert str(raised.value) == "a value could not be converted"


@pytest.mark.parametrize(
    ("sql", "of_a_role", "told"),
    [
        # A character of two bytes before it: ClickHouse counts bytes.
        ("SELECT 'é', groupConcat(',')(x ORDER BY x)", False, "position 33 (ORDER)"),
        ("SELECT 'é', groupConcat(',')(x ORDER BY x)", True, None),
        # The value formatQuery parses, and not the statement, has the word there.
        ("SELECT formatQuery(x) FROM (SELECT 'SELECT a ORDER BY y hidden q' AS x)", False, None),
    ],
)
def test_clickhouses_parser_is_told_of_provisas_own_statement_alone(sql, of_a_role, told):
    pytest.importorskip("chdb")
    from provisa.federation.clickhouse_runtime import ChdbRefused, _EmbeddedBackend

    backend = _EmbeddedBackend()
    try:
        with pytest.raises(ChdbRefused) as raised:
            with source_errors(BoundStatement(sql, (), None), of_a_role=of_a_role):
                backend.query(sql)
    finally:
        backend.close()
    said = "the source refused the statement"
    if told is not None:
        said = f"Syntax error: failed at {told}"
    assert str(raised.value) == said


def test_a_statement_evaluated_over_rows_held_here_is_refused_with_no_value():
    from provisa.federation.duckdb_backend import LocalEvaluationFailed, evaluate_over_arrow

    rows = pa.table({"v": ["7", "hidden"]})
    with pytest.raises(LocalEvaluationFailed) as raised:
        evaluate_over_arrow("SELECT CAST(v AS INT) AS n FROM held", "held", rows)
    assert "hidden" not in "".join(traceback.format_exception(raised.value))
    assert str(raised.value) == "Conversion Error: a value could not be converted"


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (
            {
                "code": "Neo.ClientError.Statement.ArgumentError",
                "message": 'Text cannot be parsed to a Date\n"hidden"',
            },
            "Neo.ClientError.Statement.ArgumentError",
        ),
        (
            {
                "code": "Neo.ClientError.Statement.SyntaxError",
                "message": "Invalid input 'RETRN'\n\"MATCH (n) WHERE n.region <> 'hidden' RETRN n\"",
            },
            "Neo.ClientError.Statement.SyntaxError: Invalid input 'RETRN'",
        ),
        ({"code": "hidden", "message": "hidden"}, "the source refused the statement"),
    ],
)
async def test_a_neo4j_sources_error_is_told_by_its_code(monkeypatch, error, said):
    import httpx

    from provisa.api_source.normalizers import neo4j_tabular
    from provisa.executor.drivers.neo4j import Neo4jDriver
    from provisa.transpiler.bind_style import CYPHER, BoundStatement

    answer = {"results": [], "errors": [error]}
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=answer))
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda: client(transport=transport))
    driver = Neo4jDriver()
    await driver.connect("127.0.0.1", 1, "neo4j", "", "")
    with pytest.raises(RuntimeError) as raised:
        await driver.execute(BoundStatement("MATCH (n) RETURN date(n.note)", (), CYPHER))
    assert str(raised.value) == f"neo4j query failed: {said}"
    with pytest.raises(ValueError) as read:
        neo4j_tabular(answer)
    assert str(read.value) == f"neo4j query failed: {said}"


@pytest.mark.parametrize(
    ("message", "stack", "cls", "words"),
    [
        (
            "Conversion Error: Could not convert string 'hidden' to INT32",
            "",
            duckdb.ConversionException,
            "Conversion Error: a value could not be converted",
        ),
        ("the feed is closed", "at people", None, "export 'people': the feed is closed"),
    ],
)
def test_a_statement_a_code_sources_image_applies_is_told_as_one_applied_here(
    monkeypatch, message, stack, cls, words
):
    from provisa.codesource.direct import _Read
    from provisa.codesource.worker import CodeFailed

    def batches(*_args: object, **_kwargs: object):
        raise CodeFailed("shop", "people", message, stack)
        yield

    export = types.SimpleNamespace(name="people", takes=[])
    prepared = types.SimpleNamespace(worker=lambda: types.SimpleNamespace(batches=batches))
    read = _Read({"table_name": "people"}, export, [], [], pa.table({"n": [1]}), {})
    monkeypatch.setattr(read, "_schema", lambda _prepared: pa.schema([("note", pa.string())]))
    with pytest.raises(cls or CodeFailed) as raised:
        with source_errors():
            read.answer_in_image(
                prepared, sqlglot.parse_one("SELECT CAST(note AS INT) FROM people")
            )
    assert "hidden" not in "".join(traceback.format_exception(raised.value))
    assert words in str(raised.value)


async def test_a_landing_that_fails_tells_no_value_of_the_rows_landed():
    from provisa.api_source.engine_cache import CacheLocation, land_api_cache

    class Engine:
        async def land_source_table(self, **_kwargs: object) -> None:
            raise duckdb.ConversionException(
                "Conversion Error: Could not convert string 'hidden' to INT32"
            )

    held = CacheLocation(catalog="store", schema="cache", backend="postgresql")
    with pytest.raises(duckdb.ConversionException) as raised:
        await land_api_cache(Engine(), held, "people", [], [])
    assert "hidden" not in "".join(traceback.format_exception(raised.value))


def test_a_translators_refusal_of_a_forms_own_raise_is_what_it_raises():
    """REQ-2087, REQ-2236: the literal a form raises with, refused as it is read, is told as the
    error and never quoted: its mark holds the secret."""
    call = (
        'SELECT pg_catalog."in_range"(NULL::bigint, NULL::bigint, NULL::bigint, '
        "NULL::boolean, NULL::boolean) AS v"
    )
    with pytest.raises(ValueError) as refused:
        lowered_statement(call, "presto", generated=False)
    assert str(refused.value) == "invalid preceding or following size in window function"
    assert getattr(refused.value, "sqlstate") == "22013"


def test_a_value_selects_column_is_not_named():
    """REQ-2087, REQ-2171: a form's own (SELECT f(_x) FROM (SELECT a AS _x)) is written as a call
    on ClickHouse, which a name inside it breaks."""
    written = lowered_statement("SELECT inetpl('10.0.0.1'::inet, 1)", "clickhouse", generated=False)
    said = written.bound(DOLLAR, []).text
    assert pg_error.MARK in said
    sqlglot.parse_one(said, read="clickhouse")


@pytest.mark.parametrize(
    "sql",
    [
        "MERGE INTO t USING (SELECT chr(1) || 'b') s ON false "
        "WHEN NOT MATCHED THEN INSERT VALUES (9, to_json(s)::text)",
        "MERGE INTO t USING (SELECT 1 AS k, chr(1) || 'b') s ON t.a = s.k "
        "WHEN MATCHED THEN UPDATE SET b = to_json(s)::text",
        "PIVOT (SELECT chr(1) || 'b', 1 AS k) ON k USING count(*)",
        "UPDATE t SET b = to_json(s)::text FROM (SELECT chr(1) || 'b') s RETURNING b",
        "UPDATE t SET a = a RETURNING chr(1) || 'b'",
        "SELECT to_json((SELECT s FROM (SELECT chr(1) || 'b') s))",
        "SELECT ARRAY(SELECT s FROM (SELECT chr(1) || 'b') s)",
    ],
)
def test_no_column_a_statement_reads_is_named_by_the_mark(sql: str):
    """REQ-2087: DuckDB names an unaliased column by its text, which a row read as JSON, a write
    of it and a pivot all show."""
    connection = duckdb.connect()
    connection.execute("CREATE TABLE t AS SELECT * FROM (VALUES (1, 'x')) v(a, b)")
    statement = lowered_statement(sql, "duckdb", generated=False).bound(DOLLAR, [])
    assert pg_error.MARK in statement.text
    answered = connection.execute(statement.text)
    shown = [[column[0] for column in answered.description or []], answered.fetchall()]
    stored = connection.execute("SELECT * FROM t").fetchall()
    assert "postgresql-error" not in f"{shown} {stored}"


@pytest.mark.parametrize(
    ("sql", "names"),
    [
        ("SELECT (SELECT chr(1) || 'b') AS v", ["v"]),
        ("SELECT (SELECT chr(1) || 'b')", ["?column?"]),
        ("SELECT (SELECT chr(1) || 'b') AS v, chr(1) || 'b' AS w", ["v", "w"]),
        ("SELECT (chr(1) || 'b') AS v", ["v"]),
        ("SELECT (VALUES (chr(1) || 'b')) AS v", ["v"]),
    ],
)
def test_a_result_that_has_a_name_keeps_it(sql: str, names: list[str]):
    """REQ-2087: naming a result the mark is in names no result twice, lowered once or, as a
    governed statement's text is, again."""
    connection = duckdb.connect()
    once = lowered_statement(sql, "duckdb", generated=False).bound(DOLLAR, []).text
    for text in (once, duckdb_lowered(once, generated=True).sql("duckdb")):
        answered = connection.execute(text)
        assert [column[0] for column in answered.description or []] == names


def test_a_subquery_that_holds_its_own_name_is_not_named_again():
    """REQ-2087: a governed statement's scalar subquery holds the name PostgreSQL gives it itself,
    and no Alias around it."""
    tree = sqlglot.parse_one("SELECT (SELECT chr(1) || 'b')", read="postgres")
    tree.expressions[0].set("alias", sqlglot.exp.to_identifier("?column?", quoted=True))
    statement = lowered_statement(tree, "duckdb", generated=False).bound(DOLLAR, [])
    answered = duckdb.connect().execute(statement.text)
    assert [column[0] for column in answered.description or []] == ["?column?"]


def test_no_log_line_shows_the_marks_secret():
    """REQ-2087: a line that logs a statement, whole or cut in the mark, is written without it."""
    written = io.StringIO()
    handler = logging.StreamHandler(written)
    handler.addFilter(RedactingFilter())
    log = logging.Logger("statements")
    log.addHandler(handler)
    sql = f"SELECT error('{pg_error.MARK} 22023: x{pg_error.END}')"
    secret = pg_error.MARK.removesuffix("postgresql-error")
    for cut in range(len(sql) + 1):
        log.warning("sql=%s", sql[:cut])
    assert not [i for i in range(len(secret) - 7) if secret[i : i + 8] in written.getvalue()]
