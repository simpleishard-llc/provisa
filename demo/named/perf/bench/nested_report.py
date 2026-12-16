# Copyright (c) 2026 Kenneth Stott
# Canary: 9ad72ff2-7b00-436a-ab6c-f7366bd1879b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The tables of a nested run, Provisa beside Hasura (REQ-2396, REQ-2404): one table a question,
the cases in which Provisa is the slower first.

    python nested_report.py RESULT_DIR [--scaling DIR] [--before DIR] --earlier TIMING_DIR

``--before`` is the same run of an older product: the last column of the first tables. What a
first request costs to compile is not in here: it is internal (``nested-compile.json``).
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import cores
import nested_bench as nb
import nested_forms as nf
import nested_slower as sl
import serving

Rows = list[Sequence[Any]]
TITLES = {
    "lean": "Audit and tracing off, unrestricted caller",
    "restricted": "Audit and tracing off, role with a row filter and a masked column",
    "audited": "Each product's query log on, unrestricted caller",
}


def left_out_lines(part: Mapping[str, Any]) -> list[str]:
    """What a table's requests leave out, and why: the masked column, where PostGraphile plays the
    restricted role (nested_bench.UNNAMED_MASK)."""
    left_out = part["left_out"]
    if not left_out:
        return []
    columns = ", ".join(left_out)
    said = f"The column {columns} is left out of every product's requests: PostGraphile's role"
    return [f"{said} may not name it.", ""]


def table(head: Sequence[str], rows: Iterable[Sequence[Any]]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return [*out, ""]


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:,.2f}" if abs(value) < 100 else f"{value:,.0f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value).replace("|", "\\|").replace("\n", " ")


Step = Mapping[str, Any]


def pairs(steps: Iterable[Step]) -> list[tuple[sl.Key, Step, Step]]:
    """Each case's two steps, Provisa's first."""
    by: dict[sl.Key, dict[str, Step]] = {}
    for s in steps:
        by.setdefault(sl.key_of(s), {})[s["product"]] = s
    return [(k, p["provisa"], p["hasura"]) for k, p in by.items() if len(p) == 2]


def figures(s: Step) -> list[Any]:
    """p50, p95, requests a second, and a request's CPU in the server and in PostgreSQL."""
    if "failed" in s:
        return ["fails", "", "", "", ""]
    cpu = s["cpu_ms_per_request"]
    return [s["p50_ms"], s["p95_ms"], round(s["rps"]), cpu["product"], cpu["postgresql"]]


FIGURES = ["p50 ms", "p95 ms", "req/s", "server CPU ms", "PostgreSQL CPU ms"]


def both_heads(names: Sequence[str]) -> list[str]:
    return [f"{who} {n}" for who in ("Provisa", "Hasura") for n in names]


def cause(p: Step, h: Step) -> str:
    """The largest part of what Provisa spends more of, read from the two steps."""
    if "failed" in p:
        return f"no answer: {p['failed'][:110]}"
    mine, its = p["cpu_ms_per_request"], h["cpu_ms_per_request"]
    sql, server = mine["postgresql"] - its["postgresql"], mine["product"] - its["product"]
    said = []
    if sql > max(0.05, 0.1 * its["postgresql"]):
        said.append(f"SQL: {sql:+.2f} ms of PostgreSQL's CPU")
    if server > max(0.05, 0.1 * its["product"]):
        said.append(f"server: {server:+.2f} ms of CPU")
    if sql > server:
        said.sort(key=lambda t: not t.startswith("SQL"))
    else:
        said.sort(key=lambda t: not t.startswith("server"))
    served = p["served"]
    total = served["rust"] + served["python_kept"] + served["compiled"]
    if served["compiled"] > 0.001 * total:
        said.append(f"{served['compiled']} of {total} requests compiled")
    if served["python_kept"] > 0.001 * total:
        said.append(f"{served['python_kept']} of {total} answered by Python")
    if said:
        return "; ".join(said)
    if "postgresql" in p["limited_by"] or "postgresql" in h["limited_by"]:
        return "both wait for PostgreSQL's CPUs, and neither uses more of them"
    return "no more CPU than Hasura: within the spread of two runs, or waiting"


