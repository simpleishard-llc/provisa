# Copyright (c) 2026 Kenneth Stott
# Canary: 490adda1-18cb-4fca-a41d-fc747f8345a7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The competitor comparison's TLC volume forms, timing and limits probe that need no stack
(REQ-2396). The rows themselves are compared end to end in
tests/integration/test_bench_competitors_tlc_e2e.py."""

# Requirements: REQ-2396

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

import httpx
import pytest
import yaml
from graphql import parse

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402
import competitor_volume as cv  # noqa: E402

ENDPOINTS = cc.Endpoints(
    "http://provisa.test",
    "http://hasura.test",
    "http://postgraphile.test",
    "http://apollo.test",
    "http://constellation.test",
)
PERF_CONFIG = yaml.safe_load((cc.PERF / "config.yaml").read_text())


def test_the_volumes_are_one_to_one_hundred_thousand() -> None:
    assert cv.SIZES == (1, 10, 100, 1_000, 10_000, 100_000)
    assert set(cv.ITERATIONS) == set(cv.SIZES)


def test_every_size_has_both_forms_spelled_for_every_product() -> None:
    forms = cv.volume_forms(132)
    assert [f.id for f in forms] == [
        f"{kind}_{n}" for n in cv.SIZES for kind in ("trips", "zone_trips")
    ]
    for form in forms:
        assert set(form.spellings) == set(cc.PRODUCTS), form.id
        for spelling in form.spellings.values():
            assert spelling.variables["n"] == cv.size_of(form)


def test_every_product_query_of_every_volume_form_parses_as_graphql() -> None:
    for form in [*cc.forms(132), *cv.volume_forms(132)]:
        for product, spelling in form.spellings.items():
            parse(spelling.query)  # raises GraphQLSyntaxError on an unclosed selection set


def test_the_nested_form_is_one_zone_with_its_trips() -> None:
    nested = cv.nested_form(10, 132)
    for product, spelling in nested.spellings.items():
        assert spelling.variables["zone"] == 132, product
    assert "taxiTrips(" in nested.spellings["provisa"].query
    assert "taxi_trips(" in nested.spellings["hasura"].query
    assert "taxiTripsByPickupZoneId(" in nested.spellings["postgraphile"].query
    assert "taxi_trips(" in nested.spellings["apollo"].query


def _trip(i: int, style) -> dict:
    return {style(c): str(i) if c != "trip_id" else i for c in cv.TRIP_FORM_COLUMNS}


def test_the_flat_answers_reduce_to_the_same_rows() -> None:
    form = cv.flat_form(2)
    answers = {
        "provisa": {"pb__taxiTrips": [_trip(1, cv.camel), _trip(2, cv.camel)]},
        "hasura": {"taxi_trips": [_trip(1, cv._same), _trip(2, cv._same)]},
        "postgraphile": {"allTaxiTrips": {"nodes": [_trip(1, cv.camel), _trip(2, cv.camel)]}},
        "apollo": {"taxi_trips": [_trip(1, cv._same), _trip(2, cv._same)]},
        "constellation": {"taxi_trips": [_trip(1, cv._same), _trip(2, cv._same)]},
    }
    rows = {
        p: cc.row_counter(form.spellings[p].extract(answers[p]), form.columns) for p in cc.PRODUCTS
    }
    assert rows["provisa"] == rows["hasura"] == rows["postgraphile"] == rows["apollo"]
    assert rows["constellation"] == rows["hasura"]
    assert sum(rows["provisa"].values()) == 2


def test_the_nested_answers_reduce_to_one_row_per_trip() -> None:
    form = cv.nested_form(2, 132)
    zone = {"location_id": 132, "zone": "JFK Airport"}
    camel_zone = {"locationId": 132, "zone": "JFK Airport"}
    answers = {
        "provisa": {
            "pb__taxiZones": [{**camel_zone, "taxiTrips": [_trip(1, cv.camel), _trip(2, cv.camel)]}]
        },
        "hasura": {
            "taxi_zones": [{**zone, "taxi_trips": [_trip(1, cv._same), _trip(2, cv._same)]}]
        },
        "postgraphile": {
            "allTaxiZones": {
                "nodes": [
                    {
                        **camel_zone,
                        "taxiTripsByPickupZoneId": {
                            "nodes": [_trip(1, cv.camel), _trip(2, cv.camel)]
                        },
                    }
                ]
            }
        },
        "apollo": {
            "taxi_zones": [{**zone, "taxi_trips": [_trip(1, cv._same), _trip(2, cv._same)]}]
        },
        "constellation": {
            "taxi_zones": [{**zone, "taxi_trips": [_trip(1, cv._same), _trip(2, cv._same)]}]
        },
    }
    rows = {
        p: cc.row_counter(form.spellings[p].extract(answers[p]), form.columns) for p in cc.PRODUCTS
    }
    assert rows["provisa"] == rows["hasura"] == rows["postgraphile"] == rows["apollo"]
    assert rows["constellation"] == rows["hasura"]
    assert sum(rows["provisa"].values()) == 2


def test_a_volume_is_served_only_with_exactly_its_rows_on_every_product() -> None:
    row = tuple(range(len(cv.TRIP_FORM_COLUMNS)))
    two = Counter({row: 1, (*row[:-1], 99): 1})
    ok = cc.Outcome("trips_2", {p: two for p in cc.PRODUCTS})
    assert cv.VolumeOutcome(ok, 2).served
    assert not cv.VolumeOutcome(ok, 3).served
    short = cc.Outcome("trips_2", {**{p: two for p in cc.PRODUCTS}, "hasura": Counter({row: 1})})
    assert not cv.VolumeOutcome(short, 2).served


def test_cached_text_opts_the_operation_in() -> None:
    assert cv.cached_text("query($n: Int!) { a }") == "query($n: Int!) @cached { a }"
    assert cv.cached_text("query { a }") == "query @cached { a }"
    with pytest.raises(ValueError):
        cv.cached_text("{ a }")


def test_percentiles_and_throughput() -> None:
    samples = [float(i) for i in range(1, 101)]
    assert cv.percentile(samples, 50) == 50.0
    assert cv.percentile(samples, 95) == 95.0
    assert cv.percentile(samples, 99) == 99.0
    summary = cv.summarize([10.0, 10.0], rows=100, payload_bytes=1 << 20)
    assert summary["rows_per_s"] == pytest.approx(10_000)
    assert summary["mb_per_s"] == pytest.approx(100)


def _answer_for(body: dict) -> dict:
    return {"data": {}}


def test_a_cached_pass_is_na_for_products_without_a_response_cache() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a cached pass of a product with no response cache sends nothing")

    form = cv.flat_form(1)
    with httpx.Client(transport=httpx.MockTransport(refuse)) as client:
        for product in ("hasura", "postgraphile", "constellation", "apollo"):
            got = cv.time_form(client, ENDPOINTS, product, form, "cached", iterations=3)
            assert got["status"] == "NA", product


def test_provisa_cached_sends_the_directive_and_uncached_does_not() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["query"])
        return httpx.Response(200, json={"data": {"pb__taxiTrips": []}})

    form = cv.flat_form(1)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        uncached = cv.time_form(client, ENDPOINTS, "provisa", form, "uncached", 3, warmup=1)
        n_uncached = len(seen)
        cached = cv.time_form(client, ENDPOINTS, "provisa", form, "cached", 3, warmup=1)
    assert uncached["status"] == cached["status"] == "measured"
    assert uncached["n"] == cached["n"] == 3
    assert not any("@cached" in q for q in seen[:n_uncached])
    assert all("@cached" in q for q in seen[n_uncached:])


def test_a_failed_answer_is_not_timed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errors": [{"message": "boom"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RuntimeError, match="boom"):
            cv.time_form(client, ENDPOINTS, "hasura", cv.flat_form(1), "uncached", 2)


# ---- the limits probe, against a stand-in server --------------------------------------------

ROW = {
    "provisa": ("pb__taxiTrips", '{"tripId":1,"x":"yyyyyyyyyy"}'),
    "hasura": ("taxi_trips", '{"trip_id":1,"x":"yyyyyyyyyy"}'),
    "postgraphile": ("allTaxiTrips", '{"tripId":1,"x":"yyyyyyyyyy"}'),
    "apollo": ("taxi_trips", '{"trip_id":1,"x":"yyyyyyyyyy"}'),
    "constellation": ("taxi_trips", '{"trip_id":1,"x":"yyyyyyyyyy"}'),
}


def _server(product: str, serve: dict[int, str]):
    """A stand-in: for each asked size ``serve`` says what happens: ``ok``, ``short``, ``http500``,
    ``gqlerror``, ``reset`` or ``timeout``."""
    field, row = ROW[product]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        n = body.get("variables", {}).get("n")
        if n is None:  # the aliveness check
            return httpx.Response(200, json={"data": {"__typename": "Query"}})
        what = serve[n]
        if what == "http500":
            return httpx.Response(500, text="Internal Server Error")
        if what == "gqlerror":
            return httpx.Response(200, json={"errors": [{"message": "response too large"}]})
        if what == "reset":
            raise httpx.ReadError("connection reset")
        if what == "timeout":
            raise httpx.ReadTimeout("slow")
        count = n if what == "ok" else n - 1
        rows = ",".join([row] * count)
        payload = '{"data":{"%s":%s}}' % (
            field,
            f'{{"nodes":[{rows}]}}' if product == "postgraphile" else f"[{rows}]",
        )
        return httpx.Response(200, content=payload.encode())

    return httpx.MockTransport(handler)


@pytest.mark.parametrize("product", cc.PRODUCTS)
def test_the_probe_doubles_until_the_product_fails(product: str) -> None:
    serve = {4: "ok", 8: "ok", 16: "ok", 32: "http500"}
    got = cv.probe(
        ENDPOINTS, product, available_rows=1000, start=4, transport=_server(product, serve)
    )
    assert got.outcome == "failed"
    assert got.largest_served == 16
    assert got.failed_size == 32
    assert got.failure_mode.startswith("HTTP 500")
    assert got.payload_bytes_basis.startswith("estimated from")
    assert got.failed_payload_bytes == pytest.approx(got.largest_served_bytes / 16 * 32, abs=1)
    assert got.alive_after is True


def test_a_graphql_error_is_a_failure_with_its_text() -> None:
    serve = {4: "ok", 8: "gqlerror"}
    got = cv.probe(ENDPOINTS, "hasura", 1000, start=4, transport=_server("hasura", serve))
    assert (got.largest_served, got.failed_size) == (4, 8)
    assert "response too large" in got.failure_mode


def test_a_dropped_connection_and_a_timeout_are_failures() -> None:
    reset = cv.probe(
        ENDPOINTS, "provisa", 1000, start=4, transport=_server("provisa", {4: "ok", 8: "reset"})
    )
    assert reset.failure_mode.startswith("connection: ReadError")
    slow = cv.probe(
        ENDPOINTS, "provisa", 1000, start=4, transport=_server("provisa", {4: "ok", 8: "timeout"})
    )
    assert slow.failure_mode.startswith("timeout: ReadTimeout")


def test_a_short_answer_within_the_table_is_a_failure() -> None:
    got = cv.probe(
        ENDPOINTS,
        "postgraphile",
        1000,
        start=4,
        transport=_server("postgraphile", {4: "ok", 8: "short"}),
    )
    assert got.failed_size == 8
    assert got.failure_mode.startswith("short answer: 7 rows for 8 asked")
    assert got.payload_bytes_basis == "received before the failure"


def test_a_failure_at_the_start_has_nothing_served() -> None:
    got = cv.probe(
        ENDPOINTS, "provisa", 1000, start=4, transport=_server("provisa", {4: "http500"})
    )
    assert got.largest_served is None
    assert got.failed_payload_bytes is None


def test_the_probe_and_the_volume_runs_cover_apollo() -> None:
    # the limits probe and the volume runs take the product key "apollo"
    assert set(cv.ROW_KEY) == set(cv.RESPONSE_CACHE) == set(cc.PRODUCTS)
    assert cv.ROW_KEY["apollo"] == b'"trip_id"'
    assert cv.RESPONSE_CACHE["apollo"] is False
    for form in cv.volume_forms(132):
        assert "apollo" in form.spellings, form.id


def test_a_timing_row_carries_the_products_label_and_group() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"taxi_trips": [{"trip_id": 1}]}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        row = cv.timing_row(client, ENDPOINTS, "apollo", cv.flat_form(1), "uncached", 2)
    assert (row["product"], row["label"], row["group"]) == (
        "apollo",
        "Apollo Server + Prisma",
        "hand-written baseline",
    )
    assert row["status"] == "measured"


def test_the_probe_stops_where_the_table_ends_or_at_the_ceiling() -> None:
    serve = {4: "ok", 8: "ok", 16: "ok", 32: "ok"}
    ended = cv.probe(ENDPOINTS, "hasura", 20, start=4, transport=_server("hasura", serve))
    assert (ended.outcome, ended.largest_served, ended.failed_size) == ("not_reached", 16, None)
    capped = cv.probe(
        ENDPOINTS, "hasura", 1000, start=4, ceiling=8, transport=_server("hasura", serve)
    )
    assert (capped.outcome, capped.largest_served) == ("ceiling", 8)


def test_provisa_reads_the_taxi_tables_and_the_zone_to_trips_relationship() -> None:
    config = cv.provisa_tlc_config(PERF_CONFIG)
    assert [s["id"] for s in config["sources"]] == ["bench-postgresql"]
    tables = {t["table"]: t for t in config["tables"]}
    assert set(tables) == {"taxi_zones", "taxi_trips"}
    assert [c["name"] for c in tables["taxi_trips"]["columns"]] == [
        c.name for c in cv.tlc.TRIP_COLUMNS
    ]
    assert [c["name"] for c in tables["taxi_zones"]["columns"] if c.get("is_primary_key")] == [
        "location_id"
    ]
    (rel,) = config["relationships"]
    assert (rel["source_table_id"], rel["source_column"]) == ("taxi_zones", "location_id")
    assert (rel["target_table_id"], rel["target_column"]) == ("taxi_trips", "pickup_zone_id")
    assert rel["cardinality"] == "one-to-many"


def test_provisa_exposes_the_trips_aggregate_root_the_aggregate_form_queries() -> None:
    # REQ-653: the aggregate root is opt-in per table; without it Provisa has no
    # pb__taxiTripsAggregate and the aggregate form fails on every product comparison.
    tables = {t["table"]: t for t in cv.provisa_tlc_config(PERF_CONFIG)["tables"]}
    assert tables["taxi_trips"]["enable_aggregates"] is True
    (aggregate,) = [f for f in cc.forms(0) if f.id == "aggregate"]
    assert "pb__taxiTripsAggregate" in aggregate.spellings["provisa"].query


def test_hasura_and_postgraphile_register_the_same_relationship() -> None:
    metadata = json.loads((cc.COMPETITORS / "hasura" / "metadata_tlc.json").read_text())
    (source,) = metadata["sources"]
    tables = {t["table"]["name"]: t for t in source["tables"]}
    assert set(tables) == {"taxi_zones", "taxi_trips"}
    (rel,) = tables["taxi_zones"]["array_relationships"]
    assert rel["name"] == "taxi_trips"
    assert rel["using"]["manual_configuration"]["column_mapping"] == {
        "location_id": "pickup_zone_id"
    }
    tags = (cc.COMPETITORS / "postgraphile" / "postgraphile.tags.json5").read_text()
    assert "(pickup_zone_id) references taxi_zones (location_id)" in tags
