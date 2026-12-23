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
import re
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
        "constellation": {"taxi_trips_by_pk": values},
        "postgraphile": {"taxiTripByTripId": {cc.camel(c): str(v) for c, v in values.items()}},
        # Apollo Server + Prisma: the models' snake_case names, Decimal as a string
        "apollo": {"taxi_trips_by_pk": values},
    }
    rows = {
        p: cc.row_counter(point.spellings[p].extract(answers[p]), point.columns)
        for p in cc.PRODUCTS
    }
    assert rows["provisa"] == rows["hasura"] == rows["postgraphile"] == rows["apollo"]
    assert rows["constellation"] == rows["hasura"]
    assert sum(rows["provisa"].values()) == 1


def test_a_missing_trip_is_no_row() -> None:
    point = next(f for f in cc.forms(ZONE) if f.id == "point_lookup")
    assert point.spellings["hasura"].extract({"taxi_trips_by_pk": None}) == []
    assert point.spellings["postgraphile"].extract({"taxiTripByTripId": None}) == []
    assert point.spellings["apollo"].extract({"taxi_trips_by_pk": None}) == []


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
    assert services["hasura"]["image"] == HASURA_IMAGE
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


HASURA_IMAGE = "hasura/graphql-engine:v2.51.9-ce"


def test_every_place_the_bench_runs_hasura_names_the_community_edition_image() -> None:
    # Maintainer 2026-12-22: the bench runs Hasura's -ce image. The limits probe records the image
    # of the container the compose file starts; recorded results keep the image they ran.
    results = cc.PERF / "bench" / "results"
    named: dict[str, set[str]] = {}
    for path in cc.PERF.rglob("*"):
        if not path.is_file() or path.is_relative_to(results):
            continue
        if path.suffix not in {".yml", ".yaml", ".py", ".sh", ".json", ".md"}:
            continue
        for tag in re.findall(r"hasura/graphql-engine:([\w.\-]+)", path.read_text()):
            named.setdefault(str(path.relative_to(cc.PERF)), set()).add(tag)
    assert "docker-compose.yml" in named
    assert "bench/setup-effort/hasura/steps.yaml" in named
    assert {p: tags for p, tags in named.items() if tags != {"v2.51.9-ce"}} == {}


def test_apollo_is_a_hand_written_baseline_reported_apart() -> None:
    assert cc.PRODUCTS == ("provisa", "hasura", "postgraphile", "constellation", "apollo")
    assert cc.GENERATED == ("provisa", "hasura", "postgraphile", "constellation")
    assert cc.BASELINES == ("apollo",)
    assert cc.LABEL["apollo"] == "Apollo Server + Prisma"
    assert cc.report_fields("apollo") == {
        "label": "Apollo Server + Prisma",
        "group": "hand-written baseline",
    }
    assert cc.report_fields("hasura")["group"] == "generated API"
    assert cc.Endpoints("p", "h", "g", "http://apollo.test/", "c").url("apollo") == (
        "http://apollo.test/graphql"
    )


def test_constellation_is_sent_hasuras_text_with_its_admin_secret() -> None:
    for form in cc.forms(ZONE):
        assert form.spellings["constellation"] == form.spellings["hasura"]
    assert cc.GRAPHQL_PATH["constellation"] == cc.GRAPHQL_PATH["hasura"]
    assert cc.headers_for("constellation") == {"x-hasura-admin-secret": cc.CONSTELLATION_SECRET}
    assert cc.headers_for("provisa") == {"X-Provisa-Role": cc.PROVISA_ROLE}
    for product in ("hasura", "postgraphile", "apollo"):
        assert cc.headers_for(product) == {}