def slower_rows(directory: Path, earlier: Iterable[sl.Case]) -> tuple[Rows, int]:
    """The slower cases, worst first, each with its cause and the steps that take the longest."""
    steps = {}
    for name in (*sl.TABLES, sl.CARRIED):
        held = sl.part(directory, name)
        if held:
            steps.update({k: (p, h) for k, p, h in pairs(held["steps"])})
    rows: Rows = []
    lacking = 0
    for t in sl.traced(directory, earlier):
        if t.now is not None and not t.now.slower:
            continue
        lacking += bool(t.lacking)
        c = t.now or t.case
        p, h = steps[c.key]
        longest = []
        if t.breakdown:
            longest = sorted(t.breakdown["steps"], key=lambda s: -s["ms"])[:3]
        most = "; ".join(f"{s['step']} {_cell(float(s['ms']))} ms" for s in longest)
        rows.append(
            [
                c.key.setup,
                c.key.form,
                c.key.values_in,
                c.key.clients,
                "fails" if c.failed else c.provisa_ms,
                c.hasura_ms,
                round(c.provisa_rps),
                round(c.hasura_rps),
                cause(p, h),
                most or "MISSING",
            ]
        )
    return rows, lacking


def step_costs(directory: Path) -> Rows:
    """Over every slower case that was taken apart: how much each step takes, and its verdict."""
    rows = sl.breakdowns(directory)
    total: Counter[tuple[str, str]] = Counter()
    worst: dict[tuple[str, str], tuple[float, str]] = {}
    verdicts: dict[tuple[str, str], Mapping[str, str]] = {}
    for row in rows:
        for s in row["steps"]:
            key = (s["step"], s["language"])
            share = s["ms"] / row["mean_ms"]
            total[key] += share
            if share > worst.get(key, (0.0, ""))[0]:
                worst[key] = (share, sl.key_of(row).said())
            if s.get("verdict"):
                verdicts[key] = s["verdict"]
    count = max(1, len(rows))
    out: Rows = []
    for key, share in total.most_common():
        said = verdicts.get(key, {})
        most = worst.get(key, (0.0, ""))
        out.append(
            [
                key[0],
                key[1] or "none",
                f"{share / count:.1%}",
                f"{most[0]:.0%} in {most[1]}",
                said.get("compiled_as", ""),
                said.get("cheaper", ""),
                said.get("why", ""),
            ]
        )
    return out


def mix_rows(part: Mapping[str, Any], how: str) -> Rows:
    rows: Rows = []
    for s in part["steps"]:
        if s["form"] == nb.MIX and s["values_in"] == how:
            p50, p95, rps, server, database = figures(s)
            name = "Provisa" if s["product"] == "provisa" else "Hasura"
            rows.append([s["clients"], name, p50, p95, s["p99_ms"], rps, server, database])
    return sorted(rows, key=lambda r: (r[0], r[1] != "Provisa"))


def form_rows(part: Mapping[str, Any]) -> Rows:
    return [
        [k.form, k.clients, *figures(p), *figures(h)]
        for k, p, h in pairs(part["steps"])
        if k.form != nb.MIX
    ]


def served_rows(part: Mapping[str, Any]) -> Rows:
    """Who answered Provisa's timed requests of each form, over every client count."""
    by: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for s in part["steps"]:
        if s["product"] == "provisa" and s.get("served"):
            for k in ("rust", "python_kept", "compiled"):
                by[s["form"], s["values_in"]][k] += s["served"][k]
    return [
        [form, how, n["rust"], n["python_kept"], n["compiled"], serving.said(n)]
        for (form, how), n in by.items()
    ]


def compiled_rows(parts: Mapping[str, Mapping[str, Any]]) -> Rows:
    why: Counter[tuple[str, str, str, str]] = Counter()
    for name, part in parts.items():
        for s in part["steps"]:
            for said, n in ((s.get("served") or {}).get("compiled_for") or {}).items():
                reason, _, text = said.partition(": ")
                why[name, f"{s['form']} ({s['values_in']})", reason, text[:150]] += n
    by: dict[tuple[str, str, str], list[Any]] = {}
    for (name, form, reason, text), n in why.items():
        held = by.setdefault((name, form, reason), [0, 0, text])
        held[0] += n
        held[1] += 1
    return [
        [name, form, reason, n, documents, f"`{text}`"]
        for (name, form, reason), (n, documents, text) in by.items()
    ]


def band_rows(part: Mapping[str, Any]) -> Rows:
    """The forms whose answers differ in size, by the rows returned, at one client."""
    out: Rows = []
    for k, p, h in pairs(part["steps"]):
        if k.clients != 1 or "failed" in p or "failed" in h or k.form == nb.MIX:
            continue
        if len(p["by_rows"]) < 2:
            continue
        its = {b["rows_to"]: b for b in h["by_rows"]}
        for b in p["by_rows"]:
            other = its.get(b["rows_to"])
            if other:
                said = f"up to {b['rows_to']:,}"
                mine = [b["n"], b["p50_ms"], b["p95_ms"]]
                out.append([k.form, said, *mine, other["n"], other["p50_ms"], other["p95_ms"]])
    return out


