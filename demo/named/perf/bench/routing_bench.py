# Copyright (c) 2026 Kenneth Stott
# Canary: 864f9bc9-c48a-463b-95c7-38196e7ea644
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""What Provisa's router adds, on each path a query takes (maintainer 2026-12-17: a single-source
query goes straight to its source and the router adds under 1 ms; only a multi-source query is
federated, where Provisa adds a few ms to the engine's hundreds).

The stack is ``engine_bench.py``'s, with Trino as the only engine: TPC-H at one scale factor, its
tables split across two live PostgreSQL databases, sales (customer, orders, nation, region) and
supply (lineitem, part, partsupp, supplier). The same data and sources are read three ways:

* **source**: the client sends the query straight to the source database (psycopg, the floor).
* **trino**: the client sends it straight to Trino over Trino's HTTP protocol, the sources attached
  as Trino catalogs (the catalogs Provisa made, one PostgreSQL connector a source).
* **provisa**: the client sends it to Provisa on the Trino engine over pgwire (psycopg).

Three groups of queries:

* **single-source** (``S*``): point lookups, filtered reads and small aggregates on one database.
  Provisa's added time on the direct path is Provisa less source.
* **cross-source** (``X*``): joins of sales and supply. Provisa's added time on the federated path
  is Provisa less Trino.
* **hot tables** (``H*``): a fact table in supply (supplier, lineitem) enriched by the small
  dimension tables nation and region in sales. With hot tables off they federate (Provisa less
  Trino). With hot tables on (``provisa_hot``), Provisa holds nation and region in its cache and
  writes their rows into the query as literal values, so the join goes whole to supply: the route
  changes from the engine to direct. Its floor (``source_hot``) is the statement Provisa sends
  supply, read from Provisa's EXPLAIN and sent straight to supply.

The run, for one scale factor. Everything before the timing is staging, never timed:

1. **Load** (``engine_bench.Stack.load``): DuckDB's dbgen makes the tables, each source's copied in
   with primary keys and analysed.
2. **Hot tables off.** Provisa starts on Trino with nation and region ``hot: false``. For each
   query, Provisa's route is read twice: from ``POST /data/explain`` (route, reason, sources,
   optimizations, native statement) and from what ran (the statements Trino ran for it and the
   statements each source ran, pg_stat_statements). Each arm's answer is compared with the
   reference arm's (the source for single-source queries, Trino for the rest); an arm that answers
   differently is not timed for that query. Then the timing.
3. **Hot tables on.** Provisa starts again with nation and region ``hot: true`` (the one change),
   and the hot-table group is read and timed on ``provisa_hot`` and ``source_hot``.

The timing: in each round, at each client count, every query on each of its arms (arms in an order
rotated by round and query) for a step of ``--warm-s`` untimed then ``--window-s`` timed, each
client sending at least ``LEAST_TIMED`` timed requests however slow the query. Each
client is a process of its own on the harness cores with one connection, sending the next request
when the last answer is in. Each step records every request's time, its errors and the statements
the sources ran during it. A figure is the median of the rounds; each difference carries its 95%
interval and verdict (margin.py).

Replicas and materialized views are off (``replicate: -1`` on every table and source, as
``engine_bench.py`` sets): they would optimize queries that still federate, which this run does not
measure.

    PYTHONPATH=.:demo/named/perf/bench .venv/bin/python demo/named/perf/bench/routing_bench.py \\
        run --out ~/out/routing --scale 1
    ... routing_bench.py tables ~/out/routing/routing-sf1.json --chart results/routing/chart.json
