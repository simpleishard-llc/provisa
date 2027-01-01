# Copyright (c) 2026 Kenneth Stott
# Canary: dc3ab470-6ea7-4e24-8008-722077a44033
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""One arm's result as counts alone: nothing of a question, its SQL or a transcript is kept."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


def report(output: Path, unified: Path) -> dict:
    details = json.loads((unified / "summary_ex_acc.json").read_text())["details"]
    calls: Counter[str] = Counter()
    capped = 0
    for trace in output.glob("*/trace.jsonl"):
        text = trace.read_text()
        calls["execute_sql"] += text.count('"name": "mcp__beaver__execute_sql"')
        calls["provisa"] += text.count('"name": "mcp__provisa__')
        capped += "error_max_budget_usd" in text
    return {
        "questions": len(details),
        "right": sum(d["match"] for d in details),
        "gold_empty": sum(d["gold_empty"] for d in details),
        "sql_failed": sum(bool(d["pred_error"]) for d in details),
        "no_sql": sum(not p.read_text().strip() for p in (unified / "generated").glob("*.sql")),
        "stopped_at_spending_cap": capped,
        "tool_calls": dict(calls),
        "cost_usd": json.loads((output / "cost_summary.json").read_text())["llm"]["cost_usd"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--unified", type=Path, required=True)
    parser.add_argument("--record", type=Path, required=True)
    args = parser.parse_args()
    counts = {"arm": args.arm, **report(args.output, args.unified)}
    args.record.write_text(json.dumps(counts) + "\n")


if __name__ == "__main__":
    main()
