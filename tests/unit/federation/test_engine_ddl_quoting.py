# Copyright (c) 2026 Kenneth Stott
# Canary: 5a2e9c17-4b8d-4f63-9e0a-1c7d3b6f8e42
#
# This source code is licensed under the Business Source License 1.1
"""No registered value reaches the PostgreSQL or ClickHouse engine's DDL unquoted, and no value
adds a setting to a connection string a DuckDB extension parses again.

A role holding source or table registration writes a source's host, port, database, user,
credentials and path, a table's schema and name and a column's name. Each site that puts one of
them into a statement is fed values built to end the literal or the identifier it sits in; the
statement must stay one statement (the engine's own grammar, through sqlglot's tokenizer for that
dialect, finds no ``;`` outside a literal) and the value must come back whole as a literal or a
name. The connection strings are read back by ports of the extensions' own parsers (the mssql
extension's TokenizeConnectionString, the firebird extension's FirebirdConnectionInfo::Parse);
tests/integration/test_duckdb_connection_string_grammar_e2e.py checks them against the real
extensions and servers.

The last tests hold every federation module to the quoting helpers: a statement text built from
an interpolated value that is not written by one of them fails.
"""

from __future__ import annotations

import ast
import contextlib
import re
import sys
import types
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

import pytest
from sqlglot.dialects.bigquery import BigQuery
from sqlglot.dialects.clickhouse import ClickHouse
from sqlglot.dialects.duckdb import DuckDB
from sqlglot.dialects.oracle import Oracle
from sqlglot.dialects.postgres import Postgres
from sqlglot.dialects.singlestore import SingleStore
from sqlglot.dialects.tsql import TSQL
from sqlglot.tokens import TokenType

import provisa.api.app  # noqa: F401 -- the API layer says whether the deployment holds many orgs, which resolving a source asks
from provisa.core.models import SourceType
from provisa.federation import clickhouse_connectors as chc
from provisa.federation import connector_duckdb as cd
from provisa.federation import pg_motherduck
from provisa.federation.clickhouse_quoting import bind_table, ch_ident, ch_lit
from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.federation.duckdb_quoting import ado_dsn, ado_value, bigquery_dsn, firebird_url
from provisa.federation.pg_quoting import pg_ident, pg_lit
from provisa.federation.file_locks import ReadersWriterGate
from provisa.federation.pg_runtime import PgFederationRuntime
from provisa.federation.sql_nodes import select_all, table_function

HOSTILE = [
    pytest.param("a'b", id="single-quote"),
    pytest.param('a"b', id="double-quote"),
    pytest.param("a;b", id="semicolon"),
    pytest.param("x')", id="quote-paren"),
    pytest.param("a\\b", id="backslash"),
    pytest.param("a\\'b", id="backslash-quote"),
    pytest.param("a\nb", id="newline"),
    pytest.param("'); DROP SCHEMA public CASCADE; --", id="stacked-literal"),
    pytest.param('"; DROP SCHEMA public CASCADE; --', id="stacked-identifier"),
]


def _source(**fields) -> Any:
    base = {
        "id": "src-1",
        "type": SourceType.postgresql,
        "host": "db.internal",
        "port": 5432,
        "database": "shop",
        "username": "reader",
        "password": "pw",
        "path": "/data/x.db",
        "base_url": None,
        "federation_hints": {},
        "mapping": {},
        "max_live_concurrency": None,
        "pool_max": 10,  # REQ-1909: a sources row always carries it
        "download_from": None,
        "schema_name": "public",
        "table_name": "orders",
        "catalog": "src_1",
        "columns": [("id", "bigint")],
    }
    return types.SimpleNamespace(**{**base, **fields})


def _tokens(sql: str, dialect: Any) -> list:
    return list(dialect().tokenize(sql))


def _one_statement(sql: str, dialect: Any, value: str) -> None:
    """``sql`` holds no statement separator outside a literal or a name, and ``value`` is whole
    in one of its literals or names, as ``dialect`` reads them."""
    tokens = _tokens(sql, dialect)
    assert not [t for t in tokens if t.token_type == TokenType.SEMICOLON], sql
    held = {t.text for t in tokens if t.token_type in (TokenType.STRING, TokenType.IDENTIFIER)}
    assert value in held, (value, sql)


def _pg_one(sql: str, value: str) -> None:
    _one_statement(sql, Postgres, value)


def _ch_one(sql: str, value: str) -> None:
    _one_statement(sql, ClickHouse, value)


# -- the helpers ---------------------------------------------------------------------------------


@pytest.mark.parametrize("value", HOSTILE)
def test_pg_lit_and_pg_ident_read_back_as_written(value):
    _pg_one(f"SELECT {pg_lit(value)} AS {pg_ident(value)}", value)


@pytest.mark.parametrize("value", HOSTILE)
def test_ch_lit_and_ch_ident_read_back_as_written(value):
    _ch_one(f"SELECT {ch_lit(value)} AS {ch_ident(value)}", value)


def test_a_name_with_a_nul_is_refused():
    with pytest.raises(ValueError):
        pg_ident("a\x00b")
    with pytest.raises(ValueError):
        ch_ident("a\x00b")


# -- PostgreSQL engine connectors (connector_duckdb.py, engine = "postgres") ----------------------

_PG_SERVER_CONNECTORS = [
    pytest.param(cd.PostgresFdwConnector, id="postgres_fdw"),
    pytest.param(cd.PgClickHouseFdwConnector, id="pg_clickhouse"),
    pytest.param(cd.MysqlFdwConnector, id="mysql_fdw"),
    pytest.param(cd.TdsFdwConnector, id="tds_fdw"),
    pytest.param(cd.OracleFdwConnector, id="oracle_fdw"),
]


@pytest.mark.parametrize("connector", _PG_SERVER_CONNECTORS)
@pytest.mark.parametrize("field", ["host", "database", "username", "password"])
@pytest.mark.parametrize("value", HOSTILE)
def test_a_pg_engine_server_value_stays_a_literal(connector, field, value):
    details = connector().details(_source(**{field: value}))
    if connector is cd.MysqlFdwConnector and field == "database":
        # mysql_fdw's server takes no database: it is the remote schema imported, a name.
        imports = [s for s in details["attach_ddl"] if s.startswith("IMPORT FOREIGN SCHEMA")]
        _pg_one(imports[0], value)
        return
    held = [s for s in details["attach_ddl"] if value in "".join(_strings(s, Postgres))]
    assert held, f"{field} is not in any statement"
    for statement in details["attach_ddl"]:
        _pg_statement(statement)
    if connector is cd.OracleFdwConnector and field in ("host", "database"):
        assert any("//" in s and value in s for s in _all_strings(details, Postgres))
    else:
        assert value in _all_strings(details, Postgres)


@pytest.mark.parametrize("connector", _PG_SERVER_CONNECTORS)
@pytest.mark.parametrize("value", HOSTILE)
def test_a_pg_engine_remote_schema_stays_a_name(connector, value):
    if connector is cd.OracleFdwConnector:
        value = value.upper()  # Oracle schema names are upper-cased
    if connector is cd.PgClickHouseFdwConnector:
        source = _source(database=value)
    else:
        source = _source(federation_hints={"schema": value})
    details = connector().details(source)
    imports = [s for s in details["attach_ddl"] if s.startswith("IMPORT FOREIGN SCHEMA")]
    assert len(imports) == 1
    _pg_one(imports[0], value)


def _strings(sql: str, dialect: Any) -> list[str]:
    return [t.text for t in _tokens(sql, dialect) if t.token_type == TokenType.STRING]


def _all_strings(details: dict, dialect: Any) -> list[str]:
    return [s for stmt in details["attach_ddl"] for s in _strings(stmt, dialect)]


