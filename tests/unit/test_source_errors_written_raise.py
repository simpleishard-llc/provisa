# Copyright (c) 2026 Kenneth Stott
# Canary: b92a0665-94c7-4fb0-8b1b-7b0ee70738b9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``security.source_errors``: an error a form of Provisa's raises in words its statement writes
whole, as constants, is told in those words wherever the statement reads, since they say no more
than the choice of error does (REQ-2087, REQ-2167, amended 2026-12-26); a text a raise could write
from a row's value is told by its condition; and Exasol's error, under its websocket DBAPI's empty
one, is told with its own SQLSTATE and words. Conformance (functions) run 51885732922 of
release/v0.1.0-alpha.522."""

# Requirements: REQ-2087, REQ-2167

from __future__ import annotations

import duckdb
import psycopg
import pytest
import sqlalchemy.exc
import sqlglot
from exasol.driver.websocket import dbapi2
from pyexasol.exceptions import ExaRequestError

from provisa.core.pg_error import END, MARK
from provisa.executor.drivers.duckdb_arrow import answered_batches
from provisa.federation.clickhouse_runtime import ChdbRefused
from provisa.federation.duckdb_pg_functions import register
from provisa.pgwire.catalog_route import CatalogRequest, address
from provisa.pgwire.client_statement import ClientStatement
from provisa.security.source_errors import SourceBatches, source_errors, told
from provisa.transpiler.bind_style import QMARK, BoundStatement
from provisa.transpiler.metadata_facts import catalog_facts
from provisa.transpiler.metadata_server_forms import marked_state
from provisa.transpiler.transpile import Lowered, duckdb_lowered, lowered_statement, transpile


def _role(sql: str, dialect: str = "postgres") -> BoundStatement:
    """A role's statement, its lowered tree read from ``sql``."""
    return BoundStatement(
        sql, (), None, lowered=sqlglot.parse_one(sql, read=dialect), of_a_role=True
    )


def _postgres(sqlstate: str, message: str, **fields: str) -> psycopg.Error:
    codes = {"context": b"W", "routine": b"R"}
    info = {ord(b"C"): sqlstate.encode(), ord(b"M"): message.encode()}
    info |= {ord(codes[k]): v.encode() for k, v in fields.items()}
    return psycopg.errors.lookup(sqlstate)(message, info=info, encoding="utf-8")


_MISSING = 'relation "conformance.probe_sequence" does not exist'
#: A catalog form's statement on the control plane (pgwire.catalog_route._required): it reads the
#: catalog's tables, and raises with the control plane's provisa_raise, whose RAISE drops the mark.
_CATALOG_FORM = (
    "SELECT COALESCE((SELECT _rc.oid FROM meta.catalog_pg_class _rc "
    "WHERE _rc.relname = 'probe_sequence'), CAST(CASE WHEN TRUE THEN "
    f"provisa_raise('{marked_state('42P01')}', '{_MISSING.replace(chr(39), chr(39) * 2)}') "
    "END AS OID)) AS v"
)
_RAISED_BY_PLPGSQL = {
    "routine": "exec_stmt_raise",
    "context": "PL/pgSQL function provisa_raise(text,text) line 1 at RAISE",
}


def test_a_catalog_forms_raise_on_the_control_plane_is_told_in_its_words():
    said = told(_postgres("42P01", _MISSING, **_RAISED_BY_PLPGSQL), _role(_CATALOG_FORM))
    assert str(said) == _MISSING
    assert getattr(said, "sqlstate") == "42P01"


def test_the_same_raise_with_no_mark_is_told_by_its_condition():
    written = _CATALOG_FORM.replace(marked_state("42P01"), "42P01")
    said = told(_postgres("42P01", _MISSING, **_RAISED_BY_PLPGSQL), _role(written))
    assert "probe_sequence" not in str(said)


