# Copyright (c) 2026 Kenneth Stott
# Canary: 3c02ee79-8476-4cd8-ba56-e21e6ab110cb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Where Provisa is slower than Hasura, and whether each place has been traced (REQ-2404, as
amended 2026-12-13).

A case is one form at one size, client count and role, with its values as variables or in the
text. It is slower when its p50 is higher or its requests a second are fewer. ``cases`` finds them
in a nested run's results (nested_bench.py) and ``earlier`` in a run of competitor_timing.py, so
the slower cases of 2026-12-13 are traced too.

``check`` lists every one with its breakdown (nested_paths.py), and names those that have none::

    python nested_slower.py RESULT_DIR --earlier results/competitor-timing/2026-12-13/lean

It exits 1 while one is missing: a run with a slower case nobody has looked into is not complete.
An earlier case that is no longer slower when it is measured again needs no breakdown.
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import nested_paths as np

# The parts whose steps are cases. Scaling's are the same forms on other CPUs.
TABLES = ("lean", "restricted", "audited")
CARRIED = "carried"
MIX = "mix"


@dataclass(frozen=True, order=True)
class Key:
    """What names a case in every file."""

    setup: str
    form: str
    values_in: str  # "variables" or "text"; "cached" or "uncached" for an earlier run's
    clients: int

    def said(self) -> str:
        return f"{self.setup}, {self.form} ({self.values_in}), {self.clients} clients"


@dataclass(frozen=True)
class Case:
    key: Key
    provisa_ms: float
    hasura_ms: float
    provisa_rps: float
    hasura_rps: float
    failed: str | None = None  # what Provisa says instead of an answer

    @property
    def slower(self) -> bool:
        return (
            self.failed is not None
            or self.provisa_ms > self.hasura_ms
            or self.provisa_rps < self.hasura_rps
        )

    @property
    def times(self) -> float:
        """How many times Hasura's the worse of the two figures is."""
        if self.failed is not None:
            return math.inf
        return max(self.provisa_ms / self.hasura_ms, self.hasura_rps / self.provisa_rps)


def key_of(row: Mapping[str, Any]) -> Key:
    return Key(row["setup"], row["form"], row["values_in"], row["clients"])


def failed_at(key: Key, by: Mapping[Key, Mapping[str, Mapping[str, Any]]]) -> bool:
    """Whether Provisa failed this form, which is then listed once, at one client."""
    alone = by.get(Key(key.setup, key.form, key.values_in, 1), {})
    return "failed" in alone.get("provisa", {})


def compared(steps: Iterable[Mapping[str, Any]]) -> list[Case]:
    """Every step both products played, side by side. One without the other is an error."""
    by: dict[Key, dict[str, Mapping[str, Any]]] = {}
    for s in steps:
        by.setdefault(key_of(s), {})[s["product"]] = s
    out = []
    for key, pair in by.items():
        if "failed" in pair.get("hasura", {}) or set(pair) == {"hasura"} and failed_at(key, by):
            continue  # nothing to set beside it
        if set(pair) != {"provisa", "hasura"}:
            raise ValueError(f"{key.said()}: measured on {sorted(pair)} alone")
        p, h = pair["provisa"], pair["hasura"]
        if "failed" in p:
            out.append(Case(key, math.inf, h["p50_ms"], 0.0, h["rps"], p["failed"]))
            continue
        out.append(Case(key, p["p50_ms"], h["p50_ms"], p["rps"], h["rps"]))
    return out


def part(directory: Path, name: str) -> dict[str, Any] | None:
    """One part's results, None when the run did not play it."""
    path = directory / f"nested-{name}.json"
    return json.loads(path.read_text()) if path.exists() else None


def cases(directory: Path, names: Sequence[str] = TABLES) -> list[Case]:
    """Every case of a nested run."""
    parts = [p for p in (part(directory, name) for name in names) if p is not None]
    if not parts:
        raise ValueError(f"{directory} holds no result of a nested run")
    return compared(s for p in parts for s in p["steps"])


