# Copyright (c) 2026 Kenneth Stott
# Canary: 67bb3a67-bccf-4b52-ab16-c9e48d8dca2c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: an OPTIONAL MATCH whose WHERE has one condition over two of its nodes answers the same
counted rows over Cypher on HTTP and over Bolt (REQ-345), for one hop and for several, on each
engine: a real server over real rows in the test stack's PostgreSQL.

People: Ann 40, Bo 30, Cy 50, Di 20; companies: Acme 35, Beta 60. LIKES (Ann->Bo, Ann->Cy, Bo->Cy,
Cy->Di, and Cy's of a person no longer there) and OWNS (Bo->Acme, Cy->Acme, Cy->Beta, Di->Beta) are
junction tables, KNOWS (Ann->Bo, Bo->Cy) a column of the person. Notes are ABOUT a person by a
column, and one of Ann's two has no key. A condition over two tables that is
no equality of a relationship's columns takes the right to relate tables freely, which the role
reading them holds (REQ-264); a condition over one node takes none, whatever the hops (REQ-603)."""

# Requirements: REQ-345, REQ-264, REQ-603

from __future__ import annotations

import os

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

#: Relates tables freely; _BOUND relates them along the registered relationships alone (REQ-603).
_ROLE = "free"
_BOUND = "org_admin"
_SCHEMA = "optional_where_e2e"

_DDL = [
    f"CREATE TABLE {_SCHEMA}.people (id int PRIMARY KEY, name text, age int, knows_id int)",
    f"CREATE TABLE {_SCHEMA}.firms (id int PRIMARY KEY, name text, age int)",
    f"CREATE TABLE {_SCHEMA}.likes (id int PRIMARY KEY, from_id int, to_id int)",
    f"CREATE TABLE {_SCHEMA}.owns (id int PRIMARY KEY, from_id int, to_id int)",
    f"CREATE TABLE {_SCHEMA}.notes (id int, name text, about_id int)",
    f"INSERT INTO {_SCHEMA}.notes VALUES (1, 'kept', 1), (NULL, 'loose', 1), (3, 'lone', 2)",
    f"INSERT INTO {_SCHEMA}.people VALUES (1, 'Ann', 40, 2), (2, 'Bo', 30, 3), "
    "(3, 'Cy', 50, NULL), (4, 'Di', 20, NULL)",
    f"INSERT INTO {_SCHEMA}.firms VALUES (1, 'Acme', 35), (2, 'Beta', 60)",
    f"INSERT INTO {_SCHEMA}.likes VALUES (1, 1, 2), (2, 1, 3), (3, 2, 3), (4, 3, 4), (5, 3, 99)",
    f"INSERT INTO {_SCHEMA}.owns VALUES (1, 2, 1), (2, 3, 1), (3, 3, 2), (4, 4, 2)",
]


async def _on_pg(*statements: str) -> None:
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
        for statement in statements:
            await conn.execute(statement)
    finally:
        await conn.close()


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
                "visible_to": [_ROLE, _BOUND],
                "is_primary_key": c == "id",
            }
            for c in columns
        ],
    }


def _through(alias: str, junction: str, target: str) -> dict:
    return {
        "id": junction,
        "source_table_id": "people",
        "target_table_id": target,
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
                {"domain_id": "*", "role_id": role} for role in (_BOUND, _ROLE)
            ],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "social", "description": "People and firms"}],
        "sources": [
            {
                "id": "people-pg",
                "type": "postgresql",
                "host": "${env:PG_HOST}",
                "port": "${env:PG_PORT}",
                "database": "${env:PG_DATABASE}",
                **source_login.credentials(),
            }
        ],
        "tables": [
            _table("people", ["id", "name", "age", "knows_id"]),
            _table("firms", ["id", "name", "age"]),
            _table("likes", ["id", "from_id", "to_id"]),
            _table("owns", ["id", "from_id", "to_id"]),
            _table("notes", ["id", "name", "about_id"]),
        ],
        "relationships": [
            _through("LIKES", "likes", "people"),
            _through("OWNS", "owns", "firms"),
            {
                "id": "knows",
                "source_table_id": "people",
                "target_table_id": "people",
                "source_column": "knows_id",
                "target_column": "id",
                "cardinality": "many-to-one",
                "alias": "KNOWS",
            },
            {
                "id": "about",
                "source_table_id": "notes",
                "target_table_id": "people",
                "source_column": "about_id",
                "target_column": "id",
                "cardinality": "many-to-one",
                "alias": "ABOUT",
            },
        ],
        "roles": [
            {
                "id": _ROLE,
                "description": "Reads people and firms, relating them freely.",
                "capabilities": ["query_development", "full_results", "ignore_relationships"],
                "domain_access": ["*"],
            }
        ],
    }


@pytest_asyncio.fixture(scope="module", params=["duckdb", "pg", "trino"])
async def server(request, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer, drop_org_schema

    await _on_pg(
        f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE",
        f"CREATE SCHEMA {_SCHEMA}",
        *source_login.grant_statements(_SCHEMA),
        *_DDL,
    )
    config = tmp_path_factory.mktemp("optional_where") / "config.yaml"
    config.write_text(yaml.safe_dump(_config()))
    org = f"optional_where_{request.param}"
    instance = IsolatedServer(org, engine=request.param, config=str(config), enable_bolt=True)
    instance.start()
    try:
        yield instance
    finally:
        instance.stop_process()
        await _on_pg(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await drop_org_schema(org)


async def _over_http(server, query: str, role: str) -> list[dict]:
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120) as client:
        answer = await client.post(
            "/data/cypher", json={"query": query}, headers={"X-Provisa-Role": role}
        )
    assert answer.status_code == 200, answer.text
    return answer.json()["rows"]


async def _over_bolt(server, query: str, role: str) -> list[dict]:
    from neo4j import AsyncGraphDatabase

    url = f"bolt://127.0.0.1:{server.bolt_port}"
    async with (
        AsyncGraphDatabase.driver(url, auth=(role, "")) as driver,
        driver.session() as session,
    ):
        return await (await session.run(query)).data()


_SURFACES = {"http": _over_http, "bolt": _over_bolt}

#: Each statement, what it returns, and the rows Neo4j's rule gives, counted by hand.
_STATEMENTS = {
    "one hop, no condition": (
        "MATCH (a:People) OPTIONAL MATCH (a)-[:LIKES]->(b:People) RETURN a.name AS a, b.name AS b",
        ("a", "b"),
        [("Ann", "Bo"), ("Ann", "Cy"), ("Bo", "Cy"), ("Cy", "Di"), ("Di", None)],
    ),
    "one hop": (
        "MATCH (a:People) OPTIONAL MATCH (a)-[:LIKES]->(b:People) WHERE a.age < b.age "
        "RETURN a.name AS a, b.name AS b",
        ("a", "b"),
        [("Ann", "Cy"), ("Bo", "Cy"), ("Cy", None), ("Di", None)],
    ),
    "two hops": (
        "MATCH (a:People) OPTIONAL MATCH (a)-[:LIKES]->(b:People)-[:OWNS]->(c:Firms) "
        "WHERE b.age > c.age RETURN a.name AS a, b.name AS b, c.name AS c",
        ("a", "b", "c"),
        [("Ann", "Cy", "Acme"), ("Bo", "Cy", "Acme"), ("Cy", None, None), ("Di", None, None)],
    ),
    "three hops": (
        "MATCH (a:People) OPTIONAL MATCH (a)-[:LIKES]->(b:People)-[:LIKES]->(c:People)"
        "-[:OWNS]->(d:Firms) WHERE b.age + 20 < d.age "
        "RETURN a.name AS a, b.name AS b, c.name AS c, d.name AS d",
        ("a", "b", "c", "d"),
        [("Ann", "Bo", "Cy", "Beta"), *((n, None, None, None) for n in ("Bo", "Cy", "Di"))],
    ),
    "between two nodes matched before": (
        "MATCH (a:People), (b:People) OPTIONAL MATCH (a)-[r:KNOWS]->(b) WHERE a.age < b.age "
        "RETURN count(*) AS pairs, count(r) AS known",
        ("pairs", "known"),
        [(16, 1)],
    ),
    # A foreign key of a table to itself, read either way: Bo's two, never one there and back.
    "two relationships of one foreign key": (
        "MATCH (a:People)-[:KNOWS]-(b:People)-[:KNOWS]-(c:People) "
        "RETURN a.name AS a, b.name AS b, c.name AS c",
        ("a", "b", "c"),
        [("Ann", "Bo", "Cy"), ("Cy", "Bo", "Ann")],
    ),
}


#: The same, for a role held to the registered relationships: every table the statement's joins
#: read, in one another's conditions too, is related along one.
_BOUND_STATEMENTS = {
    "one hop, no condition": _STATEMENTS["one hop, no condition"],
    "two hops, one node's condition": (
        "MATCH (a:People) OPTIONAL MATCH (a)-[:LIKES]->(b:People)-[:OWNS]->(c:Firms) "
        "WHERE b.age > 45 RETURN a.name AS a, b.name AS b, c.name AS c",
        ("a", "b", "c"),
        [
            ("Ann", "Cy", "Acme"),
            ("Ann", "Cy", "Beta"),
            ("Bo", "Cy", "Acme"),
            ("Bo", "Cy", "Beta"),
            ("Cy", None, None),
            ("Di", None, None),
        ],
    ),
    "three hops, one node's condition": (
        "MATCH (a:People) OPTIONAL MATCH (a)-[:LIKES]->(b:People)-[:LIKES]->(c:People)"
        "-[:OWNS]->(d:Firms) WHERE c.age > 45 "
        "RETURN a.name AS a, b.name AS b, c.name AS c, d.name AS d",
        ("a", "b", "c", "d"),
        [
            ("Ann", "Bo", "Cy", "Acme"),
            ("Ann", "Bo", "Cy", "Beta"),
            *((n, None, None, None) for n in ("Bo", "Cy", "Di")),
        ],
    ),
    "two parts": (
        "MATCH (a:People) OPTIONAL MATCH (a)-[:KNOWS]->(b:People), (a)-[:OWNS]->(c:Firms) "
        "RETURN a.name AS a, b.name AS b, c.name AS c",
        ("a", "b", "c"),
        [("Ann", None, None), ("Bo", "Cy", "Acme"), ("Cy", None, None), ("Di", None, None)],
    ),
    # A MATCH takes a relationship once (issue #443): Ann likes two people, the others one each.
    "two relationships of one junction": (
        "MATCH (b:People)<-[:LIKES]-(a:People)-[:LIKES]->(c:People) "
        "RETURN a.name AS a, b.name AS b, c.name AS c",
        ("a", "b", "c"),
        [("Ann", "Bo", "Cy"), ("Ann", "Cy", "Bo")],
    ),
    "three relationships of one junction": (
        "MATCH (a:People)-[:LIKES]->(b:People)<-[:LIKES]-(c:People)-[:LIKES]->(d:People) "
        "RETURN a.name AS a, b.name AS b, c.name AS c, d.name AS d",
        ("a", "b", "c", "d"),
        [("Bo", "Cy", "Ann", "Bo")],
    ),
    # A row with no key is told apart from every row, itself included, as nothing equals a null.
    "two relationships of one foreign key, a key missing": (
        "MATCH (n:Notes)-[:ABOUT]->(a:People)<-[:ABOUT]-(m:Notes) "
        "RETURN n.name AS n, a.name AS a, m.name AS m",
        ("n", "a", "m"),
        [("kept", "Ann", "loose"), ("loose", "Ann", "kept"), ("loose", "Ann", "loose")],
    ),
    "two relationships of one junction, or none": (
        "MATCH (a:People) OPTIONAL MATCH (a)-[:LIKES]->(b:People)<-[:LIKES]-(c:People) "
        "RETURN a.name AS a, b.name AS b, c.name AS c",
        ("a", "b", "c"),
        [("Ann", "Cy", "Bo"), ("Bo", "Cy", "Ann"), ("Cy", None, None), ("Di", None, None)],
    ),
    "two relationships of one foreign key, or none": (
        "MATCH (a:People) OPTIONAL MATCH (a)-[:KNOWS]->(b:People)<-[:KNOWS]-(c:People) "
        "RETURN a.name AS a, b.name AS b, c.name AS c",
        ("a", "b", "c"),
        [(n, None, None) for n in ("Ann", "Bo", "Cy", "Di")],
    ),
    "two relationships of one junction, counted": (
        "MATCH (a:People) RETURN a.name AS a, "
        "COUNT { (a)-[:LIKES]->(b:People)<-[:LIKES]-(c:People) } AS n",
        ("a", "n"),
        [("Ann", 1), ("Bo", 1), ("Cy", 0), ("Di", 0)],
    ),
    "two relationships of one junction exist": (
        "MATCH (a:People) WHERE EXISTS { (a)-[:LIKES]->(b:People)<-[:LIKES]-(c:People) } "
        "RETURN a.name AS a",
        ("a",),
        [("Ann",), ("Bo",)],
    ),
}

_CASES = [
    pytest.param(role, *case, id=f"{role}: {name}")
    for role, statements in ((_ROLE, _STATEMENTS), (_BOUND, _BOUND_STATEMENTS))
    for name, case in statements.items()
]


@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize(("role", "query", "columns", "counted"), _CASES)
async def test_the_rows_neo4j_gives(server, role, query, columns, counted, surface):
    rows = await _SURFACES[surface](server, query, role)
    assert sorted((tuple(r[c] for c in columns) for r in rows), key=repr) == counted