def test_words_the_statement_does_not_write_are_told_by_its_condition():
    said = told(
        _postgres("42P01", 'relation "hidden" does not exist', **_RAISED_BY_PLPGSQL),
        _role(_CATALOG_FORM),
    )
    assert "hidden" not in str(said)


#: ClickHouse's provisa_raise (transpiler.rows.system), its message written from the call's
#: argument, beside a function that is no raise.
_LARGE_OBJECT_FORM = (
    "SELECT toString(throwIf(ifNull(1, 0), "
    f"'{marked_state('42704')}' || ': ' || 'large object ' || "
    "CAST(CAST(424243 AS Nullable(Int64)) AS Int64) || ' does not exist' || "
    f"'{END}')) AS v"
)


def _clickhouse(message: str) -> Exception:
    return ChdbRefused(f"Code: 395. DB::Exception: {message}: while executing 'FUNCTION throwIf'")


def test_a_marked_raise_whose_message_is_its_arguments_is_told_in_its_words():
    marked = f"{MARK} 42704: large object 424243 does not exist{END}"
    said = told(_clickhouse(marked), _role(_LARGE_OBJECT_FORM, "clickhouse"))
    assert str(said) == "large object 424243 does not exist"
    assert getattr(said, "sqlstate") == "42704"


def test_a_marked_raise_whose_message_is_a_rows_value_is_told_by_its_condition():
    written = _LARGE_OBJECT_FORM.replace("CAST(424243 AS Nullable(Int64))", "c") + " FROM t"
    marked = f"{MARK} 42704: large object 424243 does not exist{END}"
    said = told(_clickhouse(marked), _role(written, "clickhouse"))
    assert "424243" not in str(said)


_OTHER = 'relation "conformance.other" does not exist'


def _two_constants(beside: str = "") -> BoundStatement:
    """The catalog form with a second constant raise under 42P01, and ``beside`` it a third arm."""
    return _role(
        _CATALOG_FORM.replace(
            "CASE WHEN TRUE THEN",
            f"CASE WHEN _rc.relkind = 'S' THEN provisa_raise('{marked_state('42P01')}', "
            f"'{_OTHER.replace(chr(39), chr(39) * 2)}') {beside}WHEN TRUE THEN",
        )
    )


@pytest.mark.parametrize("message", [_MISSING, _OTHER])
def test_two_constant_raises_under_one_sqlstate_are_each_told_in_their_words(message):
    """Which of two constants a row picked says no more than which error it raised (REQ-2087,
    REQ-2167, amended 2026-12-26)."""
    said = told(_postgres("42P01", message, **_RAISED_BY_PLPGSQL), _two_constants())
    assert (str(said), getattr(said, "sqlstate")) == (message, "42P01")


def test_a_rows_raise_keeps_unsaid_only_the_constant_its_words_could_equal():
    """A raise in a row's words that starts as one constant does ('relation "conformance.o')
    keeps that one unsaid; the other constant, which no value of the row makes it write, is told
    in its words."""
    statement = _two_constants(
        f"WHEN _rc.relkind = 'v' THEN provisa_raise('{marked_state('42P01')}', "
        "'relation \"conformance.o' || _rc.relname || '\" does not exist') "
    )
    missing = told(_postgres("42P01", _MISSING, **_RAISED_BY_PLPGSQL), statement)
    assert (str(missing), getattr(missing, "sqlstate")) == (_MISSING, "42P01")
    other = told(_postgres("42P01", _OTHER, **_RAISED_BY_PLPGSQL), statement)
    assert "conformance.other" not in str(other)
    assert getattr(other, "sqlstate") == "42P01"


_REQUEST = CatalogRequest(
    role_id="reader",
    database="sales_db",
    facts=catalog_facts("reader", {1: {"SELECT"}}),
    settings={"server_version": "17.0"},
    pid=4242,
)

