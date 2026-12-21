# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0e7c1a-93d4-4f26-8a6b-1d2f74c8e935
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the graph says of a table one registered relationship from a role's own of which the role is
served no column, on a real server: nothing, over HTTP and Bolt alike, and a hop to it is refused
saying that no column of it is served, in Cypher and SQL (REQ-442, REQ-443, REQ-1132)."""

# Requirements: REQ-442, REQ-443, REQ-1132, REQ-392

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from pathlib import Path

import psycopg2
import pytest
import yaml

from tests.integration.isolated_server import IsolatedServer, drop_org_schema

pytestmark = [pytest.mark.integration]

_ORG = "graph_hop_columns"
_REPO_ROOT = Path(__file__).parents[2]
_ROLE = "one_domain"
#: The same, also holding catalog_read, which the apoc.meta commands are called by (REQ-2168).
_CATALOG_ROLE = "one_domain_catalog"
_ITS_DOMAIN = "sales-analytics"
_FAR_DOMAIN = "product-catalog"
#: The domain of two tables a hop on from products, and of one a hop from orders whose
#: relationship hides its target's metadata: the role is described none of them.
_UNSEEN_DOMAIN = "out-of-reach"
_UNSEEN = ("vets", "pets", "customer_segments")
#: products' columns that no table of the role's own domain has.
_FAR_ONLY = {"price", "category"}


def _config(tmp_dir: Path) -> str:
    """sample_config.yaml with roles of one domain, granted every column there and none
    elsewhere, and a relationship leading from that domain into another."""
    with open(_REPO_ROOT / "tests" / "fixtures" / "sample_config.yaml") as f:
        cfg = yaml.safe_load(f)
    cfg["roles"] += [
        {
            "id": role,
            "parents": parents,
            "description": "Test role.",
            "capabilities": ["usage", "query_development", *catalog],
            "domain_access": [_ITS_DOMAIN],
        }
        for role, parents, catalog in (
            (_ROLE, [], []),
            (_CATALOG_ROLE, ["developer"], ["catalog_read"]),
        )
    ]
    for table in cfg["tables"]:
        if table["table"] == "orders":
            table["columns"].append(
                {"name": "product_id", "data_type": "integer", "visible_to": []}
            )
        if table["domain_id"] == _ITS_DOMAIN:
            for column in table["columns"]:
                column["visible_to"] = [*column["visible_to"], _ROLE, _CATALOG_ROLE]
    cfg["relationships"].append(
        {
            "id": "orders-to-products",
            "source_table_id": "orders",
            "target_table_id": "products",
            "source_column": "product_id",
            "target_column": "id",
            "cardinality": "many-to-one",
        }
    )
    cfg["domains"].append({"id": _UNSEEN_DOMAIN, "description": "Out of the role's reach"})
    cfg["tables"] += [
        {
            "source_id": "sales-pg",
            "domain_id": _UNSEEN_DOMAIN,
            "schema": schema,
            "table": table,
            "columns": [{"name": column, "data_type": "integer", "visible_to": []}],
        }
        for schema, table, column in (
            ("pet_store", "vets", "id"),
            ("pet_store", "pets", "id"),
            ("analytics", "customer_segments", "customer_id"),
        )
    ]
    # Relationships are listed by id: one leaves products before orders-to-products is listed,
    # the other after it.
    cfg["relationships"] += [
        {
            "id": rel_id,
            "source_table_id": source,
            "target_table_id": target,
            "source_column": source_column,
            "target_column": target_column,
            "cardinality": "many-to-one",
            "hide_target_meta": hidden,
        }
        for rel_id, source, source_column, target, target_column, hidden in (
            ("a-products-to-vets", "products", "id", "vets", "id", False),
            ("z-products-to-pets", "products", "id", "pets", "id", False),
            (
                "orders-to-segments",
                "orders",
                "customer_id",
                "customer_segments",
                "customer_id",
                True,
            ),
        )
    ]
    path = tmp_dir / "graph-hop-columns.yaml"
    path.write_text(yaml.safe_dump(cfg, sort_keys=False))
    return str(path)


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    srv = IsolatedServer(
        _ORG,
        engine="duckdb",
        enable_bolt=True,
        enable_pgwire=True,
        config=_config(tmp_path_factory.mktemp("graph-hop-columns")),
        control_plane="own",
    )
    srv.start(timeout=240)
    try:
        yield srv
    finally:
        srv.stop_process()
        asyncio.run(drop_org_schema(_ORG))


def _http(srv: IsolatedServer, path: str, body: dict | None = None) -> tuple[int, str]:
    req = urllib.request.Request(
        f"{srv.base_url}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": _ROLE},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as refused:
        return refused.code, refused.read().decode()


def _bolt(srv: IsolatedServer, role: str, query: str) -> list[dict]:
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(f"bolt://127.0.0.1:{srv.bolt_port}", auth=(role, ""))
    try:
        with driver.session() as sess:
            return [record.data() for record in sess.run(query)]
    finally:
        driver.close()


def test_the_graph_schema_lists_no_node_whose_hop_is_always_refused(server):
    status, body = _http(server, "/data/graph-schema")
    assert status == 200, body
    schema = json.loads(body)
    assert _ITS_DOMAIN in {n["domain_id"] for n in schema["node_labels"]}
    assert _FAR_DOMAIN not in {n["domain_id"] for n in schema["node_labels"]}
    assert not any("Products" in r["target"] for r in schema["relationship_types"])


def test_bolt_names_no_column_of_the_far_table(server):
    named = json.dumps(_bolt(server, _ROLE, "CALL db.propertyKeys()"))
    assert "customer_id" in named or "customerId" in named, named
    assert not any(name in named for name in _FAR_ONLY), named


def test_apoc_meta_describes_no_node_whose_hop_is_always_refused(server):
    rows = _bolt(
        server,
        _CATALOG_ROLE,
        "CALL apoc.meta.data() YIELD label, type, property "
        "WHERE type <> 'RELATIONSHIP' RETURN label, property",
    )
    labels = {r["label"] for r in rows}
    assert "Orders" in labels and "Products" not in labels, rows


def _said(table: str) -> str:
    return (
        f"Role {_ROLE!r} is served no column of {table!r}, so no relationship to it can be followed"
    )


def test_a_hop_to_the_far_table_is_left_out_and_matches_nothing(server):
    """REQ-2426 (amended 2026-12-20, EVERY RELATIONSHIP IS OPTIONAL, NO ATTRIBUTE): a hop to the
    far table is left out for the role, as if it had no rows; it was refused before."""
    hop = "MATCH (o:Orders)-[]->(p:Products) RETURN o.id AS id LIMIT 1"
    status, body = _http(server, "/data/cypher", {"query": hop})
    assert status == 200, body
    assert json.loads(body)["rows"] == [], body
    assert _bolt(server, _ROLE, hop) == []
    optional = "MATCH (o:Orders) OPTIONAL MATCH (o)-[]->(p:Products) RETURN o.id AS id LIMIT 1"
    assert [list(row) for row in _bolt(server, _ROLE, optional)] == [["id"]]


def test_a_join_to_the_far_table_says_the_role_is_served_no_column_of_it(server):
    conn = psycopg2.connect(
        host="127.0.0.1", port=server.pgwire_port, dbname="provisa", user=_ROLE, password="provisa"
    )
    try:
        conn.autocommit = True
        cur = conn.cursor()
        with pytest.raises(psycopg2.Error) as refused:
            cur.execute(
                "SELECT o.id FROM sales_analytics.orders o "
                "JOIN product_catalog.products p ON o.product_id = p.id"
            )
    finally:
        conn.close()
    assert _said("product-catalog.products") in str(refused.value)
    assert "no approved relationship" not in str(refused.value)


def test_a_column_the_role_is_not_served_is_not_read_through_the_hop(server):
    """REQ-2426 (amended 2026-12-20): the hop is left out, so nothing of the far table is read."""
    for column in ("price", "name"):
        status, body = _http(
            server,
            "/data/cypher",
            {"query": f"MATCH (o:Orders)-[]->(p:Products) RETURN p.{column} AS v LIMIT 1"},
        )
        assert status == 200, body
        assert json.loads(body)["rows"] == [], body


def test_the_pgwire_catalog_says_the_role_reads_no_column_of_the_far_table(server):
    """REQ-1132: the catalog describes a one-hop neighbour; none of its columns is readable."""
    conn = psycopg2.connect(
        host="127.0.0.1", port=server.pgwire_port, dbname="provisa", user=_ROLE, password="provisa"
    )
    try:
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute(
            "SELECT a.attname::text, has_column_privilege(a.attrelid, a.attnum, 'SELECT') "
            "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
            "WHERE c.relname = 'products' AND a.attnum > 0"
        )
        readable = dict(cur.fetchall())
    finally:
        conn.close()
    assert "id" in readable and not any(readable.values()), readable


def _names_unseen(described: object) -> list[str]:
    """The out-of-reach tables ``described`` names, by their labels or their own names."""
    text = json.dumps(described, default=str).lower().replace("_", "")
    return [t for t in (*_UNSEEN, "outofreach") if f'"{t.replace("_", "")}' in text]


def test_the_graph_schema_lists_no_table_two_hops_away_or_hidden(server):
    status, body = _http(server, "/data/graph-schema")
    assert status == 200, body
    schema = json.loads(body)
    assert _UNSEEN_DOMAIN not in {n["domain_id"] for n in schema["node_labels"]}
    assert _names_unseen(schema) == []


def test_bolt_lists_no_table_two_hops_away_or_hidden(server):
    labels = _bolt(server, _ROLE, "CALL db.labels()")
    assert "orders" in json.dumps(labels).lower(), labels
    assert "products" not in json.dumps(labels).lower(), labels
    assert _names_unseen(labels) == []
    types = json.dumps(_bolt(server, _ROLE, "CALL db.relationshipTypes()")).lower()
    assert not any(name.rstrip("s") in types for name in (*_UNSEEN, "products")), types


def test_apoc_meta_describes_no_table_two_hops_away_or_hidden(server):
    rows = _bolt(
        server,
        _CATALOG_ROLE,
        "CALL apoc.meta.data() YIELD label, type, property, other "
        "RETURN label, type, property, other",
    )
    assert "Orders" in {r["label"] for r in rows}, rows
    assert _names_unseen(rows) == []


def test_the_pgwire_catalog_lists_no_table_two_hops_away_or_hidden(server):
    """REQ-1132: the one rule the graph and the SQL catalog are described by."""
    conn = psycopg2.connect(
        host="127.0.0.1", port=server.pgwire_port, dbname="provisa", user=_ROLE, password="provisa"
    )
    try:
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute("SELECT relname::text FROM pg_class")
        listed = {name for (name,) in cur.fetchall()}
    finally:
        conn.close()
    assert "products" in listed
    assert listed.isdisjoint(_UNSEEN), listed & set(_UNSEEN)
