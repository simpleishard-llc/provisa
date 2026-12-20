# Copyright (c) 2026 Kenneth Stott
# Canary: 8204da91-28af-45d3-945b-b831f0af65a5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The direct-path load sweep's pieces that need no stack (REQ-2396 claim 2, REQ-2404): the offered
rates per Provisa core, the connections that carry them, the open-loop schedule, one client's
requests timed from their scheduled arrival, each step's figures, the added time per rate with its
interval, and the highest rate per core at which the claim holds."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import math
import queue
import random
import sys
import time
from pathlib import Path
from typing import Any

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import engine_bench as eb  # noqa: E402
import load_sweep as ls  # noqa: E402
import margin as mg  # noqa: E402
import routing_bench as rb  # noqa: E402

# ---- the rates and the connections


def test_the_rates_are_per_provisa_core() -> None:
    assert ls.RATES_PER_CORE == (50, 100, 200, 300, 400, 500, 600)
    assert ls.offered_rates(ls.RATES_PER_CORE, 2) == [100, 200, 400, 600, 800, 1000, 1200]
    assert ls.offered_rates((50, 600), 4) == [200, 2400]


def test_every_worker_gets_a_connection_and_no_connection_carries_more_than_its_share() -> None:
    assert ls.connections_for(100, workers=4) == 4
    assert ls.connections_for(1200, workers=4) == 12
    assert ls.connections_for(1250, workers=4) == 13
    assert ls.connections_for(2400, workers=8) == 24


def test_the_clients_together_send_at_the_rate_evenly_spaced() -> None:
    rate, connections = 400.0, 4
    times = sorted(
        t for c in range(connections) for t in ls.client_schedule(10.0, rate, connections, c, 11.0)
    )
    assert len(times) == 400
    gaps = {round(b - a, 9) for a, b in zip(times, times[1:])}
    assert gaps == {round(1 / rate, 9)}


# ---- one client


class _Session:
    """A session whose third request takes ``stall_s``; every other one answers at once."""

    def __init__(self, stall_s: float) -> None:
        self.calls = 0
        self.stall_s = stall_s

    def rows(self, sql: str) -> list[tuple[int]]:
        self.calls += 1
        if self.calls == 3:
            time.sleep(self.stall_s)
        return [(1,)]

    def close(self) -> None:
        pass


def test_a_request_held_up_behind_a_slow_answer_is_timed_from_its_scheduled_arrival() -> None:
    """Open loop: the request after a 30 ms answer was due 5 ms after it began; its time counts the
    wait, so a slow server shows as latency, not as a lower rate."""
    out: queue.Queue[dict[str, Any]] = queue.Queue()
    session = _Session(0.030)
    start = time.time() + 0.05
    ls.client(
        lambda: session,
        "select 1",
        start_at=start,
        warm_s=0.0,
        window_s=0.1,
        rate=200.0,
        connections=1,
        index=0,
        out=out,
    )
    part = out.get_nowait()
    assert part["errors"] == 0
    assert part["sent"] == 20  # every arrival of the window was sent, late ones included
    assert len(part["took_ms"]) == 20
    assert max(part["took_ms"]) >= 25.0  # the stalled one
    assert sorted(part["took_ms"])[-2] >= 20.0  # the one due 5 ms into the stall waited for it
    assert part["lag_ms_max"] >= 20.0


