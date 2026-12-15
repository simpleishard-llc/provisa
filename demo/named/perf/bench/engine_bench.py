# Copyright (c) 2026 Kenneth Stott
# Canary: c74b8c03-4183-467d-8046-1b01bc32cbc9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""PostgreSQL against Trino as Provisa's federation engine, for moderate analytical work (REQ-2396,
amended 2026-12-15: POSTGRESQL AS THE ENGINE AGAINST TRINO).

The 22 TPC-H queries (tpch_queries.py) at one scale factor, their tables split across two sources:
a PostgreSQL database (customer, orders, nation, region) and a ClickHouse database (lineitem, part,
partsupp, supplier). The same sources, data and queries are read through two Provisa servers, one
on each engine, sent as SQL over pgwire:

* **pg**: Provisa's PostgreSQL engine, the perf PostgreSQL image (Dockerfile.postgres: pg_duckdb,
  pg_clickhouse) in a container of its own. It reaches the PostgreSQL source through postgres_fdw
  and ClickHouse through pg_clickhouse, as Provisa attaches them.
* **trino**: Trino 481 with the Zaychik Flight proxy Provisa reads its results through, and the
  MinIO its OTel store needs. Provisa creates its catalogs (postgresql, clickhouse) at its start.

Each engine runs on the same whole cores and the same memory (``--engine-mem``; Trino's share is
its JVM and Zaychik together). Each is on its product's ordinary sizing for that memory and nothing
else: PostgreSQL with ``shared_buffers`` a quarter of it and ``effective_cache_size`` three
quarters (PostgreSQL's documented starting point), Trino with its heap at 80% of its container
(Trino's documented guidance) and its query memory limits at their defaults. The engine not under
test, and its Provisa server, are frozen (cgroup freezer) while the other runs.

The run, for one scale factor:

1. **Load.** DuckDB's dbgen makes the tables; the PostgreSQL ones are copied in with primary keys
   and analysed, the ClickHouse ones inserted from Parquet into MergeTree tables ordered by their
   keys. DuckDB answers every query over the same tables: the reference answers.
2. **Gate.** Each engine answers each query once, its answer compared with the reference (same
   rows as a multiset; numbers within 0.01 or one part in a million, TPC-H's answer check of
   2.1.3.5). A query that errs, answers wrongly or does not finish in ``--timeout-s`` is reported
   for that engine and not timed; after a timeout the engine and its server are started again.
3. **Timing.** The queries both engines answered rightly, as TPC-H's power and throughput tests
   run them: in each round, at each client count, every client runs every query once, in an order
   of its own (seeded: the same for both engines), on a pgwire connection of its own. Rounds
   alternate which engine goes first. Each step reads the CPU of the engine, Provisa and both
   sources from their cgroups.

    python engine_bench.py run --out DIR --scale 1
    python engine_bench.py tables DIR/engines-sf1.json
"""

# Requirements: REQ-2396

from __future__ import annotations

import argparse
import concurrent.futures
import copy
import datetime as dt
import json
import math
import os
import random
import statistics
import subprocess
import shutil
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import tpch_queries as tq

ENGINES = ("pg", "trino")
CLIENTS = (1, 8)
ROUNDS = 3
TIMEOUT_S = 300.0
SEED = 2396
PROJECT = "provisa-benchengines"
DOMAIN = "tpch"
# The role every query is sent as: the benchmark's reader without the relationship guard (the TPC-H
# joins are on keys no relationship declares) and with full results (no row cap).
ROLE = "org_admin_unguarded"
SOURCE_ID = {tq.POSTGRESQL: "tpch-postgresql", tq.CLICKHOUSE: "tpch-clickhouse"}
SCHEMA = {tq.POSTGRESQL: "public", tq.CLICKHOUSE: "default"}
CLICKHOUSE_PASSWORD = "provisa"
TRINO_IMAGE = "trinodb/trino:481"
PERF_PG_IMAGE = "provisa-perf-postgres:16"
# Trino's heap share of its container (Trino's deployment guidance: 70% to 85% of the machine's
# memory) and Zaychik's part of the engine's memory.
TRINO_HEAP_SHARE = 0.8
ZAYCHIK_MEM = 2 << 30
# A part that used this share of its CPUs over a step limited it.
LIMIT_SHARE = 0.9
# Two numbers are the same answer when within this much, absolutely or relatively.
ABS_TOL, REL_TOL = 0.01, 1e-6


# --------------------------------------------------------------------------------------------
# The split of the machine
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class EnginePlan:
    system: tuple[int, ...]
    postgresql: tuple[int, ...]
    clickhouse: tuple[int, ...]
    engine: tuple[int, ...]
    provisa: tuple[int, ...]
    harness: tuple[int, ...]


def engine_plan(
    cores: Sequence[tuple[int, ...]],
    postgresql: int,
    clickhouse: int,
    engine: int,
    provisa: int,
    harness: int,
) -> EnginePlan:
    """Whole physical cores for each part, in core order: one for the system (docker, the control
    plane, MinIO), then each source's, the engine's (both engines, one at a time), Provisa's (both
    servers, one at a time) and the clients'."""
    counts = (1, postgresql, clickhouse, engine, provisa, harness)
    if len(cores) < sum(counts):
        raise ValueError(f"the split needs {sum(counts)} physical cores, the host has {len(cores)}")
    taken: list[tuple[int, ...]] = []
    start = 0
    for n in counts:
        taken.append(tuple(sorted(c for core in cores[start : start + n] for c in core)))
        start += n
    return EnginePlan(*taken)


# --------------------------------------------------------------------------------------------
# Each engine's settings
# --------------------------------------------------------------------------------------------


def pg_engine_settings(mem_bytes: int, port: int) -> tuple[str, ...]:
    """The PostgreSQL engine's settings for ``mem_bytes`` of memory: PostgreSQL's documented
    starting point (shared_buffers a quarter, effective_cache_size three quarters), pg_duckdb
    preloaded as the perf image needs, and connections enough for Provisa's pool."""
    mb = mem_bytes >> 20
    return (
        f"port={port}",
        "shared_preload_libraries=pg_duckdb",
        f"shared_buffers={mb // 4}MB",
        f"effective_cache_size={mb * 3 // 4}MB",
        "max_connections=200",
    )


def trino_heap_mb(mem_bytes: int) -> int:
    """Trino's -Xmx: its share of the engine's memory once Zaychik's part is taken out."""
    return int((mem_bytes - ZAYCHIK_MEM) * TRINO_HEAP_SHARE) >> 20


def trino_config(port: int) -> str:
    """One coordinator that runs tasks, its catalogs made by Provisa over SQL; every memory limit
    at Trino's default."""
    return "\n".join(
        (
            "coordinator=true",
            "node-scheduler.include-coordinator=true",
            f"http-server.http.port={port}",
            f"discovery.uri=http://localhost:{port}",
            "catalog.management=dynamic",
            "catalog.store=memory",
            "",
        )
    )


def trino_jvm(perf_jvm: str, mem_bytes: int) -> str:
    """The perf demo's jvm.config with the heap sized for ``mem_bytes``."""
    lines = [ln for ln in perf_jvm.splitlines() if not ln.startswith("-Xmx")]
    return "\n".join([lines[0], f"-Xmx{trino_heap_mb(mem_bytes)}M", *lines[1:]]) + "\n"


# --------------------------------------------------------------------------------------------
# Provisa's config
# --------------------------------------------------------------------------------------------

#: The sections of the perf demo's config a bench server keeps (competitor_check's list).
KEPT = ("auth", "domains", "glossary_terms", "naming", "roles", "server")


def provisa_type(duck_type: str) -> str:
    t = duck_type.upper()
    if t.startswith("DECIMAL"):
        return "numeric" + t[len("DECIMAL") :]
    return {
        "INTEGER": "integer",
        "BIGINT": "bigint",
        "VARCHAR": "varchar",
        "DATE": "date",
        "DOUBLE": "double precision",
    }[t]


def provisa_config(
    perf: Mapping[str, Any],
    engine: str,
    columns: Mapping[str, Sequence[tuple[str, str]]],
    timeout_s: float,
) -> dict[str, Any]:
    """The bench server's config on ``engine``: the perf config's roles and naming, the two sources
    with the TPC-H tables (``columns``: each table's columns as DuckDB typed them), no response
    cache, no row cap, a request timeout past the gate's, and no table ever replicated (left at the
    default, a table read this often is served from a replica after its first hundred reads)."""
    config = {k: copy.deepcopy(perf[k]) for k in KEPT if k in perf}
    config["federation_engine"] = "postgres" if engine == "pg" else engine
    config["cache"] = {"enabled": False}
    config["domains"] = [
        *config.get("domains", []),
        {"id": DOMAIN, "description": "TPC-H, its tables split across PostgreSQL and ClickHouse"},
    ]
    limits = config.setdefault("server", {}).setdefault("limits", {})
    limits.update(
        default_row_limit=10_000_000,
        request_timeout=int(timeout_s * 2),
        trino_query_timeout=int(timeout_s * 2),
    )
    if not any(r["id"] == ROLE for r in perf["roles"]):
        raise ValueError(f"the perf config has no role {ROLE}")
    config["sources"] = [
        {
            "id": SOURCE_ID[tq.POSTGRESQL],
            "type": "postgresql",
            "host": "${env:TPCH_POSTGRESQL_HOST}",
            "port": "${env:TPCH_POSTGRESQL_PORT}",
            "database": "tpch",
            "username": "provisa",
            "password": "provisa",
            "description": "TPC-H customers, orders, nations and regions",
        },
        {
            "id": SOURCE_ID[tq.CLICKHOUSE],
            "type": "clickhouse",
            "host": "${env:TPCH_CLICKHOUSE_HOST}",
            "port": "${env:TPCH_CLICKHOUSE_PORT}",
            "username": "default",
            "password": CLICKHOUSE_PASSWORD,
            "description": "TPC-H line items, parts, suppliers and their supply costs",
        },
    ]
    config["tables"] = [
        {
            "source_id": SOURCE_ID[tq.PLACEMENT[table]],
            "domain_id": DOMAIN,
            "schema": SCHEMA[tq.PLACEMENT[table]],
            "table": table,
            "description": f"TPC-H {table}",
            "replicate": -1,
            "enable_aggregates": True,
            "enable_group_by": True,
            "columns": [
                {"name": name, "data_type": provisa_type(kind), "visible_to": [ROLE]}
                for name, kind in columns[table]
            ],
        }
        for table in sorted(tq.PLACEMENT)
    ]
    return config


# --------------------------------------------------------------------------------------------
# Answers
# --------------------------------------------------------------------------------------------


def _number(value: Any) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def _plain(value: Any) -> Any:
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, str):
        return value.rstrip()
    return value


