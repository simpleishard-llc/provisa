# Copyright (c) 2026 Kenneth Stott
# Canary: b4be2874-c247-4ad2-b9a5-a191014c4290
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The nested comparison's forms: what each product is sent, how its answer is read, and that the
values come from the data's keys, the same for every product."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import copy
import json
import random
import sys
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from graphql import parse

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402
import competitor_volume as cv  # noqa: E402
import configurations as cf  # noqa: E402
import nested_forms as nf  # noqa: E402

COUNTS = [0, 1, 2, 90, 150, 900, 1_500, 6_000, 15_000, *[140_000] * 15]
KEYS = nf.Keys(
    tuple(nf.ZoneKey(i, n, n) for i, n in enumerate(COUNTS, 1)),
    2_900_000,
    datetime(2024, 1, 1),
    31,
)


def test_the_eight_forms_are_all_there_at_the_sizes_asked_for() -> None:
    assert {k.number for k in nf.KINDS.values()} == set(range(1, 9))
    assert KINDS_AT_ALL_SIZES <= {n for n, k in nf.KINDS.items() if k.sizes == nf.SIZES}


KINDS_AT_ALL_SIZES = {"zone_trips", "zone_trips_unordered", "trip_zone", "three_levels"}


@pytest.mark.parametrize("cell", nf.cells(), ids=lambda c: c.key)
@pytest.mark.parametrize("product", nf.PRODUCTS)
def test_every_form_is_a_document_with_each_value_declared(product: str, cell: nf.Cell) -> None:
    kind = nf.KINDS[cell.kind]
    (asked,) = nf.alone(cell, KEYS, "timed", 1)
    body = nf.spelled(product, kind, asked.values, in_text=False)
    (operation,) = parse(body["query"]).definitions
    declared = {v.variable.name.value for v in operation.variable_definitions}  # type: ignore[union-attr]
    assert declared == set(body["variables"]) == set(asked.values)
    in_text = nf.spelled(product, kind, asked.values, in_text=True)
    assert in_text["variables"] == {} and "$" not in in_text["query"]
    parse(in_text["query"])


def test_every_product_is_sent_the_same_values() -> None:
    assert nf.PRODUCTS == ("provisa", "hasura", "postgraphile", "apollo")
    for asked in nf.mixed(KEYS, "timed", 300):
        kind = nf.KINDS[asked.cell.kind]
        sent = [nf.spelled(p, kind, asked.values, False)["variables"] for p in nf.PRODUCTS]
        assert all(s == sent[0] for s in sent)


def test_a_sequence_is_the_seed_s_and_its_values_change() -> None:
    cell = nf.Cell("zone_trips", 100)
    first, again = (nf.alone(cell, KEYS, "timed", 200) for _ in range(2))
    assert [a.values for a in first] == [a.values for a in again]
    assert len({a.values["zone"] for a in first}) > 10
    assert [a.values for a in nf.alone(cell, KEYS, "warm", 200)] != [a.values for a in first]


def test_zones_are_drawn_by_their_trips() -> None:
    keys = nf.Keys((nf.ZoneKey(1, 900, 0), nf.ZoneKey(2, 100, 0)), 10, datetime(2024, 1, 1), 31)
    weighted, rng = keys.weighted(lambda z: True), random.Random(1)
    drawn = [weighted.draw(rng) for _ in range(4_000)]
    assert 0.87 < drawn.count(1) / len(drawn) < 0.93


def test_a_size_no_zone_holds_is_an_error() -> None:
    keys = nf.Keys((nf.ZoneKey(1, 5, 5),), 10_000_000, datetime(2024, 1, 1), 31)
    with pytest.raises(ValueError, match="no zone has the trips"):
        nf.alone(nf.Cell("zone_trips", 1_000), keys, "timed", 1)


def test_the_mix_holds_all_eight_forms_about_as_often() -> None:
    asked = nf.mixed(KEYS, "timed", 8_000)
    numbers = [nf.KINDS[a.cell.kind].number for a in asked]
    assert all(800 < numbers.count(n) < 1_200 for n in range(1, 9))
    assert {a.values["n"] for a in asked if a.cell == nf.Cell("zone_trips", 100)} == {80, 100, 120}


def test_the_mix_is_cut_at_the_largest_size() -> None:
    assert max(a.cell.size for a in nf.mixed(KEYS, "timed", 500, largest=100)) == 100


def _trip(product: str, n: int, **more: object) -> dict[str, object]:
    row = {c: n for c in nf.TRIP_COLUMNS} | {"fare_amount": "1.50" if n % 2 else 1.5}
    return {c if product in nf.SNAKE else cv.camel(c): v for c, v in row.items()} | more


def _listed(product: str, rows: list) -> object:
    """A list as the product sends it: PostGraphile's is a connection."""
    return {"nodes": rows} if product == "postgraphile" else rows