def _pg_statement(sql: str) -> None:
    assert not [t for t in _tokens(sql, Postgres) if t.token_type == TokenType.SEMICOLON], sql


@pytest.mark.parametrize("value", HOSTILE)
def test_the_postgres_fdw_copy_ddl_quotes_as_the_attach_does(value):
    details = cd.PostgresFdwConnector().details(_source(password=value))
    for statement in details["server_ddl_for_copy"]:
        _pg_statement(statement)
    assert value in [s for stmt in details["server_ddl_for_copy"] for s in _strings(stmt, Postgres)]


@pytest.mark.parametrize("value", HOSTILE)
def test_a_sqlite_fdw_path_stays_a_literal(value):
    details = cd.SqliteFdwConnector().details(_source(type=SourceType.sqlite, path=f"/d/{value}"))
    server = [s for s in details["attach_ddl"] if "sqlite_fdw OPTIONS" in s]
    _pg_one(server[0], f"/d/{value}")


@pytest.mark.parametrize("value", HOSTILE)
def test_a_file_fdw_path_stays_a_literal(value):
    details = cd.FileFdwConnector().details(_source(type=SourceType.csv, path=f"/d/{value}"))
    _pg_one(f"CREATE FOREIGN TABLE t (a int) SERVER s {details['table_options']}", f"/d/{value}")


@pytest.mark.parametrize("value", HOSTILE)
def test_a_pg_duckdb_scan_path_stays_a_literal(value):
    details = cd.PgDuckdbCsvConnector().details(_source(type=SourceType.csv, path=f"/d/{value}"))
    _pg_one(f"SELECT * FROM {details['scan']} r", f"/d/{value}")


@pytest.mark.parametrize("value", HOSTILE)
def test_the_pgwire_bridge_password_stays_a_literal(value, monkeypatch):
    from provisa.federation import pgwire_endpoint, pgwire_replica

    monkeypatch.setattr(
        pgwire_replica,
        "ensure_endpoint",
        lambda source: types.SimpleNamespace(pgwire_host="127.0.0.1", pgwire_port=5999),
    )
    monkeypatch.setattr(pgwire_endpoint, "sign_in_password", lambda source: value)
    details = cd.PgFilesConnector().details(_source(type=SourceType.files, id="files-1"))
    mapping = [s for s in details["attach_ddl"] if "USER MAPPING" in s]
    _pg_one(mapping[0], value)


@pytest.mark.parametrize("value", HOSTILE)
def test_a_motherduck_synced_table_is_named_quoted(value):
    class _Cur:
        def execute(self, sql, params=None):
            pass

        def fetchone(self):
            return ("ddb$shop",)

    located = pg_motherduck._located(_Cur(), "ddb$shop", value)
    assert located is not None
    _pg_one(select_all(located).sql("postgres"), value)


# -- PostgreSQL engine runtime (pg_runtime.py) ---------------------------------------------------


class _AutocommitConnection:
    autocommit = True


class _Cur:
    connection = _AutocommitConnection()

    def __init__(self, log: list[str], fetch: Any = None) -> None:
        self._log = log
        self._fetch = fetch

    def execute(self, sql: str, params=None) -> None:
        self._log.append(sql)

    def fetchone(self):
        if "pg_namespace WHERE nspname" in self._log[-1]:
            return (1,)  # the schema is there: creating one takes a server (its lock's session)
        if "to_regclass" in self._log[-1]:
            return (None,)  # nothing imported yet
        if "pg_foreign_data_wrapper" in self._log[-1]:
            return ("postgres_fdw", None)  # REQ-2404: a server with no fetch size gets one
        return self._fetch


class _Con:
    def __init__(self, log: list[str], fetch: Any = None) -> None:
        self._log = log
        self._fetch = fetch

    def cursor(self):
        return _Cur(self._log, self._fetch)


def _pg_runtime(details: dict, log: list[str], fetch: Any = None) -> PgFederationRuntime:
    import threading

    rt = PgFederationRuntime.__new__(PgFederationRuntime)
    rt._con = _Con(log, fetch)  # type: ignore[assignment] -- a recording connection
    rt._raw_attached = set()
    rt._servers, rt._views = {}, {}
    rt._attach_gate = ReadersWriterGate()  # as __init__ sets it
    rt._dbx_lock = threading.Lock()
    rt._dbx_relations = {}
    rt._engine = types.SimpleNamespace(  # type: ignore[assignment] -- resolves to ``details``
        resolve=lambda source: types.SimpleNamespace(details=details)
    )
    return rt


@pytest.mark.parametrize("field", ["table_name", "schema_name"])
@pytest.mark.parametrize("value", HOSTILE)
def test_the_pg_live_view_names_stay_names(field, value):
    log: list[str] = []
    imported = "IMPORT FOREIGN SCHEMA public FROM SERVER fdw_src_1 INTO fdw_src_1"
    details = {"attach_ddl": [imported], "local_schema": "fdw_src_1", "server": "fdw_src_1"}
    _pg_runtime(details, log).attach_source(_source(**{field: value}))
    view = [s for s in log if s.startswith("CREATE OR REPLACE VIEW")]
    assert len(view) == 1
    _pg_statement(view[0])
    names = {t.text for t in _tokens(view[0], Postgres) if t.token_type == TokenType.IDENTIFIER}
    assert any(value in n for n in names), view[0]
    for statement in log:
        _pg_statement(statement)


@pytest.mark.parametrize("value", HOSTILE)
def test_a_file_fdw_foreign_table_and_its_columns_stay_names(value):
    log: list[str] = []
    details = cd.FileFdwConnector().details(_source(type=SourceType.csv))
    _pg_runtime(details, log).attach_source(
        _source(type=SourceType.csv, table_name=value, columns=[(value, "text")])
    )
    foreign = [s for s in log if s.startswith("CREATE FOREIGN TABLE")]
    _pg_one(foreign[0], value)
    for statement in log:
        _pg_statement(statement)


@pytest.mark.parametrize("value", HOSTILE)
def test_a_pg_duckdb_scan_column_stays_a_literal_and_a_name(value):
    relation = PgFederationRuntime._scan_relation(
        table_function("read_csv", "/d/x.csv"), _source(columns=[(value, "text")])
    )
    sql = select_all(relation).sql("postgres")
    tokens = _tokens(sql, Postgres)
    assert not [t for t in tokens if t.token_type == TokenType.SEMICOLON]
    assert value in {t.text for t in tokens if t.token_type == TokenType.STRING}
    assert value in {t.text for t in tokens if t.token_type == TokenType.IDENTIFIER}


@pytest.mark.parametrize("value", HOSTILE)
def test_a_pg_replica_table_and_its_columns_stay_names(value):
    rt = _pg_runtime({}, [])
    ddl = rt._create_table_ddl(value, value, [(value, "text"), ("id", "integer")], [value])
    _pg_one(ddl, value)


@pytest.mark.parametrize("value", HOSTILE)
def test_pg_replica_row_writes_name_their_table_and_columns_quoted(value):
    log: list[str] = []

    class _ManyCur(_Cur):
        def executemany(self, sql, rows):
            self._log.append(sql)

    rt = _pg_runtime({}, log)
    cur = _ManyCur(log)
    rt._insert_rows(cur, value, value, [value], [{value: 1}])
    rt._upsert_rows(cur, value, value, [value, "v"], [value], [{value: 1, "v": 2}])
    assert len(log) == 2
    for statement in log:
        _pg_one(statement, value)