def _split(row: Sequence[Any]) -> tuple[tuple[Any, ...], tuple[float, ...]]:
    """A row's exact part (every value not a number) and its numbers."""
    exact = tuple(_plain(v) for v in row if not _number(v))
    numbers = tuple(float(v) for v in row if _number(v))
    return exact, numbers


def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=REL_TOL, abs_tol=ABS_TOL)


def answer_difference(want: Sequence[Sequence[Any]], got: Sequence[Sequence[Any]]) -> str | None:
    """None when ``got`` holds the rows of ``want`` as a multiset, its numbers within TPC-H's
    tolerance; else what differs. Rows are matched on their values that are not numbers, then in
    the order of their numbers."""
    if len(want) != len(got):
        return f"{len(got)} rows, {len(want)} wanted"
    if want and len(want[0]) != len(got[0]):
        return f"{len(got[0])} columns, {len(want[0])} wanted"
    buckets: dict[tuple[Any, ...], list[list[tuple[float, ...]]]] = {}
    for side, rows in enumerate((want, got)):
        for row in rows:
            exact, numbers = _split(row)
            buckets.setdefault(exact, [[], []])[side].append(numbers)
    counts = {exact: (len(w), len(g)) for exact, (w, g) in buckets.items()}
    missing = [list(e) for e, (w, g) in counts.items() if g < w]
    unexpected = [list(e) for e, (w, g) in counts.items() if g > w]
    if missing or unexpected:
        return f"missing {missing[:5]!r}, unexpected {unexpected[:5]!r}"
    for exact, (w, g) in buckets.items():
        for a, b in zip(sorted(w), sorted(g), strict=True):
            if len(a) != len(b) or not all(_close(x, y) for x, y in zip(a, b, strict=True)):
                return f"row {list(exact)!r}: {list(b)} where {list(a)} wanted"
    return None


