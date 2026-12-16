# Copyright (c) 2026 Kenneth Stott
# Canary: 0a7d0f21-ad03-4352-a85a-968cf1434148
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Apollo Server with Prisma in the nested comparison (REQ-2396, amended 2026-12-15: the comparison
set), and every product's connection pool the same total as Provisa's (amended 2026-12-15 by the
lead): each nested form is a valid document of Apollo's schema, its answer comes to the one shape,
its parts and relations are the others', and Hasura's pool is set to Provisa's total."""

# Requirements: REQ-2396

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from graphql import build_schema, parse, validate

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402
import competitor_stack as cs  # noqa: E402
import competitor_volume as cv  # noqa: E402
import configurations as cf  # noqa: E402
import cores  # noqa: E402
import mixed_workload as mw  # noqa: E402
import nested_bench as nb  # noqa: E402
import nested_forms as nf  # noqa: E402
import nested_rounds as nr  # noqa: E402

APOLLO = BENCH / "competitors" / "apollo"
SCHEMA = build_schema((APOLLO / "schema.graphql").read_text())
KEYS = nf.Keys(
    tuple(nf.ZoneKey(i, n, n) for i, n in enumerate([0, 2, 90, 1_500, 15_000, *[140_000] * 30], 1)),
    2_900_000,
    datetime(2024, 1, 1),
    31,
)


def _valid(query: str) -> None:
    errors = validate(SCHEMA, parse(query))
    assert errors == [], f"{query}: {errors}"


# --------------------------------------------------------------------------------------------
# The forms on Apollo's schema
# --------------------------------------------------------------------------------------------


def test_apollo_is_one_of_the_products_the_nested_forms_are_compared_with() -> None:
    assert nf.COMPETITORS == ("hasura", "postgraphile", "apollo")
    assert nf.PRODUCTS == ("provisa", "hasura", "postgraphile", "apollo")


@pytest.mark.parametrize("cell", nf.cells(nf.FORMS), ids=lambda c: c.key)
def test_every_nested_form_is_a_valid_document_of_apollo_s_schema(cell: nf.Cell) -> None:
    kind = nf.FORMS[cell.kind]
    (asked,) = nf.alone(cell, KEYS, "timed", 1)
    for in_text in (False, True):
        _valid(nf.spelled("apollo", kind, asked.values, in_text)["query"])


def test_the_flat_forms_are_valid_documents_of_apollo_s_schema() -> None:
    for form in cc.forms(7):
        _valid(form.spellings["apollo"].query)
    for form in cv.volume_forms(7, (1, 100)):
        _valid(form.spellings["apollo"].query)
    _valid(mw.filter_form(10, 7).spellings["apollo"].query)


def test_apollo_is_sent_prisma_s_filters_a_list_of_orders_and_a_limit() -> None:
    values = {"after": 40, "n": 8}
    assert nf.spelled("apollo", nf.KINDS["zones_page"], values, True)["query"] == (
        "query { taxi_zones(where: {location_id: {gt: 40}}, order_by: {location_id: asc}, "
        "limit: 20) { location_id zone taxi_trips(order_by: [{pickup_datetime: asc}, "
        "{trip_id: asc}], limit: 8) { trip_id vendor_id passenger_count trip_distance "
        "pickup_zone_id dropoff_zone_id fare_amount total_amount } } }"
    )
    dated = {"zone": 7, "since": "2024-01-02T00:00:00", "until": "2024-01-03T00:00:00", "n": 5}
    dates = nf.spelled("apollo", nf.KINDS["child_filter"], dated, False)["query"]
    assert dates.startswith("query($zone: Int!, $since: Timestamp!, $until: Timestamp!, $n: Int!)")
    assert "where: {location_id: {equals: $zone}}" in dates
    assert "where: {pickup_datetime: {gte: $since, lt: $until}}" in dates


