# Copyright (c) 2026 Kenneth Stott
# Canary: 5e92c7d1-0a4b-4b7e-8f35-c16d28e0b94a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: a Cypher read that uses a node by its key alone does not read the node's table, where the
source's foreign key says the node is there (REQ-345), and answers the same rows on each engine and
for each role, over HTTP and over Bolt: a real server over the test stack's PostgreSQL.

Ann, Bo, Cy and Di; LIKES (Ann->Bo, Ann->Cy, Bo->Cy, Cy->Di) is a junction table whose foreign keys
the source enforces, and KNEW (Ann->Bo, Cy->a person no longer there) one with no foreign key. One
role reads every person, the other all but Cy."""

# Requirements: REQ-345, REQ-2404, REQ-039

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager

import httpx
import pytest
import pytest_asyncio
import yaml

from tests import source_login

pytestmark = [
    pytest.mark.requires_trino,
    pytest.mark.integration,
    pytest.mark.asyncio(loop_scope="session"),
]

_EVERY = "org_admin"
_RULED = "not_cy"
_SCHEMA = "key_only_e2e"

_DDL = [
    f"CREATE TABLE {_SCHEMA}.people (id int PRIMARY KEY, name text)",
    f"CREATE TABLE {_SCHEMA}.likes (id int PRIMARY KEY,"
    f" from_id int NOT NULL REFERENCES {_SCHEMA}.people,"
    f" to_id int NOT NULL REFERENCES {_SCHEMA}.people)",
    f"CREATE TABLE {_SCHEMA}.knew (id int PRIMARY KEY, from_id int NOT NULL, to_id int NOT NULL)",
    f"INSERT INTO {_SCHEMA}.people VALUES (1, 'Ann'), (2, 'Bo'), (3, 'Cy'), (4, 'Di')",
    f"INSERT INTO {_SCHEMA}.likes VALUES (1, 1, 2), (2, 1, 3), (3, 2, 3), (4, 3, 4)",
    f"INSERT INTO {_SCHEMA}.knew VALUES (1, 1, 2), (2, 3, 99)",
]


@asynccontextmanager
async def _pg():
    import asyncpg

    conn = await asyncpg.connect(
        host=os.environ.get("PG_HOST", "localhost"),
        port=int(os.environ.get("PG_PORT", "5432")),
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
        database=os.environ.get("PG_DATABASE", "provisa"),
        timeout=15,
    )
    try:
        yield conn
    finally:
        await conn.close()


async def _on_pg(*statements: str) -> None:
    async with _pg() as conn:
        for statement in statements:
            await conn.execute(statement)


def _table(name: str, columns: list[str]) -> dict:
    return {
        "source_id": "people-pg",
        "domain_id": "social",
        "schema": _SCHEMA,
        "table": name,
        "columns": [
            {
                "name": c,
                "data_type": "varchar" if c == "name" else "integer",
                "visible_to": [_EVERY, _RULED],
                "is_primary_key": c == "id",
            }
            for c in columns
        ],
    }


def _through(alias: str, junction: str) -> dict:
    return {
        "id": junction,
        "source_table_id": "people",
        "target_table_id": "people",
        "source_column": "id",
        "target_column": "id",
        "cardinality": "one-to-many",
        "alias": alias,
        "via_table": junction,
        "via_source_column": "from_id",
        "via_target_column": "to_id",
        "via_label_source": "fixed",
    }


def _config() -> dict:
    return {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [
                {"domain_id": "*", "role_id": role} for role in (_EVERY, _RULED)
            ],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "social", "description": "People"}],
        "sources": [
            {
                "id": "people-pg",
                "type": "postgresql",
                "host": "${env:PG_HOST}",
                "port": "${env:PG_PORT}",
                "database": "${env:PG_DATABASE}",
                **source_login.credentials(),
                # The schema the PostgreSQL engine attaches of it.
                "federation_hints": {"schema": _SCHEMA},
            }
        ],
        "tables": [
            _table("people", ["id", "name"]),
            _table("likes", ["id", "from_id", "to_id"]),
            _table("knew", ["id", "from_id", "to_id"]),
        ],
        "relationships": [_through("LIKES", "likes"), _through("KNEW", "knew")],
        "roles": [
            {
                "id": _RULED,
                "description": "Reads every person but Cy.",
                "capabilities": ["query_development", "full_results"],
                "domain_access": ["*"],
            }
        ],
        "rls_rules": [
            {
                "table_id": "people",
                "role_id": _RULED,
                "filter": "name <> 'Cy'",
                "description": "Cy is not read.",
            }
        ],
    }


@pytest_asyncio.fixture(scope="module", params=["duckdb", "pg", "trino"])
async def server(request, tmp_path_factory):
    from tests.embedded_pg import start_local_postgres
    from tests.integration.isolated_server import IsolatedServer, drop_org_schema

    await _on_pg(
        f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE",
        f"CREATE SCHEMA {_SCHEMA}",
        *source_login.grant_statements(_SCHEMA),
        *_DDL,
    )
    config = tmp_path_factory.mktemp("key_only") / "config.yaml"
    config.write_text(yaml.safe_dump(_config()))
    org = f"key_only_{request.param}"
    # The PostgreSQL engine is one on this host, where the source's address is the source's: the
    # test stack's own runs in a container, whose localhost is not.
    store = start_local_postgres(fdws=True) if request.param == "pg" else None
    env = {} if store is None else {"PROVISA_ENGINE_URL": store.dsn()}
    instance = IsolatedServer(
        org,
        engine=request.param,
        config=str(config),
        enable_bolt=True,
        env=env,
        materialize_store_url=None if store is None else store.dsn(),
    )
    try:
        instance.start()
        yield instance
    finally:
        instance.stop_process()
        if store is not None:
            store.stop()
        await _on_pg(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await drop_org_schema(org)


async def _over_http(server, query: str, role: str) -> list[tuple]:
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120) as client:
        answer = await client.post(
            "/data/cypher", json={"query": query}, headers={"X-Provisa-Role": role}
        )
    assert answer.status_code == 200, answer.text
    return sorted(tuple(row.values()) for row in answer.json()["rows"])


async def _over_bolt(server, query: str, role: str) -> list[tuple]:
    from neo4j import AsyncGraphDatabase

    url = f"bolt://127.0.0.1:{server.bolt_port}"
    async with (
        AsyncGraphDatabase.driver(url, auth=(role, "")) as driver,
        driver.session() as session,
    ):
        return sorted(tuple(row.values()) for row in await (await session.run(query)).data())


_SURFACES = {"http": _over_http, "bolt": _over_bolt}

_HOP = "MATCH (a:People)-[:LIKES]->(b:People) RETURN a.id AS a, b.id AS b"
_TWO = "MATCH (a:People)-[:LIKES]->(b:People)-[:LIKES]->(c:People) RETURN a.id AS a, c.id AS c"
_KNEW = "MATCH (a:People)-[:KNEW]->(b:People) RETURN a.id AS a, b.id AS b"

#: Each statement, and the rows of the role that reads every person and of the one that does not.
_CASES = {
    _HOP: ([(1, 2), (1, 3), (2, 3), (3, 4)], [(1, 2)]),
    _TWO: ([(1, 3), (1, 4), (2, 4)], []),
    # No foreign key: the person no longer there is no row of it.
    _KNEW: ([(1, 2)], [(1, 2)]),
}


@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize("order", [(_EVERY, _RULED), (_RULED, _EVERY)])
async def test_each_role_reads_its_own_rows(server, surface, order):
    """Each statement of each role in turn, the first time and again as kept."""
    for query, (every, ruled) in _CASES.items():
        expected = {_EVERY: every, _RULED: ruled}
        for role in order * 3:
            assert await _SURFACES[surface](server, query, role) == expected[role], (query, role)


@pytest.mark.parametrize("surface", list(_SURFACES))
async def test_the_engine_answers_the_same_rows(server, surface):
    """Each statement asked of the engine itself, which reads every table."""
    for query, (every, ruled) in _CASES.items():
        asked = f"// @provisa route=federated\n{query}"
        assert await _SURFACES[surface](server, asked, _EVERY) == every, query
        assert await _SURFACES[surface](server, asked, _RULED) == ruled, query


@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize("query", [_HOP, _TWO])
async def test_the_people_are_not_read(server, surface, query):
    """While their table is locked against every read, the statement that needs none answers."""
    expected = _CASES[query][0]
    assert await _SURFACES[surface](server, query, _EVERY) == expected
    async with _pg() as conn, conn.transaction():
        await conn.execute(f"LOCK TABLE {_SCHEMA}.people IN ACCESS EXCLUSIVE MODE")
        rows = await asyncio.wait_for(_SURFACES[surface](server, query, _EVERY), timeout=30)
    assert rows == expected