# --------------------------------------------------------------------------------------------
# The streams
# --------------------------------------------------------------------------------------------


def stream_order(queries: Sequence[int], seed: int, round_: int, client: int) -> list[int]:
    """The order client ``client`` runs ``queries`` in, in round ``round_``: the same for both
    engines."""
    order = sorted(queries)
    random.Random(f"{seed}-{round_}-{client}").shuffle(order)
    return order


def engine_order(round_: int) -> tuple[str, ...]:
    """Which engine goes first in a round: they alternate."""
    return ENGINES if round_ % 2 == 0 else tuple(reversed(ENGINES))


def percentile(values: Sequence[float], p: float) -> float:
    """The p-th percentile, nearest rank."""
    ordered = sorted(values)
    if not ordered:
        raise ValueError("no values")
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def step_figures(step: Mapping[str, Any], cpus: Mapping[str, int]) -> dict[str, Any]:
    """One step's figures: its queries' p50 and p95, queries a second over its wall time, each
    part's CPU seconds a query and which parts used ``LIMIT_SHARE`` of their CPUs."""
    done = [s["seconds"] for s in step["samples"] if s["error"] is None]
    errors = [s for s in step["samples"] if s["error"] is not None]
    wall = step["wall_s"]
    figures: dict[str, Any] = {
        "queries": len(done),
        "errors": len(errors),
        "qps": len(done) / wall,
        "p50_s": percentile(done, 50) if done else None,
        "p95_s": percentile(done, 95) if done else None,
        "cpu_s_per_query": {k: v / max(1, len(step["samples"])) for k, v in step["cpu_s"].items()},
    }
    figures["limited_by"] = sorted(
        part for part, n in cpus.items() if step["cpu_s"].get(part, 0.0) >= LIMIT_SHARE * wall * n
    )
    return figures


def _median_range(values: Sequence[float]) -> dict[str, Any]:
    return {"median": statistics.median(values), "range": [min(values), max(values)]}


