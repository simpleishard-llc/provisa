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
  identifier too, and whose registered relationship ``parent`` -> level 1's ``lei`` is
  hierarchical (REQ-2371). REQ-2281 rules 2 and 3 (amended 2026-12-03): a steward confirms the
  PART_OF term edge from level 2's class term to level 1's (the parent is the one side) with the
  alias ``CHILD_OF``; both class terms are kinds of lei, so the edge rolls up to the lei entity
  and every row states ``CHILD_OF`` from child to parent.

When the edges are built:

* the domain's edge table holds one edge per row, between the hub rows its ends resolve to;
* Cypher walks the hierarchy as a variable-length path: the ancestors of A1;
* SPARQL walks it as a property path: the same ancestors;
* a reader of the hubs without the domain's edge table sees no edges, on any front door;
* the instance graph (amended 2026-12-03) opens on a hub row found by name, alias or identifier,
  and reads its neighbours one hop out, and an edge's attributes, with the Entities page's own
  Cypher queries (provisa-ui/src/api/entityInstances.ts); without the domain's edge table the
  reader's graph serves no edge type to walk;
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
    "MATCH (c:Lei)-[:CHILD_OF*]->(a:Lei) WHERE c.display_name = 'Alpha Ltd' "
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
                "alias": "child_of",
                "relation_kind": "hierarchical",
                "relation_kind_confirmed": True,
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


def _confirm(boot, sources: list[tuple[int, str, str, str | None]]) -> None:
    """Confirm each (table, column) grounding's role and key space.

    Each column is a key or an identifier of its table and follows its table's Class term
    (REQ-2141, amended 2026-12-07): it is never moved by hand. The caller makes each Class a kind
    of the entity's term first, so the column is one of the entity's groundings."""
    for table_id, column, role, space in sources:
        confirmed = _steward(
            boot,
            "PUT",
            f"/admin/entities/groundings/{table_id}/{column}",
            {"role": role, "key_space": space},
        )
        assert "requested" not in confirmed, confirmed


@pytest.fixture(scope="module")
def graph(server):
    """Entity lei, fed by level 1's LEI and name and level 2's child; level 2's parent
    relationship, hierarchical, under the confirmed PART_OF term edge level 2 -> level 1 aliased
    CHILD_OF; hubs and edges built."""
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
    # level1.lei and level2.child are keys and level1.legal_name a name, an identifier: each
    # follows its table's Class and is never moved by hand (REQ-2141, amended 2026-12-07). Each
    # Class is made a kind of the entity's term, so kind_of_closure(lei) reaches their refs.
    all_terms = _steward(server, "GET", "/admin/glossary/terms")
    class_term_ids = {t["name"]: t["id"] for t in all_terms}
    for table_name in ("level1", "level2"):
        _steward(
            server,
            "POST",
            f"/admin/glossary/terms/{class_term_ids[table_name]}/edges",
            {"to_term_id": term["id"], "rel_type": "KIND_OF"},
        )
    _confirm(
        server,
        [
            (tables["level1"], "lei", "identifier", "lei"),
            (tables["level1"], "legal_name", "name", None),
            (tables["level2"], "child", "identifier", "lei"),
        ],
    )
    # REQ-2281 rules 2 and 3: the term edge the hierarchical relationship's kind gives, confirmed
    # by the steward stating it with its alias.
    _steward(
        server,
        "POST",
        f"/admin/glossary/terms/{class_term_ids['level2']}/edges",
        {"to_term_id": class_term_ids["level1"], "rel_type": "PART_OF", "alias": "CHILD_OF"},
    )
    assert _steward(server, "POST", "/admin/entities", {"term_id": term["id"]}) == {"name": "lei"}
    assert _steward(server, "POST", "/admin/entities/lei/refresh")["scan"]["state"] == "built"
    assert _steward(server, "POST", "/admin/entity-graph/refresh")["scan"]["state"] == "built"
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
            (k["A1"], "CHILD_OF", k["B2"]),
            (k["B2"], "CHILD_OF", k["C3"]),
            (k["Z9"], "CHILD_OF", k["A1"]),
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
    [(edge, hub)] = [
        (e["iri"], e["source"]) for e in vocabulary["edges"] if e["type"] == "CHILD_OF"
    ]
    # The hub's own display_name, by its label: the hub is a keyed view that proposes its Class
    # (REQ-2141, amended 2026-12-10), so the ontology's Class table over it has a display_name
    # predicate of its own (ontology/lei#display_name) beside the hub's (entities/lei#...).
    values = [
        p
        for p in vocabulary["predicates"]
        if p.get("label") == hub and p["iri"].endswith("#display_name")
    ]
    assert len(values) == 1, values
    [value] = [p["iri"] for p in values]
    query = (
        f'SELECT ?ancestor WHERE {{ ?c <{value}> "Alpha Ltd" . ?c <{edge}>+ ?a . '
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
    # The hub is the reader's to query; the domain's edge table is not. REQ-2281 (amended
    # 2026-12-23): the hub's names are GLEIF's, which the reader does not read, so each row is
    # served without its name.
    named = "SELECT hub_key, display_name, display_source, norm_name FROM entities.lei"
    read, whole = (
        _sql(graph, "hugo", "hub_reader", named),
        _sql(graph, "ana", "gleif_analyst", named),
    )
    assert len(whole) == 4 and all(r["display_name"] for r in whole)
    assert {r["hub_key"] for r in read} == {r["hub_key"] for r in whole}
    assert {(r["display_name"], r["display_source"], r["norm_name"]) for r in read} == {
        (None, None, None)
    }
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
        e for e in _vocabulary(graph, "hugo", "hub_reader")["edges"] if e["type"] == ("CHILD_OF")
    ] == []
    status, body = _cypher(graph, "hugo", "hub_reader", _ANCESTORS)
    assert status != 200, body
    assert "CHILD_OF" in json.dumps(body), body