@pytest.mark.parametrize("value", HOSTILE)
def test_a_pg_region_import_names_stay_names(value):
    log: list[str] = []
    rt = _pg_runtime({}, log, fetch=(["updatable=false"],))
    rt._region_imports = {}
    rt.ensure_materialize_attached = lambda: "provisa"
    rt.attach_region_table("eu", "postgresql://u:p@h:5432/db", value, value)
    # The options are set through psycopg2.sql (composed, not text): only the text is read here.
    text = [s for s in log if isinstance(s, str)]
    imports = [s for s in text if s.startswith("IMPORT FOREIGN SCHEMA")]
    _pg_one(imports[0], value)
    for statement in text:
        _pg_statement(statement)


@pytest.mark.parametrize("value", HOSTILE)
def test_a_pg_detach_names_the_view_quoted(value, monkeypatch):
    from provisa.federation import replica_guard

    monkeypatch.setattr(replica_guard, "pg_relation_kind", lambda cur, s, t: ("x", "v"))
    log: list[str] = []
    _pg_runtime({}, log).detach_source(_source(table_name=value))
    drops = [s for s in log if s.startswith("DROP VIEW")]
    _pg_one(drops[0], value)


# -- ClickHouse engine connectors (clickhouse_connectors.py) --------------------------------------


@pytest.mark.parametrize(
    "connector",
    [
        pytest.param(chc.ClickHousePostgresConnector, id="postgresql"),
        pytest.param(chc.ClickHouseMysqlConnector, id="mysql"),
    ],
)
@pytest.mark.parametrize("field", ["host", "database", "username", "password"])
@pytest.mark.parametrize("value", HOSTILE)
def test_a_clickhouse_database_engine_value_stays_a_literal(connector, field, value):
    (statement,) = connector().details(_source(**{field: value}))["attach_ddl"]
    held = _strings(statement, ClickHouse)
    assert not [t for t in _tokens(statement, ClickHouse) if t.token_type == TokenType.SEMICOLON]
    assert any(value in s for s in held), statement
    if field != "host":
        assert value in held


@pytest.mark.parametrize("value", HOSTILE)
def test_a_clickhouse_remote_schema_stays_a_literal(value):
    (statement,) = chc.ClickHousePostgresConnector().details(
        _source(federation_hints={"schema": value})
    )["attach_ddl"]
    _ch_one(statement, value)


@pytest.mark.parametrize("value", HOSTILE)
def test_a_clickhouse_sqlite_path_stays_a_literal(value):
    (statement,) = chc.ClickHouseSqliteConnector().details(
        _source(type=SourceType.sqlite, path=f"/d/{value}")
    )["attach_ddl"]
    _ch_one(statement, f"/d/{value}")


@pytest.mark.parametrize("value", HOSTILE)
def test_the_clickhouse_pgwire_bridge_password_stays_a_literal(value, monkeypatch):
    from provisa.federation import pgwire_endpoint, pgwire_replica

    monkeypatch.setattr(
        pgwire_replica,
        "ensure_endpoint",
        lambda source: types.SimpleNamespace(pgwire_host="127.0.0.1", pgwire_port=5999),
    )
    monkeypatch.setattr(pgwire_endpoint, "sign_in_password", lambda source: value)
    (statement,) = chc.ClickHouseFilesConnector().details(
        _source(type=SourceType.files, id="files-1")
    )["attach_ddl"]
    _ch_one(statement, value)


@pytest.mark.parametrize("field", ["host", "database", "username", "password"])
@pytest.mark.parametrize("value", HOSTILE)
def test_a_clickhouse_mongo_value_stays_a_literal_and_the_table_binds_alone(field, value):
    clause = chc.ClickHouseMongoConnector().details(
        _source(type=SourceType.mongodb, **{field: value})
    )["engine_clause"]
    bound = bind_table(clause, "orders")
    sql = f"CREATE TABLE t (id Int64) ENGINE = {bound}"
    held = _strings(sql, ClickHouse)
    assert not [t for t in _tokens(sql, ClickHouse) if t.token_type == TokenType.SEMICOLON]
    assert "orders" in held
    assert any(value in s for s in held), sql


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("s3://b/{v}.parquet", id="s3"),
        pytest.param("https://h/{v}.parquet", id="url"),
        pytest.param("/d/{v}.parquet", id="file"),
    ],
)
@pytest.mark.parametrize("value", HOSTILE)
def test_a_clickhouse_file_engine_path_stays_a_literal(path, value):
    clause = chc.ClickHouseParquetConnector().details(
        _source(type=SourceType.parquet, path=path.format(v=value))
    )["engine_clause"]
    _ch_one(f"CREATE TABLE t ENGINE = {clause}", path.format(v=value))


@pytest.mark.parametrize("value", HOSTILE)
def test_clickhouse_object_store_credentials_stay_literals(value):
    hints = {"aws_key": value, "aws_secret": value}
    for connector in (chc.ClickHouseParquetConnector(), chc.ClickHouseIcebergConnector()):
        clause = connector.details(
            _source(type=SourceType.parquet, path="s3://b/t", federation_hints=hints)
        )["engine_clause"]
        sql = f"CREATE TABLE t ENGINE = {clause}"
        assert _strings(sql, ClickHouse).count(value) == 2, sql


def test_an_access_key_with_no_secret_is_refused():
    with pytest.raises(ValueError, match="no secret"):
        chc.ClickHouseParquetConnector().details(
            _source(type=SourceType.parquet, path="s3://b/t", federation_hints={"aws_key": "k"})
        )


# -- bind_table ----------------------------------------------------------------------------------


@pytest.mark.parametrize("value", HOSTILE)
def test_bind_table_writes_the_table_as_a_literal(value):
    bound = bind_table("MongoDB('h:1', 'db', '{table}', 'u', 'p')", value)
    _ch_one(f"CREATE TABLE t (a Int64) ENGINE = {bound}", value)


def test_bind_table_leaves_a_value_holding_the_placeholder_text():
    clause = f"MongoDB('h:1', 'db', '{{table}}', 'u', {ch_lit(chr(39) + '{table}' + chr(39))})"
    bound = bind_table(clause, "orders")
    assert _strings(bound, ClickHouse) == ["h:1", "db", "orders", "u", "'{table}'"]


# -- ClickHouse engine runtime (clickhouse_runtime.py) --------------------------------------------


class _CHBackend:
    def __init__(self, rows: list | None = None) -> None:
        self.commands: list[str] = []
        self.queries: list[str] = []
        self._rows = rows or []

    def command(self, sql: str) -> None:
        self.commands.append(sql)

    def query(self, sql: str, params=None):
        self.queries.append(sql)
        return self._rows, []


def _ch_runtime(details: dict, backend: _CHBackend) -> ClickHouseFederationRuntime:
    rt = ClickHouseFederationRuntime(backend)  # type: ignore[arg-type] -- a recording backend
    rt._engine = types.SimpleNamespace(  # type: ignore[assignment] -- resolves to ``details``
        resolve=lambda source: types.SimpleNamespace(details=details)
    )
    return rt


@pytest.mark.parametrize("field", ["table_name", "schema_name"])
@pytest.mark.parametrize("value", HOSTILE)
def test_the_clickhouse_live_view_names_stay_names(field, value):
    backend = _CHBackend()
    mounted = "CREATE DATABASE ch_src_1 ENGINE = PostgreSQL('h:1', 'd', 'u', 'p')"
    details = {"attach_ddl": [mounted], "local_schema": "ch_src_1"}
    _ch_runtime(details, backend).attach_source(_source(**{field: value}))
    view = [s for s in backend.commands if s.startswith("CREATE OR REPLACE VIEW")]
    assert len(view) == 1
    names = {t.text for t in _tokens(view[0], ClickHouse) if t.token_type == TokenType.IDENTIFIER}
    assert any(value in n for n in names), view[0]
    for statement in backend.commands:
        assert not [
            t for t in _tokens(statement, ClickHouse) if t.token_type == TokenType.SEMICOLON
        ]


