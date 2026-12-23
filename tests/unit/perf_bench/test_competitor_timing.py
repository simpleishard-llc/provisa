# Copyright (c) 2026 Kenneth Stott
# Canary: 83768d1b-05fe-433a-8a77-6bedf8acb1e6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The timed competitor run (REQ-2396, claim 1), without a stack: the core split between
PostgreSQL, the product under test and the load generator, the fixed-concurrency throughput step
against a local HTTP server, the cold and warm figures, the same-rows gate before any timing, and
the report tables."""

# Requirements: REQ-2396, REQ-2403

from __future__ import annotations

import json
import sys
import threading
from collections import Counter
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402
import competitor_stack as cs  # noqa: E402
import competitor_timing as ct  # noqa: E402
import competitor_volume as cv  # noqa: E402

# An n2-standard-16's topology: 8 physical cores, vCPU i and i + 8 are hyperthread siblings.
N2_16_SIBLINGS = [f"{i % 8},{i % 8 + 8}" for i in range(16)]


# --------------------------------------------------------------------------------------------
# The core split
# --------------------------------------------------------------------------------------------


def test_physical_cores_group_hyperthread_siblings_once_each() -> None:
    cores = cs.physical_cores(N2_16_SIBLINGS)
    assert cores == [(i, i + 8) for i in range(8)]


def test_physical_cores_read_ranges_as_the_kernel_writes_them() -> None:
    assert cs.physical_cores(["0-1", "0-1", "2-3", "2-3"]) == [(0, 1), (2, 3)]


def test_the_split_gives_each_part_whole_cores_and_shares_none() -> None:
    plan = cs.cpu_plan(cs.physical_cores(N2_16_SIBLINGS), postgresql=2, product=2, harness=3)
    assert plan.system == (0, 8)
    assert plan.postgresql == (1, 2, 9, 10)
    assert plan.product == (3, 4, 11, 12)
    assert plan.harness == (5, 6, 7, 13, 14, 15)
    parts = [plan.system, plan.postgresql, plan.product, plan.harness]
    every = [cpu for part in parts for cpu in part]
    assert len(every) == len(set(every)) == 16


def test_a_split_wanting_more_cores_than_the_host_has_is_refused() -> None:
    with pytest.raises(ValueError, match="needs 9 physical cores"):
        cs.cpu_plan(cs.physical_cores(N2_16_SIBLINGS), postgresql=3, product=2, harness=3)


def test_the_services_cores_sit_between_the_product_and_the_load_generator() -> None:
    """Maintainer 2026-12-22: Redis and the OTLP receiver on whole cores of their own, outside
    every product's cgroup, and the load generator widened on a larger host."""
    n2_32 = [f"{i % 16},{i % 16 + 16}" for i in range(32)]
    plan = cs.cpu_plan(cs.physical_cores(n2_32), postgresql=2, product=2, harness=10, services=1)
    assert plan.system == (0, 16)
    assert plan.postgresql == (1, 2, 17, 18)
    assert plan.product == (3, 4, 19, 20)
    assert plan.services == (5, 21)
    assert len(plan.harness) == 20
    parts = [plan.system, plan.postgresql, plan.product, plan.services, plan.harness]
    every = [cpu for part in parts for cpu in part]
    assert len(every) == len(set(every)) == 32


def test_without_services_cores_redis_and_the_receiver_share_the_systems_core() -> None:
    plan = cs.cpu_plan(cs.physical_cores(N2_16_SIBLINGS), postgresql=2, product=2, harness=3)
    assert plan.services == plan.system == (0, 8)


def test_a_services_core_counts_against_the_host() -> None:
    with pytest.raises(ValueError, match="needs 9 physical cores"):
        cs.cpu_plan(
            cs.physical_cores(N2_16_SIBLINGS), postgresql=2, product=2, harness=3, services=1
        )


def test_redis_runs_in_its_own_container_on_the_services_cores_with_a_memory_limit() -> None:
    plan = cs.CpuPlan((0, 8), (1, 9), (2, 10), (3, 11), (4, 12))
    service = cs.redis_service(5001, plan, "2g")
    assert service["image"] == cs.REDIS_IMAGE
    assert service["cpuset"] == "4,12"
    assert service["mem_limit"] == "2g"
    assert service["ports"] == ["127.0.0.1:5001:6379"]
    # a cache, not a store: nothing written to disk
    assert service["command"] == ["redis-server", "--save", "", "--appendonly", "no"]


def test_provisa_uses_the_external_redis_not_the_embedded_one() -> None:
    assert cs.redis_env(5001) == {
        "PROVISA_REDIS_EMBEDDED": "0",
        "REDIS_URL": "redis://127.0.0.1:5001/0",
    }


