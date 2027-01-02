# Copyright (c) 2026 Kenneth Stott
# Canary: 2e7c91d4-6a35-4f08-9b1d-c45fa80e7316
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a caller's statement calls, judged by the engine that ships it (REQ-001, REQ-870): a
function that reads or acts on the engine is refused by name in any spelling, and a value written
as a literal is no call."""

# Requirements: REQ-001, REQ-870

from __future__ import annotations

import pytest
import sqlglot

from provisa.compiler.called_functions import commands_of, refused_calls, server_calls
from provisa.compiler.sql_validator import READ
from provisa.pgwire.catalog_data import _KNOWN_SETTINGS
from provisa.transpiler.server_functions import (
    ACTS_WHERE_SENT,
    CLICKHOUSE_SERVER,
    CLICKHOUSE_SERVER_TABLES,
    DUCKDB_SERVER,
    SESSION_SETTINGS,
)

_NONE = commands_of((), ())
_ENGINES = ("duckdb", "postgres", "clickhouse")


def _said(sql: str, dialect: str, commands=_NONE, **told) -> list[str]:
    tree = sqlglot.parse_one(sql, read=READ)
    refused = refused_calls(tree, commands, lambda: dialect, **told)
    return [f"{v.code} {v.message}" for v in refused]


def _spellings(name: str) -> list[str]:
    mixed = "".join(c.upper() if i % 2 else c for i, c in enumerate(name))
    return [f'"{name}"', f'"{mixed}"', f'"{name.upper()}"', f'public."{name}"', f'main."{name}"']


_PLACES = (
    "SELECT {f}('a') AS v",
    "SELECT {f}() AS v FROM sales.orders",
    "SELECT length({f}('a', 1)) AS v FROM sales.orders",
    "SELECT id FROM sales.orders WHERE id IN (SELECT {f}('a'))",
)
#: Where a name of another schema is a table's, which V006 judges.
_RELATION_PLACES = (
    "SELECT * FROM {f}('a')",
    "SELECT o.id FROM sales.orders o, LATERAL {f}(o.region) AS f",
)
_OWN = [
    *(("duckdb", name) for name in sorted(DUCKDB_SERVER)),
    *(("clickhouse", name) for name in sorted(CLICKHOUSE_SERVER | CLICKHOUSE_SERVER_TABLES)),
    *((engine, name) for engine in _ENGINES for name in sorted(ACTS_WHERE_SENT)),
]


@pytest.mark.parametrize(("engine", "name"), _OWN)
def test_a_function_that_reads_or_acts_on_the_engine_is_refused(engine, name):
    for place in (*_PLACES, *_RELATION_PLACES):
        for call in _spellings(name):
            if place in _RELATION_PLACES and call.startswith("public."):
                continue
            said = _said(place.format(f=call), engine)
            assert any(v.startswith(f"V007 Function '{name}'") for v in said), (place, call, said)


def test_an_unquoted_name_is_refused_as_the_quoted_one():
    for sql, engine, name in (
        ("SELECT hostName()", "clickhouse", "hostname"),
        ("SELECT GETSERVERSETTING('max_connections')", "clickhouse", "getserversetting"),
        ("SELECT Write_Log('x')", "duckdb", "write_log"),
        ("SELECT pg_catalog.TXID_CURRENT() FROM sales.orders", "postgres", "txid_current"),
    ):
        assert any(f"V007 Function '{name}'" in v for v in _said(sql, engine)), sql


def test_a_command_of_that_name_is_the_command():
    command = {
        "name": "sleep",
        "function_name": "sleep",
        "schema_name": "public",
        "kind": "query",
        "impl_kind": "source_procedure",
    }
    commands = commands_of([command], [command])
    assert _said("SELECT sleep(id) FROM sales.orders", "clickhouse", commands) == []
    unassigned = commands_of([command], [])
    (said,) = _said("SELECT sleep(id) FROM sales.orders", "clickhouse", unassigned)
    assert said.startswith("V009 Function 'sleep' is not served")


@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize(
    "call",
    [
        "current_setting('temp_directory')",
        "current_setting('data_directory', true)",
        "\"current_setting\"('s3_secret_access_key')",
        "pg_catalog.current_setting('config_file')",
        "current_setting('temp_' || 'directory')",
        "current_setting(region)",
        "current_setting(setting_name := 'temp_directory')",
        "current_setting('is_superuser')",
        "current_setting()",
    ],
)
def test_a_setting_of_the_server_is_refused(engine, call):
    for sql in (f"SELECT {call} AS c", f"SELECT {call} AS c FROM sales.orders"):
        assert any("V007 Function 'current_setting'" in v for v in _said(sql, engine)), sql


@pytest.mark.parametrize("engine", _ENGINES)
def test_a_setting_of_the_session_is_told(engine):
    for name in (*SESSION_SETTINGS, "TimeZone", "provisa.region"):
        assert _said(f"SELECT current_setting('{name}') AS c", engine) == []
    assert _said("SELECT current_setting('timezone'::text, true) AS c", engine) == []


def test_the_sessions_settings_are_ones_pgwire_answers_and_its_role():
    of_the_server = {"is_superuser", "session_authorization", "in_hot_standby"}
    assert SESSION_SETTINGS == set(_KNOWN_SETTINGS) - of_the_server | {"role"}


def test_a_catalog_statement_calls_provisas_form_of_what_postgresql_ships():
    for sql in (
        "SELECT current_setting('x'), txid_current() FROM sales.orders",
        "SELECT pg_catalog.setseed(0.5) AS v",
    ):
        assert _said(sql, "duckdb", of_the_catalog=True) == []
    # It has no form of this one, which a governed table's source would run.
    said = _said("SELECT setseed(0.5) FROM sales.orders", "duckdb", of_the_catalog=True)
    assert any(v.startswith("V007 Function 'setseed'") for v in said), said
    said = _said("SELECT write_log('x') FROM pg_catalog.pg_class", "duckdb", of_the_catalog=True)
    assert any(v.startswith("V007 Function 'write_log'") for v in said), said


@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize(
    "value",
    [
        "{'a': 1}",
        "{'a': 1}.a",
        "MAP {'a': 1}",
        "MAP {1: 'x'}",
        "{'a': {'b': [1, 2]}}",
        "[{'a': 1}, {'a': 2}]",
        "{'a': lower('X')}",
    ],
)
def test_a_literal_is_no_call(engine, value):
    assert _said(f"SELECT {value} AS c", engine) == []
    assert _said(f"SELECT s.c FROM (SELECT {value} AS c) s", engine) == []
    assert _said(f"SELECT {value} AS c FROM sales.orders", engine) == []


def test_a_call_in_a_literal_is_judged():
    (said,) = _said("SELECT {'a': hidden_up(id)} AS c FROM sales.orders", "duckdb")
    assert said.startswith("V009 Function 'hidden_up'")


def test_an_empty_struct_is_a_value_where_the_engine_answers_it():
    for engine in ("duckdb", "clickhouse"):
        assert _said("SELECT {} AS c", engine) == []
        assert _said("WITH q AS (SELECT {} AS a) SELECT a FROM q", engine) == []
    for sql, engine in (
        ("SELECT {} AS c", "postgres"),
        ("SELECT {} AS c FROM sales.orders", "duckdb"),
        ("SELECT struct() AS c FROM sales.orders", "duckdb"),
        ("SELECT struct(id) AS c FROM sales.orders", "duckdb"),
        ('SELECT "struct"(id) AS c FROM sales.orders', "duckdb"),
        ("SELECT public.struct(id) AS c FROM sales.orders", "duckdb"),
    ):
        (said,) = _said(sql, engine)
        assert said.startswith("V009 Function"), (sql, said)


@pytest.mark.parametrize("name", ["url", "remote", "numbers", "stats"])
def test_a_relation_of_the_model_is_not_judged_by_a_functions_name(name):
    for engine in ("duckdb", "clickhouse"):
        sql = f"SELECT id FROM sales.{name}(as_recorded => '2026-10-04T23:00:00')"
        assert not any(v.startswith("V007") for v in _said(sql, engine)), (name, engine)


@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize(
    "call",
    [
        "pg_advisory_lock(1)",
        "pg_catalog.pg_advisory_lock(1)",
        "pg_try_advisory_xact_lock_shared(1)",
        "pg_terminate_backend(1)",
        '"pg_cancel_backend"(1)',
        "inet_server_addr()",
    ],
)
def test_a_function_that_acts_on_the_server_is_refused_with_no_table(engine, call):
    for sql in (f"SELECT {call}", f"SELECT 1 FROM generate_series(1, 2) WHERE {call} IS NULL"):
        assert any(v.startswith("V007") for v in _said(sql, engine)), sql
        assert _said(sql, engine, of_the_catalog=True) == [], sql


@pytest.mark.parametrize(
    "call", ["user()", '"user"()', "current_user", "session_user", "CURRENT_USER", "session_user()"]
)
def test_clickhouse_tells_no_login(call):
    for sql in (f"SELECT {call}", f"SELECT {call} FROM sales.orders"):
        assert any(v.startswith("V007") for v in _said(sql, "clickhouse")), sql
        assert _said(sql, "clickhouse", of_the_catalog=True) == [], sql


def _of_the_model(sql: str, *dialects: str, commands=_NONE) -> list[str]:
    tree = sqlglot.parse_one(sql, read=READ)
    return [f"{v.code} {v.message}" for v in server_calls(tree, commands, dialects)]


@pytest.mark.parametrize(("engine", "name"), _OWN)
def test_what_the_model_calls_of_its_server_is_refused(engine, name):
    for place in (*_PLACES, *_RELATION_PLACES):
        said = _of_the_model(place.format(f=f'"{name}"'), engine)
        assert any(v.startswith(f"V007 Function '{name}'") for v in said), (place, said)


def test_what_the_model_calls_is_judged_by_each_server_it_reads():
    sql = """SELECT length("file"('/etc/passwd')) AS v FROM sales.orders"""
    assert _of_the_model(sql, "duckdb") == []
    assert _of_the_model(sql, "duckdb", "clickhouse") != []


@pytest.mark.parametrize("engine", _ENGINES)
def test_any_other_function_is_the_models_to_call(engine):
    for sql in (
        "SELECT public.twice(o.id) FROM sales.orders o",
        "SELECT lower(o.region), count(*) FROM sales.orders o GROUP BY 1",
        "SELECT o.id FROM sales.orders o WHERE o.region = current_setting('provisa.region')",
    ):
        assert _of_the_model(sql, engine) == [], sql


def test_a_command_the_model_calls_is_the_command():
    command = {"name": "sleep", "function_name": "sleep", "schema_name": "public", "kind": "query"}
    sql = "SELECT sleep(id) FROM sales.orders"
    assert _of_the_model(sql, "clickhouse", commands=commands_of([command], ())) == []
    assert _of_the_model(sql, "clickhouse") != []
