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
amended 2026-12-15: POSTGRESQL AS THE ENGINE AGAINST TRINO, rerun first, staging never timed, two
live PostgreSQL sources and every core used, both engines read every source live).

The 22 TPC-H queries and a moderate-analytics set (tpch_queries.py) at one scale factor, their
tables split across two PostgreSQL source databases: sales (customer, orders, nation, region) and
supply (lineitem, part, partsupp, supplier). The same sources, data and queries are read through
two Provisa servers, one on each engine, sent as SQL over pgwire:

* **pg**: Provisa's PostgreSQL engine, the perf PostgreSQL image (Dockerfile.postgres) in a
  container of its own. It reads both sources live through postgres_fdw, as Provisa attaches them.
* **trino**: Trino 481 with the Zaychik Flight proxy Provisa reads its results through, and the
  MinIO its OTel store needs. Provisa creates its catalogs (one PostgreSQL connector a source).

Each engine runs on the same whole cores and the same memory (``--engine-mem``; Trino's share is
its JVM and Zaychik together). Each is on its product's ordinary sizing for that memory: PostgreSQL
with ``shared_buffers`` a quarter of it and ``effective_cache_size`` three quarters (PostgreSQL's
documented starting point) and its parallel query settings set for its CPUs (``pg_engine_settings``),
Trino with its heap at 80% of its container (Trino's guidance) and its query memory limits at their
defaults. The engine not under test, and its Provisa server, are frozen (cgroup freezer) while the
other runs.

The run, for one scale factor. Everything before step 5 is staging and is never timed; what it
took is reported apart (``staging``):

1. **Load.** DuckDB's dbgen makes the tables; each source's are copied in with primary keys and
   analysed. DuckDB answers every query over the same tables: the reference answers.
2. **Attach.** Both Provisa servers start (Provisa attaches the sources to its engine at its start),
   and the run reads back that no table is replicated or materialized (``replicate_problems``).
3. **Gate.** Each engine answers each query once (its first plan compiled here), its answer compared
   with the reference (same rows as a multiset; numbers within 0.01 or one part in a million,
   TPC-H's answer check of 2.1.3.5). A query that errs, answers wrongly or does not finish in
   ``--timeout-s`` is reported for that engine and not timed; after a timeout the engine and its
   server are started again.
4. **Plans.** Each engine runs each query once more while the run reads how: the PostgreSQL
   engine's plans by auto_explain (EXPLAIN ANALYZE, with the parallel workers planned and launched
   and each foreign scan's remote SQL), Trino's by EXPLAIN of the statement Provisa sent it; the
   statements each source ran (pg_stat_statements); the engine's CPU time per logical CPU from
   /proc/stat against its cgroups' (the check that the cgroups hold every engine process) and the
   engine processes that were busy. A query either engine answers only from a copy is not timed
   (``read_verdict``).
5. **Timing.** The queries both engines answered rightly and read live, as TPC-H's power and
   throughput tests run them: in each round, at each client count, every client runs every query
   once, in an order of its own (seeded: the same for both engines), on a pgwire connection of its
   own. Rounds alternate which engine goes first. Each step reads the CPU of the engine, Provisa
   and both sources from their cgroups; CPU a query is shown only beside the cores the engine kept
   busy. Each difference carries its 95% interval and verdict (margin.py).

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
import re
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

import margin as mg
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
SOURCE_ID = {tq.SALES: "tpch-sales", tq.SUPPLY: "tpch-supply"}
SOURCE_DESCRIPTION = {
    tq.SALES: "TPC-H customers, orders, nations and regions",
    tq.SUPPLY: "TPC-H line items, parts, suppliers and their supply costs",
}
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
# The background workers PostgreSQL's default max_worker_processes (8) leaves room for, kept beside
# the parallel workers.
BACKGROUND_WORKERS = 8
# The engine's cgroups hold every engine process when they account for this share of the time its
# CPUs were busy (/proc/stat), or more.
COVERED_SHARE = 0.9
# The ports of the stack, by service.
PORT_NAMES = (
    "control",
    tq.SALES,
    tq.SUPPLY,
    "engine-pg",
    "trino",
    "zaychik",
    "minio",
    "minio-console",
)
# Where the PostgreSQL engine writes its JSON log: auto_explain's plans are read from it.
PG_DATA = "/var/lib/postgresql/data"
PG_PLAN_LOG = f"{PG_DATA}/log/engine.json"

# How a query was read, as the plans show it.
LIVE = "live through the engine"
LIVE_DIRECT = "live, sent straight to its source"
STAGED = "from a copy"
NOT_SHOWN = "not shown to read every source"
NO_ENGINE_PLAN = "no engine plan"
READ_LIVE = (LIVE, LIVE_DIRECT)


# --------------------------------------------------------------------------------------------
# The split of the machine
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class EnginePlan:
    system: tuple[int, ...]
    sales: tuple[int, ...]
    supply: tuple[int, ...]
    engine: tuple[int, ...]
    provisa: tuple[int, ...]
    harness: tuple[int, ...]


def engine_plan(
    cores: Sequence[tuple[int, ...]],
    sales: int,
    supply: int,
    engine: int,
    provisa: int,
    harness: int,
) -> EnginePlan:
    """Whole physical cores for each part, in core order: one for the system (docker, the control
    plane, MinIO), then each source's, the engine's (both engines, one at a time), Provisa's (both
    servers, one at a time) and the clients'."""
    counts = (1, sales, supply, engine, provisa, harness)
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


def pg_engine_settings(mem_bytes: int, port: int, cpus: int) -> tuple[str, ...]:
    """The PostgreSQL engine's settings for ``mem_bytes`` of memory and ``cpus`` logical CPUs.

    Memory: PostgreSQL's documented starting point (shared_buffers a quarter, effective_cache_size
    three quarters). Parallel query (REQ-2396, every core used), as PostgreSQL's documentation
    relates the three settings: parallel workers come from the max_worker_processes pool, limited by
    max_parallel_workers, and one Gather takes up to max_parallel_workers_per_gather of them beside
    its leader. So the cluster may run a worker on every CPU (``max_parallel_workers = cpus``), one
    query alone may take every CPU (its leader and ``cpus - 1`` workers), and the pool keeps
    PostgreSQL's default 8 background workers beside them. auto_explain is loaded and off (its
    log_min_duration at its default, -1: set here it would outrank ALTER SYSTEM, which turns it on),
    and the log is also written as JSON: the plans pass turns it on to read every statement's
    plan."""
    mb = mem_bytes >> 20
    return (
        f"port={port}",
        "shared_preload_libraries=pg_duckdb,auto_explain",
        f"shared_buffers={mb // 4}MB",
        f"effective_cache_size={mb * 3 // 4}MB",
        "max_connections=200",
        f"max_worker_processes={cpus + BACKGROUND_WORKERS}",
        f"max_parallel_workers={cpus}",
        f"max_parallel_workers_per_gather={cpus - 1}",
        "logging_collector=on",
        "log_destination=stderr,jsonlog",
        "log_filename=engine.log",
        "log_rotation_age=0",
        "log_rotation_size=0",
    )


#: The settings that make auto_explain log each statement's EXPLAIN ANALYZE, parallel workers and
#: remote SQL included, without timing each node (so the plans pass runs near its usual speed).
EXPLAIN_ON = (
    ("auto_explain.log_analyze", "on"),
    ("auto_explain.log_timing", "off"),
    ("auto_explain.log_verbose", "on"),
    ("auto_explain.log_format", "json"),
    ("auto_explain.log_nested_statements", "on"),
    ("auto_explain.log_min_duration", "0"),
)


def explain_settings(on: bool) -> list[str]:
    """The statements that turn auto_explain's logging on (the plans pass) or off (before any
    timing), then reload the configuration so every backend takes them."""
    if on:
        sets = [f"ALTER SYSTEM SET {name} = {value}" for name, value in EXPLAIN_ON]
    else:
        sets = ["ALTER SYSTEM SET auto_explain.log_min_duration = -1"]
    return [*sets, "SELECT pg_reload_conf()"]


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


def env_name(source: str, part: str) -> str:
    return f"TPCH_{source.upper()}_{part}"


def tables_in(source: str) -> list[str]:
    return sorted(t for t, s in tq.PLACEMENT.items() if s == source)


def provisa_config(
    perf: Mapping[str, Any],
    engine: str,
    columns: Mapping[str, Sequence[tuple[str, str]]],
    timeout_s: float,
) -> dict[str, Any]:
    """The bench server's config on ``engine``: the perf config's roles and naming, the two
    PostgreSQL sources with the TPC-H tables (``columns``: each table's columns as DuckDB typed
    them), no response cache, no row cap, a request timeout and an engine query timeout past the
    gate's (both engines under the same one; the setting is ``engine_query_timeout``), and no table ever
    replicated: replicate -1 on every table and both sources (left at the default, a table read
    this often is served from a replica after its first hundred reads; REQ-2396, read live)."""
    config = {k: copy.deepcopy(perf[k]) for k in KEPT if k in perf}
    config["federation_engine"] = "postgres" if engine == "pg" else engine
    config["cache"] = {"enabled": False}
    config["domains"] = [
        *config.get("domains", []),
        {"id": DOMAIN, "description": "TPC-H, its tables split across two PostgreSQL databases"},
    ]
    # The bench's own row cap, request timeout and engine query timeout over the perf config's.
    limits = config.setdefault("server", {}).setdefault("limits", {})
    limits.update(
        default_row_limit=10_000_000,
        request_timeout=int(timeout_s * 2),
        engine_query_timeout=int(timeout_s * 2),
    )
    if not any(r["id"] == ROLE for r in perf["roles"]):
        raise ValueError(f"the perf config has no role {ROLE}")
    config["sources"] = [
        {
            "id": SOURCE_ID[source],
            "type": "postgresql",
            "host": f"${{env:{env_name(source, 'HOST')}}}",
            "port": f"${{env:{env_name(source, 'PORT')}}}",
            "database": source,
            "username": "provisa",
            "password": "provisa",
            "description": SOURCE_DESCRIPTION[source],
            "replicate": -1,
        }
        for source in tq.SOURCES
    ]
    config["tables"] = [
        {
            "source_id": SOURCE_ID[tq.PLACEMENT[table]],
            "domain_id": DOMAIN,
            "schema": "public",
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
# Every table read live (REQ-2396, read-live amendment)
# --------------------------------------------------------------------------------------------


def replicate_problems(rows: Iterable[Mapping[str, Any]]) -> list[str]:
    """What the control plane holds that would serve a TPC-H table from a copy: each row a stored
    table with its own ``replicate``, its source's (``source_replicate``), ``materialize`` and
    ``row_materialize``. A table's own value wins over its source's (provisa.core.replicate); -1 is
    never. A table missing from the control plane is a problem too."""
    problems = []
    seen = set()
    for row in rows:
        table = row["table_name"]
        seen.add(table)
        own = row["replicate"]
        resolved = own if own is not None else row["source_replicate"]
        if resolved != -1:
            problems.append(f"{table}: replicate resolves to {resolved!r}, not -1 (never)")
        for flag in ("materialize", "row_materialize"):
            if row[flag]:
                problems.append(f"{table}: {flag} is on")
    for table in sorted(set(tq.PLACEMENT) - seen):
        problems.append(f"{table}: not in the control plane")
    return problems


def logged_plans(lines: Iterable[str]) -> list[dict[str, Any]]:
    """The plans auto_explain logged, from the PostgreSQL engine's JSON log lines: each the
    EXPLAIN document (``Query Text``, ``Plan``) of one statement."""
    plans = []
    for line in lines:
        if not line.strip():
            continue
        message = json.loads(line).get("message", "")
        head, sep, doc = message.partition("plan:\n")
        if sep and head.startswith("duration:"):
            plans.append(json.loads(doc))
    return plans


def _nodes(node: Mapping[str, Any]) -> Iterable[Mapping[str, Any]]:
    yield node
    for child in node.get("Plans", ()):
        yield from _nodes(child)


#: The node types that read a table of the engine's own.
LOCAL_SCANS = (
    "Seq Scan",
    "Index Scan",
    "Index Only Scan",
    "Bitmap Heap Scan",
    "Tid Scan",
    "Tid Range Scan",
    "Sample Scan",
)


def _names(text: str) -> set[str]:
    return {t for t in tq.PLACEMENT if re.search(rf"\b{t}\b", text)}


def pg_reading(plans: Sequence[Mapping[str, Any]], tables: Iterable[str]) -> dict[str, Any]:
    """How the PostgreSQL engine read a query, from its plans: the foreign scans (each source read
    live, its remote SQL) against any scan of a local table named as a TPC-H table (a copy), and
    the parallel workers planned and launched over every Gather."""
    nodes = [n for p in plans for n in _nodes(p["Plan"])]
    foreign = [n for n in nodes if n["Node Type"] == "Foreign Scan"]
    local = [
        f"{n['Schema']}.{n['Relation Name']}" if "Schema" in n else n["Relation Name"]
        for n in nodes
        if n["Node Type"] in LOCAL_SCANS and n.get("Relation Name") in tq.PLACEMENT
    ]
    shown: set[str] = set()
    for n in foreign:
        shown |= _names(
            " ".join(str(n.get(k, "")) for k in ("Relation Name", "Relations", "Remote SQL"))
        )
    if local:
        reads = STAGED
    elif not foreign:
        reads = NO_ENGINE_PLAN
    elif set(tables) <= shown:
        reads = LIVE
    else:
        reads = NOT_SHOWN
    return {
        "reads": reads,
        "foreign_scans": len(foreign),
        "local_scans": local,
        "remote_sql": [str(n.get("Remote SQL", ""))[:600] for n in foreign],
        "workers_planned": sum(n.get("Workers Planned", 0) for n in nodes),
        "workers_launched": sum(n.get("Workers Launched", 0) for n in nodes),
        "node_types": sorted({n["Node Type"] for n in nodes}),
    }


_TRINO_SCAN = re.compile(
    r"(?:TableScan|ScanFilterProject|ScanFilter|ScanProject)\[table = ([^:\s]+):(.*)"
)


def trino_reading(
    explains: Sequence[str], tables: Iterable[str], connectors: Mapping[str, str]
) -> dict[str, Any]:
    """How Trino read a query, from EXPLAIN of each statement Provisa sent it: each scan's catalog
    and the connector behind it (``connectors``: catalog to connector name). A scan of a catalog
    that is not a PostgreSQL connector, that names a TPC-H table, is a copy."""
    scans = [(m.group(1), m.group(2)) for text in explains for m in _TRINO_SCAN.finditer(text)]
    catalogs = sorted({c for c, _ in scans})
    staged = [c for c, rest in scans if connectors.get(c) != "postgresql" and _names(rest)]
    shown: set[str] = set()
    for catalog, rest in scans:
        if connectors.get(catalog) == "postgresql":
            shown |= _names(rest)
    if staged:
        reads = STAGED
    elif not scans:
        reads = NO_ENGINE_PLAN
    elif set(tables) <= shown:
        reads = LIVE
    else:
        reads = NOT_SHOWN
    return {
        "reads": reads,
        "catalogs": catalogs,
        "scans": len(scans),
        "staged": sorted(set(staged)),
    }


def read_verdict(
    reading: Mapping[str, Any], sources: Mapping[str, Mapping[str, Any]], wanted: Iterable[str]
) -> str:
    """The query's verdict: read live through the engine, or (with no engine plan: Provisa sent it
    straight to its one source) live when every source it reads ran statements for it; else as the
    engine's plans say."""
    if reading["reads"] != NO_ENGINE_PLAN:
        return reading["reads"]
    wanted = set(wanted)
    # only a query of one source can be sent straight to it: one across both needs the engine
    if len(wanted) == 1 and all(sources[s]["calls"] > 0 for s in wanted):
        return LIVE_DIRECT
    return NOT_SHOWN


# --------------------------------------------------------------------------------------------
# The CPUs
# --------------------------------------------------------------------------------------------

#: /proc/stat's per-CPU fields that are busy time: user, nice, system, irq, softirq, steal (idle
#: and iowait are not; guest time is already in user).
_BUSY_FIELDS = (0, 1, 2, 5, 6, 7)


#: Its interrupt fields: irq and softirq. The kernel's network receive work for a process runs
#: there, and is not charged to the process's cgroup.
_IRQ_FIELDS = (5, 6)


def cpu_ticks(stat: str, fields: Sequence[int] = _BUSY_FIELDS) -> dict[int, int]:
    """Each logical CPU's busy ticks so far, from /proc/stat (``fields``: which of its fields
    count; its interrupt time alone with ``_IRQ_FIELDS``)."""
    out = {}
    for line in stat.splitlines():
        name, _, rest = line.partition(" ")
        if name.startswith("cpu") and name[3:].isdigit():
            values = [int(v) for v in rest.split()]
            out[int(name[3:])] = sum(values[i] for i in fields)
    return out


def irq_ticks(stat: str) -> dict[int, int]:
    return cpu_ticks(stat, _IRQ_FIELDS)


def cpu_use(
    before: Mapping[int, int], after: Mapping[int, int], cpus: Iterable[int], hz: int = 100
) -> dict[int, float]:
    """The seconds each of ``cpus`` was busy between two readings (USER_HZ ticks)."""
    return {c: (after[c] - before[c]) / hz for c in cpus}


def coverage(
    cgroup_s: float, per_cpu: Mapping[int, float], irq: Mapping[int, float] | None = None
) -> float | None:
    """The engine's cgroups' CPU time over the time its CPUs were busy: near 1 when the cgroups
    hold every process that ran there. With ``irq`` (each CPU's interrupt seconds), over the busy
    time less the interrupts, which no cgroup is charged. None when the CPUs did nothing."""
    busy = sum(per_cpu.values()) - (sum(irq.values()) if irq else 0.0)
    return cgroup_s / busy if busy > 0 else None


def covered(share: float | None) -> bool:
    return share is None or share >= COVERED_SHARE


def processes_busy(tasks: Iterable[Any]) -> int:
    """The engine processes that used CPU (threads counted with their process)."""
    return len({t.tgid for t in tasks if t.ticks > 0})


def cpus_seen(tasks: Iterable[Any]) -> list[int]:
    return sorted({c for t in tasks if t.ticks > 0 for c in t.cpus})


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
# The streams and their figures
# --------------------------------------------------------------------------------------------


def unfinished_work(rows: Iterable[Sequence[Any]]) -> list[str]:
    """Of (id, state, sender, text) rows from Trino's system.runtime.queries or the PostgreSQL
    engine's pg_stat_activity, those still running: not finished, failed or idle."""
    done = {"FINISHED", "FAILED", "idle"}
    return [
        f"{ident} {state} from {sender or '-'}: {' '.join(str(text).split())[:300]}"
        for ident, state, sender, text in rows
        if state not in done
    ]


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
    part's CPU seconds a query and the cores it kept busy (its CPU seconds over the wall time), and
    which parts used ``LIMIT_SHARE`` of their CPUs."""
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
        "cores_busy": {k: v / wall for k, v in step["cpu_s"].items()},
    }
    figures["limited_by"] = sorted(
        part for part, n in cpus.items() if step["cpu_s"].get(part, 0.0) >= LIMIT_SHARE * wall * n
    )
    return figures


def _median_range(values: Sequence[float]) -> dict[str, Any]:
    return {"median": statistics.median(values), "range": [min(values), max(values)]}


def _cpus(result: Mapping[str, Any]) -> dict[str, int]:
    plan = result["facts"]["plan"]
    cpus = {k: len(plan[k]) for k in ("engine", "provisa", *tq.SOURCES)}
    cpus["client"] = len(plan["harness"])
    return cpus


def cells(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One cell an engine and client count: its rounds' figures, each the median of the rounds
    with their lowest and highest."""
    cpus = _cpus(result)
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
        for key in ("cpu_s_per_query", "cores_busy"):
            cell[key] = {
                part: statistics.median(r[key][part] for r in rounds) for part in rounds[0][key]
            }
        cell["limited_by"] = sorted({p for r in rounds for p in r["limited_by"]})
        out.append(cell)
    return out


# --------------------------------------------------------------------------------------------
# Which queries are compared, and the margins of error
# --------------------------------------------------------------------------------------------


def _profiles(result: Mapping[str, Any]) -> dict[tuple[str, int], Mapping[str, Any]]:
    return {(p["engine"], p["query"]): p for p in result.get("profile", [])}


def not_timed(result: Mapping[str, Any]) -> dict[str, dict[int, str]]:
    """Each engine's queries not timed and why: its gate verdict when not the same answer, else
    how its plans pass read the query when not live (REQ-2396: a query an engine answers only from
    a copy is not compared, naming the engine)."""
    profiles = _profiles(result)
    out: dict[str, dict[int, str]] = {e: {} for e in ENGINES}
    for g in result["gate"]:
        if g["verdict"] != "same":
            out[g["engine"]][g["query"]] = g["verdict"]
            continue
        p = profiles.get((g["engine"], g["query"]))
        if p is not None and p["reads"] not in READ_LIVE:
            out[g["engine"]][g["query"]] = f"reads: {p['reads']}"
    return out


def timed_queries(result: Mapping[str, Any]) -> list[int]:
    """The queries both engines answered rightly and were shown to read live."""
    profiles = _profiles(result)
    out = []
    for number in sorted(tq.ALL):
        gates = [g for g in result["gate"] if g["query"] == number]
        if len(gates) != len(ENGINES) or any(g["verdict"] != "same" for g in gates):
            continue
        reads = [profiles.get((e, number), {}).get("reads") for e in ENGINES]
        if all(r in READ_LIVE for r in reads):
            out.append(number)
    return out


def _round(took_s: Sequence[float], timeouts: int, wall_s: float | None = None) -> mg.Round:
    took = [s * 1000 for s in took_s]
    if wall_s is None:
        rps = len(took) / (sum(took) / 1000) if took else 0.0
    else:
        rps = len(took) / wall_s
    return mg.round_of(
        {
            "took_ms": took,
            "timeouts": timeouts,
            "p50_ms": percentile(took, 50) if took else None,
            "rps": rps,
        }
    )


def _steps(result: Mapping[str, Any], engine: str, clients: int) -> list[Mapping[str, Any]]:
    return sorted(
        (s for s in result["steps"] if s["engine"] == engine and s["clients"] == clients),
        key=lambda s: s["round"],
    )


def query_rounds(
    result: Mapping[str, Any], engine: str, clients: int, query: int
) -> list[mg.Round]:
    """One round a step: the times of ``query``'s runs in it (one a client), a failed run counted
    as a timeout."""
    rounds = []
    for step in _steps(result, engine, clients):
        mine = [s for s in step["samples"] if s["query"] == query]
        if mine:
            done = [s["seconds"] for s in mine if s["error"] is None]
            rounds.append(_round(done, len(mine) - len(done)))
    return rounds


def query_margins(result: Mapping[str, Any]) -> dict[tuple[int, int], mg.Margin]:
    """Each timed query at each client count: PostgreSQL's median time less Trino's, in ms, with
    its 95% interval and verdict (PostgreSQL is the side judged: ahead is PostgreSQL faster)."""
    out = {}
    clients_run = sorted({s["clients"] for s in result["steps"]})
    for number in timed_queries(result):
        for clients in clients_run:
            pg, trino = (query_rounds(result, e, clients, number) for e in ENGINES)
            if pg and trino:
                out[(number, clients)] = mg.compare(pg, trino, "p50", seed=f"{number}-{clients}")
    return out


def cell_margins(result: Mapping[str, Any]) -> dict[int, dict[str, mg.Margin]]:
    """Each client count: PostgreSQL's queries a second and p50 less Trino's, with intervals."""
    out: dict[int, dict[str, mg.Margin]] = {}
    for clients in sorted({s["clients"] for s in result["steps"]}):
        sides = []
        for engine in ENGINES:
            sides.append(
                [
                    _round(
                        [s["seconds"] for s in st["samples"] if s["error"] is None],
                        sum(s["error"] is not None for s in st["samples"]),
                        st["wall_s"],
                    )
                    for st in _steps(result, engine, clients)
                ]
            )
        if all(sides):
            out[clients] = {
                name: mg.compare(sides[0], sides[1], name, seed=f"cell-{clients}-{name}")
                for name in mg.FIGURES
            }
    return out


def _ratio(m: mg.Margin) -> float | None:
    """Trino's median time over PostgreSQL's, from a p50 margin."""
    pg = m.point + m.other
    return m.other / pg if pg > 0 and math.isfinite(pg) else None


def _geomean(values: Iterable[float]) -> float | None:
    values = list(values)
    return math.exp(sum(math.log(v) for v in values) / len(values)) if values else None


#: The groups the findings are told in.
GROUPS = {
    "tpch_cross": lambda n: tq.query_set(n) == tq.TPCH and tq.crosses_sources(n),
    "tpch_one": lambda n: tq.query_set(n) == tq.TPCH and not tq.crosses_sources(n),
    "moderate": lambda n: tq.query_set(n) == tq.MODERATE_SET,
}


def claims(result: Mapping[str, Any]) -> dict[str, Any]:
    """The figures the findings rest on: for TPC-H's queries that cross sources, those that do not,
    and the moderate set, at each client count, the verdicts (PostgreSQL ahead, behind, tied or
    undecided) and the geometric mean of Trino's median time over PostgreSQL's; the throughput
    verdicts; each engine's queries not timed and why; the least share of busy CPU time the
    engine's cgroups accounted for."""
    margins = query_margins(result)
    out: dict[str, Any] = {"scale": result["settings"]["scale"], "groups": {}}
    clients_run = sorted({c for _, c in margins})
    for name, member in GROUPS.items():
        out["groups"][name] = {}
        for clients in clients_run:
            group = {n: m for (n, c), m in margins.items() if c == clients and member(n)}
            verdicts = {v: 0 for v in (mg.AHEAD, mg.BEHIND, mg.TIE, mg.UNDECIDED)}
            for m in group.values():
                verdicts[m.verdict] += 1
            ratios = [r for r in (_ratio(m) for m in group.values()) if r]
            out["groups"][name][str(clients)] = {
                "timed": len(group),
                "verdicts": verdicts,
                "trino_over_pg_geomean": _geomean(ratios),
                "pg_behind": [
                    tq.label(n) for n, m in sorted(group.items()) if m.verdict == mg.BEHIND
                ],
                "pg_ahead": [
                    tq.label(n) for n, m in sorted(group.items()) if m.verdict == mg.AHEAD
                ],
            }
    out["throughput"] = {
        str(clients): {name: m.said() for name, m in figures.items()}
        for clients, figures in cell_margins(result).items()
    }
    out["not_timed"] = not_timed(result)
    out["errors_in_timing"] = sum(
        s["error"] is not None for step in result["steps"] for s in step["samples"]
    )
    out["coverage"] = engine_coverage(result)
    return out


def engine_coverage(result: Mapping[str, Any]) -> dict[str, dict[str, float | None]]:
    """Each engine's cgroups' CPU time over the time its CPUs were busy (/proc/stat): the least of
    its timed steps (each tens of seconds or more), and over its whole plans pass (each query alone
    is too short for /proc/stat's 10 ms ticks to say much)."""
    out: dict[str, dict[str, float | None]] = {}
    for e in ENGINES:
        mine = [s for s in result["steps"] if s["engine"] == e]
        steps = [s["coverage"] for s in mine if s.get("coverage")]
        less_irq = [s["coverage_less_irq"] for s in mine if s.get("coverage_less_irq")]
        plans = [p for p in result.get("profile", []) if p["engine"] == e and "per_cpu_s" in p]
        busy = sum(sum(p["per_cpu_s"].values()) for p in plans)
        cgroup = sum(p["cpu_s"]["engine"] for p in plans)
        out[e] = {
            "steps_min": min(steps, default=None),
            "steps_min_less_irq": min(less_irq, default=None),
            "plans_pass": cgroup / busy if busy > 0 else None,
        }
    return out


# --------------------------------------------------------------------------------------------
# The write-up's tables
# --------------------------------------------------------------------------------------------


def _s(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:.3f}" if value < 10 else f"{value:,.1f}"


def _ms(m: mg.Margin | None) -> str:
    return "-" if m is None else m.said()


def tables(result: Mapping[str, Any]) -> list[str]:
    """The write-up's tables: each engine at each client count (CPU a query beside the cores the
    engine kept busy), the throughput margins, then each query."""
    engine_cpus = _cpus(result)["engine"]
    lines = [
        "| Engine | Clients | Queries a second | p50 s | p95 s | Errors | Engine CPU s a query "
        f"| Cores kept busy (of {engine_cpus}) | CPU s a query: Provisa, sales, supply, clients "
        "| Limited by |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for c in cells(result):
        cpu = c["cpu_s_per_query"]
        lines.append(
            f"| {c['engine']} | {c['clients']} "
            f"| {c['qps']['median']:.3f} ({c['qps']['range'][0]:.3f} to {c['qps']['range'][1]:.3f}) "
            f"| {_s(c['p50_s']['median'])} | {_s(c['p95_s']['median'])} | {c['errors']} "
            f"| {cpu['engine']:.2f} | {c['cores_busy']['engine']:.2f} "
            f"| {cpu['provisa']:.2f}, {cpu['sales']:.2f}, {cpu['supply']:.2f}, {cpu['client']:.3f} "
            f"| {', '.join(c['limited_by']) or '-'} |"
        )
    lines += [
        "",
        "| Clients | Queries a second, PostgreSQL less Trino [95%] | p50 ms, PostgreSQL less Trino [95%] |",
        "|---|---|---|",
    ]
    for clients, figures in cell_margins(result).items():
        lines.append(f"| {clients} | {figures['rps'].said()} | {figures['p50'].said()} |")
    margins = query_margins(result)
    profiles = _profiles(result)
    gate = {(g["engine"], g["query"]): g for g in result["gate"]}
    lines += [
        "",
        "| Query | Set | Crosses sources | Answer: pg; trino | Reads: pg; trino "
        "| pg parallel workers launched (planned) "
        "| Plans pass, engine CPU s (cores kept busy): pg; trino "
        "| p50 ms at 1 client, PostgreSQL less Trino [95%] verdict | Verdict at 8 clients |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for number in sorted(tq.ALL):
        answers = [
            gate[(e, number)]["verdict"] if (e, number) in gate else "not run" for e in ENGINES
        ]
        prof = [profiles.get((e, number)) for e in ENGINES]
        reads = [p["reads"] if p else "-" for p in prof]
        pg_reading = prof[0]["reading"] if prof[0] else None
        workers = (
            f"{pg_reading['workers_launched']} ({pg_reading['workers_planned']})"
            if pg_reading and "workers_launched" in pg_reading
            else "-"
        )
        cpu = "; ".join(
            f"{_s(p['cpu_s']['engine'])} ({p['cores_busy']:.2f})"
            if p and p.get("cores_busy") is not None
            else "-"
            for p in prof
        )
        at8 = margins.get((number, 8))
        lines.append(
            f"| {tq.label(number)} | {tq.query_set(number)} "
            f"| {'yes' if tq.crosses_sources(number) else 'no'} "
            f"| {answers[0][:160]}; {answers[1][:160]} | {reads[0]}; {reads[1]} | {workers} | {cpu} "
            f"| {_ms(margins.get((number, 1)))} | {at8.verdict if at8 else '-'} |"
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


def trino_rows(port: int, sql: str) -> list[list[Any]]:
    """``sql`` on Trino over its HTTP protocol, as the bench's own user and source (so the
    statements Provisa sent are told apart from these)."""
    import httpx

    headers = {"X-Trino-User": "provisa-bench", "X-Trino-Source": BENCH_SOURCE}
    with httpx.Client(timeout=120.0) as client:
        r = client.post(f"http://127.0.0.1:{port}/v1/statement", content=sql, headers=headers)
        r.raise_for_status()
        doc = r.json()
        rows: list[list[Any]] = []
        while True:
            if "error" in doc:
                raise RuntimeError(f"Trino refused {sql[:200]}: {doc['error'].get('message')}")
            rows += doc.get("data", [])
            if "nextUri" not in doc:
                return rows
            r = client.get(doc["nextUri"], headers=headers)
            r.raise_for_status()
            doc = r.json()


#: The X-Trino-Source of the bench's own statements to Trino.
BENCH_SOURCE = "provisa-bench-engines"


# --------------------------------------------------------------------------------------------
# The data
# --------------------------------------------------------------------------------------------

PG_TYPES = {"INTEGER": "integer", "BIGINT": "bigint", "VARCHAR": "text", "DATE": "date"}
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


def column_type(duck_type: str) -> str:
    t = duck_type.upper()
    if t.startswith("DECIMAL"):
        return "numeric" + t[len("DECIMAL") :]
    return PG_TYPES[t]


def pg_ddl(table: str, columns: Sequence[tuple[str, str]]) -> str:
    cols = ", ".join(f"{n} {column_type(t)} NOT NULL" for n, t in columns)
    return f"CREATE TABLE {table} ({cols}, PRIMARY KEY ({', '.join(KEYS[table])}))"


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
        for number in sorted(tq.ALL):
            began = time.perf_counter()
            rows = con.execute(tq.text(number, "", scale)).fetchall()
            out[number] = {"rows": rows, "seconds": time.perf_counter() - began}
    finally:
        con.close()
    return out


def load_source(dsn: str, source: str, duck: Path, work: Path, columns: Mapping[str, Any]) -> None:
    """``source``'s tables copied in from DuckDB with their keys, analysed, and
    pg_stat_statements made in its database (the plans pass reads which statements it ran)."""
    import duckdb
    import psycopg

    con = duckdb.connect(str(duck), read_only=True)
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
            for table in tables_in(source):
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


def row_counts(dsns: Mapping[str, str]) -> dict[str, int]:
    import psycopg

    out = {}
    for source, dsn in dsns.items():
        with psycopg.connect(dsn) as conn:
            for table in tables_in(source):
                out[table] = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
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
    """The stack: the control plane, both PostgreSQL sources (pg_stat_statements loaded), both
    engines (Trino with Zaychik) and MinIO, each pinned to its cores. The engines take the host's
    network: they dial the sources at the loopback addresses Provisa knows."""
    import harness_trial as ht
    import local_proof as lp

    from competitor_stack import cpuset_text

    label = {"com.provisa.benchengines": "1"}
    source_mb = _bytes(source_mem) >> 20
    pg_env = {"POSTGRES_USER": "provisa", "POSTGRES_PASSWORD": "provisa"}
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
    }
    for source in tq.SOURCES:
        services[source] = {
            "image": lp.CONTROL_PLANE_PG_IMAGE,
            "environment": {**pg_env, "POSTGRES_DB": source},
            "command": [
                "postgres",
                *(
                    a
                    for s in (
                        f"shared_buffers={source_mb // 4}MB",
                        f"effective_cache_size={source_mb * 3 // 4}MB",
                        "max_connections=400",
                        "shared_preload_libraries=pg_stat_statements",
                    )
                    for a in ("-c", s)
                ),
            ],
            "ports": [f"127.0.0.1:{ports[source]}:5432"],
            "shm_size": "2g",
            "cpuset": cpuset_text(getattr(plan, source)),
            "mem_limit": source_mem,
            "healthcheck": healthcheck(f"pg_isready -U provisa -d {source}"),
            "labels": label,
        }
    services |= {
        "engine-pg": {
            "image": PERF_PG_IMAGE,
            "build": {"context": str(lp.PERF), "dockerfile": "Dockerfile.postgres"},
            "environment": {**pg_env, "POSTGRES_DB": "engine"},
            "command": [
                "postgres",
                *(
                    a
                    for s in pg_engine_settings(engine_mem, ports["engine-pg"], len(plan.engine))
                    for a in ("-c", s)
                ),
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
#: PostgreSQL's parallel query settings, read back from the engine.
PARALLEL_SETTINGS = (
    "max_worker_processes",
    "max_parallel_workers",
    "max_parallel_workers_per_gather",
    "parallel_setup_cost",
    "parallel_tuple_cost",
    "min_parallel_table_scan_size",
)


class Stack:
    """The stack of one run, up while the ``with`` block runs and removed after it."""

    def __init__(self, args: argparse.Namespace) -> None:
        import competitor_stack as cs

        self.args = args
        self.out = Path(args.out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.plan = engine_plan(
            cs.physical_cores(cs.read_siblings()),
            args.sales_cores,
            args.supply_cores,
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
        self.up_s = 0.0
        # each service's container id, read once: a CPU reading must not wait on docker
        self._containers: dict[str, str] = {}

    def __enter__(self) -> Stack:
        import harness_trial as ht
        import local_proof as lp
        import yaml

        from provisa.core.port_lease import lease_ports

        self.ports = dict(zip(PORT_NAMES, lease_ports(len(PORT_NAMES)), strict=True))
        self.etc.mkdir(exist_ok=True)
        (self.etc / "config.properties").write_text(trino_config(self.ports["trino"]))
        perf_jvm = (lp.PERF / "trino" / "jvm.config").read_text()
        (self.etc / "jvm.config").write_text(trino_jvm(perf_jvm, self.engine_mem))
        self.compose_path.write_text(yaml.safe_dump(self.services(), sort_keys=False))
        began = time.perf_counter()
        try:
            lp.run([*self.compose, "up", "-d", "--build", "--wait"])
            ht.create_otel_bucket(self.ports)
            lp.control_plane_on_stack({"bench-postgresql": self.ports["control"]})
        except BaseException:
            self.close()
            raise
        self.up_s = time.perf_counter() - began
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    #: Provisa's uvicorn worker processes. One (the default) runs no supervisor; the direct-path
    #: load sweep runs one a CPU of Provisa's cores, as its load-test deployment does (REQ-1900).
    workers = 1

    #: The services each placed on cores of their own, read back by ``facts``.
    PLACED: tuple[str, ...] = (*tq.SOURCES, "engine-pg", "trino", "zaychik")

    def services(self) -> dict[str, Any]:
        """The compose file's services: both engines beside both sources."""
        return compose_services(
            self.ports, self.plan, self.etc, self.args.source_mem, self.engine_mem
        )

    def server_config(self, perf: Mapping[str, Any], engine: str) -> dict[str, Any]:
        """The config of the Provisa server on ``engine``."""
        return provisa_config(perf, engine, self.columns, self.args.timeout_s)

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
    def source_dsn(self, source: str) -> str:
        return f"postgresql://provisa:provisa@127.0.0.1:{self.ports[source]}/{source}"

    @property
    def engine_dsn(self) -> str:
        return f"postgresql://provisa:provisa@127.0.0.1:{self.ports['engine-pg']}/engine"

    def container(self, service: str) -> str:
        if service not in self._containers:
            self._containers[service] = subprocess.run(
                [*self.compose, "ps", "-q", service], capture_output=True, text=True, check=True
            ).stdout.strip()
        return self._containers[service]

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
            **{source: used(self.cgroup(source)) for source in tq.SOURCES},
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
        for source in tq.SOURCES:
            load_source(self.source_dsn(source), source, duck, work, self.columns)
        duck.unlink()
        return {
            "generate_s": generated,
            "load_s": time.perf_counter() - began,
            "rows": row_counts({s: self.source_dsn(s) for s in tq.SOURCES}),
            "columns": self.columns,
            "answers": answers,
        }

    # ---- the Provisa servers
    def start_server(self, engine: str) -> float:
        """Provisa on ``engine``, started inside a cgroup of its own on Provisa's cores (no process
        of it begins outside): the seconds its start took, the sources' attachment among them."""
        import competitor_limits as cl
        import competitor_stack as cs
        import local_proof as lp
        import yaml

        perf = yaml.safe_load((lp.PERF / "config.yaml").read_text())
        path = self.out / f"provisa-{engine}.yaml"
        path.write_text(yaml.safe_dump(self.server_config(perf, engine), sort_keys=False))
        env = {
            "PROVISA_TRINO_ETC_DIR": str(self.etc / f"provisa-{engine}"),
            **engine_env(engine, self.ports),
        }
        for source in tq.SOURCES:
            env[env_name(source, "HOST")] = "127.0.0.1"
            env[env_name(source, "PORT")] = str(self.ports[source])
        server = lp._proof_server_class()(  # noqa: SLF001
            f"benchengines{os.getpid()}{engine}",
            engine=engine,
            control_plane="own",
            enable_pgwire=True,
            config=str(path),
            env=env,
        )
        # The server renders Trino's catalogs into this tree; the checkout's own must stay clean.
        etc = self.etc / f"provisa-{engine}"
        if not etc.exists():
            shutil.copytree(lp.REPO / "trino", etc)
        cgroup = cl.make_cgroup(
            f"{PROJECT}-{engine}", _bytes(self.args.provisa_mem), cs.cpuset_text(self.plan.provisa)
        )
        server.launch_prefix = cl.join_cgroup(cgroup)
        if self.workers > 1:
            supervisor = self.out / f"provisa-{engine}-supervisor.sock"
            # uvicorn fails to bind its supervisor over a socket file a last start left behind
            supervisor.unlink(missing_ok=True)
            server._extra_env.update(  # noqa: SLF001
                server_worker_env(self.workers, server.http_port, supervisor)
            )
        began = time.perf_counter()
        server.start(timeout=900)
        if self.workers > 1:
            cs.wait_workers(server.base_url, self.workers)
        self.server_cgroups[engine] = cgroup
        self.servers[engine] = server
        return time.perf_counter() - began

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

    def only(self, engine: str) -> None:
        """``engine`` and its server running, the other engine and its server frozen."""
        self.freeze(next(e for e in ENGINES if e != engine))
        self.thaw(engine)

    def recover(self, engine: str) -> None:
        """After a query did not finish: the engine's containers and its server started again,
        so nothing of that query runs on."""
        import local_proof as lp

        self.stop_server(engine)
        lp.run([*self.compose, "restart", *ENGINE_CONTAINERS[engine]])
        lp.run([*self.compose, "up", "-d", "--wait", *ENGINE_CONTAINERS[engine]])
        for service in ENGINE_CONTAINERS[engine]:
            self._containers.pop(service, None)
        self.start_server(engine)

    def settle(self, engine: str, window_s: float = 2.0, timeout_s: float = 300.0) -> None:
        """Until the engine and its server use under a tenth of a CPU each."""
        import competitor_limits as cl

        def each() -> dict[str, float]:
            # the engine's containers one by one (Trino and Zaychik), for the message below
            return {s: cl.Cgroup(s, self.cgroup(s)).read().cpu_s for s in ENGINE_CONTAINERS[engine]}

        deadline = time.monotonic() + timeout_s
        while True:
            before, parts = self.cpu_seconds(engine), each()
            time.sleep(window_s)
            after, parts_after = self.cpu_seconds(engine), each()
            busy = {k: (after[k] - before[k]) / window_s for k in ("engine", "provisa")}
            if all(v < 0.1 for v in busy.values()):
                return
            if time.monotonic() > deadline:
                containers = {s: (parts_after[s] - parts[s]) / window_s for s in parts}
                raise RuntimeError(
                    f"{engine} still busy after {timeout_s:g} s: {busy}, by container "
                    f"{containers}; unfinished on the engine: {self.unfinished(engine)}"
                )

    def unfinished(self, engine: str) -> list[str]:
        """What the engine is still running: Trino's queries not finished or failed, the
        PostgreSQL engine's backends not idle; each with who sent it (Trino's source, the
        backend's application) and the start of its text."""
        if engine == "trino":
            rows = trino_rows(
                self.ports["trino"],
                "SELECT query_id, state, source, query FROM system.runtime.queries",
            )
        else:
            rows = self.engine_sql(
                "SELECT pid::text, state, application_name, query FROM pg_stat_activity "
                "WHERE state IS NOT NULL AND pid <> pg_backend_pid()"
            )
        return unfinished_work(rows)

    # ---- reading how each engine reads
    def engine_sql(self, sql: str) -> list[tuple[Any, ...]]:
        import psycopg

        with psycopg.connect(self.engine_dsn, autocommit=True) as conn:
            cur = conn.execute(sql)
            return cur.fetchall() if cur.description else []

    def plan_log_size(self) -> int:
        out = subprocess.run(
            ["docker", "exec", self.container("engine-pg"), "sh", "-c", f"wc -c < {PG_PLAN_LOG}"],
            capture_output=True,
            text=True,
            check=True,
        )
        return int(out.stdout.strip())

    def plan_log_since(self, offset: int) -> list[str]:
        out = subprocess.run(
            [
                "docker",
                "exec",
                self.container("engine-pg"),
                "tail",
                "-c",
                f"+{offset + 1}",
                PG_PLAN_LOG,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.splitlines()

    def trino_query_ids(self) -> set[str]:
        rows = trino_rows(self.ports["trino"], "SELECT query_id FROM system.runtime.queries")
        return {r[0] for r in rows}

    def trino_explains(self, before: set[str]) -> list[str]:
        """EXPLAIN of each statement Provisa sent Trino since ``before`` (the query ids then)."""
        rows = trino_rows(
            self.ports["trino"],
            "SELECT query_id, query, source FROM system.runtime.queries ORDER BY created",
        )
        out = []
        for query_id, text, source in rows:
            if query_id in before or source == BENCH_SOURCE or not _names(text):
                continue
            sql = text.strip().rstrip(";")
            if not re.match(r"(?is)\s*(select|with)\b", sql):
                continue
            plan = trino_rows(self.ports["trino"], f"EXPLAIN (TYPE DISTRIBUTED) {sql}")
            out.append("\n".join(r[0] for r in plan))
        return out

    def trino_connectors(self) -> dict[str, str]:
        rows = trino_rows(
            self.ports["trino"], "SELECT catalog_name, connector_name FROM system.metadata.catalogs"
        )
        return {r[0]: r[1] for r in rows}

    def sources_reset(self) -> None:
        import psycopg

        for source in tq.SOURCES:
            with psycopg.connect(self.source_dsn(source), autocommit=True) as conn:
                conn.execute("SELECT pg_stat_statements_reset()")

    def source_statements(self) -> dict[str, dict[str, Any]]:
        """The statements each source ran since its reset: their count, rows and the five run
        most often."""
        import psycopg

        out = {}
        for source in tq.SOURCES:
            with psycopg.connect(self.source_dsn(source), autocommit=True) as conn:
                rows = conn.execute(
                    "SELECT query, calls, rows FROM pg_stat_statements "
                    "WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database()) "
                    "AND query NOT ILIKE '%pg_stat_statements%' ORDER BY calls DESC"
                ).fetchall()
            out[source] = {
                "calls": sum(r[1] for r in rows),
                "rows": sum(r[2] for r in rows),
                "statements": [
                    {"query": r[0][:400], "calls": r[1], "rows": r[2]} for r in rows[:5]
                ],
            }
        return out

    def stored_tables(self, engine: str) -> list[dict[str, Any]]:
        """Every TPC-H table as the server's control plane holds it: its replicate setting, its
        source's and whether it is materialized."""
        import psycopg

        plane = self.servers[engine].plane
        ids = list(SOURCE_ID.values())
        rows: list[dict[str, Any]] = []
        with psycopg.connect(plane.pg.dsn(plane.name)) as conn:
            schemas = [
                r[0]
                for r in conn.execute(
                    "SELECT table_schema FROM information_schema.tables "
                    "WHERE table_name = 'registered_tables'"
                ).fetchall()
            ]
            for schema in schemas:
                for r in conn.execute(
                    "SELECT t.table_name, t.source_id, t.replicate, s.replicate, t.materialize, "
                    f't.row_materialize FROM "{schema}".registered_tables t '
                    f'JOIN "{schema}".sources s ON s.id = t.source_id '
                    "WHERE t.source_id = ANY(%s)",
                    (ids,),
                ).fetchall():
                    rows.append(
                        {
                            "schema": schema,
                            "table_name": r[0],
                            "source_id": r[1],
                            "replicate": r[2],
                            "source_replicate": r[3],
                            "materialize": r[4],
                            "row_materialize": r[5],
                        }
                    )
        return rows

    def engine_relations(self) -> list[dict[str, str]]:
        """Every relation in the PostgreSQL engine named as a TPC-H table, with its kind: foreign
        tables and the views over them are live; a table or materialized view is a copy."""
        rows = self.engine_sql(
            "SELECT n.nspname, c.relname, c.relkind::text FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relkind IN ('r', 'p', 'm', 'f', 'v') "
            "AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
            f"AND c.relname IN ({', '.join(repr(t) for t in sorted(tq.PLACEMENT))})"
        )
        return [{"schema": r[0], "name": r[1], "kind": r[2]} for r in rows]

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
                for s in self.PLACED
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


def server_worker_env(workers: int, http_port: int, supervisor: Path) -> dict[str, str]:
    """The environment of a Provisa server of ``workers`` uvicorn worker processes, as
    ``competitor_stack.py`` starts one (REQ-1900): each worker on its own SO_REUSEPORT socket on
    the HTTP port (and on the pgwire port), the supervisor on a unix socket nobody dials, and a new
    launch id so the start applies the config."""
    import uuid

    return {
        "UVICORN_WORKERS": str(workers),
        # As the shipped launch waits on a busy worker (docker-compose.app.yml says why).
        "UVICORN_TIMEOUT_WORKER_HEALTHCHECK": "120",
        "UVICORN_UDS": str(supervisor),
        "PROVISA_WORKERS": str(workers),
        "PROVISA_HTTP_LISTEN": f"127.0.0.1:{http_port}",
        "PROVISA_LAUNCH_ID": str(uuid.uuid4()),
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
    """Each query once on ``engine``, its answer checked against DuckDB's. Staging: its first plan
    is compiled here, and its time is reported apart from the timing."""
    out = []
    for number in sorted(tq.ALL):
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
            f"gate {engine} {tq.label(number)}: {entry['verdict'][:200]} {entry['seconds']:.2f} s",
            flush=True,
        )
        if entry["verdict"].startswith("timeout"):
            stack.recover(engine)
    return out


def profile_query(
    stack: Stack,
    engine: str,
    number: int,
    scale: float,
    timeout_s: float,
    connectors: Mapping[str, str],
    trino_before: set[str],
) -> dict[str, Any]:
    """One more run of a query on ``engine``, read as it runs: the engine's plans, the statements
    each source ran, the engine's busy time on each of its CPUs (/proc/stat) against its cgroups'
    CPU time, and the engine processes that were busy. ``trino_before``: Trino's query ids before
    it (none for the PostgreSQL engine)."""
    import cores

    proc_stat = Path("/proc/stat")
    tables = tq.tables_of(number)
    stack.sources_reset()
    offset = stack.plan_log_size() if engine == "pg" else 0
    watches = [cores.Watch(stack.cgroup(s), every_s=0.05) for s in ENGINE_CONTAINERS[engine]]
    # the /proc/stat and cgroup readings side by side, so both cover the same window
    stat_before = proc_stat.read_text()
    cpu_before = stack.cpu_seconds(engine)
    for w in watches:
        w.__enter__()
    began = time.perf_counter()
    error = None
    rows: list[Any] = []
    try:
        _, rows = run_query(stack.dsn(engine), tq.text(number, DOMAIN, scale), timeout_s)
    except Exception as exc:  # noqa: BLE001 - a run that fails is recorded with its error
        error = f"{type(exc).__name__}: {str(exc)[:1500]}"
    seconds = time.perf_counter() - began
    for w in watches:
        w.__exit__(None, None, None)
    cpu_after = stack.cpu_seconds(engine)
    stat_after = proc_stat.read_text()
    cpu_s = {k: cpu_after[k] - cpu_before[k] for k in cpu_after}
    hz = os.sysconf("SC_CLK_TCK")
    per_cpu = cpu_use(cpu_ticks(stat_before), cpu_ticks(stat_after), stack.plan.engine, hz=hz)
    irq = cpu_use(irq_ticks(stat_before), irq_ticks(stat_after), stack.plan.engine, hz=hz)
    tasks = [t for w in watches for t in w.tasks()]
    sources = stack.source_statements()
    if engine == "pg":
        reading = pg_reading(logged_plans(stack.plan_log_since(offset)), tables)
    else:
        reading = trino_reading(stack.trino_explains(trino_before), tables, connectors)
    share = coverage(cpu_s["engine"], per_cpu)
    entry = {
        "engine": engine,
        "query": number,
        "seconds": seconds,
        "rows": len(rows),
        "error": error,
        "cpu_s": cpu_s,
        "per_cpu_s": {str(c): s for c, s in per_cpu.items()},
        "irq_s": sum(irq.values()),
        "cores_busy": cpu_s["engine"] / seconds,
        "coverage": share,
        "coverage_less_irq": coverage(cpu_s["engine"], per_cpu, irq),
        "covered": covered(share),
        "processes_busy": processes_busy(tasks),
        "cpus_seen": cpus_seen(tasks),
        "reading": reading,
        "sources": sources,
        "reads": read_verdict(reading, sources, tq.sources_of(number))
        if error is None
        else f"error: {error}",
    }
    print(
        f"plans {engine} {tq.label(number)}: {entry['reads']}, {seconds:.2f} s, cores busy "
        f"{entry['cores_busy']:.2f}, coverage {share if share is None else round(share, 3)}, "
        f"workers launched {reading.get('workers_launched', '-')}",
        flush=True,
    )
    return entry


def plans_pass(
    stack: Stack, engine: str, numbers: Sequence[int], scale: float, timeout_s: float
) -> list[dict[str, Any]]:
    """Every query that both engines answered rightly, once more on ``engine``, read as it runs.
    The PostgreSQL engine logs its plans only for this pass."""
    connectors = stack.trino_connectors() if engine == "trino" else {}
    if engine == "pg":
        for sql in explain_settings(True):
            stack.engine_sql(sql)
    try:
        out = []
        for number in numbers:
            # Trino's queries are listed before the engine settles: the listing is work for Trino
            before = stack.trino_query_ids() if engine == "trino" else set()
            stack.settle(engine)
            out.append(profile_query(stack, engine, number, scale, timeout_s, connectors, before))
            if out[-1]["error"] and "not finished" in out[-1]["error"]:
                stack.recover(engine)
        return out
    finally:
        if engine == "pg":
            for sql in explain_settings(False):
                stack.engine_sql(sql)


def read_back(stack: Stack) -> dict[str, Any]:
    """What the run reads back before any timing: PostgreSQL's parallel settings and the foreign
    servers Provisa made, every relation the PostgreSQL engine holds named as a TPC-H table,
    Trino's catalogs and their connectors, and every TPC-H table's replicate setting as each
    server's control plane holds it. A replicated or materialized table, or a copy in the engine,
    stops the run (REQ-2396: replicate off for every table, checked before timing)."""
    settings = dict(
        stack.engine_sql(
            "SELECT name, setting FROM pg_settings WHERE name IN "
            f"({', '.join(repr(s) for s in PARALLEL_SETTINGS)})"
        )
    )
    servers = [
        {"name": r[0], "options": list(r[1] or [])}
        for r in stack.engine_sql("SELECT srvname, srvoptions FROM pg_foreign_server")
    ]
    relations = stack.engine_relations()
    copies = [r for r in relations if r["kind"] in ("r", "p", "m")]
    stored = {e: stack.stored_tables(e) for e in ENGINES}
    problems = {e: replicate_problems(rows) for e, rows in stored.items()}
    facts = {
        "pg_parallel_settings": settings,
        "pg_foreign_servers": servers,
        "pg_relations": relations,
        "trino_catalogs": stack.trino_connectors(),
        "stored_tables": stored,
    }
    if any(problems.values()) or copies:
        raise RuntimeError(
            f"not every table is read live: control plane {problems}, engine copies {copies}"
        )
    return facts


def skip_why(last_s: float | None, left_s: float) -> str | None:
    """Why a step does not start: no budget left, or the last step of its kind (``last_s``; None
    before the first) took longer than is left. A step that ran past the VM's end would lose the
    whole run's results, since a step is fetched only when it ends."""
    if left_s <= 0:
        return f"the budget ended {abs(left_s):.0f} s ago"
    if last_s is not None and last_s > left_s:
        return f"{left_s:.0f} s left of the budget, the last took {last_s:.0f} s"
    return None


def checkpoint(result_file: Path, rc_file: Path, label: str) -> None:
    """Copy the result as it stands to a directory of its own beside the run's, named
    ``<run>-<label>``, and write that name to the VM's rc file as a finished step (remote/step.sh's
    line), so sync.sh fetches it at once and a preemption loses only the step in progress."""
    name = f"{result_file.parent.name}-{label}"
    held = result_file.parent.parent / name
    held.mkdir(exist_ok=True)
    shutil.copy2(result_file, held / result_file.name)
    ended = dt.datetime.now(dt.timezone.utc).strftime("%H:%M:%S")
    with rc_file.open("a") as rc:
        rc.write(f"{name} rc=0 end {ended}\n")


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
                "pg_engine_settings": list(
                    pg_engine_settings(stack.engine_mem, 0, len(stack.plan.engine))[1:]
                ),
                "trino_heap_mb": trino_heap_mb(stack.engine_mem),
                "trino_config": trino_config(0),
                "role": ROLE,
                "placement": tq.PLACEMENT,
                "moderate": {tq.label(n): tq.text(n, "", args.scale) for n in tq.MODERATE},
            },
            "load": loaded,
            "reference": {
                n: {"rows": len(a["rows"]), "seconds": a["seconds"]} for n, a in answers.items()
            },
            "staging": {"stack_up_s": stack.up_s, "server_start_s": {}},
            "gate": [],
            "profile": [],
            "steps": [],
            "skipped": [],
        }

        def save(label: str | None = None) -> None:
            out_file.write_text(json.dumps(result, indent=1, default=str))
            if label is not None and args.checkpoint_rc is not None:
                checkpoint(out_file, Path(args.checkpoint_rc), label)

        for engine in ENGINES:
            result["staging"]["server_start_s"][engine] = stack.start_server(engine)
        result["facts"] = stack.facts()
        result["read_back"] = read_back(stack)
        save()
        for engine in ENGINES:
            stack.only(engine)
            stack.settle(engine)
            result["gate"] += gate(stack, engine, args.scale, answers, args.timeout_s)
            save()
        same = [
            n
            for n in sorted(tq.ALL)
            if all(g["verdict"] == "same" for g in result["gate"] if g["query"] == n)
        ]
        for engine in ENGINES:
            stack.only(engine)
            began = time.perf_counter()
            result["profile"] += plans_pass(stack, engine, same, args.scale, args.timeout_s)
            result["staging"][f"plans_pass_s_{engine}"] = time.perf_counter() - began
            save()
        stack.only("pg")  # the PostgreSQL engine answers only while it runs
        result["read_back_after_plans"] = {"pg_relations": stack.engine_relations()}
        save("staged")
        timed = timed_queries(result)
        texts = {n: tq.text(n, DOMAIN, args.scale) for n in timed}
        print(f"timed: {', '.join(tq.label(n) for n in timed)}", flush=True)
        took: dict[tuple[str, int], float] = {}
        hz = os.sysconf("SC_CLK_TCK")
        for round_ in range(args.rounds):
            for engine in engine_order(round_):
                stack.only(engine)
                for clients in args.clients:
                    left = args.budget_s - (time.monotonic() - started)
                    why = skip_why(took.get((engine, clients)), left)
                    if why is not None:
                        result["skipped"].append(
                            {"engine": engine, "clients": clients, "round": round_, "why": why}
                        )
                        continue
                    stack.settle(engine)
                    stat_before = Path("/proc/stat").read_text()
                    before = stack.cpu_seconds(engine)
                    wall, samples = run_streams(
                        stack.dsn(engine), texts, clients, args.seed, round_, args.timeout_s * 3
                    )
                    after = stack.cpu_seconds(engine)
                    stat_after = Path("/proc/stat").read_text()
                    per_cpu = cpu_use(
                        cpu_ticks(stat_before), cpu_ticks(stat_after), stack.plan.engine, hz=hz
                    )
                    irq = cpu_use(
                        irq_ticks(stat_before), irq_ticks(stat_after), stack.plan.engine, hz=hz
                    )
                    took[(engine, clients)] = wall
                    result["steps"].append(
                        {
                            "engine": engine,
                            "clients": clients,
                            "round": round_,
                            "wall_s": wall,
                            "samples": samples,
                            "cpu_s": {k: after[k] - before[k] for k in after},
                            "per_cpu_s": {str(c): v for c, v in per_cpu.items()},
                            "irq_s": sum(irq.values()),
                            "coverage": coverage(after["engine"] - before["engine"], per_cpu),
                            "coverage_less_irq": coverage(
                                after["engine"] - before["engine"], per_cpu, irq
                            ),
                        }
                    )
                    errors = sum(s["error"] is not None for s in samples)
                    print(
                        f"{engine} x{clients} round {round_}: {len(samples)} queries in "
                        f"{wall:.1f} s, {errors} errors",
                        flush=True,
                    )
                    save(f"r{round_}-{engine}-x{clients}")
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
    run.add_argument(
        "--checkpoint-rc",
        help="the VM's rc file (remote/step.sh): each timed step's results are written to it as "
        "a finished step of their own (checkpoint)",
    )
    run.add_argument("--sales-cores", type=int, default=3)
    run.add_argument("--supply-cores", type=int, default=3)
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
