# Copyright (c) 2026 Kenneth Stott
# Canary: 1f5c8b73-2e9d-4a06-b4c1-7d3a9e6f2c58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-030, amended 2026-09-30): there is no getting around the operator's floor.

A real Provisa server reads tables in the test stack's Postgres: one source ``load_protected``,
the others ``replicate``. It runs once on the DuckDB engine (SQLite control plane, DuckDB
materialize store) and once on the test stack's Trino (Postgres control plane and store). The
first read lands each. The upstream tables are then RENAMED away, so any read that reaches the source
live fails with "does not exist" -- the source's own proof it was hit. Every later read, over
/data/sql, pgwire and GraphQL, with no hint or a ``route=federated`` hint, must still answer from the
landed copy; a ``route=direct`` hint is ignored, the read answered from the landed copy and its
route reason naming the operator setting (REQ-030, amended 2026-10-23). The same hint written
as a SQL or Cypher comment (``-- @provisa route=...``, ``// @provisa route=...``) is applied on
every SQL and Cypher transport -- /data/sql, pgwire, Flight, /data/cypher and Bolt -- as GraphQL's
is: a federated hint on a table the direct route could serve is routed to the engine, and a direct
hint on a floored table is ignored and said.

On Trino a catalog IS the live attach of a source, so a floored source has none (REQ-1912): the
coordinator is asked for its catalogs and none of the three sources is among them.
"""

# Requirements: REQ-030, REQ-826, REQ-1141, REQ-1912

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from tests import source_login
from tests.integration.isolated_server import audited_route_reason

pytestmark = [
    pytest.mark.requires_trino,
    pytest.mark.integration,
    pytest.mark.asyncio(loop_scope="session"),
]

pytest.importorskip("duckdb")

_ISOLATED_ORG = "operator_floor_e2e"
_CONFIG = "tests/fixtures/duckdb_operator_floor_config.yaml"
_SCHEMA = "op_floor_e2e"
_ROWS = [(1, "one"), (2, "two"), (3, "three")]
# Every table an operator setting puts on its replica. mixed_always is one table of a source
# with no floor of its own; its sibling mixed_live is read live (REQ-826, per statement).
_FLOORED = ("lp_items", "pm_items", "bare_items", "mixed_always")


async def _pg():
    import asyncpg

    return await asyncpg.connect(
        host=os.environ.get("PG_HOST", "localhost"),
        port=int(os.environ.get("PG_PORT", "5432")),
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
        database=os.environ.get("PG_DATABASE", "provisa"),
        timeout=15,
    )


async def _seed() -> None:
    conn = await _pg()
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        # REQ-2387: its source signs in as the source login, which this schema is opened to.
        for statement in source_login.grant_statements(_SCHEMA):
            await conn.execute(statement)
        for table in (*_FLOORED, "mixed_live"):
            await conn.execute(f"CREATE TABLE {_SCHEMA}.{table} (id int PRIMARY KEY, name text)")
            await conn.executemany(f"INSERT INTO {_SCHEMA}.{table} VALUES ($1, $2)", _ROWS)
        # A table of the floored source that no config registers: admin discovery finds it and
        # registers it (REQ-1912). It is never renamed away.
        await conn.execute(
            f"CREATE TABLE {_SCHEMA}.extra_items "
            "(id int PRIMARY KEY, name text, created timestamp DEFAULT now())"
        )
        await conn.executemany(
            f"INSERT INTO {_SCHEMA}.extra_items (id, name) VALUES ($1, $2)", _ROWS
        )
    finally:
        await conn.close()


async def _take_upstream_away() -> None:
    """Rename the upstream tables: from now on any live read of them fails at the source."""
    conn = await _pg()
    try:
        for table in _FLOORED:
            await conn.execute(f"ALTER TABLE {_SCHEMA}.{table} RENAME TO {table}_gone")
        # mixed_live stays where it is and gains a row: only a LIVE read of it can see id 4.
        await conn.execute(f"INSERT INTO {_SCHEMA}.mixed_live VALUES (4, 'four')")
    finally:
        await conn.close()


async def _drop() -> None:
    conn = await _pg()
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
    finally:
        await conn.close()


@pytest_asyncio.fixture(scope="module", params=["duckdb", "trino"])
async def floor_server(request):
    from tests.integration.isolated_server import IsolatedServer, drop_org_schema

    await _seed()
    store_dir = tempfile.TemporaryDirectory()
    org = f"{_ISOLATED_ORG}_{request.param}"
    if request.param == "duckdb":
        server = IsolatedServer(
            org,
            engine="duckdb",
            config=_CONFIG,
            control_plane="own",
            enable_pgwire=True,
            enable_bolt=True,
            await_flight=True,
            materialize_store_url=f"duckdb:///{Path(store_dir.name) / 'materialize.duckdb'}",
        )
    else:
        server = IsolatedServer(
            org,
            engine="trino",
            config=_CONFIG,
            enable_pgwire=True,
            enable_bolt=True,
            await_flight=True,
        )
    server.start()
    try:
        async with httpx.AsyncClient(base_url=server.base_url, timeout=120.0) as client:
            for table in (*_FLOORED, "mixed_live"):
                first = await _sql(client, f"SELECT id, name FROM {table} ORDER BY id")
                assert first.status_code == 200, first.text
                assert _ids(first) == [1, 2, 3], first.text
        await _take_upstream_away()
        yield server
    finally:
        server.stop_process()
        store_dir.cleanup()
        await _drop()
        if request.param == "trino":
            await drop_org_schema(org)


async def _sql(client: httpx.AsyncClient, sql: str) -> httpx.Response:
    return await client.post("/data/sql", json={"sql": sql, "role": "org_admin"})


def _explain(server, resp: httpx.Response) -> str:
    """The response, and for a 500 the end of the server's own log: the body of an unhandled
    error names only its type, the traceback is in the log."""
    if resp.status_code != 500:
        return resp.text
    return f"{resp.text}\n--- server log ---\n{server.dump_stderr_debug()[-6000:]}"


def _ids(resp: httpx.Response) -> list[int]:
    body = resp.json()
    rows = body.get("data") or body.get("rows") or []
    if isinstance(rows, dict):
        rows = next(iter(rows.values()))
    return sorted(int(r["id"]) for r in rows)


@pytest.mark.parametrize("table", _FLOORED)
async def test_sql_reads_come_from_the_landed_copy_not_the_source(floor_server, table):
    async with httpx.AsyncClient(base_url=floor_server.base_url, timeout=120.0) as client:
        resp = await _sql(client, f"SELECT id, name FROM {table} ORDER BY id")
    assert resp.status_code == 200, f"a read reached the upstream live: {resp.text}"
    assert _ids(resp) == [1, 2, 3]


@pytest.mark.parametrize("field", ["lpItems", "pmItems", "bareItems", "mixedAlways"])
async def test_graphql_reads_come_from_the_landed_copy_not_the_source(floor_server, field):
    async with httpx.AsyncClient(base_url=floor_server.base_url, timeout=120.0) as client:
        resp = await client.post("/data/graphql", json={"query": f"{{ {field} {{ id name }} }}"})
    body = resp.json()
    assert resp.status_code == 200 and not body.get("errors"), _explain(floor_server, resp)
    assert sorted(r["id"] for r in body["data"][field]) == [1, 2, 3]


@pytest.mark.parametrize(
    ("field", "setting", "source"),
    [
        ("lpItems", "load_protected", "floor-protected"),
        ("pmItems", "replicate", "floor-materialized"),
        ("bareItems", "replicate", "floor-bare"),
        ("mixedAlways", "replicate", "floor-mixed"),
    ],
)
async def test_a_direct_route_hint_is_ignored_naming_the_operator_setting(
    floor_server, field, setting, source
):
    """REQ-030 (amended 2026-10-23): a direct hint the floor does not allow is ignored, and said:
    the read answers from the replica, and its route reason names the operator setting."""
    query = f"# @provisa route=direct\n{{ {field} {{ id name }} }}"
    async with httpx.AsyncClient(base_url=floor_server.base_url, timeout=120.0) as client:
        resp = await client.post("/data/graphql", json={"query": query})
    body = resp.json()
    assert resp.status_code == 200 and not body.get("errors"), _explain(floor_server, resp)
    assert sorted(r["id"] for r in body["data"][field]) == [1, 2, 3]
    noted = f"route hint ignored: landed: not_forced: operator floor: {setting} on {source} "
    assert await asyncio.to_thread(audited_route_reason, floor_server, noted)


async def test_a_federated_route_hint_is_served_from_the_landed_copy(floor_server):
    query = "# @provisa route=federated\n{ lpItems { id name } }"
    async with httpx.AsyncClient(base_url=floor_server.base_url, timeout=120.0) as client:
        resp = await client.post("/data/graphql", json={"query": query})
    body = resp.json()
    assert resp.status_code == 200 and not body.get("errors"), resp.text
    assert sorted(r["id"] for r in body["data"]["lpItems"]) == [1, 2, 3]


async def test_a_statement_reading_only_the_live_table_of_that_source_is_read_live(floor_server):
    """REQ-826: the floor is the statement's, not the source's. floor-mixed has an Always table,
    but a statement that reads only its Default table reaches the source: it sees the row added
    after the server's first read, and a ``route=direct`` hint on it is allowed."""
    async with httpx.AsyncClient(base_url=floor_server.base_url, timeout=120.0) as client:
        resp = await _sql(client, "SELECT id, name FROM mixed_live ORDER BY id")
        assert resp.status_code == 200, resp.text
        assert _ids(resp) == [1, 2, 3, 4], "the Default table was not read live"
        hinted = await client.post(
            "/data/graphql",
            json={"query": "# @provisa route=direct\n{ mixedLive { id name } }"},
        )
    body = hinted.json()
    assert hinted.status_code == 200 and not body.get("errors"), hinted.text
    assert sorted(r["id"] for r in body["data"]["mixedLive"]) == [1, 2, 3, 4]


async def test_a_statement_reading_both_tables_takes_each_from_where_it_is_served(floor_server):
    """The Always table from its replica (its upstream is gone), the Default table live (the new
    row), joined by the engine in one statement."""
    async with httpx.AsyncClient(base_url=floor_server.base_url, timeout=120.0) as client:
        resp = await _sql(
            client,
            "SELECT l.id AS id, a.name AS name FROM mixed_live l "
            "LEFT JOIN mixed_always a ON a.id = l.id ORDER BY l.id",
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    rows = body.get("data") or body.get("rows") or []
    if isinstance(rows, dict):
        rows = next(iter(rows.values()))
    assert [(int(r["id"]), r["name"]) for r in rows] == [
        (1, "one"),
        (2, "two"),
        (3, "three"),
        (4, None),
    ]


async def test_pgwire_reads_come_from_the_landed_copy_not_the_source(floor_server):
    import asyncpg

    conn = await asyncpg.connect(
        host="127.0.0.1",
        port=floor_server.pgwire_port,
        user="org_admin",
        password="provisa",
        database="provisa",
        timeout=30,
    )
    try:
        rows = await conn.fetch("SELECT id, name FROM lp_items ORDER BY id")
    finally:
        await conn.close()
    assert [r["id"] for r in rows] == [1, 2, 3]


@pytest.mark.parametrize("floor_server", ["trino"], indirect=True)
async def test_trino_holds_no_catalog_of_a_floored_source(floor_server):
    """The engine has no live attach of a floored source: nothing a statement could name on the
    coordinator reads the source. (DuckDB's live attach is a view inside the server's own
    process; tests/unit/test_floor_enforced_on_every_engine.py covers its removal.)"""
    import trino

    # The test stack's own coordinator: its port is the one the session allocated (the stack
    # publishes it on this host), never a default that could name another instance's.
    conn = trino.dbapi.connect(host="localhost", port=int(os.environ["TRINO_PORT"]), user="itest")
    try:
        cur = conn.cursor()
        cur.execute("SHOW CATALOGS")
        catalogs = {row[0] for row in cur.fetchall()}
    finally:
        conn.close()
    assert not catalogs & {"floor_protected", "floor_materialized", "floor_bare"}, catalogs
    assert "provisa_admin" in catalogs  # the store the replicas are read from


# -- admin discovery of a floored source (REQ-1912) -------------------------------------------------
#
# A floored source has no live attach: on Trino no catalog is registered for it. Listing its
# schemas, tables and columns, and registering one of its tables, therefore go through the
# source's own driver, never through an engine catalog.


async def _admin(client: httpx.AsyncClient, query: str) -> dict:
    resp = await client.post(
        "/admin/graphql", json={"query": query}, headers={"X-Provisa-Role": "org_admin"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert not body.get("errors"), body
    return body["data"]


async def test_admin_discovery_lists_a_floored_source_through_its_own_driver(floor_server):
    async with httpx.AsyncClient(base_url=floor_server.base_url, timeout=120.0) as client:
        schemas = await _admin(client, '{ availableSchemas(sourceId: "floor-materialized") }')
        tables = await _admin(
            client,
            '{ availableTables(sourceId: "floor-materialized", schemaName: "op_floor_e2e") '
            "{ name } }",
        )
        columns = await _admin(
            client,
            '{ availableColumnsMetadata(sourceId: "floor-materialized", '
            'schemaName: "op_floor_e2e", tableName: "extra_items") '
            "{ name dataType isPrimaryKey } }",
        )
    assert _SCHEMA in schemas["availableSchemas"], schemas
    assert "extra_items" in {t["name"] for t in tables["availableTables"]}, tables
    assert [
        (c["name"], c["dataType"], c["isPrimaryKey"]) for c in columns["availableColumnsMetadata"]
    ] == [("id", "integer", True), ("name", "text", False), ("created", "timestamp", False)]


async def test_a_table_of_a_floored_source_registers_with_its_types_resolved(floor_server):
    """Registration resolves each column's type from the source. On Trino that read used to go
    to the source's engine catalog, which a floored source does not have, and the registration
    was refused with no type resolved."""
    async with httpx.AsyncClient(base_url=floor_server.base_url, timeout=180.0) as client:
        registered = await _admin(
            client,
            """
            mutation {
                registerTable(input: {
                    sourceId: "floor-materialized",
                    domainId: "floor",
                    schemaName: "op_floor_e2e",
                    tableName: "extra_items",
                    columns: [
                        { name: "id", visibleTo: ["org_admin"] },
                        { name: "name", visibleTo: ["org_admin"] },
                        { name: "created", visibleTo: ["org_admin"] }
                    ]
                }) { success message }
            }
            """,
        )
        assert registered["registerTable"]["success"], registered
        listed = await _admin(client, "{ tables { tableName columns { columnName dataType } } }")
    table = next(t for t in listed["tables"] if t["tableName"] == "extra_items")
    assert {c["columnName"]: c["dataType"] for c in table["columns"]} == {
        "id": "integer",
        "name": "text",
        "created": "timestamp",
    }


# --------------------------------------------------------------------------------------------
# A route hint written as a SQL or Cypher comment, on each SQL and Cypher transport
# --------------------------------------------------------------------------------------------


def _audit_url(server) -> str:
    return server.plane.url if server.plane is not None else os.environ["TENANT_DATABASE_URL"]


def _audit_baseline(server) -> int:
    import sqlalchemy as sa

    from provisa.core.database import create_engine_from_url

    engine = create_engine_from_url(_audit_url(server))
    try:
        with engine.connect() as conn:
            return int(
                conn.execute(
                    sa.text(f"SELECT COALESCE(MAX(id), 0) FROM org_{server.org_id}.query_audit_log")
                ).scalar_one()
            )
    finally:
        engine.dispose()


def _reasons_since(server, baseline: int) -> list[str]:
    """The route reasons the server audited after ``baseline``, waiting for the writer (it
    inserts in batches) until there is one."""
    import time

    import sqlalchemy as sa

    from provisa.core.database import create_engine_from_url

    engine = create_engine_from_url(_audit_url(server))
    query = sa.text(
        f"SELECT route_reason FROM org_{server.org_id}.query_audit_log "
        "WHERE id > :b AND route_reason IS NOT NULL ORDER BY id"
    )
    deadline = time.monotonic() + 60
    try:
        while True:
            with engine.connect() as conn:
                reasons = [r for (r,) in conn.execute(query, {"b": baseline})]
            if reasons or time.monotonic() > deadline:
                return reasons
            time.sleep(0.5)
    finally:
        engine.dispose()


def _hinted_ids(server, transport: str, route: str, table: str) -> list[int]:
    """The ids ``table`` answers over ``transport``, the request carrying a ``route`` comment."""
    import json

    label = "".join(part.capitalize() for part in table.split("_"))
    sql = f"-- @provisa route={route}\nSELECT id, name FROM {table}"
    cypher = f"// @provisa route={route}\nMATCH (n:{label}) RETURN n.id AS id"
    if transport == "data_sql":
        resp = httpx.post(
            f"{server.base_url}/data/sql", json={"sql": sql, "role": "org_admin"}, timeout=120
        )
        assert resp.status_code == 200, _explain(server, resp)
        return _ids(resp)
    if transport == "cypher_http":
        resp = httpx.post(
            f"{server.base_url}/data/cypher",
            json={"query": cypher},
            headers={"X-Provisa-Role": "org_admin"},
            timeout=120,
        )
        assert resp.status_code == 200, _explain(server, resp)
        return sorted(int(r["id"]) for r in resp.json()["rows"])
    if transport == "pgwire":
        import psycopg

        with psycopg.connect(
            host="127.0.0.1",
            port=server.pgwire_port,
            user="org_admin",
            password="provisa",
            dbname="provisa",
            autocommit=True,
            connect_timeout=30,
        ) as conn:
            return sorted(int(r[0]) for r in conn.execute(sql).fetchall())
    if transport in ("flight_sql", "flight_cypher"):
        import pyarrow.flight as fl

        query = sql if transport == "flight_sql" else cypher
        client = fl.connect(f"grpc://127.0.0.1:{server.flight_port}")
        try:
            ticket = fl.Ticket(json.dumps({"query": query, "role": "org_admin"}).encode())
            answered = client.do_get(ticket).read_all()
        finally:
            client.close()
        return sorted(int(i) for i in answered.column("id").to_pylist())
    assert transport == "bolt", transport
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(f"bolt://127.0.0.1:{server.bolt_port}", auth=("org_admin", ""))
    try:
        with driver.session() as sess:
            return sorted(int(r["id"]) for r in sess.run(cypher))
    finally:
        driver.close()


_HINTED = ("data_sql", "pgwire", "flight_sql", "flight_cypher", "cypher_http", "bolt")


@pytest.mark.parametrize("transport", _HINTED)
async def test_a_federated_comment_hint_is_routed_to_the_engine(floor_server, transport):
    """mixed_live can be read directly (its source has no floor); the hint sends it to the engine,
    and the read answers the same rows, the one added after the first read among them."""
    baseline = await asyncio.to_thread(_audit_baseline, floor_server)
    ids = await asyncio.to_thread(_hinted_ids, floor_server, transport, "federated", "mixed_live")
    assert ids == [1, 2, 3, 4], ids
    reasons = await asyncio.to_thread(_reasons_since, floor_server, baseline)
    assert "steward override: federated" in reasons, reasons


@pytest.mark.parametrize("transport", _HINTED)
async def test_a_direct_comment_hint_that_cannot_apply_is_ignored_and_said(floor_server, transport):
    """lp_items is load_protected: the direct hint cannot apply, so it is ignored, the read answers
    from the landed copy, and its route reason says why."""
    baseline = await asyncio.to_thread(_audit_baseline, floor_server)
    ids = await asyncio.to_thread(_hinted_ids, floor_server, transport, "direct", "lp_items")
    assert ids == [1, 2, 3], ids
    reasons = await asyncio.to_thread(_reasons_since, floor_server, baseline)
    noted = (
        "route hint ignored: landed: not_forced: operator floor: load_protected on floor-protected "
    )
    assert any(r.startswith(noted) for r in reasons), reasons
