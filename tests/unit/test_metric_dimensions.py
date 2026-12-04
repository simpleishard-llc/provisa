# Copyright (c) 2026 Kenneth Stott
# Canary: 8e2d4f16-7b3a-4c95-a0e1-5f9c6d27b384
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1319 (amended 2026-12-04): the server states a metric's dimensions once, from the model."""

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from provisa.compiler.metric_dimensions import metric_dimensions
from provisa.compiler.metric_expand import expand_metric_query, metric_semantic_sql
from provisa.core.models import Metric


def _table(tid: int, name: str, *cols: str, pk: tuple[str, ...] = ()) -> dict:
    return {
        "id": tid,
        "table_name": name,
        "columns": [{"column_name": c, "is_primary_key": c in pk} for c in cols],
    }


def _rel(src: int, src_col: str, tgt: int, tgt_col: str, card: str) -> dict:
    return {
        "source_table_id": src,
        "source_column": src_col,
        "target_table_id": tgt,
        "target_column": tgt_col,
        "cardinality": card,
        "via_table_id": None,
    }


# A star with a snowflake arm and a one-to-many child of the fact:
#   fact_sales --pet_id--> dim_pet --breed_id--> dim_breed   (many-to-one, snowflake)
#   fact_sales --store_id--> dim_store   (declared one-to-many from the dimension's side)
#   fact_sales <--sale_id-- sale_notes   (one-to-many from the fact: never a dimension)
TABLES = [
    _table(1, "fact_sales", "id", "pet_id", "store_id", "channel", "amount", "qty", pk=("id",)),
    _table(2, "dim_pet", "id", "name", "species", "breed_id", pk=("id",)),
    _table(3, "dim_breed", "id", "breed_name", "origin", pk=("id",)),
    _table(4, "dim_store", "store_key", "city"),
    _table(5, "sale_notes", "note_id", "sale_id", "note"),
]
RELATIONSHIPS = [
    _rel(1, "pet_id", 2, "id", "many-to-one"),
    _rel(2, "breed_id", 3, "id", "many-to-one"),
    _rel(4, "store_key", 1, "store_id", "one-to-many"),
    _rel(1, "id", 5, "sale_id", "one-to-many"),
]
SUM_AMOUNT = Metric(
    name="fact_sales_amount_sum", expression="SUM(fact_sales.amount)", from_fact="fact_sales"
)
SUM_QTY = Metric(
    name="fact_sales_qty_sum", expression="SUM(fact_sales.qty)", from_fact="fact_sales"
)
METRICS = [SUM_AMOUNT, SUM_QTY]


def _dims(metric: Metric) -> list[str]:
    return metric_dimensions(metric, TABLES, RELATIONSHIPS, METRICS)


def test_many_to_one_dimension_attributes_are_listed():
    dims = _dims(SUM_AMOUNT)
    assert {"dim_pet.name", "dim_pet.species"} <= set(dims)


def test_one_to_many_declared_from_the_dimension_reads_many_to_one_from_the_fact():
    assert "dim_store.city" in _dims(SUM_AMOUNT)


def test_snowflake_is_followed_many_to_one():
    assert {"dim_breed.breed_name", "dim_breed.origin"} <= set(_dims(SUM_AMOUNT))


def test_a_table_reached_one_to_many_is_never_listed():
    assert not [d for d in _dims(SUM_AMOUNT) if d.startswith("sale_notes.")]


def test_keys_and_measures_are_never_listed():
    dims = set(_dims(SUM_AMOUNT))
    # The fact's key and foreign keys, its measures (this metric's and its sibling's), and each
    # dimension's key and snowflake foreign key.
    for excluded in (
        "fact_sales.id",
        "fact_sales.pet_id",
        "fact_sales.store_id",
        "fact_sales.amount",
        "fact_sales.qty",
        "dim_pet.id",
        "dim_pet.breed_id",
        "dim_breed.id",
        "dim_store.store_key",
    ):
        assert excluded not in dims


def test_the_whole_list_in_reach_order():
    assert _dims(SUM_AMOUNT) == [
        "fact_sales.channel",
        "dim_pet.name",
        "dim_pet.species",
        "dim_store.city",
        "dim_breed.breed_name",
        "dim_breed.origin",
    ]


def test_hand_authored_metric_uses_the_tables_its_expression_references():
    hand = Metric(name="avg_ticket", expression="SUM(fact_sales.amount) / COUNT(fact_sales.id)")
    # No fact of its own: its tables are the ones its expression references. fact_sales is a
    # fact, so its measures (qty, the sibling metric's) are still never a dimension.
    assert metric_dimensions(hand, TABLES, RELATIONSHIPS, METRICS) == [
        "fact_sales.channel",
        "dim_pet.name",
        "dim_pet.species",
        "dim_store.city",
        "dim_breed.breed_name",
        "dim_breed.origin",
    ]


def test_hand_authored_metric_measures_are_what_its_expression_references():
    tables = [_table(1, "orders", "id", "amount", "refunds", "status", pk=("id",))]
    hand = Metric(name="net", expression="SUM(orders.amount) - SUM(orders.refunds)")
    assert metric_dimensions(hand, tables, [], [hand]) == ["orders.status"]


