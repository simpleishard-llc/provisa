# Copyright (c) 2026 Kenneth Stott
# Canary: 9a5c2e71-3f8b-4d16-b4a9-6e0d7c1f2b53
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a Neo4j source read live through its built-in Rust code source when it asks to be,
and a refreshed copy when it does not (REQ-2491 (4)).

The ``test`` instance: an isolated server on the DuckDB engine, and one on the PostgreSQL engine,
each beside a PostgreSQL source of its own holding orders. Two Neo4j sources reach the stack's
Neo4j (``requires_neo4j``), each with a table of the same Cypher over this run's own label:

- the one asking to be read in place (``reach: scan``, no landing TTL) is joined with the orders
  and read live: a person added to Neo4j afterwards is in the very next answer;
- the one left as it is stays a refreshed copy, read through the Python client: the person
  added after its first read is not in its answer until its copy is refreshed, whatever change
  of the model that no build reads is recorded meanwhile (REQ-318, REQ-1914)."""

# Requirements: REQ-2491, REQ-318, REQ-1914

from __future__ import annotations

import asyncio
import os
import time
import uuid

import httpx
import pytest
import yaml

pytestmark = [pytest.mark.integration, pytest.mark.requires_neo4j]

_ROLE = "org_admin"
_LABEL = f"ItestBuyer{uuid.uuid4().hex[:8]}"
_CYPHER = f"MATCH (p:{_LABEL}) RETURN p.name AS name, p.city AS city"


def _port() -> int:
    return int(os.environ.get("NEO4J_HTTP_PORT", "7474"))


def _neo4j(statement: str, parameters: dict | None = None) -> None:
    response = httpx.post(
        f"http://localhost:{_port()}/db/neo4j/tx/commit",
        json={"statements": [{"statement": statement, "parameters": parameters or {}}]},
        timeout=30,
    )
    response.raise_for_status()
    assert not response.json()["errors"], response.json()["errors"]


def _buyers(*people: tuple[str, str]) -> None:
    """This run's buyers made afresh: ``people`` (name, city)."""
    _neo4j(f"MATCH (p:{_LABEL}) DETACH DELETE p")
    _neo4j(
        f"UNWIND $people AS p CREATE (:{_LABEL} {{name: p[0], city: p[1]}})",
        {"people": [list(p) for p in people]},
    )


@pytest.fixture(scope="module")
def graph():
    _buyers(("ann", "Oslo"), ("bob", "Rome"))
    try:
        yield
    finally:
        _neo4j(f"MATCH (p:{_LABEL}) DETACH DELETE p")


def _graph_source(source_id: str, live: bool) -> dict:
    source: dict = {
        "id": source_id,
        "type": "neo4j",
        "host": "localhost",
        "port": _port(),
        "database": "neo4j",
    }
    if live:
        source["federation_hints"] = {"reach": "scan"}
        source["cache_ttl"] = 0  # read on every query: no landing TTL (REQ-2267's attach rule)
    else:
        source["cache_ttl"] = 3600
    return source


