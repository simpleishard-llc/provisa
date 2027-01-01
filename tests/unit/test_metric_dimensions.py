# Copyright (c) 2026 Kenneth Stott
# Canary: 8e2d4f16-7b3a-4c95-a0e1-5f9c6d27b384
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1319 (amended 2026-12-04): the server states a metric's dimensions once, from the model."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
import sqlglot
import yaml

from provisa.compiler.metric_dimensions import metric_dimensions
from provisa.compiler.metric_expand import expand_metric_query, metric_semantic_sql
from provisa.core.models import Metric

REPO = Path(__file__).resolve().parents[2]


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


# The snowflake arm's join declared from both its ends, as the demo model declares pets and
# animal_breeds (BREED_INFO many-to-one, PETS_OF_BREED one-to-many): one join, so one path.
BREEDS_TO_PETS = _rel(3, "id", 2, "breed_id", "one-to-many")


def test_a_join_declared_from_both_its_ends_is_one_path():
    rels = [*RELATIONSHIPS, BREEDS_TO_PETS]
    assert metric_dimensions(SUM_AMOUNT, TABLES, rels, METRICS) == _dims(SUM_AMOUNT)


def test_a_one_to_one_declared_from_both_its_ends_is_one_path():
    tables = [
        _table(1, "orders", "id", "status", "amount", pk=("id",)),
        _table(2, "order_extra", "order_id", "gift_note"),
    ]
    metric = Metric(name="orders_amount_sum", expression="SUM(orders.amount)", from_fact="orders")
    rels = [_rel(1, "id", 2, "order_id", "one-to-one"), _rel(2, "order_id", 1, "id", "one-to-one")]
    assert metric_dimensions(metric, tables, rels, [metric]) == [
        "orders.status",
        "order_extra.gift_note",
    ]


def test_the_install_demo_metrics_state_their_dimensions():
    """The shipped demo model (dim_pet same entity as pets, pets and animal_breeds joined from
    both ends): one metric that raises takes the whole Metrics page's list with it."""
    config = yaml.safe_load((REPO / "config" / "provisa-install.yaml").read_text())
    tables = [
        {
            "id": t.get("alias") or t["table"],
            "table_name": t.get("alias") or t["table"],
            "columns": [
                {"column_name": c["name"], "is_primary_key": c.get("is_primary_key", False)}
                for c in t["columns"]
            ],
        }
        for t in config["tables"]
    ]
    rels = [
        {
            **{k: r[k] for k in ("source_table_id", "source_column", "cardinality")},
            "target_table_id": r.get("target_table_id"),
            "target_column": r.get("target_column"),
            "via_table_id": r.get("via_table_id"),
        }
        for r in config["relationships"]
    ]
    metrics = [Metric.model_validate(m) for m in config["metrics"]]
    assert [m.name for m in metrics] == [
        "fact_pet_inquiries_id_count",
        "adoption_rate",
        "adoption_inquiries",
    ]
    dims = {m.name: metric_dimensions(m, tables, rels, metrics) for m in metrics}
    assert {"dim_pet.species", "animal_breeds.care_level"} <= set(
        dims["fact_pet_inquiries_id_count"]
    )
    # REQ-1858: adoption_rate reads inquiries, so it groups by the inquiry's own columns, all but
    # the two it aggregates.
    assert "inquiries.submitted_at" in dims["adoption_rate"]
    assert not {"inquiries.inquiry_type", "inquiries.status"} & set(dims["adoption_rate"])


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


def test_a_dimension_over_a_join_declared_from_both_its_ends_is_joined_once():
    sql = metric_semantic_sql(SUM_AMOUNT.name, ["dim_breed.breed_name"])
    tree = sqlglot.parse_one(sql, read="postgres")
    rels = [*RELATIONSHIPS, BREEDS_TO_PETS]
    out = expand_metric_query(tree, {m.name: m for m in METRICS}, _registry(), rels)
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


def test_semantic_sql_refuses_a_name_that_is_not_dotted_identifiers():
    for bad in ("a..b", "a.b.", "a.1b", "a.b; DROP TABLE x"):
        with pytest.raises(ValueError, match="invalid metric identifier"):
            metric_semantic_sql("m", [bad])