"""

# Requirements: REQ-2396

from __future__ import annotations

import argparse
import datetime as dt
import json
import lzma
import math
import multiprocessing
import os
import re
import statistics
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import margin as mg
import tpch_queries as tq

SINGLE, CROSS, HOT = "single-source", "cross-source", "hot-tables"
GROUPS = (SINGLE, CROSS, HOT)
SOURCE, TRINO, PROVISA, PROVISA_HOT, SOURCE_HOT = (
    "source",
    "trino",
    "provisa",
    "provisa_hot",
    "source_hot",
)
#: The arms each group is read on, with hot tables off and with them on.
ARMS_OFF: dict[str, tuple[str, ...]] = {
    SINGLE: (SOURCE, TRINO, PROVISA),
    CROSS: (TRINO, PROVISA),
    HOT: (TRINO, PROVISA),
}
ARMS_ON: dict[str, tuple[str, ...]] = {HOT: (PROVISA_HOT, SOURCE_HOT)}
#: The arm each arm's answer is checked against.
REFERENCE = {SINGLE: SOURCE, CROSS: TRINO, HOT: TRINO}
#: The small dimension tables held hot in the hot-table group.
HOT_TABLES = ("nation", "region")
#: Each added time reported: (name, group, Provisa's arm, the arm it is measured against).
ADDED: tuple[tuple[str, str, str, str], ...] = (
    ("single-source, Provisa less the source", SINGLE, PROVISA, SOURCE),
    ("single-source, Trino less the source", SINGLE, TRINO, SOURCE),
    ("cross-source, Provisa less Trino", CROSS, PROVISA, TRINO),
    ("hot tables off, Provisa less Trino", HOT, PROVISA, TRINO),
    ("hot tables on, Provisa less the source", HOT, PROVISA_HOT, SOURCE_HOT),
    ("hot tables on less off, Provisa", HOT, PROVISA_HOT, PROVISA),
)
CLIENTS = (1, 8)
ROUNDS = 3
WARM_S = 2.0
WINDOW_S = 5.0
TIMEOUT_S = 120.0
#: How long the hot-tables server is given to load its hot tables before its routes are read.
HOT_READY_S = 180.0
#: The timed requests each client sends at the least, however long the window.
LEAST_TIMED = 3
#: The X-Trino-Source of the bench's own statements to Trino, told apart from Provisa's.
BENCH_SOURCE = "provisa-bench-routing"
ROUTE_DIRECT, ROUTE_ENGINE = "DIRECT", "ENGINE"


@dataclass(frozen=True)
class Query:
    group: str
    sql: str  # tables written {s}name, as tpch_queries writes them

    @property
    def tables(self) -> frozenset[str]:
        return frozenset(_TABLE.findall(self.sql))

    @property
    def sources(self) -> frozenset[str]:
        return frozenset(tq.PLACEMENT[t] for t in self.tables)


_TABLE = re.compile(r"\{s\}([a-z]+)")

QUERIES: dict[str, Query] = {
    # single-source: point lookups, filtered reads and small aggregates on one database
    "S1": Query(
        SINGLE,
        "select o_orderkey, o_custkey, o_orderstatus, o_totalprice, o_orderdate "
        "from {s}orders where o_orderkey = 1",
    ),
    "S2": Query(
        SINGLE,
        "select p_partkey, p_name, p_brand, p_type, p_size, p_retailprice "
        "from {s}part where p_partkey = 1000",
    ),
    "S3": Query(
        SINGLE,
        "select l_linenumber, l_partkey, l_quantity, l_extendedprice, l_shipdate "
        "from {s}lineitem where l_orderkey = 7 order by l_linenumber",
    ),
    "S4": Query(
        SINGLE,
        "select c_custkey, c_name, c_acctbal from {s}customer "
        "where c_nationkey = 7 and c_acctbal > 9900 order by c_custkey",
    ),
    "S5": Query(
        SINGLE,
        "select s_nationkey, count(*) as suppliers, sum(s_acctbal) as balance "
        "from {s}supplier group by s_nationkey order by s_nationkey",
    ),
    "S6": Query(
        SINGLE,
        "select c_mktsegment, count(*) as customers, avg(c_acctbal) as balance "
        "from {s}customer where c_nationkey = 7 group by c_mktsegment order by c_mktsegment",
    ),
    # cross-source: joins of sales and supply
    "X1": Query(
        CROSS,
        "select o_orderkey, o_orderdate, l_linenumber, l_quantity, l_extendedprice "
        "from {s}orders, {s}lineitem where o_orderkey = l_orderkey and o_orderkey = 7 "
        "order by l_linenumber",
    ),
    "X2": Query(
        CROSS,
        "select o_orderkey, sum(l_extendedprice * (1 - l_discount)) as revenue "
        "from {s}orders, {s}lineitem where o_orderkey = l_orderkey and o_custkey = 1000 "
        "group by o_orderkey order by o_orderkey",
    ),
    "X3": Query(
        CROSS,
        "select c_name, count(distinct o_orderkey) as orders, sum(l_quantity) as quantity "
        "from {s}customer, {s}orders, {s}lineitem "
        "where c_custkey = o_custkey and o_orderkey = l_orderkey and c_custkey = 1000 "
        "group by c_name",
    ),
    "X4": Query(
        CROSS,
        "select l_partkey, sum(l_extendedprice) as revenue from {s}orders, {s}lineitem "
        "where o_orderkey = l_orderkey and o_orderdate >= date '1995-03-01' "
        "and o_orderdate < date '1995-03-03' "
        "group by l_partkey order by revenue desc, l_partkey limit 10",
    ),
    # hot tables: a fact table in supply enriched by nation and region in sales
    "H1": Query(
        HOT,
        "select n_name, count(*) as suppliers, sum(s_acctbal) as balance "
        "from {s}supplier, {s}nation where s_nationkey = n_nationkey "
        "group by n_name order by n_name",
    ),
    "H2": Query(
        HOT,
        "select l_linenumber, s_name, n_name from {s}lineitem, {s}supplier, {s}nation "
        "where l_suppkey = s_suppkey and s_nationkey = n_nationkey and l_orderkey = 7 "
        "order by l_linenumber",
    ),
    "H3": Query(
        HOT,
        "select r_name, count(*) as suppliers from {s}supplier, {s}nation, {s}region "
        "where s_nationkey = n_nationkey and n_regionkey = r_regionkey and s_acctbal > 9000 "
        "group by r_name order by r_name",
    ),
    "H4": Query(
        HOT,
        "select s_suppkey, s_name, n_name, r_name from {s}supplier, {s}nation, {s}region "
        "where s_nationkey = n_nationkey and n_regionkey = r_regionkey and s_suppkey = 42",
    ),
}


def group_queries(group: str) -> list[str]:
    return [q for q, query in QUERIES.items() if query.group == group]


def render(sql: str, prefix: Callable[[str], str]) -> str:
    """``sql`` with each table ``{s}name`` written ``prefix(name) + name``."""
    return _TABLE.sub(lambda m: prefix(m.group(1)) + m.group(1), sql)


def provisa_text(query: str) -> str:
    """The query as a client of Provisa writes it: each table in the domain ``tpch``."""
    import engine_bench as eb

    return render(QUERIES[query].sql, lambda _t: f"{eb.DOMAIN}.")


def source_text(query: str) -> str:
    """The query as its source runs it: its tables unqualified, in schema public."""
    return render(QUERIES[query].sql, lambda _t: "")


def trino_text(query: str, catalogs: Mapping[str, str]) -> str:
    """The query as Trino runs it: each table in its source's catalog (``catalogs``: source to
    catalog), schema public."""
    return render(QUERIES[query].sql, lambda t: f'"{catalogs[tq.PLACEMENT[t]]}".public.')


def single_source(query: str) -> str:
    """The one source a single-source query reads."""
    sources = QUERIES[query].sources
    if len(sources) != 1:
        raise ValueError(f"{query} reads {sorted(sources)}, not one source")
    return next(iter(sources))


def catalogs_of(tables: Mapping[str, Iterable[str]]) -> dict[str, str]:
    """Each source's Trino catalog, from the tables each PostgreSQL catalog holds in schema public
    (``tables``: catalog to its table names): the one catalog holding every table of the source.
    Raises when a source has none, or more than one."""
    out = {}
    for source in tq.SOURCES:
        wanted = {t for t, s in tq.PLACEMENT.items() if s == source}
        holding = sorted(c for c, names in tables.items() if wanted <= set(names))
        if len(holding) != 1:
            raise ValueError(
                f"source {source}: {len(holding)} Trino catalogs hold its tables "
                f"({', '.join(holding) or 'none'}): {dict(tables)}"
            )
        out[source] = holding[0]
    return out


# --------------------------------------------------------------------------------------------
# Answers
# --------------------------------------------------------------------------------------------


def _value(v: Any) -> Any:
    """One value as every arm's is compared: a number as a float (Trino's HTTP protocol sends a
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
    """Each arm's answer against ``reference``'s: None when the same rows (engine_bench's check),
    else what differs; an arm that erred carries its error, and every arm is refused when the
    reference answered no rows. ``answers``: arm to its rows, or to
    ``{"error": text}``."""
    import engine_bench as eb

    want = answers[reference]
    out: dict[str, str | None] = {}
    for arm, got in answers.items():
        if isinstance(got, Mapping):
            out[arm] = f"error: {got['error']}"
        elif isinstance(want, Mapping):
            out[arm] = f"reference {reference} erred: {want['error']}"
        elif not want:
            # an empty answer matches any other empty one and proves nothing about the read
            out[arm] = f"reference {reference} answered no rows"
        else:
            out[arm] = eb.answer_difference(normalized(want), normalized(got))
    return out


