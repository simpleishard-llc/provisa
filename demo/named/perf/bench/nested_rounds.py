# Copyright (c) 2026 Kenneth Stott
# Canary: 1e4e6cea-f736-43d0-8a7b-058c6fa25d5e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The tables of the nested comparison played in rounds on two databases (REQ-2396, REQ-2404): with
an index on the relationships' child key columns, and without (nested_index.py).

    python nested_rounds.py --indexed DIR ... --no-index DIR ... [--before FILE --after FILE]
    python nested_rounds.py --busy DIR ... --few DIR ...

Each DIR is one round: the output of one run of nested_bench.py, and every ``nested-PART.json`` in
it is read. The products are those the rounds played: Provisa and the ones it was compared with
(any of Hasura, PostGraphile and Apollo Server + Prisma), each case on every one of them. A figure is the median of its rounds with the lowest and the highest beside it. A
percentile past the request's time limit is written as that, and every step in which a request timed
out or failed is listed with how many did. A product that gives no answer within the time limit for
a case, at the gate (where it is then not timed) or in every request it was sent, is shown as "no
answer within limit" for that case, never dropped from it (REQ-2396, amended 2026-12-16). ``--before`` and ``--after`` are the two tables of
2026-12-13: the forms the second was slower on than the first are set beside the figures of now.

Beside each p50 and req/s figure is Provisa's difference from each other product with its 95%
interval and verdict (margin.py): ahead, behind, tie or undecided. A case is level or ahead of a
product when both its verdicts are ahead or tie, and behind when either is behind.

``--busy`` and ``--few`` are the rounds of the two draws of a zone (the stage nested-few-rows):
zones by their trips, and zones with fewer trips than the limit (``nf.sparse_zones``). Their tables
are the same, with the zones each case was drawn from, the statements a request sent again still
sent to PostgreSQL, and the first requests after a restart.
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from typing import Any

import cores
import margin as mg
import nested_forms as nf
from nested_report import table
from raw_bench import read_result
from statements import planless

Step = Mapping[str, Any]
Rows = list[Sequence[Any]]
# form, values in, clients
Case = tuple[str, str, int]
NAMED = {
    "provisa": "Provisa",
    "hasura": "Hasura",
    "postgraphile": "PostGraphile",
    "apollo": "Apollo Server + Prisma",
}
DATABASES = ("indexed", "no index")
DRAWS = ("busy", "few rows")
LEVEL, BEHIND = "level or ahead", "behind"
NO_ANSWER = "no answer within limit"


@dataclass(frozen=True)
class Figure:
    """One figure of a case over its rounds; infinite where it is past the limit."""

    values: tuple[float, ...]

    @property
    def middle(self) -> float:
        return median(self.values)

    def said(self, limit_s: float) -> str:
        return (
            f"{_number(self.middle, limit_s)} "
            f"({_number(min(self.values), limit_s)} to {_number(max(self.values), limit_s)})"
        )


def _number(value: float, limit_s: float) -> str:
    if math.isinf(value):
        return f"over {limit_s:g} s"
    if value and value < 10:
        return f"{value:.2f}"
    return f"{value:,.1f}" if value < 100 else f"{value:,.0f}"


def read(directories: Iterable[Path], part: str) -> list[dict[str, Any]]:
    """Part ``part`` of every round that played it, each named in ``run`` by the part and its count.
    A results page keeps a round's part as ``.json.xz``: its every request's time makes it tens of
    megabytes plain."""
    files = [d / f"nested-{part}.json{xz}" for d in directories for xz in ("", ".xz")]
    held = [read_result(f) for f in files if f.exists()]
    return [p | {"run": f"{part} {n}"} for n, p in enumerate(held, 1)]


def no_answer(step: Step) -> bool:
    """Whether a round gave no answer within the limit: the gate's time ran out on it (it was not
    timed then), or every request it was sent timed out."""
    return "failed" in step or (step["requests"] == 0 and step["timeouts"] > 0)


def past_limit(ms: float | None) -> float:
    return math.inf if ms is None else ms