def test_each_step_meters_redis_and_the_receiver_beside_postgresql() -> None:
    class _Meters:
        def cpu_seconds(self, product: str) -> float:
            return {"provisa": 1.0}[product]

        def postgresql_cpu_seconds(self) -> float:
            return 2.0

        def service_cpu_seconds(self, name: str) -> float:
            return {cs.REDIS: 3.0, cs.RECEIVER: 4.0}[name]

    got = {k: read() for k, read in ct.cpu_meters(_Meters(), "provisa").items()}  # type: ignore[arg-type]
    assert got == {"provisa": 1.0, "postgresql": 2.0, "redis": 3.0, "otlp": 4.0}


def test_a_cpuset_is_written_as_docker_and_cgroup_v2_read_it() -> None:
    assert cs.cpuset_text((3, 4, 11, 12)) == "3,4,11,12"


# --------------------------------------------------------------------------------------------
# One answer's failure
# --------------------------------------------------------------------------------------------


def test_an_answer_is_a_failure_on_a_status_or_graphql_errors_or_a_changed_size() -> None:
    ok = b'{"data":{"x":[1]}}'
    assert ct.answer_failure(200, ok, len(ok)) is None
    assert ct.answer_failure(500, b"boom", len(ok)) == "HTTP 500"
    errs = b'{"errors":[{"message":"no"}],"data":null}'
    assert ct.answer_failure(200, errs, len(ok)).startswith("GraphQL errors")
    trailing = b'{"data":{"x":[1]},"errors":[{"message":"late"}]}'
    assert ct.answer_failure(200, trailing, len(ok)).startswith("GraphQL errors")
    assert ct.answer_failure(200, b'{"data":{"x":[1,2]}}', len(ok)) == (
        f"answer of 20 bytes before its extensions, the gate's was {len(ok)}"
    )


# --------------------------------------------------------------------------------------------
# The throughput step, against a local server
# --------------------------------------------------------------------------------------------

ANSWER = b'{"data":{"pb__taxiTrips":[{"tripId":1}]}}'
ERRORS = b'{"errors":[{"message":"refused"}],"data":null}'


class _Handler(BaseHTTPRequestHandler):
    body = ANSWER

    def do_POST(self) -> None:  # noqa: N802 - the http.server hook name
        length = int(self.headers["Content-Length"])
        self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *args: Any) -> None:
        return


@pytest.fixture
def server() -> Iterator[ThreadingHTTPServer]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    _Handler.body = ANSWER


def _url(httpd: ThreadingHTTPServer) -> str:
    return f"http://127.0.0.1:{httpd.server_address[1]}/graphql"


def test_a_throughput_step_counts_requests_answered_in_its_window(server) -> None:
    step = ct.throughput_step(
        _url(server),
        {"query": "{ x }"},
        {},
        len(ANSWER),
        concurrency=3,
        cpus=4,
        warmup_s=0.2,
        window_s=0.6,
        cpu={},
    )
    assert step["concurrency"] == 3
    assert step["processes"] == 3
    assert step["requests"] > 0
    assert step["errors"] == 0
    assert step["rps"] == pytest.approx(step["requests"] / 0.6)
    assert step["p50_ms"] <= step["p95_ms"] <= step["p99_ms"]
    assert 0.0 <= step["harness_cpu_share"]
    assert isinstance(step["client_limited"], bool)


def test_a_throughput_step_counts_graphql_errors_as_errors_not_requests(server) -> None:
    _Handler.body = ERRORS
    step = ct.throughput_step(
        _url(server),
        {"query": "{ x }"},
        {},
        len(ERRORS),
        concurrency=2,
        cpus=4,
        warmup_s=0.1,
        window_s=0.4,
        cpu={},
    )
    assert step["requests"] == 0
    assert step["errors"] > 0
    assert step["error_samples"][0].startswith("GraphQL errors")
    assert step["p50_ms"] is None


# --------------------------------------------------------------------------------------------
# Startup, first compile after startup and the first-compile stream, against a local server
# --------------------------------------------------------------------------------------------


def _trip_form(shape: str) -> cc.Form:
    """A form whose Provisa answer is ANSWER: the first trip's trip_id."""
    return cv.flat_form(1, ("trip_id",), shape=shape)


def _want(*forms: cc.Form) -> dict[str, dict[str, Counter]]:
    return {f.id: {p: Counter({(1,): 1}) for p in cc.PRODUCTS} for f in forms}


class _Restarts:
    def __init__(self) -> None:
        self.count = 0

    def __call__(self) -> None:
        self.count += 1


def _provisa(httpd: ThreadingHTTPServer, restart: _Restarts) -> ct.Product:
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    return ct.Product(
        "provisa", cc.Endpoints(*[base] * len(cc.PRODUCTS)), restart, {"provisa": lambda: 0.0}
    )


