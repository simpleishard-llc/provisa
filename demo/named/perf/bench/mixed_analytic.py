# Copyright (c) 2026 Kenneth Stott
# Canary: 657188de-0dd0-4cea-a0fb-5b78736ee426
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""A 1-row read beside an analytic load, through each product (REQ-2396 claim 3, which verifies
claim 2: a single-source query sent straight to its source keeps database speed while analytic
queries run).

The stack is ``engine_bench.py``'s: TPC-H at one scale factor, its tables split across two live
PostgreSQL databases, sales (customer, orders, nation, region) and supply (lineitem, part, partsupp,
supplier); Trino 481 and the PostgreSQL engine on the same cores, one at a time; a Provisa server on
each engine (the PostgreSQL one only attaches the sources to its engine, then is frozen).

Two small reads, each answering one row:

* **S1**: one order by its key, from sales alone.
* **X1**: one line of one order with the order's date, a join of sales and supply.

The products, each a group with its own analytic load:

* **provisa**: Provisa on Trino over pgwire. S1 goes straight to sales (``provisa_direct``); X1 is
  federated through Trino (``provisa_federated``). The load goes through Provisa too. The source
  floor (``source``: S1 sent straight to sales) is timed in this group, beside the same load.
* **trino**: plain Trino over its HTTP protocol, the sources attached as the catalogs Provisa made;
  S1 and X1, and the load, sent to Trino.
* **pg_fdw**: plain PostgreSQL with postgres_fdw: the PostgreSQL engine, its foreign tables the ones
  Provisa attached; S1, X1 and the load sent to it straight.

The analytic load: ``--load-clients`` clients (fixed concurrency), each looping over the
cross-source TPC-H queries ``LOAD_QUERIES`` in an order of its own, one query at a time on a
connection of its own, for as long as the group's loaded steps run.

The run, for one scale factor. Everything before the timing is staging, never timed:

1. **Load** (``engine_bench.Stack.load``): DuckDB's dbgen makes the tables, each source's copied in
   with primary keys and analysed. DuckDB answers every query: the reference answers.