FIGURES: dict[str, Callable[[Step], float]] = {
    "p50": lambda s: past_limit(s["p50_ms"]),
    "p95": lambda s: past_limit(s["p95_ms"]),
    "rps": lambda s: s["rps"],
    "server": lambda s: past_limit(s["cpu_ms_per_request"]["product"]),
    "postgresql": lambda s: past_limit(s["cpu_ms_per_request"]["postgresql"]),
}


@dataclass(frozen=True)
class Played:
    """A case's steps on one database, by product."""

    steps: Mapping[str, Sequence[Step]]
    # each margin is a bootstrap of thousands of draws: worked out once a case
    _margins: dict[tuple[str, str], mg.Margin] = field(
        default_factory=dict, compare=False, repr=False
    )

    def figure(self, product: str, name: str) -> Figure:
        return Figure(tuple(FIGURES[name](s) for s in self.steps[product]))

    def unanswered(self, product: str) -> int:
        """The rounds of ``product`` that gave no answer within the limit."""
        return sum(no_answer(s) for s in self.steps[product])

    def silent(self, product: str) -> bool:
        """Whether no round of ``product`` gave an answer within the limit."""
        return self.unanswered(product) == len(self.steps[product])

    def untimed(self, product: str) -> bool:
        """Whether a round of ``product`` was not timed: the gate's time ran out on it."""
        return any("failed" in s for s in self.steps[product])

    def figure_said(self, product: str, name: str, limit_s: float) -> str:
        if self.silent(product):
            return NO_ANSWER
        if self.untimed(product):
            return f"{NO_ANSWER} in {self.unanswered(product)} of {len(self.steps[product])} rounds"
        return self.figure(product, name).said(limit_s)

    def margin_said(self, competitor: str, name: str) -> str:
        """Provisa less ``competitor``, or that one of them has no figure to take it from."""
        if any(self.silent(p) or self.untimed(p) for p in ("provisa", competitor)):
            return NO_ANSWER
        return self.margin(competitor, name).said()

    @property
    def products(self) -> tuple[str, ...]:
        return tuple(p for p in ("provisa", *nf.COMPETITORS) if p in self.steps)

    def margin(self, competitor: str, name: str) -> mg.Margin:
        """Provisa less ``competitor`` on figure ``name`` with its interval and verdict."""
        if (competitor, name) not in self._margins:
            mine, theirs = (
                [mg.round_of(s) for s in self.steps[p]] for p in ("provisa", competitor)
            )
            seed = f"{mg.SEED}:{competitor}:{name}"
            self._margins[competitor, name] = mg.compare(mine, theirs, name, seed=seed)
        return self._margins[competitor, name]

    def standing(self, competitor: str) -> str:
        """Level or ahead when both verdicts are ahead or tie, behind when either is behind,
        else undecided. Where a side has no answer within the limit: level or ahead when the
        other product gave none in any round and Provisa answered in every one, behind the other
        way round, each over at least ``mg.MIN_ROUNDS`` rounds; else undecided."""
        sides = ("provisa", competitor)
        if any(self.silent(p) or self.untimed(p) for p in sides):
            rounds = min(len(self.steps[p]) for p in sides)
            mine, theirs = (self.unanswered(p) for p in sides)
            if rounds >= mg.MIN_ROUNDS and self.silent(competitor) and not mine:
                return LEVEL
            if rounds >= mg.MIN_ROUNDS and self.silent("provisa") and not theirs:
                return BEHIND
            return mg.UNDECIDED
        said = {self.margin(competitor, name).verdict for name in mg.FIGURES}
        if mg.BEHIND in said:
            return BEHIND
        return LEVEL if said <= {mg.AHEAD, mg.TIE} else mg.UNDECIDED

    def ahead(self, competitor: str) -> bool:
        """Whether Provisa is level with or ahead of ``competitor`` on both figures' verdicts."""
        return self.standing(competitor) == LEVEL


