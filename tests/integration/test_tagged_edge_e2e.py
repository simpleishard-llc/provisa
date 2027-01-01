# Copyright (c) 2026 Kenneth Stott
# Canary: c40e7d92-1f5b-4a83-9d6c-08b3a5e7f214
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-2268): a tagged table or column has a direct TAGGED edge to its tag in the Cypher graph,
read over HTTP and over Bolt on a booted server, and changed by nothing but the tags.

Two domains: sales.orders (email; home_address; margin, no value of which the reader is served), and
people.staff (id, listed to every role; salary). The configuration tags both tables, the salary and
the margin "approved", and the term home_address means "pii"; a signed-in steward then tags
orders.email. Two roles read sales alone, one of them with no right to the catalog. An edge says who
applied its tag, so a role reads it where it reads the tag's assignment: in its object's domain."""

# Requirements: REQ-2268, REQ-1585

from __future__ import annotations

import base64
import json
import os
from contextlib import asynccontextmanager

import bcrypt
import httpx
import pytest
import pytest_asyncio
import yaml

from tests import source_login

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

pytest.importorskip("duckdb")

_ADMIN = "org_admin"
_READER = "sales_reader"
#: Reads what the reader does, and holds no catalog_read.
_NO_CATALOG = "sales_no_catalog"
_ORG = "tagged_edge_e2e"
_SCHEMA = "tagged_e2e"
#: Each role's one member, named for it, signed in with the one test password.
_PASSWORD = "tagged-edge-e2e-password"
_AUTH = {
    "provider": "simple",
    "allow_simple_auth": True,
    "jwt_secret": "tagged-edge-e2e-signing-key-not-a-secret",
    "simple": {
        "users": [
            {
                "username": role,
                "password_hash": bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt(4)).decode(),
                "roles": [role],
            }
            for role in (_ADMIN, _READER, _NO_CATALOG)
        ]
    },
    "role_mapping": [],
    "default_role": _READER,
}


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


def _table(domain: str, name: str, columns: list[dict]) -> dict:
    return {
        "source_id": "tagged-pg",
        "domain_id": domain,
        "schema": _SCHEMA,
        "table": name,
        "columns": columns,
    }


def _config() -> dict:
    both = [_ADMIN, _READER, _NO_CATALOG]
    ref = f"tagged-pg.{_SCHEMA}"
    return {
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        # SPARQL names each subject under the public address.
        "server": {"public_url": "http://tagged-edge.example.test"},
        "domains": [
            {"id": "sales", "description": "Sales"},
            {"id": "people", "description": "People"},
        ],
        "sources": [
            {
                "id": "tagged-pg",
                "type": "postgresql",
                "host": "${env:PG_HOST}",
                "port": "${env:PG_PORT}",
                "database": "${env:PG_DATABASE}",
                **source_login.credentials(),
            }
        ],
        "tables": [
            _table(
                "sales",
                "orders",
                [
                    {"name": "id", "data_type": "integer", "visible_to": both},
                    {"name": "email", "data_type": "varchar", "visible_to": both},
                    {"name": "home_address", "data_type": "varchar", "visible_to": both},
                    {"name": "margin", "data_type": "integer", "visible_to": [_ADMIN]},
                ],
            ),
            _table(
                "people",
                "staff",
                [
                    {
                        "name": "id",
                        "data_type": "integer",
                        "visible_to": [_ADMIN],
                        "scope": "listed",
                    },
                    {"name": "salary", "data_type": "integer", "visible_to": [_ADMIN]},
                ],
            ),
        ],
        "tags": [{"id": "approved", "description": "Approved", "applies_to": ["table", "column"]}],
        "glossary_terms": [
            {"name": "home address", "definition": "Where a person lives", "domains": ["sales"]}
        ],
        "tag_assignments": [
            {
                "tag_id": "pii",
                "object_type": "term",
                "term": "home address",
                "reason": "an address identifies a person",
            },
            {
                "tag_id": "approved",
                "object_type": "column",
                "table_ref": f"{ref}.orders",
                "column_name": "margin",
            },
            {"tag_id": "approved", "object_type": "table", "table_ref": f"{ref}.orders"},
            {"tag_id": "approved", "object_type": "table", "table_ref": f"{ref}.staff"},
            {
                "tag_id": "approved",
                "object_type": "column",
                "table_ref": f"{ref}.staff",
                "column_name": "salary",
            },
        ],
        "roles": [
            {
                "id": _READER,
                "description": "Reads the sales domain and its catalog.",
                "capabilities": ["catalog_read", "query_development", "full_results"],
                "domain_access": ["sales"],
            },
            {
                "id": _NO_CATALOG,
                "description": "Reads the sales domain, and not its catalog.",
                "capabilities": ["query_development", "full_results"],
                "domain_access": ["sales"],
            },
        ],
    }


async def _token(server, role: str) -> str:
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120) as client:
        login = await client.post("/auth/login", json={"username": role, "password": _PASSWORD})
    assert login.status_code == 200, login.text
    return login.json()["access_token"]


async def _headers(server, role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {await _token(server, role)}", "X-Provisa-Role": role}


async def _user_id(server, role: str) -> str:
    """The id the member signs in as: its token's subject."""
    claims = (await _token(server, role)).split(".")[1]
    return json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["sub"]