def cells(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One cell an engine and client count: its rounds' figures, each the median of the rounds
    with their lowest and highest."""
    plan = result["facts"]["plan"]
    cpus = {k: len(plan[k]) for k in ("engine", "provisa", "postgresql", "clickhouse")}
    cpus["client"] = len(plan["harness"])
    grouped: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for step in result["steps"]:
        figures = step_figures(step, cpus)
        grouped.setdefault((step["engine"], step["clients"]), []).append(figures)
    out = []
    for (engine, clients), rounds in sorted(grouped.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        cell: dict[str, Any] = {"engine": engine, "clients": clients, "rounds": len(rounds)}
        for key in ("qps", "p50_s", "p95_s"):
            cell[key] = _median_range([r[key] for r in rounds if r[key] is not None])
        cell["errors"] = sum(r["errors"] for r in rounds)
        cell["cpu_s_per_query"] = {
            part: statistics.median(r["cpu_s_per_query"][part] for r in rounds)
            for part in rounds[0]["cpu_s_per_query"]
        }
        cell["limited_by"] = sorted({p for r in rounds for p in r["limited_by"]})
        out.append(cell)
    return out


def per_query(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Each query: whether it crosses sources, each engine's gate verdict and the CPU the engine
    used while it answered the gate (a query Provisa sends straight to its one source uses
    none), and at one client the median of its times over the rounds on each engine and Trino's
    time over PostgreSQL's."""
    gate = {(g["engine"], g["query"]): g for g in result["gate"]}
    alone: dict[tuple[str, int], list[float]] = {}
    for step in result["steps"]:
        if step["clients"] != 1:
            continue
        for s in step["samples"]:
            if s["error"] is None:
                alone.setdefault((step["engine"], s["query"]), []).append(s["seconds"])
    rows = []
    for number in sorted(tq.QUERIES):
        row: dict[str, Any] = {"query": number, "crosses_sources": tq.crosses_sources(number)}
        for engine in ENGINES:
            g = gate.get((engine, number))
            row[f"{engine}_gate"] = g["verdict"] if g else "not run"
            row[f"{engine}_gate_s"] = g["seconds"] if g else None
            row[f"{engine}_gate_engine_cpu_s"] = g["cpu_s"]["engine"] if g else None
            times = alone.get((engine, number))
            row[f"{engine}_p50_s"] = statistics.median(times) if times else None
        if row["pg_p50_s"] and row["trino_p50_s"]:
            row["trino_over_pg"] = row["trino_p50_s"] / row["pg_p50_s"]
        rows.append(row)
    return rows


def _geomean(values: Iterable[float]) -> float | None:
    values = list(values)
    return math.exp(sum(math.log(v) for v in values) / len(values)) if values else None


def claims(result: Mapping[str, Any]) -> dict[str, Any]:
    """The figures the findings rest on, for the queries that cross sources and apart for those
    that do not: at one client, in how many PostgreSQL's median is lower and the geometric mean of
    Trino's time over PostgreSQL's; under load, PostgreSQL's queries a second over Trino's; the
    queries Trino is faster on; each engine's queries not timed and why."""
    rows = per_query(result)
    timed = [r for r in rows if "trino_over_pg" in r]
    by_cells = {(c["engine"], c["clients"]): c for c in cells(result)}
    out: dict[str, Any] = {"scale": result["settings"]["scale"]}
    for name, crosses in (("cross_source", True), ("one_source", False)):
        group = [r for r in timed if r["crosses_sources"] == crosses]
        out[name] = {
            "timed": len(group),
            "pg_faster": sum(r["trino_over_pg"] > 1 for r in group),
            "trino_over_pg_geomean": _geomean(r["trino_over_pg"] for r in group),
            "trino_faster": [r["query"] for r in group if r["trino_over_pg"] < 1],
        }
    out["throughput"] = {
        str(clients): by_cells[("pg", clients)]["qps"]["median"]
        / by_cells[("trino", clients)]["qps"]["median"]
        for clients in sorted({c for _, c in by_cells})
        if ("pg", clients) in by_cells and ("trino", clients) in by_cells
    }
    out["not_timed"] = {
        engine: {r["query"]: r[f"{engine}_gate"] for r in rows if r[f"{engine}_gate"] != "same"}
        for engine in ENGINES
    }
    out["errors_in_timing"] = sum(c["errors"] for c in by_cells.values())
    return out


def _s(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:.3f}" if value < 10 else f"{value:,.1f}"


def tables(result: Mapping[str, Any]) -> list[str]:
    """The write-up's tables: each engine at each client count, then each query."""
    lines = [
        "| Engine | Clients | Queries a second | p50 s | p95 s | Errors "
        "| CPU s a query: engine, Provisa, PostgreSQL source, ClickHouse source, clients "
        "| Limited by |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for c in cells(result):
        cpu = c["cpu_s_per_query"]
        lines.append(
            f"| {c['engine']} | {c['clients']} "
            f"| {c['qps']['median']:.3f} ({c['qps']['range'][0]:.3f} to {c['qps']['range'][1]:.3f}) "
            f"| {_s(c['p50_s']['median'])} | {_s(c['p95_s']['median'])} | {c['errors']} "
            f"| {cpu['engine']:.2f}, {cpu['provisa']:.2f}, {cpu['postgresql']:.2f}, "
            f"{cpu['clickhouse']:.2f}, {cpu['client']:.3f} | {', '.join(c['limited_by']) or '-'} |"
        )
    lines += [
        "",
        "| Query | Crosses sources | pg answer | trino answer "
        "| Engine CPU s at the gate: pg, trino | pg p50 s | trino p50 s | Trino time / pg time |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in per_query(result):
        ratio = r.get("trino_over_pg")
        lines.append(
            f"| Q{r['query']} | {'yes' if r['crosses_sources'] else 'no'} "
            f"| {r['pg_gate']} | {r['trino_gate']} "
            f"| {_s(r['pg_gate_engine_cpu_s'])}, {_s(r['trino_gate_engine_cpu_s'])} "
            f"| {_s(r['pg_p50_s'])} | {_s(r['trino_p50_s'])} "
            f"| {'-' if ratio is None else f'{ratio:.2f}'} |"
        )
    return lines


# --------------------------------------------------------------------------------------------
# Sending queries
# --------------------------------------------------------------------------------------------


def run_query(dsn: str, sql: str, timeout_s: float) -> tuple[float, list[tuple[Any, ...]]]:
    """``sql`` on a new pgwire connection: the seconds from sending it to its last row, and its
    rows. A query still running at ``timeout_s`` is cancelled and raises TimeoutError."""
    import psycopg

    with psycopg.connect(dsn, autocommit=True) as conn:
        fired = threading.Event()

        def cancel() -> None:
            fired.set()
            conn.cancel_safe()

        timer = threading.Timer(timeout_s, cancel)
        began = time.perf_counter()
        timer.start()
        try:
            with conn.cursor() as cur:
                cur.execute(sql)
                rows = cur.fetchall()
        except psycopg.Error:
            if fired.is_set():
                raise TimeoutError(f"not finished in {timeout_s:g} s") from None
            raise
        finally:
            timer.cancel()
        return time.perf_counter() - began, rows


def run_streams(
    dsn: str,
    texts: Mapping[int, str],
    clients: int,
    seed: int,
    round_: int,
    timeout_s: float,
) -> tuple[float, list[dict[str, Any]]]:
    """``clients`` clients at once, each running every query once in its own order: the wall
    seconds of the whole step and one sample a query run."""

    def client(n: int) -> list[dict[str, Any]]:
        samples = []
        for number in stream_order(list(texts), seed, round_, n):
            began = time.time()
            try:
                seconds, rows = run_query(dsn, texts[number], timeout_s)
                error = None
            except Exception as exc:  # noqa: BLE001 - a failed query is a sample with its error
                seconds, rows, error = time.time() - began, [], f"{type(exc).__name__}: {exc}"
            samples.append(
                {
                    "query": number,
                    "client": n,
                    "began": began,
                    "seconds": seconds,
                    "rows": len(rows),
                    "error": error,
                }
            )
        return samples

    began = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(clients) as pool:
        done = list(pool.map(client, range(clients)))
    return time.perf_counter() - began, [s for samples in done for s in samples]


# --------------------------------------------------------------------------------------------
# The data
# --------------------------------------------------------------------------------------------

PG_TYPES = {"INTEGER": "integer", "BIGINT": "bigint", "VARCHAR": "text", "DATE": "date"}
CH_TYPES = {"INTEGER": "Int32", "BIGINT": "Int64", "VARCHAR": "String", "DATE": "Date"}
KEYS = {
    "customer": ("c_custkey",),
    "orders": ("o_orderkey",),
    "nation": ("n_nationkey",),
    "region": ("r_regionkey",),
    "lineitem": ("l_orderkey", "l_linenumber"),
    "part": ("p_partkey",),
    "partsupp": ("ps_partkey", "ps_suppkey"),
    "supplier": ("s_suppkey",),
}


def column_type(duck_type: str, kinds: Mapping[str, str]) -> str:
    t = duck_type.upper()
    if t.startswith("DECIMAL"):
        return ("numeric" if kinds is PG_TYPES else "Decimal") + t[len("DECIMAL") :]
    return kinds[t]


def pg_ddl(table: str, columns: Sequence[tuple[str, str]]) -> str:
    cols = ", ".join(f"{n} {column_type(t, PG_TYPES)} NOT NULL" for n, t in columns)
    return f"CREATE TABLE {table} ({cols}, PRIMARY KEY ({', '.join(KEYS[table])}))"


def clickhouse_ddl(table: str, columns: Sequence[tuple[str, str]]) -> str:
    cols = ", ".join(f"{n} {column_type(t, CH_TYPES)}" for n, t in columns)
    return f"CREATE TABLE {table} ({cols}) ENGINE = MergeTree ORDER BY ({', '.join(KEYS[table])})"


def generate(path: Path, scale: float) -> dict[str, list[tuple[str, str]]]:
    """DuckDB's dbgen at ``scale`` into the database file ``path``: each table's columns."""
    import duckdb

    con = duckdb.connect(str(path))
    try:
        con.execute("INSTALL tpch")
        con.execute("LOAD tpch")
        con.execute(f"CALL dbgen(sf = {scale})")
        return {
            table: [(r[0], r[1]) for r in con.execute(f"DESCRIBE {table}").fetchall()]
            for table in tq.PLACEMENT
        }
    finally:
        con.close()


def reference(path: Path, scale: float) -> dict[int, dict[str, Any]]:
    """DuckDB's answer to every query over the generated tables, and how long it took."""
    import duckdb

    con = duckdb.connect(str(path), read_only=True)
    out = {}
    try:
        for number in sorted(tq.QUERIES):
            began = time.perf_counter()
            rows = con.execute(tq.text(number, "", scale)).fetchall()
            out[number] = {"rows": rows, "seconds": time.perf_counter() - began}
    finally:
        con.close()
    return out


def load_postgresql(dsn: str, duck: Path, work: Path, columns: Mapping[str, Any]) -> None:
    import duckdb
    import psycopg

    con = duckdb.connect(str(duck), read_only=True)
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            for table in (t for t, s in tq.PLACEMENT.items() if s == tq.POSTGRESQL):
                csv = work / f"{table}.csv"
                con.execute(f"COPY {table} TO '{csv}' (FORMAT csv, HEADER false)")
                conn.execute(pg_ddl(table, columns[table]))
                with conn.cursor().copy(f"COPY {table} FROM STDIN (FORMAT csv)") as copy_in:
                    with csv.open("rb") as f:
                        while chunk := f.read(1 << 20):
                            copy_in.write(chunk)
                csv.unlink()
            conn.execute("VACUUM ANALYZE")
    finally:
        con.close()


def clickhouse_command(url: str, sql: str, body: Any = None) -> str:
    import httpx

    r = httpx.post(
        url,
        params={"query": sql},
        content=body,
        headers={"X-ClickHouse-User": "default", "X-ClickHouse-Key": CLICKHOUSE_PASSWORD},
        timeout=3600.0,
    )
    if r.status_code != 200:
        raise RuntimeError(f"ClickHouse refused {sql[:200]}: {r.status_code} {r.text[:2000]}")
    return r.text


def load_clickhouse(url: str, duck: Path, work: Path, columns: Mapping[str, Any]) -> None:
    import duckdb

    con = duckdb.connect(str(duck), read_only=True)
    try:
        for table in (t for t, s in tq.PLACEMENT.items() if s == tq.CLICKHOUSE):
            parquet = work / f"{table}.parquet"
            con.execute(f"COPY {table} TO '{parquet}' (FORMAT parquet)")
            clickhouse_command(url, clickhouse_ddl(table, columns[table]))
            with parquet.open("rb") as f:
                clickhouse_command(url, f"INSERT INTO {table} FORMAT Parquet", f)
            parquet.unlink()
            clickhouse_command(url, f"OPTIMIZE TABLE {table} FINAL")
    finally:
        con.close()


def row_counts(pg_dsn: str, ch_url: str) -> dict[str, int]:
    import psycopg

    out = {}
    with psycopg.connect(pg_dsn) as conn:
        for table in (t for t, s in tq.PLACEMENT.items() if s == tq.POSTGRESQL):
            out[table] = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    for table in (t for t, s in tq.PLACEMENT.items() if s == tq.CLICKHOUSE):
        out[table] = int(clickhouse_command(ch_url, f"SELECT count() FROM {table}").strip())
    return out


# --------------------------------------------------------------------------------------------
# The stack
# --------------------------------------------------------------------------------------------


def healthcheck(test: str) -> dict[str, Any]:
    return {"test": ["CMD-SHELL", test], "interval": "3s", "timeout": "5s", "retries": 200}


def compose_services(
    ports: Mapping[str, int],
    plan: EnginePlan,
    etc: Path,
    source_mem: str,
    engine_mem: int,
) -> dict[str, Any]:
    """The stack: the control plane, both sources, both engines (Trino with Zaychik) and MinIO,
    each pinned to its cores. The engines take the host's network: they dial the sources at the
    loopback addresses Provisa knows."""
    import harness_trial as ht
    import local_proof as lp
    import yaml

    from competitor_stack import cpuset_text

    perf = yaml.safe_load((lp.PERF / "docker-compose.yml").read_text())
    label = {"com.provisa.benchengines": "1"}
    source_bytes = _bytes(source_mem)
    pg_source = [
        "postgres",
        "-c",
        f"shared_buffers={(source_bytes >> 20) // 4}MB",
        "-c",
        f"effective_cache_size={(source_bytes >> 20) * 3 // 4}MB",
        "-c",
        "max_connections=400",
    ]
    clickhouse = {
        "image": perf["services"]["clickhouse"]["image"],
        "environment": dict(perf["services"]["clickhouse"]["environment"]),
        "ulimits": perf["services"]["clickhouse"]["ulimits"],
        "ports": [f"127.0.0.1:{ports['clickhouse']}:8123"],
        "cpuset": cpuset_text(plan.clickhouse),
        "mem_limit": source_mem,
        "healthcheck": healthcheck("wget -q --spider http://localhost:8123/ping"),
        "labels": label,
    }
    pg_env = {"POSTGRES_USER": "provisa", "POSTGRES_PASSWORD": "provisa", "POSTGRES_DB": "tpch"}
    engine_cpus = cpuset_text(plan.engine)
    services: dict[str, Any] = {
        "control": {
            "image": lp.CONTROL_PLANE_PG_IMAGE,
            "environment": {**pg_env, "POSTGRES_DB": "provisa_bench"},
            "command": ["postgres", "-c", "max_connections=400"],
            "ports": [f"127.0.0.1:{ports['control']}:5432"],
            "shm_size": "1g",
            "cpuset": cpuset_text(plan.system),
            "mem_limit": "4g",
            "healthcheck": healthcheck("pg_isready -U provisa -d provisa_bench"),
            "labels": label,
        },
        "postgresql": {
            "image": lp.CONTROL_PLANE_PG_IMAGE,
            "environment": pg_env,
            "command": pg_source,
            "ports": [f"127.0.0.1:{ports['postgresql']}:5432"],
            "shm_size": "2g",
            "cpuset": cpuset_text(plan.postgresql),
            "mem_limit": source_mem,
            "healthcheck": healthcheck("pg_isready -U provisa -d tpch"),
            "labels": label,
        },
        "clickhouse": clickhouse,
        "engine-pg": {
            "image": PERF_PG_IMAGE,
            "build": {"context": str(lp.PERF), "dockerfile": "Dockerfile.postgres"},
            "environment": {**pg_env, "POSTGRES_DB": "engine"},
            "command": [
                "postgres",
                *[a for s in pg_engine_settings(engine_mem, ports["engine-pg"]) for a in ("-c", s)],
            ],
            "network_mode": "host",
            "shm_size": "2g",
            "cpuset": engine_cpus,
            "mem_limit": engine_mem,
            "healthcheck": healthcheck(f"pg_isready -p {ports['engine-pg']} -U provisa -d engine"),
            "labels": label,
        },
        "trino": {
            "image": TRINO_IMAGE,
            "network_mode": "host",
            "environment": {"HOSTNAME": "benchtrino"},
            "volumes": [
                f"{etc / 'config.properties'}:/etc/trino/config.properties:ro",
                f"{etc / 'jvm.config'}:/etc/trino/jvm.config:ro",
                f"{lp.PERF / 'trino' / 'node.properties'}:/etc/trino/node.properties:ro",
            ],
            "cpuset": engine_cpus,
            "mem_limit": engine_mem - ZAYCHIK_MEM,
            "healthcheck": healthcheck(
                f"trino --server localhost:{ports['trino']} --execute 'SELECT 1'"
            ),
            "labels": label,
        },
        "zaychik": {
            **ht.zaychik_service(ports),
            "cpuset": engine_cpus,
            "mem_limit": ZAYCHIK_MEM,
            "labels": label,
        },
        "minio": {**ht.minio_service(ports), "cpuset": cpuset_text(plan.system), "labels": label},
    }
    return {"services": services}


def _bytes(text: str) -> int:
    import competitor_limits as cl

    return cl.parse_bytes(text)


#: Each engine's containers: what is frozen while the other runs, and whose CPU is the engine's.
ENGINE_CONTAINERS = {"pg": ("engine-pg",), "trino": ("trino", "zaychik")}


class Stack:
    """The stack of one run, up while the ``with`` block runs and removed after it."""

    def __init__(self, args: argparse.Namespace) -> None:
        import competitor_stack as cs

        self.args = args
        self.out = Path(args.out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.plan = engine_plan(
            cs.physical_cores(cs.read_siblings()),
            args.postgresql_cores,
            args.clickhouse_cores,
            args.engine_cores,
            args.provisa_cores,
            args.harness_cores,
        )
        self.engine_mem = _bytes(args.engine_mem)
        self.ports: dict[str, int] = {}
        self.etc = self.out / "trino-etc"
        self.compose_path = self.out / "docker-compose.engines.yml"
        self.compose = ["docker", "compose", "-p", PROJECT, "-f", str(self.compose_path)]
        self.servers: dict[str, Any] = {}
        self.server_cgroups: dict[str, Path] = {}
        self.columns: dict[str, list[tuple[str, str]]] = {}

    def __enter__(self) -> Stack:
        import harness_trial as ht
        import local_proof as lp
        import yaml

        from provisa.core.port_lease import lease_ports

        names = (
            "control",
            "postgresql",
            "clickhouse",
            "engine-pg",
            "trino",
            "zaychik",
            "minio",
            "minio-console",
        )
        self.ports = dict(zip(names, lease_ports(len(names)), strict=True))
        self.etc.mkdir(exist_ok=True)
        (self.etc / "config.properties").write_text(trino_config(self.ports["trino"]))
        perf_jvm = (lp.PERF / "trino" / "jvm.config").read_text()
        (self.etc / "jvm.config").write_text(trino_jvm(perf_jvm, self.engine_mem))
        services = compose_services(
            self.ports, self.plan, self.etc, self.args.source_mem, self.engine_mem
        )
        self.compose_path.write_text(yaml.safe_dump(services, sort_keys=False))
        try:
            lp.run([*self.compose, "up", "-d", "--build", "--wait"])
            ht.create_otel_bucket(self.ports)
            lp.control_plane_on_stack({"bench-postgresql": self.ports["control"]})
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        import competitor_stack as cs

        for engine in list(self.servers):
            self.thaw(engine)
            self.stop_server(engine)
        logs = subprocess.run(
            [*self.compose, "logs", "--no-color", "--tail", "400"],
            capture_output=True,
            text=True,
            check=False,
        )
        (self.out / "compose.log").write_text(logs.stdout + logs.stderr)
        for path in self.server_cgroups.values():
            if path.exists():
                cs.freeze(path, False)
        subprocess.run([*self.compose, "down", "-v", "--remove-orphans"], check=False)

    # ---- what it holds
    @property
    def pg_dsn(self) -> str:
        return f"postgresql://provisa:provisa@127.0.0.1:{self.ports['postgresql']}/tpch"

    @property
    def ch_url(self) -> str:
        return f"http://127.0.0.1:{self.ports['clickhouse']}/"

    def container(self, service: str) -> str:
        return subprocess.run(
            [*self.compose, "ps", "-q", service], capture_output=True, text=True, check=True
        ).stdout.strip()

    def cgroup(self, service: str) -> Path:
        import competitor_limits as cl

        return cl.container_cgroup(self.container(service))

    def cpu_seconds(self, engine: str) -> dict[str, float]:
        """The CPU each part has used: the engine's containers, its Provisa server, each source."""
        import competitor_limits as cl

        def used(path: Path) -> float:
            return cl.Cgroup(path.name, path).read().cpu_s

        return {
            "engine": sum(used(self.cgroup(s)) for s in ENGINE_CONTAINERS[engine]),
            "provisa": used(self.server_cgroups[engine]),
            "postgresql": used(self.cgroup("postgresql")),
            "clickhouse": used(self.cgroup("clickhouse")),
            # the clients: this process's threads, every one of them
            "client": time.process_time(),
        }

    # ---- the data
    def load(self, scale: float) -> dict[str, Any]:
        work = self.out / "data"
        work.mkdir(exist_ok=True)
        duck = work / f"tpch-sf{scale:g}.duckdb"
        duck.unlink(missing_ok=True)
        began = time.perf_counter()
        self.columns = generate(duck, scale)
        generated = time.perf_counter() - began
        answers = reference(duck, scale)
        load_postgresql(self.pg_dsn, duck, work, self.columns)
        load_clickhouse(self.ch_url, duck, work, self.columns)
        duck.unlink()
        return {
            "generate_s": generated,
            "load_s": time.perf_counter() - began,
            "rows": row_counts(self.pg_dsn, self.ch_url),
            "columns": self.columns,
            "answers": answers,
        }

    # ---- the Provisa servers
    def start_server(self, engine: str) -> None:
        """Provisa on ``engine``, in a cgroup of its own on Provisa's cores from its first
        process on."""
        import competitor_limits as cl
        import competitor_stack as cs
        import local_proof as lp
        import yaml

        perf = yaml.safe_load((lp.PERF / "config.yaml").read_text())
        path = self.out / f"provisa-{engine}.yaml"
        path.write_text(
            yaml.safe_dump(
                provisa_config(perf, engine, self.columns, self.args.timeout_s), sort_keys=False
            )
        )
        server = lp._proof_server_class()(  # noqa: SLF001
            f"benchengines{os.getpid()}{engine}",
            engine=engine,
            control_plane="own",
            enable_pgwire=True,
            config=str(path),
            env={
                "TPCH_POSTGRESQL_HOST": "127.0.0.1",
                "TPCH_POSTGRESQL_PORT": str(self.ports["postgresql"]),
                "TPCH_CLICKHOUSE_HOST": "127.0.0.1",
                "TPCH_CLICKHOUSE_PORT": str(self.ports["clickhouse"]),
                "PROVISA_TRINO_ETC_DIR": str(self.etc / f"provisa-{engine}"),
                **engine_env(engine, self.ports),
            },
        )
        # The server renders Trino's catalogs into this tree; the checkout's own must stay clean.
        etc = self.etc / f"provisa-{engine}"
        if not etc.exists():
            shutil.copytree(lp.REPO / "trino", etc)
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            starting = pool.submit(server.start, timeout=900)
            while not starting.done():
                if server._proc is not None:  # noqa: SLF001
                    self.server_cgroups[engine] = cl.place_in_cgroup(
                        f"{PROJECT}-{engine}",
                        server._proc.pid,  # noqa: SLF001
                        _bytes(self.args.provisa_mem),
                        cs.cpuset_text(self.plan.provisa),
                    )
                    break
                time.sleep(0.002)
            starting.result()
        self.servers[engine] = server

    def stop_server(self, engine: str) -> None:
        server = self.servers.pop(engine, None)
        if server is not None:
            server.stop_process()

    def dsn(self, engine: str) -> str:
        port = self.servers[engine].pgwire_port
        return f"postgresql://{ROLE}:ignored@127.0.0.1:{port}/provisa"

    def freeze(self, engine: str) -> None:
        import competitor_stack as cs

        for s in ENGINE_CONTAINERS[engine]:
            cs.freeze(self.cgroup(s), True)
        cs.freeze(self.server_cgroups[engine], True)

    def thaw(self, engine: str) -> None:
        import competitor_stack as cs

        if engine in self.server_cgroups and self.server_cgroups[engine].exists():
            cs.freeze(self.server_cgroups[engine], False)
        for s in ENGINE_CONTAINERS[engine]:
            cs.freeze(self.cgroup(s), False)

    def recover(self, engine: str) -> None:
        """After a query did not finish: the engine's containers and its server started again,
        so nothing of that query runs on."""
        import local_proof as lp

        self.stop_server(engine)
        lp.run([*self.compose, "restart", *ENGINE_CONTAINERS[engine]])
        lp.run([*self.compose, "up", "-d", "--wait", *ENGINE_CONTAINERS[engine]])
        self.start_server(engine)

    def settle(self, engine: str, window_s: float = 2.0, timeout_s: float = 300.0) -> None:
        """Until the engine and its server use under a tenth of a CPU each."""
        deadline = time.monotonic() + timeout_s
        while True:
            before = self.cpu_seconds(engine)
            time.sleep(window_s)
            after = self.cpu_seconds(engine)
            busy = {k: (after[k] - before[k]) / window_s for k in ("engine", "provisa")}
            if all(v < 0.1 for v in busy.values()):
                return
            if time.monotonic() > deadline:
                raise RuntimeError(f"{engine} still busy after {timeout_s:g} s: {busy}")

    def facts(self) -> dict[str, Any]:
        import competitor_stack as cs

        cpuinfo = Path("/proc/cpuinfo").read_text()
        model = next(
            line.split(":", 1)[1].strip()
            for line in cpuinfo.splitlines()
            if line.startswith("model name")
        )
        return {
            "cpu_model": model,
            "logical_cpus": os.cpu_count(),
            "plan": asdict(self.plan),
            "placement": {
                s: subprocess.run(
                    ["docker", "inspect", "-f", "{{.HostConfig.CpusetCpus}}", self.container(s)],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.strip()
                for s in ("postgresql", "clickhouse", "engine-pg", "trino", "zaychik")
            },
            "provisa_processes": {
                e: {str(p): cs.cpuset_text(c) for p, c in cs.cgroup_affinities(path).items()}
                for e, path in self.server_cgroups.items()
            },
            "harness": cs.cpuset_text(sorted(os.sched_getaffinity(0))),
            "commit": subprocess.run(
                ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
            ).stdout.strip(),
        }


def engine_env(engine: str, ports: Mapping[str, int]) -> dict[str, str]:
    import harness_trial as ht

    if engine == "pg":
        return {
            "PROVISA_ENGINE_URL": (
                f"postgresql://provisa:provisa@127.0.0.1:{ports['engine-pg']}/engine"
            )
        }
    return ht.engine_env("trino", ports)


# --------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------


def gate(
    stack: Stack, engine: str, scale: float, answers: Mapping[int, Any], timeout_s: float
) -> list[dict[str, Any]]:
    """Each query once on ``engine``, its answer checked against DuckDB's."""
    out = []
    for number in sorted(tq.QUERIES):
        before = stack.cpu_seconds(engine)
        entry: dict[str, Any] = {
            "engine": engine,
            "query": number,
            "crosses_sources": tq.crosses_sources(number),
        }
        began = time.perf_counter()
        try:
            seconds, rows = run_query(stack.dsn(engine), tq.text(number, DOMAIN, scale), timeout_s)
            why = answer_difference(answers[number]["rows"], rows)
            entry |= {"seconds": seconds, "rows": len(rows), "verdict": why or "same"}
            if why is not None:
                entry["verdict"] = f"different: {why}"
        except TimeoutError as exc:
            entry |= {"seconds": time.perf_counter() - began, "verdict": f"timeout: {exc}"}
        except Exception as exc:  # noqa: BLE001 - a query an engine refuses is a finding
            entry |= {
                "seconds": time.perf_counter() - began,
                "verdict": f"error: {type(exc).__name__}: {str(exc)[:1500]}",
            }
        after = stack.cpu_seconds(engine)
        entry["cpu_s"] = {k: after[k] - before[k] for k in after}
        out.append(entry)
        print(
            f"gate {engine} Q{number}: {entry['verdict'][:200]} {entry['seconds']:.2f} s",
            flush=True,
        )
        if entry["verdict"].startswith("timeout"):
            stack.recover(engine)
    return out


def run_all(args: argparse.Namespace) -> int:
    out_file = Path(args.out) / f"engines-sf{args.scale:g}.json"
    started = time.monotonic()
    with Stack(args) as stack:
        loaded = stack.load(args.scale)
        answers = loaded.pop("answers")
        os.sched_setaffinity(0, stack.plan.harness)
        result: dict[str, Any] = {
            "settings": {
                "scale": args.scale,
                "clients": list(args.clients),
                "rounds": args.rounds,
                "timeout_s": args.timeout_s,
                "seed": args.seed,
                "engine_mem": args.engine_mem,
                "source_mem": args.source_mem,
                "provisa_mem": args.provisa_mem,
                "pg_engine_settings": list(pg_engine_settings(stack.engine_mem, 0)[1:]),
                "trino_heap_mb": trino_heap_mb(stack.engine_mem),
                "trino_config": trino_config(0),
                "role": ROLE,
                "placement": tq.PLACEMENT,
            },
            "load": loaded,
            "reference": {
                n: {"rows": len(a["rows"]), "seconds": a["seconds"]} for n, a in answers.items()
            },
            "gate": [],
            "steps": [],
            "skipped": [],
        }

        def save() -> None:
            out_file.write_text(json.dumps(result, indent=1, default=str))

        for engine in ENGINES:
            stack.start_server(engine)
        result["facts"] = stack.facts()
        for engine in ENGINES:
            other = next(e for e in ENGINES if e != engine)
            stack.freeze(other)
            stack.thaw(engine)
            stack.settle(engine)
            result["gate"] += gate(stack, engine, args.scale, answers, args.timeout_s)
            save()
        right = {
            n
            for n in tq.QUERIES
            if all(g["verdict"] == "same" for g in result["gate"] if g["query"] == n)
        }
        texts = {n: tq.text(n, DOMAIN, args.scale) for n in sorted(right)}
        took: dict[tuple[str, int], float] = {}
        for round_ in range(args.rounds):
            for engine in engine_order(round_):
                other = next(e for e in ENGINES if e != engine)
                stack.freeze(other)
                stack.thaw(engine)
                for clients in args.clients:
                    left = args.budget_s - (time.monotonic() - started)
                    if took.get((engine, clients), 0.0) > left:
                        result["skipped"].append(
                            {
                                "engine": engine,
                                "clients": clients,
                                "round": round_,
                                "why": f"{left:.0f} s left of the budget, the last took "
                                f"{took[(engine, clients)]:.0f} s",
                            }
                        )
                        continue
                    stack.settle(engine)
                    before = stack.cpu_seconds(engine)
                    wall, samples = run_streams(
                        stack.dsn(engine), texts, clients, args.seed, round_, args.timeout_s * 3
                    )
                    after = stack.cpu_seconds(engine)
                    took[(engine, clients)] = wall
                    result["steps"].append(
                        {
                            "engine": engine,
                            "clients": clients,
                            "round": round_,
                            "wall_s": wall,
                            "samples": samples,
                            "cpu_s": {k: after[k] - before[k] for k in after},
                        }
                    )
                    errors = sum(s["error"] is not None for s in samples)
                    print(
                        f"{engine} x{clients} round {round_}: {len(samples)} queries in "
                        f"{wall:.1f} s, {errors} errors",
                        flush=True,
                    )
                    save()
        result["facts"] = stack.facts() | {"provisa_starts": len(stack.servers)}
        save()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--out", required=True)
    run.add_argument("--scale", type=float, required=True)
    run.add_argument("--clients", nargs="+", type=int, default=list(CLIENTS))
    run.add_argument("--rounds", type=int, default=ROUNDS)
    run.add_argument("--timeout-s", type=float, default=TIMEOUT_S)
    run.add_argument("--seed", type=int, default=SEED)
    run.add_argument(
        "--budget-s",
        type=float,
        default=3 * 3600.0,
        help="no step starts that the last of its kind says would end past this",
    )
    run.add_argument("--postgresql-cores", type=int, default=3)
    run.add_argument("--clickhouse-cores", type=int, default=3)
    run.add_argument("--engine-cores", type=int, default=6)
    run.add_argument("--provisa-cores", type=int, default=2)
    run.add_argument("--harness-cores", type=int, default=1)
    run.add_argument("--engine-mem", default="32g")
    run.add_argument("--source-mem", default="16g")
    run.add_argument("--provisa-mem", default="8g")
    shown = sub.add_parser("tables")
    shown.add_argument("result", type=Path)
    args = parser.parse_args()
    if args.command == "run":
        return run_all(args)
    result = json.loads(args.result.read_text())
    print("\n".join(tables(result)))
    print("\n" + json.dumps(claims(result), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
