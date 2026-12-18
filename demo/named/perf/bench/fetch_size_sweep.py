# Copyright (c) 2026 Kenneth Stott
# Canary: 3b8f0d62-71c4-4e9a-a5d3-c26e8f19b047
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The rows postgres_fdw fetches a round trip, measured on the PostgreSQL engine (REQ-2404).

On the stack of ``engine_bench.py`` (two live PostgreSQL sources holding TPC-H, the PostgreSQL
engine on cores of its own, Provisa beside it; Trino's containers frozen), each size in ``--sizes``
is played in turn: Provisa's server is started again with ``engine.pg_fdw_fetch_size`` set to it
(its environment variable), every foreign server is read back to hold that size, every query that
reads both sources is run once to compile it, then once timed. Each round plays the sizes in a
rotated order. It records each query's time, the CPU each part used, and the statements each
source ran (pg_stat_statements: how many FETCH round trips).

The size chosen is the smallest whose median total time over the rounds is within ``TIE_SHARE`` of
the fastest size's: past it, a larger size holds more rows in memory a scan for no time won.

    PYTHONPATH=.:demo/named/perf/bench .venv/bin/python demo/named/perf/bench/fetch_size_sweep.py \
        run --out ~/out/fetch-sweep --scale 1
    ... fetch_size_sweep.py tables ~/out/fetch-sweep/fetch-sweep.json
"""

# Requirements: REQ-2404, REQ-2396

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ENV = "PROVISA_ENGINE_PG_FDW_FETCH_SIZE"
SIZES = (100, 1000, 10000, 100000)
ROUNDS = 3
TIMEOUT_S = 120.0
# Within this share of the fastest size's median total, a size is as fast.
TIE_SHARE = 0.05
# Q20 and Q21 did not finish in 300 s on the PostgreSQL engine at 100 rows a fetch (2026-12-16);
# the full comparison runs them, the sweep leaves them out so a round fits.
LEFT_OUT = (20, 21)


def round_order(sizes: Sequence[int], round_: int) -> list[int]:
    """The sizes rotated by the round, so no size always goes first."""
    k = round_ % len(sizes)
    return [*sizes[k:], *sizes[:k]]


def totals(result: Mapping[str, Any]) -> dict[int, list[float]]:
    """Each size's total time a round over the queries every size and round finished."""
    runs = result["runs"]
    failed = {r["query"] for r in runs if r["error"] is not None}
    out: dict[int, dict[int, float]] = {}
    for r in runs:
        if r["query"] not in failed:
            by_round = out.setdefault(r["size"], {})
            by_round[r["round"]] = by_round.get(r["round"], 0.0) + r["seconds"]
    return {size: [s for _, s in sorted(rounds.items())] for size, rounds in sorted(out.items())}


def choose(sums: Mapping[int, Sequence[float]]) -> int:
    """The smallest size whose median total is within ``TIE_SHARE`` of the fastest median."""
    medians = {size: statistics.median(s) for size, s in sums.items()}
    best = min(medians.values())
    return min(size for size, m in medians.items() if m <= best * (1 + TIE_SHARE))


def geomean_ratio(result: Mapping[str, Any], size: int, base: int) -> float:
    """The geometric mean over the queries of ``size``'s median time over ``base``'s."""
    by: dict[tuple[int, int], list[float]] = {}
    failed = {r["query"] for r in result["runs"] if r["error"] is not None}
    for r in result["runs"]:
        if r["query"] not in failed:
            by.setdefault((r["size"], r["query"]), []).append(r["seconds"])
    queries = sorted({q for s, q in by if s == size} & {q for s, q in by if s == base})
    logs = [
        math.log(statistics.median(by[(size, q)]) / statistics.median(by[(base, q)]))
        for q in queries
    ]
    return math.exp(statistics.fmean(logs))


def fetches(result: Mapping[str, Any]) -> dict[int, int]:
    """Each size's FETCH statements the sources ran in its timed passes, a round (the median)."""
    out: dict[int, list[int]] = {}
    for p in result["passes"]:
        out.setdefault(p["size"], []).append(sum(p["fetches"].values()))
    return {size: int(statistics.median(c)) for size, c in sorted(out.items())}


def tables(result: Mapping[str, Any]) -> list[str]:
    import margin as mg

    sums = totals(result)
    chosen = choose(sums)
    calls = fetches(result)
    base = min(sums)
    lines = [
        "| Rows a fetch | Total s a round, median (range) | Less the chosen size, ms [95%] | "
        f"Geometric mean of time over {base} rows | FETCH statements a round |",
        "|---|---|---|---|---|",
    ]
    chosen_rounds = [mg.Round((s * 1000,), s * 1000, 1 / s) for s in sums[chosen]]
    for size, s in sums.items():
        rounds = [mg.Round((t * 1000,), t * 1000, 1 / t) for t in s]
        diff = "-" if size == chosen else mg.compare(rounds, chosen_rounds, "p50").said()
        lines.append(
            f"| {size:,}{' (chosen)' if size == chosen else ''} | {statistics.median(s):.1f} "
            f"({min(s):.1f} to {max(s):.1f}) | {diff} | "
            f"{geomean_ratio(result, size, base):.2f} | {calls.get(size, 0):,} |"
        )
    return lines


def _fetch_calls(stack: Any) -> dict[str, int]:
    """The FETCH statements each source ran since its reset (pg_stat_statements)."""
    import psycopg
    import tpch_queries as tq

    out = {}
    for source in tq.SOURCES:
        with psycopg.connect(stack.source_dsn(source), autocommit=True) as conn:
            row = conn.execute(
                "SELECT coalesce(sum(calls), 0) FROM pg_stat_statements "
                "WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database()) "
                "AND query ILIKE 'FETCH%'"
            ).fetchone()
        out[source] = int(row[0])
    return out


def _server_sizes(stack: Any) -> dict[str, str | None]:
    """Each postgres_fdw foreign server of the engine and the fetch_size it holds."""
    rows = stack.engine_sql(
        "SELECT s.srvname, s.srvoptions FROM pg_foreign_server s "
        "JOIN pg_foreign_data_wrapper w ON w.oid = s.srvfdw WHERE w.fdwname = 'postgres_fdw'"
    )
    return {
        name: dict(o.split("=", 1) for o in options or ()).get("fetch_size")
        for name, options in rows
    }


def run(args: argparse.Namespace) -> int:
    import competitor_stack as cs
    import engine_bench as eb
    import tpch_queries as tq

    out_file = Path(args.out) / "fetch-sweep.json"
    queries = [n for n in sorted(tq.ALL) if tq.crosses_sources(n) and n not in LEFT_OUT]
    result: dict[str, Any] = {
        "settings": {
            "scale": args.scale,
            "sizes": list(args.sizes),
            "rounds": args.rounds,
            "timeout_s": args.timeout_s,
            "queries": [tq.label(n) for n in queries],
            "left_out": [tq.label(n) for n in LEFT_OUT],
            "tie_share": TIE_SHARE,
        },
        "servers": [],
        "warm": [],
        "runs": [],
        "passes": [],
    }

    def save() -> None:
        out_file.write_text(json.dumps(result, indent=1, default=str))

    with eb.Stack(args) as stack:
        loaded = stack.load(args.scale)
        loaded.pop("answers")
        result["load"] = loaded
        os.sched_setaffinity(0, stack.plan.harness)
        for service in eb.ENGINE_CONTAINERS["trino"]:
            cs.freeze(stack.cgroup(service), True)
        try:
            _sweep(stack, args, queries, result, save)
        finally:  # a frozen container is not removed: the stack comes down with Trino thawed
            for service in eb.ENGINE_CONTAINERS["trino"]:
                cs.freeze(stack.cgroup(service), False)
    result["chosen"] = choose(totals(result))
    save()
    (Path(args.out) / "chosen.txt").write_text(f"{result['chosen']}\n")
    print(f"chosen: {result['chosen']} rows a fetch", flush=True)
    return 0


def _sweep(stack: Any, args: argparse.Namespace, queries: list[int], result: dict, save) -> None:
    import engine_bench as eb
    import tpch_queries as tq

    texts = {n: tq.text(n, eb.DOMAIN, args.scale) for n in queries}
    for round_ in range(args.rounds):
        for size in round_order(args.sizes, round_):
            os.environ[ENV] = str(size)
            stack.stop_server("pg")
            stack.start_server("pg")
            stack.settle("pg")
            failed: set[int] = set()
            for number in queries:  # compiles each query's plan; not timed
                try:
                    seconds, _ = eb.run_query(stack.dsn("pg"), texts[number], args.timeout_s)
                    error = None
                except Exception as exc:  # noqa: BLE001 - a query that fails is a finding
                    seconds, error = math.nan, f"{type(exc).__name__}: {str(exc)[:500]}"
                    failed.add(number)
                    stack.recover("pg")
                result["warm"].append(
                    {
                        "size": size,
                        "round": round_,
                        "query": number,
                        "seconds": seconds,
                        "error": error,
                    }
                )
            held = _server_sizes(stack)
            wrong = {k: v for k, v in held.items() if v != str(size)}
            result["servers"].append({"size": size, "round": round_, "held": held, "wrong": wrong})
            if wrong or not held:
                print(f"NOT HELD: fetch_size {size} expected, servers hold {held}", flush=True)
            stack.settle("pg")
            stack.sources_reset()
            began = time.perf_counter()
            for number in queries:
                before = stack.cpu_seconds("pg")
                error = None
                seconds = math.nan
                if number in failed:
                    error = "failed in the warm pass"
                else:
                    try:
                        seconds, _ = eb.run_query(stack.dsn("pg"), texts[number], args.timeout_s)
                    except Exception as exc:  # noqa: BLE001
                        error = f"{type(exc).__name__}: {str(exc)[:500]}"
                        stack.recover("pg")
                after = stack.cpu_seconds("pg")
                result["runs"].append(
                    {
                        "size": size,
                        "round": round_,
                        "query": number,
                        "label": tq.label(number),
                        "seconds": seconds,
                        "error": error,
                        "cpu_s": {k: after[k] - before[k] for k in after},
                    }
                )
                print(
                    f"size {size} round {round_} {tq.label(number)}: {error or f'{seconds:.2f} s'}",
                    flush=True,
                )
            result["passes"].append(
                {
                    "size": size,
                    "round": round_,
                    "wall_s": time.perf_counter() - began,
                    "sources": stack.source_statements(),
                    "fetches": _fetch_calls(stack),
                }
            )
            save()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    go = sub.add_parser("run")
    go.add_argument("--out", required=True)
    go.add_argument("--scale", type=float, required=True)
    go.add_argument("--sizes", nargs="+", type=int, default=list(SIZES))
    go.add_argument("--rounds", type=int, default=ROUNDS)
    go.add_argument("--timeout-s", type=float, default=TIMEOUT_S)
    # the split of engine_bench.py, which its Stack reads
    go.add_argument("--sales-cores", type=int, default=3)
    go.add_argument("--supply-cores", type=int, default=3)
    go.add_argument("--engine-cores", type=int, default=6)
    go.add_argument("--provisa-cores", type=int, default=2)
    go.add_argument("--harness-cores", type=int, default=1)
    go.add_argument("--engine-mem", default="32g")
    go.add_argument("--source-mem", default="16g")
    go.add_argument("--provisa-mem", default="8g")
    shown = sub.add_parser("tables")
    shown.add_argument("result", type=Path)
    args = parser.parse_args()
    if args.command == "run":
        Path(args.out).mkdir(parents=True, exist_ok=True)
        return run(args)
    print("\n".join(tables(json.loads(args.result.read_text()))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
