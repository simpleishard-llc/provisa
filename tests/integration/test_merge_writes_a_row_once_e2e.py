# Copyright (c) 2026 Kenneth Stott
# Canary: d0624781-591e-4855-ba0b-095970938c69
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: a MERGE in which two source rows write one target row is refused on a DuckDB source as on
a PostgreSQL one (REQ-066, REQ-2001).

A real server (DuckDB engine, its own control plane) over a DuckDB file and a PostgreSQL
database. The MERGE is sent over pgwire and over HTTP, whole, where its source is a table beside
its target, and in two steps, where the source is a table of the other database."""

# Requirements: REQ-066, REQ-2001

from __future__ import annotations

import duckdb
import httpx
import psycopg
import pytest
import yaml

from tests.embedded_pg import DATABASE, PASSWORD, ROLE, start_local_postgres
from tests.helpers import config_write_grants

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_ROLE = "org_admin"
#: What a client is told of SQLSTATE 21000: Provisa's own sentence of a DuckDB source, and of a
#: PostgreSQL one, whose words of a row are not repeated, the name of the condition.
_SAID = {
    "duck": "MERGE command cannot affect row a second time",
    "pg": "cardinality violation",
}
_SEED = [(1, "one"), (2, "two"), (3, "three")]
#: Two rows of ``ref`` 1, and one that matches no row.
_STAGED = [(10, 1, "a"), (11, 1, "b"), (12, 2, "c"), (13, 9, "d")]
#: Each source, and what its tables' names start with.
_SOURCES = {"file-duck": "duck", "other-pg": "pg"}
_COLUMNS = {
    "bridge": {"id": "bigint", "org": "text"},
    "staged": {"id": "bigint", "ref": "bigint", "org": "text"},
}


def _table(source: str, name: str) -> dict:
    return {
        "source_id": source,
        "domain_id": "er",
        "schema": "er",
        "table": f"{_SOURCES[source]}_{name}",
        "columns": [
            {"name": c, "data_type": t, "visible_to": [_ROLE], "is_primary_key": c == "id"}
            for c, t in _COLUMNS[name].items()
        ],
        "write_grants": config_write_grants([_ROLE], list(_COLUMNS[name])),
    }


def _created(prefix: str) -> list[str]:
    tables = [
        f"CREATE TABLE er.{prefix}_{name} ("
        + ", ".join(f"{c} {t}{' PRIMARY KEY' if c == 'id' else ''}" for c, t in columns.items())
        + ")"
        for name, columns in _COLUMNS.items()
    ]
    staged = ", ".join(str(row) for row in _STAGED)
    return ["CREATE SCHEMA er", *tables, f"INSERT INTO er.{prefix}_staged VALUES {staged}"]


@pytest.fixture(scope="module")
def source_pg():
    pg = start_local_postgres()
    try:
        with psycopg.connect(pg.dsn(), autocommit=True) as conn:
            for statement in ("DROP SCHEMA IF EXISTS er CASCADE", *_created("pg")):
                conn.execute(statement)
        yield pg
    finally:
        pg.stop()


@pytest.fixture(scope="module")
def duck_file(tmp_path_factory):
    path = tmp_path_factory.mktemp("merge_row_once_source") / "shop.duckdb"
    with duckdb.connect(str(path)) as conn:
        for statement in _created("duck"):
            conn.execute(statement)
    return path


@pytest.fixture(scope="module")
def server(source_pg, duck_file, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    work = tmp_path_factory.mktemp("merge_row_once")
    path = work / "config.yaml"
    config = {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "er", "description": "a merge writes a row once"}],
        "roles": [],
        "sources": [
            {
                "id": "file-duck",
                "type": "duckdb",
                "path": str(duck_file),  # what the engine attaches
                "database": str(duck_file),  # what the source's own pool opens
            },
            {
                "id": "other-pg",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": source_pg.port,
                "database": DATABASE,
                "username": ROLE,
                "password": PASSWORD,
            },
        ],
        "tables": [_table(s, name) for s in _SOURCES for name in _COLUMNS],
    }
    path.write_text(yaml.safe_dump(config))
    srv = IsolatedServer(
        "merge_row_once",
        engine="duckdb",
        config=str(path),
        control_plane="own",
        enable_pgwire=True,
        materialize_store_url=f"duckdb:///{work / 'store.duckdb'}",
    )
    srv.start(timeout=240)
    try:
        yield srv
    finally:
        srv.stop_process()


def _sent(srv, sql: str) -> int:
    with psycopg.connect(
        host="127.0.0.1",
        port=srv.pgwire_port,
        user=_ROLE,
        password="provisa",
        dbname="provisa",
        autocommit=True,
        connect_timeout=30,
    ) as conn:
        return conn.execute(sql).rowcount


@pytest.fixture(params=["duck", "pg"])
def target(request, server):
    """What a bridge's name starts with, its rows seeded."""
    table = f"er.{request.param}_bridge"
    _sent(server, f"DELETE FROM {table}")
    values = ", ".join(str(row) for row in _SEED)
    _sent(server, f"INSERT INTO {table} (id, org) VALUES {values}")
    return request.param


def _rows(srv, target: str) -> list[tuple]:
    with psycopg.connect(
        host="127.0.0.1",
        port=srv.pgwire_port,
        user=_ROLE,
        password="provisa",
        dbname="provisa",
        autocommit=True,
        connect_timeout=30,
    ) as conn:
        return conn.execute(f"SELECT id, org FROM er.{target}_bridge ORDER BY id").fetchall()


def _merge(target: str, source: str, matched: str = "WHEN MATCHED") -> str:
    return (
        f"MERGE INTO er.{target}_bridge AS t USING (SELECT s.ref, s.org FROM er.{source}_staged "
        f"AS s) AS s ON t.id = s.ref {matched} THEN UPDATE SET org = s.org "
        "WHEN NOT MATCHED THEN INSERT (id, org) VALUES (s.ref, s.org)"
    )


@pytest.mark.parametrize("source", ["duck", "pg"])
def test_a_second_source_row_for_one_row_is_refused_over_pgwire(server, target, source):
    with pytest.raises(psycopg.errors.CardinalityViolation, match=_SAID[target]):
        _sent(server, _merge(target, source))
    assert _rows(server, target) == _SEED


@pytest.mark.parametrize("source", ["duck", "pg"])
def test_a_second_source_row_for_one_row_is_refused_over_http(server, target, source):
    answer = httpx.post(
        f"{server.base_url}/data/sql",
        json={"sql": _merge(target, source), "role": _ROLE},
        timeout=server.request_timeout + 10,
    )
    assert answer.status_code >= 400
    assert _SAID[target] in answer.text
    assert _rows(server, target) == _SEED


@pytest.mark.parametrize("source", ["duck", "pg"])
def test_one_source_row_for_each_row_is_written(server, target, source):
    sql = _merge(target, source, "WHEN MATCHED AND s.org <> 'b'")
    assert _sent(server, sql) == 3
    assert _rows(server, target) == [(1, "a"), (2, "c"), (3, "three"), (9, "d")]