def size_rows(part: Mapping[str, Any]) -> Rows:
    return [
        [k.form, round(p["rows_mean"]), round(p["bytes_mean"]), round(h["bytes_mean"])]
        for k, p, h in pairs(part["steps"])
        if k.clients == 1 and "failed" not in p and "failed" not in h and k.form != nb.MIX
    ]


def memory_rows(part: Mapping[str, Any]) -> Rows:
    """Each server's peak while it answers the largest size of a form."""
    out: Rows = []
    largest = {name: max(kind.sizes) for name, kind in nf.KINDS.items()}
    for k, p, h in pairs(part["steps"]):
        kind, _, size = k.form.rpartition("_")
        if k.form == nb.MIX or "failed" in p or int(size) != largest[kind]:
            continue
        mib = [round(s["memory_bytes"]["product"]["anonymous"] / 2**20) for s in (p, h)]
        out.append([k.form, k.clients, *mib])
    return out


def statement_rows(directory: Path, name: str, part: Mapping[str, Any]) -> Rows:
    """How much of the gap at one client is the SQL's and how much the server's."""
    held = sl.part(directory, "statements")
    if held is None:
        return []
    alone = {(r["form"], r["product"]): r for r in held["rows"] if r["setup"] == name}
    out: Rows = []
    for k, p, h in pairs(part["steps"]):
        if k.clients != 1 or k.form == nb.MIX:
            continue
        mine, its = alone.get((k.form, "provisa")), alone.get((k.form, "hasura"))
        if not mine or not its or "failed" in mine or "failed" in p or "failed" in h:
            continue
        gap, sql = p["p50_ms"] - h["p50_ms"], mine["p50_ms"] - its["p50_ms"]
        planning = [max(0.0, r["p50_ms"] - r["prepared_p50_ms"]) for r in (mine, its)]
        out.append(
            [k.form, mine["p50_ms"], its["p50_ms"], *planning]
            + [p["p50_ms"], h["p50_ms"], f"{gap:+.2f}", f"{sql:+.2f}", f"{gap - sql:+.2f}"]
        )
    return out


def scaling_rows(part: Mapping[str, Any]) -> Rows:
    by: dict[tuple[str, int, str], dict[int, Step]] = defaultdict(dict)
    for s in part["steps"]:
        by[s["form"], s["clients"], s["product"]][s["cpus"]] = s
    cpus = sorted({s["cpus"] for s in part["steps"]})
    out: Rows = []
    for (form, clients, product), held in by.items():
        first, last = held[cpus[0]], held[cpus[-1]]
        times = last["rps"] / first["rps"]
        limits = sorted({x for s in held.values() for x in s["limited_by"] if x != "product"})
        name = "Provisa" if product == "provisa" else "Hasura"
        rates = [round(held[n]["rps"]) for n in cpus]
        out.append([form, clients, name, *rates, f"{times:.1f}x", ", ".join(limits)])
    return sorted(out, key=lambda r: (r[0], r[1], r[2] != "Provisa"))


def before_rows(now: Mapping[str, Any], before: Mapping[str, Any]) -> Rows:
    old = {k: p for k, p, _ in pairs(before["steps"])}
    out: Rows = []
    for k, p, h in pairs(now["steps"]):
        was = old.get(k)
        if was is None:
            continue
        row: list[Any] = [k.form, k.values_in, k.clients]
        for s in (was, p, h):
            p50, _, rps, server, _ = figures(s)
            row += [p50, rps, server]
        out.append(row)
    return out


