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
answer reduction and value normalisation, and the competitors' pinned compose services. The rows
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


def test_hasura_tracks_both_tables_and_the_relationship_both_ways() -> None:
    metadata = json.loads(cc.HASURA_METADATA.read_text())
    (source,) = metadata["sources"]
    tables = {t["table"]["name"]: t for t in source["tables"]}
    assert set(tables) == {"orders", "order_items"}
    assert [r["name"] for r in tables["orders"]["array_relationships"]] == ["order_items"]
    assert [r["name"] for r in tables["order_items"]["object_relationships"]] == ["order"]