@pytest.mark.parametrize("value", HOSTILE)
def test_a_clickhouse_staged_table_its_columns_and_its_collection_stay_quoted(value):
    backend = _CHBackend()
    details = chc.ClickHouseMongoConnector().details(_source(type=SourceType.mongodb))
    _ch_runtime(details, backend).attach_source(
        _source(type=SourceType.mongodb, table_name=value), columns=[(value, "String")]
    )
    staged = [s for s in backend.commands if s.startswith("CREATE TABLE")]
    _ch_one(staged[0], value)
    assert value in _strings(staged[0], ClickHouse)  # the collection, bound as a literal


@pytest.mark.parametrize("value", HOSTILE)
def test_a_clickhouse_detach_names_the_view_quoted(value):
    backend = _CHBackend(rows=[("View",)])
    _ch_runtime({}, backend).detach_source(_source(table_name=value))
    _ch_one(backend.queries[0], value)
    drops = [s for s in backend.commands if s.startswith("DROP VIEW")]
    _ch_one(drops[0], value)


# -- connection strings a DuckDB extension parses again ------------------------------------------


def _ado_tokenize(cs: str) -> list[tuple[str, str]]:
    """A port of the mssql extension's TokenizeConnectionString (src/mssql_storage.cpp,
    hugr-lab/mssql-extension): ``;``-separated ``key=value``, a value in ``{...}`` with ``}}`` a
    literal ``}``, an unquoted value trimmed."""
    out: list[tuple[str, str]] = []
    n, i = len(cs), 0
    while i < n:
        while i < n and cs[i] in "; \t":
            i += 1
        if i >= n:
            break
        start = i
        while i < n and cs[i] not in "=;":
            i += 1
        if i >= n or cs[i] != "=":
            while i < n and cs[i] != ";":
                i += 1
            continue
        key = cs[start:i].strip()
        i += 1
        while i < n and cs[i] in " \t":
            i += 1
        if i < n and cs[i] == "{":
            i += 1
            value = []
            while i < n:
                if cs[i] == "}":
                    if i + 1 < n and cs[i + 1] == "}":
                        value.append("}")
                        i += 2
                        continue
                    i += 1
                    break
                value.append(cs[i])
                i += 1
            while i < n and cs[i] in " \t":
                i += 1
            if i < n and cs[i] == ";":
                i += 1
            text = "".join(value)
        else:
            start = i
            while i < n and cs[i] != ";":
                i += 1
            text = cs[start:i].strip(" \t")
            if i < n and cs[i] == ";":
                i += 1
        if key:
            out.append((key, text))
    return out


ADO_HOSTILE = [
    *HOSTILE,
    pytest.param("p;Database=other", id="adds-a-key"),
    pytest.param("{p}", id="braces"),
    pytest.param("p}}x{", id="brace-runs"),
    pytest.param(" p ", id="spaces"),
    pytest.param("p=q", id="equals"),
    pytest.param("", id="empty"),
]


@pytest.mark.parametrize("value", ADO_HOSTILE)
def test_an_ado_value_is_read_back_whole_and_adds_no_key(value):
    cs = ado_dsn(("Server", "h,1433"), ("Password", value), ("Database", "shop"))
    assert _ado_tokenize(cs) == [("Server", "h,1433"), ("Password", value), ("Database", "shop")]


def test_an_ordinary_ado_value_is_written_bare():
    assert ado_value("shop") == "shop"
    assert ado_value("Provisa_2026!") == "Provisa_2026!"


@pytest.mark.parametrize("field", ["host", "database", "username", "password"])
@pytest.mark.parametrize("value", ADO_HOSTILE)
def test_the_sql_server_attach_string_carries_each_value_whole(field, value):
    source = _source(type=SourceType.sqlserver, port=1433, **{field: value})
    attach = cd.DuckDBMssqlConnector("sqlserver").details(source)["attach"]
    (dsn,) = [t.text for t in _tokens(attach, DuckDB) if t.token_type == TokenType.STRING]
    pairs = dict(_ado_tokenize(dsn))
    assert list(pairs) == ["Server", "Database", "User Id", "Password"]
    want = {
        "host": ("Server", f"{value},1433"),
        "database": ("Database", value),
        "username": ("User Id", value),
        "password": ("Password", value),
    }[field]
    assert pairs[want[0]] == want[1].strip(" \t") or pairs[want[0]] == want[1]


@pytest.mark.parametrize("value", ADO_HOSTILE)
def test_the_entra_attach_string_carries_the_database_whole(value):
    source = _source(type=SourceType.fabric, database=value)
    attach = cd.DuckDBMssqlConnector("fabric").details(source)["attach"]
    dsns = [s for s in _strings(attach, DuckDB) if s.startswith("Server=")]
    assert dict(_ado_tokenize(dsns[0])) == {"Server": "db.internal,5432", "Database": value}


def _firebird_parse(url: str) -> dict[str, str]:
    """A port of the firebird extension's URL form (FirebirdConnectionInfo::Parse,
    src/firebird_client.cpp, flozer/duckdb-firebird): options after the first ``?``, userinfo
    before the first ``@`` split at its first ``:`` and URL-decoded (``+`` a space), host and
    path as written."""
    rest = url.removeprefix("firebird://")
    query = ""
    if "?" in rest:
        rest, query = rest.split("?", 1)
    info: dict[str, str] = {}
    if "@" in rest:
        userinfo, rest = rest.split("@", 1)
        user, _, password = userinfo.partition(":")
        info["user"], info["password"] = unquote_plus(user), unquote_plus(password)
    host, slash, path = rest.partition("/")
    if ":" in host and "]" not in host:
        name, _, port = host.rpartition(":")
        host = f"{name}/{port}"
    info["database"] = f"{host}:{slash}{path}" if host else f"{slash}{path}"
    for kv in filter(None, query.split("&")):
        key, _, val = kv.partition("=")
        info[key] = unquote_plus(val)
    return info


FIREBIRD_HOSTILE = [
    *HOSTILE,
    pytest.param("p@h:1/x", id="at"),
    pytest.param("p:q", id="colon"),
    pytest.param("p?role=RDB$ADMIN", id="adds-an-option"),
    pytest.param("p%41+q", id="percent-plus"),
    pytest.param("p&dialect=1", id="ampersand"),
]


@pytest.mark.parametrize("field", ["username", "password"])
@pytest.mark.parametrize("value", FIREBIRD_HOSTILE)
def test_a_firebird_credential_is_read_back_whole_and_adds_no_option(field, value):
    source = _source(type=SourceType.firebird, port=3050, path="/db/x.fdb", **{field: value})
    attach = cd.DuckDBFirebirdConnector().details(source)["attach"]
    (url,) = _strings(attach, DuckDB)
    info = _firebird_parse(url)
    assert set(info) == {"user", "password", "database"}
    assert info["user" if field == "username" else "password"] == value
    assert info["database"] == "db.internal/3050://db/x.fdb"


@pytest.mark.parametrize("field", ["host", "path"])
def test_a_firebird_host_or_path_with_a_question_mark_is_refused(field):
    source = _source(type=SourceType.firebird, port=3050, path="/db/x.fdb")
    setattr(source, field, getattr(source, field) + "?role=RDB$ADMIN")
    with pytest.raises(ValueError, match="cannot hold '\\?'"):
        cd.DuckDBFirebirdConnector().details(source)


def test_an_ordinary_firebird_url_is_unchanged():
    assert (
        firebird_url("provisa", "provisa", "fb", 3050, "/firebird/data/test.fdb")
        == "firebird://provisa:provisa@fb:3050//firebird/data/test.fdb"
    )