#: The calls of run 51885732922 a form answers with PostgreSQL's error, and that error.
_FORM_ERRORS = [
    (
        "SELECT pg_catalog.\"has_sequence_privilege\"('conformance.probe_sequence'::regclass::oid,"
        " 'USAGE'::text) AS v",
        "42P01",
        _MISSING,
    ),
    (
        "SELECT pg_catalog.\"pg_sequence_parameters\"('conformance.probe_sequence'::regclass::oid)"
        " AS v",
        "42P01",
        _MISSING,
    ),
    ('SELECT pg_catalog."lo_get"(424243::oid) AS v', "42704", "large object 424243 does not exist"),
    (
        'SELECT pg_catalog."lo_get"(424243::oid, 0::bigint, 2::integer) AS v',
        "42704",
        "large object 424243 does not exist",
    ),
    (
        "SELECT pg_catalog.\"pg_ls_dir\"('base'::text) AS v",
        "58P01",
        'could not open directory "base": No such file or directory',
    ),
    (
        "SELECT pg_catalog.\"pg_stat_file\"('PG_VERSION'::text) AS v",
        "58P01",
        'could not stat file "PG_VERSION": No such file or directory',
    ),
    (
        "SELECT pg_catalog.\"pg_ls_replslotdir\"('conformance_slot'::text) AS v",
        "42704",
        'replication slot "conformance_slot" does not exist',
    ),
    (
        "SELECT pg_catalog.\"txid_status\"('753'::bigint) AS v",
        "22023",
        "transaction ID 753 is in the future",
    ),
    (
        "SELECT pg_catalog.\"pg_xact_status\"('753'::xid8) AS v",
        "22023",
        "transaction ID 753 is in the future",
    ),
]


def _addressed(sql: str, dialect: str) -> BoundStatement:
    """The catalog statement ``sql`` as the meta path addresses it, written for ``dialect``."""
    tree, _ = address(ClientStatement(sql), _REQUEST)
    if dialect != "postgres":
        tree = sqlglot.parse_one(transpile(tree, dialect, generated=False), read=dialect)
    return BoundStatement(tree.sql(dialect=dialect), (), None, lowered=tree, of_a_role=True)


@pytest.mark.parametrize(("sql", "sqlstate", "message"), _FORM_ERRORS)
def test_a_forms_error_on_the_control_plane_is_told_in_its_words(sql, sqlstate, message):
    said = told(_postgres(sqlstate, message, **_RAISED_BY_PLPGSQL), _addressed(sql, "postgres"))
    assert (str(said), getattr(said, "sqlstate")) == (message, sqlstate)


@pytest.mark.parametrize(("sql", "sqlstate", "message"), _FORM_ERRORS)
@pytest.mark.parametrize("dialect", ["clickhouse", "duckdb"])
def test_a_forms_marked_error_on_an_engine_is_told_in_its_words(dialect, sql, sqlstate, message):
    marked = f"{MARK} {sqlstate}: {message}{END}"
    raised = (
        _clickhouse(marked)
        if dialect == "clickhouse"
        else duckdb.InvalidInputException(f"Invalid Input Error: {marked}")
    )
    said = told(raised, _addressed(sql, dialect))
    assert (str(said), getattr(said, "sqlstate")) == (message, sqlstate)


#: pg_sequence_parameters raises 42P01 in constants where the relation is missing, and 42P01 in the
#: words of the OID it read where it is no sequence. The constant says no more than the choice of
#: error (REQ-2087, REQ-2167, amended 2026-12-26), and no OID makes the other raise write it.
_SEQUENCE_PARAMETERS = (
    "SELECT pg_catalog.\"pg_sequence_parameters\"('conformance.probe_sequence'::regclass::oid) AS v"
)