2. **Start.** Both Provisa servers start (the PostgreSQL engine's foreign tables are made here).
   The run reads Trino's catalogs and the engine's foreign tables, and Provisa's route for each
   read (``POST /data/explain``): S1 must go DIRECT, X1 to the ENGINE.
3. **Gate.** Each read once on each arm, checked against the source's answer (S1) or Trino's (X1);
   each load query once on each group, checked against DuckDB's. A read that answers differently
   is not timed on that arm; a load query that fails on any group is left out of every group's
   load, so every product carries the same load.
4. **Timing.** In each round, groups in a rotated order. For each group, its engine and server
   running and everything else frozen (cgroup freezer): first quiet, each arm at each client count
   (``--clients``) for ``--warm-s`` untimed then ``--window-s`` timed, each client a process of its
   own sending its next request when its answer is in; then the load starts, runs ``--load-warm-s``
   untimed and ``--load-window-s`` alone (the load-alone window: its queries a second and the CPU
   it uses), and every step is played again beside it. Each step reads the CPU of the engine,
   Provisa and both sources from their cgroups, and how busy the clients' cores were.

What is reported, per arm and client count: the small read's p50 and p95 quiet and beside the load
(medians over rounds), loaded less quiet with its 95% interval and verdict (margin.py), and the CPU
a request: every part's CPU over the step less what it used over as long in a baseline window, by
the requests sent; quiet, the baseline is the group's idle window (``--idle-s``, before its quiet
steps: Trino's JVM uses CPU with no query), beside the load it is the load-alone window. The load's own queries a
second, alone and beside each arm, show what the small reads cost it. These results are internal
analysis until the maintainer publishes them (``INTERNAL``).

    PYTHONPATH=.:demo/named/perf/bench .venv/bin/python demo/named/perf/bench/mixed_analytic.py \\
        run --out ~/out/mixed --scale 1
    ... mixed_analytic.py tables ~/out/mixed/mixed-workload-sf1.json
"""

# Requirements: REQ-2396

from __future__ import annotations

import argparse
import datetime as dt
import json
import multiprocessing
import os
import re
import statistics
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import margin as mg
import tpch_queries as tq

INTERNAL = "internal analysis: not published until the maintainer says so"

READS: dict[str, str] = {
    "S1": (
        "select o_orderkey, o_custkey, o_orderstatus, o_totalprice, o_orderdate "
        "from {s}orders where o_orderkey = 7"
    ),
    "X1": (
        "select o_orderkey, o_orderdate, l_linenumber, l_quantity, l_extendedprice "
        "from {s}orders, {s}lineitem "
        "where o_orderkey = l_orderkey and o_orderkey = 7 and l_linenumber = 1"
    ),
}
#: The analytic load: cross-source TPC-H joins both engines answer in seconds at scale factor 1
#: (engines-2026-12-17.md).
LOAD_QUERIES = (3, 5, 10, 12)

PROVISA, TRINO, PG_FDW = "provisa", "trino", "pg_fdw"
GROUPS = (PROVISA, TRINO, PG_FDW)
#: The engine each group runs on, in engine_bench's names.
ENGINE_OF = {PROVISA: "trino", TRINO: "trino", PG_FDW: "pg"}


@dataclass(frozen=True)
class Arm:
    name: str
    group: str
    read: str


ARMS: tuple[Arm, ...] = (
    Arm("source", PROVISA, "S1"),
    Arm("provisa_direct", PROVISA, "S1"),
    Arm("provisa_federated", PROVISA, "X1"),
    Arm("trino", TRINO, "S1"),
    Arm("trino", TRINO, "X1"),
    Arm("pg_fdw", PG_FDW, "S1"),
    Arm("pg_fdw", PG_FDW, "X1"),
)
ARM_LABEL = {
    "source": "PostgreSQL itself (floor)",
    "provisa_direct": "Provisa direct",
    "provisa_federated": "Provisa federated (Trino)",
    "trino": "Trino",
    "pg_fdw": "PostgreSQL with postgres_fdw",
}
#: The route Provisa must take for each of its arms.
ROUTE_WANTED = {"provisa_direct": "DIRECT", "provisa_federated": "ENGINE"}

CLIENTS = (1, 16, 64)
ROUNDS = 3
WARM_S = 2.0
WINDOW_S = 8.0
LOAD_CLIENTS = 4
LOAD_WARM_S = 20.0
LOAD_WINDOW_S = 30.0
#: The idle window before a group's quiet steps: what each part uses with no request (Trino's JVM
#: is never idle), taken out of each quiet step's CPU.
IDLE_S = 10.0
SEED = 2396
#: The timed requests each client sends at the least, however long the window.
LEAST_TIMED = 3
#: How long one small read may take before its step gives up on its clients.
READ_TIMEOUT_S = 120.0
#: How long a load query may take (each is seconds at scale factor 1).
LOAD_TIMEOUT_S = 600.0
#: The X-Trino-Source of the bench's own statements to Trino.
BENCH_SOURCE = "provisa-bench-mixed"
#: The engine and Provisa are settled (no query running) under this many CPUs each: a load query
#: keeps several busy.
SETTLE_CPU = 0.5
#: The clients' cores were the limit of a step when busy this share of the time.
HARNESS_LIMIT = 0.9

_TABLE = re.compile(r"\{s\}([a-z]+)")


# --------------------------------------------------------------------------------------------
# Each product's spelling
# --------------------------------------------------------------------------------------------


def sources_of(sql: str) -> set[str]:
    return {tq.PLACEMENT[t] for t in _TABLE.findall(sql)}


def render(sql: str, prefix: Callable[[str], str]) -> str:
    """``sql`` with each table ``{s}name`` written ``prefix(name) + name``."""
    return _TABLE.sub(lambda m: prefix(m.group(1)) + m.group(1), sql)


def provisa_text(sql: str) -> str:
    """As a client of Provisa writes it: each table in the domain ``tpch``."""
    import engine_bench as eb

    return render(sql, lambda _t: f"{eb.DOMAIN}.")


def source_text(sql: str) -> str:
    return render(sql, lambda _t: "")


def trino_text(sql: str, catalogs: Mapping[str, str]) -> str:
    """Each table in its source's catalog (``catalogs``: source to catalog), schema public."""
    return render(sql, lambda t: f'"{catalogs[tq.PLACEMENT[t]]}".public.')


def fdw_text(sql: str, schemas: Mapping[str, str]) -> str:
    """Each table as the engine's foreign table (``schemas``: table to its schema)."""
    return render(sql, lambda t: f'"{schemas[t]}".')


def load_text(number: int, prefix: Callable[[str], str], scale: float) -> str:
    """Load query ``number`` with each table written ``prefix(table) + table``."""
    return render(tq.ALL[number], prefix).replace("{fraction}", tq.fraction(scale)).strip()


def prefix_of(group_or_arm: str, names: Mapping[str, Any]) -> Callable[[str], str]:
    """How ``group_or_arm`` writes a table: ``names`` holds Trino's catalogs and the foreign
    tables' schemas."""
    import engine_bench as eb

    if group_or_arm in (PROVISA, "provisa_direct", "provisa_federated"):
        return lambda _t: f"{eb.DOMAIN}."
    if group_or_arm == TRINO:
        return lambda t: f'"{names["catalogs"][tq.PLACEMENT[t]]}".public.'
    if group_or_arm == PG_FDW:
        return lambda t: f'"{names["fdw"][t]}".'
    if group_or_arm == "source":
        return lambda _t: ""
    raise ValueError(f"no spelling for {group_or_arm}")


def statement(arm: Arm, names: Mapping[str, Any]) -> str:
    return render(READS[arm.read], prefix_of(arm.name, names))


def catalogs_of(tables: Mapping[str, Iterable[str]]) -> dict[str, str]:
    """Each source's Trino catalog: the one catalog holding every table of the source in schema
    public (``tables``: catalog to its table names). Raises when a source has none, or more."""
    out = {}
    for source in tq.SOURCES:
        wanted = {t for t, s in tq.PLACEMENT.items() if s == source}
        holding = sorted(c for c, names in tables.items() if wanted <= set(names))
        if len(holding) != 1:
            raise ValueError(
                f"source {source}: {len(holding)} Trino catalogs hold its tables "
                f"({', '.join(holding) or 'none'})"
            )
        out[source] = holding[0]
    return out


def fdw_schemas(relations: Iterable[Mapping[str, str]]) -> dict[str, str]:
    """Each TPC-H table's schema in the PostgreSQL engine, as a foreign table (``relations``:
    ``Stack.engine_relations``). Raises when a table has no foreign table, or more than one."""
    found: dict[str, list[str]] = {t: [] for t in tq.PLACEMENT}
    for r in relations:
        if r["kind"] == "f" and r["name"] in found:
            found[r["name"]].append(r["schema"])
    wrong = {t: s for t, s in found.items() if len(s) != 1}
    if wrong:
        raise ValueError(f"foreign tables in the PostgreSQL engine, not one each: {wrong}")
    return {t: s[0] for t, s in found.items()}


# --------------------------------------------------------------------------------------------
# Answers and routes
# --------------------------------------------------------------------------------------------


def _value(v: Any) -> Any:
    """One value as every product's is compared: a number as a float (Trino's HTTP protocol sends a
    decimal as a string), a date as its ISO text, a string without its trailing blanks."""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float, Decimal)):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return v.rstrip()
    return v


