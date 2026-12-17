# Copyright (c) 2026 Kenneth Stott
# Canary: 7b3e91c4-58d2-4f0a-a6e3-2c9d14b0f873
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The margin of error of a comparison (REQ-2396, amended 2026-12-15): Provisa's difference from
another product with its 95% interval, bootstrapped over rounds with each round's requests
resampled within it, and the verdict it supports. Synthetic rounds, fixed seeds."""

# Requirements: REQ-2396

from __future__ import annotations

import math
import random
import sys
from pathlib import Path
from typing import Any

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import margin as mg  # noqa: E402


def _step(seed: int, middle: float, spread: float, rps: float, n: int = 400, **more: Any):
    """One round's step: ``n`` answers around ``middle`` ms, its p50 the nearest rank of them."""
    draw = random.Random(seed)
    took = sorted(max(0.001, draw.gauss(middle, spread)) for _ in range(n))
    timeouts = more.pop("timeouts", 0)
    every = took + [math.inf] * timeouts
    p50 = every[max(0, math.ceil(len(every) / 2) - 1)]
    return {
        "took_ms": took,
        "timeouts": timeouts,
        "p50_ms": None if math.isinf(p50) else p50,
        "rps": rps,
    } | more


def _rounds(seed: int, middles: list[float], spread: float, rates: list[float]):
    return [
        mg.round_of(_step(seed + n, m, spread, r)) for n, (m, r) in enumerate(zip(middles, rates))
    ]


def test_clearly_quicker_on_every_round_is_ahead_on_both_figures() -> None:
    mine = _rounds(1, [1.0, 1.02, 0.98], 0.1, [2000, 2020, 1990])
    other = _rounds(10, [2.0, 2.05, 1.95], 0.1, [1000, 990, 1010])
    p50 = mg.compare(mine, other, "p50", seed=7)
    assert p50.verdict == mg.AHEAD
    assert p50.high < 0
    assert p50.point == pytest.approx(mine[1].p50 - other[0].p50, abs=0.2)
    rps = mg.compare(mine, other, "rps", seed=7)
    assert rps.verdict == mg.AHEAD
    assert rps.low > 0


def test_clearly_slower_on_every_round_is_behind_on_both_figures() -> None:
    mine = _rounds(1, [3.0, 3.1, 2.9], 0.1, [500, 510, 490])
    other = _rounds(10, [2.0, 2.05, 1.95], 0.1, [1000, 990, 1010])
    p50 = mg.compare(mine, other, "p50", seed=7)
    assert (p50.verdict, p50.low > 0) == (mg.BEHIND, True)
    rps = mg.compare(mine, other, "rps", seed=7)
    assert (rps.verdict, rps.high < 0) == (mg.BEHIND, True)


def test_a_difference_that_holds_zero_within_five_percent_is_a_tie() -> None:
    mine = _rounds(1, [10.0, 10.02, 9.98], 1.0, [1000, 1002, 998])
    other = _rounds(10, [10.0, 9.99, 10.01], 1.0, [1000, 1001, 999])
    for figure in ("p50", "rps"):
        got = mg.compare(mine, other, figure, seed=7)
        assert got.low <= 0 <= got.high, figure
        assert max(-got.low, got.high) <= 0.05 * got.other, figure
        assert got.verdict == mg.TIE, figure


def test_a_difference_that_holds_zero_but_reaches_past_five_percent_is_undecided() -> None:
    mine = _rounds(1, [8.5, 10.0, 11.5], 1.0, [1180, 1000, 870])
    other = _rounds(10, [10.0, 10.0, 10.0], 1.0, [1000, 1000, 1000])
    for figure in ("p50", "rps"):
        got = mg.compare(mine, other, figure, seed=7)
        assert got.low <= 0 <= got.high, figure
        assert max(-got.low, got.high) > 0.05 * got.other, figure
        assert got.verdict == mg.UNDECIDED, figure


def test_fewer_than_three_rounds_is_undecided_however_clear_the_difference() -> None:
    mine = _rounds(1, [1.0, 1.0], 0.1, [2000, 2000])
    other = _rounds(10, [2.0, 2.0], 0.1, [1000, 1000])
    got = mg.compare(mine, other, "p50", seed=7)
    assert got.high < 0
    assert got.rounds == 2
    assert got.verdict == mg.UNDECIDED


def test_every_request_timed_out_is_behind_a_product_that_answered() -> None:
    late = [mg.round_of(_step(n, 1.0, 0.1, 0.0, n=0, timeouts=8)) for n in range(3)]
    other = _rounds(10, [2.0, 2.0, 2.0], 0.1, [1000, 1000, 1000])
    assert mg.compare(late, other, "p50", seed=7).verdict == mg.BEHIND
    assert mg.compare(other, late, "p50", seed=7).verdict == mg.AHEAD
    assert mg.compare(late, late, "p50", seed=7).verdict == mg.UNDECIDED


def test_the_same_seed_gives_the_same_interval() -> None:
    mine = _rounds(1, [8.5, 10.0, 11.5], 1.0, [1180, 1000, 870])
    other = _rounds(10, [10.0, 10.0, 10.0], 1.0, [1000, 1000, 1000])
    first = mg.compare(mine, other, "p50", seed=3)
    assert mg.compare(mine, other, "p50", seed=3) == first
    assert mg.compare(mine, other, "p50", seed=4) != first


def test_the_interval_is_printed_with_its_verdict() -> None:
    held = mg.Margin(point=-1.0, low=-1.25, high=-0.5, other=2.0, rounds=3, verdict=mg.AHEAD)
    assert held.said() == "-1.00 [-1.25, -0.50] ahead"
    unknown = mg.Margin(math.nan, math.nan, math.nan, math.inf, 3, mg.UNDECIDED)
    assert unknown.said() == "n/a [n/a, n/a] undecided"
    beyond = mg.Margin(-math.inf, -math.inf, -math.inf, math.inf, 3, mg.AHEAD)
    assert beyond.said() == "-inf [-inf, -inf] ahead"


def test_a_step_without_its_requests_is_refused() -> None:
    step = _step(1, 1.0, 0.1, 100)
    del step["took_ms"]
    with pytest.raises(ValueError, match="took_ms"):
        mg.round_of(step)
