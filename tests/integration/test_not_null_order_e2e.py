# Copyright (c) 2026 Kenneth Stott
# Canary: c1d7f2a8-94be-4b06-a3de-6e58b07f3c19
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: an ordered, limited read of SQL Server and of MariaDB (the MySQL family) follows the key's
index where the source declares the key NOT NULL, and every order answers PostgreSQL's rows, a null
last ascending and first descending (REQ-2404).

A real isolated server reads each source DIRECT. What it sent, and how SQL Server ran it, are read
back from the source: SQL Server's cached plans, MariaDB's general log. Both are heavy-marked
services, up for one test at a time, so the whole flow is one test."""

# Requirements: REQ-2404

from __future__ import annotations

import os
import time
from xml.etree import ElementTree

import httpx
import pytest
import yaml

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_sqlserver,
    pytest.mark.requires_mariadb,
]

_ROLE = "org_admin"
_TRIPS, _ZONES = "nn_trips", "nn_zones"
#: Each trip: its id, its zone (two of three have no row in the zones), its note (a third is null).
_SEED = [(n, n % 30, None if n % 3 == 0 else f"n{n:04}") for n in range(1, 1001)]
_ZONE_IDS = list(range(10))
_PLAN = "{http://schemas.microsoft.com/sqlserver/2004/07/showplan}"


def _sqlserver():
    import pyodbc

    return pyodbc.connect(
        "DRIVER={ODBC Driver 18 for SQL Server};"
        f"SERVER=localhost,{os.environ['SQLSERVER_PORT']};DATABASE=master;"
        "UID=sa;PWD=Provisa_2026!;TrustServerCertificate=yes",
        autocommit=True,
    )


def _mariadb():
    import pymysql

    return pymysql.connect(
        host="localhost",
        port=int(os.environ["MARIADB_PORT"]),
        user="root",
        password="provisa",
        database="provisa",
        autocommit=True,
    )


def _seed(con, mark: str) -> None:
    cur = con.cursor()
    for table in (_TRIPS, _ZONES):
        cur.execute(f"DROP TABLE IF EXISTS {table}")
    cur.execute(
        f"CREATE TABLE {_TRIPS} (id INT NOT NULL PRIMARY KEY, zone INT NOT NULL, note VARCHAR(20) NULL)"
    )
    cur.execute(f"CREATE TABLE {_ZONES} (id INT NOT NULL PRIMARY KEY)")
    cur.executemany(f"INSERT INTO {_TRIPS} VALUES ({mark}, {mark}, {mark})", _SEED)
    cur.executemany(f"INSERT INTO {_ZONES} VALUES ({mark})", [(z,) for z in _ZONE_IDS])


def _config() -> dict:
    sources = {
        "ms": ("sqlserver", "SQLSERVER_PORT", "master", "sa", "Provisa_2026!", "dbo"),
        "maria": ("mariadb", "MARIADB_PORT", "provisa", "root", "provisa", "provisa"),
    }

    def table(sid: str, name: str, columns: dict[str, str]) -> dict:
        return {
            "source_id": sid,
            "domain_id": sid,
            "schema": sources[sid][5],
            "table": name,
            "alias": f"{sid}_{name}",
            "columns": [
                {"name": c, "data_type": t, "is_primary_key": c == "id", "visible_to": [_ROLE]}
                for c, t in columns.items()
            ],
        }

    return {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": sid, "description": sid} for sid in sources],
        "roles": [],
        "sources": [
            {
                "id": sid,
                "type": kind,
                "host": "localhost",
                "port": int(os.environ[port]),
                "database": database,
                "username": user,
                "password": password,
                # Never served from a copy for being busy: each read is the source's own.
                "replicate": -1,
                # No cache_ttl, though DuckDB reaches MariaDB only by a copy: a read MariaDB answers
                # itself is not refused for a copy it never reads (REQ-1661).
                # The test SQL Server's certificate is self-signed: trusted by declaration.
                **(
                    {"federation_hints": {"trust_server_certificate": "true"}}
                    if kind == "sqlserver"
                    else {}
                ),
            }
            for sid, (kind, port, database, user, password, _schema) in sources.items()
        ],
        "tables": [
            made
            for sid in sources
            for made in (
                table(sid, _TRIPS, {"id": "integer", "zone": "integer", "note": "varchar"}),
                table(sid, _ZONES, {"id": "integer"}),
            )
        ],
        # A join is answered only where a relationship approves it.
        "relationships": [
            {
                "id": f"{sid}-trip-zone",
                "source_table_id": f"{sid}_{_TRIPS}",
                "target_table_id": f"{sid}_{_ZONES}",
                "source_column": "zone",
                "target_column": "id",
                "cardinality": "many-to-one",
            }
            for sid in sources
        ],
    }


def _sql(server, sql: str) -> list[tuple]:
    answer = httpx.post(
        f"{server.base_url}/data/sql",
        json={"sql": sql},
        headers={"X-Provisa-Role": _ROLE},
        timeout=server.request_timeout + 30,
    )
    assert answer.status_code == 200, f"{sql}: {answer.text}\n{server.dump_stderr_debug()[-6000:]}"
    return [tuple(row.values()) for row in answer.json()["data"]["sql"]]


def _graphql(server, field: str, arguments: str) -> list[tuple]:
    answer = httpx.post(
        f"{server.base_url}/data/graphql",
        json={"query": f"{{ {field}({arguments}) {{ id note }} }}"},
        headers={"X-Provisa-Role": _ROLE},
        timeout=server.request_timeout + 30,
    )
    payload = answer.json()
    assert answer.status_code == 200 and "errors" not in payload, answer.text
    return [tuple(row.values()) for row in payload["data"][field]]


def _ran_on_sqlserver(con) -> tuple[str, ElementTree.Element]:
    """The last ordered statement naming the trips SQL Server ran for the server, and its plan."""
    row = con.execute(
        "SELECT TOP 1 t.text, CAST(p.query_plan AS NVARCHAR(MAX))"
        " FROM sys.dm_exec_query_stats AS s"
        " CROSS APPLY sys.dm_exec_sql_text(s.sql_handle) AS t"
        " CROSS APPLY sys.dm_exec_query_plan(s.plan_handle) AS p"
        f" WHERE t.text LIKE '%SELECT%{_TRIPS}%ORDER BY%' AND t.text NOT LIKE '%dm_exec%'"
        " ORDER BY s.last_execution_time DESC"
    ).fetchone()
    assert row is not None, "SQL Server ran no ordered statement naming the trips"
    return row[0], ElementTree.fromstring(row[1])


def _ran_on_mariadb(con) -> tuple[str, str]:
    """The last ordered statement naming the trips MariaDB was sent, and how it runs it."""
    cur = con.cursor()
    cur.execute(
        "SELECT argument FROM mysql.general_log WHERE thread_id <> CONNECTION_ID()"
        " AND command_type IN ('Query', 'Execute') AND argument LIKE %s"
        " ORDER BY event_time DESC LIMIT 1",
        (f"%SELECT%{_TRIPS}%ORDER BY%",),
    )
    row = cur.fetchone()
    assert row is not None, "MariaDB was sent no ordered statement naming the trips"
    (sent,) = row
    sent = sent.decode() if isinstance(sent, bytes) else sent
    cur.execute(f"EXPLAIN {sent}")
    return sent, str(cur.fetchall())


def _sorted(rows, *, key, desc: bool, limit: int) -> list[tuple]:
    """``rows`` in PostgreSQL's order of ``key``, its nulls the largest, then by id."""
    by_id = sorted(rows, key=lambda r: r[0])
    held = sorted((r for r in by_id if key(r) is not None), key=key, reverse=desc)
    nulls = [r for r in by_id if key(r) is None]
    return (nulls + held if desc else held + nulls)[:limit]


