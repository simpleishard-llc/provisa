# Copyright (c) 2026 Kenneth Stott
# Canary: ecf67984-357b-40ff-8471-8d3b6e3400ba
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The reviews demo's label-drop expansion (provisa-ui/src/pages/graph-drop.ts) answers within a
demo sandbox's DuckDB memory cap (sandbox.memory_limit, REQ-2006).

Products, then each one's reviews, their writers and the writers' purchases: about 22,000 rows of
nodes and relationships, each relationship carrying both of its nodes. DuckDB's JSON writer holds,
for every JSON call in a statement, room for six times what that call writes for a whole chunk;
written as a JSON object per level and a JSON value per property, the statement held more than
the cap. The model and the data are the reviews demo's (demo/named/reviews), at its sizes."""

# Requirements: REQ-345, REQ-349, REQ-2006

from __future__ import annotations

import importlib.util
import json
import random
from pathlib import Path

import duckdb
import pytest

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput
from provisa.core.settings_catalog_sandbox import DECLARED
from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile_to_duckdb

pytestmark = pytest.mark.unit

#: As graph-drop.ts writes it: the Reviews label dropped on (n:Store:Products), then Customers,
#: then Purchases, each an undirected OPTIONAL hop.
_EXPANSION = """MATCH (n:Store:Products)
OPTIONAL MATCH (n)-[rReviews:REVIEW_OF]-(mReviews:Store:Reviews)
OPTIONAL MATCH (mReviews)-[rCustomers:WRITTEN_BY]-(mCustomers:Store:Customers)
OPTIONAL MATCH (mCustomers)-[rPurchases:BOUGHT_BY]-(mPurchases:Store:Purchases)
RETURN n, rReviews, mReviews, rCustomers, mCustomers, rPurchases, mPurchases"""

# demo/named/reviews/config.yaml: the four tables the expansion reads, and their relationships.
_TABLES = {
    "products": [
        ("product_id", "integer"),
        ("name", "varchar"),
        ("category", "varchar"),
        ("brand", "varchar"),
        ("price", "double"),
        ("battery_hours", "integer"),
        ("weight_g", "integer"),
    ],
    "reviews": [
        ("review_id", "varchar"),
        ("product_id", "integer"),
        ("customer_id", "integer"),
        ("rating", "integer"),
        ("title", "varchar"),
        ("text", "varchar"),
        ("created_at", "timestamp"),
    ],
    "customers": [("customer_id", "integer"), ("name", "varchar"), ("city", "varchar")],
    "purchases": [("customer_id", "integer"), ("product_id", "integer"), ("bought_on", "date")],
}
_KEYS = {"products": "product_id", "reviews": "review_id", "customers": "customer_id"}
_RELATIONSHIPS = [
    ("REVIEW_OF", "reviews", "product_id", "products", "product_id"),
    ("WRITTEN_BY", "reviews", "customer_id", "customers", "customer_id"),
    ("BOUGHT_BY", "purchases", "customer_id", "customers", "customer_id"),
    ("PURCHASE_OF", "purchases", "product_id", "products", "product_id"),
]
_SEED = Path(__file__).resolve().parents[2] / "demo/named/reviews/seed.py"


def _sandbox_cap() -> int:
    (cap,) = [s.default for s in DECLARED if s.key == "sandbox.memory_limit"]
    return int(cap)


def _label_map() -> CypherLabelMap:
    ids = {name: i for i, name in enumerate(_TABLES, 1)}
    tables = [
        {
            "id": ids[name],
            "source_id": "store",
            "domain_id": "store",
            "schema_name": "main",
            "table_name": name,
            "columns": [
                {
                    "column_name": column,
                    "visible_to": ["admin"],
                    "is_primary_key": _KEYS.get(name) == column,
                }
                for column, _ in columns
            ],
            "write_ops": [],
            "write_returns_rows": False,
            "write_refused_forms": [],
        }
        for name, columns in _TABLES.items()
    ]
    rels = [
        {
            "id": alias.lower(),
            "alias": alias,
            "cardinality": "many-to-one",
            "source_table_id": ids[source],
            "source_column": source_column,
            "target_table_id": ids[target],
            "target_column": target_column,
        }
        for alias, source, source_column, target, target_column in _RELATIONSHIPS
    ]
    column_types = {
        ids[name]: [ColumnMetadata(column_name=c, data_type=t, is_nullable=True) for c, t in cols]
        for name, cols in _TABLES.items()
    }
    ctx = build_context(
        SchemaInput(
            tables=tables,
            relationships=rels,
            column_types=column_types,
            naming_rules=[],
            role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["store"]},
            domains=[{"id": "store", "description": "Store"}],
            domain_prefix=True,
        )
    )
    return CypherLabelMap.from_schema(
        ctx,
        domain_access=["store"],
        all_tables=tables,
        all_relationships=rels,
        all_column_types=column_types,
    )


