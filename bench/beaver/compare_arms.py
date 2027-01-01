# Copyright (c) 2026 Kenneth Stott
# Canary: 2f866355-b67f-45a9-b46d-5a2802ccbb6b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Compares two arms of the trial on the same questions (PROTOCOL.md).

    python compare_arms.py --base raw/summary_ex_acc.json ... --other derived/summary_ex_acc.json ...

Give each arm its four datasets' summaries, in one order. The arms answer the same questions, so
what counts is the questions only one of them got right (McNemar's exact test).
"""

from __future__ import annotations

import argparse
import json
from math import comb
from pathlib import Path

#: What the protocol calls a clear improvement: both, decided before any result.
CLEAR_POINTS = 10.0
CLEAR_P = 0.05


def scores(summaries: list[dict]) -> dict[tuple[int, str], bool]:
    """Each question's score, by its dataset's place and its file. A gold result that is empty is
    refused: the scorer would call a failed answer right."""
    found = {}
    for place, summary in enumerate(summaries):
        for row in summary["details"]:
            if row["gold_empty"]:
                raise ValueError(f"{row['file']}: its gold result is empty, it cannot be scored")
            found[place, row["file"]] = bool(row["match"])
    return found


def compare(base: dict, other: dict) -> dict:
    if base.keys() != other.keys():
        raise ValueError(
            f"the arms answered different questions: {sorted(base.keys() ^ other.keys())}"
        )
    only_base = sum(base[q] and not other[q] for q in base)
    only_other = sum(other[q] and not base[q] for q in base)
    differ = only_base + only_other
    tail = sum(comb(differ, k) for k in range(min(only_base, only_other) + 1))
    p = min(1.0, 2 * tail / 2**differ)
    gain = 100 * (only_other - only_base) / len(base)
    return {
        "questions": len(base),
        "base_right": sum(base.values()),
        "other_right": sum(other.values()),
        "only_base_right": only_base,
        "only_other_right": only_other,
        "gain_points": gain,
        "p": p,
        "clear_improvement": gain >= CLEAR_POINTS and p < CLEAR_P,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, nargs="+", required=True)
    parser.add_argument("--other", type=Path, nargs="+", required=True)
    args = parser.parse_args()
    base, other = (
        scores([json.loads(p.read_text()) for p in arm]) for arm in (args.base, args.other)
    )
    print(json.dumps(compare(base, other), indent=2))


if __name__ == "__main__":
    main()