def report(
    directory: Path,
    earlier: Sequence[sl.Case] = (),
    scaling: Path | None = None,
    before: Path | None = None,
) -> str:
    parts = {n: p for n in sl.TABLES if (p := sl.part(directory, n)) is not None}
    out: list[str] = []
    rows, lacking = slower_rows(directory, earlier)
    out += [f"## Where Provisa is slower ({len(rows)} cases, {lacking} not taken apart)", ""]
    head = ["Run", "Form", "Values in", "Clients", "Provisa p50 ms", "Hasura p50 ms"]
    out += table([*head, "Provisa req/s", "Hasura req/s", "Cause", "Longest steps"], rows)
    costs = step_costs(directory)
    if costs:
        out += ["## What is in the path of the slower cases", ""]
        head = ["Step", "Language", "Mean share of a request", "Most", "Can become"]
        out += table([*head, "Cheaper", "Why"], costs)
    lean = parts["lean"]
    for how, title in ((nb.VARIABLES, "values as variables"), (nb.TEXT, "values in the text")):
        for name, part in parts.items():
            mix = mix_rows(part, how)
            if mix:
                out += [f"## The warm mix, {title}: {TITLES[name].lower()}", ""]
                out += table(["Clients", "", "p50 ms", "p95 ms", "p99 ms", *FIGURES[2:]], mix)
    out += ["## Who answered Provisa's timed requests", ""]
    head = ["Form", "Values in", "Rust, kept plan", "Python, kept plan", "Compiled", "Served by"]
    out += table(head, served_rows(lean))
    compiled = compiled_rows(parts)
    if compiled:
        out += ["## Timed requests that compiled", ""]
        head = ["Run", "Form", "Reason", "Compiles", "Documents", "One of them"]
        out += table(head, compiled)
    for name, part in parts.items():
        out += [f"## Each form: {TITLES[name].lower()}", ""]
        out += left_out_lines(part)
        out += table(["Form", "Clients", *both_heads(FIGURES)], form_rows(part))
    if before is not None and (old := sl.part(before, "lean")) is not None:
        out += ["## Before and after", ""]
        shown = ("p50 ms", "req/s", "server CPU ms")
        ends = [f"{who} {n}" for who in ("Before", "Now", "Hasura") for n in shown]
        out += table(["Form", "Values in", "Clients", *ends], before_rows(lean, old))
    out += ["## Draws whose answers differ in size, by the rows returned (one client)", ""]
    head = ["Form", "Rows", *both_heads(["n", "p50 ms", "p95 ms"])]
    out += table(head, band_rows(lean))
    for name, part in parts.items():
        split = statement_rows(directory, name, part)
        if split:
            out += [f"## The statement alone, and the server: {TITLES[name].lower()}", ""]
            head = ["Form", "Provisa's SQL alone ms", "Hasura's SQL alone ms"]
            head += ["of it parse and plan, Provisa", "parse and plan, Hasura"]
            head += ["Provisa p50 ms", "Hasura p50 ms", "Gap ms", "Gap, SQL", "Gap, server"]
            out += table(head, split)
    flags = sl.part(directory, "flags")
    if flags:
        out += ["## Defaults in which the two differ", ""]
        listed = [
            [r["flag"], r["provisa"], r["hasura"], r["setting"], r["provisa_matched"], r["note"]]
            for r in flags["rows"]
        ]
        head = ["", "Provisa as shipped", "Hasura as shipped", "Setting that makes them match"]
        out += table([*head, "Provisa with the settings", "Note"], listed)
    wide = sl.part(scaling or directory, "scaling")
    if wide:
        out += ["## Requests a second by CPUs", ""]
        cpus = sorted({s["cpus"] for s in wide["steps"]})
        head = ["Form", "Clients", "", *(f"{n} CPUs" for n in cpus), "First to last", "Also full"]
        out += table(head, scaling_rows(wide))
        out += ["", *cores.lines(wide["cores_by_cpus"].values())]
    out += ["## Bytes of the answer", ""]
    out += table(["Form", "Rows", "Provisa bytes", "Hasura bytes"], size_rows(lean))
    out += ["## Memory at the largest size of each form", ""]
    out += table(["Form", "Clients", "Provisa MiB", "Hasura MiB"], memory_rows(lean))
    warm = [
        f
        for p in (*parts.values(), sl.part(directory, sl.CARRIED) or {})
        for f in p.get("warm_failures", [])
    ]
    if warm:
        out += ["## Requests that failed while a server was warming up", ""]
        listed = [
            [f["setup"], f["product"], f["errors"], f["requests"], "; ".join(f["error_samples"])]
            for f in warm
        ]
        out += table(["Run", "Product", "Failed", "Answered", "What the client saw"], listed)
    out += ["## What a product cannot express", ""]
    out += [f"- {k.replace('/', ', ')}: {v}" for k, v in lean["not_expressible"].items()]
    out += [f"- {k}: {v}" for k, v in nf.NOT_COMPARED.items()]
    out = cores.under_tables(out, cores.lines(cores.of_part(p) for p in parts.values()))
    return "\n".join(out) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The tables of a nested run.")
    parser.add_argument("results")
    parser.add_argument("--earlier", nargs="*", default=[])
    parser.add_argument("--scaling", type=Path)
    parser.add_argument("--before", type=Path)
    args = parser.parse_args(argv)
    earlier = sl.read_earlier(args.earlier)
    print(report(Path(args.results), earlier, args.scaling, args.before))
    return 0


if __name__ == "__main__":
    sys.exit(main())