@pytest.mark.parametrize(
    "project", ["p api_endpoint=evil.example", "p\tdataset=x", "p\nx", " p", ""]
)
def test_a_bigquery_project_holding_whitespace_is_refused(project):
    with pytest.raises(ValueError, match="one word"):
        bigquery_dsn(project)
    with pytest.raises(ValueError, match="one word"):
        cd.DuckDBBigQueryConnector().details(
            _source(type=SourceType.bigquery, federation_hints={"project": project})
        )


@pytest.mark.parametrize("project", ["my-project-123", "example.com:proj", "p'x"])
def test_a_bigquery_project_is_the_one_setting(project):
    attach = cd.DuckDBBigQueryConnector().details(
        _source(type=SourceType.bigquery, federation_hints={"project": project})
    )["attach"]
    (dsn,) = _strings(attach, DuckDB)
    assert dsn == f"project={project}"
    assert dsn.split(" ") == [f"project={project}"]


# -- SQL Server: ODBC connection strings and the T-SQL warehouse's DDL ----------------------------


@pytest.mark.parametrize("field", ["host", "database", "username", "password"])
@pytest.mark.parametrize("value", ADO_HOSTILE)
async def test_the_sql_server_comment_read_carries_each_value_whole(field, value, monkeypatch):
    from provisa.federation import connector_mssql

    sent: list[str] = []

    class _Refused(Exception):
        pass

    async def _connect(*, dsn: str, timeout: int) -> None:
        del timeout
        sent.append(dsn)
        raise _Refused

    monkeypatch.setitem(sys.modules, "aioodbc", types.SimpleNamespace(connect=_connect))
    given = {"host": "h", "database": "shop", "username": "reader", "password": "pw"}
    given[field] = value
    with pytest.raises(_Refused):
        await connector_mssql.fetch_database_comment(port=1433, **given)
    assert _ado_tokenize(sent[0]) == [
        ("DRIVER", "ODBC Driver 17 for SQL Server"),
        ("SERVER", f"{given['host']},1433"),
        ("DATABASE", given["database"]),
        ("UID", given["username"]),
        ("PWD", given["password"]),
    ]


def _warehouse_connection_string(monkeypatch, server: str, database: str) -> str:
    """The connection string the warehouse runtime hands to pyodbc."""
    from provisa.federation.mssql_warehouse_runtime import MssqlWarehouseRuntime

    sent: list[str] = []

    class _Refused(Exception):
        pass

    def _connect(conn_str: str, **_options: Any) -> None:
        sent.append(conn_str)
        raise _Refused

    class _Credential:
        def get_token(self, _scope: str) -> Any:
            return types.SimpleNamespace(token="not-a-real-token")

    monkeypatch.setitem(sys.modules, "pyodbc", types.SimpleNamespace(connect=_connect))
    monkeypatch.setitem(
        sys.modules, "azure.identity", types.SimpleNamespace(DefaultAzureCredential=_Credential)
    )
    rt = MssqlWarehouseRuntime.__new__(MssqlWarehouseRuntime)
    rt._server, rt._database = server, database
    with pytest.raises(_Refused):
        rt._open()
    return sent[0]


@pytest.mark.parametrize("field", ["server", "database"])
@pytest.mark.parametrize("value", ADO_HOSTILE)
def test_the_warehouse_connection_string_carries_each_value_whole(field, value, monkeypatch):
    monkeypatch.delenv("PROVISA_MSSQL_ODBC_DRIVER", raising=False)
    given = {"server": "h", "database": "shop", field: value}
    assert _ado_tokenize(_warehouse_connection_string(monkeypatch, **given)) == [
        ("DRIVER", "ODBC Driver 18 for SQL Server"),
        ("SERVER", given["server"]),
        ("DATABASE", given["database"]),
        ("Encrypt", "yes"),
        ("TrustServerCertificate", "no"),
    ]


@pytest.mark.parametrize(
    "driver",
    [
        pytest.param("x};SERVER=evil;A={b", id="name-ends-its-braces"),
        pytest.param("/opt/x.dylib;SERVER=evil", id="path-adds-a-key"),
        pytest.param("/opt/x};SERVER=evil;A={b", id="path-with-braces"),
    ],
)
def test_the_warehouse_odbc_driver_stays_one_value(driver, monkeypatch):
    monkeypatch.setenv("PROVISA_MSSQL_ODBC_DRIVER", driver)
    assert _ado_tokenize(_warehouse_connection_string(monkeypatch, "h", "shop")) == [
        ("DRIVER", driver),
        ("SERVER", "h"),
        ("DATABASE", "shop"),
        ("Encrypt", "yes"),
        ("TrustServerCertificate", "no"),
    ]


@pytest.mark.parametrize(
    ("driver", "written"),
    [
        pytest.param(None, "{ODBC Driver 18 for SQL Server}", id="default"),
        pytest.param("ODBC Driver 17 for SQL Server", "{ODBC Driver 17 for SQL Server}", id="name"),
        pytest.param("/opt/lib/libmsodbcsql.dylib", "/opt/lib/libmsodbcsql.dylib", id="path"),
    ],
)
def test_an_ordinary_warehouse_odbc_driver_is_written_as_odbc_expects(driver, written, monkeypatch):
    """A registered name in braces, a library path bare."""
    if driver is None:
        monkeypatch.delenv("PROVISA_MSSQL_ODBC_DRIVER", raising=False)
    else:
        monkeypatch.setenv("PROVISA_MSSQL_ODBC_DRIVER", driver)
    assert _warehouse_connection_string(monkeypatch, "h", "shop") == (
        f"DRIVER={written};SERVER=h;DATABASE=shop;Encrypt=yes;TrustServerCertificate=no;"
    )


TSQL_HOSTILE = [
    *HOSTILE,
    pytest.param("a]b", id="bracket"),
    pytest.param("x] int); DROP TABLE t; --", id="stacked-bracket"),
]


def _bracketed(name: str) -> str:
    """``name`` as T-SQL delimits it: in brackets, a closing one doubled."""
    return "[" + name.replace("]", "]]") + "]"


class _TsqlCursor:
    """Records each statement; nothing it is asked for stands yet."""

    def __init__(self, log: list[str]) -> None:
        self._log = log

    def execute(self, sql: str, params: Any = None) -> None:
        del params
        self._log.append(sql)

    def fetchone(self) -> None:
        return None

    def close(self) -> None:
        pass


@pytest.mark.parametrize("value", TSQL_HOSTILE)
@pytest.mark.parametrize("standing", [[], ["other"]], ids=["created", "recreated"])
def test_a_warehouse_table_and_its_columns_stay_names(value, standing, monkeypatch):
    from provisa.federation.mssql_warehouse_runtime import MssqlWarehouseRuntime

    log: list[str] = []
    rt = MssqlWarehouseRuntime.__new__(MssqlWarehouseRuntime)
    monkeypatch.setattr(rt, "_landing", lambda: contextlib.nullcontext(_TsqlCursor(log)))
    monkeypatch.setattr(rt, "_store_parts", lambda schema, table: (schema, table))
    monkeypatch.setattr(rt, "_ensure_schema", lambda cur, schema: None)
    monkeypatch.setattr(rt, "_existing_columns", lambda cur, schema, table: standing)
    rt._reconcile(value, value, [(value, "bigint")])
    name = f"{_bracketed(value)}.{_bracketed(value)}"
    drops = [f"DROP TABLE {name}"] if standing else []
    assert log == [*drops, f"CREATE TABLE {name} ({_bracketed(value)} BIGINT)"]
    for statement in log:
        _one_statement(statement, TSQL, value)


