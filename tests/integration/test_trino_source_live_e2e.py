# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8d2c61-9a47-4b0e-8e15-c6d07a2b9f43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a Trino source read live through its built-in Rust code source (REQ-2486).

The ``test`` instance: an isolated server on the DuckDB engine, and one on the PostgreSQL engine,
each beside a PostgreSQL source of its own holding orders. The Trino source is the stack's Trino
coordinator, a memory catalog this test makes holding the regions orders are placed in. A role
joins the regions with the orders, filtering on a region's label:

- the join is answered, the regions read live: a region added to Trino afterwards is in the very
  next answer, with no copy refreshed in between;
- Trino is sent only the rows the filter keeps: the statement the coordinator ran for the read
  names the filter, and the columns read, in its WHERE and SELECT."""

# Requirements: REQ-2486

from __future__ import annotations

import os
import time
import uuid

import httpx
import pytest
import yaml

pytestmark = [pytest.mark.integration, pytest.mark.requires_trino]

_ROLE = "org_admin"
#: The memory catalog this module makes on the stack's Trino, and its schema.
_CATALOG = f"itest_trino_src_{uuid.uuid4().hex[:8]}"
_SCHEMA = "regions_live"


def _trino():
    import trino

    return trino.dbapi.connect(
        host=os.environ.get("TRINO_HOST", "localhost"),
        port=int(os.environ.get("TRINO_PORT", "8080")),
        user="test",
    )


def _trino_run(statement: str) -> list[tuple]:
    connection = _trino()
    try:
        cursor = connection.cursor()
        cursor.execute(statement)
        return [tuple(r) for r in cursor.fetchall()]
    finally:
        connection.close()


@pytest.fixture(scope="module")
def remote_regions():
    """The Trino source's catalog: a memory catalog holding regions, dropped at the end."""
    _trino_run(f"CREATE CATALOG {_CATALOG} USING memory")
    try:
        _trino_run(f"CREATE SCHEMA {_CATALOG}.{_SCHEMA}")
        _trino_run(
            f"CREATE TABLE {_CATALOG}.{_SCHEMA}.regions AS SELECT * FROM (VALUES "
            "('east', 'East'), ('west', 'West')) AS t(region, label)"
        )
        yield
    finally:
        _trino_run(f"DROP CATALOG IF EXISTS {_CATALOG}")


def _config(engine: str, source) -> dict:
    from tests.embedded_pg import DATABASE, PASSWORD, ROLE

    return {
        "federation_engine": engine,
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "shop", "description": "Shop"}],
        "roles": [],
        "sources": [
            {
                "id": "shop_pg",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": source.port,
                "database": DATABASE,
                "username": ROLE,
                "password": PASSWORD,
            },
            {
                "id": "remote_trino",
                "type": "trino",
                "host": os.environ.get("TRINO_HOST", "localhost"),
                "port": int(os.environ.get("TRINO_PORT", "8080")),
                "database": f"{_CATALOG}/{_SCHEMA}",
                "username": "test",
                # Read on every query: no landing TTL (REQ-2267's attach rule).
                "cache_ttl": 0,
            },
        ],
        "tables": [
            {
                "source_id": "shop_pg",
                "domain_id": "shop",
                "schema": "public",
                "table": "orders",
                "columns": [
                    {"name": "id", "data_type": "integer", "visible_to": [_ROLE]},
                    {"name": "region", "data_type": "varchar", "visible_to": [_ROLE]},
                ],
            },
            {
                "source_id": "remote_trino",
                "domain_id": "shop",
                "schema": _SCHEMA,
                "table": "regions",
                "columns": [
                    {"name": "region", "data_type": "varchar", "visible_to": [_ROLE]},
                    {"name": "label", "data_type": "varchar", "visible_to": [_ROLE]},
                ],
            },
        ],
        "relationships": [
            {
                "id": "orders-regions",
                "source_table_id": "orders",
                "target_table_id": "regions",
                "source_column": "region",
                "target_column": "region",
                "cardinality": "many-to-one",
                "graphql_alias": "placed_in",
            }
        ],
    }


@pytest.fixture(
    scope="module",
    params=[
        pytest.param("duckdb", id="duckdb"),
        pytest.param("pg", id="pg"),
    ],
)
def server(request, remote_regions, tmp_path_factory):
    from tests.embedded_pg import start_local_postgres
    from tests.integration.isolated_server import IsolatedServer

    engine = request.param
    source = start_local_postgres()
    owned = [source]
    import psycopg

    with psycopg.connect(source.dsn(), autocommit=True) as conn:
        conn.execute("CREATE TABLE orders (id integer PRIMARY KEY, region text)")
        conn.execute("INSERT INTO orders VALUES (1, 'east'), (2, 'west'), (3, 'north')")
    path = tmp_path_factory.mktemp(f"trino_source_live_{engine}") / "config.yaml"
    path.write_text(yaml.safe_dump(_config(engine, source)))
    env: dict[str, str] = {}
    if engine == "pg":
        store = start_local_postgres(fdws=True)
        owned.append(store)
        # The engine runs on the store, beside the source and the sidecar on this host.
        env = {"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()}
    srv = IsolatedServer(
        f"trino_source_live_{engine}",
        engine=engine,
        config=str(path),
        control_plane="own",
        env=env,
    )
    srv.start(timeout=300)
    try:
        yield srv
    finally:
        srv.stop_process()
        for pg in owned:
            pg.stop()


def _sql(srv, sql: str) -> list[dict]:
    response = httpx.post(
        f"{srv.base_url}/data/sql",
        json={"sql": sql},
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["sql"]


_JOIN = (
    "SELECT o.id, r.label FROM orders o JOIN regions r ON o.region = r.region "
    "WHERE r.label = '{label}' ORDER BY o.id"
)


def _statements_on_trino(since: float) -> list[str]:
    """The statements the coordinator ran on the module's catalog since ``since`` (epoch s)."""
    rows = _trino_run(
        "SELECT query, created FROM system.runtime.queries "
        f"WHERE query LIKE '%{_CATALOG}%' AND query NOT LIKE '%system.runtime.queries%'"
    )
    return [q for q, created in rows if created.timestamp() >= since - 1]


def test_trino_is_sent_only_the_rows_the_filter_keeps(server):
    started = time.time()
    assert _sql(server, _JOIN.format(label="East")) == [{"id": 1, "label": "East"}]
    sent = [s for s in _statements_on_trino(started) if '"regions"' in s]
    assert sent, "the read reached the Trino coordinator"
    assert any("\"label\" = 'East'" in s for s in sent), sent
    assert all(s.startswith("SELECT ") for s in sent), sent


def test_trino_rows_are_read_live_with_no_copy(server):
    assert _sql(server, _JOIN.format(label="North")) == []
    _trino_run(f"INSERT INTO {_CATALOG}.{_SCHEMA}.regions VALUES ('north', 'North')")
    try:
        assert _sql(server, _JOIN.format(label="North")) == [{"id": 3, "label": "North"}]
    finally:
        _trino_run(f"DELETE FROM {_CATALOG}.{_SCHEMA}.regions WHERE region = 'north'")