def earlier(timing: Mapping[str, Any]) -> list[Case]:
    """The cases of a competitor_timing.py run. Hasura's edition under test has no response
    cache, so Provisa's cached reads are beside Hasura's uncached ones, as that report has them."""
    steps = {
        (r["form"], r["product"], r["mode"], s["concurrency"]): s
        for r in timing["throughput"]
        if isinstance(r["steps"], list)  # else the product has no such mode
        for s in r["steps"]
        if s["p50_ms"] is not None
    }
    out = []
    for (form, product, mode, clients), p in steps.items():
        h = steps.get((form, "hasura", "uncached", clients))
        if product == "provisa" and h is not None:
            key = Key(CARRIED, form, mode, clients)
            out.append(Case(key, p["p50_ms"], h["p50_ms"], p["rps"], h["rps"]))
    return out


def worst_first(found: Iterable[Case]) -> list[Case]:
    return sorted((c for c in found if c.slower), key=lambda c: -c.times)


@dataclass(frozen=True)
class Traced:
    case: Case
    breakdown: Mapping[str, Any] | None
    now: Case | None  # an earlier run's case, measured again

    @property
    def lacking(self) -> list[str]:
        """What is missing before the case counts as looked into."""
        if self.now is not None and not self.now.slower:
            return []
        if self.breakdown is None:
            return ["no breakdown"]
        return np.missing(self.breakdown["steps"])


def breakdowns(directory: Path) -> list[dict[str, Any]]:
    paths = part(directory, "paths")
    return [np.settled(r, MIX) for r in paths["rows"]] if paths else []


def traced(directory: Path, earlier_cases: Iterable[Case] = ()) -> list[Traced]:
    """Every slower case of the run, then those of an earlier one, each with its breakdown."""
    held = {key_of(r): r for r in breakdowns(directory)}
    again = part(directory, CARRIED)
    now = {c.key: c for c in compared(again["steps"])} if again else {}
    out = [Traced(c, held.get(c.key), None) for c in worst_first(cases(directory))]
    out += [Traced(c, held.get(c.key), now.get(c.key)) for c in worst_first(earlier_cases)]
    return out


def line(t: Traced) -> str:
    c = t.case
    figures = (
        f"FAILS ({c.failed[:120]}), Hasura's p50 {c.hasura_ms:.2f} ms"
        if c.failed
        else f"p50 {c.provisa_ms:.2f} ms to {c.hasura_ms:.2f}, "
        f"{c.provisa_rps:.0f}/s to {c.hasura_rps:.0f}"
    )
    if t.lacking:
        return f"MISSING  {c.key.said()}: {figures}: {'; '.join(t.lacking)}"
    if t.now is not None and not t.now.slower:
        return (
            f"resolved {c.key.said()}: {figures} then; now p50 {t.now.provisa_ms:.2f} ms to "
            f"{t.now.hasura_ms:.2f}, {t.now.provisa_rps:.0f}/s to {t.now.hasura_rps:.0f}"
        )
    assert t.breakdown is not None
    steps = sorted(t.breakdown["steps"], key=lambda s: -s["ms"])[:3]
    most = ", ".join(f"{s['step']} {s['ms']:.2f} ms" for s in steps)
    return f"traced   {c.key.said()}: {figures}: {most}"


def read_earlier(paths: Iterable[str]) -> list[Case]:
    out: list[Case] = []
    for p in paths:
        at = Path(p)
        out += earlier(json.loads((at / "timing.json" if at.is_dir() else at).read_text()))
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The cases in which Provisa is the slower.")
    parser.add_argument("results", help="the directory of a nested run")
    parser.add_argument("--earlier", nargs="*", default=[], help="runs of competitor_timing.py")
    args = parser.parse_args(argv)
    found = traced(Path(args.results), read_earlier(args.earlier))
    for t in found:
        print(line(t))
    lacking = [t for t in found if t.lacking]
    print(f"{len(found)} slower cases, {len(lacking)} without a complete breakdown")
    return 1 if lacking else 0


if __name__ == "__main__":
    sys.exit(main())