def test_apollo_filters_the_parents_through_some_of_their_children() -> None:
    query = nf.spelled("apollo", nf.KINDS["parent_filter"], {"first": 3, "last": 9}, True)
    assert query["query"] == (
        "query { taxi_zones(where: {taxi_trips: {some: {trip_id: {gte: 3, lt: 9}}}}, "
        "order_by: {location_id: asc}) { location_id zone } }"
    )


def _trip(n: int, **more: object) -> dict[str, object]:
    return {c: n for c in nf.TRIP_COLUMNS} | {"fare_amount": "1.50"} | more


def test_apollo_s_answer_comes_to_the_shape_of_hasura_s() -> None:
    kind = nf.KINDS["three_levels"]
    zone = {"location_id": 7, "zone": "A"}
    trips = [_trip(n, dropoff_zone=zone) for n in (1, 2)]
    hasura = {"taxi_zones": [zone | {"taxi_trips": trips}]}
    assert nf.answer_of("apollo", kind.read, hasura) == nf.answer_of("hasura", kind.read, hasura)


def test_apollo_answers_the_aggregate_under_its_parent_row() -> None:
    read = nf.KINDS["zone_aggregate"].read
    query = nf.spelled("apollo", nf.KINDS["zone_aggregate"], {"zone": 7}, True)["query"]
    assert "taxi_trips_aggregate { count sum { total_amount } }" in query
    total = {"count": 3, "sum": {"total_amount": "9.50"}}
    apollo = {"taxi_zones": [{"location_id": 7, "zone": "A", "taxi_trips_aggregate": total}]}
    figures = {"aggregate": {"count": 3, "sum": {"total_amount": 9.5}}}
    hasura = {"taxi_zones": [{"location_id": 7, "zone": "A", "taxi_trips_aggregate": figures}]}
    assert nf.answer_of("apollo", read, apollo) == nf.answer_of("hasura", read, hasura)
    assert ("apollo", "zone_aggregate") not in nf.NOT_EXPRESSIBLE


def test_apollo_spells_the_many_parents() -> None:
    values = {"first": 5, "last": 25}
    assert nf.spelled("apollo", nf.FORMS["parents_children"], values, True)["query"] == (
        "query { bench_parents(where: {rank: {gte: 5, lt: 25}}, order_by: {parent_id: asc}) "
        "{ parent_id rank name children(order_by: {child_id: asc}) { child_id amount label } } }"
    )


def test_the_rounds_name_apollo_as_the_comparison_labels_it() -> None:
    assert nr.NAMED["apollo"] == cc.LABEL["apollo"]


def test_apollo_s_answer_marks_each_row_by_its_key() -> None:
    assert nf.marker("apollo", nf.KINDS["zone_trips"]) == b'"trip_id"'


# --------------------------------------------------------------------------------------------
# The server: Prisma's batching, its relations and the wide tables
# --------------------------------------------------------------------------------------------


def test_relations_are_loaded_by_prisma_s_batching_while_its_join_is_a_preview() -> None:
    """Prisma 7.10.1 still gates relationLoadStrategy on the relationJoins preview feature, so the
    relations are loaded as its documentation gives for GraphQL resolvers: the fluent API on the
    parent's findUnique, which Prisma's dataloader batches into one query a level."""
    server = (APOLLO / "server.mjs").read_text()
    assert "relationLoadStrategy:" not in server
    assert "previewFeatures" not in (APOLLO / "schema.base.prisma").read_text()
    assert ".findUnique({ where: { [key]: parent[key] } })[field](" in server
    assert "groupBy(" in server  # the aggregates of many parents, one statement
    assert 'readFileSync(new URL("./schema.graphql", import.meta.url)' in server
    assert "schema.graphql" in (APOLLO / "Dockerfile").read_text()