# ── one-to-one relationships and role-playing dimensions (REQ-1319, amended 2026-12-04) ──────
#
#   fact_orders --order_date--> dim_date   (many-to-one)
#   fact_orders --ship_date---> dim_date   (many-to-one: dim_date plays two roles)
#   dim_date    --month_id----> dim_month  (many-to-one: reached through both roles)
#   fact_orders --customer_id-> dim_customer (many-to-one)
#   dim_customer <-> customer_profile      (one-to-one, declared from the profile's side)

ORDER_TABLES = [
    _table(20, "fact_orders", "id", "order_date", "ship_date", "customer_id", "amount", pk=("id",)),
    _table(21, "dim_date", "date_key", "year", "month_id", pk=("date_key",)),
    _table(22, "dim_month", "month_id", "month_name", pk=("month_id",)),
    _table(23, "dim_customer", "id", "name", pk=("id",)),
    _table(24, "customer_profile", "customer_id", "segment"),
]
ORDER_RELATIONSHIPS = [
    _rel(20, "order_date", 21, "date_key", "many-to-one"),
    _rel(20, "ship_date", 21, "date_key", "many-to-one"),
    _rel(21, "month_id", 22, "month_id", "many-to-one"),
    _rel(20, "customer_id", 23, "id", "many-to-one"),
    _rel(24, "customer_id", 23, "id", "one-to-one"),
]
ORDER_SUM = Metric(
    name="fact_orders_amount_sum", expression="SUM(fact_orders.amount)", from_fact="fact_orders"
)


def _order_dims() -> list[str]:
    return metric_dimensions(ORDER_SUM, ORDER_TABLES, ORDER_RELATIONSHIPS, [ORDER_SUM])


def test_one_to_one_relationship_is_followed():
    assert "customer_profile.segment" in _order_dims()


def test_one_to_one_declared_from_the_fact_is_followed():
    tables = [
        _table(1, "orders", "id", "status", "amount", pk=("id",)),
        _table(2, "order_extra", "order_id", "gift_note"),
    ]
    metric = Metric(name="orders_amount_sum", expression="SUM(orders.amount)", from_fact="orders")
    rels = [_rel(1, "id", 2, "order_id", "one-to-one")]
    assert metric_dimensions(metric, tables, rels, [metric]) == [
        "orders.status",
        "order_extra.gift_note",
    ]


def test_role_playing_dimension_is_listed_once_per_path_named_by_the_path():
    dims = _order_dims()
    assert {"order_date.dim_date.year", "ship_date.dim_date.year"} <= set(dims)
    assert "dim_date.year" not in dims


def test_a_table_reached_through_a_role_is_named_by_the_whole_path():
    dims = _order_dims()
    assert {
        "order_date.month_id.dim_month.month_name",
        "ship_date.month_id.dim_month.month_name",
    } <= set(dims)
    assert "dim_month.month_name" not in dims


def test_role_playing_list_in_reach_order():
    assert _order_dims() == [
        "order_date.dim_date.year",
        "ship_date.dim_date.year",
        "dim_customer.name",
        "order_date.month_id.dim_month.month_name",
        "ship_date.month_id.dim_month.month_name",
        "customer_profile.segment",
    ]


def test_served_dimensions_reads_the_table_and_column_of_a_path_name():
    from provisa.compiler.metric_dimensions import served_dimensions

    served = {(21, "year")}
    assert served_dimensions(
        _order_dims(), ORDER_TABLES, lambda tid, col: (tid, col) in served
    ) == ["order_date.dim_date.year", "ship_date.dim_date.year"]


def _order_registry() -> dict:
    return {
        t["table_name"]: {"id": t["id"], "columns": [c["column_name"] for c in t["columns"]]}
        for t in ORDER_TABLES
    }