# --------------------------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------------------------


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
        "optimizations": s["optimizations"],
        "native": s["stages"]["native"],
    }


def observed_route(trino_statements: int, source_calls: Mapping[str, int]) -> str:
    """The route a statement took, from what ran for it: the engine's when Trino ran a statement
    reading a TPC-H table, direct when only the sources ran statements."""
    if trino_statements > 0:
        return ROUTE_ENGINE
    if any(n > 0 for n in source_calls.values()):
        return ROUTE_DIRECT
    return "nothing ran"


def route_problems(routes: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Where the explained route and the route observed disagree, for each ``query/arm`` key."""
    return [
        f"{key}: explained {r['explained']['route']}, observed {r['observed']}"
        for key, r in sorted(routes.items())
        if r["explained"]["route"] != r["observed"]
    ]


# --------------------------------------------------------------------------------------------
# The steps and their figures
# --------------------------------------------------------------------------------------------


def arm_order(arms: Sequence[str], round_: int, index: int) -> list[str]:
    """The order a query's arms run in: rotated by round and by the query's place."""
    k = (round_ + index) % len(arms)
    return [*arms[k:], *arms[:k]]


def percentile(values: Sequence[float], p: float) -> float:
    import engine_bench as eb

    return eb.percentile(values, p)


def step_figures(took_ms: Sequence[float], rps: float) -> dict[str, Any]:
    """A step's p50 and p95 from its requests' times, beside its requests a second."""
    if not took_ms:
        return {"p50_ms": None, "p95_ms": None, "rps": 0.0, "requests": 0}
    return {
        "p50_ms": percentile(took_ms, 50),
        "p95_ms": percentile(took_ms, 95),
        "rps": rps,
        "requests": len(took_ms),
    }


def timed_over(began: float, until: float, timed: int, least: int) -> bool:
    """Whether a client's timed part is over before a request it would begin at ``began``: past
    ``until`` and with at least ``least`` timed requests sent. A query slower than the window is
    still timed ``least`` times by each client."""
    return began >= until and timed >= least


def step_rate(parts: Iterable[Mapping[str, Any]]) -> float:
    """The step's requests a second: each client's timed requests over its own timed seconds,
    summed over the clients."""
    return sum(len(p["took_ms"]) / p["timed_s"] for p in parts if p["timed_s"] > 0)


def _rounds(steps: Sequence[Mapping[str, Any]]) -> list[mg.Round]:
    return [
        mg.round_of(
            {"took_ms": s["took_ms"], "timeouts": 0, "p50_ms": s["p50_ms"], "rps": s["rps"]}
        )
        for s in steps
        if s["took_ms"]
    ]


def steps_of(
    result: Mapping[str, Any], query: str, arm: str, clients: int
) -> list[Mapping[str, Any]]:
    return [
        s
        for s in result["steps"]
        if s["query"] == query and s["arm"] == arm and s["clients"] == clients
    ]


def cell(result: Mapping[str, Any], query: str, arm: str, clients: int) -> dict[str, Any] | None:
    """One query on one arm at one client count: the median over its rounds of p50, p95 and
    requests a second, with each round's p50 and the errors of every round."""
    steps = [s for s in steps_of(result, query, arm, clients) if s["took_ms"]]
    if not steps:
        return None
    return {
        "p50_ms": statistics.median(s["p50_ms"] for s in steps),
        "p95_ms": statistics.median(s["p95_ms"] for s in steps),
        "rps": statistics.median(s["rps"] for s in steps),
        "rounds_p50_ms": [s["p50_ms"] for s in steps],
        "rounds": len(steps),
        "errors": sum(s["errors"] for s in steps_of(result, query, arm, clients)),
    }


def added(
    result: Mapping[str, Any], query: str, mine: str, other: str, clients: int
) -> dict[str, Any] | None:
    """``mine`` less ``other`` on one query at one client count: the difference of the median p50
    and p95, its 95% interval and verdict (p50), and the difference as a share of ``mine``'s p50."""
    a, b = cell(result, query, mine, clients), cell(result, query, other, clients)
    if a is None or b is None:
        return None
    m = mg.compare(
        _rounds(steps_of(result, query, mine, clients)),
        _rounds(steps_of(result, query, other, clients)),
        "p50",
    )
    return {
        "p50_ms": m.point,
        "p95_ms": a["p95_ms"] - b["p95_ms"],
        "low_ms": m.low,
        "high_ms": m.high,
        "verdict": m.verdict,
        "share": m.point / a["p50_ms"] if a["p50_ms"] else None,
        "mine_p50_ms": a["p50_ms"],
        "other_p50_ms": b["p50_ms"],
    }


def added_summary(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Each added time of ``ADDED``, at each client count: per query, and the median over the
    group's queries of the difference and of its share."""
    out = []
    for name, group, mine, other in ADDED:
        for clients in result["settings"]["clients"]:
            per = {q: added(result, q, mine, other, clients) for q in group_queries(group)}
            known = {q: v for q, v in per.items() if v is not None}
            out.append(
                {
                    "name": name,
                    "group": group,
                    "mine": mine,
                    "other": other,
                    "clients": clients,
                    "queries": per,
                    "median_p50_ms": statistics.median(v["p50_ms"] for v in known.values())
                    if known
                    else None,
                    "median_share": statistics.median(
                        v["share"] for v in known.values() if v["share"] is not None
                    )
                    if known
                    else None,
                    "max_p50_ms": max(v["p50_ms"] for v in known.values()) if known else None,
                }
            )
    return out


def chart(result: Mapping[str, Any]) -> dict[str, Any]:
    """The chart-ready figures: the median p50 and p95 of each query on each arm at each client
    count, its group, and Provisa's route on each of its arms; then the added times."""
    arms = (SOURCE, TRINO, PROVISA, PROVISA_HOT, SOURCE_HOT)
    queries = []
    for q, query in QUERIES.items():
        per_arm: dict[str, dict[str, Any]] = {}
        for arm in arms:
            for clients in result["settings"]["clients"]:
                c = cell(result, q, arm, clients)
                if c is not None:
                    per_arm.setdefault(arm, {})[str(clients)] = {
                        "p50_ms": round(c["p50_ms"], 3),
                        "p95_ms": round(c["p95_ms"], 3),
                        "rps": round(c["rps"], 1),
                    }
        queries.append(
            {
                "query": q,
                "group": query.group,
                "sources": sorted(query.sources),
                "sql": source_text(q),
                "arms": per_arm,
                "route": {
                    arm: result["routes"][f"{q}/{arm}"]["explained"]["route"]
                    for arm in (PROVISA, PROVISA_HOT)
                    if f"{q}/{arm}" in result["routes"]
                },
            }
        )
    return {
        "title": "Provisa's added time by route: the source, Trino and Provisa on the same data",
        "unit": "ms",
        "scale": result["settings"]["scale"],
        "clients": result["settings"]["clients"],
        "rounds": result["settings"]["rounds"],
        "arms": {
            SOURCE: "client to the source database directly",
            TRINO: "client to Trino directly, the sources as Trino catalogs",
            PROVISA: "client to Provisa on the Trino engine, hot tables off",
            PROVISA_HOT: "client to Provisa on the Trino engine, nation and region hot",
            SOURCE_HOT: "client to supply directly, the statement Provisa sends it with hot tables on",
        },
        "queries": queries,
        "added": [
            {k: v for k, v in a.items() if k != "queries"}
            | {
                "queries": {
                    q: None
                    if v is None
                    else {k: v[k] for k in ("p50_ms", "low_ms", "high_ms", "verdict", "share")}
                    for q, v in a["queries"].items()
                }
            }
            for a in added_summary(result)
        ],
    }


# --------------------------------------------------------------------------------------------
# The tables
# --------------------------------------------------------------------------------------------


def _ms(v: float | None) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "-"
    return f"{v:.2f}" if abs(v) < 100 else f"{v:,.0f}"


def _signed(v: float | None) -> str:
    if v is None or math.isnan(v):
        return "-"
    return f"{v:+.2f}" if abs(v) < 100 else f"{v:+,.0f}"


def _share(v: float | None) -> str:
    return "-" if v is None else f"{v:.0%}"


def cpu_used(before: Mapping[str, float], after: Mapping[str, float]) -> dict[str, float]:
    """The CPU seconds each part used between two readings: Trino, Provisa and each source (the
    client processes are not this process's and are left out)."""
    return {k: after[k] - before[k] for k in after if k != "client"}


def source_statements(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """For each query on each of Provisa's arms, over every timed step: the requests sent (warm-up,
    timed and failed) and the statements each source ran. Sent straight to supply, sales runs
    none; through Trino, both run statements."""
    out = []
    for q in QUERIES:
        for arm in (PROVISA, PROVISA_HOT):
            steps = [s for s in result["steps"] if s["query"] == q and s["arm"] == arm]
            if not steps:
                continue
            requests = sum(s["requests"] + s["warm"] + s["errors"] for s in steps)
            out.append(
                {
                    "query": q,
                    "arm": arm,
                    "requests": requests,
                    **{src: sum(s["source_calls"][src] for s in steps) for src in tq.SOURCES},
                    "provisa_cpu_ms": 1000 * sum(s["cpu_s"]["provisa"] for s in steps) / requests,
                    "engine_cpu_ms": 1000 * sum(s["cpu_s"]["engine"] for s in steps) / requests,
                }
            )
    return out


def tables(result: Mapping[str, Any]) -> list[str]:
    """The run as Markdown tables: each query's figures on each arm, its route, then each added
    time per query and over its group."""
    out: list[str] = []
    clients = result["settings"]["clients"]
    for group in GROUPS:
        arms = [*ARMS_OFF.get(group, ()), *ARMS_ON.get(group, ())]
        out += [
            f"### {group}",
            "",
            "| Query | Clients | "
            + " | ".join(f"{a} p50 / p95 ms" for a in arms)
            + " | Provisa route |",
            "|---|---|" + "---|" * len(arms) + "---|",
        ]
        for q in group_queries(group):
            route = ", ".join(
                f"{arm}: {result['routes'][f'{q}/{arm}']['explained']['route']}"
                for arm in (PROVISA, PROVISA_HOT)
                if f"{q}/{arm}" in result["routes"]
            )
            for n in clients:
                figures = []
                for arm in arms:
                    c = cell(result, q, arm, n)
                    figures.append(
                        "not timed"
                        if c is None
                        else f"{_ms(c['p50_ms'])} / {_ms(c['p95_ms'])}"
                        + (f" ({c['errors']} errors)" if c["errors"] else "")
                    )
                out.append(f"| {q} | {n} | " + " | ".join(figures) + f" | {route} |")
        out.append("")
    out += [
        "### Statements the sources ran and the CPU used during Provisa's steps",
        "",
        "| Query | Arm | Requests | "
        + " | ".join(f"{src} statements" for src in tq.SOURCES)
        + " | Provisa CPU ms a request | Trino CPU ms a request |",
        "|---|---|---|" + "---|" * len(tq.SOURCES) + "---|---|",
    ]
    for row in source_statements(result):
        out.append(
            f"| {row['query']} | {row['arm']} | {row['requests']:,} | "
            + " | ".join(f"{row[src]:,}" for src in tq.SOURCES)
            + f" | {_ms(row['provisa_cpu_ms'])} | {_ms(row['engine_cpu_ms'])} |"
        )
    out.append("")
    out += [
        "### Added time",
        "",
        "| Comparison | Clients | Median p50 ms | Largest p50 ms | Median share of the query's time | Per query: p50 ms [95%] verdict, share |",
        "|---|---|---|---|---|---|",
    ]
    for a in added_summary(result):
        per = "; ".join(
            f"{q} {_signed(v['p50_ms'])} [{_signed(v['low_ms'])}, {_signed(v['high_ms'])}] "
            f"{v['verdict']}, {_share(v['share'])}"
            for q, v in a["queries"].items()
            if v is not None
        )
        out.append(
            f"| {a['name']} | {a['clients']} | {_signed(a['median_p50_ms'])} | "
            f"{_signed(a['max_p50_ms'])} | {_share(a['median_share'])} | {per} |"
        )
    return out


# --------------------------------------------------------------------------------------------
# The clients
# --------------------------------------------------------------------------------------------


class TrinoSession:
    """One client's connection to Trino over its HTTP protocol (keep-alive), as the bench's own
    user and source."""

    def __init__(self, port: int) -> None:
        import httpx

        self.url = f"http://127.0.0.1:{port}/v1/statement"
        self.headers = {"X-Trino-User": "provisa-bench", "X-Trino-Source": BENCH_SOURCE}
        self.client = httpx.Client(timeout=TIMEOUT_S)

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
    """One client's pgwire connection (the source's or Provisa's): autocommit, every statement sent
    unprepared in the extended protocol."""

    def __init__(self, dsn: str) -> None:
        import psycopg

        self.conn = psycopg.connect(dsn, autocommit=True, prepare_threshold=None)

    def rows(self, sql: str) -> list[tuple[Any, ...]]:
        with self.conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    def close(self) -> None:
        self.conn.close()


def session(target: Mapping[str, Any]) -> TrinoSession | PgSession:
    if target["kind"] == "trino":
        return TrinoSession(target["port"])
    return PgSession(target["dsn"])


def _client(
    target: Mapping[str, Any], sql: str, start_at: float, warm_s: float, window_s: float, queue: Any
) -> None:
    """One client process: its connection opened before ``start_at``, requests untimed until
    ``warm_s`` past it, then each request's time for ``window_s`` and at least ``LEAST_TIMED``
    requests."""
    took: list[float] = []
    errors = 0
    first_error = None
    warm = 0
    timed = 0
    try:
        s = session(target)
    except Exception as exc:  # noqa: BLE001 - a client that cannot connect reports why
        queue.put(
            {
                "took_ms": [],
                "errors": 1,
                "first_error": f"connect: {exc}",
                "warm": 0,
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
    timed_s = time.time() - first_timed if first_timed is not None else 0.0
    queue.put(
        {
            "took_ms": took,
            "errors": errors,
            "first_error": first_error,
            "warm": warm,
            "timed_s": timed_s,
        }
    )


def run_step(
    target: Mapping[str, Any], sql: str, clients: int, warm_s: float, window_s: float
) -> dict[str, Any]:
    """``clients`` client processes sending ``sql`` at once: every timed request's time, the
    errors and the untimed warm-up requests."""
    ctx = multiprocessing.get_context("fork")
    queue = ctx.Queue()
    start_at = time.time() + 1.0 + 0.05 * clients  # every process connected before it
    procs = [
        ctx.Process(target=_client, args=(target, sql, start_at, warm_s, window_s, queue))
        for _ in range(clients)
    ]
    for p in procs:
        p.start()
    limit = warm_s + window_s + (LEAST_TIMED + 2) * TIMEOUT_S + 30
    parts = [queue.get(timeout=limit) for _ in procs]
    for p in procs:
        p.join()
    took = sorted(t for part in parts for t in part["took_ms"])
    return {
        "took_ms": took,
        "errors": sum(p["errors"] for p in parts),
        "first_error": next((p["first_error"] for p in parts if p["first_error"]), None),
        "warm": sum(p["warm"] for p in parts),
        "timed_s": [p["timed_s"] for p in parts],
        **step_figures(took, step_rate(parts)),
    }


# --------------------------------------------------------------------------------------------
# The stack
# --------------------------------------------------------------------------------------------


def _stack_class() -> Any:
    import engine_bench as eb

    class RoutingStack(eb.Stack):
        """``engine_bench``'s stack with Trino as the only engine, and a Provisa server whose
        hot tables are on or off (``hot``)."""

        PLACED = (*tq.SOURCES, "trino", "zaychik")
        hot = False

        def services(self) -> dict[str, Any]:
            services = super().services()
            del services["services"]["engine-pg"]
            return services

        def server_config(self, perf: Mapping[str, Any], engine: str) -> dict[str, Any]:
            return server_config(super().server_config(perf, engine), self.hot)

    return RoutingStack


def server_config(base: Mapping[str, Any], hot: bool) -> dict[str, Any]:
    """``engine_bench``'s server config with the cache on (hot tables need it; the response cache
    is per request, and no request here asks for it) and nation and region ``hot`` on or off:
    the one difference between the two servers."""
    import copy

    config = copy.deepcopy(dict(base))
    config["cache"] = {"enabled": True}
    for table in config["tables"]:
        if table["table"] in HOT_TABLES:
            table["hot"] = hot
    return config


def trino_catalogs(stack: Any) -> dict[str, str]:
    """Each source's Trino catalog, as Provisa made them."""
    import engine_bench as eb

    port = stack.ports["trino"]
    held = {}
    for catalog, connector in stack.trino_connectors().items():
        if connector != "postgresql":
            continue
        rows = eb.trino_rows(
            port,
            f'SELECT table_name FROM "{catalog}".information_schema.tables '
            "WHERE table_schema = 'public'",
        )
        held[catalog] = [r[0] for r in rows]
    return catalogs_of(held)


def _trino_query_ids(stack: Any) -> set[str]:
    import engine_bench as eb

    return {
        r[0]
        for r in eb.trino_rows(stack.ports["trino"], "SELECT query_id FROM system.runtime.queries")
    }


def _trino_since(stack: Any, before: set[str]) -> list[str]:
    """The statements Trino ran since ``before`` (its query ids then) that read a TPC-H table and
    were not the bench's own."""
    import engine_bench as eb

    rows = eb.trino_rows(
        stack.ports["trino"], "SELECT query_id, query, source FROM system.runtime.queries"
    )
    return [
        text
        for query_id, text, source in rows
        if query_id not in before
        and source not in (BENCH_SOURCE, eb.BENCH_SOURCE)
        and eb._names(text)  # noqa: SLF001
    ]


def _source_calls(stack: Any) -> dict[str, int]:
    return {s: v["calls"] for s, v in stack.source_statements().items()}


def explain(stack: Any, sql: str) -> dict[str, Any]:
    """Provisa's route for ``sql``, from ``POST /data/explain``."""
    import engine_bench as eb
    import httpx

    r = httpx.post(
        f"{stack.servers['trino'].base_url}/data/explain",
        json={"language": "sql", "statement": sql},
        headers={"X-Provisa-Role": eb.ROLE},
        timeout=TIMEOUT_S,
    )
    if r.status_code != 200:
        raise RuntimeError(f"explain answered {r.status_code}: {r.text[:1000]}")
    return explained(r.json())


def wait_hot(stack: Any, limit_s: float) -> dict[str, Any]:
    """Until Provisa explains the first hot-table query as sent straight to supply (its hot tables
    loaded; a deferred boot loads them once it serves), or ``limit_s``: the seconds it took and the
    route it last explained. A server whose tables never load is reported, and its queries are
    read and timed as they route."""
    sql = provisa_text(group_queries(HOT)[0])
    began = time.monotonic()
    while True:
        said = explain(stack, sql)
        waited = time.monotonic() - began
        if said["route"] == ROUTE_DIRECT or waited > limit_s:
            return {
                "seconds": waited,
                "route": said["route"],
                "optimizations": said["optimizations"],
            }
        time.sleep(2.0)


def route_of(stack: Any, sql: str) -> dict[str, Any]:
    """Provisa's route for ``sql``, explained and observed: the statements Trino and each source
    ran while Provisa answered it once."""
    said = explain(stack, sql)
    stack.sources_reset()
    before = _trino_query_ids(stack)
    s = PgSession(stack.dsn("trino"))
    try:
        rows = s.rows(sql)
    finally:
        s.close()
    trino = _trino_since(stack, before)
    calls = _source_calls(stack)
    return {
        "explained": said,
        "observed": observed_route(len(trino), calls),
        "trino_statements": [t[:600] for t in trino],
        "source_calls": calls,
        "rows": len(rows),
    }


def targets(stack: Any, catalogs: Mapping[str, str]) -> dict[str, Any]:
    """Where each arm sends its requests."""
    return {
        TRINO: {"kind": "trino", "port": stack.ports["trino"]},
        PROVISA: {"kind": "pg", "dsn": stack.dsn("trino")},
        PROVISA_HOT: {"kind": "pg", "dsn": stack.dsn("trino")},
        **{f"{SOURCE}:{s}": {"kind": "pg", "dsn": stack.source_dsn(s)} for s in tq.SOURCES},
    }


def statement(arm: str, query: str, catalogs: Mapping[str, str], natives: Mapping[str, str]) -> str:
    if arm in (PROVISA, PROVISA_HOT):
        return provisa_text(query)
    if arm == TRINO:
        return trino_text(query, catalogs)
    if arm == SOURCE:
        return source_text(query)
    return natives[query]


def target_of(arm: str, query: str, where: Mapping[str, Any]) -> Mapping[str, Any]:
    if arm == SOURCE:
        return where[f"{SOURCE}:{single_source(query)}"]
    if arm == SOURCE_HOT:
        return where[f"{SOURCE}:{tq.SUPPLY}"]
    return where[arm]


def _once(target: Mapping[str, Any], sql: str) -> Any:
    try:
        s = session(target)
    except Exception as exc:  # noqa: BLE001 - recorded as the arm's answer
        return {"error": f"connect: {exc}"}
    try:
        return s.rows(sql)
    except Exception as exc:  # noqa: BLE001 - recorded as the arm's answer
        return {"error": f"{type(exc).__name__}: {str(exc)[:1000]}"}
    finally:
        s.close()


def phase(
    stack: Any,
    args: argparse.Namespace,
    result: dict[str, Any],
    hot: bool,
    arms_by_group: Mapping[str, Sequence[str]],
    save: Callable[[], None],
) -> None:
    """One Provisa server (hot tables ``hot``): its routes, the answers and the timing of every
    query of ``arms_by_group``'s groups on their arms."""
    name = "hot-on" if hot else "hot-off"
    stack.hot = hot
    result["staging"]["server_start_s"][name] = stack.start_server("trino")
    stack.settle("trino")
    if hot:
        result["staging"]["hot_ready"] = wait_hot(stack, HOT_READY_S)
    catalogs = trino_catalogs(stack)
    result["catalogs"][name] = catalogs
    where = targets(stack, catalogs)
    queries = [q for g in arms_by_group for q in group_queries(g)]
    natives: dict[str, str] = {}
    for q in queries:
        for arm in arms_by_group[QUERIES[q].group]:
            if arm in (PROVISA, PROVISA_HOT):
                r = route_of(stack, provisa_text(q))
                result["routes"][f"{q}/{arm}"] = r
                print(f"route {q}/{arm}: {r['explained']['route']} ({r['observed']})", flush=True)
                if arm == PROVISA_HOT:
                    natives[q] = r["explained"]["native"]
    result["natives"].update(natives)
    timed: dict[str, list[str]] = {}
    for q in queries:
        group = QUERIES[q].group
        arms = list(arms_by_group[group])
        reference = REFERENCE[group]
        answers = {}
        for arm in {*arms, reference}:
            if (
                arm == SOURCE_HOT
                and result["routes"][f"{q}/{PROVISA_HOT}"]["explained"]["route"] != ROUTE_DIRECT
            ):
                answers[arm] = {"error": "Provisa did not send the query straight to supply"}
                continue
            answers[arm] = _once(target_of(arm, q, where), statement(arm, q, catalogs, natives))
        check = answer_check(answers, reference)
        result["answers"][f"{name}/{q}"] = {
            "check": check,
            "rows": {a: None if isinstance(v, Mapping) else len(v) for a, v in answers.items()},
        }
        timed[q] = [a for a in arms if check[a] is None]
        for a in arms:
            if check[a] is not None:
                print(f"not timed {q}/{a}: {check[a]}", flush=True)
    save()
    for round_ in range(args.rounds):
        for clients in args.clients:
            for index, q in enumerate(queries):
                for arm in arm_order(timed[q], round_, index):
                    sql = statement(arm, q, catalogs, natives)
                    stack.sources_reset()
                    cpu_before = stack.cpu_seconds("trino")
                    step = run_step(
                        target_of(arm, q, where), sql, clients, args.warm_s, args.window_s
                    )
                    step |= {
                        "phase": name,
                        "query": q,
                        "arm": arm,
                        "clients": clients,
                        "round": round_,
                        "source_calls": _source_calls(stack),
                        "cpu_s": cpu_used(cpu_before, stack.cpu_seconds("trino")),
                    }
                    result["steps"].append(step)
                    print(
                        f"{name} r{round_} x{clients} {q}/{arm}: p50 {_ms(step['p50_ms'])} ms, "
                        f"{step['requests']} requests, {step['errors']} errors",
                        flush=True,
                    )
            save()
    stack.stop_server("trino")


def run_all(args: argparse.Namespace) -> int:
    out_file = Path(args.out) / f"routing-sf{args.scale:g}.json"
    with _stack_class()(args) as stack:
        loaded = stack.load(args.scale)
        loaded.pop("answers")
        os.sched_setaffinity(0, stack.plan.harness)
        result: dict[str, Any] = {
            "settings": {
                "scale": args.scale,
                "clients": list(args.clients),
                "rounds": args.rounds,
                "warm_s": args.warm_s,
                "window_s": args.window_s,
                "engine_mem": args.engine_mem,
                "source_mem": args.source_mem,
                "provisa_mem": args.provisa_mem,
                "placement": tq.PLACEMENT,
                "hot_tables": list(HOT_TABLES),
                "queries": {
                    q: {"group": v.group, "sql": source_text(q)} for q, v in QUERIES.items()
                },
            },
            "load": loaded,
            "staging": {"stack_up_s": stack.up_s, "server_start_s": {}},
            "catalogs": {},
            "routes": {},
            "natives": {},
            "answers": {},
            "steps": [],
        }

        def save() -> None:
            out_file.write_text(json.dumps(result, indent=1, default=str))

        phase(stack, args, result, False, ARMS_OFF, save)
        result["facts"] = stack.facts()
        phase(stack, args, result, True, ARMS_ON, save)
        result["route_problems"] = route_problems(result["routes"])
        save()
    return 0


def read_result(path: Path) -> dict[str, Any]:
    """A run's JSON, or the ``.json.xz`` a results page keeps."""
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
    run.add_argument("--timeout-s", type=float, default=TIMEOUT_S)
    run.add_argument("--sales-cores", type=int, default=3)
    run.add_argument("--supply-cores", type=int, default=3)
    run.add_argument("--engine-cores", type=int, default=5)
    run.add_argument("--provisa-cores", type=int, default=2)
    run.add_argument("--harness-cores", type=int, default=2)
    run.add_argument("--engine-mem", default="32g")
    run.add_argument("--source-mem", default="16g")
    run.add_argument("--provisa-mem", default="8g")
    shown = sub.add_parser("tables")
    shown.add_argument("result", type=Path)
    shown.add_argument("--chart", type=Path, help="write the chart-ready JSON here")
    args = parser.parse_args()
    if args.command == "run":
        return run_all(args)
    result = read_result(args.result)
    print("\n".join(tables(result)))
    if args.chart:
        args.chart.write_text(json.dumps(chart(result), indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