async def _admin(server, query: str) -> dict:
    headers = await _headers(server, _ADMIN)
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120) as client:
        answer = await client.post("/admin/graphql", json={"query": query}, headers=headers)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert "errors" not in body, body
    return body["data"]


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def server(tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    async with _pg() as conn:
        for statement in (
            f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE",
            f"CREATE SCHEMA {_SCHEMA}",
            *source_login.grant_statements(_SCHEMA),
            f"CREATE TABLE {_SCHEMA}.orders (id int PRIMARY KEY, email text, "
            "home_address text, margin int)",
            f"CREATE TABLE {_SCHEMA}.staff (id int PRIMARY KEY, salary int)",
        ):
            await conn.execute(statement)
    config = tmp_path_factory.mktemp("tagged_edge") / "config.yaml"
    config.write_text(yaml.safe_dump(_config()))
    srv = IsolatedServer(
        _ORG,
        engine="duckdb",
        config=str(config),
        control_plane="own",
        enable_bolt=True,
        auth=_AUTH,
    )
    try:
        srv.start()
        [orders] = [
            t["id"]
            for t in (await _admin(srv, "{ tables { id tableName } }"))["tables"]
            if t["tableName"] == "orders"
        ]
        tagged = await _admin(
            srv,
            'mutation { assignTag(input: {tagId: "approved", objectType: "column", '
            f'tableId: {orders}, columnName: "email"}}) {{ success message }} }}',
        )
        assert tagged["assignTag"]["success"], tagged
        yield srv
    finally:
        srv.stop_process()
        async with _pg() as conn:
            await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")


async def _post(server, query: str, role: str) -> httpx.Response:
    headers = await _headers(server, role)
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120) as client:
        return await client.post("/data/cypher", json={"query": query}, headers=headers)


async def _over_http(server, query: str, role: str) -> list[dict]:
    answer = await _post(server, query, role)
    assert answer.status_code == 200, f"{answer.text}\n{server.dump_stderr_debug()[-4000:]}"
    return [
        {
            k: v["properties"] if isinstance(v, dict) and "properties" in v else v
            for k, v in row.items()
        }
        for row in answer.json()["rows"]
    ]


@asynccontextmanager
async def _bolt(server, role: str):
    """A session on the role's database that shows the operation's domains, the catalog's among
    them."""
    from neo4j import AsyncGraphDatabase

    url = f"bolt://127.0.0.1:{server.bolt_port}"
    async with (
        AsyncGraphDatabase.driver(url, auth=(role, _PASSWORD)) as driver,
        driver.session(database=f"provisa_ops_{role}") as session,
    ):
        yield session


async def _over_bolt(server, query: str, role: str) -> list[dict]:
    from neo4j.graph import Entity

    async with _bolt(server, role) as session:
        result = await session.run(query)
        return [
            {k: dict(v.items()) if isinstance(v, Entity) else v for k, v in record.items()}
            async for record in result
        ]


_SURFACES = {"http": _over_http, "bolt": _over_bolt}
_surfaces = pytest.mark.parametrize("surface", list(_SURFACES))

