# Copyright (c) 2026 Kenneth Stott
# Canary: 38fb0b19-1cce-4bf2-9070-15f7ec92d6b7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Provisa and Hasura on 1, 2, 4 and 8 physical cores, at 1 to 256 clients (REQ-2396, REQ-2404).

The same CPUs, the same memory limit, the same database and the same total number of connections
to it for both. Provisa has as many workers as the product has CPUs as the operating system counts
them (two a core), Hasura its own threads in one process. PostgreSQL, the load generator and the
system each have cores of their own. Every Provisa worker answers each read before it is timed; the
first request of each worker after the start is reported apart. A step in which PostgreSQL or the
load generator used nearly all its CPUs does not compare the products, and says so.

    python scaling_table.py run --out DIR --mem-limit 16g --months 2024-01 \\
        --postgresql-cores 5 --product-cores 8 --harness-cores 2
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx

import competitor_limits as cl
import competitor_stack as cs
import competitor_timing as ct
import competitor_volume as cv
import configurations as cf
import feature_cost as fcost
import loadgen
import mixed_workload as mw
import role_table as rt
import warm_workers as ww

CORES = (1, 2, 4, 8)
CLIENTS = (1, 16, 64, 256)
SIZES = (1, 1_000)
PRODUCTS = ("provisa", "hasura")
CONNECTIONS = 64
WARMUP_S, WINDOW_S = 1.5, 10.0
SAMPLE_S = 0.1


def on_cores(plan: cs.CpuPlan, cores: Sequence[tuple[int, ...]], n: int) -> cs.CpuPlan:
    """``plan`` with the product on its first ``n`` physical cores."""
    mine = [core for core in cores if set(core) <= set(plan.product)]
    if len(mine) < n:
        raise ValueError(f"the product has {len(mine)} physical cores, not {n}")
    return replace(plan, product=tuple(sorted(c for core in mine[:n] for c in core)))


# Above every connection of the largest step: 16 workers' reads, engines and control planes.
MAX_CONNECTIONS = 1000


def budget(stack: cs.Stack, connections: int) -> None:
    """``connections`` to the database in all: Hasura's one pool, or a share of it for each of
    Provisa's workers."""
    share, left = divmod(connections, stack.workers)
    if left or not share:
        raise ValueError(
            f"{connections} connections are no whole share for {stack.workers} workers"
        )
    stack.provisa_source = {"pool_min": 1, "pool_max": share}
    stack.hasura_pool = connections


def held_sql() -> str:
    """The connections of each database, those of Provisa's DuckDB engine apart: its postgres
    extension keeps some open to an attached source, and none of these reads uses them."""
    return (
        "SELECT datname || CASE WHEN application_name = 'DuckDB' THEN '/engine' ELSE '' END "
        "AS datname, count(*) AS n FROM pg_stat_activity WHERE backend_type = "
        "'client backend' AND pid <> pg_backend_pid() GROUP BY 1 ORDER BY 1"
    )