def test_constellation_is_pinned_by_digest_and_reads_hasuras_metadata() -> None:
    service = COMPOSE["services"]["constellation"]
    version, digest = service["image"].split("@")
    assert version == "nhost/constellation:0.8.2"
    assert digest.startswith("sha256:") and len(digest) == 71
    env = service["environment"]
    assert env["CONSTELLATION_ADMIN_SECRET"] == cc.CONSTELLATION_SECRET
    assert env["CONSTELLATION_HASURA_UPSTREAM_URL"] == ""  # it proxies nothing to a Hasura
    root = cc.COMPETITORS / "constellation" / "metadata"
    sources = yaml.safe_load((root / "databases" / "databases.yaml").read_text())
    assert sources == json.loads(cc.HASURA_METADATA.read_text())["sources"]


def test_an_outcome_lists_apollo_after_the_generated_products() -> None:
    rows = Counter({(1,): 1})
    differs = cc.Outcome("point_lookup", {**{p: rows for p in cc.PRODUCTS}, "apollo": Counter()})
    assert not differs.equal
    text = differs.describe()
    assert text.index("postgraphile:") < text.index("baseline Apollo Server + Prisma (apollo):")
    same = cc.Outcome("point_lookup", {p: rows for p in cc.PRODUCTS})
    assert same.describe() == (
        "point_lookup: 1 rows, equal on every product (provisa, hasura, postgraphile, "
        "constellation; baseline Apollo Server + Prisma)"
    )


def test_the_apollo_nested_answer_is_one_row_per_child() -> None:
    nested = next(f for f in cc.forms(ZONE) if f.id == "nested_one_to_many")
    data = {
        "taxi_zones": [
            {
                "location_id": 7,
                "zone": "Astoria",
                "taxi_trips": [{"trip_id": 1, "vendor_id": 2, "fare_amount": "10.50"}],
            },
            {"location_id": 8, "zone": "Astoria Park", "taxi_trips": []},
        ]
    }
    rows = nested.spellings["apollo"].extract(data)
    assert cc.row_counter(rows, nested.columns) == Counter(
        {
            (Decimal("7.00"), "Astoria", Decimal("1.00"), Decimal("2.00"), Decimal("10.50")): 1,
            (Decimal("8.00"), "Astoria Park", None, None, None): 1,
        }
    )


def test_the_apollo_aggregate_reads_its_own_aggregate_field() -> None:
    aggregate = next(f for f in cc.forms(ZONE) if f.id == "aggregate")
    spelling = aggregate.spellings["apollo"]
    assert "taxi_trips_aggregate" in spelling.query
    rows = spelling.extract(
        {"taxi_trips_aggregate": {"count": 3, "sum": {"total_amount": "42.25"}}}
    )
    assert rows == [{"n": 3, "revenue": "42.25"}]
    schema = (cc.COMPETITORS / "apollo" / "schema.graphql").read_text()
    assert "taxi_trips_aggregate: taxi_trips_aggregate!" in schema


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
    # only the relations of the dataset the database holds: the comparison reads the TLC trips
    assert 'node relate.mjs schema.prisma "$BENCH_DATASETS"' in start
    assert apollo["environment"]["BENCH_DATASETS"] == "tlc"
    server = (cc.COMPETITORS / "apollo" / "server.mjs").read_text()
    # relationJoins is a preview in Prisma 7.10.1: relations are loaded by its batching
    assert 'relationLoadStrategy: "join"' not in server
    assert "prisma[model].findUnique({ where: { [key]: parent[key] } })[field](" in server
    assert "ApolloServerPluginUsageReportingDisabled()" in server


def test_hasura_tracks_both_tables_and_the_relationship_both_ways() -> None:
    metadata = json.loads(cc.HASURA_METADATA.read_text())
    (source,) = metadata["sources"]
    tables = {t["table"]["name"]: t for t in source["tables"]}
    assert set(tables) == {"taxi_zones", "taxi_trips"}
    assert [r["name"] for r in tables["taxi_zones"]["array_relationships"]] == ["taxi_trips"]
    assert [r["name"] for r in tables["taxi_trips"]["object_relationships"]] == ["pickup_zone"]