@pytest.mark.parametrize("value", TSQL_HOSTILE)
def test_a_warehouse_replica_build_names_stay_names(value):
    from provisa.federation.replica_target_warehouse import MssqlWarehouseStoreTarget

    log: list[str] = []
    con = types.SimpleNamespace(cursor=lambda: _TsqlCursor(log), commit=lambda: None)
    target = MssqlWarehouseStoreTarget(
        lambda: con, schema=value, table="orders", columns=[(value, "bigint")], transactional=True
    )
    target._begin()
    ddl = [s for s in log if s.startswith("CREATE")]
    assert ddl == [
        f"CREATE SCHEMA {_bracketed(value)}",
        f"CREATE TABLE {_bracketed(value)}.{_bracketed(target._build)} "
        f"({_bracketed(value)} BIGINT)",
    ]
    for statement in ddl:
        _one_statement(statement, TSQL, value)


# -- other engines' names -------------------------------------------------------------------------


@pytest.mark.parametrize("value", HOSTILE)
def test_an_oracle_store_schema_stays_a_name(value, monkeypatch):
    import sqlalchemy
    from sqlalchemy.dialects import oracle

    from provisa.federation.sqlalchemy_runtime import _ensure_schema

    log: list[str] = []
    con = types.SimpleNamespace(
        dialect=oracle.dialect(), execute=lambda statement: log.append(statement.text)
    )
    absent = types.SimpleNamespace(has_schema=lambda name: False)
    monkeypatch.setattr(sqlalchemy, "inspect", lambda conn: absent)
    _ensure_schema(con, value)
    assert len(log) == 2
    for statement in log:
        _one_statement(statement, Oracle, value)


@pytest.mark.parametrize("value", HOSTILE)
def test_a_clickhouse_http_secret_name_stays_a_name(value):
    from provisa.federation.clickhouse_http_scan import secret_ddl

    sql = secret_ddl(value, "http://ch:8123", "reader", "pw")
    _one_statement(sql, DuckDB, f"_ch_{value}")


BACKTICK_HOSTILE = [
    *HOSTILE,
    pytest.param("a`b", id="backtick"),
    pytest.param("a\\`b", id="backslash-backtick"),
    pytest.param("a\\", id="trailing-backslash"),
    pytest.param("x`; DROP TABLE t; --", id="stacked-backtick"),
]


@pytest.mark.parametrize("value", BACKTICK_HOSTILE)
def test_a_bigquery_external_table_keeps_each_value_whole(value):
    from provisa.federation.bigquery_connectors import external_table_ddl

    uri = f"gs://b/{value}*"
    sql = external_table_ddl(
        "p", "d", value, {"format": "CSV", "location": uri, "connection": f"c{value}"}
    )
    # BigQuery escapes with a backslash, in a name as in a literal.
    escaped = value.replace("\\", "\\\\").replace("\n", "\\n")
    assert f"`{escaped.replace('`', chr(92) + '`')}`" in sql
    for held in (value, f"c{value}", uri):
        _one_statement(sql, BigQuery, held)


@pytest.mark.parametrize("value", BACKTICK_HOSTILE)
def test_a_singlestore_pipeline_keeps_each_value_whole(value):
    from provisa.federation import singlestore_pipeline as sp

    origin = sp.LandOrigin("parquet", f"s3://b/{value}", "parquet")
    sql = sp.file_pipeline_ddl(
        schema=value, pipeline="pl", link="ln", origin=origin, into_table="t", columns=[value]
    )
    # SingleStore doubles a backtick in a name and escapes with a backslash in a literal.
    assert f"`{value.replace('`', '``')}`.`pl`" in sql
    _one_statement(sql, SingleStore, value)
    _one_statement(sql, SingleStore, f"b/{value}")


# -- structure: every federation module writes values through a quoter -------------------------

FEDERATION = Path(cd.__file__).parent
#: What may write an interpolated value into statement text.
QUOTERS = frozenset(
    {
        "lit",
        "ident",
        "libpq_dsn",
        "libpq_value",
        "sql_literal",
        "int",
        "pg_lit",
        "pg_ident",
        "ch_lit",
        "ch_ident",
        "bind_table",
        "ado_dsn",
        "ado_value",
        "odbc_driver",
        "firebird_url",
        "bigquery_dsn",
    }
)
_SQL_TEXT = re.compile(
    r"\b(ATTACH|DETACH|CREATE|DROP|ALTER|SELECT|INSERT|UPDATE|DELETE|COPY|INSTALL|LOAD|FROM|CALL|"
    r"DESCRIBE|TYPE|SECRET|KEY_ID|ENDPOINT|REGION|SCOPE|FILEPATH|ACCOUNT|USER|PASSWORD|DATABASE|"
    r"WAREHOUSE|ROLE|TENANT_ID|CLIENT_ID|CLIENT_SECRET|CONNECTION_STRING|OPTIONS|SERVER|DRIVER|IMPORT|"
    r"ENGINE)\b"
    # ClickHouse's table and database engines: the name and its argument list.
    r"|\b(PostgreSQL|MySQL|SQLite|MongoDB|S3|URL|File|IcebergS3|DeltaLake)\("
)