def _raised_on(dialect: str, message: str) -> Exception:
    """42P01 ``message`` as ``dialect`` raises it for a form: the control plane's provisa_raise, or
    an engine's marked error."""
    if dialect == "postgres":
        return _postgres("42P01", message, **_RAISED_BY_PLPGSQL)
    marked = f"{MARK} 42P01: {message}{END}"
    if dialect == "clickhouse":
        return _clickhouse(marked)
    return duckdb.InvalidInputException(f"Invalid Input Error: {marked}")


@pytest.mark.parametrize("dialect", ["postgres", "clickhouse", "duckdb"])
def test_pg_sequence_parameters_tells_its_constant_and_keeps_the_oids_words_unsaid(dialect):
    statement = _addressed(_SEQUENCE_PARAMETERS, dialect)
    constant = told(_raised_on(dialect, _MISSING), statement)
    assert (str(constant), getattr(constant, "sqlstate")) == (_MISSING, "42P01")
    of_a_row = told(_raised_on(dialect, "relation with OID 987654 does not exist"), statement)
    assert "987654" not in str(of_a_row)
    assert getattr(of_a_row, "sqlstate") == "42P01"


#: ClickHouse's refusals by name of run 51885732922, each a constant of its form.
_CLICKHOUSE_REFUSALS = [
    (
        "SELECT pg_catalog.\"timestamp\"('4713-01-01 00:00:00 BC'::timestamp without time zone,"
        " 3::integer) AS v LIMIT 1001",
        "timestamp_in() of a value outside 1900-01-01 00:00:00 .. 2299-12-31 23:59:59.999999 has"
        " no exact form on clickhouse",
    ),
    (
        "SELECT pg_catalog.\"timestamp_mi_interval\"('294276-12-31 23:59:59.999999'::timestamp"
        " without time zone, '1 day 02:03:04'::interval) AS v LIMIT 1001",
        "timestamp_mi_interval() of a timestamp past 294247-01-10 04:00:54.775806 has no exact"
        " form on clickhouse",
    ),
    (
        'SELECT pg_catalog."postgresql_fdw_validator"(\'{"",x,y}\'::text[], 12345::oid) AS v'
        " LIMIT 1001",
        "postgresql_fdw_validator of an option the catalog does not list has no form here",
    ),
    (
        "SELECT pg_catalog.\"percentile_cont\"('{0.25,0.5}'::double precision[]) WITHIN GROUP"
        " (ORDER BY c1) AS v FROM (VALUES (NULL::double precision), (NULL::double precision))"
        " AS t(c1) LIMIT 1001",
        "percentile of an array of fractions over no keys does not read this value",
    ),
]


@pytest.mark.parametrize(("sql", "message"), _CLICKHOUSE_REFUSALS)
def test_a_refusal_by_name_on_clickhouse_is_told_in_its_words(sql, message):
    marked = f"{MARK} 0A000: {message}{END}"
    said = told(_clickhouse(marked), _addressed(sql, "clickhouse"))
    assert (str(said), getattr(said, "sqlstate")) == (message, "0A000")


def test_a_duckdb_forms_raise_in_its_arguments_words_is_told_as_postgresql_raises_it():
    sql = transpile(
        "SELECT pg_catalog.\"timestamp\"('2020-01-01 00:00:00'::timestamp without time zone, "
        "7::integer) AS v",
        "duckdb",
        generated=False,
    )
    statement = _role(sql, "duckdb")
    with duckdb.connect() as connection:
        with pytest.raises(duckdb.Error) as raised:
            with source_errors(statement):
                connection.execute(sql).fetchall()
    assert str(raised.value) == "timestamp(7) precision must be between 0 and 6"
    assert getattr(raised.value, "sqlstate") == "22023"


# -- Exasol, under its websocket DBAPI's empty error ------------------------------------------------


class _Connection:
    """What pyexasol's error reads of its connection: its verbose text names the address."""

    options = {"dsn": "exasol-host.internal:8563", "user": "sys", "verbose_error": True}

    def current_schema(self) -> str:
        return ""

    def session_id(self) -> str:
        return "1885548943927279616"