def _graph_table(source_id: str, table: str) -> dict:
    return {
        "source_id": source_id,
        "domain_id": "shop",
        "schema": "neo4j",
        "table": table,
        "query_template": _CYPHER,
        "columns": [
            {"name": "name", "data_type": "varchar", "visible_to": [_ROLE]},
            {"name": "city", "data_type": "varchar", "visible_to": [_ROLE]},
        ],
    }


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
            _graph_source("live_graph", live=True),
            _graph_source("copy_graph", live=False),
        ],
        "tables": [
            {
                "source_id": "shop_pg",
                "domain_id": "shop",
                "schema": "public",
                "table": "orders",
                "columns": [
                    {"name": "id", "data_type": "integer", "visible_to": [_ROLE]},
                    {"name": "buyer", "data_type": "varchar", "visible_to": [_ROLE]},
                ],
            },
            _graph_table("live_graph", "buyers"),
            _graph_table("copy_graph", "buyers_copy"),
        ],
        "relationships": [
            {
                "id": "orders-buyers",
                "source_table_id": "orders",
                "target_table_id": "buyers",
                "source_column": "buyer",
                "target_column": "name",
                "cardinality": "many-to-one",
                "graphql_alias": "bought_by",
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
def server(request, graph, tmp_path_factory):
    from tests.embedded_pg import start_local_postgres
    from tests.integration.isolated_server import IsolatedServer

    engine = request.param
    source = start_local_postgres()
    owned = [source]
    import psycopg

    with psycopg.connect(source.dsn(), autocommit=True) as conn:
        conn.execute("CREATE TABLE orders (id integer PRIMARY KEY, buyer text)")
        conn.execute("INSERT INTO orders VALUES (1, 'ann'), (2, 'bob'), (3, 'cy')")
    path = tmp_path_factory.mktemp(f"neo4j_source_live_{engine}") / "config.yaml"
    path.write_text(yaml.safe_dump(_config(engine, source)))
    env: dict[str, str] = {}
    if engine == "pg":
        store = start_local_postgres(fdws=True)
        owned.append(store)
        # The engine runs on the store, beside the source and the sidecar on this host.
        env = {"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()}
    srv = IsolatedServer(
        f"neo4j_source_live_{engine}",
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


@pytest.fixture
def ann_and_bob(graph):
    """Each test starts from the buyers ann and bob, whatever a test before it added."""
    _buyers(("ann", "Oslo"), ("bob", "Rome"))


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
    "SELECT o.id, b.city FROM orders o JOIN buyers b ON o.buyer = b.name "
    "WHERE b.city = '{city}' ORDER BY o.id"
)


def _fetched_by_the_api_client(srv, table: str) -> int:
    """How many reads of ``table`` the server's Python API client made (its copy path's
    ``[MAT] REST fallback`` line, provisa/api/data/materialization.py)."""
    return srv.dump_stderr_debug().count(f"[MAT] REST fallback for {table}:")


def _stamps(srv) -> dict[str, int]:
    """The server's stored config stamps, by kind (provisa/core/config_stamp.py)."""
    from provisa.core import config_stamp

    return asyncio.run(config_stamp.read(srv.plane.org(srv.org_id)))


def _record_a_change_no_build_reads(srv) -> None:
    """Advance the server's ``model`` stamp alone, as recording the types a source first gives its
    columns does a moment after a first start (``record_first_listed``, REQ-2320)."""
    from provisa.core import config_stamp

    async def _advance() -> None:
        async with srv.plane.org(srv.org_id).acquire() as conn:
            await config_stamp.advance(conn, config_stamp.MODEL)

    asyncio.run(_advance())


def test_a_source_asking_to_be_read_live_is_read_live(server, ann_and_bob):
    assert _sql(server, _JOIN.format(city="Oslo")) == [{"id": 1, "city": "Oslo"}]
    assert _sql(server, _JOIN.format(city="Lima")) == []
    _neo4j(f"CREATE (:{_LABEL} {{name: 'cy', city: 'Lima'}})")
    # The very next read answers the person added in Neo4j: nothing was copied in between.
    assert _sql(server, _JOIN.format(city="Lima")) == [{"id": 3, "city": "Lima"}]
    # Read through its built-in code, never the Python client.
    assert _fetched_by_the_api_client(server, "buyers") == 0


def test_a_source_left_as_it_is_is_a_refreshed_copy(server, ann_and_bob):
    stamps = _stamps(server)
    before = _fetched_by_the_api_client(server, "buyers_copy")
    first = _sql(server, "SELECT name FROM buyers_copy ORDER BY name")
    assert first == [{"name": "ann"}, {"name": "bob"}]
    # Read through the Python client's copy path, not built-in code.
    assert _fetched_by_the_api_client(server, "buyers_copy") > before
    _neo4j(f"CREATE (:{_LABEL} {{name: 'dee', city: 'Kyiv'}})")
    # Its copy is kept for its TTL: the person added since is not in the next answer.
    again = _sql(server, "SELECT name FROM buyers_copy ORDER BY name")
    log = [line for line in server.dump_stderr_debug().splitlines() if "buyers_copy" in line]
    assert again == first, "\n".join([*log, f"stamps {stamps} -> {_stamps(server)}"])


def test_a_copy_outlives_a_change_no_build_reads(server, ann_and_bob):
    """The copy is the answer to a call, which such a change leaves as it was: within the TTL the
    next read is served from it with no call to the source (REQ-318)."""
    first = _sql(server, "SELECT name FROM buyers_copy ORDER BY name")
    assert first == [{"name": "ann"}, {"name": "bob"}]
    fetched = _fetched_by_the_api_client(server, "buyers_copy")
    served = "[MAT] the engine cache hit for buyers_copy"
    hits = server.dump_stderr_debug().count(served)
    _neo4j(f"CREATE (:{_LABEL} {{name: 'dee', city: 'Kyiv'}})")
    before = _stamps(server)
    _record_a_change_no_build_reads(server)
    after = _stamps(server)
    assert after["model"] > before["model"] and after["build"] == before["build"]
    # The worker takes the stamp on its next look (config.reload_interval), which empties its hot
    # rows: the read after that is the first answered from the copy in the store.
    deadline = time.monotonic() + 60
    while server.dump_stderr_debug().count(served) == hits:
        assert time.monotonic() < deadline, "the worker never took the new model stamp"
        again = _sql(server, "SELECT name FROM buyers_copy ORDER BY name")
        assert again == first, f"stamps {before} -> {_stamps(server)}"
        time.sleep(0.2)
    assert _fetched_by_the_api_client(server, "buyers_copy") == fetched