def _demo_rows() -> dict[str, list[tuple]]:
    """The rows demo/named/reviews/seed.py writes to its stores, made by its own generator (its
    seeded random): the store addresses it reads at import are never dialled."""
    with pytest.MonkeyPatch.context() as mp:
        for name in ("MONGO_URL", "ES_URL", "NEO4J_URL"):
            mp.setenv(name, "unused")
        spec = importlib.util.spec_from_file_location("reviews_demo_seed", _SEED)
        assert spec is not None and spec.loader is not None
        seed = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(seed)
    rng = random.Random(2030)  # seed.main's
    products = seed._catalog(rng)
    customers = seed._customers(rng)
    bought = seed._purchases(rng, products)
    by_id = {p["_id"]: p for p in products}
    reviewed = rng.sample(bought, seed.REVIEWS)
    reviews = [
        seed._review(rng, by_id[b["product_id"]], b["customer_id"], n, b["on"])
        for n, b in enumerate(reviewed, start=1)
    ]
    return {
        "products": [
            (
                p["_id"],
                p["name"],
                p["category"],
                p["brand"],
                p["price"],
                p["specs"].get("battery_hours"),
                p["specs"].get("weight_g"),
            )
            for p in products
        ],
        "reviews": [
            (
                r["review_id"],
                r["product_id"],
                r["customer_id"],
                r["rating"],
                r["title"],
                r["text"],
                r["created_at"],
            )
            for r in reviews
        ],
        "customers": [(c["customer_id"], c["name"], c["city"]) for c in customers],
        "purchases": [(b["customer_id"], b["product_id"], b["on"]) for b in bought],
    }


def _seeded(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("ATTACH ':memory:' AS store")
    for name, rows in _demo_rows().items():
        columns = _TABLES[name]
        defs = ", ".join(f'"{c}" {t.upper()}' for c, t in columns)
        con.execute(f"CREATE TABLE store.main.{name} ({defs})")
        marks = ", ".join("?" for _ in columns)
        con.executemany(f"INSERT INTO store.main.{name} VALUES ({marks})", rows)


@pytest.fixture(scope="module")
def statement() -> str:
    label_map = _label_map()
    ast, _, graph_vars = cypher_to_sql(parse_cypher(_EXPANSION, label_map), label_map, {})
    semantic = apply_graph_rewrites(ast, graph_vars, label_map).sql(dialect="postgres")
    return transpile_to_duckdb(semantic, generated=True)


def test_the_expansion_answers_within_the_sandbox_cap(statement):
    con = duckdb.connect(config={"memory_limit": f"{_sandbox_cap() // (1024 * 1024)}MiB"})
    _seeded(con)
    rows = con.execute(statement).fetchall()
    # Every review has its writer, every writer purchases: a row per (review, purchase).
    expected = con.execute(
        "SELECT count(*) FROM store.main.reviews r JOIN store.main.purchases p "
        "ON p.customer_id = r.customer_id"
    ).fetchone()
    assert expected is not None
    assert len(rows) == expected[0] > 20_000
    n, r_reviews, m_reviews, r_customers, m_customers, r_purchases, m_purchases = rows[0]
    review = json.loads(m_reviews)
    # A relationship carries both its nodes, as RETURN r draws them (select_builder.node_json).
    assert json.loads(r_reviews)["startNode"] == review
    assert json.loads(r_reviews)["endNode"] == json.loads(n)
    assert json.loads(r_customers)["startNode"] == review
    assert json.loads(r_customers)["endNode"] == json.loads(m_customers)
    assert json.loads(r_purchases)["endNode"] == json.loads(m_customers)
    assert json.loads(r_purchases)["startNode"] == json.loads(m_purchases)
    # A timestamp is written as PostgreSQL's json writes it.
    assert "T" in review["properties"]["createdAt"]
