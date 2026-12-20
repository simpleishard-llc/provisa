# Copyright (c) 2026 Kenneth Stott
# Canary: 9504b65e-5a77-4d88-886e-4734e79f5b27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The load the direct path's "under 1 ms added" holds to (REQ-2396 claim 2, REQ-2404; maintainer
2026-12-19: state the claim with the load it holds to).

``routing_bench.py``'s direct group times closed-loop clients: each sends its next request when the
last answer is in, so a slower server is offered less load. This driver offers a point lookup (S1,
one order by its key, read from sales) at fixed arrival rates instead: each rate a number of
requests a second per Provisa core, held for a fixed window whatever the answers take. A request is
timed from the moment it was due, so a request that waited behind a slow answer counts its wait.

The stack is ``routing_bench.py``'s (``engine_bench.py``'s with Trino as the only engine, TPC-H
split across two PostgreSQL databases). Provisa runs with its cores pinned (``--provisa-cores``)
and one uvicorn worker a CPU of them (``engine_bench.server_worker_env``, as its load-test
deployment runs it). One run holds one core count; ``tables`` puts the runs side by side.

The two arms, on the same rate, connections and schedule:

* **source**: the statement sent straight to sales (psycopg, the floor).
* **provisa**: the statement sent to Provisa over pgwire (psycopg). Provisa sends it straight to
  sales (its EXPLAIN and the statements Trino ran for it are read first, and a route other than
  direct, or an answer other than the source's, stops the run).

The schedule: at offered rate R over C connections, each connection is a process of its own on the
harness cores and sends every C / R seconds, the connections' starts spread evenly over that
interval, so together they send every 1 / R seconds. C is at least Provisa's worker count (every
worker gets a connection: the kernel hands pgwire connections to the workers) and at least
R / ``PER_CONNECTION_RATE``. A step is ``--warm-s`` untimed then ``--window-s`` timed. Provisa's
CPU (its cgroup) is read at the start and the end of the timed window.

In each round, every rate in ascending order, the two arms of a rate in an order rotated by round
and rate. A figure is the median over the rounds; each added time (Provisa less the source, at p50
and at p95) carries its 95% interval and verdict (margin.py). The claim holds to the highest rate a
core at which the added p50 is under 1 ms and the added p95 under 2 ms, at that rate and every lower
one.

    PYTHONPATH=.:demo/named/perf/bench .venv/bin/python demo/named/perf/bench/load_sweep.py \\
        run --out ~/out/load-2c --scale 1 --provisa-cores 2
    ... load_sweep.py tables ~/out/load-2c/load-sweep-2c.json ~/out/load-4c/load-sweep-4c.json
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import argparse
import json
import lzma
import math
import multiprocessing
import os
import statistics
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import margin as mg
import routing_bench as rb
from optimistic_load import open_loop_phase, open_loop_schedule

QUERY = "S1"
ARMS = (rb.SOURCE, rb.PROVISA)
#: The offered rates, in requests a second per Provisa core.
RATES_PER_CORE = (50, 100, 200, 300, 400, 500, 600)
ROUNDS = 3
WARM_S = 3.0
WINDOW_S = 10.0
#: The most requests a second one connection is scheduled to send: an interval of 10 ms, ten times
#: the point lookup's time through Provisa, so a connection is rarely still waiting on its last
#: answer when its next request is due.
PER_CONNECTION_RATE = 100
#: The claim: Provisa adds under this much to the source's p50, and to its p95.
ADDED_P50_LIMIT_MS = 1.0
ADDED_P95_LIMIT_MS = 2.0


def offered_rates(per_core: Sequence[int], cores: int) -> list[int]:
    """Each rate a core as the rate offered to ``cores`` cores."""
    return [r * cores for r in per_core]


def connections_for(rate: float, workers: int) -> int:
    """The connections that carry ``rate``: one a Provisa worker at least, and none scheduled past
    ``PER_CONNECTION_RATE``."""
    return max(workers, math.ceil(rate / PER_CONNECTION_RATE))


def client_schedule(
    start: float, rate: float, connections: int, index: int, stop: float
) -> Iterator[float]:
    """The times connection ``index`` of ``connections`` sends at, so that together they send at
    ``rate`` from ``start`` until ``stop``."""
    return open_loop_schedule(start, connections / rate, open_loop_phase(index, connections), stop)


