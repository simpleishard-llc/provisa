# Copyright (c) 2026 Kenneth Stott
# Canary: 1ff4e1e7-9e46-4a35-ad8a-91d422afc8e2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Every size, read as the unrestricted and as the restricted role (REQ-2396, REQ-2404).

The two roles' tables, side by side with the same columns: p50 and p95 alone, the best requests a
second, and the product's and PostgreSQL's CPU per request. Each product runs the governed setup
of configurations.py (the restricted role reads card-paid trips only, without their fare), so both
roles are measured on one configuration, and the two roles' requests select the same columns
(configurations.governed_columns). Every answer is checked against PostgreSQL's own rows for the
role before it is timed. Provisa runs twice: its query audit log off, and on.

    python role_table.py run --out DIR --mem-limit 16g --months 2024-01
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

import competitor_check as cc
import competitor_stack as cs
import competitor_timing as ct
import competitor_volume as cv
import configurations as cf
import feature_cost as fcost
import loadgen
import mixed_workload as mw
import warm_workers as ww

SHAPES = ("flat", "join")
CONCURRENCY = (1, 4, 16, 64)
# Answers of this many rows or more are read by at most this many clients.
LARGE_ROWS, LARGE_CONCURRENCY = 10_000, 16
WARMUP_S = 1.0
WINDOW_S = {1: 5.0, 10: 5.0, 100: 5.0, 1_000: 6.0, 10_000: 8.0, 100_000: 30.0}
AUDITED = "governance_audited"

ENFORCEMENT = {
    "provisa": "built in, declared in its configuration",
    "hasura": "built in, declared in its metadata",
    "constellation": "built in, declared in Hasura's metadata",
    "postgraphile": "PostgreSQL's own row policy and column grant",
    "apollo": "none of its own: hand-written resolver code",
}
UNRESTRICTED_NOTE = {
    "provisa": "its checks run",
    "hasura": "as admin: permission rules are bypassed",
    "constellation": "as admin: permission rules are bypassed",
    "postgraphile": "as the tables' owner: the row policy does not apply",
    "apollo": "its resolver adds no condition",
}


def runs(products: Sequence[str]) -> list[cf.Configuration]:
    """The governed setup of each product; Provisa's with the query audit log off, then on."""
    out = []
    for product in products:
        conf = cf.configuration(product, cf.GOVERNANCE)
        out.append(conf)
        if product == "provisa":
            out.append(replace(conf, name=AUDITED, features=frozenset({cf.QUERY_LOG})))
    return out


def clients_at(size: int, concurrency: Sequence[int]) -> list[int]:
    return [c for c in concurrency if size < LARGE_ROWS or c <= LARGE_CONCURRENCY]