def test_an_answer_counts_only_with_the_gates_rows() -> None:
    form = _trip_form("x")
    want = Counter({(1,): 1})
    assert ct.rows_failure(form, "provisa", 200, ANSWER, want) is None
    assert ct.rows_failure(form, "provisa", 500, b"boom", want) == "HTTP 500"
    assert ct.rows_failure(form, "provisa", 200, ERRORS, want).startswith("GraphQL errors")
    assert ct.rows_failure(form, "provisa", 200, ANSWER, Counter({(2,): 1})) == (
        "trips_1.x: 1 rows other than the gate's 1"
    )


def test_after_a_restart_the_startup_shape_then_the_form_are_timed_apart(server) -> None:
    restart = _Restarts()
    startup, form = _trip_form("startup"), cv.flat_form(1)
    startup_ms, compile_ms = ct.after_restart(
        _provisa(server, restart), startup, form, _want(startup), len(ANSWER)
    )
    assert restart.count == 1
    assert startup_ms > 0
    assert compile_ms > 0


def test_a_startup_answer_with_other_rows_stops_the_run(server) -> None:
    startup = _trip_form("startup")
    want = {startup.id: {p: Counter({(9,): 1}) for p in cc.PRODUCTS}}
    with pytest.raises(RuntimeError, match="rows other than the gate's"):
        ct.after_restart(_provisa(server, _Restarts()), startup, startup, want, len(ANSWER))


def test_the_stream_restarts_once_and_times_every_shape(server) -> None:
    restart = _Restarts()
    startup = _trip_form("startup")
    shapes = [_trip_form(f"s{i}") for i in range(5)]
    got = ct.first_compile_stream(
        _provisa(server, restart), startup, shapes, _want(startup, *shapes)
    )
    assert restart.count == 1
    assert got["n"] == 5
    assert got["rows"] == 1
    assert got["startup_ms"] > 0
    assert got["p50_ms"] <= got["p95_ms"] <= got["p99_ms"] <= got["max_ms"]
    assert got["rps"] > 0


def test_a_stream_answer_with_errors_stops_the_run(server) -> None:
    startup = _trip_form("startup")
    shapes = [_trip_form("s0")]
    product = _provisa(server, _Restarts())
    product.restart = lambda: setattr(_Handler, "body", ERRORS)
    with pytest.raises(RuntimeError, match="GraphQL errors"):
        ct.first_compile_stream(product, startup, shapes, _want(startup, *shapes))


def test_stream_figures_are_percentiles_and_shapes_over_wall_time() -> None:
    got = ct.stream_summary([4.0, 5.0, 6.0, 5.0], 0.04, 30.0, 10)
    assert got == {
        "status": "measured",
        "n": 4,
        "rows": 10,
        "startup_ms": 30.0,
        "p50_ms": 5.0,
        "p95_ms": 6.0,
        "p99_ms": 6.0,
        "max_ms": 6.0,
        "rps": 100.0,
    }


def test_the_processes_never_exceed_the_harness_cpus_or_the_concurrency() -> None:
    assert ct.processes_for(1, 6) == 1
    assert ct.processes_for(4, 6) == 4
    assert ct.processes_for(64, 6) == 6


def test_a_step_is_client_limited_when_the_load_generator_nearly_fills_its_cpus() -> None:
    assert ct.client_limited(cpu_s=5.6, window_s=1.0, processes=6) is True
    assert ct.client_limited(cpu_s=2.0, window_s=1.0, processes=6) is False


# --------------------------------------------------------------------------------------------
# Cold and warm
# --------------------------------------------------------------------------------------------


def test_cold_samples_report_their_count_beside_the_percentiles() -> None:
    cold = ct.cold_summary([120.0, 80.0, 100.0])
    assert cold == {
        "status": "measured",
        "n": 3,
        "samples_ms": [80.0, 100.0, 120.0],
        "p50_ms": 100.0,
        "p95_ms": 120.0,
        "p99_ms": 120.0,
        "max_ms": 120.0,
    }


def test_a_cached_figure_is_na_for_every_product_without_a_response_cache() -> None:
    assert ct.has_cache("provisa", "cached")
    assert ct.has_cache("provisa", "uncached")
    for product in ("hasura", "postgraphile", "constellation", "apollo"):
        assert ct.has_cache(product, "uncached")
        assert not ct.has_cache(product, "cached")
        assert ct.na_row(product, "cached") == {
            "status": "NA",
            "reason": f"{product} has no response cache",
        }


def test_the_cached_request_carries_provisas_opt_in() -> None:
    form = cv.flat_form(10)
    body = ct.request_body(form, "provisa", "cached")
    assert body["query"].startswith("query($n: Int!) @cached")
    assert body["variables"] == {"n": 10}
    assert "@cached" not in ct.request_body(form, "hasura", "uncached")["query"]


# --------------------------------------------------------------------------------------------
# The same-rows gate comes first
# --------------------------------------------------------------------------------------------