# --------------------------------------------------------------------------------------------
# One client
# --------------------------------------------------------------------------------------------


def client(
    opener: Callable[[], Any],
    sql: str,
    *,
    start_at: float,
    warm_s: float,
    window_s: float,
    rate: float,
    connections: int,
    index: int,
    out: Any,
) -> None:
    """One connection's part of a step: its connection opened (``opener``) before ``start_at``
    (wall clock), then a request at each of its scheduled times, untimed until ``warm_s`` past
    ``start_at``, then timed for ``window_s``. A timed request's time runs from when it was due."""
    cpu0 = time.process_time()
    try:
        session = opener()
    except Exception as exc:  # noqa: BLE001 - a client that cannot connect reports why
        out.put(
            {
                "took_ms": [],
                "sent": 0,
                "errors": 1,
                "warm": 0,
                "lag_ms_max": 0.0,
                "first_error": f"connect: {exc}",
                "client_cpu_s": time.process_time() - cpu0,
            }
        )
        return
    # this process's clock, read against the wall clock the step's processes share
    start = time.perf_counter() + (start_at - time.time())
    took: list[float] = []
    sent = errors = warm = 0
    lag = 0.0
    first_error = None
    # The schedule is read as offsets from the step's start and its boundaries compared there: at
    # the clock's magnitude, start + 0.1 can round below start + 0.05 + 0.05 and add an arrival.
    for offset in client_schedule(0.0, rate, connections, index, warm_s + window_s):
        due = start + offset
        wait = due - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        began = time.perf_counter()
        try:
            session.rows(sql)
            ok = True
        except Exception as exc:  # noqa: BLE001 - a failed request is counted with its error
            ok = False
            first_error = first_error or f"{type(exc).__name__}: {str(exc)[:500]}"
        ended = time.perf_counter()
        if offset < warm_s:
            warm += 1
            continue
        sent += 1
        lag = max(lag, began - due)
        if ok:
            took.append((ended - due) * 1000)
        else:
            errors += 1
    session.close()
    out.put(
        {
            "took_ms": took,
            "sent": sent,
            "errors": errors,
            "warm": warm,
            "lag_ms_max": lag * 1000,
            "first_error": first_error,
            "client_cpu_s": time.process_time() - cpu0,
        }
    )


def _client_process(target: Mapping[str, Any], sql: str, kwargs: dict[str, Any]) -> None:
    client(lambda: rb.session(target), sql, **kwargs)


# --------------------------------------------------------------------------------------------
# A step's figures
# --------------------------------------------------------------------------------------------


def step_figures(
    took_ms: Sequence[float],
    *,
    sent: int,
    errors: int,
    window_s: float,
    cpu_s: Mapping[str, float],
    cpus: int,
) -> dict[str, Any]:
    """A step's nearest-rank p50 and p95 (ms, from when each request was due), the rate achieved,
    each part's CPU a request sent (ms), and Provisa's cores busy and its share of its CPUs."""
    ordered = sorted(took_ms)
    busy = cpu_s["provisa"] / window_s
    return {
        "p50_ms": mg.nearest_rank(ordered, 0.5) if ordered else None,
        "p95_ms": mg.nearest_rank(ordered, 0.95) if ordered else None,
        "requests": sent,
        "errors": errors,
        "achieved_rps": sent / window_s,
        "cpu_ms": {k: 1000 * v / sent if sent else None for k, v in cpu_s.items()},
        "provisa_cpu_ms": 1000 * cpu_s["provisa"] / sent if sent else None,
        "provisa_cores_busy": busy,
        "provisa_utilisation": busy / cpus,
    }


