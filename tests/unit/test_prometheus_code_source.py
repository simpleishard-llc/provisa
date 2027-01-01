# Copyright (c) 2026 Kenneth Stott
# Canary: 3a9d4e7f-61c2-4b85-8f0e-2c5b7d1a9e64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Prometheus source as a built-in code source (REQ-2491): its tables from the server's series
and metadata and its mapping's entries, its token held as a declared secret, and each read's
query_range call compiled from its read context (label matchers in the PromQL, the range narrowed
on the Python client's grid)."""

# Requirements: REQ-2491, REQ-2267, REQ-1689

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from provisa.codesource.bundle import BundleRefused
from provisa.codesource.languages import BUILTIN_TYPES
from provisa.prometheus import code_source as pc
from provisa.prometheus import fetch as pf

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 27, 12, 0, 0, 500000, tzinfo=UTC).timestamp()
TABLES = {
    "up": {"metric": "up", "value_column": "value", "range": "1h", "labels": ["instance", "job"]},
    "rate": {
        "metric": "sum(rate(x[5m]))",
        "value_column": "v",
        "range": "15m",
        "labels": ["job"],
    },
}
CONFIG = {"server": "http://p:9090", "token": None, "tables": TABLES}


def _read(table: str, *filters: dict) -> dict:
    context = {"filters": list(filters), "order_by": [], "limit": None, "columns": []}
    return pc.compiled_read(CONFIG, table, context, NOW)


def test_prometheus_is_a_built_in_code_source():
    assert BUILTIN_TYPES["prometheus"] == "provisa.prometheus.code_source"


def test_an_unfiltered_read_is_the_python_clients_call():
    start, end, step = pf.range_window("1h", NOW)
    assert _read("up") == {
        "query": "up",
        "start": str(start),
        "end": str(end),
        "step": str(step),
    }


@pytest.mark.parametrize(
    ("given", "matcher"),
    [
        ({"op": "eq", "value": "a"}, 'job="a"'),
        ({"op": "ne", "value": 'q"\\'}, 'job!="q\\"\\\\"'),
        ({"op": "in", "value": ["a.b", "c+"]}, 'job=~"a\\\\.b|c\\\\+"'),
        ({"op": "like", "value": "ap_%"}, 'job=~"ap(?s:.)(?s:.)*"'),
        ({"op": "like", "value": "100\\%"}, 'job=~"100%"'),
    ],
)
def test_a_label_filter_is_a_matcher_of_the_promql(given, matcher):
    assert _read("up", {"column": "job", **given})["query"] == f"up{{{matcher}}}"


@pytest.mark.parametrize(
    "given",
    [
        {"column": "job", "op": "gt", "value": "a"},  # no PromQL form
        {"column": "value", "op": "gt", "value": 1.5},  # a bound on the value: the engine's
        {"column": "job", "op": "eq", "value": 7},  # not text
    ],
)
def test_a_filter_promql_has_no_matcher_for_is_left_to_the_engine(given):
    assert _read("up", given)["query"] == "up"


def test_a_metric_that_is_an_expression_is_sent_as_it_is():
    assert _read("rate", {"column": "job", "op": "eq", "value": "a"})["query"] == (
        "sum(rate(x[5m]))"
    )


def _at(seconds: float) -> dict:
    return {"$date": datetime.fromtimestamp(NOW + seconds, tz=UTC).isoformat()}


def test_a_timestamp_bound_narrows_the_range_to_points_of_its_grid():
    start, _end, step = pf.range_window("1h", NOW)
    assert step == 15
    call = _read(
        "up",
        {"column": "timestamp", "op": "gte", "value": _at(-1800 - 7)},
        {"column": "timestamp", "op": "lt", "value": _at(-600 + 1)},
    )
    first = round(start * 1000)
    begins, ends = round(float(call["start"]) * 1000), round(float(call["end"]) * 1000)
    assert (begins - first) % 15000 == 0 and (ends - first) % 15000 == 0
    assert begins >= round((NOW - 1807) * 1000) > begins - 15000
    assert ends <= round((NOW - 599) * 1000) < ends + 15000
    assert call["step"] == "15"


def test_bounds_outside_the_range_leave_no_call():
    assert _read("up", {"column": "timestamp", "op": "gt", "value": _at(60)}) == {"query": None}
    assert _read("up", {"column": "timestamp", "op": "lt", "value": _at(-7200)}) == {"query": None}


def test_a_read_without_its_context_is_refused_by_name():
    with pytest.raises(pc.ReadRefused, match="read with its read context"):
        pc.compiled_read(CONFIG, "up", None, NOW)


def test_the_tables_are_the_metrics_typed_as_the_python_client_types_them():
    series = [
        {"__name__": "up", "job": "a", "instance": "x"},
        {"__name__": "up", "job": "b", "zone": "z"},
        {"__name__": "req_seconds", "le": "0.5", "job": "a"},
    ]
    metadata = {"up": [{"type": "gauge"}], "req_seconds": [{"type": "histogram"}]}
    mapping = {
        "tables": [
            {
                "name": "mine",
                "metric": "up",
                "value_column": "v",
                "default_range": "5m",
                "labels_as_columns": ["job"],
            },
            {"name": "up_too", "metric": "up"},
        ]
    }
    tables = pc.tables_of(series, metadata, mapping)
    assert tables["up"] == {
        "metric": "up",
        "value_column": "value",
        "range": "1h",
        "labels": ["instance", "job", "zone"],
    }
    assert tables["req_seconds"]["labels"] == ["job", "le"]
    assert tables["mine"] == {"metric": "up", "value_column": "v", "range": "5m", "labels": ["job"]}
    assert tables["up_too"]["labels"] == ["instance", "job", "zone"]


def test_a_literal_token_is_refused_and_a_reference_is_held_as_the_declared_secret(tmp_path):
    with pytest.raises(BundleRefused, match="reference"):
        pc.declared_secrets(pc.server("http://p:9090/", "plain"))
    found = pc.server("http://p:9090/", "${secret:prom}")
    assert found.url == "http://p:9090"
    assert pc.declared_secrets(found) == {"credential": "${secret:prom}"}
    pc.write_code(tmp_path, pc.configuration(found, TABLES))
    written = json.loads((tmp_path / pc.CONFIG_FILE).read_text())
    assert written["token"] == {"$secret": "credential"}
    assert pc.operations(pc.load_config(tmp_path))["token"] == {"$secret": "credential"}


def test_the_declarations_are_a_manifest_of_each_table(tmp_path):
    pc.write_code(tmp_path, CONFIG)
    manifest = pc.PrometheusCode.load(tmp_path).manifest()
    assert {e.name for e in manifest.exports} == {"up", "rate"}


def test_the_read_context_carries_its_compiled_call(tmp_path):
    pc.write_code(tmp_path, CONFIG)
    code = pc.PrometheusCode.load(tmp_path)
    context = {"filters": [], "order_by": [], "limit": None, "columns": ["value"]}
    given = code.read_context("up", context)
    assert given["columns"] == ["value"] and given["range_read"]["query"] == "up"
    assert float(given["range_read"]["end"]) == pytest.approx(
        datetime.now(UTC).timestamp(), abs=timedelta(minutes=1).total_seconds()
    )


def test_a_matcher_too_long_for_a_url_is_left_to_the_engine():
    many = [f"job-{n:05d}" for n in range(2000)]
    call = _read(
        "up",
        {"column": "instance", "op": "eq", "value": "a"},
        {"column": "job", "op": "in", "value": many},
    )
    assert call["query"] == 'up{instance="a"}'
