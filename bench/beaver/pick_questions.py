# Copyright (c) 2026 Kenneth Stott
# Canary: 0e6f0504-643e-4c71-a0c9-04974c595bd3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Picks the trial's questions, before any arm runs (PROTOCOL.md).

    python pick_questions.py --beaver <checkout of beaverbench/beaver, its data downloaded>

BEAVER's scorer calls two empty results a match, and a query that fails counts as empty. So a question
whose gold query fails or returns nothing would score a failed answer as right: those are left out here.
Writes each dataset's 25 questions over its dev_sampled.json, five more for smoke runs to
dev_smoke.json, and what was left out and why to picked.json.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

DATASETS = ("dw", "dw_real", "nova", "neutron")
PER_DATASET = 25
SMOKE = 5
SEED = 20261228


def pick(questions: list[dict], why_not: Callable[[dict], str | None]) -> dict[str, Any]:
    """The trial's questions, then the smoke ones, in one seeded order; ``why_not`` says why a
    question cannot be scored, or None. Too few that can is an error, never a smaller trial."""
    order = sorted(questions, key=lambda q: q["id"])
    random.Random(SEED).shuffle(order)
    kept: list[dict] = []
    left_out: dict[str, str] = {}
    for q in order:
        if len(kept) == PER_DATASET + SMOKE:
            break
        reason = why_not(q)
        if reason is None:
            kept.append(q)
        else:
            left_out[q["id"]] = reason
    if len(kept) < PER_DATASET + SMOKE:
        raise ValueError(f"only {len(kept)} questions can be scored")
    return {"trial": kept[:PER_DATASET], "smoke": kept[PER_DATASET:], "left_out": left_out}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--beaver", type=Path, required=True)
    parser.add_argument("--dataset", choices=DATASETS, action="append", help="default: all four")
    args = parser.parse_args()
    beaver = args.beaver.resolve()
    sys.path.insert(0, str(beaver / "eval"))
    from dotenv import load_dotenv
    from utils.ex_acc import execute_sql_with_timeout, get_mysql_credentials

    load_dotenv(beaver / ".env")
    picked = {}
    for dataset in args.dataset or DATASETS:
        creds = get_mysql_credentials(dataset)

        def why_not(q: dict, creds: Any = creds) -> str | None:
            rows, error = execute_sql_with_timeout(q["sql"], creds)
            if rows is None:
                return f"gold query fails: {error}"
            return "gold query returns nothing" if rows.empty else None

        folder = beaver / "data" / dataset
        chosen = pick(json.loads((folder / "dev.json").read_text()), why_not)
        (folder / "dev_sampled.json").write_text(json.dumps(chosen["trial"], indent=2))
        (folder / "dev_smoke.json").write_text(json.dumps(chosen["smoke"], indent=2))
        picked[dataset] = {
            "trial": [q["id"] for q in chosen["trial"]],
            "smoke": [q["id"] for q in chosen["smoke"]],
            "left_out": chosen["left_out"],
        }
    Path(beaver / "data" / "picked.json").write_text(json.dumps(picked, indent=2))


if __name__ == "__main__":
    main()