def open_loop_step(
    target: Mapping[str, Any],
    sql: str,
    *,
    rate: float,
    connections: int,
    warm_s: float,
    window_s: float,
    cpu_reader: Callable[[], Mapping[str, float]],
    cpus: int,
) -> dict[str, Any]:
    """``connections`` client processes offering ``rate`` together: every timed request's time, the
    errors, the most a request was sent after it was due, and the CPU each part used over the
    timed window."""
    ctx = multiprocessing.get_context("fork")
    out = ctx.Queue()
    start_at = time.time() + 1.0 + 0.02 * connections  # every process connected before it
    procs = [
        ctx.Process(
            target=_client_process,
            args=(
                target,
                sql,
                {
                    "start_at": start_at,
                    "warm_s": warm_s,
                    "window_s": window_s,
                    "rate": rate,
                    "connections": connections,
                    "index": i,
                    "out": out,
                },
            ),
        )
        for i in range(connections)
    ]
    for p in procs:
        p.start()
    time.sleep(max(0.0, start_at + warm_s - time.time()))
    before = cpu_reader()
    time.sleep(max(0.0, start_at + warm_s + window_s - time.time()))
    after = cpu_reader()
    parts = [out.get(timeout=warm_s + window_s + 2 * rb.TIMEOUT_S) for _ in procs]
    for p in procs:
        p.join()
    took = sorted(t for part in parts for t in part["took_ms"])
    sent = sum(p["sent"] for p in parts)
    errors = sum(p["errors"] for p in parts)
    cpu_s = {k: after[k] - before[k] for k in after if k != "client"}
    return {
        "took_ms": took,
        "warm": sum(p["warm"] for p in parts),
        "first_error": next((p["first_error"] for p in parts if p["first_error"]), None),
        "lag_ms_max": max(p["lag_ms_max"] for p in parts),
        "client_cpu_s": sum(p["client_cpu_s"] for p in parts),
        "cpu_s": cpu_s,
        "connections": connections,
        **step_figures(took, sent=sent, errors=errors, window_s=window_s, cpu_s=cpu_s, cpus=cpus),
    }


# --------------------------------------------------------------------------------------------
# The sweep's rows
# --------------------------------------------------------------------------------------------


def _round(step: Mapping[str, Any]) -> mg.Round:
    # a failed request is counted as the slowest of all, as a timeout is
    return mg.round_of(
        {
            "took_ms": step["took_ms"],
            "timeouts": step["errors"],
            "p50_ms": step["p50_ms"],
            "rps": step["achieved_rps"],
        }
    )


