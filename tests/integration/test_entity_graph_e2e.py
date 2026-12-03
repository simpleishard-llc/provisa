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

* level 1: a table of legal entities whose ``lei`` and ``legal_name`` columns are grounded to the
  entity's term as an identifier (kind ``lei``) and a name (amended 2026-12-01);
* level 2: a table of relationship records (child, parent, kind) whose ``child`` is grounded as an
  identifier too, and whose registered relationship ``parent`` -> level 1's ``lei`` is an
  association (amended 2026-12-01: edges follow from the relationship kind, REQ-2371). The one
  type on the list relates a LEI to itself, so its direction waits in the entity relationship
  review, where a steward accepts ``CHILD_OF`` (``PARENT_OF`` from parent to child): every row
  states it.

When the edges are built:

* the domain's edge table holds one edge per row, between the hub rows its ends resolve to;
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
    "MATCH (a:Lei)-[:PARENT_OF*]->(c:Lei) WHERE c.display_name = 'Alpha Ltd' "
    "RETURN a.display_name AS ancestor ORDER BY ancestor"
)


#: Each table's key, which locates an entity source's rows (REQ-2281 amended 2026-12-02).
_KEYS = {("level1", "lei"), ("level2", "child"), ("level2", "parent")}


def _table(table: str, columns: list[str]) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": "gleif",
        "schema": "public",
        "table": table,
        "columns": [
            {
                "name": c,
                "data_type": "varchar",
                "visible_to": _ROLES,
                "is_primary_key": (table, c) in _KEYS,
            }
            for c in columns
        ],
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
        "relationships": [
            {
                "id": "level2-parent",
                "source_table_id": "level2",
                "target_table_id": "level1",
                "source_column": "parent",
                "target_column": "lei",
                "cardinality": "many-to-one",
            }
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
        conn.execute(
            sa.text(
                "CREATE TABLE public.level2 (child text, parent text, kind text, "
                "PRIMARY KEY (child, parent))"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO public.level2 VALUES "
                "('A1', 'B2', 'IS_DIRECTLY_CONSOLIDATED_BY'), "
                "('B2', 'C3', 'IS_DIRECTLY_CONSOLIDATED_BY'), "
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


def _ground(
    boot,
    term_id: int,
    sources: list[tuple[int, str, str, str | None]],
    *,
    key_columns: "set[tuple[int, str]] | None" = None,
) -> None:
    """Ground each (table, column) to the term, and confirm its role and key space.

    Key columns are auto-placed on their class term by derivation (REQ-2141); refs/move is blocked
    for them.  Pass ``key_columns`` as a set of ``(table_id, column_name)`` pairs to skip
    refs/move for those columns (their KIND_OF edge must be added by the caller beforehand).
    """
    for table_id, column, role, space in sources:
        if key_columns is None or (table_id, column) not in key_columns:
            moved = _steward(
                boot,
                "POST",
                "/admin/glossary/refs/move",
                {"table_id": table_id, "column_name": column, "to_term_id": term_id},
            )
            assert moved["ok"] is True and "requested" not in moved, moved
        confirmed = _steward(
            boot,
            "PUT",
            f"/admin/entities/groundings/{table_id}/{column}",
            {"role": role, "key_space": space},
        )
        assert "requested" not in confirmed, confirmed


@pytest.fixture(scope="module")
def graph(server):
    """Entity lei, fed by level 1's LEI and name and level 2's child; type PARENT_OF on the list;
    level 2's parent relationship, an association, waiting in the review for its direction and
    accepted as CHILD_OF; hubs and edges built."""
    term = _steward(
        server,
        "POST",
        "/admin/glossary/terms",
        {"name": "lei", "definition": "A legal entity, by its LEI", "domains": ["entities"]},
    )
    tables = {
        t["tableName"]: t["id"]
        for t in _admin_graphql(server, "{ tables { id tableName } }")["tables"]
    }
    # level1.lei and level2.child are key columns: refs/move is blocked (REQ-2141).
    # Link each table's class term as a kind of the entity term so kind_of_closure(lei)
    # reaches them and their key-column refs become the entity's groundings.
    all_terms = _steward(server, "GET", "/admin/glossary/terms")
    class_term_ids = {t["name"]: t["id"] for t in all_terms}
    for table_name in ("level1", "level2"):
        _steward(
            server,
            "POST",
            f"/admin/glossary/terms/{class_term_ids[table_name]}/edges",
            {"to_term_id": term["id"], "rel_type": "KIND_OF"},
        )
    _ground(
        server,
        term["id"],
        [
            (tables["level1"], "lei", "identifier", "lei"),
            (tables["level1"], "legal_name", "name", None),
            (tables["level2"], "child", "identifier", "lei"),
        ],
        key_columns={(tables["level1"], "lei"), (tables["level2"], "child")},
    )
    assert _steward(server, "POST", "/admin/entities", {"term_id": term["id"]}) == {"name": "lei"}
    assert _steward(server, "POST", "/admin/entities/lei/refresh")["scan"]["state"] == "built"
    assert _steward(
        server,
        "POST",
        "/admin/entity-graph/types",
        {
            "name": "PARENT_OF",
            "from_entity": "lei",
            "to_entity": "lei",
            "inverse_name": "CHILD_OF",
            "hierarchical": True,
            "transitive": True,
        },
    ) == {"name": "PARENT_OF"}
    review = _steward(server, "GET", "/admin/entity-graph/review")
    [waiting] = [i for i in review["items"] if i["relationship_id"] == "level2-parent"]
    assert waiting["options"] == ["PARENT_OF", "CHILD_OF"], waiting
    accepted = _steward(
        server,
        "POST",
        "/admin/entity-graph/review/accept",
        {"choices": {"level2-parent": "CHILD_OF"}},
    )
    assert accepted["scan"]["state"] == "built", accepted
    return server


def _keys(boot) -> dict[str, str]:
    """Each hub row's key, by its LEI."""
    rows = _sql(
        boot,
        "steward",
        "org_admin",
        "SELECT hub_key, value FROM entities.lei__values WHERE role = 'identifier'",
    )
    return {r["value"]: r["hub_key"] for r in rows}


def test_the_domains_edge_table_holds_one_edge_per_row(graph):
    k = _keys(graph)
    rows = _sql(
        graph,
        "ana",
        "gleif_analyst",
        "SELECT from_key, type, to_key, score, origin, source_table FROM gleif.gleif_entity_edges",
    )
    assert sorted((r["from_key"], r["type"], r["to_key"]) for r in rows) == sorted(
        [
            (k["B2"], "PARENT_OF", k["A1"]),
            (k["C3"], "PARENT_OF", k["B2"]),
            (k["A1"], "PARENT_OF", k["Z9"]),
        ]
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
    assert [r["ancestor"] for r in body["rows"]] == ["Beta Holdings", "Gamma Group"]


def _vocabulary(boot, user: str, role: str) -> dict:
    return _call(boot, user, role, "GET", "/data/sparql/vocabulary")


def _sparql(boot, user: str, role: str) -> tuple[int, str]:
    vocabulary = _vocabulary(boot, "ana", "gleif_analyst")
    [edge] = [e["iri"] for e in vocabulary["edges"] if e["type"] == "PARENT_OF"]
    [value] = [p["iri"] for p in vocabulary["predicates"] if p["iri"].endswith("/lei#display_name")]
    query = (
        f'SELECT ?ancestor WHERE {{ ?c <{value}> "Alpha Ltd" . ?a <{edge}>+ ?c . '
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
    assert [b["ancestor"]["value"] for b in bindings] == ["Beta Holdings", "Gamma Group"]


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
            "edge_type": "PARENT_OF",
            "from_key": k["C3"],
            "to_key": k["B2"],
            "domain_id": "gleif",
            "reason": "consolidation ended",
        },
    )
    assert _steward(graph, "POST", "/admin/entity-graph/refresh")["scan"]["state"] == "built"
    status, body = _cypher(graph, "ana", "gleif_analyst", _ANCESTORS)
    assert status == 200, body
    assert [r["ancestor"] for r in body["rows"]] == ["Beta Holdings"]