def _order_duck():
    conn = duckdb.connect()
    conn.execute(
        "CREATE TABLE fact_orders (id INT, order_date INT, ship_date INT, customer_id INT, "
        "amount DOUBLE)"
    )
    # Ordered in 2023 and 2024; shipped in 2024 and 2025.
    conn.execute(
        "INSERT INTO fact_orders VALUES (1, 1, 2, 1, 10), (2, 2, 3, 1, 20), (3, 1, 3, 2, 5)"
    )
    conn.execute("CREATE TABLE dim_date (date_key INT, year INT, month_id INT)")
    conn.execute("INSERT INTO dim_date VALUES (1, 2023, 12), (2, 2024, 1), (3, 2025, 2)")
    conn.execute("CREATE TABLE dim_month (month_id INT, month_name VARCHAR)")
    conn.execute("INSERT INTO dim_month VALUES (12, 'dec'), (1, 'jan'), (2, 'feb')")
    conn.execute("CREATE TABLE dim_customer (id INT, name VARCHAR)")
    conn.execute("INSERT INTO dim_customer VALUES (1, 'ann'), (2, 'bob')")
    conn.execute("CREATE TABLE customer_profile (customer_id INT, segment VARCHAR)")
    conn.execute("INSERT INTO customer_profile VALUES (1, 'gold'), (2, 'silver')")
    return conn


def _order_run(sql: str) -> tuple[str, list]:
    tree = sqlglot.parse_one(sql, read="postgres")
    out = expand_metric_query(
        tree, {ORDER_SUM.name: ORDER_SUM}, _order_registry(), ORDER_RELATIONSHIPS
    )
    assert out is not None
    expanded = out.sql(dialect="duckdb")
    return expanded, sorted(_order_duck().execute(expanded).fetchall())


def test_each_role_groups_along_its_own_path():
    _, by_order = _order_run(metric_semantic_sql(ORDER_SUM.name, ["order_date.dim_date.year"]))
    _, by_ship = _order_run(metric_semantic_sql(ORDER_SUM.name, ["ship_date.dim_date.year"]))
    assert by_order == [(2023, 15.0), (2024, 20.0)]
    assert by_ship == [(2024, 10.0), (2025, 25.0)]


def test_a_role_joins_along_its_foreign_key():
    expanded, _ = _order_run(metric_semantic_sql(ORDER_SUM.name, ["ship_date.dim_date.year"]))
    assert "fact_orders.ship_date = ship_date__dim_date.date_key" in expanded
    assert "order_date" not in expanded


def test_both_roles_in_one_query_join_the_table_twice():
    expanded, rows = _order_run(
        metric_semantic_sql(ORDER_SUM.name, ["order_date.dim_date.year", "ship_date.dim_date.year"])
    )
    assert expanded.count("JOIN dim_date AS") == 2
    assert rows == [(2023, 2024, 10.0), (2023, 2025, 5.0), (2024, 2025, 20.0)]


def test_both_roles_in_one_query_are_named_by_their_paths():
    tree = sqlglot.parse_one(
        metric_semantic_sql(
            ORDER_SUM.name, ["order_date.dim_date.year", "ship_date.dim_date.year"]
        ),
        read="postgres",
    )
    out = expand_metric_query(
        tree, {ORDER_SUM.name: ORDER_SUM}, _order_registry(), ORDER_RELATIONSHIPS
    )
    assert out is not None
    assert out.named_selects[:2] == ["order_date.dim_date.year", "ship_date.dim_date.year"]


def test_a_two_hop_role_joins_every_hop_of_its_path():
    _, rows = _order_run(
        metric_semantic_sql(ORDER_SUM.name, ["ship_date.month_id.dim_month.month_name"])
    )
    assert rows == [("feb", 25.0), ("jan", 10.0)]


def test_one_to_one_dimension_groups():
    _, rows = _order_run(metric_semantic_sql(ORDER_SUM.name, ["customer_profile.segment"]))
    assert rows == [("gold", 30.0), ("silver", 5.0)]


def test_every_listed_role_playing_dimension_expands_and_groups():
    for dim in _order_dims():
        _, rows = _order_run(metric_semantic_sql(ORDER_SUM.name, [dim]))
        assert sum(r[-1] for r in rows) == 35.0, dim


def test_a_filter_on_a_role_joins_along_its_path():
    _, rows = _order_run(metric_semantic_sql(ORDER_SUM.name, [], "ship_date.dim_date.year = 2025"))
    assert rows == [(25.0,)]


def test_a_role_playing_table_named_without_its_path_is_refused():
    with pytest.raises(ValueError, match="more than one path; name one"):
        _order_run(metric_semantic_sql(ORDER_SUM.name, ["dim_date.year"]))


def test_an_unknown_path_is_refused():
    with pytest.raises(ValueError, match="more than one path; name one"):
        _order_run(metric_semantic_sql(ORDER_SUM.name, ["due_date.dim_date.year"]))