def _median(values: Sequence[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return statistics.median(known) if known else None


def _cell(steps: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "p50_ms": _median([s["p50_ms"] for s in steps]),
        "p95_ms": _median([s["p95_ms"] for s in steps]),
        "achieved_rps": _median([s["achieved_rps"] for s in steps]),
        "provisa_cpu_ms": _median([s["provisa_cpu_ms"] for s in steps]),
        "provisa_utilisation": _median([s["provisa_utilisation"] for s in steps]),
        "lag_ms_max": max(s["lag_ms_max"] for s in steps),
        "errors": sum(s["errors"] for s in steps),
        "requests": sum(s["requests"] for s in steps),
        "rounds": len(steps),
    }


def rate_rows(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """For each rate a core, ascending: both arms' figures (the median over the rounds) and Provisa
    less the source at p50 and at p95, each with its 95% interval and verdict."""
    rows = []
    for per_core in sorted({s["rate_per_core"] for s in result["steps"]}):
        steps = {
            arm: [s for s in result["steps"] if s["rate_per_core"] == per_core and s["arm"] == arm]
            for arm in ARMS
        }
        rounds = {arm: [_round(s) for s in steps[arm] if s["took_ms"]] for arm in ARMS}
        added = {
            name: mg.compare(rounds[rb.PROVISA], rounds[rb.SOURCE], name, seed=f"{per_core}:{name}")
            if rounds[rb.PROVISA] and rounds[rb.SOURCE]
            else None
            for name in ("p50", "p95")
        }
        rows.append(
            {
                "rate_per_core": per_core,
                "rate": steps[rb.PROVISA][0]["rate"],
                "connections": steps[rb.PROVISA][0]["connections"],
                **{arm: _cell(steps[arm]) for arm in ARMS},
                "added_p50": added["p50"],
                "added_p95": added["p95"],
            }
        )
    return rows


def highest_rate(
    rows: Sequence[Mapping[str, Any]],
    p50_limit: float = ADDED_P50_LIMIT_MS,
    p95_limit: float = ADDED_P95_LIMIT_MS,
    bound: str = "point",
) -> dict[str, Any]:
    """The highest rate a core at which the added p50 is under ``p50_limit`` and the added p95
    under ``p95_limit``, there and at every lower rate, and the first rate that breaks it (and by
    which). ``bound``: ``point`` reads each difference; ``high`` reads the top of its interval."""
    held = None
    for row in rows:
        for name, limit in (("p50", p50_limit), ("p95", p95_limit)):
            m = row[f"added_{name}"]
            value = math.inf if m is None else getattr(m, bound)
            if not value < limit:
                return {"rate_per_core": held, "broken_at": row["rate_per_core"], "broken_by": name}
        held = row["rate_per_core"]
    return {"rate_per_core": held, "broken_at": None, "broken_by": None}


# --------------------------------------------------------------------------------------------
# The tables
# --------------------------------------------------------------------------------------------


def _ms(v: float | None) -> str:
    return "-" if v is None or math.isinf(v) else f"{v:.2f}"


def _margin(m: mg.Margin | None) -> str:
    return "-" if m is None else m.said()


def _held(h: Mapping[str, Any]) -> str:
    rate = "none" if h["rate_per_core"] is None else str(h["rate_per_core"])
    if h["broken_at"] is None:
        return f"{rate} (unbroken over the sweep)"
    return f"{rate} (broken at {h['broken_at']} by the {h['broken_by']})"


def tables(results: Sequence[Mapping[str, Any]]) -> list[str]:
    """Each run (one Provisa core count) as a Markdown table a rate, then the rate the claim holds
    to, read on the differences and on the top of their intervals."""
    out: list[str] = []
    for result in results:
        s = result["settings"]
        rows = rate_rows(result)
        out += [
            f"### Provisa on {s['provisa_cores']} cores ({s['provisa_cpus']} CPUs, "
            f"{s['workers']} workers), {s['query']}",
            "",
            "| Rate a core | Offered req/s | Connections | Achieved req/s, source / Provisa "
            "| Source p50 / p95 ms | Provisa p50 / p95 ms | Added p50 ms [95%] | Added p95 ms [95%] "
            "| Provisa CPU ms a request | Provisa utilisation | Most a request was sent late, ms "
            "| Errors |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for r in rows:
            src, pv = r[rb.SOURCE], r[rb.PROVISA]
            out.append(
                f"| {r['rate_per_core']} | {r['rate']} | {r['connections']} "
                f"| {src['achieved_rps']:,.0f} / {pv['achieved_rps']:,.0f} "
                f"| {_ms(src['p50_ms'])} / {_ms(src['p95_ms'])} "
                f"| {_ms(pv['p50_ms'])} / {_ms(pv['p95_ms'])} "
                f"| {_margin(r['added_p50'])} | {_margin(r['added_p95'])} "
                f"| {_ms(pv['provisa_cpu_ms'])} | {pv['provisa_utilisation']:.0%} "
                f"| {_ms(max(src['lag_ms_max'], pv['lag_ms_max']))} "
                f"| {src['errors'] + pv['errors']} |"
            )
        out += [
            "",
            f"Added p50 under {ADDED_P50_LIMIT_MS:g} ms and added p95 under "
            f"{ADDED_P95_LIMIT_MS:g} ms, highest rate a core: {_held(highest_rate(rows))}; "
            f"with the whole 95% interval under: {_held(highest_rate(rows, bound='high'))}.",
            "",
        ]
    return out


# --------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------


def _stack(args: argparse.Namespace) -> Any:
    stack = rb._stack_class()(args)  # noqa: SLF001
    # one uvicorn worker a CPU of Provisa's cores
    stack.workers = len(stack.plan.provisa)
    return stack


def run(args: argparse.Namespace) -> int:
    out_file = Path(args.out) / f"load-sweep-{args.provisa_cores}c.json"
    with _stack(args) as stack:
        loaded = stack.load(args.scale)
        loaded.pop("answers")
        os.sched_setaffinity(0, stack.plan.harness)
        cpus = len(stack.plan.provisa)
        result: dict[str, Any] = {
            "settings": {
                "query": QUERY,
                "sql": rb.source_text(QUERY),
                "scale": args.scale,
                "provisa_cores": args.provisa_cores,
                "provisa_cpus": cpus,
                "workers": stack.workers,
                "rates_per_core": list(args.rates_per_core),
                "rounds": args.rounds,
                "warm_s": args.warm_s,
                "window_s": args.window_s,
                "per_connection_rate": PER_CONNECTION_RATE,
                "split": {
                    "sales": args.sales_cores,
                    "supply": args.supply_cores,
                    "engine": args.engine_cores,
                    "provisa": args.provisa_cores,
                    "harness": args.harness_cores,
                },
                "engine_mem": args.engine_mem,
                "source_mem": args.source_mem,
                "provisa_mem": args.provisa_mem,
            },
            "load": loaded,
            "staging": {"stack_up_s": stack.up_s},
            "steps": [],
        }

        def save() -> None:
            out_file.write_text(json.dumps(result, indent=1, default=str))

        result["staging"]["server_start_s"] = stack.start_server("trino")
        stack.settle("trino")
        sql = {rb.SOURCE: rb.source_text(QUERY), rb.PROVISA: rb.provisa_text(QUERY)}
        where = {
            rb.SOURCE: {"kind": "pg", "dsn": stack.source_dsn(rb.single_source(QUERY))},
            rb.PROVISA: {"kind": "pg", "dsn": stack.dsn("trino")},
        }
        route = rb.route_of(stack, sql[rb.PROVISA])
        answers = {arm: rb._once(where[arm], sql[arm]) for arm in ARMS}  # noqa: SLF001
        result["route"] = route
        result["answers"] = rb.answer_check(answers, rb.SOURCE)
        save()
        wrong = {a: v for a, v in result["answers"].items() if v is not None}
        if route["explained"]["route"] != rb.ROUTE_DIRECT or route["observed"] != rb.ROUTE_DIRECT:
            raise RuntimeError(f"{QUERY} through Provisa is not direct: {route}")
        if wrong:
            raise RuntimeError(f"{QUERY}: an arm answers other than the source: {wrong}")
        for round_ in range(args.rounds):
            for index, per_core in enumerate(args.rates_per_core):
                rate = per_core * args.provisa_cores
                connections = connections_for(rate, stack.workers)
                for arm in rb.arm_order(ARMS, round_, index):
                    stack.sources_reset()
                    step = open_loop_step(
                        where[arm],
                        sql[arm],
                        rate=rate,
                        connections=connections,
                        warm_s=args.warm_s,
                        window_s=args.window_s,
                        cpu_reader=lambda: stack.cpu_seconds("trino"),
                        cpus=cpus,
                    )
                    step |= {
                        "arm": arm,
                        "rate_per_core": per_core,
                        "rate": rate,
                        "round": round_,
                        "source_calls": rb._source_calls(stack),  # noqa: SLF001
                    }
                    result["steps"].append(step)
                    print(
                        f"r{round_} {per_core}/core ({rate}/s, {connections} conns) {arm}: "
                        f"p50 {_ms(step['p50_ms'])} p95 {_ms(step['p95_ms'])} ms, "
                        f"{step['requests']} requests, {step['errors']} errors, "
                        f"lag max {step['lag_ms_max']:.2f} ms, "
                        f"Provisa {step['provisa_utilisation']:.0%}",
                        flush=True,
                    )
            save()
        result["facts"] = stack.facts()
        save()
        stack.stop_server("trino")
    return 0


def read_result(path: Path) -> dict[str, Any]:
    """A run's JSON, or the ``.json.xz`` a results page keeps."""
    if path.suffix == ".xz":
        return json.loads(lzma.decompress(path.read_bytes()))
    return json.loads(path.read_text())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    go = sub.add_parser("run")
    go.add_argument("--out", required=True)
    go.add_argument("--scale", type=float, required=True)
    go.add_argument("--rates-per-core", nargs="+", type=int, default=list(RATES_PER_CORE))
    go.add_argument("--rounds", type=int, default=ROUNDS)
    go.add_argument("--warm-s", type=float, default=WARM_S)
    go.add_argument("--window-s", type=float, default=WINDOW_S)
    go.add_argument("--timeout-s", type=float, default=rb.TIMEOUT_S)
    go.add_argument("--sales-cores", type=int, default=2)
    go.add_argument("--supply-cores", type=int, default=1)
    go.add_argument("--engine-cores", type=int, default=2)
    go.add_argument("--provisa-cores", type=int, required=True)
    go.add_argument("--harness-cores", type=int, default=3)
    go.add_argument("--engine-mem", default="20g")
    go.add_argument("--source-mem", default="8g")
    go.add_argument("--provisa-mem", default="16g")
    shown = sub.add_parser("tables")
    shown.add_argument("results", type=Path, nargs="+")
    args = parser.parse_args()
    if args.command == "run":
        return run(args)
    print("\n".join(tables([read_result(p) for p in args.results])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
