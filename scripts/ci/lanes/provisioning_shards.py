#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: 2a0e22c7-aa67-412e-a36c-946fffa5a226
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The core-provisioning project's shards, packed from measured file times (REQ-1989).

The provisioning job of release 520's UI lane ran past its 7500 s Playwright bound on a slow
runner (run 51126095508: 5189 s green elsewhere, about 1.37 times that there). Playwright's own
--shard deals files by test count, not time, so the job is split here instead: the measured
seconds of each spec file (provisioning-file-seconds.json) are packed largest first into the
least loaded shard, the same packing as the suite's core lane (run_lane.pack).

`provisioning_shards.py K/N OUT` writes OUT, a Playwright test list (one spec file a line,
relative to the config's testDir, e2e/), and prints the option that hands it to Playwright:
shards 1..N-1 run their own files (--test-list); shard N runs every test of the project the
others do not (--test-list-invert), so a spec not yet measured still runs, on the last shard."""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from run_lane import pack  # noqa: E402

SECONDS_FILE = HERE / "provisioning-file-seconds.json"


def measured() -> dict[str, float]:
    return {f: float(s) for f, s in json.loads(SECONDS_FILE.read_text())["seconds"].items()}


def plan(total: int) -> list[list[str]]:
    """The files of each of ``total`` shards, by the measured seconds."""
    seconds = measured()
    return pack(sorted(seconds), seconds, total)


def test_list(shard: int, total: int) -> tuple[str, list[str]]:
    """The Playwright option and the files of its test list for shard ``shard`` of ``total``."""
    if not 1 <= shard <= total or total < 2:
        raise ValueError(f"shard {shard}/{total}: want 1 <= K <= N and N >= 2")
    shards = plan(total)
    if shard < total:
        return "--test-list", shards[shard - 1]
    return "--test-list-invert", sorted(f for s in shards[:-1] for f in s)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or "/" not in argv[0]:
        print("usage: provisioning_shards.py K/N OUT", file=sys.stderr)
        return 2
    shard, total = (int(x) for x in argv[0].split("/", 1))
    option, files = test_list(shard, total)
    out = Path(argv[1])
    out.write_text("".join(f"{f}\n" for f in files))
    print(f"{option}={out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