def _bare_exasol(code: str, message: str) -> dbapi2.Error:
    """The websocket DBAPI's empty Error, raised from pyexasol's, as a raw cursor raises it."""
    try:
        try:
            raise ExaRequestError(_Connection(), code, message)
        except ExaRequestError as exa:
            raise dbapi2.Error() from exa
    except dbapi2.Error as empty:
        return empty


def _exasol(code: str, message: str) -> sqlalchemy.exc.DBAPIError:
    """Exasol's error as SQLAlchemy raises it over the websocket DBAPI: its own Error is empty,
    raised from pyexasol's, which has Exasol's sqlCode and text."""
    try:
        try:
            raise ExaRequestError(_Connection(), code, message)
        except ExaRequestError as exa:
            raise dbapi2.Error() from exa
    except dbapi2.Error as empty:
        wrapped = sqlalchemy.exc.DBAPIError("SELECT 1", (), empty)
        wrapped.__cause__ = empty
        return wrapped


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CAST('12.34' AS DECIMAL(18, 2)) / 0 AS v",  # its values its own
        "SELECT a / 0 AS v FROM t",  # a row's
    ],
)
@pytest.mark.parametrize("raised", [_exasol, _bare_exasol], ids=["sqlalchemy", "dbapi"])
def test_exasols_error_is_told_with_its_sqlstate_and_words(raised, sql):
    said = told(raised("22012", "data exception - division by zero"), _role(sql))
    text = str(said)
    assert "division by zero" in text
    assert getattr(said, "sqlstate") == "22012"
    assert "exasol-host" not in f"{text} {said!r}"


# -- a raise in a row's words beside one in constants under the same SQLSTATE ----------------------
# Review F1 of fix/r522-732922-1: telling the words only when the row's value made them equal the
# constant's tells whether it did.

_SLOT = 'replication slot "guess" does not exist'


def _duckdb_told(sql: str, value: str) -> tuple[str, str | None]:
    """What ``sql``'s error is told as, run by DuckDB over a table ``t`` whose one row's ``v`` is
    ``value``: the role's statement names the table, never the value."""
    statement = _role(sql, "duckdb")
    with duckdb.connect() as connection:
        connection.execute("CREATE TABLE t AS SELECT ? AS v", [value])
        with pytest.raises(duckdb.Error) as raised:
            connection.execute(sql).fetchall()
    said = told(raised.value, statement)
    return str(said), getattr(said, "sqlstate")


def test_a_constant_raise_and_a_rows_raise_under_one_sqlstate_say_the_same_whatever_the_row():
    sql = (
        "SELECT CASE WHEN random() < 0 THEN "
        f"error('{MARK} 42704: ' || 'replication slot \"guess\" does not exist' || '{END}') END AS a,"
        f" error('{MARK} 42704: replication slot \"' || v || '\" does not exist{END}') AS b FROM t"
    )
    matching, differing = _duckdb_told(sql, "guess"), _duckdb_told(sql, "other")
    assert matching == differing
    assert "guess" not in matching[0]
    assert matching[1] == "42704"


def test_a_forms_raise_on_a_role_literal_beside_one_on_a_row_says_the_same_whatever_the_row():
    """The review's probe end to end: the role's statement addressed by the meta path and written
    for DuckDB, its form inlining the role's 'guess' in a raise that never fires."""
    sql = (
        "SELECT (SELECT pg_catalog.\"pg_ls_replslotdir\"('guess'::text) FROM t AS g "
        'WHERE random() < 0 LIMIT 1) AS a, pg_catalog."pg_ls_replslotdir"(t.v) AS b FROM t'
    )
    tree, _ = address(ClientStatement(sql), _REQUEST)
    duck = transpile(tree, "duckdb", generated=False)
    matching, differing = _duckdb_told(duck, "guess"), _duckdb_told(duck, "other")
    assert matching == differing
    assert "guess" not in matching[0]
    assert matching[1] == "42704"


