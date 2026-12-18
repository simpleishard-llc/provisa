# Copyright (c) 2026 Kenneth Stott
# Canary: 92c4e7a1-5d08-4b3f-8e61-0a7f2d9c53b4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The postgres_fdw fetch size sweep (REQ-2404): the order sizes are played in, each size's totals,
the size chosen, and its tables. Synthetic runs."""

# Requirements: REQ-2404

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import fetch_size_sweep as fs  # noqa: E402


def _result(seconds: dict[int, list[float]], failed: tuple[int, ...] = ()) -> dict[str, Any]:
    """Two queries a size and round, each taking half the round's total; ``failed`` queries fail
    in the first size's first round."""
    runs = []
    for size, rounds in seconds.items():
        for round_, total in enumerate(rounds):
            for query in (2, 3, *failed):
                error = "TimeoutError" if query in failed and round_ == 0 else None
                runs.append(
                    {
                        "size": size,
                        "round": round_,
                        "query": query,
                        "seconds": total / 2,
                        "error": error,
                    }
                )
    passes = [
        {"size": size, "round": r, "fetches": {"sales": size // 10, "supply": size // 10}}
        for size, rounds in seconds.items()
        for r in range(len(rounds))
    ]
    return {"runs": runs, "passes": passes}


def test_each_round_plays_the_sizes_in_a_rotated_order():
    assert [fs.round_order([1, 2, 3], r) for r in range(4)] == [
        [1, 2, 3],
        [2, 3, 1],
        [3, 1, 2],
        [1, 2, 3],
    ]


def test_a_size_s_total_is_over_the_queries_every_size_finished():
    result = _result({100: [10.0, 12.0], 1000: [4.0, 5.0]}, failed=(9,))
    assert fs.totals(result) == {100: [10.0, 12.0], 1000: [4.0, 5.0]}


def test_the_smallest_size_within_the_tie_share_of_the_fastest_is_chosen():
    sums = {100: [30.0, 31.0, 29.0], 1000: [10.4, 10.3, 10.5], 10000: [10.0, 10.1, 9.9]}
    assert fs.choose(sums) == 1000  # 10.4 is within 5% of 10.0


def test_a_size_past_the_tie_share_is_not_chosen():
    sums = {100: [30.0, 31.0, 29.0], 1000: [12.0, 12.1, 11.9], 10000: [10.0, 10.1, 9.9]}
    assert fs.choose(sums) == 10000


def test_the_geometric_mean_ratio_and_the_fetch_counts():
    result = _result({100: [10.0, 10.0, 10.0], 1000: [5.0, 5.0, 5.0]})
    assert round(fs.geomean_ratio(result, 1000, 100), 6) == 0.5
    assert fs.fetches(result) == {100: 20, 1000: 200}


def test_the_table_marks_the_chosen_size():
    result = _result({100: [20.0, 21.0, 19.0], 1000: [10.0, 10.2, 9.8]})
    lines = fs.tables(result)
    assert lines[0].startswith("| Rows a fetch |")
    chosen = next(line for line in lines if line.startswith("| 1,000 (chosen) | 10.0 "))
    assert "| 0.50 |" in chosen
    row_100 = next(line for line in lines if line.startswith("| 100 |"))
    assert "behind |" in row_100 and "| 1.00 |" in row_100
