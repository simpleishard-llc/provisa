# Copyright (c) 2026 Kenneth Stott
# Canary: 50aead17-0393-4444-baad-ed43ec16558c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The error of a function Provisa refuses by name, or answers with PostgreSQL's own error, is told
in its words and under its SQLSTATE, as each engine raises it: the calls of release 523's function
conformance run that were told "feature not supported (SQLSTATE 0A000)" or "a routine of the source
refused the statement" (REQ-2087, REQ-2167, amended 2026-12-26). Trino and a ClickHouse server run
theirs in tests/integration/test_function_refusals_told_on_engines.py."""

# Requirements: REQ-2087, REQ-2167

from __future__ import annotations

import duckdb
import psycopg
import pytest

from provisa.core.pg_error import END, MARK
from provisa.executor.errors import FederationError
from provisa.federation.clickhouse_runtime import _EmbeddedBackend
from provisa.federation.duckdb_pg_functions import register
from provisa.pgwire.catalog_route import CatalogRequest, address
from provisa.pgwire.client_statement import ClientStatement
from provisa.security.source_errors import source_errors, told
from provisa.transpiler.bind_style import BoundStatement
from provisa.transpiler.metadata_facts import catalog_facts
from provisa.transpiler.metadata_server_forms import RAISE_FUNCTIONS_SQL
from tests.embedded_pg import own_database
from tests.unit.pgwire.refused_by_name_calls import calls_on, statement, told_by_name


@pytest.fixture(scope="module")
def chdb():
    backend = _EmbeddedBackend()
    yield backend
    backend.close()


@pytest.mark.parametrize("sql", calls_on("clickhouse"))
def test_a_refusal_by_name_is_told_in_its_words_on_chdb(chdb, sql):
    written = statement(sql, "clickhouse")
    with pytest.raises(Exception) as raised, source_errors(written):
        chdb.query(written.text)
    assert told_by_name(raised.value, "clickhouse"), (
        f"{getattr(raised.value, 'sqlstate', None)} {raised.value}"
    )


@pytest.mark.parametrize("sql", calls_on("duckdb"))
def test_a_refusal_by_name_is_told_in_its_words_on_duckdb(sql):
    written = statement(sql, "duckdb")
    with duckdb.connect() as connection:
        register(connection)
        with pytest.raises(Exception) as raised, source_errors(written):
            connection.execute(written.text).fetchall()
    assert told_by_name(raised.value, "duckdb"), (
        f"{getattr(raised.value, 'sqlstate', None)} {raised.value}"
    )


@pytest.mark.parametrize(
    "function", ["btrecordcmp", "btrecordimagecmp", "hash_record", "hash_record_extended"]
)
def test_a_refusal_trino_raises_by_a_cast_is_told_in_its_words(function):
    """Trino's own error of the cast, as its coordinator words it."""
    (sql,) = (call for call in calls_on("trino") if f'"{function}"' in call)
    refusal = f"{function} does not read this value"
    raised = FederationError(
        "USER_ERROR",
        "INVALID_CAST_ARGUMENT",
        f"Cannot cast '{MARK} 0A000: {refusal}{END}' to INT",
        "q1",
    )
    said = told(raised, statement(sql, "trino"))
    assert (str(said), getattr(said, "sqlstate")) == (refusal, "0A000")


_REQUEST = CatalogRequest(
    role_id="reader",
    database="sales_db",
    facts=catalog_facts("reader", {1: {"SELECT"}}),
    settings={"server_version": "17.0"},
    pid=4242,
)
_SEQUENCE = "'conformance.probe_sequence'::regclass::oid"
_SEQUENCE_CALLS = (
    f"has_sequence_privilege('pg_monitor'::name, {_SEQUENCE}, 'USAGE'::text)",
    f"has_sequence_privilege('pg_monitor'::regrole::oid, {_SEQUENCE}, 'USAGE'::text)",
    f"has_sequence_privilege({_SEQUENCE}, 'USAGE'::text)",
    f"pg_sequence_parameters({_SEQUENCE})",
)


@pytest.mark.parametrize("call", _SEQUENCE_CALLS)
def test_a_sequence_functions_error_is_told_in_its_words_by_the_control_plane(
    embedded_postgres, call
):
    """Run on a real PostgreSQL holding the control plane's provisa_raise, whose RAISE drops the
    mark."""
    tree, _ = address(ClientStatement(f"SELECT pg_catalog.{call} AS v"), _REQUEST)
    written = BoundStatement(tree.sql(dialect="postgres"), (), None, lowered=tree, of_a_role=True)
    with own_database(embedded_postgres, "sequence_functions") as name:
        with psycopg.connect(embedded_postgres.dsn(name), autocommit=True) as conn:
            for made in (
                "CREATE SCHEMA meta",
                "CREATE TABLE meta.catalog_pg_class (oid oid, relname name, relnamespace oid)",
                "CREATE TABLE meta.catalog_pg_namespace (oid oid, nspname name)",
                "CREATE TABLE meta.catalog_pg_roles (oid oid, rolname name)",
                "INSERT INTO meta.catalog_pg_roles VALUES (3373, 'pg_monitor')",
                *RAISE_FUNCTIONS_SQL,
            ):
                conn.execute(made.encode())
            with pytest.raises(psycopg.Error) as raised, source_errors(written):
                conn.execute(written.text.encode())
    assert str(raised.value) == 'relation "conformance.probe_sequence" does not exist'
    assert raised.value.sqlstate == "42P01"