def _outcome(form: str, equal: bool) -> cc.Outcome:
    rows = Counter({(1,): 1})
    other = rows if equal else Counter({(2,): 1})
    return cc.Outcome(form, {p: (rows if p == "provisa" else other) for p in cc.PRODUCTS})


def test_nothing_is_timed_when_any_form_returns_different_rows() -> None:
    forms = [cv.flat_form(1)]
    with pytest.raises(RuntimeError, match="not timing: trips_1: DIFFERENT"):
        ct.gate(forms, lambda fs: [_outcome(f.id, equal=False) for f in fs])


def test_the_gate_passes_forms_whose_rows_agree_everywhere() -> None:
    forms = [cv.flat_form(1)]
    ct.gate(forms, lambda fs: [_outcome(f.id, equal=True) for f in fs])


def test_the_forms_timed_are_the_volume_ladder_on_the_busiest_zone() -> None:
    forms = ct.forms_under_test(132)
    assert [f.id for f in forms] == [f.id for f in cv.volume_forms(132)]


# --------------------------------------------------------------------------------------------
# The report tables
# --------------------------------------------------------------------------------------------


def _measured(p50: float) -> dict[str, Any]:
    return {"status": "measured", "n": 10, "p50_ms": p50, "p95_ms": p50 * 2, "p99_ms": p50 * 3}


CORES = {
    "provisa": {
        "product": "provisa",
        "cpuset": "2,3,18,19",
        "cpus": 4,
        "mode": "configured",
        "setting": "PROVISA_WORKERS=4: one uvicorn worker process a CPU",
        "unit": "process",
        "busy": 4,
        "idle": [],
        "outside": {},
        "units": [],
        "window_s": 5.0,
    },
    "hasura": {
        "product": "hasura",
        "cpuset": "2,3,18,19",
        "cpus": 4,
        "mode": "automatic",
        "setting": "GHC RTS -N, built in (-N -I2)",
        "unit": "cpu",
        "busy": 4,
        "idle": [],
        "outside": {},
        "units": [],
        "window_s": 5.0,
    },
}
CORES_LINES = (
    "- Cores, Provisa: CPUs 2,3,18,19 (4); configured: PROVISA_WORKERS=4: one uvicorn worker "
    "process a CPU; 4 busy processes in the warm-up",
    "- Cores, Hasura v2 Community Edition: CPUs 2,3,18,19 (4); automatic: GHC RTS -N, built in "
    "(-N -I2); 4 busy cpus in the warm-up",
)


RESULT = {
    "configuration": "observed",
    "missing": {"hasura": {"otel": "not in its Community Edition"}},
    "facts": {"commit": "abc", "cores": CORES},
    "latency": [
        {
            "form": "trips_1",
            "size": 1,
            "product": "provisa",
            "label": "Provisa",
            "group": "generated API",
            "mode": "uncached",
            "warm": _measured(2.0),
            "startup": ct.cold_summary([40.0, 50.0, 60.0]),
            "first_compile": ct.cold_summary([7.0, 8.0, 9.0]),
        },
        {
            "form": "trips_1",
            "size": 1,
            "product": "hasura",
            "label": "Hasura v2 Community Edition",
            "group": "generated API",
            "mode": "cached",
            "warm": ct.na_row("hasura", "cached"),
            "startup": ct.na_row("hasura", "cached"),
            "first_compile": ct.na_row("hasura", "cached"),
        },
    ],
    "first_compile_stream": [
        {
            "product": "provisa",
            "label": "Provisa",
            "group": "generated API",
            "first_compile": ct.stream_summary([4.0, 5.0, 6.0, 5.0], 0.04, 30.0, 10),
        }
    ],
    "throughput": [
        {
            "form": "trips_1",
            "size": 1,
            "product": "provisa",
            "label": "Provisa",
            "group": "generated API",
            "mode": "uncached",
            "steps": [
                {
                    "concurrency": 4,
                    "requests": 800,
                    "errors": 0,
                    "rps": 1000.0,
                    "p50_ms": 3.0,
                    "p95_ms": 5.0,
                    "p99_ms": 8.0,
                    "client_limited": False,
                    "harness_cpu_share": 0.2,
                    "processes": 4,
                    "error_samples": [],
                }
            ],
        }
    ],
    "mixed": [
        {
            "product": "provisa",
            "label": "Provisa",
            "group": "generated API",
            "internal": "internal: not for publication",
            "requests": 2,
            "errors": 0,
            "cpu_ms_per_request": 3.0,
            "expected_cpu_ms_per_request": 2.5,
            "cells": {
                "flat/1": {
                    "mixed": {"n": 2, "p50_ms": 4.0, "p99_ms": 6.0},
                    "alone": {"n": 2, "p50_ms": 2.0, "p99_ms": 3.0, "cpu_ms_per_request": 1.5},
                }
            },
            "interference": {
                "small_p50_mixed_ms": 4.0,
                "small_p50_alone_ms": 2.0,
                "ratio": 2.0,
                "by_bucket": {"1": 2.0},
            },
        }
    ],
}


