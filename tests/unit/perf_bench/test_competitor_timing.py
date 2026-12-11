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

# Requirements: REQ-2396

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
import competitor_timing as ct  # noqa: E402
import competitor_volume as cv  # noqa: E402

# An n2-standard-16's topology: 8 physical cores, vCPU i and i + 8 are hyperthread siblings.
N2_16_SIBLINGS = [f"{i % 8},{i % 8 + 8}" for i in range(16)]


# --------------------------------------------------------------------------------------------
# The core split
# --------------------------------------------------------------------------------------------


def test_physical_cores_group_hyperthread_siblings_once_each() -> None:
    cores = ct.physical_cores(N2_16_SIBLINGS)
    assert cores == [(i, i + 8) for i in range(8)]


def test_physical_cores_read_ranges_as_the_kernel_writes_them() -> None:
    assert ct.physical_cores(["0-1", "0-1", "2-3", "2-3"]) == [(0, 1), (2, 3)]


def test_the_split_gives_each_part_whole_cores_and_shares_none() -> None:
    plan = ct.cpu_plan(ct.physical_cores(N2_16_SIBLINGS), postgresql=2, product=2, harness=3)
    assert plan.system == (0, 8)
    assert plan.postgresql == (1, 2, 9, 10)
    assert plan.product == (3, 4, 11, 12)
    assert plan.harness == (5, 6, 7, 13, 14, 15)
    parts = [plan.system, plan.postgresql, plan.product, plan.harness]
    every = [cpu for part in parts for cpu in part]
    assert len(every) == len(set(every)) == 16


def test_a_split_wanting_more_cores_than_the_host_has_is_refused() -> None:
    with pytest.raises(ValueError, match="needs 9 physical cores"):
        ct.cpu_plan(ct.physical_cores(N2_16_SIBLINGS), postgresql=3, product=2, harness=3)


def test_a_cpuset_is_written_as_docker_and_cgroup_v2_read_it() -> None:
    assert ct.cpuset_text((3, 4, 11, 12)) == "3,4,11,12"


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
        f"answer of 20 bytes, the gate's was {len(ok)}"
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
    )
    assert step["requests"] == 0
    assert step["errors"] > 0
    assert step["error_samples"][0].startswith("GraphQL errors")
    assert step["p50_ms"] is None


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
    for product in ("hasura", "postgraphile", "apollo"):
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


RESULT = {
    "facts": {"commit": "abc"},
    "latency": [
        {
            "form": "trips_1",
            "size": 1,
            "product": "provisa",
            "label": "Provisa",
            "group": "generated API",
            "mode": "uncached",
            "warm": _measured(2.0),
            "cold": ct.cold_summary([40.0, 50.0, 60.0]),
        },
        {
            "form": "trips_1",
            "size": 1,
            "product": "hasura",
            "label": "Hasura v2 Community Edition",
            "group": "generated API",
            "mode": "cached",
            "warm": ct.na_row("hasura", "cached"),
            "cold": ct.na_row("hasura", "cached"),
        },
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
}


def test_the_latency_table_has_warm_and_cold_with_na_where_there_is_no_cache() -> None:
    lines = ct.latency_rows(RESULT)
    assert lines[0].startswith("| Form | Rows | Product | Mode |")
    assert "| trips_1 | 1 | Provisa | uncached | 2.0 | 4.0 | 6.0 | 10 | 50.0 | 60.0 | 3 |" in lines
    assert (
        "| trips_1 | 1 | Hasura v2 Community Edition | cached | NA | NA | NA | - | NA | NA | - |"
        in (lines)
    )


def test_the_throughput_table_marks_a_client_limited_step() -> None:
    lines = ct.throughput_rows(RESULT)
    assert "| trips_1 | 1 | Provisa | uncached | 4 | 1,000.0 | 3.0 | 8.0 | 0 | no |" in lines


def test_the_tables_command_prints_both_tables_from_a_result_file(tmp_path, capsys) -> None:
    path = tmp_path / "timing.json"
    path.write_text(json.dumps(RESULT))
    assert ct.main(["tables", str(path)]) == 0
    out = capsys.readouterr().out
    assert "| Form | Rows | Product | Mode |" in out
    assert "| Concurrency |" in out


def test_every_competitor_is_pinned_to_the_product_cores_and_postgresql_to_its_own() -> None:
    import competitor_limits as cl

    plan = ct.cpu_plan(ct.physical_cores(N2_16_SIBLINGS), postgresql=2, product=2, harness=3)
    ports = {"postgresql": 1, **{p: i + 2 for i, p in enumerate(cc.PRODUCTS)}}
    services = ct.pinned_services(cl.compose_services(ports, "16g"), plan)["services"]
    assert services["postgresql"]["cpuset"] == "1,2,9,10"
    for p in ("hasura", "postgraphile", "apollo"):
        assert services[p]["cpuset"] == "3,4,11,12"
        assert services[p]["mem_limit"] == "16g"
