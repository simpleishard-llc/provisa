# Copyright (c) 2026 Kenneth Stott
# Canary: cac277fa-e90f-4373-a3de-9afbabf75d6c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""What each feature adds to a request (REQ-2403, amended 2026-12-11: pay for what you use).

Each candidate runs alone on the split stack (competitor_stack.py), started again from nothing in
every configuration of its matrix (configurations.matrix): lean, each feature alone, observed, lean
again, and the governed setup as the unrestricted and as the restricted role. Every run plays the
same seeded mixed workload (mixed_workload.measure_mix), each form's rows first checked against
PostgreSQL's own answer.

* A feature's cost is its run less lean: added CPU per request over the mix, and added p50 of the
  small reads (1, 10 and 100 rows) alone and under the mix, and both again per shape and row bucket.
* The cost of governance is the restricted run less the unrestricted run on the same setup, each
  role sending the same request text to a process started again for it.
* The drift is the second lean run less the first. A cost no larger than the drift is marked: it is
  not told apart from the host's own variation.

The CPU is read until ``--settle-s`` after the last answer, less what the product uses idle, so what
a query log or an exporter puts off is counted with the requests that caused it.

Nothing is measured on trust: after a configuration is up, requests are sent and the query log and
the trace receiver are read, and a feature that is on and records nothing, or off and records
something, stops the run; so does a restricted role that reads what it may not.

Usage, on a Linux host with cgroup v2 (the Spot VM; timing.sh --stages features)::

    python feature_cost.py run --out DIR --mem-limit 16g --months 2024-01 [--product P ...]
    python feature_cost.py tables features.json
"""

# Requirements: REQ-2403

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx

import competitor_check as cc
import competitor_stack as cs
import competitor_volume as cv
import configurations as cf
import mixed_workload as mw

UNRESTRICTED, RESTRICTED = "unrestricted", "restricted"
PROBES = 5
EVIDENCE_TIMEOUT_S = 60.0
# How long a feature that is off is watched for a record of the probes.
QUIET_S = 8.0

# --------------------------------------------------------------------------------------------
# The cost of a feature
# --------------------------------------------------------------------------------------------


def figures(run: Mapping[str, Any]) -> dict[str, float]:
    """A run's figures a cost is taken on: CPU per request over the mix, and the small reads' p50
    alone and under the mix (ms)."""
    small = run["interference"]
    return {
        "cpu_ms": run["cpu_ms_per_request"],
        "p50_ms": small["small_p50_alone_ms"],
        "p50_mixed_ms": small["small_p50_mixed_ms"],
    }


def cell_figures(run: Mapping[str, Any]) -> dict[str, dict[str, float]]:
    """The same per shape and row bucket: CPU per request and p50 alone, p50 under the mix."""
    return {
        key: {
            "cpu_ms": cell["alone"]["cpu_ms_per_request"],
            "p50_ms": cell["alone"]["p50_ms"],
            "p50_mixed_ms": cell["mixed"]["p50_ms"],
        }
        for key, cell in run["cells"].items()
    }


def _less(a: Mapping[str, float], b: Mapping[str, float]) -> dict[str, float]:
    return {k: a[k] - b[k] for k in b}


def added(run: Mapping[str, Any], base: Mapping[str, Any]) -> dict[str, Any]:
    """What ``run`` adds to ``base``, per request. Both must be the same product playing the same
    sequence, with every request answered: a run with errors measures something else."""
    if run["product"] != base["product"]:
        raise ValueError(f"a {run['product']} run has no cost over a {base['product']} one")
    for r in (run, base):
        failed = r["errors"] + r["alone_errors"]
        if failed:
            raise ValueError(f"{r['product']} {r['configuration']}: {failed} requests failed")
    mine, its = cell_figures(run), cell_figures(base)
    if mine.keys() != its.keys() or run["requests"] != base["requests"]:
        raise ValueError(f"{run['product']}: the two runs did not play the same sequence")
    return _less(figures(run), figures(base)) | {"cells": {k: _less(mine[k], its[k]) for k in its}}


def _index(runs: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str, str], Mapping[str, Any]]:
    out: dict[tuple[str, str, str], Mapping[str, Any]] = {}
    for run in runs:
        key = (run["product"], run["configuration"], run["role"])
        if key in out:
            raise ValueError(f"two runs of {key}")
        out[key] = run
    return out


def costs(runs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every cost the runs hold: one row a product and feature (``observed`` too, and governance),
    each with the base it is over, what it adds, and whether that is within the product's drift. A
    feature a product does not have is a row saying why."""
    by_key = _index(runs)
    rows: list[dict[str, Any]] = []
    for product in [p for p in cc.PRODUCTS if (p, cf.LEAN, UNRESTRICTED) in by_key]:
        lean = by_key[product, cf.LEAN, UNRESTRICTED]
        drift = added(by_key[product, cf.LEAN_AGAIN, UNRESTRICTED], lean)
        head = {"product": product} | cc.report_fields(product)

        def row(feature: str, base: str, cost: Mapping[str, Any]) -> dict[str, Any]:
            within = {k: abs(cost[k]) <= abs(drift[k]) for k in figures(lean)}
            return head | {
                "feature": feature,
                "over": base,
                "status": "measured",
                "added": cost,
                "within_drift": within,
            }

        for feature in (*cf.FEATURES, cf.OBSERVED):
            why = None if feature == cf.OBSERVED else cf.na_reason(product, feature)
            if why is not None:
                rows.append(head | {"feature": feature, "status": "NA", "reason": why})
                continue
            base = cf.base_of(feature)
            run = by_key[product, feature, UNRESTRICTED]
            rows.append(row(feature, base, added(run, by_key[product, base, UNRESTRICTED])))
        governed = added(
            by_key[product, cf.GOVERNANCE, RESTRICTED], by_key[product, cf.GOVERNANCE, UNRESTRICTED]
        )
        rows.append(row(cf.GOVERNANCE, UNRESTRICTED, governed))
        rows.append(row("drift", cf.LEAN, drift))
    return rows