def test_every_product_s_answer_comes_to_one_shape() -> None:
    kind = nf.KINDS["three_levels"]
    answers = []
    for product in nf.PRODUCTS:
        names = nf.NAMES[product]
        zone = {"location_id": 7, "zone": "A"}
        if product not in nf.SNAKE:
            zone = {"locationId": 7, "zone": "A"}
        trips = [_trip(product, n, **{names["dropoff_zone"]: zone}) for n in (1, 2)]
        data = {
            names["zones"]: _listed(product, [zone | {names["pickups"]: _listed(product, trips)}])
        }
        answers.append(nf.answer_of(product, kind.read, data))
    assert all(a == answers[0] for a in answers)
    assert nf.values_in(kind.read, answers[0], "trip_id") == [1, 2]
    assert nf.values_in(kind.read, answers[0], "location_id") == [7, 7, 7]


def test_the_order_of_a_list_counts_only_where_it_was_asked_for() -> None:
    for name, same in (("zone_trips", False), ("zone_trips_unordered", True)):
        read = nf.KINDS[name].read
        zone = {"location_id": 7, "zone": "A"}
        one, two = (
            nf.answer_of(
                "hasura",
                read,
                {"taxi_zones": [zone | {"taxi_trips": [_trip("hasura", n) for n in order]}]},
            )
            for order in ((1, 2), (2, 1))
        )
        assert (one == two) is same


def test_the_aggregate_is_read_from_either_spelling() -> None:
    read = nf.KINDS["zone_aggregate"].read
    provisa = {
        "pb__taxiZones": [{"locationId": 7, "zone": "A"}],
        "pb__taxiTripsAggregate": {"aggregate": {"count": 3, "sum": {"totalAmount": "9.50"}}},
    }
    total = {"aggregate": {"count": 3, "sum": {"total_amount": 9.5}}}
    hasura = {"taxi_zones": [{"location_id": 7, "zone": "A", "taxi_trips_aggregate": total}]}
    trips = {"totalCount": 3, "aggregates": {"sum": {"totalAmount": "9.5"}}}
    zone = {"locationId": 7, "zone": "A", "taxiTripsByPickupZoneId": trips}
    postgraphile = {"allTaxiZones": {"nodes": [zone]}}
    assert nf.answer_of("provisa", read, provisa) == nf.answer_of("hasura", read, hasura)
    assert nf.answer_of("postgraphile", read, postgraphile) == nf.answer_of("hasura", read, hasura)
    assert ("provisa", "zone_aggregate") in nf.NOT_EXPRESSIBLE
    assert ("postgraphile", "zone_aggregate") not in nf.NOT_EXPRESSIBLE


def test_postgraphile_is_sent_a_connection_with_its_filter_order_and_first() -> None:
    values = {"after": 40, "n": 8}
    assert nf.spelled("postgraphile", nf.KINDS["zones_page"], values, True)["query"] == (
        "query { allTaxiZones(filter: {locationId: {greaterThan: 40}}, orderBy: [LOCATION_ID_ASC], "
        "first: 20) { nodes { locationId zone taxiTripsByPickupZoneId(orderBy: "
        "[PICKUP_DATETIME_ASC, TRIP_ID_ASC], first: 8) { nodes { tripId vendorId passengerCount "
        "tripDistance pickupZoneId dropoffZoneId fareAmount totalAmount } } } } }"
    )
    dated = {"zone": 7, "since": "2024-01-02T00:00:00", "until": "2024-01-03T00:00:00", "n": 5}
    dates = nf.spelled("postgraphile", nf.KINDS["child_filter"], dated, False)["query"]
    assert dates.startswith("query($zone: Int!, $since: Datetime!, $until: Datetime!, $n: Int!)")
    assert "filter: {pickupDatetime: {greaterThanOrEqualTo: $since, lessThan: $until}}" in dates


def test_postgraphile_filters_the_parents_through_any_of_their_children() -> None:
    query = nf.spelled("postgraphile", nf.KINDS["parent_filter"], {"first": 3, "last": 9}, True)
    assert query["query"] == (
        "query { allTaxiZones(filter: {taxiTripsByPickupZoneId: {some: {tripId: "
        "{greaterThanOrEqualTo: 3, lessThan: 9}}}}, orderBy: [LOCATION_ID_ASC]) "
        "{ nodes { locationId zone } } }"
    )


def test_postgraphile_reads_one_parent_row_as_an_object() -> None:
    query = nf.spelled("postgraphile", nf.KINDS["trip_zone"], {"first": 3, "n": 2}, True)["query"]
    assert "taxiZoneByPickupZoneId { locationId zone }" in query
    data = {"allTaxiTrips": {"nodes": [_trip("postgraphile", 3, taxiZoneByPickupZoneId=None)]}}
    (row,) = nf.answer_of("postgraphile", nf.KINDS["trip_zone"].read, data)
    assert row[-1] is None