def measure(
    stack: cs.Stack, conf: cf.Configuration, args: argparse.Namespace, zone: int, binary: Path
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The steps of one product on its cores, and each worker's first requests."""
    product = conf.product
    columns = cf.governed_columns(product)
    forms = {n: mw.cell_form(mw.Cell("flat", n), zone, columns) for n in args.sizes}
    cpus = {
        "product": len(stack.plan.product),
        "postgresql": len(stack.plan.postgresql),
        "harness": len(stack.plan.harness),
    }
    read = {
        "product": lambda: stack.cpu_seconds(product),
        "postgresql": stack.postgresql_cpu_seconds,
    }
    head = {
        "product": product,
        "audit_log": cf.QUERY_LOG in conf.features if product == "provisa" else None,
        "workers": stack.workers if product == "provisa" else None,
        "cores": len(stack.plan.product) // args.threads_per_core,
        "cpus": len(stack.plan.product),
    }
    steps, cold = [], []
    for restricted in (False, True):
        role = fcost.RESTRICTED if restricted else fcost.UNRESTRICTED
        cells = {mw.Cell("flat", n): form for n, form in forms.items()}
        want = fcost.right_rows(stack.rows, product, cells, zone, columns, restricted)
        headers = cf.role_headers(product, restricted)
        for size, form in forms.items():
            # The rows are checked on the process that is then started again, so that each
            # worker's first request below is its first.
            body = ct.request_body(form, product, "uncached")
            with httpx.Client(timeout=ct.REQUEST_TIMEOUT) as client:
                _, status, answer = ct.timed_request(client, stack.url(product), body, headers)
            why = ct.rows_failure(form, product, status, answer, want[form.id][product])
            if why is not None:
                raise RuntimeError(f"{product} {form.id} {role}: {why}")
            stack.restart(product)
            stack.settle(product)
            took = ww.warm(stack, product, body, headers, len(answer), ww.times_for(size))
            cold.append(
                head
                | {
                    "role": role,
                    "rows": size,
                    "first_ms": [t[0] for t in took],
                    "second_ms": [t[1] for t in took],
                    "last_ms": [t[-1] for t in took],
                }
            )
            for clients in args.clients:
                sampler = cl.Sampler(
                    [
                        cl.Cgroup("product", stack.cgroups[product]),
                        cl.Cgroup("postgresql", stack.postgresql_cgroup()),
                    ],
                    stack.out,
                    SAMPLE_S,
                )
                sampler.start()
                step = loadgen.step(
                    binary,
                    stack.url(product),
                    body,
                    headers,
                    clients,
                    len(answer),
                    args.warmup_s,
                    args.window_s,
                    read,
                    during=lambda: {r["datname"]: r["n"] for r in stack.rows(held_sql())},
                )
                usage = sampler.stop()
                if usage["sample_errors"]:
                    raise RuntimeError(f"memory was not sampled: {usage['sample_errors']}")
                steps.append(
                    head
                    | {"role": role, "rows": size, "answer_bytes": len(answer)}
                    | step
                    | {
                        "limited_by": loadgen.limits(step, cpus),
                        "peak_memory_bytes": {
                            name: {"all": u["peak_rss_bytes"], "anonymous": u["peak_anon_bytes"]}
                            for name, u in usage["components"].items()
                        },
                    }
                )
    return steps, cold


def run_all(args: argparse.Namespace) -> int:
    steps: list[dict[str, Any]] = []
    cold: list[dict[str, Any]] = []
    with cs.Stack(args, (f"max_connections={MAX_CONNECTIONS}",)) as stack:
        cores = cs.physical_cores(cs.read_siblings())
        args.threads_per_core = len(cores[0])
        whole = stack.plan
        binary = loadgen.build(stack.out.resolve())
        stack.vacuum()
        zone = cv.busiest_zone(stack.dsn, max(args.sizes))
        for n in args.cores:
            stack.plan = on_cores(whole, cores, n)
            stack.workers = len(stack.plan.product)
            budget(stack, args.connections)
            for conf in rt.runs(args.product or PRODUCTS):
                stack.bring_up(conf)
                got = measure(stack, conf, args, zone, binary)
                steps += got[0]
                cold += got[1]
                result = {
                    "facts": stack.facts(),
                    "settings": {
                        "mem_limit": args.mem_limit,
                        "connections": args.connections,
                        "postgresql_cpus": len(whole.postgresql),
                        "harness_cpus": len(whole.harness),
                        "window_s": args.window_s,
                    },
                    "steps": steps,
                    "cold": cold,
                }
                (stack.out / "scaling.json").write_text(json.dumps(result, indent=1))
                stack.stop(conf.product)
    return 0


# --------------------------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------------------------


def _name(row: Mapping[str, Any]) -> str:
    if row["product"] == "hasura":
        return "Hasura"
    return f"Provisa, audit {'on' if row['audit_log'] else 'off'}, {row['workers']} workers"


def mark(row: Mapping[str, Any]) -> str:
    """What limited the step, when it is not the product."""
    others = [name for name in row["limited_by"] if name != "product"]
    return ", ".join({"postgresql": "PostgreSQL", "harness": "load generator"}[o] for o in others)


def table(result: Mapping[str, Any], role: str, rows: int) -> list[str]:
    lines = [
        "| Cores | Product | Clients | Requests/s | p50 ms | p95 ms | p99 ms | Errors "
        "| Product CPU ms | PostgreSQL CPU ms | Peak memory MiB | Connections | Limited by |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in result["steps"]:
        if (s["role"], s["rows"]) != (role, rows):
            continue
        cpu = s["cpu_ms_per_request"]
        memory = s["peak_memory_bytes"]["product"]["anonymous"] / (1 << 20)
        held = str(s["during"].get("provisa_bench", 0))
        if idle := s["during"].get("provisa_bench/engine"):
            held += f" + {idle} engine"
        lines.append(
            f"| {s['cores']} | {_name(s)} | {s['connections']} | {s['rps']:,.0f} "
            f"| {s['p50_ms']:.2f} | {s['p95_ms']:.2f} | {s['p99_ms']:.2f} | {s['errors']} "
            f"| {cpu['product']:.2f} | {cpu['postgresql']:.2f} | {memory:,.0f} | {held} "
            f"| {mark(s)} |"
        )
    return lines


def cold_table(result: Mapping[str, Any]) -> list[str]:
    lines = [
        "| Cores | Product | Role | Rows | First request, each worker, ms | Second ms | Warm ms |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in result["cold"]:
        each = [", ".join(f"{ms:.1f}" for ms in sorted(c[k])) for k in ("first_ms",)]
        rest = [f"{cv.percentile(sorted(c[k]), 50):.1f}" for k in ("second_ms", "last_ms")]
        lines.append(
            f"| {c['cores']} | {_name(c)} | {c['role']} | {c['rows']:,} | {each[0]} "
            f"| {rest[0]} | {rest[1]} |"
        )
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    cs.add_arguments(run)
    run.add_argument("--cores", nargs="+", type=int, default=list(CORES))
    run.add_argument("--clients", nargs="+", type=int, default=list(CLIENTS))
    run.add_argument("--sizes", nargs="+", type=int, default=list(SIZES))
    run.add_argument("--connections", type=int, default=CONNECTIONS)
    run.add_argument("--warmup-s", type=float, default=WARMUP_S)
    run.add_argument("--window-s", type=float, default=WINDOW_S)
    tables = sub.add_parser("tables")
    tables.add_argument("result", type=Path)
    args = parser.parse_args()
    if args.command == "run":
        return run_all(args)
    result = json.loads(args.result.read_text())
    for rows in SIZES:
        for role in (fcost.UNRESTRICTED, fcost.RESTRICTED):
            print(f"\n{rows} rows, {role}\n")
            print("\n".join(table(result, role, rows)))
    print("\n" + "\n".join(cold_table(result)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