#: Interpolations that are not a registered value, each read and found to be one of: statement
#: text already built through the helper (a quoted name, a clause list, a whole scan), a constant
#: of the module, or a name of the engine's own. (module, function, expression).
REVIEWED: frozenset[tuple[str, str, str]] = frozenset(
    {
        # duckdb_extensions.py: the LOAD writer's identifier nodes, written by the generator
        ("duckdb_extensions.py", "_load_extension_sql", "self.sql(node, 'this')"),
        ("duckdb_extensions.py", "_load_extension_sql", "self.sql(repository)"),
        # connector_duckdb.py
        # duckdb_runtime.py
        # connector_duckdb.py, PostgreSQL engine classes
        # pg_motherduck.py
        ("pg_motherduck.py", "_server", "clause"),  # option names from a fixed list, values bound
        ("pg_motherduck.py", "_server", "f' OPTIONS ({clause})' if clause else ''"),  # the same
        # pg_runtime.py
        ("pg_runtime.py", "_create_table_ddl", "', '.join(col_defs)"),  # pg_ident() + to_physical
        ("pg_runtime.py", "attach_source", "cols"),  # pg_ident() <column type>
        ("pg_runtime.py", "attach_source", "ft"),  # pg_ident()
        ("pg_runtime.py", "attach_source", "details['table_options']"),  # file_fdw: pg_lit()
        # clickhouse_connectors.py
        # clickhouse_runtime.py
        ("clickhouse_runtime.py", "_attach", "clause"),  # the connector's, bind_table()
        ("clickhouse_runtime.py", "_attach", "col_ddl"),  # ch_ident() <column type>
        ("clickhouse_runtime.py", "_attach", "staged"),  # ch_ident()
        ("clickhouse_runtime.py", "introspect_columns", "phys"),  # ch_ident()
        # custom_connectors.py: a template takes raw values; each placeholder is quoted by kind
        ("custom_connectors.py", "details", "_pg_options(self._table_options, fields)"),  # pg_lit
        # _clause: ch_lit() / ch_ident() / int()
        ("custom_connectors.py", "details", "_clause(self._engine_template, 'clickhouse', fields)"),
        # materialize_broker.py: table name from duckdb_tables() introspection and renamed dict
        # databricks_store.py: the writer step of ALTER COLUMN SET/UNSET TAGS and UNSET TAGS,
        # which SQLGlot reads only as a command: quoted SQLGlot nodes written for Databricks
        ("databricks_store.py", "_column_tags", "_dbx(column_node(column))"),
        ("databricks_store.py", "_column_tags", "_qualified(*parts)"),
        ("databricks_store.py", "_column_tags", "clause"),  # _set_tags_clause / _unset_tags
        ("databricks_store.py", "tag_statements", "_qualified(*parts)"),
        ("databricks_store.py", "tag_statements", "_unset_tags(tag)"),
        # snowflake_store.py: the writer step of a column's SET/UNSET TAG and an object's UNSET
        # TAG, which SQLGlot reads only as a command: quoted SQLGlot nodes written for Snowflake,
        # the object kind (TABLE/VIEW) and verb (MODIFY/ALTER) constants of the module
        ("snowflake_store.py", "_column_tag", "_sf(column_node(column))"),
        ("snowflake_store.py", "_column_tag", "clause"),  # _set_tag / _unset_tag
        ("snowflake_store.py", "_column_tag", "kind"),
        ("snowflake_store.py", "_column_tag", "qualified(parts)"),
        ("snowflake_store.py", "_column_tag", "verb"),
        ("snowflake_store.py", "_object_unset_tag", "clause"),  # _unset_tag
        ("snowflake_store.py", "_object_unset_tag", "kind"),
        ("snowflake_store.py", "_object_unset_tag", "qualified(parts)"),
        # replica_target.py: the writer step of PRIMARY KEY USING INDEX, which SQLGlot cannot
        # parse: the replica a table node written for PostgreSQL, the key _q() (pg_ident's rule)
        ("replica_target.py", "_build", "key"),
        ("replica_target.py", "_build", "replica.sql('postgres')"),
        # mssql_warehouse_runtime.py: the writer step of OPENROWSET(BULK ...), which SQLGlot
        # cannot write: the view a table node, the path and format literal nodes, for SQL Server
        ("mssql_warehouse_runtime.py", "attach_source", "_tsql(view)"),
        ("mssql_warehouse_runtime.py", "attach_source", "_tsql_lit(bulk_path)"),
        ("mssql_warehouse_runtime.py", "attach_source", "_tsql_lit(d['format'])"),
        # bigquery_runtime.py: a SQLGlot table node written for BigQuery (the writer step of DROP EXTERNAL TABLE)
        ("bigquery_runtime.py", "detach_source", "name"),
        # duckdb_quoting.py: the secret writer: TYPE and keys written by the code, values lit()
        ("duckdb_quoting.py", "secret_ddl", "', '.join(clauses)"),
        # the secret type, a keyword written by the caller
        ("duckdb_quoting.py", "secret_ddl", "kind"),
        # pg_quoting.py: the SQL/MED writers: option names written by the code, values pg_lit()
        (
            "pg_quoting.py",
            "_pg_options",
            "', '.join((key + ' ' + pg_lit(value) for key, value in options))",
        ),
        # options of pg_lit()
        ("pg_quoting.py", "fdw_server_ddl", "_pg_options(options)"),
        # an extension wrapper name written by the caller
        ("pg_quoting.py", "fdw_server_ddl", "wrapper"),
        # options of pg_lit()
        ("pg_quoting.py", "fdw_user_mapping_ddl", "_pg_options(options)"),
        # the server TYPE: empty, or TYPE and pg_lit()
        ("pg_quoting.py", "fdw_server_ddl", "typed"),
        # LIMIT TO and names of pg_ident(), or empty
        ("pg_quoting.py", "import_foreign_schema_ddl", "only"),
        # backend.py: an engine's name in an error's message, and two constant catalog names
        ("backend.py", "execute", "self.engine.name"),
        ("backend.py", "execute_sync", "self.engine.name"),
        ("backend.py", "prepare_region_ops", "CATALOG"),
        ("backend.py", "refresh_landed_views", "PROVISA_ADMIN_CATALOG"),
        # bigquery_connectors.py: the writer step of an external table's DDL (REQ-913): its name a
        # quoted table node, its connection a quoted identifier node or nothing, its format and URIs
        # literal nodes, each written for BigQuery
        ("bigquery_connectors.py", "external_table_ddl", "name"),
        ("bigquery_connectors.py", "external_table_ddl", "options[0]"),
        ("bigquery_connectors.py", "external_table_ddl", "options[1]"),
        ("bigquery_connectors.py", "external_table_ddl", "with_conn"),
        # connector_base.py: the remediation text shown to a person, never executed
        ("connector_base.py", "probe_pg_extension", "ext"),
        # mail_write.py: a refusal's message; the statement is never sent as text
        ("mail_write.py", "_insert", "table"),
        # materialize_broker.py: a constant of the module
        ("materialize_broker.py", "_with_store", "_MAT_STORE_ALIAS"),
        # mssql_warehouse_runtime.py: the table a quoted node, each column _tsql_name() <mapped type>
        ("mssql_warehouse_runtime.py", "_reconcile", "cols_ddl"),
        ("mssql_warehouse_runtime.py", "_reconcile", "fq"),
        # replica_target.py: each name through the SQLAlchemy dialect's quote_identifier, the build and
        # previous names digests of the table's
        ("replica_target.py", "_swap", "build"),
        ("replica_target.py", "_swap", "previous"),
        ("replica_target.py", "_swap", "quote(self._table)"),
        ("replica_target.py", "_swap", "replica"),
        # replica_target_warehouse.py: _ref() a quoted table node written for SQL Server, each column
        # _tsql_name() <mapped type>
        ("replica_target_warehouse.py", "_abort", "self._ref(self._build)"),
        ("replica_target_warehouse.py", "_begin", "self._ref(self._build)"),
        ("replica_target_warehouse.py", "_ddl", "cols"),
        ("replica_target_warehouse.py", "_ddl", "self._ref(table)"),
        ("replica_target_warehouse.py", "_drop", "self._ref(name)"),
        # result_sink.py: the COPY writer (REQ-913): the statement, the file as a string literal and the
        # options as COPY parameters, each a node the dialect's generator writes; the secret: a name that
        # is a constant of the module, each value _quoted() (sql_literals.sql_literal)
        ("result_sink.py", "_duckdb_copy_sql", "options"),
        ("result_sink.py", "_duckdb_copy_sql", "self.sql(node, 'file')"),
        ("result_sink.py", "_duckdb_copy_sql", "self.sql(node, 'this')"),
        ("result_sink.py", "duckdb_secret", "', '.join(parts)"),
        ("result_sink.py", "duckdb_secret", "DUCKDB_SECRET"),
        ("result_sink.py", "duckdb_secret", "_quoted(config.access_key)"),
        ("result_sink.py", "duckdb_secret", "_quoted(config.region)"),
        ("result_sink.py", "duckdb_secret", "_quoted(config.secret_key)"),
        ("result_sink.py", "duckdb_secret", "_quoted(endpoint.netloc)"),
        ("result_sink.py", "duckdb_secret", "_quoted(f's3://{config.bucket}/results/')"),
        # singlestore_pipeline.py: the writer step of LINK, PIPELINE and PROCEDURE, which SQLGlot cannot
        # parse: _qualified() and _ident() quoted nodes, _literal() and _json_literal() literal nodes,
        # each written for SingleStore; a clause list of those; the object store a constant; a column's
        # type compiled by SQLAlchemy for SingleStore
        ("singlestore_pipeline.py", "file_pipeline_ddl", "_literal(store_path(origin.location))"),
        ("singlestore_pipeline.py", "file_pipeline_ddl", "_qualified(schema, link)"),
        ("singlestore_pipeline.py", "file_pipeline_ddl", "_qualified(schema, pipeline)"),
        ("singlestore_pipeline.py", "file_pipeline_ddl", "body"),
        ("singlestore_pipeline.py", "file_pipeline_ddl", "source"),
        ("singlestore_pipeline.py", "iceberg_pipeline_ddl", "_json_literal(config)"),
        ("singlestore_pipeline.py", "iceberg_pipeline_ddl", "_json_literal(credentials)"),
        ("singlestore_pipeline.py", "iceberg_pipeline_ddl", "_literal(hints['iceberg_table_id'])"),
        ("singlestore_pipeline.py", "iceberg_pipeline_ddl", "_qualified(schema, into_table)"),
        ("singlestore_pipeline.py", "iceberg_pipeline_ddl", "_qualified(schema, pipeline)"),
        ("singlestore_pipeline.py", "iceberg_pipeline_ddl", "fields"),
        ("singlestore_pipeline.py", "kafka_pipeline_ddl", "', '.join(reads)"),
        ("singlestore_pipeline.py", "kafka_pipeline_ddl", "', '.join(sets)"),
        (
            "singlestore_pipeline.py",
            "kafka_pipeline_ddl",
            "_literal(f'{bootstrap}/{origin.location}')",
        ),
        ("singlestore_pipeline.py", "kafka_pipeline_ddl", "_literal(schema_registry)"),
        ("singlestore_pipeline.py", "kafka_pipeline_ddl", "_qualified(schema, pipeline)"),
        ("singlestore_pipeline.py", "kafka_pipeline_ddl", "_qualified(schema, procedure)"),
        ("singlestore_pipeline.py", "kafka_pipeline_ddl", "batch"),
        ("singlestore_pipeline.py", "kafka_pipeline_ddl", "cols"),
        ("singlestore_pipeline.py", "kafka_pipeline_ddl", "fields"),
        ("singlestore_pipeline.py", "kafka_pipeline_ddl", "key_match"),
        ("singlestore_pipeline.py", "kafka_pipeline_ddl", "source"),
        ("singlestore_pipeline.py", "kafka_pipeline_ddl", "target_table"),
        ("singlestore_pipeline.py", "kafka_pipeline_ddl", "upsert"),
        ("singlestore_pipeline.py", "object_store_link_ddl", "_json_literal(credentials)"),
        ("singlestore_pipeline.py", "object_store_link_ddl", "_qualified(schema, link)"),
        ("singlestore_pipeline.py", "object_store_link_ddl", "store"),
        ("singlestore_pipeline.py", "offsets_from", "_json_literal(offsets)"),
        ("singlestore_pipeline.py", "offsets_from", "_qualified(schema, pipeline)"),
        ("singlestore_pipeline.py", "s3_link_ddl", "_json_literal(config)"),
        ("singlestore_pipeline.py", "s3_link_ddl", "_json_literal(credentials)"),
        ("singlestore_pipeline.py", "s3_link_ddl", "_qualified(schema, link)"),
        # snowflake_runtime.py: a quoted SQLGlot table node written for Snowflake
        ("snowflake_runtime.py", "detach_source", "qualified(self._phys_parts(source))"),
        # sqlalchemy_runtime.py: the Oracle dialect's quote_identifier
        ("sqlalchemy_runtime.py", "_ensure_schema", "ident"),
        # trino_connectors.py: a ClickHouse catalog made again with its query condition cache off
        # (REQ-986): the name validated, each property's key written by the code and its value a Trino
        # literal, the connector a constant of the class
        ("trino_connectors.py", "post_create", "name"),
        ("trino_connectors.py", "post_create", "said"),
        ("trino_connectors.py", "post_create", "self.trino_connector"),
    }
)