class _Clock:
    """A clock that moves only when slept on: ``perf_counter`` starts at ``base``, so the schedule's
    boundaries are compared at that magnitude, and no test reads the machine's clock or load."""

    def __init__(self, base: float) -> None:
        self.now = base

    def perf_counter(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def process_time(self) -> float:
        return 0.0


@pytest.mark.parametrize("base", [0.0, 1000.0, 833968.9719380072, 1.7e9])
def test_warm_up_requests_are_sent_on_the_schedule_and_not_timed(
    base: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At 200 a second, 50 ms of warm-up holds 10 arrivals and the 50 ms window the next 10, whatever
    the clock reads: the arrival due at the window's end belongs to no step, even where the clock's
    magnitude rounds ``start + 0.1`` below ``start + 0.05 + 0.05`` (base 833968.97...)."""
    clock = _Clock(base)
    monkeypatch.setattr(ls, "time", clock)
    out: queue.Queue[dict[str, Any]] = queue.Queue()
    ls.client(
        lambda: _Session(0.0),
        "select 1",
        start_at=clock.time() + 0.05,
        warm_s=0.05,
        window_s=0.05,
        rate=200.0,
        connections=1,
        index=0,
        out=out,
    )
    part = out.get_nowait()
    assert part["warm"] == 10
    assert part["sent"] == 10


def test_a_client_that_cannot_connect_reports_why() -> None:
    def refuse() -> Any:
        raise OSError("connection refused")

    out: queue.Queue[dict[str, Any]] = queue.Queue()
    ls.client(
        refuse,
        "select 1",
        start_at=time.time(),
        warm_s=0.0,
        window_s=0.01,
        rate=100.0,
        connections=1,
        index=0,
        out=out,
    )
    part = out.get_nowait()
    assert part["first_error"] == "connect: connection refused"
    assert part["took_ms"] == [] and part["errors"] == 1


# ---- a step's figures


def test_a_step_reports_nearest_rank_percentiles_the_rate_and_provisa_cpu() -> None:
    took = [float(i) for i in range(1, 101)]
    fig = ls.step_figures(
        took, sent=100, errors=0, window_s=0.5, cpu_s={"provisa": 0.08, "sales": 0.02}, cpus=4
    )
    assert fig["p50_ms"] == 50.0
    assert fig["p95_ms"] == 95.0
    assert fig["achieved_rps"] == 200.0
    assert fig["provisa_cpu_ms"] == pytest.approx(0.8)
    assert fig["provisa_cores_busy"] == pytest.approx(0.16)
    assert fig["provisa_utilisation"] == pytest.approx(0.04)


def test_a_step_in_which_nothing_answered_has_no_percentiles() -> None:
    fig = ls.step_figures([], sent=5, errors=5, window_s=1.0, cpu_s={"provisa": 0.0}, cpus=2)
    assert fig["p50_ms"] is None and fig["p95_ms"] is None


# ---- the sweep's rows and the rate the claim holds to


def _step(arm: str, per_core: int, round_: int, middle: float, seed: int) -> dict[str, Any]:
    draw = random.Random(seed)
    took = sorted(max(0.01, draw.gauss(middle, 0.05)) for _ in range(400))
    cpu = 0.4 if arm == rb.PROVISA else 0.0
    return {
        "arm": arm,
        "rate_per_core": per_core,
        "rate": per_core * 2,
        "round": round_,
        "took_ms": took,
        "lag_ms_max": 0.2,
        "connections": 4,
        **ls.step_figures(
            took, sent=400, errors=0, window_s=1.0, cpu_s={"provisa": cpu, "sales": 0.1}, cpus=4
        ),
    }


def _result(added_by_rate: dict[int, float]) -> dict[str, Any]:
    steps = []
    seed = 0
    for round_ in range(3):
        for per_core, extra in added_by_rate.items():
            for arm, middle in ((rb.SOURCE, 0.12), (rb.PROVISA, 0.12 + extra)):
                seed += 1
                steps.append(_step(arm, per_core, round_, middle, seed))
    return {
        "settings": {
            "provisa_cores": 2,
            "provisa_cpus": 4,
            "workers": 4,
            "rates_per_core": list(added_by_rate),
            "rounds": 3,
            "query": "S1",
        },
        "steps": steps,
    }


def test_each_rate_carries_both_arms_and_the_added_time_with_its_interval() -> None:
    rows = ls.rate_rows(_result({50: 0.8, 100: 0.9}))
    assert [r["rate_per_core"] for r in rows] == [50, 100]
    first = rows[0]
    assert first["rate"] == 100
    assert first["source"]["p50_ms"] == pytest.approx(0.12, abs=0.02)
    assert first["provisa"]["p50_ms"] == pytest.approx(0.92, abs=0.02)
    added = first["added_p50"]
    assert isinstance(added, mg.Margin)
    assert added.point == pytest.approx(0.8, abs=0.02)
    assert added.low < added.point < added.high
    assert added.verdict == mg.BEHIND
    assert first["added_p95"].point == pytest.approx(0.8, abs=0.05)
    assert first["provisa"]["provisa_cpu_ms"] == pytest.approx(1.0)
    assert first["provisa"]["provisa_utilisation"] == pytest.approx(0.1)


def test_the_claim_holds_up_to_the_last_rate_before_the_first_that_breaks_it() -> None:
    rows = ls.rate_rows(_result({50: 0.8, 100: 0.85, 200: 0.95, 300: 1.4, 400: 0.9}))
    held = ls.highest_rate(rows)
    assert held["rate_per_core"] == 200
    assert held["broken_at"] == 300
    assert held["broken_by"] == "p50"


def test_a_p95_past_its_limit_breaks_the_claim_too() -> None:
    rows = ls.rate_rows(_result({50: 0.5, 100: 0.6}))
    rows[1]["added_p95"] = mg.Margin(2.3, 2.1, 2.5, 0.2, 3, mg.BEHIND)
    held = ls.highest_rate(rows)
    assert held["rate_per_core"] == 50
    assert held["broken_by"] == "p95"


def test_a_claim_broken_at_the_lowest_rate_holds_at_no_rate() -> None:
    rows = ls.rate_rows(_result({50: 1.3, 100: 1.4}))
    held = ls.highest_rate(rows)
    assert held["rate_per_core"] is None
    assert held["broken_at"] == 50


def test_a_claim_unbroken_over_the_sweep_holds_at_its_highest_rate() -> None:
    rows = ls.rate_rows(_result({50: 0.5, 100: 0.6}))
    held = ls.highest_rate(rows)
    assert held == {"rate_per_core": 100, "broken_at": None, "broken_by": None}


def test_the_interval_reading_needs_the_whole_interval_under_the_limit() -> None:
    rows = ls.rate_rows(_result({50: 0.5, 100: 0.6}))
    rows[1]["added_p50"] = mg.Margin(0.95, 0.85, 1.05, 0.12, 3, mg.BEHIND)
    assert ls.highest_rate(rows)["rate_per_core"] == 100
    assert ls.highest_rate(rows, bound="high")["rate_per_core"] == 50


def test_the_tables_name_each_core_count_and_the_rate_the_claim_holds_to() -> None:
    text = "\n".join(ls.tables([_result({50: 0.8, 100: 1.4})]))
    assert "2 cores" in text
    assert "| 50 | 100 |" in text
    assert "highest rate a core: 50" in text


# ---- the multi-worker Provisa server


def test_provisa_runs_one_worker_a_cpu_sharing_its_ports(tmp_path: Path) -> None:
    env = eb.server_worker_env(4, 8123, tmp_path / "sup.sock")
    assert env["UVICORN_WORKERS"] == env["PROVISA_WORKERS"] == "4"
    assert env["PROVISA_HTTP_LISTEN"] == "127.0.0.1:8123"
    assert env["UVICORN_UDS"] == str(tmp_path / "sup.sock")
    assert env["PROVISA_LAUNCH_ID"]


# ---- the margin of a tail


def test_margin_compares_the_p95_beside_the_p50() -> None:
    def rounds(middle: float, tail: float, seed: int) -> list[mg.Round]:
        out = []
        for n in range(3):
            draw = random.Random(seed + n)
            took = sorted(
                [max(0.01, draw.gauss(middle, 0.02)) for _ in range(400)]
                + [tail + draw.random() * 0.1 for _ in range(100)]
            )  # the p95 (rank 475 of 500) well inside the tail
            p50 = took[math.ceil(len(took) / 2) - 1]
            out.append(mg.round_of({"took_ms": took, "timeouts": 0, "p50_ms": p50, "rps": 1.0}))
        return out

    mine, theirs = rounds(1.0, 3.0, 1), rounds(1.0, 1.2, 50)
    assert mine[0].figure("p95") == mine[0].took_ms[math.ceil(0.95 * len(mine[0].took_ms)) - 1]
    tail = mg.compare(mine, theirs, "p95")
    assert tail.verdict == mg.BEHIND
    assert tail.low > 1.0
    assert mg.FIGURES == ("p50", "rps")