#: The requirement's statement, of a tag of this model, by the label the graph serves a tag under.
_SCENARIO = "MATCH (c)-[t:TAGGED]->(g:Tags {name: 'approved'}) RETURN c, t, g"


def _named(rows: list[dict]) -> list[str]:
    """Each row's tagged end: a column by its own name, a table by its."""
    return sorted(r["c"].get("columnName") or r["c"]["tableName"] for r in rows)


@_surfaces
async def test_the_edge_reaches_every_tagged_table_and_column(server, surface):
    rows = await _SURFACES[surface](server, _SCENARIO, _ADMIN)
    assert _named(rows) == ["email", "margin", "orders", "salary", "staff"], rows
    assert {r["g"]["name"] for r in rows} == {"approved"}


@_surfaces
async def test_the_edge_says_who_applied_the_tag_when_and_its_origin(server, surface):
    rows = await _SURFACES[surface](server, _SCENARIO, _ADMIN)
    [edge] = [r["t"] for r in rows if r["c"].get("columnName") == "email"]
    assert edge["origin"] == "person", edge
    assert edge["appliedBy"] == await _user_id(server, _ADMIN), edge
    assert edge["appliedAt"], edge
    assert edge["tagId"] == "approved", edge
    assert edge.get("term") is None, edge


@_surfaces
@pytest.mark.parametrize("role", [_ADMIN, _READER])
async def test_the_edge_names_the_glossary_term_a_column_has_its_tag_through(server, surface, role):
    rows = await _SURFACES[surface](server, _SCENARIO.replace("approved", "pii"), role)
    [edge] = [r["t"] for r in rows if r["c"].get("columnName") == "home_address"]
    assert edge["term"] == "home address", edge
    assert edge["origin"] == "person", edge


@_surfaces
async def test_a_role_gets_only_the_tags_of_its_own_domains(server, surface):
    """staff is listed to the role: it reads that table's name and its listed column, and not who
    tagged it. Of a table it reads the catalog names every column, the margin it is served no value
    of too."""
    rows = await _SURFACES[surface](server, _SCENARIO, _READER)
    assert _named(rows) == ["email", "margin", "orders"], rows
    nodes = await _SURFACES[surface](
        server, "MATCH (c:TableColumns) RETURN c.columnName AS name", _READER
    )
    shown = {r["name"] for r in nodes}
    assert {"email", "margin"} <= shown and "salary" not in shown, shown


async def _sql(server, query: str, role: str) -> httpx.Response:
    headers = await _headers(server, role)
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120) as client:
        return await client.post("/data/sql", json={"sql": query}, headers=headers)


async def test_the_junction_names_no_column_the_role_is_not_told_of(server):
    read = await _sql(server, "SELECT * FROM meta.tagged", _READER)
    assert read.status_code == 200, read.text
    assert "email" in read.text and "salary" not in read.text


async def test_the_junction_is_read_as_the_tags_assignments_are(server):
    """The same objects and tags as tag_instances answers the role, and no other domain's."""
    of_edge = await _sql(server, "SELECT object_key, tag_id FROM meta.tagged", _READER)
    of_tag = await _sql(
        server,
        "SELECT object_key, tag_id FROM meta.tag_instances "
        "WHERE via IN ('assigned', 'inherited') AND object_kind IN ('table', 'column')",
        _READER,
    )
    assert (of_edge.status_code, of_tag.status_code) == (200, 200), of_edge.text + of_tag.text
    edges, tags = (
        sorted((r["object_key"], r["tag_id"]) for r in answer.json()["data"]["sql"])
        for answer in (of_edge, of_tag)
    )
    assert edges == tags
    assert len(edges) == 4, edges  # orders, its email and its margin; home_address by its term


async def test_a_role_with_no_right_to_the_catalog_reads_no_edge(server):
    """Refused as meta.tag_instances refuses it."""
    edge = await _sql(server, "SELECT applied_by FROM meta.tagged", _NO_CATALOG)
    tag = await _sql(server, "SELECT decided_by FROM meta.tag_instances", _NO_CATALOG)
    assert 400 <= tag.status_code < 500, tag.text
    assert edge.status_code == tag.status_code, edge.text


