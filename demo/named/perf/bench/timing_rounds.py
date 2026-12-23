# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2c8e41-7a93-4f60-b1e8-93c4a07d6f25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The tables of the GraphQL comparison played in rounds (REQ-2396, amended 2026-12-13 and
2026-12-15): the lean timing of ``competitor_timing.py`` (trips_N and zone_trips_N, uncached)
and its mix with the variables drawn per request, on the database with the indexes on the
relationships' child keys and without them.

    python timing_rounds.py --indexed DIR ... --no-index DIR ...

Each DIR is one round: the output of one ``competitor_timing.py run`` (``timing.json``, or the
``timing.json.xz`` a results page keeps). Every figure is the median of its rounds. Beside it is
Provisa's difference from each other product with its 95% interval and verdict (margin.py): ahead,
behind, tie or undecided.

* The mix, the headline: p50 over every answer of the mix and requests a second, and p50 per cell
  (shape and rows), with the number of distinct variable sets the rounds played.
* The volume forms: p50 and requests a second at each client count.
* The verdicts counted, per product and database.
* Each product's best step on each form (the client count of the most requests a second): the
  load generator's share of its cores there, and a star where it reached the share that marks a
  step client-limited.
* Redis and the OTLP receiver apart: their CPU a request and the most memory each held.
"""

# Requirements: REQ-2396

from __future__ import annotations

import argparse
import math
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from statistics import median
from typing import Any

import competitor_check as cc
import competitor_stack as cs
import cores
import margin as mg
from nested_report import table
from raw_bench import read_result

DATABASES = ("indexed", "no index")
# The verdict of a case one side cannot be compared on (``unusable``).
UNCOMPARED = "uncompared"
Result = Mapping[str, Any]
# A volume case: form and clients
Case = tuple[str, int]


def read(directories: Iterable[Path]) -> list[dict[str, Any]]:
    """Every round's timing.json, in the order given."""
    out = []
    for d in directories:
        files = [d / name for name in ("timing.json", "timing.json.xz") if (d / name).exists()]
        if not files:
            raise FileNotFoundError(f"{d} holds no timing.json")
        out.append(read_result(files[0]))
    return out


def products_of(rounds: Sequence[Result]) -> list[str]:
    played = {r["product"] for result in rounds for r in result["throughput"]}
    return [p for p in cc.PRODUCTS if p in played]


def competitors(products: Sequence[str]) -> list[str]:
    return [p for p in products if p != "provisa"]


def _said(value: float) -> str:
    if math.isinf(value):
        return "no answer"
    if value and abs(value) < 10:
        return f"{value:.2f}"
    return f"{value:,.1f}" if abs(value) < 100 else f"{value:,.0f}"


def _figure(rounds: Sequence[mg.Round], name: str) -> str:
    if not rounds:
        return "-"
    values = [r.figure(name) for r in rounds]
    return f"{_said(median(values))} ({_said(min(values))} to {_said(max(values))})"


# --------------------------------------------------------------------------------------------
# The mix
# --------------------------------------------------------------------------------------------


def mix_round(row: Mapping[str, Any], cell: str | None = None) -> mg.Round:
    """One product's mix in one round as a round: every answer of the mix (or of one cell), its
    timeouts (the whole mix's), its nearest-rank median and requests a second."""
    held = row["took_ms"]["mixed"]
    took = held[cell] if cell is not None else [ms for v in held.values() for ms in v]
    timeouts = row.get("timeouts", 0) if cell is None else 0
    every = tuple(sorted(took)) + (math.inf,) * timeouts
    if not every:
        raise ValueError(f"{row['product']}: no answer of the mix to compare")
    return mg.Round(every, mg.nearest_rank(every, 0.5), row["rps"])


def mixes(rounds: Sequence[Result]) -> dict[str, list[Mapping[str, Any]]]:
    out: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for result in rounds:
        for row in result.get("mixed", []):
            out[row["product"]].append(row)
    return out


def mix_unusable(
    product: str, held: Sequence[Mapping[str, Any]], cell: str | None = None
) -> str | None:
    """Why a product's mix (or one cell of it) is not compared, None when it is: an answer other
    than the gate's in any round. A round that does not record its errors by cell taints every
    cell."""
    failed = 0
    for r in held:
        by_cell = r.get("errors_by_cell")
        if cell is None or by_cell is None:
            failed += r["errors"]
        else:
            failed += by_cell.get(cell, 0)
    return f"{cc.LABEL[product]}: {failed:,} answers not the gate's" if failed else None