def test_the_warm_table_has_na_where_there_is_no_cache() -> None:
    lines = ct.warm_rows(RESULT)
    assert lines[0].startswith("| Form | Rows | Product | Mode | Warm p50 |")
    assert "| trips_1 | 1 | Provisa | uncached | 2.0 | 4.0 | 6.0 | 10 |" in lines
    assert "| trips_1 | 1 | Hasura v2 Community Edition | cached | NA | NA | NA | - |" in lines


def test_startup_and_first_compile_are_tables_of_their_own_uncached() -> None:
    startup = ct.startup_rows(RESULT)
    assert startup[0] == (
        "| Form | Rows | Product | Startup p50 | Startup p95 | Startup max | Startup n |"
    )
    assert startup[2:] == ["| trips_1 | 1 | Provisa | 50.0 | 60.0 | 60.0 | 3 |"]
    first = ct.first_compile_rows(RESULT)
    assert first[0].startswith("| Form | Rows | Product | First compile p50 |")
    assert first[2:] == ["| trips_1 | 1 | Provisa | 8.0 | 9.0 | 9.0 | 3 |"]


def test_the_stream_table_has_percentiles_and_requests_a_second() -> None:
    lines = ct.stream_rows(RESULT)
    assert lines[0] == "| Product | Shapes | Rows | Startup | p50 | p95 | p99 | Requests/s |"
    assert lines[2] == "| Provisa | 4 | 10 | 30.0 | 5.0 | 6.0 | 6.0 | 100.0 |"


def test_the_throughput_table_marks_a_client_limited_step() -> None:
    lines = ct.throughput_rows(RESULT)
    assert "| trips_1 | 1 | Provisa | uncached | 4 | 1,000.0 | 3.0 | 8.0 | 0 | no |" in lines


def test_the_tables_command_prints_every_table_from_a_result_file(tmp_path, capsys) -> None:
    path = tmp_path / "timing.json"
    path.write_text(json.dumps(RESULT))
    assert ct.main(["tables", str(path)]) == 0
    out = capsys.readouterr().out
    for title in (
        "### Warm",
        "### Startup (first request after a restart)",
        "### First compile after startup",
        "### First compile, distinct-shape stream",
        "### Throughput (warm)",
        "### Mixed workload by shape and rows (internal: not for publication)",
        "### Mixed workload interference (internal: not for publication)",
    ):
        assert title in out
    assert out.startswith("Configuration: observed\n")
    assert "Hasura v2 Community Edition, otel: NA. not in its Community Edition." in out
    assert "| Provisa | flat | 1 | 2 | 4.0 | 6.0 | 2.0 | 3.0 | 1.5 |" in out
    assert "| Provisa | 2 | 4.0 | 2.0 | 2.00 | 3.0 | 2.5 | 0 |" in out
    assert "| Startup p50 |" in out
    assert "| First compile p50 |" in out
    assert "| Requests/s |" in out
    assert "| Concurrency |" in out


def test_every_competitor_is_pinned_to_the_product_cores_and_postgresql_to_its_own() -> None:
    import competitor_limits as cl

    plan = cs.cpu_plan(cs.physical_cores(N2_16_SIBLINGS), postgresql=2, product=2, harness=3)
    ports = {"postgresql": 1, **{p: i + 2 for i, p in enumerate(cc.PRODUCTS)}}
    services = cs.pinned_services(cl.compose_services(ports, "16g"), plan)["services"]
    assert services["postgresql"]["cpuset"] == "1,2,9,10"
    assert cs.REDIS not in services  # its own cpuset and limit: redis_service
    for p in ("hasura", "postgraphile", "constellation", "apollo"):
        assert services[p]["cpuset"] == "3,4,11,12"
        assert services[p]["mem_limit"] == "16g"


def test_every_table_states_each_products_cores(tmp_path, capsys) -> None:
    """REQ-2396 (amended 2026-12-15): under each table, each product's cpuset, whether it used it
    automatically or as configured, and the setting."""
    path = tmp_path / "timing.json"
    path.write_text(json.dumps(RESULT))
    assert ct.main(["tables", str(path)]) == 0
    out = capsys.readouterr().out
    tables = out.count("\n|---")
    assert tables >= 7
    for said in CORES_LINES:
        assert out.count(said) == tables


# --------------------------------------------------------------------------------------------
# The rerun of 2026-12-18: CPU a request, uncached only, no cold start, the child keys' indexes
# --------------------------------------------------------------------------------------------


class _Clock:
    """A CPU reader whose seconds rise by ``step`` at every read."""

    def __init__(self, step: float) -> None:
        self.step, self.now = step, 0.0

    def __call__(self) -> float:
        self.now += self.step
        return self.now - self.step


