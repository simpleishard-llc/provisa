# Copyright (c) 2026 Kenneth Stott
# Canary: c40d6b7e-2f95-4813-9ab7-5e1d83f0a26c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: SPARQL's hash functions and ENCODE_FOR_URI on each engine that is not DuckDB or
PostgreSQL (REQ-2135): the texts of tests/unit/text_digest_values.py, each function written as
Provisa writes it for the engine and run there. One answer everywhere, or a refusal by name; the
functions each engine refuses are stated. tests/unit/test_text_digests.py is DuckDB's and
PostgreSQL's."""

# Requirements: REQ-2135

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

import pytest

from tests.integration.engine_psycopg2_reads import once_up
from tests.unit.text_digest_values import TEXTS, refused_and_wrong

pytestmark = [pytest.mark.integration]

_TABLE = "provisa_digest_texts"


@pytest.mark.requires_trino
def test_on_trino(trino_conn):
    def run(sql: str) -> list[tuple]:
        cursor = trino_conn.cursor()
        cursor.execute(sql)
        return [tuple(row) for row in cursor.fetchall()]

    assert refused_and_wrong(run, "trino") == (["SHA384"], {})


@pytest.mark.requires_clickhouse
def test_on_clickhouse():
    import clickhouse_connect

    client = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
    )
    run = lambda sql: [tuple(row) for row in client.query(sql).result_rows]  # noqa: E731
    assert refused_and_wrong(run, "clickhouse", "clickhouse-server") == ([], {})


def _pg_wire(port: str, dbname: str, user: str) -> Callable[[str], list[tuple]]:
    import psycopg2

    conn = once_up(
        lambda: psycopg2.connect(
            host="localhost", port=int(os.environ[port]), dbname=dbname, user=user, password=user
        )
    )
    conn.autocommit = True

    def run(sql: str) -> list[tuple]:
        with conn.cursor() as cursor:
            cursor.execute(sql)
            return cursor.fetchall()

    return run


@pytest.mark.requires_yugabytedb
def test_on_yugabytedb():
    run = _pg_wire("YUGABYTEDB_PORT", "yugabyte", "yugabyte")
    assert refused_and_wrong(run, "postgres", "yugabytedb") == (["SHA1"], {})


@pytest.mark.requires_greenplum
def test_on_greenplum():
    run = _pg_wire("GREENPLUM_PORT", "postgres", "gpadmin")
    refused = ["SHA1", "SHA256", "SHA384", "SHA512"]
    assert refused_and_wrong(run, "postgres", "greenplum") == (refused, {})


@pytest.mark.requires_cockroachdb
def test_on_cockroachdb():
    run = _pg_wire("COCKROACHDB_PORT", "defaultdb", "root")
    assert refused_and_wrong(run, "postgres", "cockroachdb") == ([], {})


#: Each MySQL product: its port, database and password.
_MYSQLS = [
    pytest.param("mysql", "MYSQL_PORT", "provisa", "provisa", marks=pytest.mark.requires_mysql),
    pytest.param(
        "mariadb", "MARIADB_PORT", "provisa", "provisa", marks=pytest.mark.requires_mariadb
    ),
    pytest.param("tidb", "TIDB_PORT", "test", "", marks=pytest.mark.requires_tidb),
]


@pytest.mark.parametrize(("product", "port", "database", "password"), _MYSQLS)
def test_on_the_mysql_family(product, port, database, password):
    """Read from a column: of utf8mb4, and of latin1, whose bytes are not the text's UTF-8."""
    import pymysql

    conn: Any = pymysql.connect(
        host="localhost",
        port=int(os.environ[port]),
        user="root",
        password=password,
        database=database,
        charset="utf8mb4",
        autocommit=True,
    )

    def run(sql: str) -> list[tuple]:
        with conn.cursor() as cursor:
            cursor.execute(sql)
            return list(cursor.fetchall())

    try:
        for charset, texts in (("utf8mb4", (*TEXTS, None)), ("latin1", ("é", "a b", "", None))):
            run(f"DROP TABLE IF EXISTS {_TABLE}")
            run(f"CREATE TABLE {_TABLE} (k INT, v VARCHAR(200) CHARACTER SET {charset})")
            with conn.cursor() as cursor:
                cursor.executemany(f"INSERT INTO {_TABLE} VALUES (%s, %s)", list(enumerate(texts)))
            answered = refused_and_wrong(run, "mysql", product, texts, _TABLE)
            assert answered == (["ENCODE_FOR_URI"], {}), charset
    finally:
        run(f"DROP TABLE IF EXISTS {_TABLE}")
        conn.close()


@pytest.mark.requires_sqlserver
def test_on_sql_server():
    """Read from an nvarchar column, which holds the text as UTF-16."""
    import pyodbc

    conn = pyodbc.connect(
        "DRIVER={ODBC Driver 18 for SQL Server};"
        f"SERVER=localhost,{os.environ['SQLSERVER_PORT']};DATABASE=master;"
        "UID=sa;PWD=Provisa_2026!;Encrypt=yes;TrustServerCertificate=yes",
        autocommit=True,
    )
    texts = (*TEXTS, None)
    try:
        conn.execute(f"DROP TABLE IF EXISTS {_TABLE}")
        conn.execute(f"CREATE TABLE {_TABLE} (k INT, v NVARCHAR(200))")
        for k, text in enumerate(texts):
            conn.execute(f"INSERT INTO {_TABLE} VALUES (?, ?)", k, text)
        run = lambda sql: [tuple(row) for row in conn.execute(sql).fetchall()]  # noqa: E731
        answered = refused_and_wrong(run, "tsql", "mssql", texts, _TABLE)
        assert answered == (["SHA384", "ENCODE_FOR_URI"], {})
    finally:
        conn.execute(f"DROP TABLE IF EXISTS {_TABLE}")
        conn.close()