def mix_rows(rounds: Sequence[Result], products: Sequence[str]) -> list[list[Any]]:
    """One row a competitor: Provisa's and its p50 and requests a second over the whole mix, each
    difference with its interval and verdict, or why it is not compared."""
    held = mixes(rounds)
    mine = [mix_round(r) for r in held["provisa"]]
    rows = []
    for other in competitors(products):
        theirs = [mix_round(r) for r in held[other]]
        if not mine or not theirs:
            continue
        why = [w for p in ("provisa", other) if (w := mix_unusable(p, held[p]))]
        if why:
            said = f"{'; '.join(why)}: {UNCOMPARED}"
            rows.append([cc.LABEL[other], *(["-", "-", said] * len(mg.FIGURES))])
            continue
        row: list[Any] = [cc.LABEL[other]]
        for name in mg.FIGURES:
            row += [
                _figure(mine, name),
                _figure(theirs, name),
                mg.compare(mine, theirs, name, seed=f"mix/{other}/{name}").said(),
            ]
        rows.append(row)
    return rows


def mix_cell_rows(rounds: Sequence[Result], products: Sequence[str]) -> list[list[Any]]:
    """One row a cell: each product's p50 under the mix, Provisa's difference from each."""
    held = mixes(rounds)
    cells = sorted(
        {c for r in held.get("provisa", []) for c in r["took_ms"]["mixed"]},
        key=lambda k: (k.split("/")[0], int(k.split("/")[1])),
    )
    rows = []
    for cell in cells:
        by = {
            p: [mix_round(r, cell) for r in held[p] if cell in r["took_ms"]["mixed"]]
            for p in products
        }
        row: list[Any] = [cell, sum(len(r.took_ms) for r in by["provisa"])]
        row += [_figure(by[p], "p50") for p in products]
        for o in competitors(products):
            why = [
                w
                for p in ("provisa", o)
                if (
                    w := mix_unusable(
                        p, [r for r in held[p] if cell in r["took_ms"]["mixed"]], cell
                    )
                )
            ]
            if why:
                row.append(f"{'; '.join(why)}: {UNCOMPARED}")
            elif by[o] and by["provisa"]:
                row.append(mg.compare(by["provisa"], by[o], "p50", seed=f"cell/{cell}/{o}").said())
            else:
                row.append("-")
        rows.append(row)
    return rows


def distinct_sets(rounds: Sequence[Result]) -> list[int]:
    return sorted({r["distinct_variable_sets"] for res in rounds for r in res.get("mixed", [])})


# --------------------------------------------------------------------------------------------
# The volume forms
# --------------------------------------------------------------------------------------------


