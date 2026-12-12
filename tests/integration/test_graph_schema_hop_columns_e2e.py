# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0e7c1a-93d4-4f26-8a6b-1d2f74c8e935
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the graph says of a node a role reaches only by a registered relationship, on a real server:
its label and the key the hop joins on, over HTTP and Bolt alike (REQ-442, REQ-1132)."""

# Requirements: REQ-442, REQ-1132, REQ-392

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml

from tests.integration.isolated_server import IsolatedServer, drop_org_schema

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_ORG = "graph_hop_columns"
_REPO_ROOT = Path(__file__).parents[2]
_ROLE = "one_domain"
_ITS_DOMAIN = "sales-analytics"
_FAR_DOMAIN = "product-catalog"
#: products' columns that no table of the role's own domain has.
_FAR_ONLY = {"price", "category"}


def _config(tmp_dir: Path) -> str:
    """sample_config.yaml with a role of one domain, granted every column there and none
    elsewhere, and a relationship leading from that domain into another."""
    with open(_REPO_ROOT / "tests" / "fixtures" / "sample_config.yaml") as f:
        cfg = yaml.safe_load(f)
    cfg["roles"].append(
        {
            "id": _ROLE,
            "parents": [],
            "description": "Test role.",
            "capabilities": ["usage", "query_development"],
            "domain_access": [_ITS_DOMAIN],
        }
    )
    for table in cfg["tables"]:
        if table["table"] == "orders":
            table["columns"].append(
                {"name": "product_id", "data_type": "integer", "visible_to": []}
            )
        if table["domain_id"] == _ITS_DOMAIN:
            for column in table["columns"]:
                column["visible_to"] = [*column["visible_to"], _ROLE]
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


def _bolt(srv: IsolatedServer, query: str) -> list[dict]:
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(f"bolt://127.0.0.1:{srv.bolt_port}", auth=(_ROLE, ""))
    try:
        with driver.session() as sess:
            return [record.data() for record in sess.run(query)]
    finally:
        driver.close()


def test_the_graph_schema_lists_the_far_node_with_its_join_key_alone(server):
    status, body = _http(server, "/data/graph-schema")
    assert status == 200, body
    far = [n for n in json.loads(body)["node_labels"] if n["domain_id"] == _FAR_DOMAIN]
    assert len(far) == 1 and far[0]["traversal_only"] is True, far
    assert far[0]["properties"] == ["id"]
    assert set(far[0]["property_types"]) == {"id"}
    assert far[0]["id_column"] == "id"
    assert not any(name in json.dumps(far) for name in _FAR_ONLY)


def test_bolt_names_no_column_of_the_far_node_but_its_join_key(server):
    named = json.dumps(_bolt(server, "CALL db.propertyKeys()"))
    assert "customer_id" in named or "customerId" in named, named
    assert not any(name in named for name in _FAR_ONLY), named


def test_apoc_meta_describes_the_far_node_by_its_join_key(server):
    for call in ("apoc.meta.data()", "apoc.meta.schema()"):
        status, body = _http(server, "/data/cypher", {"query": f"CALL {call}"})
        assert status == 200, f"{call}: {body}"
        assert "Products" in body, f"{call}: {body}"
        assert not any(name in body for name in _FAR_ONLY), f"{call}: {body}"


def test_a_column_the_role_is_not_served_is_not_read_through_the_hop(server):
    for column in ("price", "name"):
        status, body = _http(
            server,
            "/data/cypher",
            {"query": f"MATCH (o:Orders)-[]->(p:Products) RETURN p.{column} AS v LIMIT 1"},
        )
        assert status >= 400, body


def test_probe_pgwire(server):
    import psycopg2

    conn = psycopg2.connect(
        host="127.0.0.1", port=server.pgwire_port, dbname="provisa", user=_ROLE, password="provisa"
    )
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(
        "SELECT column_name::text FROM information_schema.columns WHERE table_name = 'products'"
    )
    columns = cur.fetchall()
    cur.execute(
        "SELECT a.attname::text, has_column_privilege(a.attrelid, a.attnum, 'SELECT') "
        "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
        "WHERE c.relname = 'products' AND a.attnum > 0"
    )
    attributes = cur.fetchall()
    conn.close()
    hop = _http(
        server,
        "/data/cypher",
        {"query": "MATCH (o:Orders)-[r]->(p:Products) RETURN o.id AS o, p.id AS p LIMIT 1"},
    )
    whole = _http(
        server,
        "/data/cypher",
        {"query": "MATCH (o:Orders)-[r]->(p:Products) RETURN p LIMIT 1"},
    )
    raise AssertionError(f"PROBE {columns=} {attributes=} {hop=} {whole=}")