def _rows_found(boot, user: str, role: str, text: str) -> list[str]:
    path = "/admin/entity-graph/rows?" + urllib.parse.urlencode({"entity": "lei", "q": text})
    return [r["display_name"] for r in _call(boot, user, role, "GET", path)["rows"]]


def test_a_hub_row_is_found_by_name_alias_or_identifier(graph):
    _steward(
        graph,
        "POST",
        "/admin/entities/lei/aliases",
        {"alias": "Firstco", "canonical": "Alpha Ltd"},
    )
    assert _rows_found(graph, "ana", "gleif_analyst", "holdi") == ["Beta Holdings"]
    assert _rows_found(graph, "ana", "gleif_analyst", "firstco") == ["Alpha Ltd"]
    assert _rows_found(graph, "ana", "gleif_analyst", "c3") == ["Gamma Group"]
    assert _rows_found(graph, "ana", "gleif_analyst", "") == [
        "Alpha Ltd",
        "Beta Holdings",
        "Gamma Group",
        "Zeta Branch",
    ]


def _hub_label(boot, user: str, role: str) -> tuple[str, list[dict]]:
    """The hub's label as the role's graph serves it, and the entity edge types at it."""
    [lei] = _call(boot, user, role, "GET", "/admin/entities")["entities"]
    schema = _call(boot, user, role, "GET", "/data/graph-schema")
    [hub] = [n for n in schema["node_labels"] if n["table_id"] == lei["hub_table_id"]]
    assert {"hub_key", "display_name"} <= set(hub["properties"])
    return hub["label"], [
        r
        for r in schema["relationship_types"]
        if r["junction_table_name"] == "entity_edges"
        and (r["source"], r["target"]) == (hub["label"], hub["label"])
    ]


def test_the_instance_graph_reads_a_row_its_neighbours_and_an_edge(graph):
    k = _keys(graph)
    label, edges = _hub_label(graph, "ana", "gleif_analyst")
    assert {e["type"] for e in edges} == {"CHILD_OF"}

    def read(query: str, **params: str) -> list[dict]:
        status, text = _raw(
            graph,
            "ana",
            "gleif_analyst",
            "POST",
            "/data/cypher",
            json.dumps({"query": query, "params": params}).encode(),
            "application/json",
        )
        assert status == 200, text
        return json.loads(text)["rows"]

    def hop(pattern: str) -> list[tuple]:
        rows = read(
            f"MATCH {pattern} WHERE a.hub_key = $key RETURN b.hub_key AS neighbour_key, "
            "b.display_name AS neighbour_name, count(r) AS edge_count "
            "ORDER BY neighbour_name, neighbour_key SKIP 0 LIMIT 51",
            key=k["A1"],
        )
        return [(r["neighbour_key"], r["neighbour_name"], r["edge_count"]) for r in rows]

    # One hop out of Alpha, each way: its parent, and the branch it is the parent of.
    assert hop(f"(a:{label})-[r:CHILD_OF]->(b:{label})") == [(k["B2"], "Beta Holdings", 1)]
    assert hop(f"(b:{label})-[r:CHILD_OF]->(a:{label})") == [(k["Z9"], "Zeta Branch", 1)]
    [row] = read(
        f"MATCH (n:{label}) WHERE n.hub_key = $key RETURN n.hub_key AS hub_key, "
        "n.display_name AS display_name",
        key=k["A1"],
    )
    assert row == {"hub_key": k["A1"], "display_name": "Alpha Ltd"}
    properties = edges[0]["properties"]
    assert {"score", "source_table"} <= set(properties)
    [edge] = read(
        f"MATCH (a:{label})-[r:CHILD_OF]->(b:{label}) "
        "WHERE a.hub_key = $fromKey AND b.hub_key = $toKey "
        f"RETURN {', '.join(f'r.{p} AS {p}' for p in properties)} "
        f"ORDER BY {', '.join(properties)} SKIP 0 LIMIT 21",
        fromKey=k["A1"],
        toKey=k["B2"],
    )
    assert (edge["score"], edge["source_table"]) == (1.0, "level2")


def test_without_the_domains_edge_table_the_instance_graph_has_no_edge_to_walk(graph):
    _label, edges = _hub_label(graph, "hugo", "hub_reader")
    assert edges == []
    # REQ-2281 (amended 2026-12-14): a name is found by who reads the column it came from.
    assert _rows_found(graph, "hugo", "hub_reader", "alpha") == []
    assert _rows_found(graph, "ana", "gleif_analyst", "alpha") == ["Alpha Ltd"]


def test_an_excluded_edge_leaves_the_walk_at_the_next_refresh(graph):
    k = _keys(graph)
    _steward(
        graph,
        "POST",
        "/admin/entity-graph/exclusions",
        {
            "edge_type": "CHILD_OF",
            "from_key": k["B2"],
            "to_key": k["C3"],
            "domain_id": "gleif",
            "reason": "consolidation ended",
        },
    )
    assert _steward(graph, "POST", "/admin/entity-graph/refresh")["scan"]["state"] == "built"
    status, body = _cypher(graph, "ana", "gleif_analyst", _ANCESTORS)
    assert status == 200, body
    assert [r["ancestor"] for r in body["rows"]] == ["Beta Holdings"]