def test_hand_authored_metric_over_a_dimension_reaches_only_many_to_one():
    hand = Metric(name="pet_count", expression="COUNT(dim_pet.id)")
    # dim_pet reaches dim_breed many-to-one; the fact is reached from dim_pet only one-to-many.
    assert metric_dimensions(hand, TABLES, RELATIONSHIPS, METRICS) == [
        "dim_pet.name",
        "dim_pet.species",
        "dim_breed.breed_name",
        "dim_breed.origin",
    ]


def test_unknown_base_table_is_a_named_error():
    stray = Metric(name="stray", expression="COUNT(nowhere.id)")
    with pytest.raises(ValueError, match="unknown semantic table 'nowhere'"):
        metric_dimensions(stray, TABLES, RELATIONSHIPS, METRICS)


def test_demo_pet_inquiries_example():
    tables = [
        _table(10, "fact_pet_inquiries", "pet_id", "id"),
        _table(11, "dim_pet", "id", "name", "species", "breed_name", "price", "available"),
    ]
    rels = [_rel(10, "pet_id", 11, "id", "many-to-one")]
    metric = Metric(
        name="fact_pet_inquiries_id_count",
        expression="COUNT(fact_pet_inquiries.id)",
        from_fact="fact_pet_inquiries",
    )
    assert metric_dimensions(metric, tables, rels, [metric]) == [
        "dim_pet.name",
        "dim_pet.species",
        "dim_pet.breed_name",
        "dim_pet.price",
        "dim_pet.available",
    ]


# ── every listed dimension is queryable through metrics.<name> expansion ──────


def _registry() -> dict:
    return {
        t["table_name"]: {"id": t["id"], "columns": [c["column_name"] for c in t["columns"]]}
        for t in TABLES
    }


def _duck():
    conn = duckdb.connect()
    conn.execute(
        "CREATE TABLE fact_sales (id INT, pet_id INT, store_id INT, channel VARCHAR, "
        "amount DOUBLE, qty INT)"
    )
    conn.execute(
        "INSERT INTO fact_sales VALUES (1, 1, 7, 'web', 10, 1), (2, 2, 7, 'shop', 20, 2), "
        "(3, 3, 8, 'web', 5, 1)"
    )
    conn.execute("CREATE TABLE dim_pet (id INT, name VARCHAR, species VARCHAR, breed_id INT)")
    conn.execute(
        "INSERT INTO dim_pet VALUES (1, 'a', 'dog', 100), (2, 'b', 'dog', 100), (3, 'c', 'cat', 200)"
    )
    conn.execute("CREATE TABLE dim_breed (id INT, breed_name VARCHAR, origin VARCHAR)")
    conn.execute("INSERT INTO dim_breed VALUES (100, 'lab', 'uk'), (200, 'siamese', 'th')")
    conn.execute("CREATE TABLE dim_store (store_key INT, city VARCHAR)")
    conn.execute("INSERT INTO dim_store VALUES (7, 'nyc'), (8, 'sf')")
    return conn


def test_every_listed_dimension_expands_and_groups():
    metrics = {m.name: m for m in METRICS}
    for dim in _dims(SUM_AMOUNT):
        sql = metric_semantic_sql(SUM_AMOUNT.name, [dim])
        tree = sqlglot.parse_one(sql, read="postgres")
        out = expand_metric_query(tree, metrics, _registry(), RELATIONSHIPS)
        assert out is not None
        rows = _duck().execute(out.sql(dialect="duckdb")).fetchall()
        assert sum(r[1] for r in rows) == 35.0, dim


def test_snowflake_dimension_groups_through_both_hops():
    sql = metric_semantic_sql(SUM_AMOUNT.name, ["dim_breed.breed_name"])
    tree = sqlglot.parse_one(sql, read="postgres")
    out = expand_metric_query(tree, {m.name: m for m in METRICS}, _registry(), RELATIONSHIPS)
    assert out is not None
    assert dict(_duck().execute(out.sql(dialect="duckdb")).fetchall()) == {
        "lab": 30.0,
        "siamese": 5.0,
    }


def test_a_qualified_dimension_reached_one_to_many_is_refused():
    sql = metric_semantic_sql(SUM_AMOUNT.name, ["sale_notes.note"])
    tree = sqlglot.parse_one(sql, read="postgres")
    with pytest.raises(ValueError, match="not reached .* along many-to-one"):
        expand_metric_query(tree, {m.name: m for m in METRICS}, _registry(), RELATIONSHIPS)


def test_semantic_sql_writes_qualified_dimensions():
    assert metric_semantic_sql("m", ["dim_pet.species"]) == (
        "SELECT dim_pet.species, value FROM metrics.m GROUP BY dim_pet.species"
    )


def test_semantic_sql_refuses_a_deeper_path():
    with pytest.raises(ValueError, match="invalid metric identifier"):
        metric_semantic_sql("m", ["a.b.c"])