def test_postgresqls_own_error_in_words_the_statement_writes_is_told_by_its_condition():
    """Not raised by provisa_raise: its words may hold a row's value that equals the constant."""
    said = told(_postgres("42P01", _MISSING), _role(_CATALOG_FORM))
    assert "probe_sequence" not in str(said)
    assert getattr(said, "sqlstate") == "42P01"


def test_a_marked_raise_in_a_rows_words_on_the_control_plane_keeps_the_constants_words_unsaid():
    written = _CATALOG_FORM.replace(
        "CASE WHEN TRUE THEN",
        f"CASE WHEN _rc.relkind = 'S' THEN provisa_raise('{marked_state('42P01')}', "
        "'relation \"' || _rc.relname || '\" does not exist') WHEN TRUE THEN",
    )
    said = told(_postgres("42P01", _MISSING, **_RAISED_BY_PLPGSQL), _role(written))
    assert "probe_sequence" not in str(said)
    assert getattr(said, "sqlstate") == "42P01"


def test_a_roles_own_provisa_raise_beside_a_forms_keeps_the_forms_words_unsaid():
    """The control plane's provisa_raise drops the mark, so a role's own call of it, in a row's
    words under the form's SQLSTATE, raises an error no different from the form's."""
    written = _CATALOG_FORM.replace(
        "CASE WHEN TRUE THEN",
        "CASE WHEN _rc.relkind = 'S' THEN provisa_raise('42P01', "
        "'relation \"' || _rc.relname || '\" does not exist') WHEN TRUE THEN",
    )
    said = told(_postgres("42P01", _MISSING, **_RAISED_BY_PLPGSQL), _role(written))
    assert "probe_sequence" not in str(said)
    assert getattr(said, "sqlstate") == "42P01"


def test_a_rows_raise_whose_value_is_blank_says_the_same_as_any_other_row():
    """The message is read with its ends trimmed: a row's raise whose words end in a blank value
    writes the constant's trimmed words, so the row's leading text is compared trimmed too."""
    sql = (
        "SELECT CASE WHEN random() < 0 THEN "
        f"error('{MARK} 42704: thing: ' || '' || '{END}') END AS a,"
        f" error('{MARK} 42704: thing: ' || v || '{END}') AS b FROM t"
    )
    blank, other = _duckdb_told(sql, ""), _duckdb_told(sql, "other")
    assert blank == other
    assert blank[1] == "42704"


# -- a raise the lowered tree does not hold -------------------------------------------------------
# Review 2, B: DuckDB's regexp_count writes its 22023 raise when the statement is written, and
# regexp_substr and regexp_instr raise theirs in a Python UDF, so the lowered tree holds none of it;
# a constant in the same words must not be told for it.


@pytest.mark.parametrize("start", [0, -1])
@pytest.mark.parametrize("function", ["regexp_count", "regexp_substr", "regexp_instr"])
def test_a_raise_the_tree_does_not_hold_beside_a_constant_in_its_words_is_told_by_its_condition(
    function, start
):
    sql = (
        "SELECT (SELECT regexp_replace('a', 'a', 'b', 0, 1) FROM t AS g WHERE random() < 0 "
        f"LIMIT 1) AS a, {function}(t.s, 'a', t.n) AS b FROM t"
    )
    statement = lowered_statement(sql, "duckdb", generated=False).bound(QMARK, ())
    with duckdb.connect() as connection:
        register(connection)
        connection.execute(f"CREATE TABLE t AS SELECT 'abc' AS s, {start} AS n")
        with pytest.raises(duckdb.Error) as raised:
            connection.execute(statement.text).fetchall()
    said = told(raised.value, statement)
    assert "start" not in str(said)
    assert getattr(said, "sqlstate") == "22023"


