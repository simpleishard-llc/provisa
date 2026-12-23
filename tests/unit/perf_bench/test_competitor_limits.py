# Copyright (c) 2026 Kenneth Stott
# Canary: 8572459b-82c0-4fc2-bb3d-60bca95f6106
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The competitor limits probe at scale (REQ-2396), without a stack: the sizes it asks for, the
streamed answer and its incremental parse, the naming of a failure and the resource that bound,
the resource sampling, and the probe loop against a mock product."""

# Requirements: REQ-2396

from __future__ import annotations

import json
import math
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from dataclasses import asdict
from typing import Any

import httpx
import psutil
import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402
import competitor_limits as cl  # noqa: E402

# The flat trips answer as each product shapes it: where its rows sit under ``data``.
SHAPES = {
    "provisa": ("pb__taxiTrips",),
    "hasura": ("taxi_trips",),
    "postgraphile": ("allTaxiTrips", "nodes"),
}
GiB = 1 << 30


def answer(path: tuple[str, ...], rows: list[dict[str, Any]]) -> dict[str, Any]:
    node: Any = rows
    for key in reversed(path):
        node = {key: node}
    return {"data": node}


def trips(n: int) -> list[dict[str, Any]]:
    return [{"tripId": i, "fareAmount": 12.5} for i in range(1, n + 1)]


# --------------------------------------------------------------------------------------------
# The sizes asked for
# --------------------------------------------------------------------------------------------


def test_the_steps_double_and_hit_512_mib_1_gib_2_gib_and_pass_2_gib() -> None:
    bpr = 130.0
    steps = cl.probe_steps(100_000, bpr)
    assert steps == sorted(set(steps))
    assert min(steps) == 200_000
    doubling = [100_000 * 2**k for k in range(1, 20) if 100_000 * 2**k * bpr < 2 * GiB]
    assert set(doubling) <= set(steps)
    for mark in (512 << 20, 1 << 30, 2 << 30):
        assert math.ceil(mark / bpr) in steps
    assert max(steps) == math.ceil(cl.PAST_BYTES / bpr)
    assert max(steps) * bpr > 2 * GiB


def test_the_steps_to_the_table_double_past_2_gib_and_end_at_the_whole_table() -> None:
    bpr, table = 152.33, 23_408_996
    steps = cl.probe_steps(100_000, bpr, until_rows=table)
    assert steps == sorted(set(steps))
    assert max(steps) == table
    past_2_gib = [s for s in steps if s > math.ceil(2 * GiB / bpr)]
    # doubling goes on past 2 GiB: 25,600,000 is over the table, so the table itself is the last
    assert 100_000 * 2**7 in steps and 100_000 * 2**8 not in steps
    assert past_2_gib == [math.ceil(cl.PAST_BYTES / bpr), table]
    for mark in (512 << 20, 1 << 30, 2 << 30):
        assert math.ceil(mark / bpr) in steps


def test_the_steps_to_a_small_table_stop_at_the_table() -> None:
    steps = cl.probe_steps(10, 130.0, until_rows=70)
    assert steps == [20, 40, 70]


def test_the_steps_refuse_a_row_of_no_bytes() -> None:
    with pytest.raises(ValueError):
        cl.probe_steps(100_000, 0)


def test_memory_limits_parse() -> None:
    assert cl.parse_bytes("16g") == 16 * GiB
    assert cl.parse_bytes("512m") == 512 << 20
    with pytest.raises(ValueError):
        cl.parse_bytes("16 GB")


# --------------------------------------------------------------------------------------------
# The answer, streamed and parsed
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("product", sorted(SHAPES))
def test_the_row_prefix_is_found_in_every_products_shape(product: str) -> None:
    doc = answer(SHAPES[product], trips(1))
    assert cl.row_prefix(doc) == ".".join(("data", *SHAPES[product], "item"))


def test_an_answer_that_is_not_one_flat_list_is_refused() -> None:
    with pytest.raises(ValueError):
        cl.row_prefix({"data": {"a": [], "b": []}})
    with pytest.raises(ValueError):
        cl.row_prefix({"data": {"a": 1}})


def test_a_whole_answer_counts_its_rows(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    path.write_text(json.dumps(answer(SHAPES["postgraphile"], trips(1000))))
    got = cl.read_answer(path, "data.allTaxiTrips.nodes.item")
    assert got == cl.Answer(1000, True, None, None)


def test_a_truncated_answer_is_invalid_json_with_the_rows_before_the_cut(tmp_path: Path) -> None:
    text = json.dumps(answer(SHAPES["hasura"], trips(100)))
    path = tmp_path / "a.json"
    path.write_text(text[: len(text) // 2])
    got = cl.read_answer(path, "data.taxi_trips.item")
    assert not got.valid_json
    assert 0 < got.rows < 100
    assert got.parse_error


def test_graphql_errors_are_read_wherever_they_sit(tmp_path: Path) -> None:
    doc = {"data": None, "errors": [{"message": "invalid memory alloc request size 1073741824"}]}
    path = tmp_path / "a.json"
    path.write_text(json.dumps(doc))
    got = cl.read_answer(path, "data.taxi_trips.item")
    assert got.valid_json
    assert "invalid memory alloc" in got.graphql_errors


def test_the_body_is_written_to_a_file_and_timed(tmp_path: Path) -> None:
    body = json.dumps(answer(SHAPES["provisa"], trips(5000))).encode()
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body))
    )
    dest = tmp_path / "out.json"
    got = cl.fetch_to_file(client, "http://p.test/graphql", {"query": "{x}"}, {}, dest)
    assert got.status == 200 and got.error is None
    assert got.bytes == len(body) == dest.stat().st_size
    assert 0 <= got.headers_s <= got.first_byte_s <= got.total_s


class TricklingBody(httpx.SyncByteStream):
    """A few bytes, a pause, then the rest: a body that streams as it is read."""

    def __iter__(self) -> Iterator[bytes]:
        yield b'{"data"'
        time.sleep(0.4)
        yield b":{}}"


def test_the_first_byte_is_timed_when_it_arrives_not_when_a_chunk_fills(tmp_path: Path) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=TricklingBody()))
    with httpx.Client(transport=transport) as client:
        got = cl.fetch_to_file(client, "http://x.test/", {}, {}, tmp_path / "a.json")
    assert got.first_byte_s is not None and got.first_byte_s < 0.2
    assert got.total_s >= 0.4 and got.bytes == 11
    assert (tmp_path / "a.json").read_bytes() == b'{"data":{}}'


def test_a_dropped_connection_is_recorded_not_raised(tmp_path: Path) -> None:
    def drop(request: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError("peer closed connection", request=request)

    client = httpx.Client(transport=httpx.MockTransport(drop))
    got = cl.fetch_to_file(client, "http://p.test/graphql", {}, {}, tmp_path / "o.json")
    assert got.status is None and got.error.startswith("connection:")


def test_the_client_waits_an_hour_for_a_read() -> None:
    assert cl.CLIENT_TIMEOUT.read == 3600.0


# --------------------------------------------------------------------------------------------
# Naming the failure and what bound
# --------------------------------------------------------------------------------------------

OK = cl.Fetch(200, 0.1, 0.2, 1.0, 100, None)


def test_a_served_answer_is_no_failure() -> None:
    assert cl.failure_of(OK, cl.Answer(10, True, None, None), 10) is None


@pytest.mark.parametrize(
    ("fetch", "ans", "oom", "mode"),
    [
        (OK, cl.Answer(5, False, "IncompleteJSONError", None), 0, "truncated or invalid JSON"),
        (OK, cl.Answer(0, True, None, '[{"message": "x"}]'), 0, "GraphQL error"),
        (OK, cl.Answer(9, True, None, None), 0, "short answer"),
        (cl.Fetch(500, 1, 1, 1, 10, None), None, 0, "HTTP 500"),
        (cl.Fetch(413, 1, 1, 1, 10, None), None, 0, "client error HTTP 413"),
        (cl.Fetch(None, None, None, 9, 0, "timeout: ReadTimeout: x"), None, 0, "timeout"),
        (
            cl.Fetch(None, 1, 1, 9, 50, "connection: RemoteProtocolError"),
            None,
            0,
            "connection dropped",
        ),
        (cl.Fetch(None, 1, 1, 9, 50, "connection: RemoteProtocolError"), None, 1, "OOM kill"),
    ],
)
def test_failure_modes(fetch: cl.Fetch, ans: cl.Answer | None, oom: int, mode: str) -> None:
    assert cl.failure_of(fetch, ans, 10) is not None
    assert cl.failure_mode(fetch, ans, oom) == mode


def usage(**kw: dict[str, int]) -> dict[str, dict[str, int]]:
    base = {"peak_rss_bytes": 1, "peak_anon_bytes": 1, "cpu_s": 0, "oom_kills": 0}
    return {name: base | v for name, v in kw.items()}


@pytest.mark.parametrize(
    ("text", "mode", "use", "bound"),
    [
        ("x", "OOM kill", usage(hasura={"oom_kills": 1}), "hasura container memory limit"),
        (
            "x",
            "connection dropped",
            usage(postgresql={"oom_kills": 1}),
            "postgresql memory (container OOM kill)",
        ),
        ("x", "HTTP 500", usage(host={"peak_rss_bytes": 99}), "host memory"),
        (
            'GraphQL errors: [{"message": "invalid memory alloc request size 1073741828"}]',
            "GraphQL error",
            usage(),
            "postgresql 1 GB allocation limit (MaxAllocSize)",
        ),
        (
            "canceling statement due to statement timeout",
            "GraphQL error",
            usage(),
            "postgresql statement_timeout",
        ),
        (
            "RangeError: Invalid string length",
            "HTTP 500",
            usage(),
            "product: V8 maximum string length",
        ),
        (
            'GraphQL errors: [{"error": {"description": "Cannot enlarge string buffer containing '
            '1073741822 bytes by 2 more bytes.", "message": "out of memory"}}]',
            "GraphQL error",
            usage(),
            "postgresql 1 GB allocation limit (MaxAllocSize)",
        ),
        ("timeout: ReadTimeout", "timeout", usage(), "wall-clock time (client timeout)"),
        ("something else", "HTTP 500", usage(), "hasura"),
    ],
)
def test_bound_by_names_the_resource(text: str, mode: str, use: Any, bound: str) -> None:
    assert cl.bound_by(text, mode, use, "hasura", 100) == bound


# --------------------------------------------------------------------------------------------
# Resource sampling
# --------------------------------------------------------------------------------------------


def write_cgroup(path: Path, current: int, usec: int, oom: int) -> None:
    path.mkdir(exist_ok=True)
    (path / "memory.current").write_text(f"{current}\n")
    (path / "cpu.stat").write_text(f"usage_usec {usec}\nuser_usec 1\nsystem_usec 1\n")
    (path / "memory.events").write_text(f"low 0\nhigh 0\nmax 0\noom 0\noom_kill {oom}\n")
    (path / "memory.max").write_text("17179869184\n")
    (path / "memory.stat").write_text("anon 600\nfile 400\nshmem 0\n")


def test_a_cgroup_reads_memory_cpu_and_oom_kills(tmp_path: Path) -> None:
    write_cgroup(tmp_path / "cg", 1000, 2_500_000, 1)
    cg = cl.Cgroup("hasura", tmp_path / "cg")
    assert cg.read() == cl.Reading(1000, 2.5, 1, 600)
    assert cg.memory_max() == "17179869184"


class Rising:
    """A component whose memory rises then falls, and is killed once."""

    name = "product"

    def __init__(self) -> None:
        self.readings = iter(
            [cl.Reading(10, 0.0, 0, 5), cl.Reading(500, 1.0, 0, 400), cl.Reading(50, 3.0, 1, 40)]
        )
        self.last = cl.Reading(50, 3.0, 1, 40)

    def read(self) -> cl.Reading:
        self.last = next(self.readings, self.last)
        return self.last


def test_the_sampler_keeps_the_peak_the_cpu_used_and_the_kills(tmp_path: Path) -> None:
    sampler = cl.Sampler([Rising()], tmp_path, interval=0.01)
    sampler.start()
    import time

    time.sleep(0.1)
    got = sampler.stop()
    assert got["components"]["product"] == {
        "peak_rss_bytes": 500,
        "peak_anon_bytes": 400,
        "cpu_s": 3.0,
        "oom_kills": 1,
    }
    assert got["min_disk_free_bytes"] > 0


def test_a_component_that_is_gone_keeps_its_last_reading(tmp_path: Path) -> None:
    write_cgroup(tmp_path / "cg", 700, 1_000_000, 0)
    cg = cl.Cgroup("hasura", tmp_path / "cg")
    sampler = cl.Sampler([cg], tmp_path, interval=10)
    sampler.start()
    for f in (tmp_path / "cg").iterdir():
        f.unlink()
    got = sampler.stop()
    assert got["components"]["hasura"]["peak_rss_bytes"] == 700
    assert got["sample_errors"]


def test_the_harness_reads_its_own_process() -> None:
    import os

    import subprocess

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        got = cl.Process("harness", os.getpid()).read()
        assert got.rss_bytes == got.anon_bytes > 0 and got.cpu_s > 0
        # the harness alone: a child (Provisa's server) is not counted in it
        own = psutil.Process(os.getpid()).memory_info().rss
        assert abs(got.rss_bytes - own) < own * 0.2
    finally:
        child.kill()


# --------------------------------------------------------------------------------------------
# The probe loop
# --------------------------------------------------------------------------------------------


class Quiet:
    name = "postgresql"

    def read(self) -> cl.Reading:
        return cl.Reading(1, 0.0, 0, 1)


def mock_product(product: str, fails_at: int) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        n = body.get("variables", {}).get("n")
        if n is None:
            return httpx.Response(200, json={"data": {"__typename": "Query"}})
        if n >= fails_at:
            return httpx.Response(500, text="RangeError: Invalid string length")
        return httpx.Response(200, json=answer(SHAPES[product], trips(n)))

    return httpx.MockTransport(handle)


@pytest.mark.parametrize("product", sorted(SHAPES))
def test_the_probe_climbs_until_the_product_fails(product: str, tmp_path: Path) -> None:
    assert product in cc.PRODUCTS
    got = cl.run_probe(
        product,
        f"http://{product}.test/graphql",
        available_rows=10_000,
        work_dir=tmp_path,
        components=lambda: [Quiet()],
        temp_bytes=lambda: 0,
        host_total_bytes=1 << 40,
        start=10,
        transport=mock_product(product, fails_at=80),
        interval=0.01,
    )
    assert got.outcome == "failed"
    assert [s["size"] for s in got.steps] == [10, 20, 40, 80]
    assert got.largest_served == 40
    assert got.bytes_per_row == got.steps[0]["bytes"] / 10
    assert got.failed_size == 80
    assert got.failure_mode == "HTTP 500"
    assert got.bound_by == "product: V8 maximum string length"
    assert got.alive_after is True
    served = got.steps[0]
    assert served["rows"] == 10 and served["valid_json"] and served["failure"] is None
    assert set(served["usage"]["components"]) == {"postgresql"}
    assert list(tmp_path.glob("*.json")) == []  # each answer file is removed once read


def test_the_probe_stops_where_the_table_ends_or_at_the_ceiling(tmp_path: Path) -> None:
    common = dict(
        work_dir=tmp_path,
        components=lambda: [Quiet()],
        temp_bytes=lambda: 0,
        host_total_bytes=1 << 40,
        start=10,
        transport=mock_product("hasura", fails_at=10**9),
        interval=0.01,
    )
    short = cl.run_probe("hasura", "http://h.test/v1/graphql", available_rows=30, **common)
    assert short.outcome == "not_reached" and short.largest_served == 20
    capped = cl.run_probe(
        "hasura", "http://h.test/v1/graphql", available_rows=10_000, ceiling=40, **common
    )
    assert capped.outcome == "ceiling" and capped.largest_served == 40


def test_a_probe_to_the_table_asks_for_every_row_and_records_memory_per_answer_byte(
    tmp_path: Path,
) -> None:
    class Grows:
        name = "provisa"

        def read(self) -> cl.Reading:
            return cl.Reading(4 << 20, 0.0, 0, 3 << 20)

    got = cl.run_probe(
        "provisa",
        "http://p.test/data/graphql",
        available_rows=100,
        work_dir=tmp_path,
        components=lambda: [Grows(), Quiet()],
        temp_bytes=lambda: 0,
        host_total_bytes=1 << 40,
        start=10,
        to_table=True,
        transport=mock_product("provisa", fails_at=10**9),
        interval=0.01,
    )
    assert [s["size"] for s in got.steps] == [10, 20, 40, 80, 100]
    assert got.outcome == "whole_table"
    assert got.largest_served == 100
    rows = cl.memory_rows({"results": [asdict(got)]}, "provisa")
    assert rows[0].startswith("| Rows | Bytes |")
    assert len(rows) == 2 + 5
    last = got.steps[-1]
    per_byte = (3 << 20) / last["bytes"]
    assert f"{per_byte:,.2f}" in rows[-1]
    assert f"{last['first_byte_s']:,.1f} s" in rows[-1]


def test_a_product_not_probed_to_the_table_still_stops_where_the_table_ends(
    tmp_path: Path,
) -> None:
    got = cl.run_probe(
        "hasura",
        "http://h.test/v1/graphql",
        available_rows=100,
        work_dir=tmp_path,
        components=lambda: [Quiet()],
        temp_bytes=lambda: 0,
        host_total_bytes=1 << 40,
        start=10,
        transport=mock_product("hasura", fails_at=10**9),
        interval=0.01,
    )
    assert got.outcome == "not_reached" and got.largest_served == 80


def test_an_oom_killed_container_is_the_failure_mode(tmp_path: Path) -> None:
    got = cl.run_probe(
        "hasura",
        "http://h.test/v1/graphql",
        available_rows=10_000,
        work_dir=tmp_path,
        components=lambda: [Quiet()],
        temp_bytes=lambda: 0,
        host_total_bytes=1 << 40,
        start=10,
        container_state=lambda: "exited oom_killed=true exit_code=137 restarts=0",
        transport=mock_product("hasura", fails_at=20),
        interval=0.01,
    )
    assert got.failure_mode == "OOM kill"
    assert got.bound_by == "hasura container memory limit"


def test_the_report_has_a_row_a_product_and_a_row_a_step(tmp_path: Path) -> None:
    results = [
        asdict(
            cl.run_probe(
                product,
                f"http://{product}.test/graphql",
                available_rows=10_000,
                work_dir=tmp_path,
                components=lambda: [Quiet()],
                temp_bytes=lambda: 0,
                host_total_bytes=1 << 40,
                start=10,
                transport=mock_product(product, fails_at=40),
                interval=0.01,
            )
        )
        for product in sorted(SHAPES)
    ]
    limits = dict.fromkeys(SHAPES, str(16 * GiB))
    probe = {"facts": {"memory_limit_bytes": limits}, "results": results}
    summary = cl.summary_rows(probe)
    assert len(summary) == 2 + len(SHAPES)
    assert all("16,384.0 MiB" in line and "| 20 /" in line for line in summary[2:])
    assert all("| 40 /" in line and "HTTP 500" in line for line in summary[2:])
    steps = cl.step_rows(probe)
    assert len(steps) == 2 + 3 * len(SHAPES)  # 10 and 20 served, 40 failed


def test_redis_is_reported_apart_from_the_product(tmp_path: Path) -> None:
    class Redis(Quiet):
        name = "redis"

    traffic = iter([cl.RedisTraffic(100, 5), cl.RedisTraffic(164, 7)])
    got = cl.run_probe(
        "provisa",
        "http://provisa.test/graphql",
        available_rows=10,
        work_dir=tmp_path,
        components=lambda: [Quiet(), Redis()],
        temp_bytes=lambda: 0,
        host_total_bytes=1 << 40,
        start=10,
        transport=mock_product("provisa", fails_at=40),
        interval=0.01,
        to_table=True,
        redis_traffic=lambda: next(traffic),
    )
    assert got.steps[0]["redis"] == {"input_bytes": 64, "commands": 2}
    probe = {"facts": {"memory_limit_bytes": {}}, "results": [asdict(got)]}
    rows = cl.redis_rows(probe, "provisa")
    assert len(rows) == 3 and "| 10 |" in rows[2] and "| 64 | 2 |" in rows[2]


def test_a_probe_with_no_redis_beside_it_has_no_redis_table() -> None:
    old = BENCH / "results" / "competitor-limits" / "2026-12-18" / "run1" / "probe.json"
    assert cl.redis_rows(json.loads(old.read_text()), "provisa") == []


def test_added_memory_is_measured_from_the_first_step_to_the_largest_served() -> None:
    # the 2026-12-18 report's figure: 1.16 bytes of anonymous memory for each added answer byte
    old = BENCH / "results" / "competitor-limits" / "2026-12-18" / "run1" / "probe.json"
    assert round(cl.added_anon_per_byte(json.loads(old.read_text()), "provisa"), 2) == 1.16


def test_a_bare_500_is_named_from_the_products_own_log(tmp_path: Path) -> None:
    def bare(request: httpx.Request) -> httpx.Response:
        n = json.loads(request.content).get("variables", {}).get("n")
        if n is None or n < 20:
            return httpx.Response(200, json=answer(SHAPES["postgraphile"], trips(n or 1)))
        return httpx.Response(500, text="Unknown error occurred")

    asked: list[float] = []

    def log(since: float) -> str:
        asked.append(since)
        return "Unexpected error occurred:\nRangeError: Invalid string length"

    got = cl.run_probe(
        "postgraphile",
        "http://g.test/graphql",
        available_rows=10_000,
        work_dir=tmp_path,
        components=lambda: [Quiet()],
        temp_bytes=lambda: 0,
        host_total_bytes=1 << 40,
        start=10,
        product_log=log,
        transport=httpx.MockTransport(bare),
        interval=0.01,
    )
    assert got.failure == "HTTP 500: Unknown error occurred"
    assert got.bound_by == "product: V8 maximum string length"
    assert "RangeError" in got.product_log
    assert len(asked) == 1 and asked[0] > 0


# --------------------------------------------------------------------------------------------
# The stack
# --------------------------------------------------------------------------------------------


def test_every_competitor_gets_the_same_memory_limit_and_no_swap() -> None:
    ports = {"postgresql": 1, **{p: i + 2 for i, p in enumerate(cc.PRODUCTS)}}
    services = cl.compose_services(ports, "16g")["services"]
    competitors = [p for p in cc.PRODUCTS if p != "provisa"]
    assert set(services) == {"postgresql", *competitors}
    for p in competitors:
        assert services[p]["mem_limit"] == services[p]["memswap_limit"] == "16g"
        assert services[p]["ports"][0].startswith(f"127.0.0.1:{ports[p]}:")
    pg = services["postgresql"]
    assert "mem_limit" not in pg
    assert "statement_timeout=0" in pg["command"] and "temp_file_limit=-1" in pg["command"]
    assert all(s["labels"] == {"com.provisa.benchlimits": "1"} for s in services.values())


def test_redis_has_a_whole_core_of_its_own_and_everything_else_the_rest() -> None:
    plan = cl.redis_split([(0, 4), (1, 5), (2, 6), (3, 7)])
    assert plan.services == (3, 7)
    rest = (0, 1, 2, 4, 5, 6)
    assert plan.system == plan.postgresql == plan.product == plan.harness == rest
    with pytest.raises(ValueError, match="2 physical cores"):
        cl.redis_split([(0, 1)])


def test_the_stack_pins_redis_apart_with_its_own_memory_limit() -> None:
    ports = {"postgresql": 1, "redis": 99, **{p: i + 2 for i, p in enumerate(cc.PRODUCTS)}}
    plan = cl.redis_split([(0, 4), (1, 5), (2, 6), (3, 7)])
    services = cl.with_redis(cl.compose_services(ports, "16g"), 99, plan, "8g")["services"]
    redis = services.pop("redis")
    assert (redis["cpuset"], redis["mem_limit"], redis["memswap_limit"]) == ("3,7", "8g", "8g")
    assert redis["ports"] == ["127.0.0.1:99:6379"]
    assert {s["cpuset"] for s in services.values()} == {"0,1,2,4,5,6"}


def test_redis_traffic_is_read_from_info() -> None:
    info = "# Stats\r\ntotal_commands_processed:7\r\ntotal_net_input_bytes:164\r\n"
    assert cl.parse_redis_traffic(info) == cl.RedisTraffic(164, 7)


def test_an_oom_killed_redis_is_named_as_what_bound() -> None:
    use = {"redis": {"oom_kills": 1}}
    bound = cl.bound_by("HTTP 500", "HTTP 500", use, "provisa", GiB)
    assert bound == "redis memory (container OOM kill)"


def test_each_node_server_is_given_its_pool_for_one_request_at_a_time() -> None:
    ports = {"postgresql": 1, **{p: i + 2 for i, p in enumerate(cc.PRODUCTS)}}
    services = cl.compose_services(ports, "16g")["services"]
    for p in ("postgraphile", "apollo"):
        assert services[p]["environment"]["BENCH_POOL_MAX"] == str(cl.NODE_POOL_MAX)
    assert "BENCH_POOL_MAX" not in services["hasura"]["environment"]


def test_constellation_reads_the_benchs_own_copy_of_the_metadata() -> None:
    ports = {"postgresql": 1, **{p: i + 2 for i, p in enumerate(cc.PRODUCTS)}}
    service = cl.compose_services(ports, "16g")["services"]["constellation"]
    (volume,) = service["volumes"]
    root, inside, mode = volume.split(":")
    assert (inside, mode) == ("/metadata", "ro")
    assert (Path(root) / "databases" / "databases.yaml").is_file()


def test_apollo_serves_the_tlc_tables_the_stack_loads() -> None:
    ports = {"postgresql": 1, **{p: i + 2 for i, p in enumerate(cc.PRODUCTS)}}
    services = cl.compose_services(ports, "16g")["services"]
    assert services["apollo"]["environment"]["BENCH_DATASETS"] == "tlc"