# --------------------------------------------------------------------------------------------
# Is a feature on
# --------------------------------------------------------------------------------------------


def evidence_failure(feature: str, on: bool, recorded: int, probes: int) -> str | None:
    """Why ``recorded`` (what the probes left in the query log, or the trace exports after them)
    does not show ``feature`` as the configuration has it; None when it does."""
    if not on:
        return None if recorded == 0 else f"{feature} is off and recorded {recorded}"
    if feature == cf.QUERY_LOG and recorded < probes:
        return f"{feature} is on and recorded {recorded} of {probes} requests"
    return None if recorded else f"{feature} is on and recorded nothing"


def _recorded(read: Callable[[], int], before: int, want: int) -> int:
    """What ``read`` has gained since ``before``: at once when nothing is wanted for QUIET_S, else
    as soon as it has gained ``want``, up to the deadline."""
    deadline = time.monotonic() + (EVIDENCE_TIMEOUT_S if want else QUIET_S)
    while time.monotonic() < deadline:
        if want and read() - before >= want:
            break
        time.sleep(0.5)
    return read() - before


def _ask(url: str, body: Mapping[str, Any], headers: Mapping[str, str]) -> dict[str, Any]:
    resp = httpx.post(url, json=dict(body), headers=dict(headers), timeout=mw.REQUEST_TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def _body(form: cc.Form, product: str) -> dict[str, Any]:
    spelling = form.spellings[product]
    return {"query": spelling.query, "variables": dict(spelling.variables)}


# The root fields that answer once a Provisa model feature is served.
MODEL_PROBES = {
    "second_source": "{ pb__labels(limit: 1) { id } }",
    "replica": "{ pb__labels(limit: 1) { id } }",
    "materialized_view": "{ pb__labelCounts(limit: 1) { n } }",
}


def _served(url: str, query: str, headers: Mapping[str, str]) -> None:
    """Until ``query`` answers one row: a replica and a view are built in the background."""
    deadline = time.monotonic() + EVIDENCE_TIMEOUT_S
    answer: Any = None
    while time.monotonic() < deadline:
        resp = httpx.post(url, json={"query": query}, headers=dict(headers), timeout=60.0)
        answer = resp.text
        if resp.status_code == 200 and not (body := resp.json()).get("errors"):
            if all(len(rows) == 1 for rows in body["data"].values()):
                return
        time.sleep(1.0)
    raise RuntimeError(f"not served after {EVIDENCE_TIMEOUT_S:.0f} s: {query}: {answer[:400]}")


def show_features(stack: cs.Stack, conf: cf.Configuration, form: cc.Form) -> dict[str, int]:
    """Send ``PROBES`` requests and read what they left behind: each observability feature must be
    as ``conf`` has it, and each model feature served."""
    product = conf.product
    url, headers = stack.url(product), cf.role_headers(product, restricted=False)
    for feature, query in MODEL_PROBES.items():
        if feature in conf.features:
            _served(url, query, headers)
    readers: dict[str, Callable[[], int]] = {
        cf.QUERY_LOG: lambda: stack.queries_logged(product),
        cf.OTEL: stack.traces_received,
    }
    before = {f: read() for f, read in readers.items()}
    for _ in range(PROBES):
        answer = _ask(url, _body(form, product), headers)
        if answer.get("errors"):
            raise RuntimeError(f"{product} {conf.name}: {json.dumps(answer['errors'])[:400]}")
    recorded = {}
    for feature, read in readers.items():
        on = feature in conf.features
        want = (PROBES if feature == cf.QUERY_LOG else 1) if on else 0
        recorded[feature] = _recorded(read, before[feature], want)
        why = evidence_failure(feature, on, recorded[feature], PROBES)
        if why is not None:
            raise RuntimeError(f"{product} {conf.name}: {why}")
    return recorded


def check_refused(stack: cs.Stack, product: str, zone: int) -> None:
    """Where the restricted role may not name the masked column, naming it is refused."""
    if cf.MASKED_IS_NULL[product]:
        return  # its rows, checked against PostgreSQL, hold the column as null
    whole = mw.cell_form(mw.Cell("flat", 1), zone)
    headers = cf.role_headers(product, restricted=True)
    if not _ask(stack.url(product), _body(whole, product), headers).get("errors"):
        raise RuntimeError(f"{product}: the restricted role read {cf.MASKED_COLUMN}")


# --------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------

Want = dict[str, dict[str, Counter[cc.Row]]]


def right_rows(
    rows: Callable[[str], Iterable[Mapping[str, Any]]],
    product: str,
    forms: Mapping[mw.Cell, cc.Form],
    zone: int,
    columns: Sequence[str],
    restricted: bool,
) -> Want:
    """Every form's rows as PostgreSQL has them for the role (``rows`` runs a statement)."""
    null = (cf.MASKED_COLUMN,) if restricted and cf.MASKED_IS_NULL[product] else ()
    want: Want = {}
    for cell, form in forms.items():
        sql = cf.truth_sql(cell.shape, cell.rows, zone, columns, restricted, null)
        got = cc.row_counter(rows(sql), form.columns)
        if sum(got.values()) != cell.rows:
            raise RuntimeError(f"{form.id}: {sum(got.values())} rows to read, not {cell.rows}")
        want[form.id] = {product: got}
    return want


def measure_configuration(
    stack: cs.Stack,
    conf: cf.Configuration,
    args: argparse.Namespace,
    zone: int,
    log: Callable[[dict[str, Any]], None],
) -> list[dict[str, Any]]:
    """One configuration of one product, up: its run, or both roles' on the governed setup."""
    product = conf.product
    columns = cf.governed_columns(product) if conf.governed else cv.TRIP_FORM_COLUMNS
    forms = mw.mix_forms(zone, args.mix_buckets, columns)
    seqs = mw.sequences(args.mix_seed, args.mix_concurrency, args.mix_requests, args.mix_buckets)
    recorded = show_features(stack, conf, next(iter(forms.values())))
    runs = []
    wants: list[Want] = []
    for restricted in (False, True) if conf.governed else (False,):
        want = right_rows(stack.rows, product, forms, zone, columns, restricted)
        wants.append(want)
        if restricted:
            check_refused(stack, product, zone)
            if wants[0] == wants[1]:
                raise RuntimeError("the restricted role's rows are the unrestricted role's")
        if conf.governed:
            # The role measured second would otherwise find the process warm from the first.
            stack.restart(product)
        run = mw.measure_mix(
            product,
            stack.url(product),
            forms,
            want,
            seqs,
            len(stack.plan.harness),
            lambda: stack.cpu_seconds(product),
            log,
            headers=cf.role_headers(product, restricted),
            settle_s=args.settle_s,
        )
        runs.append(
            run
            | cc.report_fields(product)
            | {
                "configuration": conf.name,
                "role": RESTRICTED if restricted else UNRESTRICTED,
                "features": sorted(conf.features),
                "missing": dict(conf.missing),
                "recorded": recorded,
            }
        )
    return runs


def run_all(args: argparse.Namespace) -> int:
    runs: list[dict[str, Any]] = []
    result: dict[str, Any] = {}
    with cs.Stack(args) as stack, (stack.out / "progress.jsonl").open("a") as progress:

        def log(row: dict[str, Any]) -> None:
            progress.write(json.dumps(row) + "\n")
            progress.flush()

        zone = cv.busiest_zone(stack.dsn, max(args.mix_buckets))
        for product in args.product or cc.PRODUCTS:
            for conf in cf.matrix(product):
                log({"product": product, "configuration": conf.name})
                stack.bring_up(conf)
                runs += measure_configuration(stack, conf, args, zone, log)
                result = {
                    "facts": stack.facts(),
                    "settings": {
                        "mem_limit": args.mem_limit,
                        "months": args.months,
                        "provisa_workers": stack.workers,
                        "mixed": mw.settings(args),
                    },
                    "zone": zone,
                    "runs": runs,
                }
                (stack.out / "features.json").write_text(json.dumps(result, indent=2))
            stack.stop(product)
    result["costs"] = costs(runs)
    result["not_run"] = cf.NOT_RUN
    (Path(args.out) / "features.json").write_text(json.dumps(result, indent=2))
    return 0


# --------------------------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------------------------


def _ms(value: float) -> str:
    return f"{value:,.2f}"


def _added(row: Mapping[str, Any], key: str) -> str:
    """An added figure, marked when the drift is as large."""
    return f"{row['added'][key]:+,.2f}" + (" ~" if row["within_drift"][key] else "")


def run_rows(result: Mapping[str, Any]) -> list[str]:
    """One row a run: its configuration, role, and the figures the costs are taken on."""
    lines = [
        "| Product | Configuration | Role | CPU/request | Small p50 alone | Small p50 mixed |",
        "|---|---|---|---|---|---|",
    ]
    for r in result["runs"]:
        f = figures(r)
        lines.append(
            f"| {r['label']} | {r['configuration']} | {r['role']} | {_ms(f['cpu_ms'])} "
            f"| {_ms(f['p50_ms'])} | {_ms(f['p50_mixed_ms'])} |"
        )
    return lines


def cost_rows(result: Mapping[str, Any]) -> list[str]:
    """One row a product and feature: what it adds per request, over what. ``~`` marks a figure no
    larger than the drift between the product's two lean runs."""
    lines = [
        "| Product | Feature | Over | Added CPU/request | Added small p50 alone "
        "| Added small p50 mixed |",
        "|---|---|---|---|---|---|",
    ]
    for r in result["costs"]:
        head = f"| {r['label']} | {r['feature']} "
        if r["status"] == "NA":
            lines.append(head + "| - | NA | NA | NA |")
            continue
        lines.append(
            head + f"| {r['over']} | {_added(r, 'cpu_ms')} | {_added(r, 'p50_ms')} "
            f"| {_added(r, 'p50_mixed_ms')} |"
        )
    return lines


def cell_cost_rows(result: Mapping[str, Any]) -> list[str]:
    """One row a product, feature, shape and row bucket."""
    lines = [
        "| Product | Feature | Shape | Rows | Added CPU/request | Added p50 alone "
        "| Added p50 mixed |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in result["costs"]:
        if r["status"] == "NA":
            continue
        for key, f in r["added"]["cells"].items():
            cell = mw.key_cell(key)
            lines.append(
                f"| {r['label']} | {r['feature']} | {cell.shape} | {cell.rows:,} "
                f"| {f['cpu_ms']:+,.2f} | {f['p50_ms']:+,.2f} | {f['p50_mixed_ms']:+,.2f} |"
            )
    return lines


def na_rows(result: Mapping[str, Any]) -> list[str]:
    """What was not measured, and why."""
    lines = ["| Product | Feature | Why it is not measured |", "|---|---|---|"]
    for r in result["costs"]:
        if r["status"] == "NA":
            lines.append(f"| {r['label']} | {r['feature']} | {r['reason']} |")
    for feature, why in result["not_run"].items():
        lines.append(f"| {cc.LABEL['provisa']} | {feature} | {why} |")
    return lines


def tables(result: Mapping[str, Any]) -> str:
    parts = (
        (f"Runs ({mw.INTERNAL})", run_rows),
        (f"Cost of each feature, ms ({mw.INTERNAL})", cost_rows),
        (f"Cost by shape and rows, ms ({mw.INTERNAL})", cell_cost_rows),
        ("Not measured", na_rows),
    )
    return "\n\n".join(f"### {t}\n\n" + "\n".join(rows(result)) for t, rows in parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="measure every configuration of every product")
    cs.add_arguments(run)
    mw.add_arguments(run)
    show = sub.add_parser("tables", help="the markdown tables of a features.json")
    show.add_argument("features_json")
    args = parser.parse_args(argv)
    if args.command == "tables":
        print(tables(json.loads(Path(args.features_json).read_text())))
        return 0
    return run_all(args)


if __name__ == "__main__":
    sys.exit(main())