def test_every_relation_the_forms_walk_is_one_of_prisma_s_named_relations() -> None:
    relate = (APOLLO / "relate.mjs").read_text()
    for one, many in (
        ("pickup_zone", "taxi_trips"),
        ("dropoff_zone", "dropoff_trips"),
        ("parent", "children"),
    ):
        assert f'many: "{many}"' in relate and f'one: "{one}"' in relate
    assert "wide: [" in relate
    assert '@relation("${r.one}"' in relate
    for name in ("pickups", "dropoffs", "pickup_zone", "dropoff_zone", "children"):
        field = nf.NAMES["apollo"][name]
        assert f"{field}" in (APOLLO / "schema.graphql").read_text()


def test_the_wide_tables_are_related_in_apollo_s_prisma_schema_when_they_are_loaded() -> None:
    args = _run_args("--parts", "wide", "lean")
    stack = nb.NestedStack.__new__(nb.NestedStack)
    stack.extra_env = {}
    nb.NestedStack.datasets(stack, args)
    assert stack.extra_env["apollo"] == {"BENCH_DATASETS": "tlc,wide"}
    lean = nb.NestedStack.__new__(nb.NestedStack)
    lean.extra_env = {}
    nb.NestedStack.datasets(lean, _run_args("--parts", "lean"))
    assert lean.extra_env == {}


