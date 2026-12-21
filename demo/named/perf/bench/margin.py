# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a2c61-9d4e-4b17-8e05-6a1c7d2b94e0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The margin of error of a comparison (REQ-2396, amended 2026-12-15).

Provisa's difference from another product on one figure of one case (p50 latency in ms, requests a
second) is the median of Provisa's rounds less the median of the other's. Its 95% interval is a
bootstrap over rounds: each draw picks as many rounds as were played, with replacement, from each
product, and each picked round is one of its own resamples, its requests drawn again with
replacement. The figure of a resampled round:

* p50: the nearest-rank median of the resample, a timed-out request counted as the slowest of all.
  The r-th smallest of n draws from a sorted list is its element at ``floor(n * U)``, U the r-th
  smallest of n uniforms, which is Beta(r, n - r + 1): one draw, exact.
* p95, asked for by name (the direct-path load sweep, REQ-2404): the same, at the nearest rank of
  95%. A round's own p95 is that rank of its requests.
* req/s: the round's requests a second scaled by its mean time over the resample's mean time. Every
  client sends its next request when its answer is in, so requests a second go with the inverse of
  the mean time (Little's law); a timed-out request answered nothing and is no part of it.

The verdict: ahead or behind only when the interval excludes zero; a tie only when it holds zero
and lies within plus or minus 5% of the other product's figure; anything else, and any comparison
of fewer than 3 rounds on either side, is undecided.
"""

# Requirements: REQ-2396

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import fmean, median
from typing import Any

CONFIDENCE = 0.95
MIN_ROUNDS = 3
TIE_SHARE = 0.05
# Draws of the bootstrap over rounds, and resamples of each round's requests they pick from.
DRAWS = 2000
WITHIN = 200
SEED = 2396

AHEAD, BEHIND, TIE, UNDECIDED = "ahead", "behind", "tie", "undecided"
# Whether a lower figure is the better one.
LOWER_IS_BETTER = {"p50": True, "rps": False, "p95": True}
# The figures every comparison reports; p95 is compared only where a caller names it.
FIGURES = ("p50", "rps")
# The share of requests at or under each percentile figure.
QUANTILES = {"p50": 0.5, "p95": 0.95}


@dataclass(frozen=True)
class Round:
    """One round of one product on one case: every request's time in ms, ascending, a timed-out
    one infinite, and the round's own p50 and requests a second."""

    took_ms: tuple[float, ...]
    p50: float
    rps: float

    def figure(self, name: str) -> float:
        if name == "p50":
            return self.p50
        if name == "rps":
            return self.rps
        return nearest_rank(self.took_ms, QUANTILES[name])


def nearest_rank(ordered: Sequence[float], share: float) -> float:
    """The nearest-rank percentile of ascending ``ordered``: the smallest value with at least
    ``share`` of the values at or under it."""
    return ordered[max(1, math.ceil(len(ordered) * share)) - 1]


def round_of(step: Mapping[str, Any]) -> Round:
    """A step of a run as a round: its answers (``took_ms``), its timeouts, p50 and req/s."""
    if "took_ms" not in step:
        raise ValueError(
            "a step without its requests' times (took_ms) has no margin of error: run it again"
        )
    took = tuple(sorted(step["took_ms"])) + (math.inf,) * step["timeouts"]
    if not took:
        raise ValueError("a step in which no request ended has no figure to compare")
    p50 = math.inf if step["p50_ms"] is None else step["p50_ms"]
    return Round(took, p50, step["rps"])


def _rank_resamples(took: Sequence[float], share: float, draw: random.Random) -> list[float]:
    n = len(took)
    rank = max(1, math.ceil(n * share))
    return [took[min(n - 1, int(n * draw.betavariate(rank, n - rank + 1)))] for _ in range(WITHIN)]


def _rps_resamples(held: Round, draw: random.Random) -> list[float]:
    answered = [t for t in held.took_ms if math.isfinite(t)]
    if not answered:
        # every request timed out: none was answered, in any resample, so the rate is the round's 0
        return [held.rps] * WITHIN
    mean = fmean(answered)
    n = len(answered)
    return [held.rps * mean / fmean(draw.choices(answered, k=n)) for _ in range(WITHIN)]


def resamples(held: Round, name: str, draw: random.Random) -> list[float]:
    """``WITHIN`` figures of the round, each of a resample of its requests."""
    if name in QUANTILES:
        return _rank_resamples(held.took_ms, QUANTILES[name], draw)
    return _rps_resamples(held, draw)


def _figure_draws(rounds: Sequence[Round], name: str, draw: random.Random) -> list[float]:
    within = [resamples(r, name, draw) for r in rounds]
    return [
        median(draw.choice(within[draw.randrange(len(within))]) for _ in within)
        for _ in range(DRAWS)
    ]


def _at(ordered: Sequence[float], share: float) -> float:
    return ordered[min(len(ordered) - 1, max(0, math.ceil(share * len(ordered)) - 1))]


@dataclass(frozen=True)
class Margin:
    """Provisa less the other product on one figure: the difference of the medians of the rounds,
    its 95% interval, the other's figure the tie is measured against, the rounds behind it (the
    fewer of either side), and the verdict."""

    point: float
    low: float
    high: float
    other: float
    rounds: int
    verdict: str

    def said(self) -> str:
        return f"{_signed(self.point)} [{_signed(self.low)}, {_signed(self.high)}] {self.verdict}"


def _signed(value: float) -> str:
    if math.isnan(value):
        return "n/a"
    if math.isinf(value):
        return "+inf" if value > 0 else "-inf"
    if abs(value) < 10:
        return f"{value:+.2f}"
    return f"{value:+,.1f}" if abs(value) < 100 else f"{value:+,.0f}"


def verdict(low: float, high: float, other: float, name: str, rounds: int) -> str:
    if rounds < MIN_ROUNDS or math.isnan(low) or math.isnan(high):
        return UNDECIDED
    lower = LOWER_IS_BETTER[name]
    if low > 0:
        return BEHIND if lower else AHEAD
    if high < 0:
        return AHEAD if lower else BEHIND
    bound = TIE_SHARE * abs(other)
    if math.isfinite(other) and -bound <= low and high <= bound:
        return TIE
    return UNDECIDED


def compare(mine: Sequence[Round], other: Sequence[Round], name: str, seed: Any = SEED) -> Margin:
    """Provisa's rounds (``mine``) against the other product's on figure ``name``."""
    if not mine or not other:
        raise ValueError(f"{name}: a comparison needs rounds on both sides")
    draw = random.Random(seed)
    mine_draws = _figure_draws(mine, name, draw)
    other_draws = _figure_draws(other, name, draw)
    differences = [a - b for a, b in zip(mine_draws, other_draws, strict=True)]
    tail = (1 - CONFIDENCE) / 2
    if any(math.isnan(d) for d in differences):  # both past the limit: no difference is known
        low = high = math.nan
    else:
        differences.sort()
        low, high = _at(differences, tail), _at(differences, 1 - tail)
    theirs = median(r.figure(name) for r in other)
    point = median(r.figure(name) for r in mine) - theirs
    rounds = min(len(mine), len(other))
    return Margin(point, low, high, theirs, rounds, verdict(low, high, theirs, name, rounds))
