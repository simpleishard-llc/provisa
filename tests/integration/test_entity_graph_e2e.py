# Copyright (c) 2026 Kenneth Stott
# Canary: 2d8b6e41-7f30-4c95-a1e2-95c0b3d7f618
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-11-30): entities form a graph, on one real server with auth enforced,
over a GLEIF-shaped reference domain registered as ordinary tables.

* level 1: a table of legal entities whose ``lei`` column is tagged ``entity:lei``;
* level 2: a table of relationship records (child, parent, kind), declared by a steward of the
  domain to state ``parent_of`` from parent to child for the kind
  ``IS_DIRECTLY_CONSOLIDATED_BY``; its other kinds map to no type and state nothing.

When the edges are built:

* the domain's edge table holds one edge per mapped row, between the hub keys of the values;
* Cypher walks the hierarchy as a variable-length path: the ancestors of A1;
* SPARQL walks it as a property path: the same ancestors;
* a reader of the hubs without the domain's edge table sees no edges, on any front door;
* an excluded edge is withdrawn from the walk at the next refresh.

Lands on the TEST instance only: one real server over a database the harness creates."""

# Requirements: REQ-2281

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

import bcrypt
import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_PASSWORD = "correct horse"
_READS = ["query_development", "full_results"]
_ROLES = ["org_admin", "gleif_analyst", "hub_reader"]
_ANCESTORS = (
    "MATCH (a:Lei)-[:PARENT_OF*]->(c:Lei) WHERE c.canonical_value = 'A1' "
    "RETURN a.canonical_value AS ancestor ORDER BY ancestor"
)


def _table(table: str, columns: list[str]) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": "gleif",
        "schema": "public",
        "table": table,
        "columns": [{"name": c, "data_type": "varchar", "visible_to": _ROLES} for c in columns],
    }


def _user(name: str, roles: list[str]) -> dict:
    hashed = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt()).decode()
    return {"username": name, "password_hash": hashed, "roles": roles}


def _model() -> dict:
    return {
        "naming": {"convention": "snake"},
        "auth": {
            "provider": "simple",
            "allow_simple_auth": True,
            "jwt_secret": "entity-graph-scenario-test-signing-key",
            "default_role": "hub_reader",
            "simple": {
                "users": [
                    _user("steward", ["org_admin"]),
                    _user("ana", ["gleif_analyst"]),
                    _user("hugo", ["hub_reader"]),
                ]
            },
        },
        "domains": [{"id": "gleif", "description": "GLEIF reference data"}],
        "tables": [
            _table("level1", ["lei", "legal_name"]),
            _table("level2", ["child", "parent", "kind"]),
        ],
        "roles": [
            {
                "description": "Reads the GLEIF domain and the Entities domain.",
                "id": "gleif_analyst",
                "capabilities": [*_READS, "glossary_read"],
                "domain_access": ["gleif", "entities"],
            },
            {
                "description": "Reads the Entities domain only: the hubs, not GLEIF's edges.",
                "id": "hub_reader",
                "capabilities": [*_READS, "glossary_read"],
                "domain_access": ["entities"],
            },
        ],
    }


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config=_model(),
        env={"PROVISA_REDIRECT_ENABLED": "false", "PROVISA_PUBLIC_URL": "http://graph.test"},
    )
    boot.create_database()
    own = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    with own.connect() as conn:
        conn.execute(sa.text("CREATE TABLE public.level1 (lei text PRIMARY KEY, legal_name text)"))
        conn.execute(
            sa.text(
                "INSERT INTO public.level1 VALUES "
                "('A1', 'Alpha Ltd'), ('B2', 'Beta Holdings'), ('C3', 'Gamma Group'), "
                "('Z9', 'Zeta Branch')"
            )
        )
        conn.execute(sa.text("CREATE TABLE public.level2 (child text, parent text, kind text)"))
        conn.execute(
            sa.text(
                "INSERT INTO public.level2 VALUES "
                "('A1', 'B2', 'IS_DIRECTLY_CONSOLIDATED_BY'), "
                "('B2', 'C3', 'IS_DIRECTLY_CONSOLIDATED_BY'), "
                "('A1', 'C3', 'IS_ULTIMATELY_CONSOLIDATED_BY'), "
                "('Z9', 'A1', 'IS_INTERNATIONAL_BRANCH_OF')"
            )
        )
    own.dispose()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _login(boot, user: str) -> str:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/auth/login",
        data=json.dumps({"username": user, "password": _PASSWORD}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())["access_token"]


def _raw(
    boot, user: str, role: str, method: str, path: str, data: bytes | None, content_type: str
) -> tuple[int, str]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=data,
        headers={
            "Content-Type": content_type,
            "Accept": "application/sparql-results+json, application/json",
            "Authorization": f"Bearer {_login(boot, user)}",
            "X-Provisa-Role": role,
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def _call(boot, user: str, role: str, method: str, path: str, body: dict | None = None) -> dict:
    status, text = _raw(
        boot,
        user,
        role,
        method,
        path,
        None if body is None else json.dumps(body).encode(),
        "application/json",
    )
    assert status == 200, f"{method} {path}: {status} {text}"
    return json.loads(text)


def _steward(boot, method: str, path: str, body: dict | None = None) -> dict:
    return _call(boot, "steward", "org_admin", method, path, body)


def _admin_graphql(boot, query: str) -> dict:
    out = _steward(boot, "POST", "/admin/graphql", {"query": query})
    assert "errors" not in out, out
    return out["data"]


def _sql(boot, user: str, role: str, statement: str) -> list[dict]:
    return _call(boot, user, role, "POST", "/data/sql", {"sql": statement})["data"]["sql"]


@pytest.fixture(scope="module")
def graph(server):
    """Entity lei, fed by level 1's lei column; type parent_of on the list; level 2 declared to
    state it by its kind column; hubs and edges built."""
    term = _steward(
        server,
        "POST",
        "/admin/glossary/terms",
        {"name": "lei", "definition": "A Legal Entity Identifier", "domains": ["entities"]},
    )
    assert _steward(
        server, "POST", "/admin/entities", {"term_id": term["id"], "rules": ["trim"]}
    ) == {"name": "lei"}
    tables = {
        t["tableName"]: t["id"]
        for t in _admin_graphql(server, "{ tables { id tableName } }")["tables"]
    }
    assignment = (
        f'{{tagId: "entity:lei", objectType: "column", tableId: {tables["level1"]}, '
        'columnName: "lei"}'
    )
    tagged = _admin_graphql(
        server, f"mutation {{ assignTag(input: {assignment}) {{ success message }} }}"
    )["assignTag"]
    assert tagged["success"], tagged["message"]
    assert _steward(server, "POST", "/admin/entities/lei/refresh")["scan"]["state"] == "built"
    assert _steward(
        server,
        "POST",
        "/admin/entity-graph/types",
        {
            "name": "parent_of",
            "from_entity": "lei",
            "to_entity": "lei",
            "inverse_name": "child_of",
            "hierarchical": True,
            "transitive": True,
        },
    ) == {"name": "parent_of"}
    declared = _steward(
        server,
        "POST",
        "/admin/entity-graph/declarations",
        {
            "table_id": tables["level2"],
            "from_column": "parent",
            "to_column": "child",
            "kind_column": "kind",
            "kind_map": {"IS_DIRECTLY_CONSOLIDATED_BY": "parent_of"},
        },
    )
    assert declared["scan"]["state"] == "built", declared
    return server


def _keys(boot) -> dict[str, str]:
    rows = _sql(boot, "steward", "org_admin", "SELECT hub_key, canonical_value FROM entities.lei")
    return {r["canonical_value"]: r["hub_key"] for r in rows}


def test_the_domains_edge_table_holds_one_edge_per_mapped_row(graph):
    k = _keys(graph)
    rows = _sql(
        graph,
        "ana",
        "gleif_analyst",
        "SELECT from_key, type, to_key, score, origin, source_table FROM gleif.gleif_entity_edges",
    )
    assert sorted((r["from_key"], r["type"], r["to_key"]) for r in rows) == sorted(
        [(k["B2"], "parent_of", k["A1"]), (k["C3"], "parent_of", k["B2"])]
    )
    assert {(r["score"], r["origin"], r["source_table"]) for r in rows} == {
        (1.0, "declared", "level2")
    }


def _cypher(boot, user: str, role: str, query: str) -> tuple[int, dict]:
    status, text = _raw(
        boot,
        user,
        role,
        "POST",
        "/data/cypher",
        json.dumps({"query": query}).encode(),
        "application/json",
    )
    return status, json.loads(text)


def test_cypher_walks_the_hierarchy_as_a_variable_length_path(graph):
    status, body = _cypher(graph, "ana", "gleif_analyst", _ANCESTORS)
    assert status == 200, body
    assert [r["ancestor"] for r in body["rows"]] == ["B2", "C3"]


def _vocabulary(boot, user: str, role: str) -> dict:
    return _call(boot, user, role, "GET", "/data/sparql/vocabulary")


def _sparql(boot, user: str, role: str) -> tuple[int, str]:
    vocabulary = _vocabulary(boot, "ana", "gleif_analyst")
    [edge] = [e["iri"] for e in vocabulary["edges"] if e["type"] == "PARENT_OF"]
    [value] = [
        p["iri"] for p in vocabulary["predicates"] if p["iri"].endswith("/lei#canonical_value")
    ]
    query = (
        f'SELECT ?ancestor WHERE {{ ?c <{value}> "A1" . ?a <{edge}>+ ?c . '
        f"?a <{value}> ?ancestor }} ORDER BY ?ancestor"
    )
    return _raw(
        boot,
        user,
        role,
        "POST",
        "/data/sparql",
        urllib.parse.urlencode({"query": query}).encode(),
        "application/x-www-form-urlencoded",
    )


def test_sparql_walks_the_hierarchy_as_a_property_path(graph):
    status, text = _sparql(graph, "ana", "gleif_analyst")
    assert status == 200, text
    bindings = json.loads(text)["results"]["bindings"]
    assert [b["ancestor"]["value"] for b in bindings] == ["B2", "C3"]


def test_a_reader_without_the_domains_edge_table_sees_no_edges(graph):
    # The hub is the reader's to read; the domain's edge table is not.
    assert len(_sql(graph, "hugo", "hub_reader", "SELECT hub_key FROM entities.lei")) == 4
    status, _ = _raw(
        graph,
        "hugo",
        "hub_reader",
        "POST",
        "/data/sql",
        json.dumps({"sql": "SELECT from_key FROM gleif.gleif_entity_edges"}).encode(),
        "application/json",
    )
    assert status != 200
    assert [
        e for e in _vocabulary(graph, "hugo", "hub_reader")["edges"] if e["type"] == ("PARENT_OF")
    ] == []
    status, body = _cypher(graph, "hugo", "hub_reader", _ANCESTORS)
    assert status != 200, body
    assert "PARENT_OF" in json.dumps(body), body


def test_an_excluded_edge_leaves_the_walk_at_the_next_refresh(graph):
    k = _keys(graph)
    _steward(
        graph,
        "POST",
        "/admin/entity-graph/exclusions",
        {
            "edge_type": "parent_of",
            "from_key": k["C3"],
            "to_key": k["B2"],
            "domain_id": "gleif",
            "reason": "consolidation ended",
        },
    )
    assert _steward(graph, "POST", "/admin/entity-graph/refresh")["scan"]["state"] == "built"
    status, body = _cypher(graph, "ana", "gleif_analyst", _ANCESTORS)
    assert status == 200, body
    assert [r["ancestor"] for r in body["rows"]] == ["B2"]