def products_of(rounds: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    """Provisa, then each product the rounds compared it with, in ``nf.COMPETITORS``' order."""
    played = {s["product"] for part in rounds for s in part["steps"]}
    other = played - {"provisa", *nf.COMPETITORS}
    if other:
        raise ValueError(f"{sorted(other)}: not a product of the nested comparison")
    if "provisa" not in played or len(played) < 2:
        raise ValueError(f"the rounds played on {sorted(played)} alone")
    return ("provisa", *(p for p in nf.COMPETITORS if p in played))


def cases(rounds: Iterable[Mapping[str, Any]]) -> dict[Case, Played]:
    rounds = list(rounds)
    products = products_of(rounds) if rounds else ()
    by: dict[Case, dict[str, list[Step]]] = defaultdict(lambda: defaultdict(list))
    for part in rounds:
        for s in steps_of(part):
            by[s["form"], s["values_in"], s["clients"]][s["product"]].append(s)
    for case, held in by.items():
        if set(held) != set(products):
            raise ValueError(f"{case}: played on {sorted(held)} alone, not on {list(products)}")
    return {case: Played(held) for case, held in by.items()}


def steps_of(part: Mapping[str, Any]) -> list[Step]:
    """A round's steps, a product's step of a form the gate's time ran out on at every client
    count the others played the form at: nested_bench.py writes it once, and does not time it.
    A product that failed a form at the gate for any other reason stops the report."""
    out = [s for s in part["steps"] if "failed" not in s]
    failed = [s for s in part["steps"] if "failed" in s]
    # a part with a failed step has the gate that failed it (a part that is not gated has none)
    late = {g["form"]: g["late"] for g in part["gate"] if "failed" in g} if failed else {}
    for s in failed:
        if s["product"] not in late[s["form"]]:
            raise ValueError(f"{s['form']}: {s['product']} failed: {s['failed']}")
    for s in failed:
        played = {
            o["clients"] for o in out if (o["form"], o["values_in"]) == (s["form"], s["values_in"])
        }
        out += [{**s, "clients": n} for n in sorted(played | {s["clients"]})]
    return out


def case_name(case: Case) -> str:
    form, values_in, _ = case
    return f"{form} (values in the {values_in})" if form == "mix" else form


def limit_of(rounds: Sequence[Mapping[str, Any]]) -> float:
    (limit,) = {s["limit_s"] for part in rounds for s in part["steps"] if "failed" not in s}
    return limit


def beside(
    played: Mapping[str, Mapping[Case, Played]],
    names: Sequence[str],
    limit_s: float,
    products: Sequence[str],
) -> Rows:
    """Each case: every figure of ``names`` on both databases, Provisa's then each other
    product's, and for p50 and req/s Provisa's difference from each with its interval."""
    out: Rows = []
    for case in next(iter(played.values())):
        row: list[Any] = [case_name(case), case[2]]
        for database in played:
            held = played[database].get(case)
            for name in names:
                row += figure_cells(held, name, limit_s, products)
        out.append(row)
    return out


def figure_cells(
    held: Played | None, name: str, limit_s: float, products: Sequence[str]
) -> list[str]:
    """Figure ``name`` of every product, then, for p50 and req/s, each difference."""
    cells = [held.figure_said(p, name, limit_s) if held else "not played" for p in products]
    if name in mg.FIGURES:
        cells += [held.margin_said(c, name) if held else "not played" for c in products[1:]]
    return cells


UNITS = {
    "p50": "p50 ms",
    "p95": "p95 ms",
    "rps": "req/s",
    "server": "server CPU ms",
    "postgresql": "PG CPU ms",
}


def figure_head(name: str, products: Sequence[str]) -> list[str]:
    head = [f"{NAMED[p]} {UNITS[name]}" for p in products]
    if name in mg.FIGURES:
        head += [f"Provisa less {NAMED[c]} {UNITS[name]} [95%]" for c in products[1:]]
    return head


def beside_head(
    names: Sequence[str], products: Sequence[str], sides: Sequence[str] = DATABASES
) -> list[str]:
    return [
        "Form",
        "Clients",
        *(f"{d}: {h}" for d in sides for n in names for h in figure_head(n, products)),
    ]


def count_rows(played: Mapping[str, Mapping[Case, Played]], products: Sequence[str]) -> Rows:
    out: Rows = []
    for competitor in products[1:]:
        for database, held in played.items():
            for clients in sorted({c[2] for c in held}):
                mine = [p.standing(competitor) for c, p in held.items() if c[2] == clients]
                counts = [mine.count(s) for s in (LEVEL, mg.UNDECIDED, BEHIND)]
                out.append([NAMED[competitor], database, clients, *counts, len(mine)])
    return out


def behind_rows(held: Mapping[Case, Played], limit_s: float, products: Sequence[str]) -> Rows:
    """The cases in which Provisa is not level with or ahead of every product: the products it is
    behind and those its verdict is undecided against, with the figures and their differences."""
    out: Rows = []
    for c, p in held.items():
        standing = {who: p.standing(who) for who in products[1:]}
        behind, unsure = (
            [NAMED[w] for w, s in standing.items() if s == k] for k in (BEHIND, mg.UNDECIDED)
        )
        if behind or unsure:
            figures = [cell for n in mg.FIGURES for cell in figure_cells(p, n, limit_s, products)]
            out.append([case_name(c), c[2], ", ".join(behind), ", ".join(unsure), *figures])
    return out


def unanswered_rows(rounds: Mapping[str, Sequence[Mapping[str, Any]]]) -> Rows:
    """Every step in which a request timed out or failed."""
    out: Rows = []
    for database, parts in rounds.items():
        for part in parts:
            for s in part["steps"]:
                # a step the gate's time ran out on was not timed: its form is in the list of
                # forms whose rows were not compared
                if "failed" not in s and (s["timeouts"] or s["errors"]):
                    case = (s["form"], s["values_in"], s["clients"])
                    said = "; ".join(s["error_samples"])
                    counts = [s["requests"], s["timeouts"], s["errors"], said]
                    out.append(
                        [
                            database,
                            part["run"],
                            case_name(case),
                            case[2],
                            NAMED[s["product"]],
                            *counts,
                        ]
                    )
    return out


def uncompared_rows(rounds: Mapping[str, Sequence[Mapping[str, Any]]]) -> Rows:
    """The forms whose rows were not compared, because a product had no answer to compare."""
    return [
        [database, part["run"], g["form"], ", ".join(NAMED[p] for p in g["failed"])]
        for database, parts in rounds.items()
        for part in parts
        for g in part["gate"]
        if "failed" in g
    ]


def scaling_rows(parts: Sequence[Mapping[str, Any]]) -> tuple[list[int], Rows]:
    by: dict[tuple[str, int, str], dict[int, list[Step]]] = defaultdict(lambda: defaultdict(list))
    for part in parts:
        for s in part["steps"]:
            by[s["form"], s["clients"], s["product"]][s["cpus"]].append(s)
    cpus = sorted({s["cpus"] for part in parts for s in part["steps"]})
    out: Rows = []
    for (form, clients, product), held in by.items():
        for name, said in (("rps", "req/s"), ("p50", "p50 ms")):
            figures = [Figure(tuple(FIGURES[name](s) for s in held[n])) for n in cpus]
            limit_s = held[cpus[0]][0]["limit_s"]
            cells = [f.said(limit_s) for f in figures]
            out.append([form, clients, NAMED[product], said, *cells])
    return cpus, sorted(out, key=lambda r: (r[0], r[1], r[3] != "req/s", r[2] != "Provisa"))


def pool_rows(parts: Sequence[Mapping[str, Any]]) -> Rows:
    by: dict[tuple[str, int, int], list[Step]] = defaultdict(list)
    for part in parts:
        for s in part["steps"]:
            by[s["form"], s["clients"], s["pool"]].append(s)
    out: Rows = []
    for (form, clients, pool), steps in sorted(by.items()):
        said = [
            Figure(tuple(FIGURES[n](s) for s in steps)).said(steps[0]["limit_s"])
            for n in ("rps", "p50", "p95")
        ]
        out.append([form, clients, pool, *said])
    return out


def slower_then(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[Case, tuple]:
    """The cases that lost a tenth or more of their requests a second on 2026-12-13."""

    def rates(part: Mapping[str, Any]) -> dict[Case, float]:
        return {
            (s["form"], s["values_in"], s["clients"]): s["rps"]
            for s in part["steps"]
            if s["product"] == "provisa" and "failed" not in s
        }

    was, then = rates(before), rates(after)
    return {c: (was[c], then[c]) for c in then if c in was and then[c] < 0.9 * was[c]}


_SCAN = re.compile(r"Seq Scan on (\w+).*?loops=(\d+)\)")
_TIME = re.compile(r"Execution Time: ([\d.]+) ms")


def plan_said(plan: str) -> tuple[str, str]:
    """What a plan took, and the tables it reads whole, each with how many times."""
    took = _TIME.search(plan)
    time = f"{float(took.group(1)):,.2f} ms" if took else plan.splitlines()[0]
    times: dict[str, int] = defaultdict(int)
    for name, loops in _SCAN.findall(plan):
        times[name] += int(loops)
    if not took:
        whole = sorted(set(re.findall(r"Seq Scan on (\w+)", plan)))
        return time, ", ".join(whole) or "none"
    return time, ", ".join(f"{t} x{n:,}" for t, n in sorted(times.items())) or "none"


# A statement of a request reads one of the bench's tables. What else the log holds beside a
# request (a product's own checks of its connection, the harness cancelling what was given up) is
# no part of it.
_READS = re.compile(r"\b(taxi_|bench_)")


def read_plans(row: Mapping[str, Any]) -> list[tuple[str, Any, str]]:
    """Each statement of a request that reads a table, with its values and its plan."""
    planned = [
        (q, v) for q, v in zip(row["sql"], row["parameters"], strict=True) if not planless(q)
    ]
    held = ((q, v, plan) for (q, v), plan in zip(planned, row["plans"], strict=True))
    return [(sql, values, plan) for sql, values, plan in held if _READS.search(sql)]


def plan_rows(parts: Mapping[str, Sequence[Mapping[str, Any]]]) -> Rows:
    out: Rows = []
    for database, held in parts.items():
        for part in held:
            for r in part["rows"]:
                said = [plan_said(plan) for _, _, plan in read_plans(r)]
                head = [r["form"], database, NAMED[r["product"]]]
                out.append([*head, "; ".join(t for t, _ in said), "; ".join(w for _, w in said)])
    return sorted(out, key=lambda r: (r[0].rpartition("_")[0], int(r[0].rpartition("_")[2])))


_BUFFERS = re.compile(r"Buffers: shared((?: \w+=\d+)+)")


def plan_buffers(plan: str) -> tuple[int, int]:
    """The shared buffers a statement's run found in memory and read, from its top node: the
    buffers of its planning are left out."""
    run = plan.split("\nPlanning", 1)[0]
    found = _BUFFERS.search(run)
    said = dict(kv.split("=") for kv in found.group(1).split()) if found else {}
    return int(said.get("hit", 0)), int(said.get("read", 0))


def plan_ms(plan: str) -> float:
    took = _TIME.search(plan)
    return float(took.group(1)) if took else math.inf


# The forms whose PostgreSQL work a request is set side by side for every product, so that a
# difference in the SQL each product writes shows (nested-bench-rerun, 2026-12-15).
SIDE_BY_SIDE = ("two_lists_100", "three_levels_100")


def postgresql_rows(
    played: Mapping[str, Mapping[Case, Played]],
    plans: Mapping[str, Sequence[Mapping[str, Any]]],
    limit_s: float,
    products: Sequence[str],
) -> Rows:
    """Each product's PostgreSQL CPU a request over the rounds, beside the statements it sent
    for one request, their time of one run and the shared buffers they found and read."""
    out: Rows = []
    for database, held in played.items():
        planned = {(r["form"], r["product"]): r for part in plans[database] for r in part["rows"]}
        for (form, values_in, clients), case in sorted(held.items(), key=lambda c: c[0][2]):
            if form not in SIDE_BY_SIDE or values_in != "variables":
                continue
            for product in products:
                cpu = case.figure(product, "postgresql").said(limit_s)
                head = [database, form, clients, NAMED[product], cpu]
                row = planned.get((form, product))
                if row is None:
                    # the rounds of this database read no plan of the form (a run of the many
                    # parents alone reads theirs)
                    out.append([*head, *["not planned"] * 4])
                    continue
                read = [plan for _, _, plan in read_plans(row)]
                hit = sum(plan_buffers(p)[0] for p in read)
                fetched = sum(plan_buffers(p)[1] for p in read)
                ms = _number(sum(plan_ms(p) for p in read), limit_s)
                out.append([*head, len(read), ms, f"{hit:,}", f"{fetched:,}"])
    return sorted(out, key=lambda r: (DATABASES.index(r[0]), SIDE_BY_SIDE.index(r[1]), r[2]))


def plan_texts(part: Mapping[str, Any]) -> str:
    """Every statement with its values and PostgreSQL's plan of it."""
    out = []
    for r in part["rows"]:
        out += [f"== {r['form']}, {NAMED[r['product']]}, {json.dumps(r['values'])}", ""]
        for sql, values, plan in read_plans(r):
            out += [sql, f"-- values: {json.dumps(values)}", "", plan, ""]
    return "\n".join(out) + "\n"


def reader_rows(parts: Mapping[str, Sequence[Mapping[str, Any]]]) -> Rows:
    """The SQL as the owner and as the role that may only read, on both databases."""
    out: Rows = []
    for database, held in parts.items():
        for part in held:
            for form, sql in part["sql"].items():
                owner, reader = sql.values()
                per_row = any("LATERAL" in s.upper() for s in reader)
                form_said = "per parent row" if per_row else "grouped"
                out.append([database, form, form_said, "yes" if owner == reader else "NO"])
    return out


def report(
    directories: Mapping[str, Sequence[Path]],
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
) -> str:
    lean = {d: read(directories[d], "lean") for d in DATABASES}
    every = [p for parts in lean.values() for p in parts]
    limit_s = limit_of(every)
    products = products_of(every)
    played = {d: cases(parts) for d, parts in lean.items()}
    rounds = ", ".join(f"{d} {len(parts)}" for d, parts in lean.items())
    others = " and ".join(NAMED[p] for p in products[1:])
    out = [f"Rounds: {rounds}. A request has {limit_s:g} s. Provisa against {others}.", ""]
    out += [
        "Each difference is Provisa's figure less the other's, with its 95% interval over the "
        f"rounds and its verdict; a tie holds zero within {mg.TIE_SHARE:.0%} of the other's figure, "
        f"and fewer than {mg.MIN_ROUNDS} rounds are undecided.",
        "",
    ]
    out += ["## Cases in which Provisa is level with or ahead on both figures", ""]
    head = ["Against", "Database", "Clients", "Level or ahead", "Undecided", "Behind", "Cases"]
    out += table(head, count_rows(played, products))
    pair = ("p50", "rps")
    out += ["## Each form, indexed and not", ""]
    out += table(beside_head(pair, products), beside(played, pair, limit_s, products))
    wide = {d: read(directories[d], "wide") for d in DATABASES}
    if all(wide.values()):
        wide_played = {d: cases(parts) for d, parts in wide.items()}
        out += [f"## Some or all of {nf.PARENTS:,} parents, each with its children", ""]
        out += table(beside_head(pair, products), beside(wide_played, pair, limit_s, products))
    for database in DATABASES:
        out += [f"## Where Provisa is behind or undecided on either figure: {database}", ""]
        head = ["Form", "Clients", "Behind", "Undecided"]
        head += [h for n in mg.FIGURES for h in figure_head(n, products)]
        out += table(head, behind_rows(played[database], limit_s, products))
    both = {d: [*lean[d], *wide[d]] for d in DATABASES}
    out += ["## Steps in which a request timed out or failed", ""]
    head = ["Database", "Run", "Form", "Clients", "Product", "Answered", "Timed out", "Failed"]
    out += table([*head, "What it said"], unanswered_rows(both))
    out += ["## Forms whose rows were not compared", ""]
    out += table(["Database", "Run", "Form", "No answer from"], uncompared_rows(both))
    cpu = ("server", "postgresql")
    out += ["## CPU a request", ""]
    out += table(beside_head(cpu, products), beside(played, cpu, limit_s, products))
    scaling = read(directories[DATABASES[0]], "scaling")
    if scaling:
        cpus, rows = scaling_rows(scaling)
        out += [f"## By CPUs, indexed ({len(scaling)} rounds)", ""]
        out += table(["Form", "Clients", "", "", *(f"{n} CPUs" for n in cpus)], rows)
        out += ["", *cores.lines(r for p in scaling for r in p["cores_by_cpus"].values())]
    if before is not None and after is not None:
        rows = []
        for case, rates in slower_then(before, after).items():
            now = played[DATABASES[0]][case].figure("provisa", "rps")
            rows.append([case_name(case), case[2], *(round(r) for r in rates), now.said(limit_s)])
        out += ["## Provisa's requests a second where 2026-12-13 was slower than before", ""]
        out += table(["Form", "Clients", "Before", "2026-12-13", "Now"], rows)
    aggregate = read(directories[DATABASES[0]], "aggregate")
    if aggregate:
        again = cases(aggregate)
        rows = [
            [c[0], c[2], *(x for n in pair for x in figure_cells(p, n, limit_s, products))]
            for c, p in again.items()
        ]
        out += ["## zone_aggregate_1 five times", ""]
        head = [h for n in pair for h in figure_head(n, products)]
        out += table(["Form", "Clients", *head], rows)
    pools = read(directories[DATABASES[0]], "pools")
    if pools:
        out += ["## Provisa's connections a worker", ""]
        out += table(["Form", "Clients", "Pool", "req/s", "p50 ms", "p95 ms"], pool_rows(pools))
    plans = {d: read(directories[d], "plans") for d in DATABASES}
    out += ["## Each statement run once alone: its time and its sequential scans", ""]
    head = [
        "Form",
        "Database",
        "Product",
        "Time of one run",
        "Sequential scans, by loops (a parallel scan counts each process)",
    ]
    out += table(head, plan_rows(plans))
    out += ["## PostgreSQL a request, side by side", ""]
    head = ["Database", "Form", "Clients", "Product", "PostgreSQL CPU ms a request"]
    head += ["Statements", "Time of one run ms", "Shared buffers hit", "Shared buffers read"]
    out += table(head, postgresql_rows(played, plans, limit_s, products))
    out += ["## The SQL Provisa sends as the tables' owner and as a role that may only read", ""]
    readers = {d: read(directories[d], "reader") for d in DATABASES}
    out += table(["Database", "Form", "Children are read", "The same SQL"], reader_rows(readers))
    proven = [*every, *[p for parts in wide.values() for p in parts], *aggregate, *pools]
    proven += [p for parts in (*plans.values(), *readers.values()) for p in parts]
    out = cores.under_tables(out, cores.lines(cores.of_part(p) for p in proven))
    return "\n".join(out) + "\n"


def zones_rows(rounds: Sequence[Mapping[str, Any]]) -> Rows:
    """The zones with few rows each case was drawn from: how many, and the fewest, the median and
    the most trips one has. Every round loads the same trips, so every round has the same zones."""
    first, *others = [p["sparse_zones"] for p in rounds]
    if any(o != first for o in others):
        raise ValueError("the rounds drew from different zones")
    out: Rows = []
    for form, zones in first.items():
        for name in ("pickups", "dropoffs"):
            trips = [z[name] for z in zones]
            out.append([form, len(zones), name, min(trips), median(trips), max(trips)])
    return out


def repeated_rows(parts: Mapping[str, Sequence[Mapping[str, Any]]]) -> Rows:
    """The statements that read a table for a request sent once before with the same values, over
    the rounds: none would be an answer from a cache."""
    by: dict[tuple[str, str, str], list[list[tuple[str, Any, str]]]] = defaultdict(list)
    for draw, held in parts.items():
        for part in held:
            for r in part["rows"]:
                by[r["form"], draw, r["product"]].append(read_plans(r))
    out: Rows = []
    for (form, draw, product), rounds in by.items():
        counts = sorted({len(read) for read in rounds})
        said = "no" if counts[0] else "YES"
        took = Figure(tuple(sum(plan_ms(p) for _, _, p in read) for read in rounds))
        sent = ", ".join(map(str, counts))
        out.append([form, draw, NAMED[product], sent, said, took.said(0)])
    return out


def first_rows(parts: Mapping[str, Sequence[Mapping[str, Any]]]) -> Rows:
    """The first request of each case after its product was restarted, over the restarts."""
    by: dict[tuple[str, str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for draw, held in parts.items():
        for part in held:
            for r in part["rows"]:
                by[r["form"], draw, r["product"]].append(r)
    out: Rows = []
    for (form, draw, product), rows in by.items():
        figures = [[r["ms"][0] for r in rows]]
        figures += [[r["cpu_ms"][0][k] for r in rows] for k in ("product", "postgresql")]
        cells = [Figure(tuple(f)).said(0) for f in figures]
        out.append([form, draw, NAMED[product], len(rows), *cells])
    return out


def report_draws(directories: Mapping[str, Sequence[Path]]) -> str:
    """The tables of the two draws of a zone, ``DRAWS``."""
    lean = {d: read(directories[d], "lean") for d in DRAWS}
    every = [p for parts in lean.values() for p in parts]
    limit_s, products = limit_of(every), products_of(every)
    played = {d: cases(parts) for d, parts in lean.items()}
    rounds = ", ".join(f"{d} {len(parts)}" for d, parts in lean.items())
    others = " and ".join(NAMED[p] for p in products[1:])
    out = [f"Rounds: {rounds}. A request has {limit_s:g} s. Provisa against {others}.", ""]
    out += ["## The zones with few rows", ""]
    head = ["Form", "Zones", "Trips", "Fewest", "Median", "Most"]
    out += table(head, zones_rows(lean[DRAWS[1]]))
    out += ["## Cases in which Provisa is level with or ahead on both figures", ""]
    head = ["Against", "Draw", "Clients", "Level or ahead", "Undecided", "Behind", "Cases"]
    out += table(head, count_rows(played, products))
    for title, names in (
        ("Latency and throughput", ("p50", "rps")),
        ("p95", ("p95",)),
        ("CPU a request", ("server", "postgresql")),
    ):
        out += [f"## {title}", ""]
        rows = beside(played, names, limit_s, products)
        out += table(beside_head(names, products, DRAWS), rows)
    out += ["## Steps in which a request timed out or failed", ""]
    head = ["Draw", "Run", "Form", "Clients", "Product", "Answered", "Timed out", "Failed"]
    out += table([*head, "What it said"], unanswered_rows(lean))
    out += ["## Forms whose rows were not compared", ""]
    out += table(["Draw", "Run", "Form", "No answer from"], uncompared_rows(lean))
    plans = {d: read(directories[d], "plans") for d in DRAWS}
    out += ["## A request sent again with the same values", ""]
    head = ["Form", "Draw", "Product", "Statements sent to PostgreSQL", "Answered from a cache"]
    out += table([*head, "Their time alone ms"], repeated_rows(plans))
    first = {d: read(directories[d], "compile") for d in DRAWS}
    out += ["## The first request after a restart", ""]
    head = ["Form", "Draw", "Product", "Restarts", "ms", "server CPU ms", "PG CPU ms"]
    out += table(head, first_rows(first))
    proven = cores.lines(cores.of_part(p) for p in every)
    return "\n".join(cores.under_tables(out, proven)) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The nested comparison's rounds, as tables.")
    parser.add_argument("--indexed", nargs="+", type=Path)
    parser.add_argument("--no-index", nargs="+", type=Path)
    parser.add_argument("--busy", nargs="+", type=Path)
    parser.add_argument("--few", nargs="+", type=Path)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--after", type=Path)
    parser.add_argument("--plans-to", type=Path, help="a directory for the plans as text")
    args = parser.parse_args(argv)
    given = [
        k
        for k in ("indexed", "no_index", "busy", "few", "before", "after", "plans_to")
        if getattr(args, k)
    ]
    if given == ["busy", "few"]:
        print(report_draws(dict(zip(DRAWS, (args.busy, args.few), strict=True))))
        return 0
    if given[:2] != ["indexed", "no_index"] or {"busy", "few"} & set(given):
        parser.error("give --indexed and --no-index, or --busy and --few alone")
    directories = dict(zip(DATABASES, (args.indexed, args.no_index), strict=True))
    for database, held in directories.items():
        for part in read(held, "plans") if args.plans_to else ():
            name = f"plans-{database.replace(' ', '-')}{'-wide' if _is_wide(part) else ''}.txt"
            (args.plans_to / name).write_text(plan_texts(part))
    earlier = [json.loads(p.read_text()) if p else None for p in (args.before, args.after)]
    print(report(directories, *earlier))
    return 0


def _is_wide(part: Mapping[str, Any]) -> bool:
    return any(r["form"].startswith(tuple(nf.WIDE)) for r in part["rows"])


if __name__ == "__main__":
    sys.exit(main())
