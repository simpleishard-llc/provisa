# Copyright (c) 2026 Kenneth Stott
# Canary: 7f898174-029a-4381-9164-ae1449875258
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Append a markdown report to the step summary, kept under GitHub's per-step limit.

GitHub refuses a step summary over 1024k and then shows none of it (run 46353107290: 1231k). A
report longer than :data:`LIMIT` bytes is cut at a line boundary and closed with a line saying how
many lines were left out; the whole report stays in the run's artifact.

Usage: step_summary.py <report.md> <summary-file>
"""

from __future__ import annotations

import sys
from pathlib import Path

#: The bytes one report may add to a step summary. GitHub's limit is 1024k per step; a step
#: writes at most one report, and the rest is room for the closing line.
LIMIT = 900 * 1024


def bounded(text: str, limit: int = LIMIT) -> str:
    """``text`` whole when it fits in ``limit`` bytes; else its leading whole lines that fit,
    and a closing line naming how many were left out."""
    if len(text.encode()) <= limit:
        return text
    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    size = 0
    for line in lines:
        size += len(line.encode())
        if size > limit:
            break
        kept.append(line)
    left = len(lines) - len(kept)
    return (
        "".join(kept)
        + f"\n\n_{left} more lines are not shown: the step summary holds {limit // 1024}k. "
        "The whole report is in the run's artifact._\n"
    )


def main(argv: list[str]) -> int:
    report, summary = Path(argv[1]), Path(argv[2])
    with summary.open("a") as out:
        out.write(bounded(report.read_text()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