# -- a refusal by name a cast or a Python UDF raises ------------------------------------------------
# Release 523's functions run: a form that refuses by a cast of its text to an integer, and the
# UDFs that refuse a value by name, were told by their condition.


def _run_on_duckdb(sql: str, value: str) -> tuple[str, str | None]:
    """What a client's ``sql`` over a table ``t`` whose one row's ``v`` is ``value`` is told."""
    statement = Lowered(duckdb_lowered(sql, generated=False), "duckdb").bound(QMARK, ())
    with duckdb.connect() as connection:
        register(connection)
        connection.execute("CREATE TABLE t AS SELECT ? AS v", [value])
        with pytest.raises(duckdb.Error) as raised:
            connection.execute(statement.text).fetchall()
    said = told(raised.value, statement)
    return str(said), getattr(said, "sqlstate")


@pytest.mark.parametrize(
    ("sql", "refused"),
    [
        ("SELECT hash_record(ROW(1, v)) FROM t", "hash_record"),
        ("SELECT max(v::text) FROM t", "max"),
        ("SELECT min(v::text) FROM t", "min"),
        ("SELECT to_number(v, '99G999D9') FROM t", "to_number"),
    ],
)
def test_a_refusal_by_name_over_a_row_says_the_same_whatever_the_row(sql, refused):
    for value in ("two words", "a-b", "max does not read this value"):
        assert _run_on_duckdb(sql, value) == (f"{refused} does not read this value", "0A000")


def test_a_cast_that_raises_a_rows_words_keeps_unsaid_the_constant_one_beside_it_writes():
    sql = (
        f"SELECT CASE WHEN random() < 0 THEN CAST('{MARK} 0A000: ' || 'guess does not read this "
        f"value' || '{END}' AS INT) END AS a, CAST('{MARK} 0A000: ' || v || ' does not read this "
        f"value{END}' AS INT) AS b FROM t"
    )
    matching, differing = _duckdb_told(sql, "guess"), _duckdb_told(sql, "other")
    assert matching == differing
    assert "guess" not in matching[0]
    assert matching[1] == "0A000"


def test_a_udfs_refusal_naming_a_rows_value_is_told_by_its_condition():
    sql = "SELECT provisa_en_us_key('a b', v) AS a, provisa_en_us_key('a', 'max') AS b FROM t"
    statement = _role(sql, "duckdb")
    said = set()
    for value in ("max", "other"):
        with duckdb.connect() as connection:
            register(connection)
            connection.execute("CREATE TABLE t AS SELECT ? AS v", [value])
            with pytest.raises(duckdb.Error) as raised:
                connection.execute(sql).fetchall()
        said.add(str(told(raised.value, statement)))
    assert said == {"feature not supported (SQLSTATE 0A000)"}


@pytest.mark.parametrize(
    ("opening", "words", "told_as"),
    [
        ("", "aclexplode does not read this value", "aclexplode does not read this value"),
        ("", "other does not read this value", "feature not supported (SQLSTATE 0A000)"),
        (
            "Python exception occurred while executing the UDF: ValueError: ",
            "max does not read this value",
            "max does not read this value",
        ),
        (
            "Python exception occurred while executing the UDF: ValueError: ",
            "aclexplode does not read this value",
            "feature not supported (SQLSTATE 0A000)",
        ),
    ],
)
def test_a_refusal_met_in_a_later_batch_is_told_as_one_met_in_the_first(opening, words, told_as):
    statement = _role(
        f"SELECT error('{MARK} 0A000: aclexplode does not read this value{END}'), "
        "provisa_en_us_key(v, 'max') FROM t",
        "duckdb",
    )

    def reader():
        raise OSError(f"Invalid Input Error: {opening}{MARK} 0A000: {words}{END}")
        yield

    with pytest.raises(Exception) as raised:
        next(SourceBatches(answered_batches(reader()), statement))
    assert (str(raised.value), getattr(raised.value, "sqlstate")) == (told_as, "0A000")