def test_a_not_null_key_is_read_by_its_index_and_every_order_is_postgresql_s(tmp_path):
    from tests.integration.isolated_server import IsolatedServer

    ms, maria = _sqlserver(), _mariadb()
    _seed(ms, "?")
    _seed(maria, "%s")
    log = maria.cursor()
    log.execute("SET GLOBAL log_output = 'TABLE'")
    log.execute("SET GLOBAL general_log = 'ON'")
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(_config()))
    server = IsolatedServer(
        "not_null_order_e2e", engine="duckdb", config=str(path), control_plane="own"
    )
    server.start(timeout=300)
    ran = {"ms": lambda: _ran_on_sqlserver(ms), "maria": lambda: _ran_on_mariadb(maria)}
    plain = [(n, note) for n, _zone, note in _SEED]
    try:
        for sid in ran:
            trips, zones = f"{sid}.{sid}_{_TRIPS}", f"{sid}.{sid}_{_ZONES}"

            def limited(way: str, trips: str = trips) -> list[tuple]:
                return _sql(server, f"SELECT id, note FROM {trips} ORDER BY id {way} LIMIT 5")

            # What the source says of its columns is read after the start, no one waiting for it.
            deadline = time.monotonic() + 120
            while True:
                assert limited("ASC") == plain[:5]
                if "IS NULL" not in ran[sid]()[0]:
                    break
                assert time.monotonic() < deadline, f"{ran[sid]()[0]}\n{server.dump_stderr_debug()[-6000:]}"  # fmt: skip
                time.sleep(1)

            field = f"{sid}NnTrips"  # the name GraphQL gives the table's alias
            reads = [
                (lambda: limited("DESC"), plain[::-1][:5]),
                (lambda f=field: _graphql(server, f, "order_by: {id: asc}, limit: 5"), plain[:5]),
                (
                    lambda f=field: _graphql(server, f, "order_by: {id: desc}, limit: 5"),
                    plain[::-1][:5],
                ),
            ]
            for read, expected in reads:
                assert read() == expected
                sent, plan = ran[sid]()
                assert "IS NULL" not in sent, sent
                if isinstance(plan, str):
                    assert "filesort" not in plan, f"{sent}\n{plan}"
                    assert "'PRIMARY'" in plan, f"{sent}\n{plan}"
                else:
                    ways = [op.get("PhysicalOp") for op in plan.iter(f"{_PLAN}RelOp")]
                    assert not any("Sort" in way for way in ways), f"{sent}\n{ways}"
                    (scan,) = plan.iter(f"{_PLAN}IndexScan")
                    assert scan.get("Ordered") in ("true", "1"), f"{sent}\n{scan.attrib}"

            # A key that may be null: its nulls are PostgreSQL's, last ascending, first descending.
            for way, limit in (("ASC", 5), ("ASC", 1000), ("DESC", 5), ("DESC", 1000)):
                assert _sql(
                    server, f"SELECT id, note FROM {trips} ORDER BY note {way}, id LIMIT {limit}"
                ) == _sorted(plain, key=lambda r: r[1], desc=way == "DESC", limit=limit)
                assert "IS NULL" in ran[sid]()[0]

            # A NOT NULL key an outer join fills: no zone's row for two trips of three.
            joined = [(n, z if z in _ZONE_IDS else None) for n, z, _note in _SEED]
            for way in ("ASC", "DESC"):
                assert _sql(
                    server,
                    f"SELECT t.id, z.id AS zone_id FROM {trips} t LEFT JOIN {zones} z"
                    f" ON z.id = t.zone ORDER BY z.id {way}, t.id LIMIT 1000",
                ) == _sorted(joined, key=lambda r: r[1], desc=way == "DESC", limit=1000)
                sent = ran[sid]()[0]
                assert sent.count("IS NULL") == 1, sent
    finally:
        server.stop_process()
        log.execute("SET GLOBAL general_log = 'OFF'")
        ms.close()
        maria.close()