def steps_by(rounds: Sequence[Result]) -> dict[str, dict[Case, list[Mapping[str, Any]]]]:
    """Every uncached step, by product and case, one a round."""
    out: dict[str, dict[Case, list[Mapping[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for result in rounds:
        for row in result["throughput"]:
            if row["mode"] != "uncached" or isinstance(row["steps"], Mapping):
                continue
            for s in row["steps"]:
                out[row["product"]][(row["form"], s["concurrency"])].append(s)
    return out


def _form_order(case: Case) -> tuple[int, int, str]:
    form, clients = case
    family, size = form.rsplit("_", 1)
    return (int(size), clients, family)


def unusable(product: str, held: Sequence[Mapping[str, Any]]) -> str | None:
    """Why a product's rounds of a case are not compared, None when they are: an answer other than
    the gate's in any round (its other answers are not a fair sample), or a round in which no
    answer ended in the window and none timed out."""
    failed = sum(s["errors"] for s in held)
    if failed:
        return f"{cc.LABEL[product]}: {failed:,} answers not the gate's"
    if any(not s["took_ms"] and not s["timeouts"] for s in held):
        return f"{cc.LABEL[product]}: no answer ended in a round's window"
    return None


def volume_rows(rounds: Sequence[Result], other: str) -> list[list[Any]]:
    """One row a form and client count: Provisa's and ``other``'s p50 and requests a second, each
    difference with its interval and verdict; a case either side cannot be compared on says why
    and is ``UNCOMPARED``."""
    steps = steps_by(rounds)
    rows = []
    for case in sorted(steps["provisa"], key=_form_order):
        if case not in steps[other]:
            continue
        why = [w for p in ("provisa", other) if (w := unusable(p, steps[p][case]))]
        if why:
            said = f"{'; '.join(why)}: {UNCOMPARED}"
            rows.append([case[0], case[1], *(["-", "-", said] * len(mg.FIGURES))])
            continue
        mine = [mg.round_of(s) for s in steps["provisa"][case]]
        theirs = [mg.round_of(s) for s in steps[other][case]]
        row: list[Any] = [case[0], case[1]]
        for name in mg.FIGURES:
            row += [
                _figure(mine, name),
                _figure(theirs, name),
                mg.compare(mine, theirs, name, seed=f"{case}/{other}/{name}").said(),
            ]
        rows.append(row)
    return rows


def verdict_of(said: str) -> str:
    return said.rsplit(" ", 1)[-1]


def count_rows(
    database: str, volume: Mapping[str, Sequence[Sequence[Any]]], mix: Sequence[Sequence[Any]]
) -> list[list[Any]]:
    """The verdicts counted, one row a competitor and figure: of the volume cases and of the mix."""
    rows = []
    kinds = (mg.AHEAD, mg.TIE, mg.BEHIND, mg.UNDECIDED, UNCOMPARED)
    for other, held in volume.items():
        mixed = {r[0]: r for r in mix}.get(cc.LABEL[other])
        for i, name in enumerate(mg.FIGURES):
            counted = Counter(verdict_of(r[4 + 3 * i]) for r in held)
            row = [database, cc.LABEL[other], name, *(counted[k] for k in kinds), len(held)]
            row.append(verdict_of(mixed[3 + 3 * i]) if mixed else "-")
            rows.append(row)
    return rows


# --------------------------------------------------------------------------------------------
# Best steps, and the services cores
# --------------------------------------------------------------------------------------------


def best_rows(rounds: Sequence[Result], products: Sequence[str]) -> list[list[Any]]:
    """One row a product and form: the client count of the most requests a second (the median of
    its rounds), the load generator's highest share of its cores there over the rounds, and a star
    where any round's step was client-limited."""
    steps = steps_by(rounds)
    rows = []
    for product in products:
        forms = sorted({f for f, _ in steps[product]}, key=lambda f: _form_order((f, 0)))
        for form in forms:
            by_clients = {c: s for (f, c), s in steps[product].items() if f == form}
            clients = max(by_clients, key=lambda c: median(s["rps"] for s in by_clients[c]))
            held = by_clients[clients]
            limited = any(s["client_limited"] for s in held)
            rows.append(
                [
                    cc.LABEL[product],
                    form,
                    clients,
                    median(s["rps"] for s in held),
                    max(s["harness_cpu_share"] for s in held),
                    "*" if limited else "",
                ]
            )
    return rows


def starred(rows: Iterable[Sequence[Any]]) -> list[Sequence[Any]]:
    return [r for r in rows if r[-1] == "*"]


def service_rows(rounds: Sequence[Result], products: Sequence[str]) -> list[list[Any]]:
    """One row a product: Redis's and the receiver's CPU ms a request (the median over its steps
    and rounds) while it ran, and the most memory each held by the end of its part over the
    rounds (MiB)."""
    steps = steps_by(rounds)
    rows = []
    for product in products:
        cpu = {
            name: [
                s["cpu_ms_per_request"][name]
                for held in steps[product].values()
                for s in held
                if s.get("cpu_ms_per_request", {}).get(name) is not None
            ]
            for name in (cs.REDIS, cs.RECEIVER, "postgresql")
        }
        peaks = {
            name: max(
                (
                    r["service_memory"][product][name]["peak_bytes"]
                    for r in rounds
                    if product in r.get("service_memory", {})
                ),
                default=None,
            )
            for name in (cs.REDIS, cs.RECEIVER, "postgresql")
        }
        rows.append(
            [
                cc.LABEL[product],
                *(median(cpu[n]) if cpu[n] else None for n in (cs.REDIS, cs.RECEIVER)),
                median(cpu["postgresql"]) if cpu["postgresql"] else None,
                *(
                    None if peaks[n] is None else round(peaks[n] / 2**20, 1)
                    for n in (cs.REDIS, cs.RECEIVER, "postgresql")
                ),
            ]
        )
    return rows


# --------------------------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------------------------


def _margin_head(name: str, other: str) -> list[str]:
    unit = "p50 ms" if name == "p50" else "req/s"
    return [f"Provisa {unit}", f"{cc.LABEL[other]} {unit}", f"Provisa less {cc.LABEL[other]}"]


def report(played: Mapping[str, Sequence[Result]]) -> str:
    """Every table of every database played."""
    out = [
        "Every figure is the median of the rounds, the lowest and highest in brackets. Each "
        "difference is Provisa's figure less the other's with its 95% interval (bootstrap over "
        f"rounds, each round's answers resampled) and verdict; fewer than {mg.MIN_ROUNDS} rounds "
        "on either side is undecided (margin.py).",
        "",
    ]
    counts: list[list[Any]] = []
    proven: list[Mapping[str, Any]] = []
    best_all: list[list[Any]] = []
    for database, rounds in played.items():
        if not rounds:
            continue
        products = products_of(rounds)
        proven += [cores.of_part(r["facts"]) for r in rounds]
        out += [f"## {database.capitalize()}: {len(rounds)} rounds", ""]
        sets = distinct_sets(rounds)
        out += [
            "### The mix (headline)",
            "",
            f"Distinct variable sets played a round: {', '.join(f'{n:,}' for n in sets)}.",
            "",
        ]
        mix = mix_rows(rounds, products)
        if mix:
            head = ["Against"]
            for name in mg.FIGURES:
                unit = "p50 ms" if name == "p50" else "req/s"
                head += [f"Provisa {unit}", f"Other {unit}", f"Provisa less other ({name})"]
            out += table(head, mix)
            cell_head = ["Cell", "Provisa answers", *(cc.LABEL[p] for p in products)]
            cell_head += [f"Provisa less {cc.LABEL[o]} (p50)" for o in competitors(products)]
            out += [
                "### The mix by cell, p50 ms",
                "",
                *table(cell_head, mix_cell_rows(rounds, products)),
            ]
        volume = {}
        for other in competitors(products):
            rows = volume_rows(rounds, other)
            volume[other] = rows
            head = ["Form", "Clients", *_margin_head("p50", other), *_margin_head("rps", other)]
            out += [f"### Volume forms against {cc.LABEL[other]}", "", *table(head, rows)]
        counts += count_rows(database, volume, mix)
        best = best_rows(rounds, products)
        best_all += best
        out += [
            "### Each product's best step",
            "",
            *table(
                ["Product", "Form", "Clients", "Req/s", "Load generator share", "Client-limited"],
                best,
            ),
        ]
        out += [
            "### Redis and the OTLP receiver, apart",
            "",
            *table(
                [
                    "While running",
                    "Redis CPU ms a request",
                    "Receiver CPU ms a request",
                    "PostgreSQL CPU ms a request",
                    "Redis peak MiB",
                    "Receiver peak MiB",
                    "PostgreSQL peak MiB",
                ],
                service_rows(rounds, products),
            ),
        ]
    kinds = ("ahead", "tie", "behind", "undecided", UNCOMPARED)
    out += [
        "## The verdicts counted",
        "",
        *table(["Database", "Against", "Figure", *kinds, "Cases", "Mix"], counts),
    ]
    stars = starred(best_all)
    out += [
        f"Best steps starred (client-limited): {len(stars)}"
        + ("." if not stars else ": " + "; ".join(f"{r[0]} {r[1]}" for r in stars) + "."),
        "",
        *cores.lines(proven),
    ]
    return "\n".join(out)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--indexed", nargs="*", default=[], type=Path)
    parser.add_argument("--no-index", nargs="*", default=[], type=Path)
    args = parser.parse_args(argv)
    if not args.indexed and not args.no_index:
        parser.error("name the rounds: --indexed DIR ... and/or --no-index DIR ...")
    played = {"indexed": read(args.indexed), "no index": read(args.no_index)}
    print(report(played))
    return 0


if __name__ == "__main__":
    sys.exit(main())