def test_a_throughput_step_reads_each_readers_cpu_a_request(server) -> None:
    """REQ-2404: the product's and PostgreSQL's CPU a request, read from their cgroups around the
    step and shared over every answer the step's connections finished."""
    step = ct.throughput_step(
        _url(server),
        {"query": "{ x }"},
        {},
        len(ANSWER),
        concurrency=2,
        cpus=4,
        warmup_s=0.1,
        window_s=0.4,
        cpu={"product": _Clock(2.0), "postgresql": _Clock(1.0)},
    )
    assert step["answered"] >= step["requests"] > 0
    assert step["cpu_ms_per_request"] == {
        "product": pytest.approx(2000.0 / step["answered"]),
        "postgresql": pytest.approx(1000.0 / step["answered"]),
    }


def test_only_the_families_asked_are_timed() -> None:
    forms = ct.forms_under_test(132, (1, 10), ("zone_trips",))
    assert [f.id for f in forms] == ["zone_trips_1", "zone_trips_10"]
    assert [f.id for f in ct.forms_under_test(132, (1,))] == ["trips_1", "zone_trips_1"]


def _measure(server, restarts: int, shapes: int) -> tuple[list, list, dict, _Restarts]:
    restart = _Restarts()
    product = _provisa(server, restart)
    form = cv.flat_form(1)
    startup = _trip_form("startup")
    stream = [_trip_form(f"s{i}") for i in range(shapes)]
    lat, thr, got = ct.measure_product(
        product,
        [form],
        startup,
        stream,
        _want(form, startup, *stream),
        cpus=2,
        restarts=restarts,
        concurrency=(1,),
        warmup_s=0.05,
        window_s=0.2,
        modes=("uncached",),
    )
    return lat, thr, got, restart


def test_with_no_restarts_cold_start_is_not_measured(server) -> None:
    """REQ-2403 (amended 2026-12-18): cold start is not a target; the run does not restart for it."""
    lat, _, _, restart = _measure(server, restarts=0, shapes=2)
    assert restart.count == 1  # the first-compile stream's restart alone
    assert lat[0]["startup"]["status"] == "NA"
    assert "REQ-2403" in lat[0]["startup"]["reason"]
    assert lat[0]["first_compile"] == lat[0]["startup"]
    assert ct.startup_rows({"latency": lat})[2:] == ["| trips_1 | 1 | Provisa | NA | NA | NA | - |"]


def test_only_the_modes_asked_are_timed(server) -> None:
    lat, thr, _, _ = _measure(server, restarts=0, shapes=2)
    assert [r["mode"] for r in lat] == ["uncached"]
    assert [r["mode"] for r in thr] == ["uncached"]
    assert thr[0]["steps"][0]["cpu_ms_per_request"] == {"provisa": pytest.approx(0.0)}


def test_with_no_shapes_the_stream_is_not_played(server) -> None:
    _, _, got, restart = _measure(server, restarts=0, shapes=0)
    assert restart.count == 0
    assert got["first_compile"]["status"] == "NA"
    assert ct.stream_rows({"first_compile_stream": [got]})[2] == (
        "| Provisa | NA | NA | NA | NA | NA | NA | NA |"
    )


def test_the_cpu_table_lists_each_step_with_its_cpu_a_request() -> None:
    step = dict(RESULT["throughput"][0]["steps"][0])
    step["cpu_ms_per_request"] = {"provisa": 0.16, "postgresql": 0.06}
    result = {"throughput": [dict(RESULT["throughput"][0], steps=[step])]}
    lines = ct.cpu_rows(result)
    assert lines[0] == (
        "| Form | Rows | Product | Mode | Concurrency | Requests/s | Product CPU ms "
        "| PostgreSQL CPU ms |"
    )
    assert lines[2] == "| trips_1 | 1 | Provisa | uncached | 4 | 1,000.0 | 0.16 | 0.06 |"


class _Catalog:
    """PostgreSQL's catalog for nested_index.indexes: the pickup zone's index until it is dropped."""

    def __init__(self) -> None:
        import tlc

        self.held = [
            {
                "table_name": tlc.TRIPS_TABLE,
                "index_name": "taxi_trips_pickup_zone_id_idx",
                "leads": tlc.TRIP_ZONE,
                "definition": "CREATE INDEX taxi_trips_pickup_zone_id_idx ...",
            },
            {
                "table_name": tlc.TRIPS_TABLE,
                "index_name": "taxi_trips_pkey",
                "leads": "trip_id",
                "definition": "CREATE UNIQUE INDEX taxi_trips_pkey ...",
            },
        ]
        self.sent: list[str] = []

    def rows(self, sql: str) -> list[dict[str, Any]]:
        return list(self.held)

    def execute(self, sql: str) -> None:
        self.sent.append(sql)
        self.held = [i for i in self.held if f'"{i["index_name"]}"' not in sql]