def normalized(rows: Iterable[Sequence[Any]]) -> list[tuple[Any, ...]]:
    return [tuple(_value(v) for v in row) for row in rows]


def answer_check(answers: Mapping[str, Any], reference: str) -> dict[str, str | None]:
    """Each answer against ``reference``'s: None when the same rows (engine_bench's check), else
    what differs. ``answers``: name to its rows, or to ``{"error": text}``."""
    import engine_bench as eb

    want = answers[reference]
    out: dict[str, str | None] = {}
    for name, got in answers.items():
        if isinstance(got, Mapping):
            out[name] = f"error: {got['error']}"
        elif isinstance(want, Mapping):
            out[name] = f"reference {reference} erred: {want['error']}"
        elif not want:
            out[name] = f"reference {reference} answered no rows"
        else:
            out[name] = eb.answer_difference(normalized(want), normalized(got))
    return out


def explained(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Provisa's route for one statement, from ``POST /data/explain``'s answer."""
    statements = doc["statements"]
    if len(statements) != 1:
        raise ValueError(f"the explain described {len(statements)} statements, not one")
    s = statements[0]
    return {
        "route": s["route"],
        "route_reason": s["route_reason"],
        "sources": s["sources"],
        "native": s["stages"]["native"],
    }


def route_problems(routes: Mapping[str, Mapping[str, Any]]) -> list[str]:
    return [
        f"{arm}: route {routes[arm]['route']}, {wanted} wanted"
        for arm, wanted in ROUTE_WANTED.items()
        if routes[arm]["route"] != wanted
    ]


# --------------------------------------------------------------------------------------------
# Order, steps and the load's figures
# --------------------------------------------------------------------------------------------


def group_order(round_: int) -> list[str]:
    k = round_ % len(GROUPS)
    return [*GROUPS[k:], *GROUPS[:k]]


def timed_over(began: float, until: float, timed: int, least: int) -> bool:
    """Whether a client's timed part is over before a request it would begin at ``began``."""
    return began >= until and timed >= least


def step_rate(parts: Iterable[Mapping[str, Any]]) -> float:
    """Each client's timed requests over its own timed seconds, summed over the clients."""
    return sum(len(p["took_ms"]) / p["timed_s"] for p in parts if p["timed_s"] > 0)


def percentile(values: Sequence[float], p: float) -> float:
    import engine_bench as eb

    return eb.percentile(values, p)


def step_figures(took_ms: Sequence[float], rps: float) -> dict[str, Any]:
    if not took_ms:
        return {"p50_ms": None, "p95_ms": None, "rps": 0.0, "requests": 0}
    return {
        "p50_ms": percentile(took_ms, 50),
        "p95_ms": percentile(took_ms, 95),
        "rps": rps,
        "requests": len(took_ms),
    }


def load_window(samples: Iterable[Mapping[str, Any]], t0: float, t1: float) -> dict[str, Any]:
    """The load queries that ended between ``t0`` and ``t1`` (epoch seconds): how many answered,
    how many erred, answered a second, and their median seconds."""
    ended = [s for s in samples if t0 <= s["began"] + s["seconds"] <= t1]
    ok = [s["seconds"] for s in ended if s["error"] is None]
    return {
        "queries": len(ok),
        "errors": len(ended) - len(ok),
        "per_s": len(ok) / (t1 - t0) if t1 > t0 else 0.0,
        "median_s": statistics.median(ok) if ok else None,
    }


def cpu_total(cpu_s: Mapping[str, float]) -> float:
    return sum(cpu_s.values())


def cpu_ms_a_request(cpu_s: Mapping[str, float], sent: int) -> float | None:
    return cpu_total(cpu_s) * 1000 / sent if sent else None


def added_parts_ms(
    step_cpu: Mapping[str, float],
    step_wall_s: float,
    base_cpu: Mapping[str, float],
    base_wall_s: float,
    sent: int,
) -> dict[str, float] | None:
    """Each part's CPU ms a request over a baseline: the step's CPU less what the part used over as
    long in the baseline window (idle for a quiet step, the load alone for a loaded one), by the
    requests sent."""
    if not sent:
        return None
    return {
        k: (v - base_cpu[k] * step_wall_s / base_wall_s) * 1000 / sent for k, v in step_cpu.items()
    }


def added_cpu_ms(
    step_cpu: Mapping[str, float],
    step_wall_s: float,
    base_cpu: Mapping[str, float],
    base_wall_s: float,
    sent: int,
) -> float | None:
    """Every part's CPU ms a request over the baseline (``added_parts_ms``), summed."""
    parts = added_parts_ms(step_cpu, step_wall_s, base_cpu, base_wall_s, sent)
    return None if parts is None else sum(parts.values())


# --------------------------------------------------------------------------------------------
# Figures over rounds
# --------------------------------------------------------------------------------------------


def steps_of(
    result: Mapping[str, Any], arm: str, read: str, clients: int, loaded: bool
) -> list[Mapping[str, Any]]:
    return [
        s
        for s in result["steps"]
        if s["arm"] == arm
        and s["read"] == read
        and s["clients"] == clients
        and s["loaded"] == loaded
    ]


def _median(values: Iterable[float | None]) -> float | None:
    held = [v for v in values if v is not None]
    return statistics.median(held) if held else None


def cell(
    result: Mapping[str, Any], arm: str, read: str, clients: int, *, loaded: bool
) -> dict[str, Any] | None:
    """One arm at one client count, quiet or loaded: medians over its rounds."""
    every = steps_of(result, arm, read, clients, loaded)
    steps = [s for s in every if s["took_ms"]]
    if not steps:
        return None
    return {
        "p50_ms": statistics.median(s["p50_ms"] for s in steps),
        "p95_ms": statistics.median(s["p95_ms"] for s in steps),
        "rps": statistics.median(s["rps"] for s in steps),
        "cpu_ms": _median(cpu_ms_a_request(s["cpu_s"], s["sent"]) for s in steps),
        "added_cpu_ms": _median(s.get("added_cpu_ms") for s in steps),
        "parts_ms": {
            k: _median(s["added_parts_ms"][k] for s in steps if s.get("added_parts_ms"))
            for k in steps[0]["cpu_s"]
        },
        "harness_busy": max(s["harness_busy"] for s in steps),
        "load_per_s": _median(s["load"]["per_s"] for s in steps if s.get("load")),
        "rounds": len(steps),
        "errors": sum(s["errors"] for s in every),
        "first_error": next((s["first_error"] for s in every if s["first_error"]), None),
    }


def _rounds(steps: Sequence[Mapping[str, Any]]) -> list[mg.Round]:
    return [
        mg.round_of(
            {"took_ms": s["took_ms"], "timeouts": 0, "p50_ms": s["p50_ms"], "rps": s["rps"]}
        )
        for s in steps
        if s["took_ms"]
    ]


def interference(result: Mapping[str, Any], arm: str, read: str, clients: int) -> mg.Margin | None:
    """Loaded less quiet p50, with its 95% interval: "behind" means the load slowed the read."""
    loaded = _rounds(steps_of(result, arm, read, clients, True))
    quiet = _rounds(steps_of(result, arm, read, clients, False))
    if not loaded or not quiet:
        return None
    return mg.compare(loaded, quiet, "p50")


def load_alone(result: Mapping[str, Any], group: str) -> dict[str, Any] | None:
    held = [w for w in result["load_alone"] if w["group"] == group]
    if not held:
        return None
    return {
        "per_s": statistics.median(w["per_s"] for w in held),
        "median_s": _median(w["median_s"] for w in held),
        "cpu_s_a_s": statistics.median(cpu_total(w["cpu_s"]) / w["wall_s"] for w in held),
        "errors": sum(w["errors"] for w in held),
    }


# --------------------------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------------------------


def _ms(v: float | None) -> str:
    if v is None:
        return "-"
    return f"{v:.2f}" if v < 100 else f"{v:,.0f}"


def _signed(v: float | None) -> str:
    if v is None or v != v:  # noqa: PLR0124 - NaN
        return "-"
    return f"{v:+.2f}" if abs(v) < 100 else f"{v:+,.0f}"


def tables(result: Mapping[str, Any]) -> list[str]:
    settings = result["settings"]
    out = [
        f"_{INTERNAL}_",
        "",
        f"Scale factor {settings['scale']:g}; {settings['rounds']} rounds; each step "
        f"{settings['warm_s']:g} s untimed then {settings['window_s']:g} s timed; analytic load "
        f"{settings['load_clients']} clients over {', '.join(settings['load_queries'])}. "
        f"Host: {result['facts']['cpu_model']}.",
        "",
        "### The small read, quiet and beside the analytic load",
        "",
        "Medians over rounds, ms. Loaded less quiet is the difference of p50 with its 95% "
        "interval; behind means the load slowed the read. CPU a request is every part's CPU "
        "(engine, Provisa, both sources) over a baseline, by the requests sent: quiet, the step's "
        "CPU less what each part used idle over as long; beside the load, less what it used under "
        "the load alone.",
        "",
        "| Product | Read | Clients | Quiet p50 | Quiet p95 | Loaded p50 | Loaded p95 | "
        "Loaded less quiet p50 [95%] | CPU ms a request, quiet | CPU ms a request, loaded | "
        "Errors |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for arm in ARMS:
        for clients in settings["clients"]:
            q = cell(result, arm.name, arm.read, clients, loaded=False)
            ld = cell(result, arm.name, arm.read, clients, loaded=True)
            if q is None and ld is None:
                continue
            m = interference(result, arm.name, arm.read, clients)
            diff = (
                "-"
                if m is None
                else f"{_signed(m.point)} [{_signed(m.low)}, {_signed(m.high)}] {m.verdict}"
            )
            errors = (q["errors"] if q else 0) + (ld["errors"] if ld else 0)
            out.append(
                f"| {ARM_LABEL[arm.name]} | {arm.read} | {clients} | "
                f"{_ms(q and q['p50_ms'])} | {_ms(q and q['p95_ms'])} | "
                f"{_ms(ld and ld['p50_ms'])} | {_ms(ld and ld['p95_ms'])} | {diff} | "
                f"{_ms(q and q['added_cpu_ms'])} | {_ms(ld and ld['added_cpu_ms'])} | {errors} |"
            )
    out += [
        "",
        "### CPU a request by part, quiet, over idle (ms)",
        "",
        "| Product | Read | Clients | Engine | Provisa | sales | supply | Clients' cores busy |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for arm in ARMS:
        for clients in settings["clients"]:
            q = cell(result, arm.name, arm.read, clients, loaded=False)
            if q is None:
                continue
            p = q["parts_ms"]
            out.append(
                f"| {ARM_LABEL[arm.name]} | {arm.read} | {clients} | {_ms(p.get('engine'))} | "
                f"{_ms(p.get('provisa'))} | {_ms(p.get(tq.SALES))} | {_ms(p.get(tq.SUPPLY))} | "
                f"{q['harness_busy']:.0%} |"
            )
    out += [
        "",
        "### The analytic load",
        "",
        "Analytic queries answered a second (medians over rounds): alone, and beside each arm's "
        "loaded steps.",
        "",
        "| Group | Alone, a second | Median query s alone | Load CPU s a second | Beside "
        "(arm, read, clients: a second) | Errors |",
        "|---|---|---|---|---|---|",
    ]
    for group in GROUPS:
        a = load_alone(result, group)
        if a is None:
            continue
        beside = []
        for arm in ARMS:
            if arm.group != group:
                continue
            for clients in settings["clients"]:
                ld = cell(result, arm.name, arm.read, clients, loaded=True)
                if ld is not None and ld["load_per_s"] is not None:
                    beside.append(f"{arm.name} {arm.read} x{clients}: {ld['load_per_s']:.3f}")
        out.append(
            f"| {group} | {a['per_s']:.3f} | {_ms(a['median_s'])} | {a['cpu_s_a_s']:.2f} | "
            f"{'; '.join(beside) or '-'} | {a['errors']} |"
        )
    problems = route_problems(result["routes"])
    out += [
        "",
        "### Routes and answers",
        "",
        *(
            f"- {ARM_LABEL[arm]}: Provisa routed it {result['routes'][arm]['route']}"
            for arm in ROUTE_WANTED
        ),
        *(f"- ROUTE PROBLEM: {p}" for p in problems),
    ]
    for key, check in sorted(result["gate"].get("reads", {}).items()):
        for name, why in sorted(check.items()):
            if why is not None:
                out.append(f"- {key} on {name} not timed: {why}")
    for key, check in sorted(result["gate"].get("load", {}).items()):
        for name, why in sorted(check.items()):
            if why is not None:
                out.append(f"- load {key} on {name} left out: {why}")
    busy = [
        f"{s['arm']} {s['read']} x{s['clients']} r{s['round']}"
        for s in result["steps"]
        if s["harness_busy"] >= HARNESS_LIMIT
    ]
    if busy:
        out.append(f"- clients' cores at least {HARNESS_LIMIT:.0%} busy in: {', '.join(busy)}")
    return out


# --------------------------------------------------------------------------------------------
# The clients
# --------------------------------------------------------------------------------------------


class TrinoSession:
    """One client's connection to Trino over its HTTP protocol (keep-alive)."""

    def __init__(self, port: int, timeout_s: float) -> None:
        import httpx

        self.url = f"http://127.0.0.1:{port}/v1/statement"
        self.headers = {"X-Trino-User": "provisa-bench", "X-Trino-Source": BENCH_SOURCE}
        self.client = httpx.Client(timeout=timeout_s)

    def rows(self, sql: str) -> list[list[Any]]:
        r = self.client.post(self.url, content=sql, headers=self.headers)
        r.raise_for_status()
        doc = r.json()
        rows: list[list[Any]] = []
        while True:
            if "error" in doc:
                raise RuntimeError(f"Trino refused the query: {doc['error'].get('message')}")
            rows += doc.get("data", [])
            if "nextUri" not in doc:
                return rows
            r = self.client.get(doc["nextUri"], headers=self.headers)
            r.raise_for_status()
            doc = r.json()

    def close(self) -> None:
        self.client.close()


class PgSession:
    """One client's pgwire connection: autocommit, statements sent unprepared."""

    def __init__(self, dsn: str) -> None:
        import psycopg

        self.conn = psycopg.connect(dsn, autocommit=True, prepare_threshold=None)

    def rows(self, sql: str) -> list[tuple[Any, ...]]:
        with self.conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    def close(self) -> None:
        self.conn.close()


def session(target: Mapping[str, Any], timeout_s: float) -> TrinoSession | PgSession:
    if target["kind"] == "trino":
        return TrinoSession(target["port"], timeout_s)
    return PgSession(target["dsn"])


def _once(target: Mapping[str, Any], sql: str, timeout_s: float) -> Any:
    try:
        s = session(target, timeout_s)
    except Exception as exc:  # noqa: BLE001 - recorded as the answer
        return {"error": f"connect: {exc}"}
    try:
        return s.rows(sql)
    except Exception as exc:  # noqa: BLE001 - recorded as the answer
        return {"error": f"{type(exc).__name__}: {str(exc)[:1000]}"}
    finally:
        s.close()


def _client(
    target: Mapping[str, Any], sql: str, start_at: float, warm_s: float, window_s: float, queue: Any
) -> None:
    """One small-read client process: connected before ``start_at``, untimed until ``warm_s``
    past it, then each request's time for ``window_s`` and at least ``LEAST_TIMED`` requests."""
    took: list[float] = []
    errors = warm = timed = 0
    first_error = None
    try:
        s = session(target, READ_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - a client that cannot connect reports why
        queue.put(
            {
                "took_ms": [],
                "errors": 1,
                "first_error": f"connect: {exc}",
                "warm": 0,
                "timed": 0,
                "timed_s": 0.0,
            }
        )
        return
    timed_from = start_at + warm_s
    until = timed_from + window_s
    first_timed = None
    time.sleep(max(0.0, start_at - time.time()))
    while True:
        began = time.time()
        if timed_over(began, until, timed, LEAST_TIMED):
            break
        t0 = time.perf_counter()
        try:
            s.rows(sql)
            ok = True
        except Exception as exc:  # noqa: BLE001 - a failed request is counted with its error
            ok = False
            errors += 1
            first_error = first_error or f"{type(exc).__name__}: {str(exc)[:500]}"
        ms = (time.perf_counter() - t0) * 1000
        if began < timed_from:
            warm += 1
            continue
        first_timed = began if first_timed is None else first_timed
        timed += 1
        if ok:
            took.append(ms)
    s.close()
    queue.put(
        {
            "took_ms": took,
            "errors": errors,
            "first_error": first_error,
            "warm": warm,
            "timed": timed,
            "timed_s": time.time() - first_timed if first_timed is not None else 0.0,
        }
    )


def run_step(
    target: Mapping[str, Any], sql: str, clients: int, warm_s: float, window_s: float
) -> dict[str, Any]:
    """``clients`` client processes sending ``sql`` at once."""
    ctx = multiprocessing.get_context("fork")
    queue = ctx.Queue()
    start_at = time.time() + 1.0 + 0.05 * clients
    procs = [
        ctx.Process(target=_client, args=(target, sql, start_at, warm_s, window_s, queue))
        for _ in range(clients)
    ]
    for p in procs:
        p.start()
    limit = warm_s + window_s + (LEAST_TIMED + 2) * READ_TIMEOUT_S + 30
    parts = [queue.get(timeout=limit) for _ in procs]
    for p in procs:
        p.join()
    took = sorted(t for part in parts for t in part["took_ms"])
    return {
        "took_ms": took,
        "errors": sum(p["errors"] for p in parts),
        "first_error": next((p["first_error"] for p in parts if p["first_error"]), None),
        "sent": sum(p["warm"] + p["timed"] for p in parts),
        **step_figures(took, step_rate(parts)),
    }


def _load_thread(
    target: Mapping[str, Any],
    texts: Mapping[int, str],
    order: Sequence[int],
    client: int,
    stop: Any,
    out: list[dict[str, Any]],
) -> None:
    s = session(target, LOAD_TIMEOUT_S)
    i = 0
    while not stop.is_set():
        number = order[i % len(order)]
        i += 1
        began = time.time()
        t0 = time.perf_counter()
        try:
            s.rows(texts[number])
            error = None
        except Exception as exc:  # noqa: BLE001 - a failed load query is a sample with its error
            error = f"{type(exc).__name__}: {str(exc)[:500]}"
            s.close()
            s = session(target, LOAD_TIMEOUT_S)
        out.append(
            {
                "query": number,
                "client": client,
                "began": began,
                "seconds": time.perf_counter() - t0,
                "error": error,
            }
        )
    s.close()


def _load_process(
    target: Mapping[str, Any],
    texts: Mapping[int, str],
    clients: int,
    seed: int,
    round_: int,
    stop: Any,
    queue: Any,
) -> None:
    import engine_bench as eb

    samples: list[list[dict[str, Any]]] = [[] for _ in range(clients)]
    threads = [
        threading.Thread(
            target=_load_thread,
            args=(
                target,
                texts,
                eb.stream_order(list(texts), seed, round_, c),
                c,
                stop,
                samples[c],
            ),
        )
        for c in range(clients)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    queue.put([s for per in samples for s in per])


class Load:
    """The analytic load: ``clients`` connections each looping over the load queries, in a process
    of its own, from ``start`` until ``stop`` (which waits for each query in flight to end)."""

    def __init__(
        self,
        target: Mapping[str, Any],
        texts: Mapping[int, str],
        clients: int,
        seed: int,
        round_: int,
    ) -> None:
        ctx = multiprocessing.get_context("fork")
        self.stop_event = ctx.Event()
        self.queue = ctx.Queue()
        self.proc = ctx.Process(
            target=_load_process,
            args=(target, texts, clients, seed, round_, self.stop_event, self.queue),
        )

    def start(self) -> None:
        self.proc.start()

    def stop(self) -> list[dict[str, Any]]:
        self.stop_event.set()
        samples = self.queue.get(timeout=LOAD_TIMEOUT_S + 60)
        self.proc.join()
        return samples


# --------------------------------------------------------------------------------------------
# The stack
# --------------------------------------------------------------------------------------------


def trino_catalogs(stack: Any) -> dict[str, str]:
    import engine_bench as eb

    held = {}
    for catalog, connector in stack.trino_connectors().items():
        if connector != "postgresql":
            continue
        rows = eb.trino_rows(
            stack.ports["trino"],
            f'SELECT table_name FROM "{catalog}".information_schema.tables '
            "WHERE table_schema = 'public'",
        )
        held[catalog] = [r[0] for r in rows]
    return catalogs_of(held)


def explain(stack: Any, sql: str) -> dict[str, Any]:
    import engine_bench as eb
    import httpx

    r = httpx.post(
        f"{stack.servers['trino'].base_url}/data/explain",
        json={"language": "sql", "statement": sql},
        headers={"X-Provisa-Role": eb.ROLE},
        timeout=READ_TIMEOUT_S,
    )
    if r.status_code != 200:
        raise RuntimeError(f"explain answered {r.status_code}: {r.text[:1000]}")
    return explained(r.json())


def focus(stack: Any, group: str) -> None:
    """``group``'s engine running and, for Provisa's group alone, its server; everything else
    frozen."""
    import competitor_stack as cs

    engine = ENGINE_OF[group]
    stack.only(engine)
    if group != PROVISA:
        cs.freeze(stack.server_cgroups[engine], True)


def targets(stack: Any) -> dict[str, dict[str, Any]]:
    """Where each arm and each group's load send their requests."""
    return {
        "source": {"kind": "pg", "dsn": stack.source_dsn(tq.SALES)},
        "provisa_direct": {"kind": "pg", "dsn": stack.dsn("trino")},
        "provisa_federated": {"kind": "pg", "dsn": stack.dsn("trino")},
        PROVISA: {"kind": "pg", "dsn": stack.dsn("trino")},
        TRINO: {"kind": "trino", "port": stack.ports["trino"]},
        PG_FDW: {"kind": "pg", "dsn": stack.engine_dsn},
    }


def settled(before: Mapping[str, float], after: Mapping[str, float], window_s: float) -> bool:
    """Whether the engine and Provisa each used under ``SETTLE_CPU`` CPUs between two readings."""
    return all((after[k] - before[k]) / window_s < SETTLE_CPU for k in ("engine", "provisa"))


def settle(stack: Any, engine: str, window_s: float = 2.0, timeout_s: float = 300.0) -> None:
    """Until no query runs on the engine or Provisa (``settled``). Not engine_bench's settle: its
    0.1 CPU is under what Trino's JVM uses idle after a spell frozen at scale factor 1 (0.16 CPU,
    2026-12-18); the idle window measures that floor and the quiet steps take it out."""
    deadline = time.monotonic() + timeout_s
    while True:
        before = stack.cpu_seconds(engine)
        time.sleep(window_s)
        after = stack.cpu_seconds(engine)
        if settled(before, after, window_s):
            return
        if time.monotonic() > deadline:
            busy = {k: (after[k] - before[k]) / window_s for k in ("engine", "provisa")}
            raise RuntimeError(f"{engine} still busy after {timeout_s:g} s: {busy}")


def harness_busy(before: str, after: str, cpus: Sequence[int], wall_s: float) -> float:
    """The share of the clients' cores' time they were busy between two /proc/stat readings."""
    import engine_bench as eb

    hz = os.sysconf("SC_CLK_TCK")
    used = eb.cpu_use(eb.cpu_ticks(before), eb.cpu_ticks(after), cpus, hz=hz)
    return sum(used.values()) / (len(cpus) * wall_s) if cpus and wall_s > 0 else 0.0


def cpu_used(before: Mapping[str, float], after: Mapping[str, float]) -> dict[str, float]:
    """The CPU each part used: the engine, Provisa and each source (the clients are processes of
    their own and are read apart, as their cores' busy share)."""
    return {k: after[k] - before[k] for k in after if k != "client"}


def gate(
    stack: Any, args: argparse.Namespace, names: Mapping[str, Any], answers: Mapping[int, Any]
) -> dict[str, Any]:
    """Each read on each arm and each load query on each group once, against its reference."""
    where = targets(stack)
    reads: dict[str, dict[str, str | None]] = {}
    for read in READS:
        arms = [a for a in ARMS if a.read == read]
        got: dict[str, Any] = {}
        for arm in arms:
            focus(stack, arm.group)
            got[arm.name] = _once(where[arm.name], statement(arm, names), READ_TIMEOUT_S)
        if read == "S1":
            reference = "source"
        else:
            reference = TRINO
        reads[read] = answer_check(got, reference)
    load: dict[str, dict[str, str | None]] = {}
    seconds: dict[str, dict[str, float]] = {}
    for n in LOAD_QUERIES:
        got = {"duckdb": answers[n]["rows"]}
        seconds[tq.label(n)] = {}
        for group in GROUPS:
            focus(stack, group)
            began = time.perf_counter()
            got[group] = _once(
                where[group], load_text(n, prefix_of(group, names), args.scale), LOAD_TIMEOUT_S
            )
            seconds[tq.label(n)][group] = time.perf_counter() - began
        load[tq.label(n)] = answer_check(got, "duckdb")
    return {"reads": reads, "load": load, "load_seconds": seconds}


def timed_arms(gated: Mapping[str, Any]) -> list[Arm]:
    return [a for a in ARMS if gated["reads"][a.read][a.name] is None]


def load_queries(gated: Mapping[str, Any]) -> list[int]:
    return [
        n
        for n in LOAD_QUERIES
        if all(v is None for k, v in gated["load"][tq.label(n)].items() if k != "duckdb")
    ]


def play_group(
    stack: Any,
    args: argparse.Namespace,
    result: dict[str, Any],
    group: str,
    round_: int,
    arms: Sequence[Arm],
    names: Mapping[str, Any],
    load_numbers: Sequence[int],
    save: Callable[[], None],
) -> None:
    """One group's steps in one round: quiet, then the load alone, then beside the load."""
    engine = ENGINE_OF[group]
    where = targets(stack)
    focus(stack, group)
    settle(stack, engine)

    def step(arm: Arm, clients: int, loaded: bool) -> dict[str, Any]:
        stat_before = Path("/proc/stat").read_text()
        cpu_before = stack.cpu_seconds(engine)
        began = time.time()
        s = run_step(where[arm.name], statement(arm, names), clients, args.warm_s, args.window_s)
        ended = time.time()
        cpu = cpu_used(cpu_before, stack.cpu_seconds(engine))
        s |= {
            "arm": arm.name,
            "group": group,
            "read": arm.read,
            "clients": clients,
            "loaded": loaded,
            "round": round_,
            "began_at": began,
            "ended_at": ended,
            "wall_s": ended - began,
            "cpu_s": cpu,
            "harness_busy": harness_busy(
                stat_before, Path("/proc/stat").read_text(), stack.plan.harness, ended - began
            ),
        }
        print(
            f"r{round_} {group} {'loaded' if loaded else 'quiet'} x{clients} {arm.name}/{arm.read}: "
            f"p50 {_ms(s['p50_ms'])} p95 {_ms(s['p95_ms'])} ms, {s['requests']} timed, "
            f"{s['errors']} errors",
            flush=True,
        )
        return s

    cpu_before = stack.cpu_seconds(engine)
    i0 = time.time()
    time.sleep(args.idle_s)
    i1 = time.time()
    idle_cpu = cpu_used(cpu_before, stack.cpu_seconds(engine))
    result["idle"].append({"group": group, "round": round_, "wall_s": i1 - i0, "cpu_s": idle_cpu})
    for clients in args.clients:
        for arm in arms:
            s = step(arm, clients, False)
            s["added_parts_ms"] = added_parts_ms(
                s["cpu_s"], s["wall_s"], idle_cpu, i1 - i0, s["sent"]
            )
            s["added_cpu_ms"] = added_cpu_ms(s["cpu_s"], s["wall_s"], idle_cpu, i1 - i0, s["sent"])
            result["steps"].append(s)
    save()
    texts = {n: load_text(n, prefix_of(group, names), args.scale) for n in load_numbers}
    load = Load(where[group], texts, args.load_clients, args.seed, round_)
    load.start()
    time.sleep(args.load_warm_s)
    cpu_before = stack.cpu_seconds(engine)
    t0 = time.time()
    time.sleep(args.load_window_s)
    t1 = time.time()
    alone_cpu = cpu_used(cpu_before, stack.cpu_seconds(engine))
    loaded_steps = []
    for clients in args.clients:
        for arm in arms:
            loaded_steps.append(step(arm, clients, True))
    samples = load.stop()
    alone = {
        "group": group,
        "round": round_,
        "wall_s": t1 - t0,
        "cpu_s": alone_cpu,
        **load_window(samples, t0, t1),
    }
    result["load_alone"].append(alone)
    for s in loaded_steps:
        s["load"] = load_window(samples, s["began_at"], s["ended_at"])
        s["added_parts_ms"] = added_parts_ms(s["cpu_s"], s["wall_s"], alone_cpu, t1 - t0, s["sent"])
        s["added_cpu_ms"] = added_cpu_ms(s["cpu_s"], s["wall_s"], alone_cpu, t1 - t0, s["sent"])
    result["steps"] += loaded_steps
    result["load_samples"].append({"group": group, "round": round_, "samples": samples})
    print(
        f"r{round_} {group} load alone: {alone['per_s']:.3f} queries a second, "
        f"{alone['errors']} errors",
        flush=True,
    )
    save()


def run_all(args: argparse.Namespace) -> int:
    import engine_bench as eb

    out_file = Path(args.out) / f"mixed-workload-sf{args.scale:g}.json"
    with eb.Stack(args) as stack:
        loaded = stack.load(args.scale)
        answers = loaded.pop("answers")
        os.sched_setaffinity(0, stack.plan.harness)
        result: dict[str, Any] = {
            "settings": {
                "scale": args.scale,
                "clients": list(args.clients),
                "rounds": args.rounds,
                "warm_s": args.warm_s,
                "window_s": args.window_s,
                "load_clients": args.load_clients,
                "load_warm_s": args.load_warm_s,
                "load_window_s": args.load_window_s,
                "idle_s": args.idle_s,
                "load_queries": [tq.label(n) for n in LOAD_QUERIES],
                "reads": {k: source_text(v) for k, v in READS.items()},
                "engine_mem": args.engine_mem,
                "source_mem": args.source_mem,
                "provisa_mem": args.provisa_mem,
                "placement": tq.PLACEMENT,
                "seed": args.seed,
            },
            "load": loaded,
            "staging": {"stack_up_s": stack.up_s, "server_start_s": {}},
            "steps": [],
            "idle": [],
            "load_alone": [],
            "load_samples": [],
        }

        def save() -> None:
            out_file.write_text(json.dumps(result, indent=1, default=str))

        for engine in eb.ENGINES:
            result["staging"]["server_start_s"][engine] = stack.start_server(engine)
        result["facts"] = stack.facts()
        stack.only("pg")
        names = {"fdw": fdw_schemas(stack.engine_relations())}
        stack.only("trino")
        names["catalogs"] = trino_catalogs(stack)
        result["names"] = names
        result["routes"] = {
            arm: explain(stack, provisa_text(READS[read]))
            for arm, read in (("provisa_direct", "S1"), ("provisa_federated", "X1"))
        }
        for p in route_problems(result["routes"]):
            print(f"ROUTE PROBLEM: {p}", flush=True)
        began = time.perf_counter()
        gated = gate(stack, args, names, answers)
        result["staging"]["gate_s"] = time.perf_counter() - began
        result["gate"] = gated
        arms = timed_arms(gated)
        numbers = load_queries(gated)
        if not numbers:
            raise RuntimeError(f"no load query answered rightly on every group: {gated['load']}")
        result["timed"] = {
            "arms": [f"{a.name}/{a.read}" for a in arms],
            "load_queries": [tq.label(n) for n in numbers],
        }
        print(f"timed: {result['timed']}", flush=True)
        save()
        for round_ in range(args.rounds):
            for group in group_order(round_):
                held = [a for a in arms if a.group == group]
                if held:
                    play_group(stack, args, result, group, round_, held, names, numbers, save)
        result["facts"] = stack.facts() | {"provisa_starts": len(stack.servers)}
        save()
    return 0


def read_result(path: Path) -> dict[str, Any]:
    """A run's JSON, or the ``.json.xz`` a results page keeps."""
    import lzma

    if path.suffix == ".xz":
        return json.loads(lzma.decompress(path.read_bytes()))
    return json.loads(path.read_text())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--out", required=True)
    run.add_argument("--scale", type=float, required=True)
    run.add_argument("--clients", nargs="+", type=int, default=list(CLIENTS))
    run.add_argument("--rounds", type=int, default=ROUNDS)
    run.add_argument("--warm-s", type=float, default=WARM_S)
    run.add_argument("--window-s", type=float, default=WINDOW_S)
    run.add_argument("--load-clients", type=int, default=LOAD_CLIENTS)
    run.add_argument("--load-warm-s", type=float, default=LOAD_WARM_S)
    run.add_argument("--load-window-s", type=float, default=LOAD_WINDOW_S)
    run.add_argument("--idle-s", type=float, default=IDLE_S)
    run.add_argument("--seed", type=int, default=SEED)
    # engine_bench.Stack's: the request timeout of both Provisa servers
    run.add_argument("--timeout-s", type=float, default=LOAD_TIMEOUT_S)
    run.add_argument("--sales-cores", type=int, default=2)
    run.add_argument("--supply-cores", type=int, default=3)
    run.add_argument("--engine-cores", type=int, default=5)
    run.add_argument("--provisa-cores", type=int, default=2)
    run.add_argument("--harness-cores", type=int, default=3)
    run.add_argument("--engine-mem", default="32g")
    run.add_argument("--source-mem", default="16g")
    run.add_argument("--provisa-mem", default="8g")
    shown = sub.add_parser("tables")
    shown.add_argument("result", type=Path)
    args = parser.parse_args()
    if args.command == "run":
        return run_all(args)
    print("\n".join(tables(read_result(args.result))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
