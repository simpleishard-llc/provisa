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
whole, as constants, is told in those words wherever the statement reads (REQ-2087, REQ-2167); and
Exasol's error, under its websocket DBAPI's empty one, is told with its own SQLSTATE and words.
Conformance (functions) run 51885732922 of release/v0.1.0-alpha.522."""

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
from provisa.federation.clickhouse_runtime import ChdbRefused
from provisa.security.source_errors import source_errors, told
from provisa.transpiler.bind_style import BoundStatement
from provisa.transpiler.metadata_server_forms import marked_state
from provisa.transpiler.transpile import transpile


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
def test_exasols_error_is_told_with_its_sqlstate_and_words(sql):
    said = told(_exasol("22012", "data exception - division by zero"), _role(sql))
    text = str(said)
    assert "division by zero" in text
    assert getattr(said, "sqlstate") == "22012"
    assert "exasol-host" not in f"{text} {said!r}"