def _models(name: str) -> tuple[dict, dict]:
    import configurations

    perf = yaml.safe_load((BENCH.parent / "config.yaml").read_text())
    conf = configurations.configuration("provisa", name)
    config = configurations.provisa_config(perf, conf)
    stock = json.loads(cc.HASURA_METADATA.read_text())
    metadata = copy.deepcopy(configurations.hasura_metadata(stock, conf.governed))
    nf.add_relationships(config)
    nf.add_hasura_relationships(metadata, conf.governed)
    return config, metadata


def test_both_models_have_every_relationship_the_forms_walk() -> None:
    config, metadata = _models(cf.LEAN)
    aliases = {r.get("graphql_alias") for r in config["relationships"]}
    walked = {"dropoffs", "pickup_zone", "dropoff_zone"}
    assert {nf.NAMES["provisa"][n] for n in walked} <= aliases
    tables = metadata["sources"][0]["tables"]
    related = {
        r["name"]
        for t in tables
        for k in ("array_relationships", "object_relationships")
        for r in t.get(k, [])
    }
    assert {nf.NAMES["hasura"][n] for n in (*walked, "pickups")} <= related


POSTGRAPHILE = BENCH / "competitors" / "postgraphile"


def _tags() -> dict:
    """The smart tags file: its comment lines, then plain JSON."""
    text = (POSTGRAPHILE / "postgraphile.tags.json5").read_text()
    return json.loads("\n".join(x for x in text.splitlines() if not x.startswith("//")))


def test_postgraphile_is_told_every_relationship_the_forms_walk() -> None:
    classes = _tags()["config"]["class"]
    assert classes["taxi_trips"]["tags"]["foreignKey"] == [
        "(pickup_zone_id) references taxi_zones (location_id)",
        "(dropoff_zone_id) references taxi_zones (location_id)",
    ]
    assert classes["bench_children"]["tags"]["foreignKey"] == (
        "(of_parent) references bench_parents (parent_id)"
    )


def test_postgraphile_offers_the_same_order_and_filter_without_the_child_keys_indexes() -> None:
    # bench_zone_time alone holds pickup_datetime, and it is dropped with the child keys' indexes;
    # the mix's filter on the pickup zone (mixed_workload.filter_form) is the condition on the
    # child key whose index the database without them has dropped
    tagged = _tags()["config"]["class"]["taxi_trips"]["attribute"]
    assert tagged == {
        nf.PICKED_UP_AT: {"tags": {"isIndexed": True}},
        "pickup_zone_id": {"tags": {"isIndexed": True}},
    }


def test_postgraphile_filters_with_the_pinned_connection_filter_plugin() -> None:
    package = json.loads((POSTGRAPHILE / "package.json").read_text())
    assert package["dependencies"]["postgraphile-plugin-connection-filter"] == "4.0.1"
    lock = json.loads((POSTGRAPHILE / "package-lock.json").read_text())
    pinned = lock["packages"]["node_modules/postgraphile-plugin-connection-filter"]
    assert pinned["version"] == "4.0.1"
    config = (POSTGRAPHILE / "graphile.config.mjs").read_text()
    assert "PostGraphileConnectionFilterPreset]" in config
    assert "schema: { connectionFilterRelations: true }" in config


def test_hasura_s_restricted_role_reads_the_masked_column_of_no_row() -> None:
    _, metadata = _models(cf.GOVERNANCE)
    (inherited,) = metadata["inherited_roles"]
    assert inherited["role_name"] == cf.RESTRICTED_ROLE
    (trips,) = [t for t in metadata["sources"][0]["tables"] if t["table"]["name"] == "taxi_trips"]
    granted = {p["role"]: p["permission"] for p in trips["select_permissions"]}
    assert set(granted) == set(inherited["role_set"])
    rows, mask = granted[nf.HASURA_ROWS_ROLE], granted[nf.HASURA_MASK_ROLE]
    # the masked column is the only one the two do not share, and so the only one read by a CASE
    assert set(mask["columns"]) - set(rows["columns"]) == {cf.MASKED_COLUMN}
    assert set(rows["columns"]) <= set(mask["columns"])
    assert rows["filter"] == {cf.FILTER_COLUMN: {"_eq": cf.FILTER_VALUE}}


def test_the_mix_leaves_out_a_form_a_product_fails() -> None:
    without = {"two_lists_10000", "two_lists_1000"}
    drawn = {a.cell.key for a in nf.mixed(KEYS, "timed", 8_000, without=without)}
    assert "two_lists_100" in drawn and not drawn & without
