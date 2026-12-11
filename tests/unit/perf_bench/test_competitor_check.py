# Copyright (c) 2026 Kenneth Stott
# Canary: 13646dfd-b59a-4fbf-972d-c532aebcea68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The competitor comparison's pieces that need no stack (REQ-2396): Provisa's single-source config,
answer reduction and value normalisation, the competitors' pinned compose services, and Apollo
Server + Prisma reported apart from the products that generate their API. The rows
themselves are compared end to end in tests/integration/test_bench_competitors_e2e.py."""

# Requirements: REQ-2396

from __future__ import annotations

import json
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

import yaml

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402

PERF_CONFIG = yaml.safe_load((cc.PERF / "config.yaml").read_text())
COMPOSE = yaml.safe_load((cc.PERF / "docker-compose.yml").read_text())


def test_provisa_reads_only_the_bench_postgresql_source() -> None:
    config = cc.provisa_config(PERF_CONFIG)
    assert [s["id"] for s in config["sources"]] == ["bench-postgresql"]
    assert sorted(t["table"] for t in config["tables"]) == ["order_items", "orders"]
    assert [r["id"] for r in config["relationships"]] == ["bench-orders-items"]
    # the bench's own naming: the domain prefix stays, so the root field is pb__orders
    assert config["naming"] == PERF_CONFIG["naming"]
    assert not {"data_products", "functions", "metrics", "webhooks", "tag_assignments"} & set(
        config
    )


def test_every_form_is_spelled_for_every_product() -> None:
    assert [f.id for f in cc.FORMS] == [
        "point_lookup",
        "filtered_list",
        "nested_one_to_many",
        "aggregate",
    ]
    for form in cc.FORMS:
        assert set(form.spellings) == set(cc.PRODUCTS), form.id


def test_the_point_lookup_is_the_benchs_own_text() -> None:
    import queries

    (bench,) = [q for q in queries.QUERIES if q.id == "point_lookup"]
    ours = cc.FORMS[0].spellings["provisa"].query
    assert " ".join(ours.split()) == " ".join(bench.graphql.split())


def test_a_nested_answer_is_one_row_per_child() -> None:
    nested = next(f for f in cc.FORMS if f.id == "nested_one_to_many")
    data = {
        "allOrders": {
            "nodes": [
                {
                    "orderId": "7",
                    "amount": "10.50",
                    "orderItemsByOrderId": {
                        "nodes": [
                            {"itemId": "1", "sku": "SKU-1", "quantity": 2},
                            {"itemId": "2", "sku": "SKU-2", "quantity": 1},
                        ]
                    },
                },
                {"orderId": "8", "amount": "3", "orderItemsByOrderId": {"nodes": []}},
            ]
        }
    }
    rows = nested.spellings["postgraphile"].extract(data)
    assert cc.row_counter(rows, nested.columns) == Counter(
        {
            (Decimal("7.00"), Decimal("10.50"), Decimal("1.00"), "SKU-1", Decimal("2.00")): 1,
            (Decimal("7.00"), Decimal("10.50"), Decimal("2.00"), "SKU-2", Decimal("1.00")): 1,
            (Decimal("8.00"), Decimal("3.00"), None, None, None): 1,
        }
    )


def test_a_number_compares_equal_however_it_was_sent() -> None:
    # PostGraphile's BigFloat string, Hasura's JSON number and a double sum's binary noise
    assert cc.norm("4999.10") == cc.norm(4999.1) == cc.norm(4999.099999999999)
    assert cc.norm("1234") == cc.norm(1234)
    assert cc.norm("SKU-000001") == "SKU-000001"
    assert cc.norm(None) is None


def test_an_empty_answer_is_never_equal() -> None:
    empty = cc.Outcome("point_lookup", {p: Counter() for p in cc.PRODUCTS})
    assert not empty.equal


def test_the_competitors_are_pinned_compose_services_off_by_default() -> None:
    services = COMPOSE["services"]
    assert services["hasura"]["image"] == "hasura/graphql-engine:v2.51.9"
    assert services["hasura"]["environment"]["HASURA_GRAPHQL_ENABLE_TELEMETRY"] == "false"
    graphile = services["postgraphile"]
    package = json.loads((cc.COMPETITORS / "postgraphile" / "package.json").read_text())
    assert package["dependencies"]["postgraphile"] == "5.2.2"
    assert graphile["image"] == "provisa-perf-postgraphile:5.2.2"
    dockerfile = (cc.COMPETITORS / "postgraphile" / "Dockerfile").read_text()
    assert "FROM node:22.24.0-alpine" in dockerfile
    assert "npm ci" in dockerfile
    for name in ("hasura", "postgraphile"):
        assert services[name]["profiles"] == ["competitors"], name
        url = services[name]["environment"].get("HASURA_GRAPHQL_DATABASE_URL") or services[name][
            "environment"
        ].get("DATABASE_URL")
        assert url.endswith("@postgresql:5432/provisa_bench"), name


def test_apollo_is_a_hand_written_baseline_reported_apart() -> None:
    assert cc.PRODUCTS == ("provisa", "hasura", "postgraphile", "apollo")
    assert cc.GENERATED == ("provisa", "hasura", "postgraphile")
    assert cc.BASELINES == ("apollo",)
    assert cc.LABEL["apollo"] == "Apollo Server + Prisma"
    assert cc.report_fields("apollo") == {
        "label": "Apollo Server + Prisma",
        "group": "hand-written baseline",
    }
    assert cc.report_fields("hasura")["group"] == "generated API"
    assert cc.Endpoints("p", "h", "g", "http://apollo.test/").url("apollo") == (
        "http://apollo.test/graphql"
    )


def test_an_outcome_lists_apollo_after_the_generated_products() -> None:
    rows = Counter({(1,): 1})
    differs = cc.Outcome("point_lookup", {**{p: rows for p in cc.PRODUCTS}, "apollo": Counter()})
    assert not differs.equal
    text = differs.describe()
    assert text.index("postgraphile:") < text.index("baseline Apollo Server + Prisma (apollo):")
    same = cc.Outcome("point_lookup", {p: rows for p in cc.PRODUCTS})
    assert same.describe() == (
        "point_lookup: 1 rows, equal on every product (provisa, hasura, postgraphile; "
        "baseline Apollo Server + Prisma)"
    )


def test_the_apollo_nested_answer_is_one_row_per_child() -> None:
    nested = next(f for f in cc.FORMS if f.id == "nested_one_to_many")
    data = {
        "orders": [
            {
                "order_id": "7",
                "amount": "10.50",
                "order_items": [{"item_id": "1", "sku": "SKU-1", "quantity": 2}],
            },
            {"order_id": "8", "amount": "3", "order_items": []},
        ]
    }
    rows = nested.spellings["apollo"].extract(data)
    assert cc.row_counter(rows, nested.columns) == Counter(
        {
            (Decimal("7.00"), Decimal("10.50"), Decimal("1.00"), "SKU-1", Decimal("2.00")): 1,
            (Decimal("8.00"), Decimal("3.00"), None, None, None): 1,
        }
    )


def test_apollo_and_prisma_are_a_pinned_compose_service_off_by_default() -> None:
    apollo = COMPOSE["services"]["apollo"]
    package = json.loads((cc.COMPETITORS / "apollo" / "package.json").read_text())
    pins = package["dependencies"]
    assert pins["@apollo/server"] == "5.5.4"
    assert pins["prisma"] == pins["@prisma/client"] == pins["@prisma/adapter-pg"] == "7.10.1"
    assert apollo["image"] == "provisa-perf-apollo:5.5.4-prisma-7.10.1"
    assert apollo["profiles"] == ["competitors"]
    assert apollo["environment"]["DATABASE_URL"].endswith("@postgresql:5432/provisa_bench")
    assert apollo["environment"]["CHECKPOINT_DISABLE"] == "1"  # Prisma's telemetry off
    dockerfile = (cc.COMPETITORS / "apollo" / "Dockerfile").read_text()
    assert "FROM node:22.24.0-alpine" in dockerfile
    assert "npm ci" in dockerfile
    start = (cc.COMPETITORS / "apollo" / "start.sh").read_text()
    # the schema is introspected from the bench database, then the bench's relations are added
    assert start.index("prisma db pull") < start.index("relate.mjs") < start.index("generate")
    # only the relations of the dataset the database holds: the demo's seeder loads orders
    assert 'node relate.mjs schema.prisma "$BENCH_DATASETS"' in start
    assert apollo["environment"]["BENCH_DATASETS"] == "orders"
    server = (cc.COMPETITORS / "apollo" / "server.mjs").read_text()
    assert 'relationLoadStrategy: "join"' in server
    assert "ApolloServerPluginUsageReportingDisabled()" in server


def test_hasura_tracks_both_tables_and_the_relationship_both_ways() -> None:
    metadata = json.loads(cc.HASURA_METADATA.read_text())
    (source,) = metadata["sources"]
    tables = {t["table"]["name"]: t for t in source["tables"]}
    assert set(tables) == {"orders", "order_items"}
    assert [r["name"] for r in tables["orders"]["array_relationships"]] == ["order_items"]
    assert [r["name"] for r in tables["order_items"]["object_relationships"]] == ["order"]