async def _sparql_tagged(server, role: str) -> list[str]:
    """The tables and columns SPARQL answers ``role`` as tagged approved, by name. The edge's own
    properties have no triple, and its junction no class."""
    headers = await _headers(server, role)
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120) as client:
        vocabulary = await client.get("/data/sparql/vocabulary", headers=headers)
        assert vocabulary.status_code == 200, vocabulary.text
        root = f"{vocabulary.json()['base']}/vocab"
        assert f"{root}/meta/tagged" not in vocabulary.text
        names = []
        for table, name in (("registered_tables", "tableName"), ("table_columns", "columnName")):
            answer = await client.post(
                "/data/sparql",
                content=f"SELECT ?n WHERE {{ ?c <{root}/meta/{table}#{name}> ?n ; "
                f"<{root}/rel/TAGGED> ?t . ?t <{root}/meta/tags#name> 'approved' }}",
                headers={
                    **headers,
                    "Content-Type": "application/sparql-query",
                    "Accept": "application/sparql-results+json",
                },
            )
            assert answer.status_code == 200, answer.text
            names += [b["n"]["value"] for b in answer.json()["results"]["bindings"]]
    return sorted(names)


async def test_sparql_reads_the_edge_by_the_same_rule(server):
    sales = ["email", "margin", "orders"]
    assert await _sparql_tagged(server, _ADMIN) == sorted([*sales, "salary", "staff"])
    assert await _sparql_tagged(server, _READER) == sales
    assert await _sparql_tagged(server, _NO_CATALOG) == []


@_surfaces
async def test_the_two_steps_through_the_assignment_still_answer(server, surface):
    rows = await _SURFACES[surface](
        server,
        "MATCH (c:TableColumns)-[:TAGGED]->(a:TagAssignments)-[:TAG]->(g:Tags {id: 'approved'}) "
        "RETURN c.columnName AS name",
        _ADMIN,
    )
    assert sorted(r["name"] for r in rows) == ["email", "margin", "salary"]


_WRITES = {
    "create": "MATCH (c:TableColumns {columnName: 'id'}), (g:Tags {id: 'approved'}) "
    "CREATE (c)-[:TAGGED]->(g)",
    "delete": "MATCH (c:TableColumns {columnName: 'email'})-[t:TAGGED]->(g:Tags) DELETE t",
}


@pytest.mark.parametrize("write", list(_WRITES))
async def test_no_cypher_write_changes_the_edge(server, write):
    from neo4j.exceptions import Neo4jError

    before = _named(await _over_http(server, _SCENARIO, _ADMIN))
    answer = await _post(server, _WRITES[write], _ADMIN)
    assert 400 <= answer.status_code < 500, answer.text
    async with _bolt(server, _ADMIN) as session:
        with pytest.raises(Neo4jError):
            await (await session.run(_WRITES[write])).consume()
    assert _named(await _over_http(server, _SCENARIO, _ADMIN)) == before


async def test_the_edge_is_not_on_the_relationships_page_and_cannot_be_saved_there(server):
    listed = await _admin(server, "{ relationships { id alias } }")
    assert not [r for r in listed["relationships"] if "tagged" in r["id"].lower()], listed
    assert "TAGGED" not in {r["alias"] for r in listed["relationships"]}
    saved = await _admin(
        server,
        'mutation { createRelationship(input: {id: "meta:table_columns:tagged", '
        'sourceTableId: "orders", targetTableId: "staff", sourceColumn: "id", '
        'targetColumn: "id", cardinality: "many-to-one"}) { success message } }',
    )
    assert not saved["createRelationship"]["success"], saved


async def test_taking_the_tag_off_takes_the_edge_off(server):
    [orders] = [
        t["id"]
        for t in (await _admin(server, "{ tables { id tableName } }"))["tables"]
        if t["tableName"] == "orders"
    ]
    on_id = f'{{tagId: "approved", objectType: "column", tableId: {orders}, columnName: "id"}}'
    before = _named(await _over_http(server, _SCENARIO, _ADMIN))
    for mutation, expected in (
        ("assignTag", sorted([*before, "id"])),
        ("unassignTag", before),
    ):
        done = await _admin(
            server, f"mutation {{ {mutation}(input: {on_id}) {{ success message }} }}"
        )
        assert done[mutation]["success"], done
        assert _named(await _over_http(server, _SCENARIO, _ADMIN)) == expected
