# Copyright (c) 2026 Kenneth Stott
# Canary: 2a7e4c19-6b83-4f05-9d21-e8c3f5a0b746
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a SPARQL source read live through its built-in Rust code source (REQ-2491).

The ``test`` instance: an isolated server on the DuckDB engine, and one on the PostgreSQL engine,
each beside a PostgreSQL source of its own holding orders. Two SPARQL sources read the stack's
Fuseki, the regions orders are placed in: one asks to be read live (``reach: scan``), one is left
as it is, a refreshed copy. A role joins the regions with the orders, filtering on a region's
label:

- through the live source the join is answered and a region added to Fuseki afterwards is in the
  very next answer, with no copy refreshed in between;
- the copy answers the same join from its copy."""

# Requirements: REQ-2491

from __future__ import annotations

import os
import uuid

import httpx
import pytest
import yaml

pytestmark = [pytest.mark.integration, pytest.mark.requires_sparql]

_ROLE = "org_admin"
#: The class this module's regions are, so its triples are its own on the shared dataset.
_CLASS = f"Region{uuid.uuid4().hex[:8]}"
_PREFIX = "PREFIX s: <http://provisa.dev/itest#>"
_QUERY = (
    f"{_PREFIX} SELECT ?region ?label WHERE {{ ?r a s:{_CLASS} ; s:region ?region ; "
    "s:label ?label }"
)


def _base() -> str:
    return f"http://localhost:{os.environ.get('FUSEKI_PORT', '3030')}/provisa"


def _update(update: str) -> None:
    response = httpx.post(f"{_base()}/update", data={"update": update}, timeout=60)
    assert response.status_code in (200, 204), response.text


def _regions(*rows: tuple[str, str]) -> None:
    """The module's regions made afresh holding ``rows`` (region, label)."""
    _update(f"{_PREFIX} DELETE {{ ?r ?p ?o }} WHERE {{ ?r a s:{_CLASS} ; ?p ?o }}")
    if rows:
        _add(*rows)


def _add(*rows: tuple[str, str]) -> None:
    triples = " ".join(
        f'<http://provisa.dev/itest/{_CLASS}/{region}> a s:{_CLASS} ; s:region "{region}" ; '
        f's:label "{label}" .'
        for region, label in rows
    )
    _update(f"{_PREFIX} INSERT DATA {{ {triples} }}")


@pytest.fixture(scope="module")
def remote_regions():
    _regions(("east", "East"), ("west", "West"))
    try:
        yield
    finally:
        _regions()


@pytest.fixture
def east_and_west(remote_regions):
    """Each test starts from the regions east and west, whatever a test before it added."""
    _regions(("east", "East"), ("west", "West"))


def _sparql_table(source_id: str, table: str) -> dict:
    return {
        "source_id": source_id,
        "domain_id": "shop",
        "schema": "sparql",
        "table": table,
        "query_template": _QUERY,
        "columns": [
            {"name": "region", "data_type": "text", "visible_to": [_ROLE]},
            {"name": "label", "data_type": "text", "visible_to": [_ROLE]},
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
            {
                "id": "live_kg",
                "type": "sparql",
                "host": f"{_base()}/query",
                # REQ-2491 (4): read live, through its built-in code; no landing TTL.
                "federation_hints": {"reach": "scan"},
                "cache_ttl": 0,
            },
            {"id": "copied_kg", "type": "sparql", "host": f"{_base()}/query", "cache_ttl": 60},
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
            _sparql_table("live_kg", "live_regions"),
            _sparql_table("copied_kg", "copied_regions"),
        ],
        # The join each test runs is an approved one (V002): orders to each source's regions.
        "relationships": [
            {
                "id": f"orders-{table}",
                "source_table_id": "orders",
                "target_table_id": table,
                "source_column": "region",
                "target_column": "region",
                "cardinality": "many-to-one",
                "graphql_alias": f"placed_in_{table}",
            }
            for table in ("live_regions", "copied_regions")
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
    path = tmp_path_factory.mktemp(f"sparql_source_live_{engine}") / "config.yaml"
    path.write_text(yaml.safe_dump(_config(engine, source)))
    env: dict[str, str] = {}
    if engine == "pg":
        store = start_local_postgres(fdws=True)
        owned.append(store)
        # The engine runs on the store, beside the source and the sidecar on this host.
        env = {"PROVISA_MATERIALIZE_URL": store.dsn(), "PROVISA_ENGINE_URL": store.dsn()}
    srv = IsolatedServer(
        f"sparql_source_live_{engine}",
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
    "SELECT o.id, r.label FROM orders o JOIN {table} r ON o.region = r.region "
    "WHERE r.label = '{label}' ORDER BY o.id"
)


def test_the_live_source_answers_the_join(server, east_and_west):
    joined = _sql(server, _JOIN.format(table="live_regions", label="East"))
    assert joined == [{"id": 1, "label": "East"}]


def test_the_live_source_reads_each_row_with_no_copy(server, east_and_west):
    assert _sql(server, _JOIN.format(table="live_regions", label="North")) == []
    _add(("north", "North"))
    # The very next read answers the row added in Fuseki: nothing was copied in between.
    joined = _sql(server, _JOIN.format(table="live_regions", label="North"))
    assert joined == [{"id": 3, "label": "North"}]


def test_a_source_left_as_it_is_answers_from_its_copy(server, east_and_west):
    joined = _sql(server, _JOIN.format(table="copied_regions", label="West"))
    assert joined == [{"id": 2, "label": "West"}]
    _add(("north", "North"))
    # Its copy is kept for its TTL: the row added since is not in the next answer.
    assert _sql(server, _JOIN.format(table="copied_regions", label="North")) == []
    assert _sql(server, _JOIN.format(table="copied_regions", label="West")) == joined