def _run_args(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--product", action="append")
    parser.add_argument("--parts", nargs="+", default=["lean"])
    return parser.parse_args(["--product", "apollo", *argv])


# --------------------------------------------------------------------------------------------
# The parts
# --------------------------------------------------------------------------------------------


def test_a_run_compares_provisa_with_apollo_too() -> None:
    assert nb.competitors_of(_run_args()) == ("apollo",)
    every = _run_args("--product", "postgraphile", "--product", "hasura", "--parts", "lean", "wide")
    assert nb.competitors_of(every) == ("hasura", "postgraphile", "apollo")


def test_apollo_plays_the_restricted_role_with_the_same_row_and_column_rules() -> None:
    restricted = _run_args("--product", "hasura", "--parts", "restricted")
    assert nb.competitors_of(restricted) == ("hasura", "apollo")
    assert "apollo" in nb.ONLY_WITH["restricted"][0]
    with pytest.raises(SystemExit, match="PostGraphile's role reads no fare"):
        nb.competitors_of(_run_args("--product", "postgraphile", "--parts", "restricted"))
    assert cf.role_headers("apollo", True) == {"x-role": cf.RESTRICTED_ROLE}
    server = (APOLLO / "server.mjs").read_text()
    assert "payment_type: 1" in server and "fare_amount" in server


@pytest.mark.parametrize("part", ["flags", "carried", "paths"])
def test_a_part_of_the_comparison_with_hasura_alone_refuses_apollo(part: str) -> None:
    with pytest.raises(SystemExit, match="Hasura alone"):
        nb.competitors_of(_run_args("--parts", part))


# --------------------------------------------------------------------------------------------
# Every product's pool
# --------------------------------------------------------------------------------------------


def _stack(tmp_path: Path, workers: int = 4, source: dict[str, Any] | None = None) -> cs.Stack:
    stack = cs.Stack.__new__(cs.Stack)
    stack.workers = workers
    stack.provisa_source = source or {}
    stack.plan = cs.CpuPlan((0,), (1, 2), (3, 4, 5, 6), (7,))
    stack.out = tmp_path
    stack.urls = {"hasura": "http://127.0.0.1:1"}
    stack.confs = {}
    return stack


def test_provisa_s_pool_is_its_workers_times_each_worker_s(tmp_path: Path) -> None:
    from provisa.core.sync_pool import SOURCE_POOL_MAX

    assert _stack(tmp_path).pool_total() == 4 * SOURCE_POOL_MAX
    assert _stack(tmp_path, 8, {"pool_max": 5}).pool_total() == 40
    assert cs.pool_total(16, {"pool_min": 1, "pool_max": 4}) == 64


def test_hasura_s_max_connections_is_provisa_s_whole_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    applied: list[dict[str, Any]] = []
    monkeypatch.setattr(
        cc,
        "apply_hasura_metadata",
        lambda url, metadata_file: applied.append(json.loads(Path(metadata_file).read_text())),
    )
    stack = _stack(tmp_path, 4, {"pool_max": 6})
    stack._apply_hasura_metadata(cf.configuration("hasura", cf.LEAN))  # noqa: SLF001
    (metadata,) = applied
    info = metadata["sources"][0]["configuration"]["connection_info"]
    assert info["pool_settings"] == {"max_connections": 24}


def test_every_product_s_pool_is_in_its_cores_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = _stack(tmp_path, 4, {"pool_max": 10})
    ghc = cores.Profile("automatic", "GHC RTS -N, built in (-N)", "cpu")
    monkeypatch.setattr(stack, "hasura_cores", lambda image=None: (ghc, {}))
    assert stack.core_profile("provisa").setting == (
        "PROVISA_WORKERS=4: one uvicorn worker process a CPU; pool 10 each, 40 in all"
    )
    assert stack.core_profile("hasura").setting == (
        "GHC RTS -N, built in (-N); pool_settings.max_connections 40"
    )
    for node in cs.NODE_SERVERS:
        assert stack.core_profile(node).setting.endswith("pool 10 each, 40 in all")


def test_every_product_s_pool_is_in_the_setup(tmp_path: Path) -> None:
    stack = _stack(tmp_path, 4, {"pool_max": 10})
    assert stack.pools() == {
        "provisa": "4 workers, pool 10 each, 40 in all",
        "hasura": "pool_settings.max_connections 40",
        "postgraphile": "PM2 cluster mode: 4 instances, pool 10 each, 40 in all",
        "apollo": "PM2 cluster mode: 4 instances, pool 10 each, 40 in all",
        "constellation": "pool_max_conns 40 in its database URL",
    }


def test_constellation_s_pool_is_in_its_cores_line(tmp_path: Path) -> None:
    """REQ-2396 (amended 2026-12-16): every product's pool, Constellation's included, is set to
    the same total and stated."""
    stack = _stack(tmp_path, 4, {"pool_max": 10})
    profile = stack.core_profile("constellation")
    assert profile.mode == "automatic"
    assert profile.setting == "its runtime's own threads; no setting; pool_max_conns 40"


def test_constellation_s_database_url_holds_provisa_s_whole_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Constellation reads Hasura's metadata but not its pool_settings: its connector's pool is
    pgx's, sized by pool_max_conns in the database URL (a URL with pool_max_conns=0 fails with
    "pool_max_conns too small", nhost/constellation 0.8.2)."""
    import yaml

    stack = _stack(tmp_path, 4, {"pool_max": 10})
    names = ["postgresql", cs.RECEIVER, *cc.PRODUCTS]
    stack.ports = {n: 20000 + i for i, n in enumerate(names)}
    stack.postgresql_settings = ()
    stack.extra_env = {}
    stack._args = argparse.Namespace(mem_limit="8g")  # noqa: SLF001
    stack._compose_path = tmp_path / "compose.yml"  # noqa: SLF001
    monkeypatch.setattr(stack, "hasura_cores", lambda image=None: (None, {}))
    stack._write_compose()  # noqa: SLF001
    services = yaml.safe_load(stack._compose_path.read_text())["services"]  # noqa: SLF001
    url = services["constellation"]["environment"]["HASURA_GRAPHQL_DATABASE_URL"]
    assert url == "postgres://provisa:provisa@postgresql:5432/provisa_bench?pool_max_conns=40"
    assert "pool_max_conns" not in services["hasura"]["environment"]["HASURA_GRAPHQL_DATABASE_URL"]


def test_the_nested_smoke_plays_every_form_on_every_product_and_the_role_where_it_is_played(
    tmp_path: Path,
) -> None:
    """``timing.sh --stages nested-smoke``: one VM, the smoke of nested-index (every form up to 100
    rows with and without the child keys' indexes) against every product named, then the
    restricted role's table against those that play it."""
    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir()
    products = [a for p in ("provisa", *nf.COMPETITORS) for a in ("--product", p)]
    asked = ["--ref", "abc", "--stages", "nested-smoke", *products]
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    (home / "step.sh").write_text('step() { echo "$* |$PRODUCTS" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    steps = [s.split(" |") for s in (home / "steps").read_text().splitlines()]
    assert [s[0].split()[0] for s in steps] == [
        "setup",
        "smoke-index",
        "smoke-no-index",
        "smoke-restricted",
    ]
    every = [a for p in nf.COMPETITORS for a in ("--product", p)]
    assert steps[1][1].split() == steps[2][1].split() == every
    assert "--parts lean wide plans reader aggregate pools --largest 100" in steps[1][0]
    assert "--no-child-index" in steps[2][0]
    assert "--parts restricted --largest 100" in steps[3][0]
    assert steps[3][1].split() == ["--product", "hasura", "--product", "apollo"]


def _unquiet_stack(alone: str | None, quiet: list[bool]) -> tuple[nb.NestedStack, list[str]]:
    """A stack whose PostgreSQL goes quiet or not on each try, as ``quiet`` says in turn."""
    stack = nb.NestedStack.__new__(nb.NestedStack)
    stack.alone, stack.restarted = alone, []
    tries, restarted = iter(quiet), []

    def wait(timeout: float) -> None:
        if not next(tries):
            raise nb.Unquiet(f"PostgreSQL still works for a product after {timeout:.0f} s")

    stack._quiet = wait  # type: ignore[method-assign]  # noqa: SLF001
    stack.restart = restarted.append  # type: ignore[method-assign]
    return stack, restarted


def test_a_competitor_that_goes_on_for_requests_given_up_is_restarted_and_it_is_kept() -> None:
    stack, restarted = _unquiet_stack("apollo", [False, True])
    stack.quiet(5.0)
    assert restarted == ["apollo"]
    assert stack.restarted == [{"product": "apollo", "after_s": 5.0}]


def test_provisa_or_no_product_alone_that_goes_on_stops_the_run() -> None:
    for alone in ("provisa", None):
        stack, restarted = _unquiet_stack(alone, [False])
        with pytest.raises(nb.Unquiet):
            stack.quiet(5.0)
        assert restarted == [] and stack.restarted == []


def test_a_competitor_still_at_work_after_its_restart_stops_the_run() -> None:
    stack, restarted = _unquiet_stack("apollo", [False, False])
    with pytest.raises(nb.Unquiet):
        stack.quiet(5.0)
    assert restarted == ["apollo"]


def test_every_product_is_proven_on_cores_by_reads_of_primary_keys_alone() -> None:
    """The warm-up saturates the product, not PostgreSQL: trips by their key, each with its zone
    by its key, which no dropped child key index slows."""
    assert {c.kind for c in nb.CORES_CELLS} == {"trip_zone"}
    read = nf.KINDS["trip_zone"].read
    assert [w.column for w in read.where] == ["trip_id"] and read.order == ("trip_id",)
    (zone,) = read.under
    assert not zone.many and zone.name == "pickup_zone"
    assert max(c.size for c in nb.CORES_CELLS) <= 100


def test_a_session_setting_has_no_plan_and_is_left_out_of_a_request_s_plans() -> None:
    """PostGraphile sets jit_optimize_above_cost before some reads (smoke of 2026-12-16), which
    EXPLAIN refuses."""
    import statements

    assert statements.planless("set jit_optimize_above_cost = -1;")
    assert statements.planless("RESET ALL") and statements.planless("BEGIN")
    assert not statements.planless("select * from taxi_zones")
    assert not statements.planless("WITH settings AS (SELECT 1) SELECT * FROM bench_parents")
    row = {
        "sql": [
            "begin",
            "set jit_optimize_above_cost = -1;",
            "select * from bench_parents",
            "commit",
        ],
        "parameters": [[], [], [], []],
        "plans": ["Seq Scan on bench_parents (actual rows=1 loops=1)"],
    }
    ((sql, _, plan),) = nr.read_plans(row)
    assert sql == "select * from bench_parents" and plan.startswith("Seq Scan")
