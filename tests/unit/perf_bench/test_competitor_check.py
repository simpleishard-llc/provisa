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

COMPOSE = yaml.safe_load((cc.PERF / "docker-compose.yml").read_text())


ZONE = 132


def test_there_is_no_generated_data_path() -> None:
    assert not hasattr(cc, "provisa_config")
    assert not hasattr(cc, "ORDER_ID")
    assert not (cc.COMPETITORS / "hasura" / "metadata.json").exists()
    assert cc.HASURA_METADATA.name == "metadata_tlc.json"
    source = Path(cc.__file__).read_text()
    for generated in ("orders", "order_items", "generate_postgres"):
        assert generated not in source, generated


def test_every_form_is_spelled_for_every_product() -> None:
    forms = cc.forms(ZONE)
    assert [f.id for f in forms] == [
        "point_lookup",
        "filtered_list",
        "nested_one_to_many",
        "aggregate",
    ]
    for form in forms:
        assert set(form.spellings) == set(cc.PRODUCTS), form.id


def test_the_forms_read_the_taxi_tables_and_the_zone() -> None:
    for form in cc.forms(ZONE):
        for product, spelling in form.spellings.items():
            assert "taxi" in spelling.query.lower() or "Taxi" in spelling.query, (form.id, product)
    by_id = {f.id: f for f in cc.forms(ZONE)}
    assert by_id["point_lookup"].spellings["provisa"].variables == {"trip_id": cc.TRIP_ID}
    for form in ("filtered_list", "nested_one_to_many"):
        assert by_id[form].spellings["hasura"].variables["zone"] == ZONE


def test_a_nested_answer_is_one_row_per_child() -> None:
    nested = next(f for f in cc.forms(ZONE) if f.id == "nested_one_to_many")
    data = {
        "allTaxiZones": {
            "nodes": [
                {
                    "locationId": "7",
                    "zone": "Astoria",
                    "taxiTripsByPickupZoneId": {
                        "nodes": [
                            {"tripId": "1", "vendorId": 2, "fareAmount": "10.50"},
                            {"tripId": "2", "vendorId": 1, "fareAmount": "7"},
                        ]
                    },
                },
                {
                    "locationId": "8",
                    "zone": "Bronx",
                    "taxiTripsByPickupZoneId": {"nodes": []},
                },
            ]
        }
    }
    rows = nested.spellings["postgraphile"].extract(data)
    assert cc.row_counter(rows, nested.columns) == Counter(
        {
            (Decimal("7.00"), "Astoria", Decimal("1.00"), Decimal("2.00"), Decimal("10.50")): 1,
            (Decimal("7.00"), "Astoria", Decimal("2.00"), Decimal("1.00"), Decimal("7.00")): 1,
            (Decimal("8.00"), "Bronx", None, None, None): 1,
        }
    )


def test_a_trip_answer_reduces_to_the_same_row_on_every_product() -> None:
    point = next(f for f in cc.forms(ZONE) if f.id == "point_lookup")
    values = dict(
        zip(cc.TRIP_COLUMNS, (1234, 2, 132, 161, 1, "3.40", "15.70", "22.15"), strict=True)
    )
    answers = {
        "provisa": {"pb__taxiTrips": [{cc.camel(c): v for c, v in values.items()}]},
        "hasura": {"taxi_trips_by_pk": values},
        "postgraphile": {"taxiTripByTripId": {cc.camel(c): str(v) for c, v in values.items()}},
    }
    rows = {
        p: cc.row_counter(point.spellings[p].extract(answers[p]), point.columns)
        for p in cc.PRODUCTS
    }
    assert rows["provisa"] == rows["hasura"] == rows["postgraphile"]
    assert sum(rows["provisa"].values()) == 1


def test_a_missing_trip_is_no_row() -> None:
    point = next(f for f in cc.forms(ZONE) if f.id == "point_lookup")
    assert point.spellings["hasura"].extract({"taxi_trips_by_pk": None}) == []
    assert point.spellings["postgraphile"].extract({"taxiTripByTripId": None}) == []


def test_a_number_compares_equal_however_it_was_sent() -> None:
    # PostGraphile's BigFloat string, Hasura's JSON number and a double sum's binary noise
    assert cc.norm("4999.10") == cc.norm(4999.1) == cc.norm(4999.099999999999)
    assert cc.norm("1234") == cc.norm(1234)
    assert cc.norm("Astoria") == "Astoria"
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
    assert set(tables) == {"taxi_zones", "taxi_trips"}
    assert [r["name"] for r in tables["taxi_zones"]["array_relationships"]] == ["taxi_trips"]
    assert [r["name"] for r in tables["taxi_trips"]["object_relationships"]] == ["pickup_zone"]