def _is_quoted(value: ast.expr) -> bool:
    if isinstance(value, ast.Constant):
        return True
    if not isinstance(value, ast.Call):
        return False
    func = value.func
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    return name in QUOTERS


def _unquoted_interpolations(module: str, source: str) -> set[tuple[str, str, str]]:
    """Every value written into statement text of ``source`` by something other than a quoter:
    an f-string field, an operand of ``+`` or ``%``, an argument of ``.format``."""
    tree = ast.parse(source)
    found: set[tuple[str, str, str]] = set()

    def text_of(node: ast.expr) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(
                v.value
                for v in node.values
                if isinstance(v, ast.Constant) and isinstance(v.value, str)
            )
        return None

    def visit(node: ast.AST, function: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        values: list[ast.expr] = []
        if isinstance(node, ast.JoinedStr) and _SQL_TEXT.search(text_of(node) or ""):
            values = [v.value for v in node.values if isinstance(v, ast.FormattedValue)]
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
            sides = [node.left, node.right]
            if any(_SQL_TEXT.search(text_of(s) or "") for s in sides):
                values = [s for s in sides if text_of(s) is None]
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "format"
            and _SQL_TEXT.search(text_of(node.func.value) or "")
        ):
            values = [*node.args, *(k.value for k in node.keywords)]
        for value in values:
            if not _is_quoted(value):
                # Quotes folded to one kind: ast.unparse picks them differently across 3.12
                # patch releases (a nested f-string).
                found.add((module, function, ast.unparse(value).replace('"', "'")))
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, "<module>")
    return found


def test_the_detector_sees_each_way_a_value_is_spliced():
    spliced = """
def f(source):
    a = f"ATTACH '{source.path}' AS x"
    b = "SELECT * FROM " + source.table_name
    c = "DROP VIEW %s" % source.table_name
    d = "CREATE SCHEMA {}".format(source.schema_name)
    e = f"ATTACH {lit(source.path)} AS {ident(source.id)}"
    g = f"DRIVER={source.driver};"
    return f"no statement here: {source.id}"
"""
    assert _unquoted_interpolations("m.py", spliced) == {
        ("m.py", "f", "source.path"),
        ("m.py", "f", "source.table_name"),
        ("m.py", "f", "source.schema_name"),
        ("m.py", "f", "source.driver"),
    }


#: Interpolations not yet read. Empty, and held so: a new one is written through a quoter or added
#: to ``REVIEWED`` with what it is. (module, function, expression).
PENDING: frozenset[tuple[str, str, str]] = frozenset()

#: The modules whose statement text has been read in full: none of them may hold a PENDING entry.
READ_IN_FULL = frozenset(
    {
        "connector_duckdb.py",
        "duckdb_runtime.py",
        "pg_runtime.py",
        "pg_motherduck.py",
        "clickhouse_connectors.py",
        "clickhouse_runtime.py",
        "custom_connectors.py",
        "duckdb_quoting.py",
        "pg_quoting.py",
        "clickhouse_quoting.py",
    }
)


def _all_interpolations() -> set[tuple[str, str, str]]:
    found: set[tuple[str, str, str]] = set()
    for module in sorted(FEDERATION.glob("*.py")):
        found |= _unquoted_interpolations(module.name, module.read_text())
    return found


def test_federation_sql_is_built_through_the_quoting_helpers():
    """A new interpolation in any federation module is written with a quoter; one that is not a
    registered value is added to ``REVIEWED`` with what it is."""
    found = _all_interpolations()
    unreviewed = sorted(found - REVIEWED - PENDING)
    assert not unreviewed, "statement text built from an unquoted value:\n" + "\n".join(
        f"  {m}:{f}: {{{e}}}" for m, f, e in unreviewed
    )
    stale = sorted((REVIEWED | PENDING) - found)
    assert not stale, f"REVIEWED or PENDING names interpolations that are gone: {stale}"


def test_the_modules_read_in_full_hold_nothing_pending():
    assert not PENDING
    assert not [entry for entry in PENDING if entry[0] in READ_IN_FULL]


def test_the_engine_modules_keep_no_quoter_of_their_own():
    for module in READ_IN_FULL - {"duckdb_quoting.py", "pg_quoting.py", "clickhouse_quoting.py"}:
        tree = ast.parse((FEDERATION / module).read_text())
        own = [
            n.name
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and n.name in ("_quoted", "_sql_text", "_lit")
        ]
        assert not own, f"{module} defines {own}: use the engine's quoting module"