def summary(steps: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """A form's row of the table: alone, and at its best requests a second."""
    (alone,) = [s for s in steps if s["connections"] == 1]
    best = max(steps, key=lambda s: s["rps"])
    return {
        "p50_ms": alone["p50_ms"],
        "p95_ms": alone["p95_ms"],
        "cpu_ms_alone": alone["cpu_ms_per_request"],
        "best_rps": best["rps"],
        "best_at": best["connections"],
        "cpu_ms_at_best": best["cpu_ms_per_request"],
        "errors": sum(s["errors"] for s in steps),
    }


def measure(
    stack: cs.Stack, conf: cf.Configuration, args: argparse.Namespace, zone: int, binary: Path
) -> list[dict[str, Any]]:
    product = conf.product
    columns = cf.governed_columns(product)
    forms = {
        mw.Cell(shape, n): mw.cell_form(mw.Cell(shape, n), zone, columns)
        for shape in SHAPES
        for n in args.sizes
    }
    recorded = fcost.show_features(stack, conf, next(iter(forms.values())))
    cpus = {
        "product": len(stack.plan.product),
        "postgresql": len(stack.plan.postgresql),
        "harness": len(stack.plan.harness),
    }
    read = {
        "product": lambda: stack.cpu_seconds(product),
        "postgresql": stack.postgresql_cpu_seconds,
    }
    out = []
    for restricted in (False, True):
        want = fcost.right_rows(stack.rows, product, forms, zone, columns, restricted)
        if restricted:
            fcost.check_refused(stack, product, zone)
        stack.restart(product)  # neither role finds the process warm from the other
        stack.settle(product)
        headers = cf.role_headers(product, restricted)
        for cell, form in forms.items():
            body = ct.request_body(form, product, "uncached")
            with httpx.Client(timeout=ct.REQUEST_TIMEOUT) as client:
                _, status, answer = ct.timed_request(client, stack.url(product), body, headers)
            why = ct.rows_failure(form, product, status, answer, want[form.id][product])
            if why is not None:
                raise RuntimeError(f"{product} {form.id} restricted={restricted}: {why}")
            ww.warm(stack, product, body, headers, ct.data_size(answer), ww.times_for(cell.rows))
            steps = []
            for clients in clients_at(cell.rows, args.concurrency):
                step = loadgen.step(
                    binary,
                    stack.url(product),
                    body,
                    headers,
                    clients,
                    ct.data_size(answer),
                    args.warmup_s,
                    args.window_s or WINDOW_S[cell.rows],
                    read,
                )
                steps.append(step | {"limited_by": loadgen.limits(step, cpus)})
            out.append(
                {
                    "product": product,
                    **cc.report_fields(product),
                    "configuration": conf.name,
                    "audit_log": cf.QUERY_LOG in conf.features if product == "provisa" else None,
                    "workers": stack.workers if product == "provisa" else None,
                    "role": fcost.RESTRICTED if restricted else fcost.UNRESTRICTED,
                    "shape": cell.shape,
                    "rows": cell.rows,
                    "answer_bytes": ct.data_size(answer),
                    "recorded": recorded,
                    "summary": summary(steps),
                    "steps": steps,
                }
            )
    return out


def run_all(args: argparse.Namespace) -> int:
    measured: list[dict[str, Any]] = []
    with cs.Stack(args) as stack:
        binary = loadgen.build(stack.out.resolve())
        stack.vacuum()
        zone = cv.busiest_zone(stack.dsn, max(args.sizes))
        for conf in runs(args.product or cc.PRODUCTS):
            stack.bring_up(conf)
            measured += measure(stack, conf, args, zone, binary)
            result = {
                "facts": stack.facts(),
                "settings": {
                    "mem_limit": args.mem_limit,
                    "provisa_workers": stack.workers,
                    "columns": {p: cf.governed_columns(p) for p in cc.PRODUCTS},
                },
                "zone": zone,
                "enforcement": ENFORCEMENT,
                "unrestricted": UNRESTRICTED_NOTE,
                "rows": measured,
            }
            (stack.out / "roles.json").write_text(json.dumps(result, indent=1))
            stack.stop(conf.product)
    return 0


# --------------------------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------------------------


def _label(row: Mapping[str, Any]) -> str:
    if row["audit_log"] is None:
        return str(row["label"])
    return f"Provisa, audit log {'on' if row['audit_log'] else 'off'}, {row['workers']} workers"


def table(result: Mapping[str, Any], role: str, shape: str) -> list[str]:
    """One role's table of one shape: every product at every size."""
    note = result["unrestricted" if role == fcost.UNRESTRICTED else "enforcement"]
    lines = [
        "| Product | Access rules | Rows | p50 ms | p95 ms | Requests/s (clients) "
        "| Product CPU ms | PostgreSQL CPU ms |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in result["rows"]:
        if (row["role"], row["shape"]) != (role, shape):
            continue
        s = row["summary"]
        cpu = s["cpu_ms_alone"]
        failed = f", {s['errors']} errors" if s["errors"] else ""
        lines.append(
            f"| {_label(row)} | {note[row['product']]} | {row['rows']:,} | {s['p50_ms']:.2f} "
            f"| {s['p95_ms']:.2f} | {s['best_rps']:,.1f} ({s['best_at']}{failed}) "
            f"| {cpu['product']:.2f} | {cpu['postgresql']:.2f} |"
        )
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    cs.add_arguments(run)
    run.add_argument("--sizes", nargs="+", type=int, default=list(cv.SIZES), choices=cv.SIZES)
    run.add_argument("--concurrency", nargs="+", type=int, default=list(CONCURRENCY))
    run.add_argument("--warmup-s", type=float, default=WARMUP_S)
    run.add_argument("--window-s", type=float, help="every size's window (default: by size)")
    tables = sub.add_parser("tables")
    tables.add_argument("result", type=Path)
    args = parser.parse_args()
    if args.command == "run":
        return run_all(args)
    result = json.loads(args.result.read_text())
    for shape in SHAPES:
        for role in (fcost.UNRESTRICTED, fcost.RESTRICTED):
            print(f"\n{shape}, {role}\n")
            print("\n".join(table(result, role, shape)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