def test_the_database_keeps_the_child_keys_indexes_unless_told() -> None:
    catalog = _Catalog()
    facts = ct.child_indexes(catalog.rows, catalog.execute, keep=True)
    assert catalog.sent == []
    assert facts["child_index"] is True
    assert facts["indexes_dropped"] == []
    assert len(facts["indexes"]) == 2


def test_without_the_child_index_the_pickup_zones_index_is_dropped_before_timing() -> None:
    catalog = _Catalog()
    facts = ct.child_indexes(catalog.rows, catalog.execute, keep=False)
    assert catalog.sent == ['DROP INDEX "taxi_trips_pickup_zone_id_idx"']
    assert facts == {
        "child_index": False,
        "indexes_dropped": ["taxi_trips_pickup_zone_id_idx"],
        "indexes": ["CREATE UNIQUE INDEX taxi_trips_pkey ..."],
    }


def test_the_run_takes_the_rerun_options() -> None:
    args = ct.build_parser().parse_args(
        [
            "run",
            "--out",
            "o",
            "--mem-limit",
            "16g",
            "--months",
            "2024-01",
            "--configuration",
            "lean",
            "--no-child-index",
            "--families",
            "zone_trips",
            "--modes",
            "uncached",
            "--no-mix",
            "--restarts",
            "0",
        ]
    )
    assert args.no_child_index and args.no_mix
    assert args.families == ["zone_trips"]
    assert args.modes == ["uncached"]
    assert args.restarts == 0
    defaults = ct.build_parser().parse_args(
        [
            "run",
            "--out",
            "o",
            "--mem-limit",
            "16g",
            "--months",
            "2024-01",
            "--configuration",
            "lean",
        ]
    )
    assert not defaults.no_child_index and not defaults.no_mix
    assert defaults.families == list(ct.FAMILIES)
    assert defaults.modes == list(cv.MODES)


