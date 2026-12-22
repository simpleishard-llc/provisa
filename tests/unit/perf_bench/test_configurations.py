# Copyright (c) 2026 Kenneth Stott
# Canary: b3d46380-c101-4acc-b4c4-acaf9c029bb7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The configuration matrix of the competitor comparison (REQ-2403, amended 2026-12-11): lean and
observed, each feature alone, and the restricted role, as each candidate is started in them."""

# Requirements: REQ-2403

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from provisa.core.config_loader import _validate_landing_ttl, parse_config_dict

PERF = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf"
sys.path.insert(0, str(PERF / "bench"))

import competitor_check as cc  # noqa: E402
import competitor_stack as cs  # noqa: E402
import competitor_volume as cv  # noqa: E402
import configurations as cf  # noqa: E402
import mixed_workload as mw  # noqa: E402
import tlc  # noqa: E402

RECEIVER = "http://otlp:4318"
NODE = ("postgraphile", "apollo")


def _env(product: str, name: str) -> dict[str, str]:
    return cf.environment(cf.configuration(product, name), RECEIVER)


# --------------------------------------------------------------------------------------------
# The matrix
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("product", cc.PRODUCTS)
def test_the_matrix_is_lean_each_feature_alone_observed_lean_again_then_governance(
    product: str,
) -> None:
    runs = cf.matrix(product)
    names = [c.name for c in runs]
    alone = [f for f in cf.FEATURES if cf.na_reason(product, f) is None]
    assert names == ["lean", *alone, "observed", "lean_again", "governance"]
    by_name = {c.name: c for c in runs}
    assert by_name["lean"].features == by_name["lean_again"].features == frozenset()
    assert by_name["governance"].features == frozenset() and by_name["governance"].governed
    assert [c.name for c in runs if c.governed] == ["governance"]


def test_a_feature_is_on_alone_or_with_the_one_it_is_declared_on() -> None:
    for feature in cf.FEATURES:
        want = {feature} | ({"materialized_view"} if feature == "load_window" else set())
        assert cf.configuration("provisa", feature).features == want
    assert cf.base_of("load_window") == "materialized_view"
    assert {cf.base_of(f) for f in cf.FEATURES if f != "load_window"} == {"lean"}
    assert cf.base_of("observed") == "lean"


def test_observed_names_what_a_candidate_does_not_have_and_is_not_measured_with() -> None:
    hasura = cf.configuration("hasura", "observed")
    assert hasura.features == {"query_log"}
    assert "Community Edition" in hasura.missing["otel"]
    assert "otel" not in [c.name for c in cf.matrix("hasura")]
    constellation = cf.configuration("constellation", "observed")
    assert constellation.features == frozenset()
    assert set(constellation.missing) == {"query_log", "otel"}
    for product in ("provisa", *NODE):
        conf = cf.configuration(product, "observed")
        assert conf.features == {"query_log", "otel"} and not conf.missing


def test_the_model_features_are_provisas_alone() -> None:
    for feature in cf.MODEL_FEATURES:
        assert cf.na_reason("provisa", feature) is None
        for product in ("hasura", "constellation", *NODE):
            assert cf.na_reason(product, feature)


def test_an_unknown_product_feature_or_configuration_is_refused() -> None:
    with pytest.raises(ValueError, match="nhost"):
        cf.configuration("nhost", "lean")
    with pytest.raises(ValueError, match="fast"):
        cf.configuration("provisa", "fast")
    with pytest.raises(ValueError, match="fast"):
        cf.na_reason("provisa", "fast")


# --------------------------------------------------------------------------------------------
# The environment
# --------------------------------------------------------------------------------------------


def test_lean_provisa_has_the_audit_log_and_opentelemetry_explicitly_off() -> None:
    assert _env("provisa", "lean") == {
        "PROVISA_AUDIT_QUERY_LOG": "false",
        "OTEL_SDK_DISABLED": "true",
    }


def test_observed_provisa_has_both_on_and_exports_to_the_receiver() -> None:
    assert _env("provisa", "observed") == {
        "PROVISA_AUDIT_QUERY_LOG": "true",
        "OTEL_SDK_DISABLED": "false",
        "OTEL_EXPORTER_OTLP_ENDPOINT": RECEIVER,
        "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
    }


def test_hasuras_query_log_is_added_to_its_default_logs() -> None:
    key = "HASURA_GRAPHQL_ENABLED_LOG_TYPES"
    lean, observed = (_env("hasura", n)[key].split(",") for n in ("lean", "observed"))
    assert lean == ["startup", "http-log", "webhook-log", "websocket-log", "jwk-refresh-log"]
    assert observed == [*lean, "query-log"]


@pytest.mark.parametrize("product", NODE)
def test_the_node_servers_switches_are_set_either_way(product: str) -> None:
    lean = _env(product, "lean")
    assert lean == {"BENCH_QUERY_LOG": "off", "BENCH_OTEL": "off", "BENCH_GOVERNANCE": "off"}
    observed = _env(product, "observed")
    assert (observed["BENCH_QUERY_LOG"], observed["BENCH_OTEL"]) == ("on", "on")
    assert observed["OTEL_EXPORTER_OTLP_ENDPOINT"] == RECEIVER
    assert observed["OTEL_TRACES_EXPORTER"] == "otlp"
    assert _env(product, "governance")["BENCH_GOVERNANCE"] == "on"


@pytest.mark.parametrize("product", ("provisa", *NODE))
def test_each_observability_feature_alone_leaves_the_other_off(product: str) -> None:
    log, otel = _env(product, "query_log"), _env(product, "otel")
    if product == "provisa":
        assert (log["PROVISA_AUDIT_QUERY_LOG"], log["OTEL_SDK_DISABLED"]) == ("true", "true")
        assert (otel["PROVISA_AUDIT_QUERY_LOG"], otel["OTEL_SDK_DISABLED"]) == ("false", "false")
    else:
        assert (log["BENCH_QUERY_LOG"], log["BENCH_OTEL"]) == ("on", "off")
        assert (otel["BENCH_QUERY_LOG"], otel["BENCH_OTEL"]) == ("off", "on")


def test_opentelemetry_on_without_a_receiver_is_refused() -> None:
    for product in ("provisa", *NODE):
        with pytest.raises(ValueError, match="receiver"):
            cf.environment(cf.configuration(product, "otel"))


def test_the_compose_services_carry_their_configurations_environment() -> None:
    names = [p for p in cc.PRODUCTS if p != "provisa"]
    services = {"services": {p: {"environment": {"KEPT": "1"}} for p in names}}
    confs = [cf.configuration(p, "observed") for p in cc.PRODUCTS]
    got = cs.configured_services(services, confs)["services"]
    for product in names:
        assert got[product]["environment"] == {"KEPT": "1"} | _env(product, "observed")
    assert services["services"]["hasura"]["environment"] == {"KEPT": "1"}
    more = cs.configured_services(services, confs, {"hasura": {"POOL": "8"}})["services"]
    assert more["hasura"]["environment"] == got["hasura"]["environment"] | {"POOL": "8"}
    assert more["apollo"] == got["apollo"]


def test_the_receiver_runs_on_the_services_cores_not_a_candidates() -> None:
    plan = cs.CpuPlan((0, 8), (1, 9), (2, 10), (3, 11), (4, 12))
    service = cs.receiver_service(5000, plan)
    assert service["cpuset"] == "4,12"
    assert service["ports"] == ["127.0.0.1:5000:4318"]


# --------------------------------------------------------------------------------------------
# The restricted role
# --------------------------------------------------------------------------------------------


def test_each_candidate_names_the_role_in_its_own_header() -> None:
    assert cf.role_headers("provisa", True) == {"X-Provisa-Role": "card_analyst"}
    assert cf.role_headers("provisa", False) == {"X-Provisa-Role": cc.PROVISA_ROLE}
    assert cf.role_headers("hasura", True) == {"x-hasura-role": "card_analyst"}
    assert cf.role_headers("constellation", True) == {
        "x-hasura-admin-secret": cc.CONSTELLATION_SECRET,
        "x-hasura-role": "card_analyst",
    }
    assert cf.role_headers("constellation", False) == cc.headers_for("constellation")
    for product in NODE:
        assert cf.role_headers(product, True) == {"x-role": "card_analyst"}
    for product in ("hasura", *NODE):
        assert cf.role_headers(product, False) == {}


def test_the_node_servers_and_the_matrix_name_the_same_role() -> None:
    for product in NODE:
        text = (PERF / "bench" / "competitors" / product / "switches.mjs").read_text()
        assert f'RESTRICTED_ROLE = "{cf.RESTRICTED_ROLE}"' in text


def test_the_masked_column_is_selected_only_where_it_is_read_as_null() -> None:
    assert "fare_amount" in cf.governed_columns("provisa")
    assert "fare_amount" in cf.governed_columns("apollo")
    for product in ("hasura", "postgraphile", "constellation"):
        columns = cf.governed_columns(product)
        assert set(cv.TRIP_FORM_COLUMNS) - set(columns) == {"fare_amount"}
        for form in mw.mix_forms(7, (1,), columns).values():
            assert "fare" not in form.spellings[product].query


def test_the_database_policy_grants_every_column_but_the_masked_one() -> None:
    sql = cf.restricted_sql()
    grant = next(line for line in sql.splitlines() if "(trip_id" in line)
    names = {c.strip() for c in grant[grant.index("(") + 1 : grant.index(")")].split(",")}
    assert names == {c.name for c in tlc.TRIP_COLUMNS} - {"fare_amount"}
    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "TO card_analyst USING (payment_type = 1)" in sql


def _hasura() -> dict[str, Any]:
    path = PERF / "bench" / "competitors" / "hasura" / "metadata_tlc.json"
    return json.loads(path.read_text())


def test_hasuras_metadata_gains_the_select_permissions_only_when_governed() -> None:
    stock = _hasura()
    assert cf.hasura_metadata(stock, governed=False) == stock
    governed = cf.hasura_metadata(stock, governed=True)
    tables = {t["table"]["name"]: t for t in governed["sources"][0]["tables"]}
    trips = tables["taxi_trips"]["select_permissions"]
    assert [p["role"] for p in trips] == ["card_analyst"]
    assert trips[0]["permission"]["filter"] == {"payment_type": {"_eq": 1}}
    assert "fare_amount" not in trips[0]["permission"]["columns"]
    zones = tables["taxi_zones"]["select_permissions"][0]["permission"]
    assert zones["filter"] == {} and "zone" in zones["columns"]
    assert stock == _hasura()


def test_constellations_metadata_is_the_sources_of_hasuras() -> None:
    for governed in (False, True):
        metadata = cf.hasura_metadata(_hasura(), governed)
        assert yaml.safe_load(cf.constellation_databases(metadata)) == metadata["sources"]


# --------------------------------------------------------------------------------------------
# Provisa's config
# --------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def perf_config() -> dict[str, Any]:
    return yaml.safe_load((PERF / "config.yaml").read_text())


def _config(perf_config: dict[str, Any], name: str) -> dict[str, Any]:
    return cf.provisa_config(perf_config, cf.configuration("provisa", name))


@pytest.mark.parametrize("conf", cf.matrix("provisa"), ids=lambda c: c.name)
def test_every_configuration_is_a_valid_provisa_config(
    conf: cf.Configuration, perf_config: dict[str, Any]
) -> None:
    config = cf.provisa_config(perf_config, conf)
    parsed = parse_config_dict(config)
    _validate_landing_ttl(parsed)  # a server applies this at its start: refused, it does not start
    tlc_tables = [t for t in config["tables"] if t["table"] in ("taxi_zones", "taxi_trips")]
    assert [t["replicate"] for t in tlc_tables] == [-1, -1]
    assert len(parsed.tables) == len(config["tables"])


def test_observability_and_lean_change_nothing_in_the_model(perf_config: dict[str, Any]) -> None:
    lean = _config(perf_config, "lean")
    for name in ("query_log", "otel", "observed", "lean_again"):
        assert _config(perf_config, name) == lean
    assert {t["table"] for t in lean["tables"]} == {"taxi_zones", "taxi_trips"}
    assert len(lean["sources"]) == 1
    assert not lean.get("rls_rules")


def test_each_model_feature_is_declared_alone(perf_config: dict[str, Any]) -> None:
    def extra(name: str) -> dict[str, dict[str, Any]]:
        tables = _config(perf_config, name)["tables"]
        return {t["table"]: t for t in tables if t["table"] not in ("taxi_zones", "taxi_trips")}

    second = extra("second_source")
    assert second["labels"]["source_id"] == cf.SECOND_SOURCE
    assert second["labels"]["replicate"] == -1
    assert len(_config(perf_config, "second_source")["sources"]) == 2
    replica = extra("replica")
    assert replica["labels"]["source_id"] == cc.PROVISA_SOURCE
    assert replica["labels"]["replicate"] == 0
    view = extra("materialized_view")
    assert view["label_counts"]["materialize"] is True
    assert "off_peak_window" not in view["label_counts"]
    windowed = extra("load_window")
    assert windowed["label_counts"] == view["label_counts"] | {"off_peak_window": "00:00-23:59"}


def test_the_governed_config_filters_and_masks_for_the_restricted_role_only(
    perf_config: dict[str, Any],
) -> None:
    config = _config(perf_config, "governance")
    trips = next(t for t in config["tables"] if t["table"] == "taxi_trips")
    masked = {c["name"]: c["masks"] for c in trips["columns"] if "masks" in c}
    assert masked == {
        "fare_amount": [
            {"to": ["card_analyst"], "mask": {"type": "constant", "value": None}},
            {"mask": None},
        ]
    }
    assert all("card_analyst" in c["visible_to"] for c in trips["columns"])
    (role,) = [r for r in config["roles"] if r["id"] == "card_analyst"]
    assert "full_results" in role["capabilities"]  # or its answers stop at the default 100 rows
    rule = config["rls_rules"]
    assert [(r["table_id"], r["role_id"], r["filter"]) for r in rule] == [
        ("taxi_trips", "card_analyst", "payment_type = 1")
    ]
    role = next(r for r in config["roles"] if r["id"] == "card_analyst")
    assert role["domain_access"] == [trips["domain_id"]]


# --------------------------------------------------------------------------------------------
# The right answers
# --------------------------------------------------------------------------------------------


@pytest.fixture
def trips_db() -> sqlite3.Connection:
    """Two zones; trips 1 to 8 alternate between the zones and, in pairs, card and cash."""
    conn = sqlite3.connect(":memory:")
    for table, columns in (("taxi_zones", tlc.ZONE_COLUMNS), ("taxi_trips", tlc.TRIP_COLUMNS)):
        conn.execute(f"CREATE TABLE {table} ({', '.join(c.name for c in columns)})")
    conn.executemany("INSERT INTO taxi_zones VALUES (?, 'b', ?, 's')", [(1, "one"), (2, "two")])
    conn.executemany(
        "INSERT INTO taxi_trips (trip_id, pickup_zone_id, payment_type, fare_amount) "
        "VALUES (?, ?, ?, ?)",
        [(i, 1 + i % 2, 1 + (i // 3) % 2, i * 10) for i in range(1, 9)],
    )
    return conn


COLUMNS = ("trip_id", "payment_type", "fare_amount")


def _truth(conn: sqlite3.Connection, shape: str, rows: int, **kw: Any) -> list[tuple]:
    return conn.execute(cf.truth_sql(shape, rows, 1, COLUMNS, **kw)).fetchall()


def test_the_flat_and_filter_truth_are_the_first_rows_by_key(trips_db: sqlite3.Connection) -> None:
    assert _truth(trips_db, "flat", 3) == [(1, 1, 10), (2, 1, 20), (3, 2, 30)]
    assert [r[0] for r in _truth(trips_db, "filter", 2)] == [2, 4]


def test_the_restricted_truth_filters_first_and_reads_the_masked_column_as_null(
    trips_db: sqlite3.Connection,
) -> None:
    got = _truth(trips_db, "flat", 3, restricted=True, null_columns=("fare_amount",))
    assert got == [(1, 1, None), (2, 1, None), (6, 1, None)]
    assert [r[0] for r in _truth(trips_db, "filter", 3, restricted=True)] == [2, 6, 8]


def test_the_join_truth_carries_its_zone(trips_db: sqlite3.Connection) -> None:
    got = _truth(trips_db, "join", 2, restricted=True)
    zone = len(cv.ZONE_FORM_COLUMNS)
    assert [r[zone:] for r in got] == [(2, 1, 20), (6, 1, 60)]
    assert all("one" in r[:zone] for r in got)


def test_a_shape_the_mix_does_not_play_has_no_truth() -> None:
    with pytest.raises(ValueError, match="aggregate"):
        cf.truth_sql("aggregate", 1, 1, COLUMNS)