def _timing_steps(tmp_path: Path, *asked: str) -> list[str]:
    """The steps ``timing.sh ASKED`` has its VM run, each as the job's ``step`` line."""
    import os
    import subprocess

    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir()
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    subprocess.run(["bash", str(BENCH / "timing.sh"), "--ref", "abc", *asked], check=True, env=env)
    (home / "step.sh").write_text('step() { echo "$*" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    return (home / "steps").read_text().splitlines()


def test_the_vm_keeps_provisas_server_log_where_the_fetch_takes_it(tmp_path: Path) -> None:
    """Maintainer 2026-12-22: Provisa's server log is kept from the run. isolated_server keeps each
    launch's stderr as ``*.stderr`` under PROVISA_TEST_SERVER_LOG_DIR, and sync.sh fetches no
    ``*.stderr``: the step renames each one ``.log`` before its rc line is written."""
    import os
    import subprocess

    out, home = tmp_path / "out", tmp_path / "home"
    (home / "src" / ".venv" / "bin").mkdir(parents=True)
    (home / ".cargo").mkdir()
    (home / ".cargo" / "env").write_text("")
    python = home / "src" / ".venv" / "bin" / "python"
    # the run: one server's stderr kept where the environment names, as _keep_log does
    python.write_text(
        '#!/bin/bash\nmkdir -p "$PROVISA_TEST_SERVER_LOG_DIR"\n'
        'echo started > "$PROVISA_TEST_SERVER_LOG_DIR/isolated-o-isolated-server-x.stderr"\n'
    )
    python.chmod(0o755)
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    subprocess.run(
        ["bash", str(BENCH / "timing.sh"), "--ref", "abc", "--stages", "observed"],
        check=True,
        env=env,
    )
    # each step runs as asked, as remote/step.sh does
    (home / "step.sh").write_text(
        'step() { [ "$1" = setup ] && return; shift; "$@"; }; finish() { :; }\n'
    )
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    for step in ("smoke-observed", "observed"):
        kept = home / "out" / step / "provisa-log"
        assert [f.name for f in kept.iterdir()] == ["isolated-o-isolated-server-x.log"]
        assert (kept / "isolated-o-isolated-server-x.log").read_text() == "started\n"


def test_the_no_index_stage_times_the_nested_forms_on_the_database_without_the_child_index(
    tmp_path: Path,
) -> None:
    """The rerun of 2026-12-18: lean with the child keys' indexes, then on the same VM the nested
    forms without them, each uncached and with no cold start, as --timing-args asks."""
    steps = _timing_steps(
        tmp_path, "--stages", "lean no-index", "--timing-args", "--restarts 0 --modes uncached"
    )
    assert [s.split()[0] for s in steps] == [
        "setup",
        "smoke-lean",
        "lean",
        "smoke-no-index",
        "no-index",
    ]
    for line in steps[1:]:
        assert line.endswith("--restarts 0 --modes uncached"), line
    for line in steps[3:]:
        words = line.split()
        assert words[1:4] == ["bench", "competitor_timing.py", words[0]]
        assert "--configuration lean --no-child-index --families zone_trips --no-mix" in line
        assert "--compile-shapes 0" in line
    assert "--no-child-index" not in steps[2]


def test_timing_args_are_left_out_when_not_given(tmp_path: Path) -> None:
    steps = _timing_steps(tmp_path, "--stages", "observed")
    assert steps[-1] == "observed bench competitor_timing.py observed --configuration observed"


# --------------------------------------------------------------------------------------------
# The rounds (REQ-2396, amended 2026-12-15: a margin of error from at least 3 rounds on one VM)
# --------------------------------------------------------------------------------------------


def test_a_step_keeps_a_seeded_sample_of_its_answers_for_the_margin() -> None:
    few = [3.0, 1.0, 2.0]
    assert ct.kept_samples(few) == [1.0, 2.0, 3.0]
    many = [float(i) for i in range(10_000)]
    kept = ct.kept_samples(many, cap=500)
    assert len(kept) == 500 and kept == sorted(kept)
    assert kept == ct.kept_samples(many, cap=500)
    assert set(kept) <= set(many)


def test_a_throughput_step_keeps_its_answers_times_and_timeouts(server) -> None:
    step = ct.throughput_step(
        _url(server), {"query": "{ x }"}, {}, len(ANSWER), 2, 2, 0.1, 0.4, cpu={}
    )
    assert step["timeouts"] == 0
    assert len(step["took_ms"]) == min(step["requests"], ct.KEPT_SAMPLES)
    assert step["took_ms"] == sorted(step["took_ms"])
    import margin

    assert margin.round_of(step).p50 == step["p50_ms"]


ROUND_ARGS = "--configuration lean --restarts 0 --modes uncached --compile-shapes 0"


def test_the_rounds_stages_play_each_round_as_a_step_of_its_own(tmp_path: Path) -> None:
    steps = _timing_steps(tmp_path, "--stages", "lean-rounds no-index-rounds")
    names = [s.split()[0] for s in steps]
    assert names == [
        "setup",
        "smoke-lean-rounds",
        "lean-1",
        "lean-2",
        "lean-3",
        "smoke-no-index-rounds",
        "no-index-1",
        "no-index-2",
        "no-index-3",
    ]
    for line in steps[1:]:
        words = line.split()
        assert words[1:4] == ["bench", "competitor_timing.py", words[0]]
        assert ROUND_ARGS in line
        assert "--harness-cores 10 --service-cores 1" in line
        assert ("--no-child-index" in line) == ("no-index" in words[0])
        assert "--no-mix" not in line
    assert "--sizes 1 10" in steps[1] and "--sizes" not in steps[2]


def test_the_rounds_stage_plays_the_rounds_asked(tmp_path: Path) -> None:
    steps = _timing_steps(tmp_path, "--stages", "lean-rounds", "--rounds", "2 3")
    assert [s.split()[0] for s in steps] == ["setup", "smoke-lean-rounds", "lean-2", "lean-3"]


def test_a_step_keeps_an_answer_of_another_size_than_the_gates(server) -> None:
    step = ct.throughput_step(
        _url(server), {"query": "{ x }"}, {}, len(ANSWER) + 1, 1, 1, 0.1, 0.3, cpu={}
    )
    assert step["requests"] == 0 and step["errors"] > 0
    assert step["mismatch"] == {"matched": None, "mismatched": ANSWER.decode()}
    fine = ct.throughput_step(
        _url(server), {"query": "{ x }"}, {}, len(ANSWER), 1, 1, 0.1, 0.3, cpu={}
    )
    assert fine["mismatch"] is None


def test_an_answer_is_held_to_the_gates_size_before_its_extensions() -> None:
    """REQ-2441: Provisa ends each answer with its phase timings, whose figures change in width
    from one request to the next (2026-12-22 rounds: 0.000 and 0.02); the rows before them may
    not change at all."""
    rows = b'{"data":{"pb__taxiTrips":[{"tripId":1}]}'
    one = rows + b',"extensions":{"timings":{"prep_ms":0.012,"stats_ms":0.000}}}'
    two = rows + b',"extensions":{"timings":{"prep_ms":8.721,"stats_ms":0.02}}}'
    assert ct.data_size(one) == ct.data_size(two) == len(rows)
    assert ct.data_size(ANSWER) == len(ANSWER)
    assert ct.answer_failure(200, two, ct.data_size(one)) is None
    longer = b'{"data":{"pb__taxiTrips":[{"tripId":12}]},"extensions":{}}'
    assert "bytes before its extensions" in ct.answer_failure(200, longer, len(rows))
